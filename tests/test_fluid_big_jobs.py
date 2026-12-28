"""Moving about in a big job stays quick, and what stands in while the view is zoomed is never a picture of before a change
(what had been deleted or hidden came up for a moment)."""
import json

import pytest

pytest.importorskip("PySide6.QtWidgets")

from gui_robot import process, rwin_gen  # noqa: E402
from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from test_cutorder_panel import opened  # noqa: E402

from iyicam.cam import store  # noqa: E402
from iyicam.gui import canvas as canvas_module, cutview  # noqa: E402
from iyicam.gui.tools import StartPointTool  # noqa: E402


@pytest.fixture
def rwin(tmp_path, monkeypatch):
    yield from rwin_gen(tmp_path, monkeypatch)


def whole(cv):
    """Everything of the view drawn."""
    for _ in range(100):
        cv._zoomed_at = 0.0
        im = cv.grab().toImage()
        if not cv._missing:
            return im
    raise AssertionError("the view is never whole")


def red_at(cv, im, x, y) -> bool:
    q = cv.world_to_screen(x, y)
    k = im.devicePixelRatio()
    cols = [im.pixelColor(int(q.x() * k) + i, int(q.y() * k) + j) for i in range(-3, 4) for j in range(-3, 4)]
    return any(c.red() - c.green() > 90 and c.red() - c.blue() > 90 for c in cols)


@pytest.mark.parametrize("change", ["delete", "hide the layer", "hide the toolpath"])
def test_nothing_of_before_a_change_is_seen_while_zooming(rwin, change):
    win, _ = rwin
    c, t, objs, panel = opened(win, n=4)
    cv, s = win.canvas, c.settings
    s.show_cut_order = s.show_route = s.show_starts = s.show_directions = False
    s.show_toolpaths = change == "hide the toolpath"
    s.solid_toolpaths = False
    c.set_focus_cut(None)
    if change != "hide the toolpath":
        c.project.layer(objs[0].layer_id).color = "#ff0000"
    c.select([])
    bb = objs[0].contours[0].bbox()
    cv.zoom_extents()
    whole(cv)                                           # (the widest picture kept)
    cv.zoom_by(1.7, cv.world_to_screen(*bb.center))
    whole(cv)
    if change == "delete":
        c.select([objs[0].id])
        c.delete_selection()
    elif change == "hide the layer":
        with c.edit("Hide", geometry=False):
            c.project.layer(objs[0].layer_id).visible = False
    else:
        c.enable_only(set())
    process()
    new = whole(cv)
    for factor in (0.6, 1.5, 0.5):
        cv.zoom_by(factor)
        early = cv.grab().toImage()                     # (while the wheel turns: what stands in)
        done = whole(cv)
        for p in ((bb.xmin, bb.center[1]), (bb.center[0], bb.ymax), (bb.xmax, bb.center[1])):
            if red_at(cv, early, *p):
                assert red_at(cv, done, *p), "a ghost of before the change"
    assert new is not None


def test_the_pointer_of_the_start_point_tool_does_not_draw_the_drawing_again(rwin, monkeypatch):
    win, _ = rwin
    c, t, objs, panel = opened(win, n=5)
    cv = win.canvas
    cv.set_tool(StartPointTool(cv))
    cv.zoom_extents()
    whole(cv)
    drawn = []
    real = cv._paint_base
    monkeypatch.setattr(cv, "_paint_base", lambda *a: (drawn.append(1), real(*a)))

    def mouse(kind, x, y, b):
        q = cv.world_to_screen(x, y)
        held = Qt.NoButton if kind == QEvent.MouseButtonRelease else b
        ev = QMouseEvent(kind, q, QPointF(cv.mapToGlobal(q)), b if kind != QEvent.MouseMove else Qt.NoButton, held, Qt.NoModifier)
        {QEvent.MouseMove: cv.mouseMoveEvent, QEvent.MouseButtonPress: cv.mousePressEvent,
         QEvent.MouseButtonRelease: cv.mouseReleaseEvent}[kind](ev)
        cv.repaint()
    bb = objs[1].contours[0].bbox()
    before = cv.grab().toImage()
    mouse(QEvent.MouseMove, bb.center[0] + 1, bb.ymin, Qt.NoButton)
    assert cv.tool.hover is not None and cv.grab().toImage() != before          # (the ring is seen all the same)
    mouse(QEvent.MouseButtonPress, bb.center[0] + 1, bb.ymin, Qt.LeftButton)
    mouse(QEvent.MouseMove, bb.center[0] + 4, bb.ymin, Qt.LeftButton)
    assert not drawn
    mouse(QEvent.MouseButtonRelease, bb.center[0] + 4, bb.ymin, Qt.LeftButton)
    assert drawn                                                                 # (the start is another one now)


