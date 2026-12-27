"""The end of the program: the window closed, what is registered for the end done, and the process gone without a crash."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtWidgets")

SCRIPT = """
import atexit, sys, threading, time
import iyicam.gui.legal_dialog as legal
legal.ensure_accepted = lambda *a: True
from PySide6.QtCore import QTimer
from iyicam import __main__ as entry
from iyicam.gui import app as gui
make = gui.create_window
def create(*a, **k):
    app, win = make(*a, **k)
    keep.append(win)
    QTimer.singleShot(300, win.close)
    return app, win
keep = []
gui.create_window = create
atexit.register(lambda: print("at the end", flush=False))
def late():
    time.sleep(1.5)
    print("a thread was waited for", flush=False)
threading.Thread(target=late).start()
sys.argv = ["iyicam", "--no-splash"]
entry.main()
print("Python goes on")
"""


def test_the_closed_program_ends_at_once_with_all_done(tmp_path):
    env = {**os.environ, "IYICAM_HOME": str(tmp_path), "QT_QPA_PLATFORM": "offscreen",
           "PYTHONPATH": str(Path(__file__).resolve().parent.parent)}
    r = subprocess.run([sys.executable, "-c", SCRIPT], env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    assert "a thread was waited for" in r.stdout and "at the end" in r.stdout
    assert "Python goes on" not in r.stdout                  # (nothing of Python is taken down with the windows still there)
    assert (tmp_path / "settings.json").is_file()
    log = tmp_path / "error.log"
    assert not log.exists() or not log.read_text(encoding="utf-8")
