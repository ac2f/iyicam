"""The drawing tools at odd moments: nodes picked before an undo, Esc in the middle of a drag, the same point clicked twice."""
import math

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from iyicam.core import shapes  # noqa: E402
from iyicam.core.document import VectorObject  # noqa: E402


@pytest.fixture
def win(tmp_path, monkeypatch):
    monkeypatch.setenv("IYICAM_HOME", str(tmp_path / "home"))
    from iyicam.gui.app import create_window
    app, w = create_window(["test"], load_plugins=False)
    w.resize(1200, 800)
    w.show()
    w.ctrl.new_project(600, 400, 18)
    w.canvas.zoom_extents()
    w.canvas.settings_snap = False
    yield w
    for c in w.documents():
        c.dirty = False
    w.close()


def mouse(win, kind, p, button=Qt.LeftButton, buttons=None, mods=Qt.AltModifier):
    """A mouse event at a place of the drawing (Alt: nothing clings)."""
    cv = win.canvas
    q = QPointF(cv.world_to_screen(*p))
    held = buttons if buttons is not None else (Qt.NoButton if kind == QEvent.MouseButtonRelease else button)
    QApplication.sendEvent(cv, QMouseEvent(kind, q, QPointF(cv.mapToGlobal(q.toPoint())), button, held, mods))


def click(win, p, mods=Qt.AltModifier):
    mouse(win, QEvent.MouseButtonPress, p, mods=mods)
    mouse(win, QEvent.MouseButtonRelease, p, mods=mods)


def key(win, k, mods=Qt.NoModifier):
    QApplication.sendEvent(win.canvas, QKeyEvent(QEvent.KeyPress, k, mods))


def nodes(o, ci=0):
    return [(round(x, 2), round(y, 2)) for x, y in o.contours[ci].nodes()]


def polygon(win, n=8):
    o = VectorObject([shapes.polygon((300, 200), 120, n)], win.ctrl.layer_id, "P")
    win.ctrl.add_vectors([o])
    win.ctrl.select([o.id])
    win.set_tool("nodes")
    return o.id


def test_nodes_picked_before_an_undo_are_not_the_ones_deleted_after_it(win):
    c = win.ctrl
    oid = polygon(win)
    tool = win.canvas.tool
    tool._apply(oid, 0, lambda q: __import__("iyicam.core.vectorops", fromlist=["x"]).insert_node(q, 0, 0.5), "Insert node")
    first = c.sheet.vector(oid)
    last = nodes(first)[-1]
    click(win, first.contours[0].nodes()[8])
    assert tool.sel == {(oid, 0, 8)}
    c.undo()                                              # (8 nodes again: number 8 is not there, or another one)
    before = nodes(c.sheet.vector(oid))
    key(win, Qt.Key_Delete)
    left = nodes(c.sheet.vector(oid))
    assert left == before or (last in before and left == [p for p in before if p != last])


def test_delete_after_the_vector_with_the_picked_nodes_is_gone(win):
    c = win.ctrl
    oid = polygon(win)
    click(win, c.sheet.vector(oid).contours[0].nodes()[2])
    c.undo()                                              # (the drawing of the vector)
    assert c.sheet.vector(oid) is None
    key(win, Qt.Key_Delete)
    win.canvas.grab()
    c.redo()
    assert len(nodes(c.sheet.vector(oid))) == 8


def test_picked_nodes_after_another_sheet_is_shown(win):
    c = win.ctrl
    oid = polygon(win)
    first = c.sheet.id
    click(win, c.sheet.vector(oid).contours[0].nodes()[2])
    s = c.project.add_sheet(None, 600, 400)
    c.set_sheet(s.id)
    key(win, Qt.Key_Delete)
    c.set_sheet(first)
    assert len(nodes(c.sheet.vector(oid))) == 8


