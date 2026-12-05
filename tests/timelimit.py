"""A time limit for a piece of a test that must not run for minutes (a fuzzed job that hangs is a fault).

On POSIX the alarm signal stops it; Windows has no such signal, so a timer raises the exception in the thread that
runs the piece (when it next runs Python code)."""
from __future__ import annotations

import ctypes
import signal
import threading
from contextlib import contextmanager


@contextmanager
def time_limit(seconds: float, exc: type[BaseException]):
    if hasattr(signal, "SIGALRM") and threading.current_thread() is threading.main_thread():
        def ring(*_):
            raise exc()
        old = signal.signal(signal.SIGALRM, ring)
        signal.setitimer(signal.ITIMER_REAL, seconds)
        try:
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, old)
        return
    tid = threading.get_ident()
    done = threading.Event()

    def ring():
        if not done.is_set():
            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(tid), ctypes.py_object(exc))
    timer = threading.Timer(seconds, ring)
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        done.set()
        timer.cancel()
