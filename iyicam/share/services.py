"""The server (``iyicam serve``) and the agent (``iyicam agent``) as services of the computer: they start with it, before
anyone signs in, and start again after a fault.

* **Windows**: a service of the Service Control Manager (``iyiCAM-Agent``, ``iyiCAM-Server``), started automatically, run
  as LocalSystem.  The packaged program runs ``iyicam-cli.exe service-run agent --home <the user folder>`` (from the
  folder it was installed in, ``dist\\iyiCAM`` too); a source checkout runs its Python with
  ``packaging/service_boot.py``.  Installing, removing, starting and stopping need an administrator: the window asks
  for it (the Windows prompt) and runs ``iyicam-cli service ...`` that way.
* **Linux**: a systemd unit (``iyicam-agent``, ``iyicam-server``) that runs as the user who installed it; ``sudo`` (the
  window uses ``pkexec``).

The settings come from ``share.json`` in the user folder of the person who installed the service
(:mod:`iyicam.share.config`): the service is told where that folder is (``--home``), so a service that runs as another
account (LocalSystem) uses the same settings, the same key and the same agent id.  A network drive mapped to a letter
(``Z:``) belongs to a signed-in user and is not seen by a service: share it by its ``\\\\server\\folder`` path.
"""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path

from ..core import paths

WHICH = ("agent", "server")
WIN_NAMES = {"agent": "iyiCAM-Agent", "server": "iyiCAM-Server"}
WIN_TITLES = {"agent": "iyiCAM agent (shares folders with the iyiCAM web app)",
              "server": "iyiCAM server (the iyiCAM web app)"}
UNIT_NAMES = {"agent": "iyicam-agent", "server": "iyicam-server"}
ROOT = Path(__file__).resolve().parents[2]


class ServiceError(Exception):
    pass


class NeedsAdmin(ServiceError):
    pass


def _check(which: str) -> None:
    if which not in WHICH:
        raise ServiceError(f"there is no service '{which}' (agent or server)")


def supported() -> bool:
    return sys.platform == "win32" or sys.platform.startswith("linux")


# -- what the service runs -----------------------------------------------------------------------------------------
def cli_program() -> list[str]:
    """The command line program of this installation: ``iyicam-cli.exe`` beside the packaged program, or this Python."""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        name = "iyicam-cli.exe" if sys.platform == "win32" else "iyicam-cli"
        cli = exe.with_name(name)
        return [str(cli if cli.is_file() else exe)]
    return [sys.executable, "-m", "iyicam"]


def service_command(which: str, home: str | Path | None = None) -> list[str]:
    """What the service runs, as a list of arguments."""
    _check(which)
    home = str(Path(home) if home else paths.user_dir())
    if getattr(sys, "frozen", False):
        return cli_program() + ["service-run", which, "--home", home]
    if sys.platform == "win32":
        # (the python.exe of a venv is a small program that starts the real one: the Service Control Manager would talk
        # to the wrong process. The real Python is run with the folders of the venv given to it.)
        import site
        py = getattr(sys, "_base_executable", None) or sys.executable
        args = [py, str(ROOT / "packaging" / "service_boot.py")]
        for p in [str(ROOT)] + [s for s in site.getsitepackages() if os.path.isdir(s)]:
            args += ["--path", p]
        return args + ["--", "service-run", which, "--home", home]
    return [sys.executable, "-m", "iyicam", "service-run", which, "--home", home]


def _win_cmdline(args: list[str]) -> str:
    return subprocess.list2cmdline(args)


