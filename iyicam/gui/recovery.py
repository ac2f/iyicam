"""Unsaved work kept aside while the program runs, offered back after a crash.

Every project with unsaved changes is written now and then (``write``) into ``~/.iyicam/recovery``: a copy of the project
and a note of where it belongs (its file, its title, the program that wrote it). The project itself, its file and its
"unsaved" mark are not touched. A project that is saved, or closed on purpose, takes its copy away (``drop``); a program that
closes on purpose takes them all away. What is left when the program starts was left by a program that did not close:
``left_over`` lists it (not the copies of another iyiCAM that is still running), ``restore`` opens one as it was.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

from ..core import paths

INTERVAL_MS = 20_000          # (how often the unsaved projects are written aside)


def folder() -> Path:
    return paths.user_dir() / "recovery"


def key_of(ctrl) -> str:
    """The name of a project's copy (one per open project, for as long as it is open)."""
    k = getattr(ctrl, "_recovery_key", None)
    if not k:
        k = ctrl._recovery_key = uuid.uuid4().hex[:12]
    return k


def write(ctrl) -> Path | None:
    """Write the project of ``ctrl`` aside (whole, then put in place). None when it could not be written."""
    d = folder()
    k = key_of(ctrl)
    p = ctrl.project
    try:
        d.mkdir(parents=True, exist_ok=True)
        data = json.dumps(p.to_dict(), separators=(",", ":"))
        tmp = d / f"{k}.icam.tmp"
        tmp.write_text(data, encoding="utf-8")
        paths.put_in_place(tmp, d / f"{k}.icam")
        _write_toolpaths(ctrl, d / f"{k}.calc")
        note = {"path": str(p.path) if p.path is not None else None, "title": ctrl.title, "pid": os.getpid(), "started": _started(os.getpid()), "disk": p.disk,
                "when": time.strftime("%Y-%m-%d %H:%M:%S")}
        (d / f"{k}.json").write_text(json.dumps(note, ensure_ascii=False), encoding="utf-8")
        return d / f"{k}.icam"
    except (OSError, TypeError, ValueError):   # (a copy that cannot be written must never stop the work)
        return None


def _write_toolpaths(ctrl, f: Path) -> None:
    """The calculated toolpaths beside the copy (in a file of their own: written only when they were calculated again)."""
    last = getattr(ctrl, "_recovery_calc", None)
    now = dict(ctrl.results)
    sigs = dict(ctrl._sigs)
    if last is not None and f.exists() and last[1] == sigs and last[0].keys() == now.keys() \
            and all(last[0][k] is r for k, r in now.items()):
        return
    from ..cam import store
    data = store.results_to_dict(ctrl.project, now, sigs, fresh=False)
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    paths.put_in_place(tmp, f)
    ctrl._recovery_calc = (now, sigs)


def drop(ctrl) -> None:
    """Take the copy of this project away (saved, or closed on purpose)."""
    k = getattr(ctrl, "_recovery_key", None)
    if k:
        _remove(k)


def _remove(k: str) -> None:
    for name in (f"{k}.icam", f"{k}.json", f"{k}.icam.tmp", f"{k}.calc", f"{k}.calc.tmp"):
        try:
            (folder() / name).unlink()
        except OSError:
            pass


def drop_all_of_this_program() -> None:
    """The program closes on purpose: the copies it wrote go."""
    for k, note in _notes():
        if note.get("pid") == os.getpid() and _writer_runs(note):
            _remove(k)


def _notes() -> list[tuple[str, dict]]:
    out = []
    d = folder()
    if not d.is_dir():
        return out
    for f in sorted(d.glob("*.json"), key=lambda f: f.stat().st_mtime):
        try:
            note = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            note = {}
        if not isinstance(note, dict):
            note = {}
        if (d / f"{f.stem}.icam").is_file():
            out.append((f.stem, note))
    return out


def _running(pid) -> bool:
    """Whether the program ``pid`` still runs (another iyiCAM open beside this one: its copies are its own)."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)            # (PROCESS_QUERY_LIMITED_INFORMATION)
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259    # (STILL_ACTIVE)
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _started(pid: int) -> int | None:
    """When the program ``pid`` was started, as the system counts it (None: not known)."""
    try:
        if os.name == "nt":
            import ctypes
            k32 = ctypes.WinDLL("kernel32")
            k32.OpenProcess.restype = ctypes.c_void_p
            h = ctypes.c_void_p(k32.OpenProcess(0x1000, False, pid))
            if not h:
                return None
            try:
                t = [ctypes.c_ulonglong() for _ in range(4)]
                return t[0].value if k32.GetProcessTimes(h, *(ctypes.byref(x) for x in t)) else None
            finally:
                k32.CloseHandle(h)
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as fh:
            return int(fh.read().rsplit(")", 1)[1].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def _writer_runs(note: dict) -> bool:
    """Whether the program that wrote a copy still runs. Its number alone does not say so: after a restart of the computer
    another program may have it, even this one, and the copy was not offered (or went when this one was closed)."""
    if not _running(note.get("pid")):
        return False
    then, now = note.get("started"), _started(note["pid"])
    return not isinstance(then, int) or now is None or then == now


def left_over() -> list[tuple[str, dict]]:
    """``[(key, note)]`` of the copies a program that did not close left behind (oldest first)."""
    return [(k, n) for k, n in _notes() if not _writer_runs(n)]


def forget(k: str) -> None:
    _remove(k)


def restore(ctrl, k: str, note: dict) -> None:
    """Open the copy ``k`` in ``ctrl``: the project as it was, with its own file (when it had one) and marked unsaved."""
    from ..core.document import Project
    p = Project.load(folder() / f"{k}.icam")
    path = note.get("path")
    p.path = Path(path) if path else None             # (its own file: Save writes there, not into the copy)
    disk = note.get("disk")
    p.disk = disk if path and isinstance(disk, list) and len(disk) == 3 else None      # (what that file was when it was opened)
    try:
        calc = json.loads((folder() / f"{k}.calc").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        calc = None
    p.calc_cache = calc if isinstance(calc, dict) and calc.get("items") else None      # (the toolpaths as they were calculated)
    if note.get("title") and not path:
        p.name = str(note["title"]).lstrip("*").strip() or p.name
    ctrl.registry.emit("project_loaded", p)
    ctrl._replace(p)
    ctrl.dirty = True
    ctrl.changed.emit()
    _remove(k)
