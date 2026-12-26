"""The numbers of the cut order are the same in the panel, on the drawing and while the order is clicked; the order
being clicked is shown in the panel as it is made; an outline put before what lies inside it is said (a red ring and a
question before it is applied); the selection is counted in the status bar; CorelDRAW's shaping commands."""
import pytest

pytest.importorskip("PySide6.QtWidgets")

from gui_robot import process, rwin_gen  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from test_cutorder_panel import keys_of, opened, rows  # noqa: E402
from test_number_by_clicking import click, start  # noqa: E402

from iyicam.cam import cutinfo  # noqa: E402
from iyicam.core import shapes  # noqa: E402
from iyicam.core.commands import CommandContext  # noqa: E402
from iyicam.core.document import Project, Selection, ToolpathDef, VectorObject  # noqa: E402
from iyicam.core.tooling import Tool  # noqa: E402


@pytest.fixture
def rwin(tmp_path, monkeypatch):
    yield from rwin_gen(tmp_path, monkeypatch)


def test_one_number_per_contour_without_gaps():
    cuts = [{"key": "a:0", "index": 0, "start": (0, 0)}, {"key": "a:0", "index": 0, "start": (5, 0)},   # (two loops)
            {"key": "b:0", "index": 3, "start": (9, 0)}, {"key": "c:0", "index": 1, "start": (1, 0), "finish": True}]
    assert [c["key"] for c in cutinfo.first_per_key(cuts)] == ["a:0", "b:0"]
    assert cutinfo.numbers(cuts) == {"a:0": 1, "b:0": 2}


def framed(win):
    """A frame with a piece in its hole, and a part beside it, with a profile toolpath and the cut order panel."""
    c = win.ctrl
    c.settings.auto_recalculate = True
    outer = VectorObject([shapes.rectangle(50, 50, 200, 150)], c.layer_id, "Frame")
    inner = VectorObject([shapes.rectangle(100, 90, 80, 60)], c.layer_id, "Piece")
    side = VectorObject([shapes.rectangle(300, 50, 100, 100)], c.layer_id, "Side")
    objs = [outer, inner, side]
    c.add_vectors(objs, "t")
    t = ToolpathDef("Cut out", "profile", Tool("EM6", "end_mill", 6.0, 1, stepdown=6.0), {"through": True},
                    Selection("vectors", [o.id for o in objs]))
    c.add_toolpath(t)
    process()
    win.canvas.zoom_extents()
    win.cut_order(t.id)
    process()
    return c, t, objs, win.cutorder_panel


def test_the_panel_and_the_drawing_show_only_the_toolpath_of_the_panel(rwin):
    win, _ = rwin
    c, t, objs, panel = framed(win)
    assert c.focus_tid == t.id
    keys, n = c.numbered_keys(t.id)
    assert n == 3 and keys == rows(panel)
    assert "3 cut(s) of 3 vector(s)" in panel.info.text()
    win.cutorder_dock.hide()
    process()
    assert c.focus_tid is None


def test_an_outline_before_its_inside_is_said_and_not_applied_unasked(rwin):
    win, robot = rwin
    c, t, objs, panel = framed(win)
    frame, piece = f"{objs[0].id}:0", f"{objs[1].id}:0"
    assert c.outline_first(t.id, [frame, piece]) == [(frame, piece)]
    assert c.outline_first(t.id, [piece, frame]) == []
    before = list(c.cut_order(t.id)) or rows(panel)
    drafts = []
    c.order_draft.connect(drafts.append)
    c.settings.order_inside_first = False                # (on, a click on the frame would number the piece first)
    start(panel, "from", 1)
    click(win, objs[0])                                  # (the frame first: before the piece in its hole)
    assert drafts and drafts[-1][0] == t.id and drafts[-1][1][0] == frame
    assert panel.draft_note.isVisible() and "⚠" in panel.draft_note.text()
    assert rows(panel)[0] == frame                       # (the panel shows the order being clicked)
    assert "⚠" in win.prompt.text() or any("⚠" in m for m in robot.messages if isinstance(m, str))
    win.canvas.grab()                                    # (the red ring is drawn without trouble)
    QTest.keyClick(win.canvas, Qt.Key_Return)            # (the question: "go back" is what the robot answers)
    process()
    assert any("outline before what lies inside" in str(m) for m in robot.messages)
    assert rows(panel)[0] != frame or c.cut_order(t.id) == before
    QTest.keyClick(win.canvas, Qt.Key_Escape)
    process()
    assert drafts[-1] is None and not panel.draft_note.isVisible()