# -- Windows: the Service Control Manager through ctypes ------------------------------------------------------------
if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _adv = ctypes.WinDLL("advapi32", use_last_error=True)
    SC_MANAGER_CONNECT, SC_MANAGER_CREATE_SERVICE = 0x0001, 0x0002
    SERVICE_QUERY_STATUS, SERVICE_START, SERVICE_STOP, SERVICE_CHANGE_CONFIG, DELETE = 0x0004, 0x0010, 0x0020, 0x0002, 0x10000
    SERVICE_QUERY_CONFIG = 0x0001
    SERVICE_WIN32_OWN_PROCESS, SERVICE_AUTO_START, SERVICE_ERROR_NORMAL = 0x10, 0x2, 0x1
    SERVICE_CONTROL_STOP = 0x1
    SERVICE_CONFIG_DESCRIPTION, SERVICE_CONFIG_FAILURE_ACTIONS = 1, 2
    SC_ACTION_RESTART = 1
    ERROR_SERVICE_DOES_NOT_EXIST, ERROR_ACCESS_DENIED, ERROR_SERVICE_EXISTS = 1060, 5, 1073
    ERROR_SERVICE_ALREADY_RUNNING, ERROR_SERVICE_NOT_ACTIVE = 1056, 1062
    STATES = {1: "stopped", 2: "starting", 3: "stopping", 4: "running", 5: "continuing", 6: "pausing", 7: "paused"}

    class SERVICE_STATUS(ctypes.Structure):
        _fields_ = [("dwServiceType", wintypes.DWORD), ("dwCurrentState", wintypes.DWORD),
                    ("dwControlsAccepted", wintypes.DWORD), ("dwWin32ExitCode", wintypes.DWORD),
                    ("dwServiceSpecificExitCode", wintypes.DWORD), ("dwCheckPoint", wintypes.DWORD),
                    ("dwWaitHint", wintypes.DWORD)]

    class SERVICE_DESCRIPTIONW(ctypes.Structure):
        _fields_ = [("lpDescription", wintypes.LPWSTR)]

    class SC_ACTION(ctypes.Structure):
        _fields_ = [("Type", ctypes.c_int), ("Delay", wintypes.DWORD)]

    class SERVICE_FAILURE_ACTIONSW(ctypes.Structure):
        _fields_ = [("dwResetPeriod", wintypes.DWORD), ("lpRebootMsg", wintypes.LPWSTR), ("lpCommand", wintypes.LPWSTR),
                    ("cActions", wintypes.DWORD), ("lpsaActions", ctypes.POINTER(SC_ACTION))]

    _adv.OpenSCManagerW.restype = wintypes.HANDLE
    _adv.OpenSCManagerW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    _adv.OpenServiceW.restype = wintypes.HANDLE
    _adv.OpenServiceW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD]
    _adv.CreateServiceW.restype = wintypes.HANDLE
    _adv.CreateServiceW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPVOID,
                                    wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR]
    _adv.ChangeServiceConfigW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                          wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPVOID, wintypes.LPCWSTR,
                                          wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR]
    _adv.ChangeServiceConfig2W.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID]
    _adv.CloseServiceHandle.argtypes = [wintypes.HANDLE]
    _adv.QueryServiceStatus.argtypes = [wintypes.HANDLE, ctypes.POINTER(SERVICE_STATUS)]
    _adv.StartServiceW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID]
    _adv.ControlService.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(SERVICE_STATUS)]
    _adv.DeleteService.argtypes = [wintypes.HANDLE]

    def _err(what: str) -> ServiceError:
        code = ctypes.get_last_error()
        if code == ERROR_ACCESS_DENIED:
            return NeedsAdmin(f"{what}: an administrator is needed")
        return ServiceError(f"{what}: {ctypes.FormatError(code).strip()} ({code})")

    class _Handle:
        def __init__(self, h):
            self.h = h

        def __enter__(self):
            return self.h

        def __exit__(self, *exc):
            if self.h:
                _adv.CloseServiceHandle(self.h)

    def _manager(access: int) -> _Handle:
        h = _adv.OpenSCManagerW(None, None, access)
        if not h:
            raise _err("the list of services cannot be opened")
        return _Handle(h)

    def _service(mgr, which: str, access: int) -> _Handle | None:
        h = _adv.OpenServiceW(mgr, WIN_NAMES[which], access)
        if not h:
            if ctypes.get_last_error() == ERROR_SERVICE_DOES_NOT_EXIST:
                return None
            raise _err(f"the service {WIN_NAMES[which]} cannot be opened")
        return _Handle(h)

    def _win_status(which: str) -> str:
        with _manager(SC_MANAGER_CONNECT) as m:
            s = _service(m, which, SERVICE_QUERY_STATUS)
            if s is None:
                return "not installed"
            with s as h:
                st = SERVICE_STATUS()
                if not _adv.QueryServiceStatus(h, ctypes.byref(st)):
                    raise _err("the state of the service cannot be read")
                return STATES.get(st.dwCurrentState, "unknown")

    def _win_install(which: str, home: str | None) -> None:
        cmd = _win_cmdline(service_command(which, home))
        with _manager(SC_MANAGER_CONNECT | SC_MANAGER_CREATE_SERVICE) as m:
            s = _service(m, which, SERVICE_CHANGE_CONFIG | SERVICE_QUERY_STATUS)
            if s is None:
                h = _adv.CreateServiceW(m, WIN_NAMES[which], WIN_TITLES[which], SERVICE_CHANGE_CONFIG | SERVICE_START,
                                        SERVICE_WIN32_OWN_PROCESS, SERVICE_AUTO_START, SERVICE_ERROR_NORMAL, cmd,
                                        None, None, None, None, None)
                if not h:
                    raise _err(f"the service {WIN_NAMES[which]} cannot be made")
                s = _Handle(h)
            else:                                   # (installed again: from another folder, for another user folder)
                with s as h0:
                    if not _adv.ChangeServiceConfigW(h0, SERVICE_WIN32_OWN_PROCESS, SERVICE_AUTO_START, SERVICE_ERROR_NORMAL,
                                                     cmd, None, None, None, None, None, WIN_TITLES[which]):
                        raise _err("the service cannot be changed")
                s = _service(m, which, SERVICE_CHANGE_CONFIG | SERVICE_START)
            with s as h:
                desc = SERVICE_DESCRIPTIONW("iyiCAM " + which + ": settings in " + str(Path(home or paths.user_dir()) / "share.json"))
                _adv.ChangeServiceConfig2W(h, SERVICE_CONFIG_DESCRIPTION, ctypes.byref(desc))
                acts = (SC_ACTION * 3)(SC_ACTION(SC_ACTION_RESTART, 5000), SC_ACTION(SC_ACTION_RESTART, 10000),
                                       SC_ACTION(SC_ACTION_RESTART, 30000))
                fa = SERVICE_FAILURE_ACTIONSW(86400, None, None, 3, acts)
                _adv.ChangeServiceConfig2W(h, SERVICE_CONFIG_FAILURE_ACTIONS, ctypes.byref(fa))

    def _win_start(which: str) -> None:
        with _manager(SC_MANAGER_CONNECT) as m:
            s = _service(m, which, SERVICE_START)
            if s is None:
                raise ServiceError(f"the service {WIN_NAMES[which]} is not installed")
            with s as h:
                if not _adv.StartServiceW(h, 0, None) and ctypes.get_last_error() != ERROR_SERVICE_ALREADY_RUNNING:
                    raise _err("the service cannot be started")

    def _win_stop(which: str, wait: float = 20.0) -> None:
        import time
        with _manager(SC_MANAGER_CONNECT) as m:
            s = _service(m, which, SERVICE_STOP | SERVICE_QUERY_STATUS)
            if s is None:
                return
            with s as h:
                st = SERVICE_STATUS()
                if not _adv.ControlService(h, SERVICE_CONTROL_STOP, ctypes.byref(st)):
                    if ctypes.get_last_error() == ERROR_SERVICE_NOT_ACTIVE:
                        return
                    raise _err("the service cannot be stopped")
                end = time.time() + wait
                while time.time() < end:
                    if _adv.QueryServiceStatus(h, ctypes.byref(st)) and st.dwCurrentState == 1:
                        return
                    time.sleep(0.25)

    def _win_remove(which: str) -> None:
        _win_stop(which)
        with _manager(SC_MANAGER_CONNECT) as m:
            s = _service(m, which, DELETE)
            if s is None:
                return
            with s as h:
                if not _adv.DeleteService(h):
                    raise _err("the service cannot be removed")

    def is_admin() -> bool:
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except OSError:
            return False

    def run_elevated(args: list[str], cwd: str | None = None) -> int:
        """``args`` run as an administrator (the Windows prompt); its exit code, or -1 when the prompt was declined."""
        class SHELLEXECUTEINFOW(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
                        ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                        ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
                        ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                        ("dwHotKey", wintypes.DWORD), ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]
        info = SHELLEXECUTEINFOW()
        info.cbSize = ctypes.sizeof(info)
        info.fMask = 0x40 | 0x8000                      # SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NO_CONSOLE
        info.lpVerb, info.lpFile = "runas", args[0]
        info.lpParameters = _win_cmdline(args[1:])
        info.lpDirectory = cwd or str(ROOT)
        info.nShow = 0                                  # (hidden: the result is the exit code and the log)
        if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)):
            return -1
        k32 = ctypes.windll.kernel32
        k32.WaitForSingleObject(info.hProcess, 0xFFFFFFFF)
        code = wintypes.DWORD()
        k32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        k32.CloseHandle(info.hProcess)
        return int(code.value)
