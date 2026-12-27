"""Windows and timers that are no longer used are taken away in the thread of the interface, never in the one of a calculation:
Qt does not allow it, and the program was gone at once when it happened at a bad moment ("access violation", garbage
collecting in the thread of ``run_busy``)."""
import gc
import threading
import time

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QProgressDialog  # noqa: E402

from iyicam.gui import collector  # noqa: E402
from iyicam.gui.busy import run_busy  # noqa: E402


class Window(QDialog):
    """A window that holds on to itself, as most of them do (a signal connected to its own method)."""

    def __init__(self, where):
        super().__init__()
        self.me = self
        self.destroyed.connect(lambda *_: where.append(threading.get_ident()), Qt.DirectConnection)


@pytest.fixture
def app():
    yield QApplication.instance() or QApplication([])
    assert gc.isenabled()


def allocate(seconds):
    """A calculation that makes enough objects for Python to collect garbage many times."""
    t = time.perf_counter()
    kept = []
    while time.perf_counter() - t < seconds:
        kept = [[i, [i]] for i in range(5000)]
        for a in kept[:200]:
            a.append(a)
    return len(kept)


def test_what_is_thrown_away_during_a_calculation_goes_in_the_thread_of_the_interface(app):
    where, seen = [], []
    gc.collect()
    timer = QTimer()

    def throw_away():
        for _ in range(3):
            Window(where)
        seen.append(gc.isenabled())
    timer.timeout.connect(throw_away)
    timer.start(20)
    run_busy(lambda: allocate(1.5), delay=99)
    timer.stop()
    during = len(where)
    gc.collect()
    assert seen and not any(seen)                       # (Python itself collects nothing meanwhile: it would do it anywhere)
    assert during, "nothing was collected during the calculation: a long nesting would fill the memory"
    assert set(where) == {threading.get_ident()}


def test_every_thread_the_interface_starts_is_looked_after(app):
    from iyicam.gui.dialogs import run_in_thread
    seen = []
    run_in_thread(lambda: seen.append(gc.isenabled()), QProgressDialog(), {"k": 0, "n": 0, "cancel": threading.Event()})
    assert seen == [False]
    # two at once: until the last is over
    go = threading.Event()
    a, b = threading.Thread(target=go.wait), threading.Thread(target=time.sleep, args=(0.05,))
    collector.start(a)
    collector.start(b)
    b.join()
    collector.look()
    assert not gc.isenabled()
    go.set()
    a.join()
    for _ in range(100):                                # (nobody asks: it finds out by itself)
        app.processEvents()
        if gc.isenabled():
            break
        time.sleep(0.02)
    assert gc.isenabled()


def test_a_thread_that_does_not_start_changes_nothing(app):
    t = threading.Thread(target=int)
    t.start()
    t.join()
    with pytest.raises(RuntimeError):
        collector.start(t)
    assert gc.isenabled()


def test_no_thread_of_the_interface_is_started_on_its_own():
    from pathlib import Path
    import iyicam.gui
    for f in Path(iyicam.gui.__file__).parent.glob("*.py"):
        if f.name == "collector.py":
            continue
        text = f.read_text(encoding="utf-8")
        for name in ("worker", "job", "t", "thread"):
            assert f" {name}.start()" not in text, f"{f.name}: collector.start({name})"