def test_the_status_bar_counts_the_selection(rwin):
    win, _ = rwin
    c = win.ctrl
    objs = [VectorObject([shapes.rectangle(10 + 60 * i, 10, 50, 40)], c.layer_id, f"P{i}") for i in range(3)]
    objs[2].contours.append(shapes.rectangle(140, 20, 10, 10))
    c.add_vectors(objs, "t")
    c.select([objs[0].id, objs[2].id])
    process()
    win._sel_timer.timeout.emit()
    text = win.sel_info.text()
    assert "2 of 3 vector(s) selected" in text and "3 contour(s)" in text
    c.select([])
    win._sel_timer.timeout.emit()
    assert "Nothing selected" in win.sel_info.text()


def test_the_selection_panel_runs_the_shaping_commands(rwin):
    win, _ = rwin
    c = win.ctrl
    a = VectorObject([shapes.rectangle(0, 0, 100, 100)], c.layer_id, "A")
    b = VectorObject([shapes.rectangle(50, 50, 100, 100)], c.layer_id, "B")
    c.add_vectors([a, b], "t")
    c.select([a.id, b.id])
    process()
    btn = win.shaping_panel.shape_buttons["edit.weld"]
    assert btn.isEnabled()
    btn.click()
    process()
    assert len(c.sheet.vectors) == 1 and abs(abs(c.sheet.vectors[0].contours[0].area()) - 17500) < 1


def run(cid, values, contours):
    from iyicam.builtins import ensure_registered
    from iyicam.core.registry import REGISTRY
    ensure_registered(REGISTRY)
    p = Project("t")
    s = p.sheets[0]
    objs = [VectorObject([k], p.layers[0].id, f"v{i}") for i, k in enumerate(contours)]
    s.vectors += objs
    cmd = REGISTRY.commands[cid]
    v = {q.name: q.default for q in cmd.params}
    v.update(values)
    cmd.run(CommandContext(p, s, [o.id for o in objs]), v)
    return [(o.name, round(sum(abs(k.area()) for k in o.contours if k.closed))) for o in s.vectors]


def test_shaping_as_in_coreldraw():
    a, b = shapes.rectangle(0, 0, 100, 100), shapes.rectangle(50, 50, 100, 100)
    assert run("shape.trim", {}, [a, b]) == [("v0", 7500), ("v1", 10000)]                  # (the last selected cuts)
    assert run("shape.simplify", {}, [a, b]) == [("v0", 7500), ("v1", 10000)]              # (the one on top stays whole)
    assert run("shape.front_minus_back", {}, [a, b]) == [("Front minus back", 7500)]
    assert run("shape.back_minus_front", {}, [a, b]) == [("Back minus front", 7500)]
    assert run("shape.boundary", {}, [a, b])[-1] == ("Boundary", 17500)
    out = run("shape.contour", {"steps": 3, "distance": 5, "corners": "sharp"}, [a])
    assert [x for _, x in out] == [10000, 110 ** 2, 120 ** 2, 130 ** 2]                    # (outside, three steps)
    assert len(run("shape.contour", {"direction": "centre", "distance": 10}, [a])) == 5      # (inside to the centre)
    line = shapes.line((0, 0), (100, 0))
    (name, area), = run("shape.outline", {"width": 4, "ends": "butt"}, [line])
    assert name == "Outline" and abs(area - 400) < 1
