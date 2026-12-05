"""A Windows service in plain Python (ctypes): what the Service Control Manager expects of the program it starts.

:func:`dispatch` hands the main thread to the Service Control Manager; it calls ``main`` on a thread of its own, says
"running", and on Stop (or the computer shutting down) calls ``on_stop`` and says "stopped" when ``main`` returned (or
after :data:`STOP_WAIT` seconds, when the process ends anyway).  A program started from a command line, not by the
manager, gets ``False`` back at once and runs ``main`` itself.
"""
from __future__ import annotations

import ctypes
import os
import threading
from ctypes import wintypes
from typing import Callable

SERVICE_WIN32_OWN_PROCESS = 0x10
STOPPED, START_PENDING, STOP_PENDING, RUNNING = 1, 2, 3, 4
ACCEPT_STOP, ACCEPT_SHUTDOWN = 0x1, 0x4
CONTROL_STOP, CONTROL_INTERROGATE, CONTROL_SHUTDOWN = 1, 4, 5
NO_SERVICE_CONTROLLER = 1063            # ERROR_FAILED_SERVICE_CONTROLLER_CONNECT: not started as a service
STOP_WAIT = 8.0


class SERVICE_STATUS(ctypes.Structure):
    _fields_ = [("dwServiceType", wintypes.DWORD), ("dwCurrentState", wintypes.DWORD),
                ("dwControlsAccepted", wintypes.DWORD), ("dwWin32ExitCode", wintypes.DWORD),
                ("dwServiceSpecificExitCode", wintypes.DWORD), ("dwCheckPoint", wintypes.DWORD),
                ("dwWaitHint", wintypes.DWORD)]


SERVICE_MAIN = ctypes.WINFUNCTYPE(None, wintypes.DWORD, ctypes.POINTER(wintypes.LPWSTR))
HANDLER_EX = ctypes.WINFUNCTYPE(wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID)


class SERVICE_TABLE_ENTRYW(ctypes.Structure):
    _fields_ = [("lpServiceName", wintypes.LPWSTR), ("lpServiceProc", SERVICE_MAIN)]


_keep: list = []                         # (the callbacks must outlive the call that registered them)


def dispatch(name: str, main: Callable[[], None], on_stop: Callable[[], None]) -> bool:
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    adv.RegisterServiceCtrlHandlerExW.restype = wintypes.HANDLE
    adv.RegisterServiceCtrlHandlerExW.argtypes = [wintypes.LPCWSTR, HANDLER_EX, wintypes.LPVOID]
    adv.SetServiceStatus.argtypes = [wintypes.HANDLE, ctypes.POINTER(SERVICE_STATUS)]
    adv.StartServiceCtrlDispatcherW.argtypes = [ctypes.POINTER(SERVICE_TABLE_ENTRYW)]

    state = {"h": None, "checkpoint": 0}
    status = SERVICE_STATUS(SERVICE_WIN32_OWN_PROCESS, START_PENDING, 0, 0, 0, 0, 5000)
    done = threading.Event()
    lock = threading.Lock()

    def report(current: int, wait_ms: int = 0, exit_code: int = 0) -> None:
        with lock:
            if state["h"] is None:
                return
            status.dwCurrentState = current
            status.dwControlsAccepted = 0 if current in (START_PENDING, STOP_PENDING, STOPPED) else ACCEPT_STOP | ACCEPT_SHUTDOWN
            status.dwWin32ExitCode = exit_code
            status.dwWaitHint = wait_ms
            state["checkpoint"] = 0 if current in (RUNNING, STOPPED) else state["checkpoint"] + 1
            status.dwCheckPoint = state["checkpoint"]
            adv.SetServiceStatus(state["h"], ctypes.byref(status))

    def stopping() -> None:
        try:
            on_stop()
        except Exception:                # noqa: BLE001
            pass
        if not done.wait(STOP_WAIT):     # (main is stuck, e.g. in a network call: the process ends anyway)
            report(STOPPED)
            os._exit(0)

    def handler(control, _event, _data, _ctx):
        if control in (CONTROL_STOP, CONTROL_SHUTDOWN):
            report(STOP_PENDING, int(STOP_WAIT * 1000) + 2000)
            threading.Thread(target=stopping, daemon=True).start()
            return 0
        if control == CONTROL_INTERROGATE:
            return 0
        return 120                       # ERROR_CALL_NOT_IMPLEMENTED

    def service_main(_argc, _argv):
        cb = HANDLER_EX(handler)
        _keep.append(cb)
        state["h"] = adv.RegisterServiceCtrlHandlerExW(name, cb, None)
        report(RUNNING)
        code = 0
        try:
            main()
        except BaseException:            # noqa: BLE001  (said in the log by main; the manager restarts the service)
            code = 1066                  # ERROR_SERVICE_SPECIFIC_ERROR
        finally:
            done.set()
            report(STOPPED, exit_code=code)

    main_cb = SERVICE_MAIN(service_main)
    _keep.append(main_cb)
    table = (SERVICE_TABLE_ENTRYW * 2)(SERVICE_TABLE_ENTRYW(name, main_cb), SERVICE_TABLE_ENTRYW(None, SERVICE_MAIN()))
    if adv.StartServiceCtrlDispatcherW(table):
        return True
    if ctypes.get_last_error() == NO_SERVICE_CONTROLLER:
        return False
    raise OSError(ctypes.get_last_error(), "StartServiceCtrlDispatcherW failed")