else:
    def is_admin() -> bool:
        return hasattr(os, "geteuid") and os.geteuid() == 0

    def run_elevated(args: list[str], cwd: str | None = None) -> int:
        """``args`` run as root through ``pkexec`` (the system's password prompt)."""
        try:
            return subprocess.call(["pkexec"] + args, cwd=cwd or str(ROOT))
        except OSError:
            return -1


# -- Linux: systemd ------------------------------------------------------------------------------------------------
def _unit_path(which: str) -> Path:
    return Path("/etc/systemd/system") / f"{UNIT_NAMES[which]}.service"


def unit_text(which: str, home: str | None = None, user: str | None = None) -> str:
    home = str(Path(home) if home else paths.user_dir())
    user = user or os.environ.get("SUDO_USER") or os.environ.get("PKEXEC_UID_USER") or os.environ.get("USER") or "root"
    cmd = " ".join(shlex.quote(a) for a in service_command(which, home))
    return (f"# made by iyiCAM (iyicam service install {which}); settings in {home}/share.json\n"
            "[Unit]\n"
            f"Description={WIN_TITLES[which]}\n"
            "After=network-online.target\nWants=network-online.target\n\n"
            "[Service]\nType=simple\n"
            f"User={user}\n"
            f"Environment=IYICAM_HOME={home}\nEnvironment=PYTHONUNBUFFERED=1\n"
            f"ExecStart={cmd}\n"
            "Restart=always\nRestartSec=5\n\n"
            "[Install]\nWantedBy=multi-user.target\n")


