"""The first look at a drawing that came in: what is said, what is offered, and that it never stands in the way."""
import pytest

from iyicam.cam import drawcheck
from iyicam.core import shapes
from iyicam.core.document import Project, Tool, VectorObject
from iyicam.core.geom import Contour


def drawing(*contours, layer=None):
    p = Project()
    s = p.sheets[0] if p.sheets else p.add_sheet(None, 1000, 1000)
    s.vectors = [VectorObject([c], (layer or p.layers[0]).id) for c in contours]
    return p, s


def kinds(p, s, d=4.0):
    return {c.kind: c.vectors for c in drawcheck.run(p, s, None, Tool(diameter=d))}


def test_a_good_drawing_says_nothing():
    p, s = drawing(shapes.rectangle(0, 0, 100, 100), shapes.circle((50, 50), 20), shapes.rectangle(110, 0, 50, 50))
    assert kinds(p, s) == {}


def test_each_fault_is_found_with_its_vectors():
    p, s = drawing(shapes.rectangle(0, 0, 100, 100), shapes.rectangle(0, 0, 100, 100),      # a copy
                   shapes.rectangle(102, 0, 50, 50),                                       # 2 mm beside the first
                   shapes.circle((50, 50), 1.5),                                           # a hole of 3 mm
                   shapes.polyline([(300, 0), (400, 0), (400, 100), (300, 0.2)]),          # nearly closed
                   shapes.line((500, 0), (600, 0)))
    v = [o.id for o in s.vectors]
    got = kinds(p, s)
    assert got == {"copies": [v[1]], "gaps": [v[4]], "open": [v[5]], "tight": [v[0], v[2]], "narrow": [v[3]]}
    p, s = drawing(shapes.rectangle(0, 0, 100, 100), shapes.rectangle(50, 50, 100, 100))
    assert set(kinds(p, s)) == {"overlap"}


def test_waste_screw_holes_and_locked_layers_are_no_part_of_it():
    p, s = drawing(shapes.rectangle(0, 0, 100, 100), shapes.rectangle(50, 50, 100, 100))
    lay = p.add_layer("Other")
    s.vectors[1].layer_id = lay.id
    lay.locked = True
    assert kinds(p, s) == {}


def test_a_line_with_nothing_in_it_and_an_empty_sheet():
    p, s = drawing(Contour([], False))
    assert kinds(p, s) == {}
    s.vectors = []
    assert kinds(p, s) == {}


@pytest.fixture
def win(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from gui_robot import rwin_gen
    gen = rwin_gen(tmp_path, monkeypatch)
    w, _robot = next(gen)
    yield w
    gen.close()


def dxf(tmp_path, *contours, name="a.dxf"):
    from iyicam.formats.dxf import export_dxf
    p, s = drawing(*contours)
    export_dxf(tmp_path / name, p, s)
    return str(tmp_path / name)


OPTS = {"units": "1", "join": 0.0, "keep_layers": True, "center": False}


def spin(ms=0):
    from PySide6.QtCore import QEventLoop, QTimer
    loop = QEventLoop()                              # (as the program runs: QTest.qWait lets no other thread work)
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def read(win):
    """The jobs of before are read."""
    for _ in range(200):
        if win.drawing_check is None or not win.drawing_check.reading:
            break
        spin(20)
    spin(10)


def test_the_window_comes_offers_and_goes(win, tmp_path):
    box = shapes.rectangle(0, 0, 100, 100)
    f = dxf(tmp_path, box, box, shapes.polyline([(300, 0), (400, 0), (400, 100), (300, 0.2)]))
    win.import_vectors(f, OPTS)
    w, c = win.drawing_check, win.ctrl
    assert w is not None and w.isVisible() and not w.isModal()
    assert [r.check.kind for r in w.list.rows] == ["copies", "gaps"]
    w.list.rows[0].clicked.emit()
    assert c.selection == w.list.rows[0].check.vectors
    n = len(c.undo_stack._undo)
    w.list.rows[0].button.click()
    assert len(c.sheet.vectors) == 2 and len(c.undo_stack._undo) == n + 1
    assert [r.check.kind for r in w.list.rows] == ["gaps"]
    w.list.rows[0].button.click()
    assert all(o.closed for o in c.sheet.vectors)
    read(win)
    assert win.drawing_check is None                 # (nothing left: it is gone)
    c.undo()
    c.undo()
    spin(350)
    assert len(c.sheet.vectors) == 3


def test_a_good_drawing_opens_no_window_and_an_edit_by_hand_closes_it(win, tmp_path):
    win.import_vectors(dxf(tmp_path, shapes.rectangle(0, 0, 100, 100)), OPTS)
    assert not win.drawing_check.isVisible()
    read(win)
    assert win.drawing_check is None
    win.import_vectors(dxf(tmp_path, shapes.line((500, 0), (600, 0)), name="b.dxf"), OPTS)
    assert win.drawing_check is not None
    read(win)
    win.ctrl.delete_selection()
    spin(400)
    assert win.drawing_check is None


def test_several_files_make_one_list_and_another_tab_hides_it(win, tmp_path):
    win.import_vectors(dxf(tmp_path, shapes.line((500, 0), (600, 0))), OPTS)
    win.import_vectors(dxf(tmp_path, shapes.line((500, 50), (600, 50)), name="b.dxf"), OPTS)
    spin(10)
    w = win.drawing_check
    assert [len(r.check.vectors) for r in w.list.rows] == [2]
    first = win.tabs.currentIndex()
    win._new_tab()
    assert not w.isVisible()
    win.tabs.setCurrentIndex(first)
    assert w.isVisible()
    win.ctrl.new_project(600, 400, 18)
    spin(10)
    assert win.drawing_check is None