def test_the_cut_order_is_drawn_once_for_all_tiles(rwin, monkeypatch):
    win, _ = rwin
    c, t, objs, panel = opened(win, n=5)
    cv = win.canvas
    c.settings.show_cut_order = c.settings.show_route = c.settings.show_starts = True
    made = []
    real = cutview._draw
    monkeypatch.setattr(cutview, "_draw", lambda *a: (made.append(1), real(*a)))
    cv.zoom_extents()
    cv.zoom_by(2.0)
    cv._cut_cache = {}
    cv.update()
    whole(cv)
    cv.cx += 300 / cv.scale
    cv._view_moved()
    whole(cv)
    assert len(made) == 1


def test_the_lines_of_a_toolpath_are_kept_until_it_is_another_one(rwin, monkeypatch):
    win, _ = rwin
    c, t, objs, panel = opened(win, n=3)
    c.settings.auto_recalculate = False
    cv = win.canvas
    whole(cv)
    made = []
    real = canvas_module.toolpath_paths
    monkeypatch.setattr(canvas_module, "toolpath_paths", lambda tp: (made.append(tp), real(tp))[1])
    c.edit_start(objs[0].id, 0, objs[0].contours[0].point_at_length(7.0))
    whole(cv)
    assert not made
    c.recalculate()
    whole(cv)
    assert made


def test_the_tiles_round_the_view_are_drawn_when_nothing_happens(rwin, monkeypatch):
    win, _ = rwin
    c, t, objs, panel = opened(win, n=4)
    cv = win.canvas
    cv.zoom_extents()
    cv.zoom_by(3.0)
    whole(cv)
    cv._wide = None
    cv._draw_ahead()
    for _ in range(200):
        if not cv._ahead.isActive() or cv._wide is not None:
            break
        cv._draw_ahead()
    assert cv._wide is not None and cv._wide[1][0] < cv.scale          # (the whole sheet, small)
    drawn = []
    monkeypatch.setattr(cv, "_paint_base", lambda *a: drawn.append(1))
    cv.cx += 200 / cv.scale
    cv.cy += 150 / cv.scale
    cv._view_moved()
    cv.grab()
    assert not drawn and not cv._missing


def test_the_signature_of_a_toolpath_is_the_text_it_always_was(rwin, monkeypatch):
    """(it is kept in project files: another one would call every toolpath old)"""
    win, _ = rwin
    c, t, objs, panel = opened(win, n=3)
    seen = []
    real = store._dumps

    def look(data, contours):
        text = real(data, contours)
        seen.append((data, contours, text))
        return text
    monkeypatch.setattr(store, "_dumps", look)
    first = store.toolpath_signature(c.project, t)
    assert store.toolpath_signature(c.project, t) == first
    data, contours, text = seen[-1]
    d = json.loads(text)
    from iyicam.core.document import contour_to_dict
    assert len(contours) == 3 and [o["contours"] for s in d[2] for o in s["machined"]] == [[contour_to_dict(x)] for x in contours]
    assert json.dumps(d, sort_keys=True, separators=(",", ":")) == text
    objs[0].contours[0] = objs[0].contours[0].reversed()
    assert store.toolpath_signature(c.project, t) != first


