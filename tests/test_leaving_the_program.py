"""The end of the program (``gui.app.leave``): Qt is not taken down object by object (it crashed there after long sessions)."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PROGRAM = """
import atexit, sys, threading, time
from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication, QWidget
from iyicam.gui.app import leave
app = QApplication([])
def say(text):
    print(text, flush=True)
kept = QObject()
kept.destroyed.connect(lambda *a: say("QT TAKEN DOWN"))
window = QWidget()
window.show()
atexit.register(say, "the end of a library")
def work():
    time.sleep(0.3)
    say("a thread done")
threading.Thread(target=work).start()
leave({code})
say("NOT REACHED")
"""


def run(code):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(ROOT))
    return subprocess.run([sys.executable, "-c", PROGRAM.replace("{code}", str(code))], env=env, capture_output=True, text=True,
                          timeout=120)


def test_qt_is_not_taken_down_but_everything_else_ends_in_order():
    r = run(0)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split("\n")[:-1] == ["a thread done", "the end of a library"]


def test_the_exit_code_is_handed_on():
    assert run(3).returncode == 3