def _systemctl(*args: str) -> str:
    try:
        r = subprocess.run(["systemctl", *args], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ServiceError(f"systemctl: {exc}") from exc
    if r.returncode != 0 and args[0] not in ("is-active",):
        raise ServiceError((r.stderr or r.stdout or f"systemctl {' '.join(args)} failed").strip())
    return r.stdout.strip()


def _linux_owner(home: str | None) -> str | None:
    """The user the service runs as: the one who asked for it (pkexec and sudo say who), else the owner of the folder."""
    uid = os.environ.get("PKEXEC_UID")
    if uid:
        import pwd
        try:
            return pwd.getpwuid(int(uid)).pw_name
        except (KeyError, ValueError):
            pass
    if os.environ.get("SUDO_USER"):
        return os.environ["SUDO_USER"]
    try:
        import pwd
        return pwd.getpwuid(Path(home or paths.user_dir()).stat().st_uid).pw_name
    except (ImportError, KeyError, OSError):
        return None


# -- the same for both ---------------------------------------------------------------------------------------------
def status(which: str) -> str:
    """``not installed``, ``running``, ``stopped``, ``starting``, ``stopping`` ... or ``not supported``."""
    _check(which)
    if sys.platform == "win32":
        return _win_status(which)
    if sys.platform.startswith("linux"):
        if not _unit_path(which).is_file():
            return "not installed"
        st = _systemctl("is-active", UNIT_NAMES[which]) or "unknown"
        return {"active": "running", "inactive": "stopped", "failed": "stopped", "activating": "starting",
                "deactivating": "stopping"}.get(st, st)
    return "not supported"


def install(which: str, home: str | None = None) -> None:
    """Installs (or installs again, with this program and these settings) and starts the service."""
    _check(which)
    if sys.platform == "win32":
        _win_install(which, home)
        _win_stop(which)                               # (an installed one runs the new command line from now on)
        _win_start(which)
    elif sys.platform.startswith("linux"):
        if not is_admin():
            raise NeedsAdmin("installing a service needs root (sudo)")
        _unit_path(which).write_text(unit_text(which, home, _linux_owner(home)), encoding="utf-8")
        _systemctl("daemon-reload")
        _systemctl("enable", UNIT_NAMES[which])
        _systemctl("restart", UNIT_NAMES[which])
    else:
        raise ServiceError("services are made on Windows and Linux")


def remove(which: str) -> None:
    _check(which)
    if sys.platform == "win32":
        _win_remove(which)
    elif sys.platform.startswith("linux"):
        if not is_admin():
            raise NeedsAdmin("removing a service needs root (sudo)")
        if _unit_path(which).is_file():
            _systemctl("disable", "--now", UNIT_NAMES[which])
            _unit_path(which).unlink()
            _systemctl("daemon-reload")
    else:
        raise ServiceError("services are made on Windows and Linux")


def start(which: str) -> None:
    _check(which)
    if sys.platform == "win32":
        _win_start(which)
    else:
        if not is_admin():
            raise NeedsAdmin("starting a service needs root (sudo)")
        _systemctl("start", UNIT_NAMES[which])


def stop(which: str) -> None:
    _check(which)
    if sys.platform == "win32":
        _win_stop(which)
    else:
        if not is_admin():
            raise NeedsAdmin("stopping a service needs root (sudo)")
        _systemctl("stop", UNIT_NAMES[which])


def restart(which: str) -> None:
    stop(which)
    start(which)


def elevated_service(action: str, which: str) -> tuple[int, str]:
    """``iyicam-cli service <action> <which>`` as an administrator (what the window does); ``(exit code, its log)``."""
    log = paths.user_dir() / "service.log"
    try:
        log.unlink()
    except OSError:
        pass
    args = cli_program() + ["service", action, which, "--home", str(paths.user_dir()), "--log", str(log)]
    code = run_elevated(args)
    try:
        text = log.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        text = ""
    if code == -1 and not text:
        text = "the administrator prompt was declined"
    return code, text
