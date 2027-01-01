"""Alignment lines at the edges of a sheet, and a gap of its own to the parts that are on the sheet already."""
import pytest

from iyicam.core import shapes
from iyicam.core.commands import CommandContext, CommandError, run_command
from iyicam.core.document import Project, VectorObject
from iyicam.core.registry import REGISTRY
from iyicam.nesting import align, plate_holes
from iyicam.nesting.nest import NestSettings
from iyicam.nesting.parts import nest_objects, nestable, not_parts
from iyicam.nesting.stock import free_area


@pytest.fixture
def rwin(tmp_path, monkeypatch):
    from gui_robot import rwin_gen
    yield from rwin_gen(tmp_path, monkeypatch)


def rect(x, y, w, h, lid):
    return VectorObject([shapes.rectangle(x, y, w, h)], lid)


def cut_sheet():
    """1000 x 2000, its lower part full of parts."""
    p = Project()
    s = p.sheets[0]
    s.width, s.height = 1000.0, 2000.0
    lid = p.layers[0].id
    s.vectors = [rect(22, 22, 950, 400, lid), rect(22, 430, 950, 300, lid)]
    return p, s


def tool(p):
    from conftest import end_mill
    return end_mill(4.0)


def test_lines_lie_past_the_parts_in_line_with_each_other():
    p, s = cut_sheet()
    made = align.draw(p, s, {"right": 2, "top": 3})
    assert len(made.lines) == 5 and not made.missing and not made.beside
    marks = align.marks_of(p, s)
    right, top = [m for m in marks if m.side == "right"], [m for m in marks if m.side == "top"]
    assert {m.value for m in right} == {990.0} and {m.axis for m in right} == {"X"}
    assert {m.value for m in top} == {1990.0} and {m.axis for m in top} == {"Y"}
    assert all(m.middle[1] - 20 > 730 for m in right)                   # (beside the parts the material is gone)
    assert top[-1].middle[0] - top[0].middle[0] > 850
    assert all(float(c).is_integer() for m in marks for c in m.middle)  # (easy to write down)
    assert all(not c.closed and c.length() == pytest.approx(40) for o in made.lines for c in o.contours)


def test_lines_keep_clear_of_the_screws_and_lie_in_line_with_them():
    p, s = cut_sheet()
    v = plate_holes.complete({"right_margin": 14.0, "top_margin": 12.0})
    plate_holes.draw(p, s, v)
    t = tool(p)
    made = align.draw(p, s, {"right": 3, "top": 4, "left": 1, "bottom": 1, "past": False, "tool": t, "screw_room": 15.0})
    marks = align.marks_of(p, s)
    assert {m.value for m in marks if m.side == "right"} == {986.0} and {m.value for m in marks if m.side == "top"} == {1988.0}
    holes = [o.bbox() for o in s.vectors if plate_holes.is_hole(p, o)]
    for o in made.lines:
        b = o.bbox()
        for h in holes:
            x, y = (h.xmin + h.xmax) / 2, (h.ymin + h.ymax) / 2
            dx, dy = max(b.xmin - x, 0, x - b.xmax), max(b.ymin - y, 0, y - b.ymax)
            assert (dx * dx + dy * dy) ** 0.5 >= 2.0 + 15.0 + 2.0 - 0.5        # hole, room, tool (looked at every 0.5 mm)
    tp = p.toolpaths[-1]
    assert tp.op == "engrave" and tp.params["cut_depth"] == 0.5 and tp.sheet_ids == [s.id]
    assert set(tp.selection.vector_ids) == {o.id for o in made.lines}


def test_the_toolpath_cuts_along_the_lines_only():
    from iyicam.cam.job import compute_all
    p, s = cut_sheet()
    align.draw(p, s, {"tool": tool(p)})
    r = next(iter(compute_all(p).values()))
    assert not r.error
    from iyicam.cam.screwholes import _flatten
    cut = [pt for tp in r.toolpaths for ln in _flatten(tp.moves, 0.0) for pt in ln]
    boxes = [o.bbox() for o in s.vectors if align.is_line(p, o)]
    assert cut and all(any(b.xmin - 0.01 <= x <= b.xmax + 0.01 and b.ymin - 0.01 <= y <= b.ymax + 0.01 for b in boxes) for x, y in cut)


def test_the_values_are_those_of_the_gcode():
    p, s = cut_sheet()
    align.draw(p, s, {})
    p.material.xy_origin = "top_right"
    values = {(m.side, m.value) for m in align.marks_of(p, s)}
    assert values == {("right", -10.0), ("top", -10.0)}


def test_lines_that_are_there_stay_and_new_ones_go_in_line_with_them():
    p, s = cut_sheet()
    first = align.draw(p, s, {"right": 2, "top": 2, "margin": 12.0}).lines
    assert align.draw(p, s, {"right": 2, "top": 2, "margin": 12.0}).lines == []
    # the sheet is cut further up: the lower line of the right edge is gone with it, a new one goes in line with the upper one
    s.vectors.append(rect(22, 740, 950, 700, p.layers[0].id))
    new = align.draw(p, s, {"right": 2, "top": 2, "margin": 30.0}).lines
    assert len(new) == 1 and {o.id for o in first} < {o.id for o in s.vectors}
    assert {m.value for m in align.marks_of(p, s) if m.side == "right"} == {988.0}


