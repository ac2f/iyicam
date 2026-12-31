"""Letters cut out of a panel start just before the part of their shape that goes in (the bottom of a G, the right side of
a U cut counter-clockwise), and the Save G-code window says the files are saved and does not save them twice."""
import pytest

from conftest import add_tp, end_mill, make_project
from iyicam.builtins import ensure_registered
from iyicam.cam.job import compute_toolpath
from iyicam.cam.moves import Feed
from iyicam.cam.pathutil import PathWalker
from iyicam.cam.startpoints import inward_start
from iyicam.core import shapes
from iyicam.core.registry import REGISTRY

ensure_registered(REGISTRY)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("IYICAM_HOME", str(tmp_path / "home"))


def letter_u(x=0.0, y=0.0, w=80.0, h=100.0, t=20.0):
    """A U (counter-clockwise)."""
    return shapes.polyline([(x, y), (x + w, y), (x + w, y + h), (x + w - t, y + h), (x + w - t, y + t), (x + t, y + t),
                            (x + t, y + h), (x, y + h)], closed=True)


def letter_g(x=0.0, y=0.0, s=100.0, t=18.0):
    """A square G (counter-clockwise): open on the right, its bar going in at half height."""
    k = s / 100.0
    pts = [(0, 0), (100, 0), (100, 55), (45, 55), (45, 55 - t), (100 - t, 55 - t), (100 - t, t), (t, t), (t, 100 - t),
           (100, 100 - t), (100, 100), (0, 100)]
    return shapes.polyline([(x + px * k, y + py * k) for px, py in pts], closed=True)


def where(c, s):
    b = c.bbox()
    x, y = PathWalker(c.segs, True).point_at(s)
    return (x - b.xmin) / b.width, (y - b.ymin) / b.height


def test_the_start_is_just_before_the_part_that_goes_in():
    u = letter_u()
    fx, fy = where(u, inward_start(PathWalker(u.segs, True), 2.0))
    assert fx > 0.99 and 0.2 < fy < 0.8                               # (on the right side of the U)
    g = letter_g()
    fx, fy = where(g, inward_start(PathWalker(g.segs, True), 2.0))
    assert fy < 0.01 and fx > 0.3                                     # (on the bottom of the G)
    sq = shapes.rectangle(0, 0, 50, 50)
    assert inward_start(PathWalker(sq.segs, True), 2.0) is None        # (nothing goes in)


def test_a_letter_cut_out_of_a_panel_starts_before_its_inward_part():
    p, s, objs = make_project([letter_u(100, 100)], size=(400, 300))
    t = add_tp(p, "profile", end_mill(6), {"through": True, "side": "inside", "start_mode": "inward"}, objs)
    res = compute_toolpath(p, t, s)
    first = next(m for m in res.toolpaths[0].moves if isinstance(m, Feed))
    # the plunge is on the right side of the U (inside it by the tool radius), between its foot and the top of its arm
    assert 170 < first.x < 180 and 125 < first.y < 190, (first.x, first.y)


def test_the_gcode_window_says_it_saved_and_does_not_save_twice(tmp_path):
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from iyicam.gui.app import create_window
    from iyicam.gui.dialogs import ExportDialog
    app, w = create_window(["test"], load_plugins=False)
    c = w.ctrl
    c.settings.auto_recalculate = False
    p, s, objs = make_project([shapes.rectangle(10, 10, 100, 60)], size=(600, 400))
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    c.project.sheets, c.project.layers, c.project.toolpaths = p.sheets, p.layers, p.toolpaths
    c.set_sheet(p.sheets[0].id)
    c.recalculate()
    dlg = ExportDialog(c, w, only={t.id})
    dlg.folder.setText(str(tmp_path / "out"))
    dlg.save()
    box = dlg.saved_notice
    assert isinstance(box, QMessageBox) and box.isVisible() and "1" in box.text()
    assert not dlg.save_button.isEnabled()                            # (a second press does nothing)
    files = list((tmp_path / "out").rglob("*.*"))
    assert len(files) == 1
    box.done(QMessageBox.Ok)
    import time
    end = time.time() + 0.6
    while time.time() < end:
        QApplication.processEvents()
    assert not dlg.chosen() and not dlg.save_button.isEnabled()       # (what was saved is not ticked any more)
    dlg._tick(lambda x: x.id == t.id)
    assert dlg.save_button.isEnabled()
    dlg.close()
    c.dirty = False
    w.close()
    QApplication.processEvents()
