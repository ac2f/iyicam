"""Start the agent or the server when this person signs in: no administrator, no service.

On Windows an entry in ``HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run``; on Linux a file in
``~/.config/autostart`` (the desktop starts it).  What starts is ``service-run agent|server`` of a program without a
window (``iyiCAM.exe`` of the package, ``pythonw`` beside this Python), so no console opens; it reads ``share.json``
as the service does (:mod:`iyicam.share.svcrun`).  A service (:mod:`iyicam.share.services`) starts with the computer,
before anyone signs in, and needs an administrator; this is the other way.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from ..core import paths

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAMES = {"agent": "iyiCAM Agent", "server": "iyiCAM Server"}


def _check(which: str) -> None:
    if which not in NAMES:
        raise ValueError("agent or server")


def supported() -> bool:
    return sys.platform == "win32" or sys.platform.startswith("linux")


def program() -> list[str]:
    """The program that runs ``service-run`` without opening a window."""
    exe = Path(sys.executable)
    if getattr(sys, "frozen", False):
        if sys.platform == "win32":
            gui = exe.with_name("iyiCAM.exe")           # (iyicam-cli.exe would open a console)
            return [str(gui if gui.is_file() else exe)]
        return [str(exe)]
    if sys.platform == "win32":
        w = exe.with_name("pythonw.exe")
        return [str(w if w.is_file() else exe), "-m", "iyicam"]
    return [str(exe), "-m", "iyicam"]


def command(which: str) -> list[str]:
    _check(which)
    return program() + ["service-run", which, "--home", str(paths.user_dir())]


def _desktop_file(which: str) -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "autostart" / f"iyicam-{which}.desktop"


def enabled(which: str) -> bool:
    _check(which)
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                winreg.QueryValueEx(k, NAMES[which])
            return True
        except OSError:
            return False
    if sys.platform.startswith("linux"):
        return _desktop_file(which).is_file()
    return False


def enable(which: str) -> None:
    _check(which)
    cmd = command(which)
    if sys.platform == "win32":
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.SetValueEx(k, NAMES[which], 0, winreg.REG_SZ, subprocess.list2cmdline(cmd))
        return
    if sys.platform.startswith("linux"):
        import shlex
        p = _desktop_file(which)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("[Desktop Entry]\nType=Application\n"
                     f"Name={NAMES[which]}\nComment=made by iyiCAM (Edit > Server and Agent)\n"
                     f"Exec={shlex.join(cmd)}\nTerminal=false\nNoDisplay=true\nX-GNOME-Autostart-enabled=true\n",
                     encoding="utf-8")
        return
    raise OSError("starting at sign-in is not supported here")


def disable(which: str) -> None:
    _check(which)
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, NAMES[which])
        except FileNotFoundError:
            pass
        return
    if sys.platform.startswith("linux"):
        try:
            _desktop_file(which).unlink()
        except FileNotFoundError:
            pass


def start_background(which: str) -> None:
    """Start it now, in the background, as the sign-in would (it ends when this person signs out)."""
    kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
                "cwd": str(Path(sys.executable).parent if getattr(sys, "frozen", False)
                           else Path(__file__).resolve().parents[2])}
    if os.name == "nt":
        kw["creationflags"] = (subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
                               | 0x00000008)                       # DETACHED_PROCESS
    else:
        kw["start_new_session"] = True
    subprocess.Popen(command(which), **kw)