def test_a_full_sheet_uses_the_whole_edge_or_says_so():
    p, s = cut_sheet()
    lid = p.layers[0].id
    s.vectors = [rect(25, 25, 950, 1950, lid)]
    made = align.draw(p, s, {"margin": 10.0})
    assert len(made.lines) == 3 and not made.missing
    s.vectors = [rect(5, 5, 990, 1990, lid)]
    made = align.draw(p, s, {"margin": 10.0})
    assert made.missing == {"right": 1, "top": 2} and len(align.notes(made)) == 2


def test_lines_are_no_part():
    p, s = cut_sheet()
    made = align.draw(p, s, {}).lines
    ids = {o.id for o in made}
    assert ids <= not_parts(p, s) and not ids & {o.id for o in nestable(p, [s])}
    from iyicam.cam.precheck import not_cut
    assert not ids & {v.id for _, _, vs, _ in not_cut(p, [s]) for v in vs}


def test_nesting_makes_the_lines_and_keeps_farther_from_what_was_there():
    p, s = cut_sheet()
    lid = p.layers[0].id
    new = [rect(3000, 300 * k, 250, 250, lid) for k in range(3)]
    s.vectors += new
    st = NestSettings(1000, 2000, 22, 5, [0.0], "bottom", gravity_only=True, iterations=1)
    out = nest_objects(p, new, st, stock=[], use_sheets=[s], new_sheets=False, area="past", fixed_gap=30.0, lines={"right": 1, "top": 2})
    assert out.placed == 3
    boxes = [o.bbox() for o in new]
    assert 760.0 <= min(b.ymin for b in boxes) < 762.0              # 730 + 30
    xs = sorted((b.xmin, b.xmax) for b in boxes)
    assert min(b[0] - a[1] for a, b in zip(xs, xs[1:])) < 7.0       # (between the parts the gap is as it was)
    assert len(out.lines) == 1 and len(out.lines[0].lines) == 3
    # a later nesting keeps off the lines
    more = [rect(3000, 0, 950, 920, lid)]
    s.vectors += more
    out = nest_objects(p, more, st, stock=[], use_sheets=[s], new_sheets=False, area="past", lines={"right": 1, "top": 2})
    assert out.placed == 1 and not out.lines[0].lines


def test_screw_holes_keep_the_plain_gap():
    p, s = cut_sheet()
    plate_holes.draw(p, s, {})
    aside = not_parts(p, s)
    a = free_area(s, set(), "free", aside=aside)[1]
    b = free_area(s, set(), "free", aside=aside, farther=20.0)[1]
    size = lambda polys: sorted(round(max(x for x, _ in q) - min(x for x, _ in q), 1) for q in polys)
    assert size(a)[0] == size(b)[0] and size(b)[-1] == pytest.approx(size(a)[-1] + 40, abs=0.2)


def test_the_commands_report_the_values():
    p, s = cut_sheet()
    reg = REGISTRY
    ctx = CommandContext(p, s)
    with pytest.raises(CommandError):
        run_command(reg.commands["create.align_values"], ctx, {})
    ctx = CommandContext(p, s)
    run_command(reg.commands["create.align_lines"], ctx, {})
    r = ctx.result()
    assert len(r["data"]["lines"]) == 3 and any("X = 990 mm" in b for _, b in r["report"][0]["rows"])
    from iyicam.cam.jobreport import job_report_html
    assert "X = 990 mm" in job_report_html(p, {})


def test_the_service_takes_both(tmp_path):
    from iyicam.cli import main
    from iyicam.service import ops
    p, s = cut_sheet()
    s.vectors.append(rect(3000, 0, 200, 200, p.layers[0].id))
    settings = {"width": 1000, "height": 2000, "margin": 22, "spacing": 5, "place_on": "current", "no_new_sheets": True, "iterations": 1,
                "fixed_gap": 25, "lines": {"right": 2, "top": 1}}
    r = ops.op_nest({"project": p.to_dict(), "sheet": s.id, "objects": [s.vectors[-1].id], "settings": settings})
    assert r["placed"] == 1 and [k["axis"] for k in r["lines"]] == ["X", "X", "Y"] and r["line_notes"] == []
    p.save(tmp_path / "a.icam")
    args = ["nest", str(tmp_path / "a.icam"), "-o", str(tmp_path / "b.icam"), "--width", "1000", "--height", "2000", "--iterations", "1"]
    assert main([*args, "--lines"]) == 0 and main([*args, "--lines", "1,x"]) == 2


def test_the_nesting_window_remembers_the_tool_and_makes_the_lines(rwin):
    from iyicam.gui.dialogs import NestingDialog
    win, _robot = rwin
    c = win.ctrl
    s = c.sheet
    s.width, s.height = 1000.0, 2000.0
    lid = c.project.layers[0].id
    new = [rect(3000, 0, 250, 250, lid)]
    s.vectors = [rect(22, 22, 950, 700, lid), *new]
    c.notify()
    c.select([new[0].id])
    dlg = NestingDialog(c, win)
    dlg.form.set_values({"target": "current", "area": "past", "spacing": 5.0, "fixed_gap": 40.0, "lines": True, "line_tool": tool(c.project),
                         "iterations": 1, "new_sheets": False})
    assert dlg.area_page.farther == 35.0
    out = dlg.run()
    assert out.placed == 1 and len(out.lines[0].lines) == 3
    b = next(v for v in c.sheet.vectors if v.id == new[0].id).bbox()
    assert b.ymin >= 762.0 - 0.01
    assert [t.op for t in c.project.toolpaths] == ["engrave"]
    c.select([new[0].id])
    assert NestingDialog(c, win).form.values()["line_tool"].diameter == 4.0
    c.undo()
    assert not c.project.toolpaths and not align.marks_of(c.project, c.sheet)