def test_the_lengths_and_the_time_of_a_toolpath_are_kept_side_by_side(rwin, monkeypatch):
    win, _ = rwin
    c, t, objs, panel = opened(win, n=3)
    tp = c.sheet_toolpaths()[0]
    made = []
    real = type(tp)._stats
    monkeypatch.setattr(type(tp), "_stats", lambda self, *a: (made.append(a), real(self, *a))[1])
    tp._stats_cache.clear()
    for _ in range(3):
        assert tp.stats(timed=False).time_s == 0 < tp.stats().time_s
    assert len(made) == 2


def test_a_click_draws_only_what_was_selected_or_let_go(rwin, monkeypatch):
    win, _ = rwin
    c, t, objs, panel = opened(win, n=6)
    cv = win.canvas
    c.select([])
    cv.zoom_extents()
    cv.zoom_by(3.0)
    whole(cv)
    bb = objs[2].contours[0].bbox()
    cv.cx, cv.cy = bb.center
    cv._view_moved()
    whole(cv)
    n = len(cv._view_tiles(*cv._tile_grid(cv.devicePixelRatioF()), cv.devicePixelRatioF()))
    drawn = []
    real = cv._draw_tile
    monkeypatch.setattr(cv, "_draw_tile", lambda *a: (drawn.append(a[2]), real(*a))[1])
    for ids in ([objs[2].id], [objs[3].id], [], [objs[2].id, objs[4].id]):
        c.select(ids)
        drawn.clear()
        kept = cv.grab().toImage()
        assert not cv._missing and (not drawn or len(set(drawn)) == len(drawn) <= n)
        cv._tiles.clear()
        cv.update()
        assert whole(cv) == kept, ids                                  # (as drawn anew: nothing of the selection before)
    c.select([])
    whole(cv)
    cv.cx += 5000 / cv.scale                                           # (far from it: nothing to draw)
    cv._view_moved()
    whole(cv)
    drawn.clear()
    c.select([objs[2].id])
    cv.grab()
    assert not drawn


def test_undo_leaves_the_contours_that_did_not_change_as_they_are(rwin):
    from iyicam.core.geom import Transform
    win, _ = rwin
    c, t, objs, panel = opened(win, n=4)
    c.settings.auto_recalculate = False
    c.sheet.thickness = 18.0                                           # (one without its own gets the project's when it is loaded)
    ids = [o.id for o in objs]
    before = c.project.to_dict()
    live = {i: c.find_vector(i).contours[0] for i in ids}
    c.select([ids[0]])
    c.transform_selection(Transform.translate(10, 0))
    c.undo()
    assert c.project.to_dict() == before
    assert all(c.find_vector(i).contours[0] is live[i] for i in ids[1:])
    assert c.find_vector(ids[0]).contours[0].bbox().xmin == pytest.approx(before_x(before, ids[0]))
    c.redo()
    assert c.find_vector(ids[0]).contours[0].bbox().xmin == pytest.approx(before_x(before, ids[0]) + 10)
    c.undo()
    assert c.project.to_dict() == before
    # a contour changed in its place is not taken for the one of the state
    k = c.find_vector(ids[1]).contours[0]
    c.checkpoint("x")
    k.segs[:] = [s.transformed(Transform.translate(3, 0)) for s in k.segs]
    c.undo_stack.rollback(c.project)
    assert c.project.to_dict() == before
    every = [x for s in c.project.sheets for v in s.vectors for x in v.contours]
    assert len({id(x) for x in every}) == len(every)


def before_x(state, vid):
    return min(q for s in state["sheets"] for v in s["vectors"] if v["id"] == vid
               for q in [v["contours"][0]["start"][0]] + [g[-2] if g[0] == "C" else g[1] for g in v["contours"][0]["segs"]])
