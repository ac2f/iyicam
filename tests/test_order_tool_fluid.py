"""Numbering cuts by clicking stays quick with many cuts and takes every click: what lies in what is found once, a
click redraws only the numbers, two quick clicks on two cuts are two clicks (Qt makes the second a double click),
and a pan draws the whole drawing again only once it stops."""
import pytest

pytest.importorskip("PySide6.QtWidgets")

from gui_robot import process, rwin_gen  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from test_cutorder_panel import keys_of, opened  # noqa: E402
from test_gui import at  # noqa: E402
from test_number_by_clicking import click, start  # noqa: E402

from iyicam.gui.tools import OrderTool  # noqa: E402


@pytest.fixture
def rwin(tmp_path, monkeypatch):
    yield from rwin_gen(tmp_path, monkeypatch)


def where(win, o):
    bb = o.contours[0].bbox()
    return at(win.canvas, bb.xmin, (bb.ymin + bb.ymax) / 2)


def test_two_quick_clicks_on_two_cuts_are_two_clicks_and_a_double_click_applies(rwin):
    win, _ = rwin
    c, t, objs, panel = opened(win, n=5)
    k = keys_of(objs)
    start(panel, "from", 1)
    tool = win.canvas.tool
    assert isinstance(tool, OrderTool)
    click(win, objs[3])
    QTest.mouseDClick(win.canvas, Qt.LeftButton, Qt.NoModifier, where(win, objs[1]))   # (the second of two quick clicks)
    process()
    assert win.canvas.tool is tool and tool.picked == [k[3], k[1]]
    QTest.mouseDClick(win.canvas, Qt.LeftButton, Qt.NoModifier, where(win, objs[1]))   # (on the cut just clicked)
    process()
    assert not isinstance(win.canvas.tool, OrderTool)
    assert c.numbered_keys(t.id)[0][:2] == [k[3], k[1]]


def test_what_lies_in_what_is_found_once_and_a_click_redraws_only_the_numbers(rwin, monkeypatch):
    win, _ = rwin
    c, t, objs, panel = opened(win, n=6)
    start(panel, "from", 1)
    calls = []
    real = c.containment_parents
    monkeypatch.setattr(c, "containment_parents", lambda tid: calls.append(tid) or real(tid))
    full = []
    real_update = type(win.canvas).update
    monkeypatch.setattr(win.canvas, "update", lambda *a: full.append(1) or real_update(win.canvas, *a))
    for o in objs[:4]:
        click(win, o)
        win.canvas.repaint()
    assert len(calls) <= 1 and not full
    assert len(win.canvas.tool.picked) == 4


def test_a_pan_draws_the_drawing_sharp_once_it_stops(rwin):
    win, _ = rwin
    c, t, objs, panel = opened(win, n=4)
    cv = win.canvas
    cv.repaint()
    cv._base_ms = 1000.0                                   # (as if the drawing took long)
    for _ in range(3):
        cv.cx += 1.0
        cv._view_moved()
        cv.repaint()
        assert cv._settle.isActive()
        first = cv._settle.remainingTime()
    assert first > 150                                     # (started anew on every step, not once at the first)
    cv._settle.stop()
    cv._settled()
    cv.repaint()
    assert not cv._moving



# -- insides first: a click on an outline numbers what lies inside it first -----------------------------------------
def nested(win):
    """Two parts with a hole each; the first part's hole holds a piece with a hole of its own (a letter in a hole)."""
    from iyicam.core import shapes
    from iyicam.core.document import Selection, ToolpathDef, VectorObject
    from iyicam.core.tooling import Tool
    c = win.ctrl
    c.settings.auto_recalculate = True
    a = VectorObject([shapes.rectangle(0, 0, 200, 200), shapes.rectangle(20, 20, 160, 160)], c.layer_id, "A")
    piece = VectorObject([shapes.rectangle(50, 50, 100, 100), shapes.rectangle(80, 80, 40, 40)], c.layer_id, "Piece")
    b = VectorObject([shapes.rectangle(300, 0, 100, 100), shapes.rectangle(330, 30, 40, 40)], c.layer_id, "B")
    c.add_vectors([a, piece, b], "t")
    t = ToolpathDef("Cut", "profile", Tool("EM3", "end_mill", 3.0, 1, stepdown=6.0), {"through": True},
                    Selection("vectors", [a.id, piece.id, b.id]))
    c.add_toolpath(t)
    process()
    win.canvas.zoom_extents()
    win.cut_order(t.id)
    process()
    return c, t, a, piece, b, win.cutorder_panel


