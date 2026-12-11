"""Work with many vectors: the picture of the drawing is kept while only the pointer moves (and is never an old one), what is
worked out of a contour is remembered until it changes; Shift takes out what is selected; the toolpath window has the cut
order strategy, and a changed name makes a new toolpath."""
import copy
import pickle

import pytest

from iyicam.core import shapes
from iyicam.core.document import Project, VectorObject, contour_to_dict
from iyicam.core.geom import Line, Transform
from iyicam.core.undo import UndoStack

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402

from gui_robot import process, rwin_gen  # noqa: E402


@pytest.fixture
def rw(tmp_path, monkeypatch):
    yield from rwin_gen(tmp_path, monkeypatch)


def rects(win, n=3, at=20):
    c = win.ctrl
    objs = [VectorObject([shapes.rectangle(at + 60 * i, 20, 40, 40)], c.layer_id, "") for i in range(n)]
    c.add_vectors(objs, "Draw", select=False)
    win.canvas.zoom_extents()
    process()
    return [o.id for o in objs]


def mouse(cv, kind, x, y, mods=Qt.NoModifier):
    q = cv.world_to_screen(x, y)
    b = Qt.NoButton if kind == QEvent.MouseMove else Qt.LeftButton
    ev = QMouseEvent(kind, q, QPointF(cv.mapToGlobal(q)), b, Qt.NoButton if kind == QEvent.MouseButtonRelease else Qt.LeftButton, mods)
    {QEvent.MouseButtonPress: cv.mousePressEvent, QEvent.MouseButtonRelease: cv.mouseReleaseEvent,
     QEvent.MouseMove: cv.mouseMoveEvent}[kind](ev)


def click(cv, x, y, mods=Qt.NoModifier):
    mouse(cv, QEvent.MouseButtonPress, x, y, mods)
    mouse(cv, QEvent.MouseButtonRelease, x, y, mods)
    process()


def band(cv, a, b, mods=Qt.NoModifier):
    mouse(cv, QEvent.MouseButtonPress, *a, mods)
    mouse(cv, QEvent.MouseMove, *b, mods)
    mouse(cv, QEvent.MouseButtonRelease, *b, mods)
    process()


def test_what_a_contour_remembers_goes_when_it_changes():
    c = shapes.rectangle(0, 0, 10, 10)
    d = contour_to_dict(c)
    assert contour_to_dict(c) is d and c.bbox().xmax == 10 and c.length() == pytest.approx(40)
    c.bbox().add_point((99, 99))                           # (a box that is changed by its user is the user's own)
    assert c.bbox().xmax == 10
    c.segs[0] = Line(c.segs[0].a, (50.0, 0.0))
    assert contour_to_dict(c) is not d and c.bbox().xmax == 50
    for k in (copy.deepcopy(c), pickle.loads(pickle.dumps(c)), c.copy()):
        assert contour_to_dict(k) == contour_to_dict(c)


def test_undo_takes_back_moves_with_remembered_contours():
    p = Project()
    v = VectorObject([shapes.rectangle(0, 0, 10, 10)], p.layers[0].id, "")
    p.sheets[0].vectors.append(v)
    u = UndoStack()
    for _ in range(3):
        u.checkpoint(p, "Move")
        p.sheets[0].vectors[0].transform(Transform.translate(5, 0))
        assert not u.unchanged(p)
    for x in (10, 5, 0):
        u.undo(p)
        assert p.sheets[0].vectors[0].bbox().xmin == pytest.approx(x)


def test_shift_click_adds_and_takes_out(rw):
    win, _ = rw
    ids = rects(win)
    cv, c = win.canvas, win.ctrl
    click(cv, 20, 35)
    click(cv, 80, 35, Qt.ShiftModifier)
    assert c.selection == ids[:2]
    click(cv, 20, 35, Qt.ShiftModifier)
    assert c.selection == [ids[1]]
    # a box with Shift: adds; round nothing but selected ones: takes them out
    band(cv, (5, -20), (190, 70), Qt.ShiftModifier)
    assert set(c.selection) == set(ids)
    band(cv, (5, -20), (130, 70), Qt.ShiftModifier)
    assert c.selection == [ids[2]]


def test_shift_drag_still_moves_the_selection_straight(rw):
    win, _ = rw
    ids = rects(win)
    c = win.ctrl
    c.settings.snap_objects = c.settings.snap_grid = False
    c.select(ids[:1])
    band(win.canvas, (20, 35), (20, 135), Qt.ShiftModifier)
    assert c.selection == ids[:1]
    b = c.sheet.vector(ids[0]).bbox()
    assert b.xmin == pytest.approx(20) and b.ymin > 60


