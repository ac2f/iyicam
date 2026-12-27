"""One round of looking for faults by machine: the random tests with cases nobody has run yet.

    .venv/Scripts/python tools/hunt.py                 a new round (the seed is made from the clock)
    .venv/Scripts/python tools/hunt.py --seed 4711     the same round again
    .venv/Scripts/python tools/hunt.py --only cam,gui  some of the groups; --list names them

Every group runs in a process of its own, ``--jobs`` at a time, and writes ``build/hunt/<seed>/<group>.log``.  At the end the
faults are listed with the command that shows each of them again.  The ending code is 1 when there was one."""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: name -> (test files, environment, what it looks at)
GROUPS = {
    "cam": (["tests/test_cam_fuzz.py"], {"IYICAM_CAM_CASES": "24"}, "every operation with random settings, posted"),
    "commands": (["tests/test_command_fuzz.py"], {"IYICAM_FUZZ_CASES": "20"}, "every vector command, undo and redo"),
    "gui": (["tests/test_chaos.py"], {"IYICAM_CHAOS_STEPS": "60", "IYICAM_CHAOS_SEEDS": "6"}, "long random sessions"),
    "controller": (["tests/test_prop_controller.py", "tests/test_prop_commands.py"], {"SM_N": "60", "CMD_N": "60"},
                   "editing as a state machine"),
    "geometry": (["tests/test_prop_geom.py", "tests/test_prop_vectorops.py", "tests/test_prop_webgeom.py"], {}, "geometry"),
    "files": (["tests/test_prop_readers.py", "tests/test_prop_roundtrip.py", "tests/test_prop_project.py"], {"RT_N": "120"},
              "damaged files, saving and reading back"),
    "nesting": (["tests/test_prop_nesting.py"], {"NEST_N": "80"}, "parts apart, inside the plate, none lost"),
    "order": (["tests/test_prop_order.py", "tests/test_prop_cam.py"], {}, "cut order, moves that cut"),
    "service": (["tests/test_prop_service.py"], {"FUZZ_N": "40"}, "the operations of the page with odd input"),
}


def run(name: str, seed: int, limit: float) -> dict:
    files, extra, _what = GROUPS[name]
    out = ROOT / "build" / "hunt" / str(seed)
    out.mkdir(parents=True, exist_ok=True)
    log = out / f"{name}.log"
    env = {**os.environ, **extra, "IYICAM_FUZZ_SEED": str(seed), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    args = [sys.executable, "-m", "pytest", *files, "-q", "-rfE", "-p", "no:cacheprovider", f"--hypothesis-seed={seed}"]
    began = time.monotonic()
    with open(log, "w", encoding="utf-8") as f:
        try:
            code = subprocess.run(args, cwd=ROOT, env=env, stdout=f, stderr=subprocess.STDOUT, timeout=limit).returncode
        except subprocess.TimeoutExpired:
            code = -1
    text = log.read_text(encoding="utf-8", errors="replace")
    settings = " ".join(f"{k}={v}" for k, v in {**extra, "IYICAM_FUZZ_SEED": seed}.items())
    bad = [f"{m}\n      {settings} .venv/Scripts/python -m pytest \"{m}\" --hypothesis-seed={seed}"
           for m in re.findall(r"^(?:FAILED|ERROR) (\S+::.+?)(?: - .*)?$", text, re.M)]
    if code == -1:
        bad.append(f"{name}: not finished after {limit:.0f} s (something hangs, or the computer is busy): {log}")
    elif code not in (0, 1) or code == 1 and not bad:
        bad.append(f"{name}: pytest ended with {code}: {log}")
    slow = sorted(set(re.findall(r"slow: .{0,200}", text)))
    return {"name": name, "time": time.monotonic() - began, "bad": bad, "slow": slow,
            "last": next((x for x in reversed(text.splitlines()) if x.strip()), "")}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--seed", type=int, default=int(time.time()) % 1_000_000)
    p.add_argument("--only", default="", help="groups, with commas between them")
    p.add_argument("--jobs", type=int, default=3)
    p.add_argument("--limit", type=float, default=1200.0, help="seconds a group may take")
    p.add_argument("--list", action="store_true")
    a = p.parse_args()
    if a.list:
        print("\n".join(f"{k:12} {v[2]}" for k, v in GROUPS.items()))
        return 0
    names = [x.strip() for x in a.only.split(",") if x.strip()] or list(GROUPS)
    unknown = [x for x in names if x not in GROUPS]
    if unknown:
        p.error(f"no such group: {', '.join(unknown)} (--list)")
    print(f"seed {a.seed}", flush=True)
    with ThreadPoolExecutor(max(1, a.jobs)) as ex:
        res = []
        for f in [ex.submit(run, n, a.seed, a.limit) for n in names]:
            r = f.result()
            res.append(r)
            print(f"  {r['name']:12} {r['time']:5.0f} s  {r['last']}", flush=True)
    bad = [b for r in res for b in r["bad"]]
    slow = [s for r in res for s in r["slow"]]
    if slow:
        print(f"\nslow ({len(slow)}):\n" + "\n".join("  " + s for s in slow[:20]))
    print(f"\nfaults ({len(bad)}):\n" + "\n".join("  " + b for b in bad) if bad else "\nno fault found")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
