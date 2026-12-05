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