def test_the_kept_picture_is_never_an_old_one(rw, monkeypatch):
    win, _ = rw
    ids = rects(win)
    cv, c = win.canvas, win.ctrl
    drawn = []
    real = cv._paint_base
    monkeypatch.setattr(cv, "_paint_base", lambda *a: (drawn.append(1), real(*a)))
    cv.update()
    cv.grab()
    drawn.clear()
    plain = cv.grab().toImage()
    mouse(cv, QEvent.MouseMove, 20, 35)
    hovered = cv.grab().toImage()
    assert not drawn and cv.hover_id == ids[0] and hovered != plain          # (the hovered vector shows, the rest is not drawn again)

    def changed(f):
        before = cv.grab().toImage()
        drawn.clear()
        f()
        after = cv.grab().toImage()
        assert drawn and after != before

    changed(lambda: c.select(ids[1:2]))
    changed(lambda: c.transform_selection(Transform.translate(0, 70)))
    changed(c.undo)
    changed(lambda: (cv.zoom_by(1.5), setattr(cv, "_zoomed_at", 0.0)))     # (the wheel stopped)
    changed(lambda: rects(win, 1, at=220))

    def hide():
        with c.edit("Hide", geometry=False):
            c.layer.visible = False
    changed(hide)


def test_a_zoomed_view_is_shown_moved_along_and_then_drawn_tile_by_tile(rw):
    """While the wheel turns the picture of before stands in, moved along; then the tiles are drawn a few at a time with
    the program free in between, the middle of the view first (it drew all of it at once, a second or more with many
    vectors, and nothing answered meanwhile)."""
    win, _ = rw
    rects(win, 40)
    cv = win.canvas
    cv.grab()
    assert cv._frame is not None and not cv._missing
    cv.zoom_by(1.3)
    cv.grab()
    assert cv._missing and cv._work.isActive()               # (just zoomed: nothing drawn yet, the picture of before stands in)
    cv._zoomed_at = 0.0
    cv.ROUND_MS = 1e-9                                       # (one tile per round)
    rounds = 0
    while cv._missing and rounds < 100:
        cv.grab()
        rounds += 1
    assert not cv._missing and rounds > 1


def test_panning_back_puts_up_the_tiles_kept(rw, monkeypatch):
    win, _ = rw
    rects(win, 40)
    cv = win.canvas
    cv.grab()
    drawn = []
    real = cv._paint_base
    monkeypatch.setattr(cv, "_paint_base", lambda *a: (drawn.append(1), real(*a)))
    cx = cv.cx
    cv.cx += 700 / cv.scale
    cv._view_moved()
    for _ in range(20):
        cv.grab()
    assert drawn                                             # (what came into view)
    drawn.clear()
    cv.cx = cx
    cv._view_moved()
    cv.grab()
    assert not drawn and not cv._missing                     # (all of it was kept)


def test_a_big_selection_is_dragged_as_a_picture(rw, monkeypatch):
    from iyicam.core.geom import Transform
    win, _ = rw
    ids = rects(win, 80)
    cv, c = win.canvas, win.ctrl
    c.select(ids)
    process()
    cv.tool.preview = Transform.translate(5, 5)
    before = cv.grab().toImage()
    assert cv._sel_pic is not None
    monkeypatch.setattr(cv, "obj_path", lambda o: (_ for _ in ()).throw(AssertionError("drawn again")))
    cv.tool.preview = Transform.translate(25, 5)
    after = cv.grab().toImage()                              # (the picture, moved: no line drawn again)
    assert after != before
    cv.tool.preview = None


def test_the_toolpath_window_sets_the_strategy(rw):
    from iyicam.gui.dialogs import ToolpathDialog
    win, robot = rw
    ids = rects(win)
    c = win.ctrl
    c.select(ids)
    dlg = ToolpathDialog(c, "profile", None, win)
    assert dlg.strategy.currentData() == "auto" and dlg.changed_strategy() is None
    dlg.reject()
    robot.hook = lambda d: d.strategy.setCurrentIndex(d.strategy.findData("rows_bl")) if hasattr(d, "keep_old") else None
    c.settings.ask_tool = False
    win.new_toolpath("profile")
    t = c.project.toolpaths[-1]
    assert t.sequence["strategy"] == "rows_bl"
    # edited in place: the strategy chosen is put on it, the rest of its cut order stays
    t.sequence["big_last"] = False
    robot.hook = lambda d: d.strategy.setCurrentIndex(d.strategy.findData("cols_bl")) if hasattr(d, "keep_old") else None
    win.edit_toolpath(t.id)
    t = c.project.toolpath(t.id)
    assert t.sequence["strategy"] == "cols_bl" and t.sequence["big_last"] is False
    robot.hook = None
    assert ToolpathDialog(c, "pocket", None, win).strategy is None


def test_a_changed_name_makes_a_new_toolpath_by_default(rw):
    from iyicam.gui.dialogs import ToolpathDialog
    from iyicam.gui.settings import Settings
    win, robot = rw
    ids = rects(win)
    c = win.ctrl
    assert Settings().rename_makes_new is True
    c.settings.ask_tool = False
    c.select(ids[:1])
    win.new_toolpath("profile")
    t = c.project.toolpaths[-1]
    name, n = t.name, len(c.project.toolpaths)
    robot.hook = lambda d: d.name.setText("Other") if hasattr(d, "keep_old") else None
    win.edit_toolpath(t.id)
    assert len(c.project.toolpaths) == n + 1 and c.project.toolpath(t.id).name == name
    dlg = ToolpathDialog(c, "profile", t, win)
    dlg.name.setText("X")
    assert dlg.keep_old.isChecked()
    dlg.name.setText(name)                                 # (typed back: it is the same toolpath again)
    assert not dlg.keep_old.isChecked()
    dlg.reject()
