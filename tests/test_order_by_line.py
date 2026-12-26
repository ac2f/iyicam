"""The cut order given by a line drawn over the cuts with the button held: from any number, from the end, with the insides
first, taken back as a whole; figures typed say where the numbering goes on."""
import pytest

pytest.importorskip("PySide6.QtWidgets")

from gui_robot import process, rwin_gen  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from test_cutorder_panel import keys_of, opened  # noqa: E402
from test_gui import at  # noqa: E402
from test_number_by_clicking import click, start  # noqa: E402

from iyicam.gui.tools import OrderTool, SelectTool  # noqa: E402


@pytest.fixture
def rwin(tmp_path, monkeypatch):
    yield from rwin_gen(tmp_path, monkeypatch)


def middle(o):
    return o.contours[0].bbox().center


def line(win, pts, mods=Qt.NoModifier, end=True):
    """The button held along ``pts`` (millimetres)."""
    cv = win.canvas
    q = [at(cv, *p) for p in pts]
    QTest.mousePress(cv, Qt.LeftButton, mods, q[0])
    for a, b in zip(q, q[1:]):
        for k in (1, 2, 3):
            QTest.mouseMove(cv, a + (b - a) * k / 3)
            process()
    if end:
        QTest.mouseRelease(cv, Qt.LeftButton, mods, q[-1])
    process()


def over(objs):
    return [middle(o) for o in objs]


def test_a_line_numbers_the_cuts_in_the_order_it_crosses_them(rwin):
    win, _ = rwin
    c, t, objs, panel = opened(win, n=5, auto=False)
    k = keys_of(objs)
    first = c.numbered_keys(t.id)[0]
    start(panel, "from", 2)
    tool = win.canvas.tool
    line(win, over([objs[3], objs[2], objs[1]]), end=False)
    assert tool.picked == [k[3], k[2], k[1]] and tool.stroke           # (the numbers are there while the line is drawn)
    win.canvas.grab()
    QTest.mouseRelease(win.canvas, Qt.LeftButton, Qt.NoModifier, at(win.canvas, *middle(objs[1])))
    QTest.keyClick(win.canvas, Qt.Key_Return)
    process()
    rest = [x for x in first if x not in (k[3], k[2], k[1])]
    assert c.numbered_keys(t.id)[0] == [rest[0], k[3], k[2], k[1], rest[1]]
    assert isinstance(win.canvas.tool, SelectTool)


def test_a_line_from_the_end_is_cut_last_first(rwin):
    win, _ = rwin
    c, t, objs, panel = opened(win, n=5, auto=False)
    k = keys_of(objs)
    start(panel, "end", 1)
    line(win, over([objs[0], objs[1]]))
    QTest.keyClick(win.canvas, Qt.Key_Return)
    process()
    assert c.numbered_keys(t.id)[0][-2:] == [k[1], k[0]]


def test_backspace_takes_the_line_back_and_a_click_one_cut_of_it(rwin):
    win, _ = rwin
    c, t, objs, panel = opened(win, n=5, auto=False)
    k = keys_of(objs)
    start(panel, "from", 1)
    tool = win.canvas.tool
    click(win, objs[4])
    line(win, over([objs[0], objs[1], objs[2]]))
    assert tool.picked == [k[4], k[0], k[1], k[2]]
    click(win, objs[1])                                                # (a numbered cut clicked: only that one goes)
    assert tool.picked == [k[4], k[0], k[2]]
    QTest.keyClick(win.canvas, Qt.Key_Backspace)
    assert tool.picked == [k[4]]
    line(win, over([objs[4], objs[3]]))                                # (a line that begins on a numbered cut leaves it numbered)
    assert tool.picked == [k[4], k[3]]
    QTest.keyClick(win.canvas, Qt.Key_Escape)
    process()
    assert isinstance(win.canvas.tool, SelectTool)


def test_a_line_over_nothing_changes_nothing(rwin):
    win, _ = rwin
    c, t, objs, panel = opened(win, n=3, auto=False)
    start(panel, "from", 1)
    tool = win.canvas.tool
    bb = objs[0].contours[0].bbox()
    y = min(o.contours[0].bbox().ymin for o in objs) - 30
    line(win, [(bb.xmin, y), (bb.xmin + 40, y)])
    assert tool.picked == [] and not tool.strokes and tool.stroke is None


def test_figures_say_where_the_numbering_goes_on(rwin):
    win, _ = rwin
    c, t, objs, panel = opened(win, n=6, auto=False)
    k = keys_of(objs)
    win.canvas.setFocus()
    QTest.keyClick(win.canvas, Qt.Key_O)                               # (the shortcut of the menu)
    process()
    tool = win.canvas.tool
    assert isinstance(tool, OrderTool) and tool.index == 0
    line(win, over([objs[5], objs[4]]))
    QTest.keyClick(win.canvas, Qt.Key_4)
    process()
    assert tool.index == 3 and panel.start_at.value() == 4 and tool.picked == []
    line(win, over([objs[1], objs[0]]))
    QTest.keyClick(win.canvas, Qt.Key_Return)
    process()
    got = c.numbered_keys(t.id)[0]
    assert got[:2] == [k[5], k[4]] and got[3:5] == [k[1], k[0]]
    QTest.keyClick(win.canvas, Qt.Key_O)
    panel.start_at.setValue(5)                                         # (the number of the panel, while numbering)
    assert win.canvas.tool.index == 4
    line(win, over([objs[2], objs[3]]))
    panel.start_at.setValue(1)
    QTest.keyClick(win.canvas, Qt.Key_Return)                          # (nothing more numbered: what was stays)
    process()
    assert c.numbered_keys(t.id)[0][4:6] == [k[2], k[3]] or c.numbered_keys(t.id)[0][-2:] == [k[2], k[3]]


def test_the_insides_of_what_the_line_crosses_go_first(rwin):
    from iyicam.core import shapes
    from iyicam.core.document import VectorObject
    win, _ = rwin
    c, t, objs, panel = opened(win, n=2, auto=False)
    out = []
    y = max(o.contours[0].bbox().ymax for o in objs) + 30
    with c.edit("parts"):
        for i in range(2):
            o = VectorObject([shapes.rectangle(20 + 100 * i, y, 60, 60), shapes.circle((50 + 100 * i, y + 45), 8)], c.layer_id)
            c.sheet.vectors.append(o)
            t.selection.vector_ids.append(o.id)
            out.append(o)
    process()
    win.canvas.zoom_extents()
    process()
    a, b = out
    c.settings.order_inside_first = True
    start(panel, "from", 1)
    tool = win.canvas.tool
    line(win, [(10, y + 10), (90, y + 10), (150, y + 10)])             # (under the holes: only the outlines are crossed)
    assert tool.picked == [f"{a.id}:1", f"{a.id}:0", f"{b.id}:1", f"{b.id}:0"]
    QTest.keyClick(win.canvas, Qt.Key_Backspace)
    assert tool.picked == []
