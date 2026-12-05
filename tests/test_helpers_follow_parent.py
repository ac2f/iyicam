"""The helper processes of nesting and of the toolpaths end when the program that started them is gone (closed by force,
crashed): left behind they waited for work for ever, still in the list of processes hours later."""
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)        # (PROCESS_QUERY_LIMITED_INFORMATION)
        if not h:
            return False
        code = ctypes.c_ulong()
        try:
            return bool(ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


CHILD = """
import os, sys, time
sys.path.insert(0, {root!r})


def main():
    if {which!r} == "nesting":
        from iyicam.nesting.parallel import Helpers
        pool = Helpers(2).pool
        n = 2
    else:
        from iyicam.cam import parallel
        pool = parallel._get_pool()
        n = parallel._size
    # (every helper at work before the program is killed: one still starting up would be left waiting for its start)
    futs = [pool.submit(time.sleep, 1.0) for _ in range(2 * n)]
    for f in futs:
        f.result()
    futs = [pool.submit(os.getpid) for _ in range(8)]
    print("PIDS", sorted({{f.result() for f in futs}}), flush=True)
    time.sleep(120)


if __name__ == "__main__":
    main()
"""


@pytest.mark.parametrize("which", ["nesting", "toolpaths"])
def test_the_helpers_end_when_the_program_is_killed(tmp_path, which):
    script = tmp_path / "child.py"
    script.write_text(textwrap.dedent(CHILD.format(root=str(ROOT), which=which)))
    p = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True)
    try:
        line = p.stdout.readline()
        assert line.startswith("PIDS"), line
        pids = [int(x) for x in line.split("[", 1)[1].rstrip("]\n").split(",") if x.strip()]
        assert pids and all(alive(pid) for pid in pids)
    finally:
        p.kill()
        p.wait()
    deadline = time.time() + 15
    while time.time() < deadline and any(alive(pid) for pid in pids):
        time.sleep(0.2)
    left = [pid for pid in pids if alive(pid)]
    for pid in left:                       # (the test leaves nothing behind either way)
        try:
            os.kill(pid, 9)
        except OSError:
            pass
    assert not left, f"helpers {left} still running after the program was killed"