def test_escape_or_another_tool_in_the_middle_of_a_drag_keeps_the_project_in_step(win):
    c = win.ctrl
    for leave in (lambda: key(win, Qt.Key_Escape), lambda: win.set_tool("line")):
        c.new_project(600, 400, 18)
        win.canvas.zoom_extents()
        oid = polygon(win)
        start = nodes(c.sheet.vector(oid))
        c.dirty = False
        steps = len(c.undo_stack._undo)
        a = c.sheet.vector(oid).contours[0].nodes()[2]
        mouse(win, QEvent.MouseButtonPress, a)
        mouse(win, QEvent.MouseMove, (a[0] + 30, a[1] + 10), Qt.NoButton, Qt.LeftButton)
        leave()
        mouse(win, QEvent.MouseMove, (a[0] + 60, a[1] + 10), Qt.NoButton, Qt.LeftButton)
        mouse(win, QEvent.MouseButtonRelease, (a[0] + 60, a[1] + 10))
        now = nodes(c.sheet.vector(oid))
        if now == start:
            assert len(c.undo_stack._undo) == steps
        else:                                             # (kept: then it is a change like any other)
            assert c.dirty and len(c.undo_stack._undo) == steps + 1
            c.undo()
            assert nodes(c.sheet.vector(oid)) == start


def test_undo_in_the_middle_of_a_drag(win):
    c = win.ctrl
    oid = polygon(win)
    start = nodes(c.sheet.vector(oid))
    a = c.sheet.vector(oid).contours[0].nodes()[2]
    steps = len(c.undo_stack._undo)
    mouse(win, QEvent.MouseButtonPress, a)
    mouse(win, QEvent.MouseMove, (a[0] + 30, a[1] + 10), Qt.NoButton, Qt.LeftButton)
    c.undo()
    mouse(win, QEvent.MouseMove, (a[0] + 60, a[1] + 10), Qt.NoButton, Qt.LeftButton)
    mouse(win, QEvent.MouseButtonRelease, (a[0] + 60, a[1] + 10))
    o = c.sheet.vector(oid)
    assert o is not None and nodes(o) == start and len(c.undo_stack._undo) == steps


@pytest.mark.parametrize("pts", [[(100, 100), (100, 100), (200, 200)], [(100, 100), (200, 100), (200, 100)],
                                 [(100, 100), (200, 100), (100, 100)], [(100, 100), (200, 100), (150, 100)],
                                 [(100, 100), (200, 100), (150, 160)], [(100, 100)] * 3])
def test_the_arc_tool_with_the_same_point_twice(win, pts):
    win.set_tool("arc")
    n = len(win.ctrl.sheet.vectors)
    for p in pts:
        mouse(win, QEvent.MouseMove, p, Qt.NoButton, Qt.NoButton)
        win.canvas.grab()
        click(win, p)
        win.canvas.grab()
    for v in win.ctrl.sheet.vectors[n:]:
        assert v.contours[0].length() > 1 and math.isfinite(v.bbox().width)
    win.canvas.tool.cancel()                              # (and the tool goes on)
    for p in ((300, 100), (400, 100), (350, 150)):
        click(win, p)
    assert win.ctrl.sheet.vectors[-1].bbox().xmin >= 250


def test_a_start_set_by_hand_stays_with_its_contour_when_one_before_it_is_cut(win):
    from iyicam.core import vectorops
    c = win.ctrl
    o = VectorObject([shapes.line((100, 300), (500, 300)), shapes.rectangle(100, 100, 80, 60),
                      shapes.rectangle(300, 100, 80, 60)], c.layer_id, "three", locked_starts=[1])
    c.add_vectors([o])
    c.select([o.id])
    win.set_tool("nodes")
    win.canvas.tool._apply(o.id, 0, lambda q: vectorops.break_at(q, 0, 0.5), "Break vector")
    o = c.sheet.vector(o.id)
    assert len(o.contours) == 4 and [o.contours[i].bbox().xmin for i in o.locked_starts] == [100]
    assert o.contours[o.locked_starts[0]].closed
