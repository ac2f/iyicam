import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Never the settings of the person at this computer: each test has a folder of its own (``isolated_home``), and what runs outside
# a test (a window of a failed test, closed after it) comes here.
os.environ["IYICAM_HOME"] = tempfile.mkdtemp(prefix="iyicam-tests-")
atexit.register(shutil.rmtree, os.environ["IYICAM_HOME"], True)

from iyicam.builtins import ensure_registered  # noqa: E402
from iyicam.core.document import Project, Selection, ToolpathDef, VectorObject  # noqa: E402
from iyicam.core.tooling import Tool  # noqa: E402

ensure_registered()

if os.environ.get("IYICAM_TEST_LANG"):     # (the whole suite with the window in another language: IYICAM_TEST_LANG=tr)
    from PySide6.QtWidgets import QApplication  # noqa: E402
    _app = QApplication.instance() or QApplication([])
    from iyicam.gui import i18n_qt  # noqa: E402
    i18n_qt.install(os.environ["IYICAM_TEST_LANG"])


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("IYICAM_HOME", str(tmp_path / "home"))
    # (the jobs beside a drawing are those of this test: never the projects other tests saved in the folders beside it)
    from iyicam.cam import jobhistory
    files = jobhistory.files
    monkeypatch.setattr(jobhistory, "files", lambda *a, **k: [f for f in files(*a, **k) if f.startswith(str(tmp_path))])


def end_mill(d=6.0, **kw) -> Tool:
    base = dict(name=f"EM{d}", type="end_mill", diameter=d, number=1, stepdown=3.0, stepover=d * 0.4,
                feed_rate=3000, plunge_rate=1000, spindle_speed=18000)
    base.update(kw)
    return Tool(**base)


def vbit(angle=90.0, d=20.0, **kw) -> Tool:
    base = dict(name=f"V{angle}", type="v_bit", diameter=d, angle=angle, number=2, stepdown=5.0,
                stepover=0.5, feed_rate=2000, plunge_rate=800)
    base.update(kw)
    return Tool(**base)


def make_project(contours_list, thickness=18.0, size=(600.0, 400.0)):
    p = Project("t")
    p.material.thickness = thickness
    s = p.sheets[0]
    s.width, s.height = size
    objs = []
    for cs in contours_list:
        cs = cs if isinstance(cs, list) else [cs]
        o = VectorObject(cs, p.layers[0].id)
        s.vectors.append(o)
        objs.append(o)
    return p, s, objs


def add_tp(p, op, tool, params, objs) -> ToolpathDef:
    t = ToolpathDef(op, op, tool, params, Selection("vectors", [o.id for o in objs]))
    p.toolpaths.append(t)
    return t


@pytest.fixture(autouse=True, scope="module")
def windows_let_go():
    """The windows the tests of a file closed and left behind are let go of: each has some 600 widgets, and every later theme or
    new window had to visit them all (ten thousand at the end of a run)."""
    yield
    if "iyicam.gui.main_window" not in sys.modules:
        return
    from gui_robot import release
    from PySide6.QtWidgets import QApplication
    from shiboken6 import isValid
    from iyicam.gui.main_window import MainWindow
    if QApplication.instance() is not None:
        for w in QApplication.topLevelWidgets():
            if isValid(w) and isinstance(w, MainWindow) and not w.isVisible():   # (letting go of one may take another along)
                release(w)
