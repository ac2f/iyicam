"""Garbage is collected in the thread of the interface only.

Python looks for objects that hold on to one another and to nothing else ("garbage") now and then, in whatever thread happens to
make the next object.  In the thread of a calculation that takes away windows and timers of the interface that are no longer
used, and Qt does not allow that outside its own thread: the program was gone at once when it was just drawing one of them.
So Python's own collecting is off while a thread of the interface runs, and a timer here does it instead, in the right thread."""
from __future__ import annotations

import gc
import threading
import time

from PySide6.QtCore import QTimer

EVERY = 100          # ms between two looks
ALL_EVERY = 30.0     # s between two looks at everything (it takes a moment in a big project; the young ones are looked at each time)

_threads: list[threading.Thread] = []
_timer: QTimer | None = None
_was_on = True
_last_all = 0.0


def start(thread: threading.Thread) -> None:
    """Start a thread of the interface (called in the thread of the interface, instead of ``thread.start()``)."""
    global _timer, _was_on, _last_all
    if not _threads:
        _was_on = gc.isenabled()
        _last_all = time.monotonic()
        gc.disable()
    try:
        thread.start()
    except BaseException:
        look()
        raise
    _threads.append(thread)
    if _timer is None:
        _timer = QTimer()
        _timer.timeout.connect(look)
    _timer.start(EVERY)


def look() -> None:
    """Collect what there is to collect; back to Python's own way when the last thread is over."""
    global _last_all
    _threads[:] = [t for t in _threads if t.is_alive()]
    if not _threads:
        if _timer is not None:
            _timer.stop()
        if _was_on:
            gc.enable()
        return
    limit = gc.get_threshold()[0]
    if limit and gc.get_count()[0] > limit:
        everything = time.monotonic() - _last_all > ALL_EVERY
        gc.collect(2 if everything else 1)
        if everything:
            _last_all = time.monotonic()
