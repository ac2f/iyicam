"""``iyicam service-run agent|server``: what the service runs (and what "Run in the background" of the window runs).

It reads ``share.json`` (:mod:`iyicam.share.config`) and runs the agent or the server with it.  When the file changes
(the window saved new settings) the agent or the server is started again with the new ones, so a change of the
settings needs no administrator.  Only one of each runs for a user folder: a second one stops at once.  Without a
console (a Windows service, a program in the background) what it says goes to ``<which>.log`` in the user folder.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

from ..core import paths
from . import config

RELOAD_EVERY = 2.0
LOG_BYTES = 2 * 1024 * 1024


def log_path(which: str) -> Path:
    return paths.user_dir() / f"{which}.log"


def pid_path(which: str) -> Path:
    return paths.user_dir() / f"{which}.pid"


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not h:
            return False
        code = ctypes.c_ulong()
        try:
            return bool(ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def running_pid(which: str) -> int | None:
    """The process that runs it for this user folder now, or ``None``."""
    try:
        pid = int(pid_path(which).read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return None
    return pid if pid != os.getpid() and _alive(pid) else None


def _claim(which: str) -> bool:
    other = running_pid(which)
    if other is not None:
        print(f"error: the {which} already runs for {paths.user_dir()} (process {other})", file=sys.stderr)
        return False
    p = pid_path(which)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(str(os.getpid()) + "\n")
    return True


def _release(which: str) -> None:
    try:
        if int(pid_path(which).read_text().split()[0]) == os.getpid():
            pid_path(which).unlink()
    except (OSError, ValueError, IndexError):
        pass


def _to_log(which: str) -> None:
    """Without a console: what is printed goes to the log (the last one kept as ``.log.1``)."""
    lp = log_path(which)
    try:
        if lp.stat().st_size > LOG_BYTES:
            os.replace(lp, lp.with_name(lp.name + ".1"))
    except OSError:
        pass
    f = open(lp, "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = f


def _mtime() -> float:
    try:
        return config.path().stat().st_mtime
    except OSError:
        return 0.0


class _Runner:
    """One agent or one server, made from the settings; ``stop`` ends it from another thread."""

    def __init__(self, which: str, cfg: dict):
        self.which, self.cfg = which, cfg
        self.agent = None
        self.server = None

    def run(self) -> int:
        if self.which == "agent":
            from .agent import Agent
            a = self.cfg["agent"]
            if not a["server_url"].startswith(("http://", "https://")) or not a["key"]:
                print(time.strftime("%H:%M:%S"), "the agent is not set up: the address of the server and its key are "
                      f"needed ({config.path()})", file=sys.stderr, flush=True)
                return 2
            from .rootfs import default_roots
            self.agent = Agent(a["server_url"], a["key"], a["roots"] or default_roots(), a["name"],
                               a["max_file_mb"] * 1024 * 1024, exclude=a["exclude"], index=a["index"])
            return self.agent.run()
        from .server import make_server
        s = self.cfg["server"]
        try:
            self.server = make_server(s["host"], s["port"], local=s["local"], roots=s["roots"] or None,
                                      exclude=s["exclude"], pyodide_dir=s["pyodide"] or None,
                                      trust_proxy=s["trust_proxy"], max_file_mb=s["max_file_mb"], verbose=False)
        except OSError as exc:
            print(time.strftime("%H:%M:%S"), f"cannot listen on {s['host']}:{s['port']}: {exc}", file=sys.stderr, flush=True)
            return 1
        print(time.strftime("%H:%M:%S"), f"server on {s['host']}:{s['port']}" + (" (files of this computer)" if s["local"] else ""),
              file=sys.stderr, flush=True)
        try:
            self.server.serve_forever(poll_interval=0.5)
        finally:
            self.server.server_close()
        return 0

    def stop(self) -> None:
        if self.agent is not None:
            self.agent.stop.set()
            if self.agent.index is not None:
                self.agent.index.stop.set()
            try:
                self.agent._request("POST", "/agent/bye", b"", timeout=3.0)
            except Exception:                    # noqa: BLE001
                pass
        if self.server is not None:
            self.server.shutdown()


def serve_settings(which: str, stop: threading.Event) -> int:
    """Runs ``which`` with the settings, again whenever they change, until ``stop``."""
    code = 0
    while not stop.is_set():
        seen = _mtime()
        runner = _Runner(which, config.load())
        result: dict = {}
        t = threading.Thread(target=lambda: result.setdefault("code", runner.run()), name=f"{which}-run", daemon=True)
        t.start()
        changed = False
        while not stop.is_set() and t.is_alive():
            if stop.wait(RELOAD_EVERY):
                break
            if _mtime() != seen:
                changed = True
                print(time.strftime("%H:%M:%S"), "the settings changed: starting again", file=sys.stderr, flush=True)
                break
        if t.is_alive():
            runner.stop()
            t.join(30.0)
        code = result.get("code", 0) or 0
        if not changed and not stop.is_set():
            # it ended by itself (a wrong key, a port in use, settings missing): looked at again when the settings change
            while not stop.is_set() and _mtime() == seen:
                stop.wait(RELOAD_EVERY)
    return code


def run(which: str, home: str | None = None) -> int:
    if which not in ("agent", "server"):
        print("error: agent or server", file=sys.stderr)
        return 1
    if home:
        os.environ["IYICAM_HOME"] = str(home)
    if not _claim(which):
        return 3
    stop = threading.Event()
    try:
        if sys.platform == "win32":
            from . import services, winservice
            console = sys.stderr is not None and getattr(sys.stderr, "isatty", lambda: False)()
            if not console:
                _to_log(which)
            box: dict = {}
            if winservice.dispatch(services.WIN_NAMES[which], lambda: box.setdefault("code", serve_settings(which, stop)),
                                   stop.set):
                return box.get("code", 0)
        try:
            import signal
            signal.signal(signal.SIGTERM, lambda *_: stop.set())
        except (ValueError, OSError):
            pass
        if sys.stderr is None:
            _to_log(which)
        try:
            return serve_settings(which, stop)
        except KeyboardInterrupt:
            stop.set()
            return 0
    finally:
        _release(which)