def press_on(win, x, y, button=Qt.LeftButton):
    QTest.mouseClick(win.canvas, button, Qt.NoModifier, at(win.canvas, x, y))
    process()


def test_a_click_on_an_outline_numbers_its_insides_first_and_one_click_is_one_part(rwin):
    win, _ = rwin
    c, t, a, piece, b, panel = nested(win)
    panel.inside_first.setChecked(True)
    start(panel, "from", 1)
    tool = win.canvas.tool
    press_on(win, 300, 50)                                  # B's outline: its hole 1, the outline 2
    press_on(win, 200, 100)                                 # A's outline: the piece's hole, the piece, A's hole, A
    k = lambda o, i: f"{o.id}:{i}"                         # noqa: E731
    assert tool.picked == [k(b, 1), k(b, 0), k(piece, 1), k(piece, 0), k(a, 1), k(a, 0)]
    assert tool.bad_pairs() == []
    num = tool.numbered(tool.result())
    assert [num[x] for x in tool.picked] == [1, 2, 3, 4, 5, 6]
    QTest.keyClick(win.canvas, Qt.Key_Backspace)          # (the last click is taken back whole)
    process()
    assert tool.picked == [k(b, 1), k(b, 0)]
    press_on(win, 300, 50)                                  # (B clicked again: B and its hole are taken back)
    assert tool.picked == []
    QTest.keyClick(win.canvas, Qt.Key_I)                  # (I switches it off: a click is one cut)
    process()
    assert c.settings.order_inside_first is False and not panel.inside_first.isChecked()
    press_on(win, 300, 50)
    assert tool.picked == [k(b, 0)]
    QTest.keyClick(win.canvas, Qt.Key_Return)
    process()


def test_numbering_from_the_end_keeps_a_part_inside_then_outline(rwin):
    win, _ = rwin
    c, t, a, piece, b, panel = nested(win)
    panel.inside_first.setChecked(True)
    start(panel, "end", 1)
    tool = win.canvas.tool
    press_on(win, 300, 50)                                  # B is cut last: its hole just before it
    order = tool.result()
    assert order[-2:] == [f"{b.id}:1", f"{b.id}:0"]
    QTest.keyClick(win.canvas, Qt.Key_Return)
    process()
    keys = c.numbered_keys(t.id)[0]
    assert keys.index(f"{b.id}:1") < keys.index(f"{b.id}:0")


def test_the_press_qt_sends_with_a_double_click_is_not_counted_twice(rwin):
    """Qt sends the second of two quick clicks as a press and then as a double click."""
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent
    win, _ = rwin
    c, t, objs, panel = opened(win, n=5)
    k = keys_of(objs)
    c.settings.order_inside_first = False
    start(panel, "from", 1)
    cv = win.canvas
    tool = cv.tool

    def second_click(o):
        pos = QPointF(where(win, o))
        for kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
            ev = QMouseEvent(kind, pos, cv.mapToGlobal(pos), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
            (cv.mousePressEvent if kind == QEvent.MouseButtonPress else cv.mouseDoubleClickEvent)(ev)
        process()

    click(win, objs[2])
    second_click(objs[4])                                   # (quick, on another cut: one more cut, not applied)
    assert cv.tool is tool and tool.picked == [k[2], k[4]]
    second_click(objs[4])                                   # (a double click on the cut just clicked: applied, kept)
    assert not isinstance(cv.tool, OrderTool)
    assert c.numbered_keys(t.id)[0][:2] == [k[2], k[4]]
