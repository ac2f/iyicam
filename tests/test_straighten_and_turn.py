"""Vectors > Edit > Straighten Lines (0 / 90 degrees) and Vectors > Transform > Turn to the Smallest Box."""
import math

import pytest

from conftest import make_project
from iyicam.builtins import ensure_registered
from iyicam.core import shapes, vectorops
from iyicam.core.commands import CommandContext, run_command
from iyicam.core.geom import Arc, Contour, Line, Transform
from iyicam.core.registry import REGISTRY

ensure_registered(REGISTRY)


def askew():
    return Contour.polyline([(0, 0), (100, 1.5), (101, 60), (-1, 59)], closed=True)


def test_lines_a_little_askew_become_level_and_plumb_with_the_nodes_moved_as_little_as_they_can_be():
    c, n = vectorops.straighten(askew())
    assert n == 4
    for s in c.segs:
        assert min(abs(s.b[0] - s.a[0]), abs(s.b[1] - s.a[1])) < 1e-9
    moved = max(math.dist(p, q) for p, q in zip(askew().nodes(), c.nodes()))
    assert moved < 1.1                                       # (each node goes half way, no more)
    assert c.closed and len(c.segs) == 4


def test_only_the_lines_picked_and_those_level_already_stay_so():
    c = Contour.polyline([(0, 0), (50, 0), (100, 2), (100, 50)])
    out, n = vectorops.straighten(c, vectorops.segments_between(c, {1, 2}))
    assert n == 1
    a, b, d = out.segs
    assert a.a[1] == a.b[1] == b.a[1] == b.b[1]              # (the level line next to it is kept level)
    assert out.nodes()[3] == (100, 50) or abs(d.a[0] - d.b[0]) < 1e-9


def test_far_off_lines_wait_for_a_pick_and_curves_stay_curves():
    c = Contour([Line((0, 0), (100, 30)), Arc.from_three((100, 30), (130, 60), (100, 90)), Line((100, 90), (0, 0))], True) \
        if hasattr(Arc, "from_three") else None
    if c is None:
        c = Contour([Line((0, 0), (100, 30)), shapes.circle((150, 30), 50).segs[0].with_ends((100, 30), (100, 90)),
                     Line((100, 90), (0, 0))], True)
    same, n = vectorops.straighten(c, max_angle=10)
    assert n == 0 and same is c
    out, n = vectorops.straighten(c, {0})
    assert n == 1 and out.segs[0].a[1] == out.segs[0].b[1] and type(out.segs[1]) is type(c.segs[1])
    assert out.segs[1].a == out.segs[0].b                    # (the curve follows the node that moved)


def test_the_command_and_the_nodes_picked_in_the_node_tool():
    p, s, objs = make_project([askew(), Contour.polyline([(200, 0), (300, 40)])])
    ctx = CommandContext(p, s, [o.id for o in objs])
    run_command(REGISTRY.commands["edit.straighten"], ctx, {"max_angle": 5})
    assert ctx.data == {"lines": 4, "vectors": 1}
    p, s, objs = make_project([askew()])
    ctx = CommandContext(p, s, [objs[0].id])
    ctx.nodes = {objs[0].id: {0: {0, 1}}}
    run_command(REGISTRY.commands["edit.straighten"], ctx, {})
    c = s.vectors[0].contours[0]
    assert ctx.data["lines"] == 1 and c.nodes()[0][1] == c.nodes()[1][1] and c.nodes()[2] == (101, 60)


def s_letter():
    return [Contour.polyline([(0, 0), (60, 0), (60, 30), (10, 30), (10, 50), (60, 50), (60, 60), (0, 60), (0, 20),
                              (50, 20), (50, 10), (0, 10)], closed=True)]


@pytest.mark.parametrize("turn", [0.0, 17.0, -40.0, 63.0, 90.0])
def test_a_turned_part_comes_back_to_its_smallest_box(turn):
    T = Transform.rotate(math.radians(turn), (30, 30))
    cs = [c.transformed(T) for c in s_letter()]
    pts = [q for c in cs for q in c.flatten(0.05)]
    t = vectorops.smallest_box_turn(pts)
    back = [c.transformed(Transform.rotate(t, (0, 0))) for c in cs]
    bb = back[0].bbox()
    assert sorted((bb.width, bb.height)) == pytest.approx([60, 60], abs=1e-6)
    assert abs(math.degrees(t)) <= 45 + 1e-9                 # (the nearer of the turns that give it)


def test_the_long_side_along_x_or_y_and_the_narrowest_width():
    bar = [shapes.rectangle(0, 0, 200, 20).transformed(Transform.rotate(math.radians(30)))]
    pts = [q for c in bar for q in c.flatten(0.05)]
    for lie, want in (("wide", (200, 20)), ("tall", (20, 200))):
        t = vectorops.smallest_box_turn(pts, "area", lie)
        bb = bar[0].transformed(Transform.rotate(t)).bbox()
        assert (bb.width, bb.height) == pytest.approx(want, abs=1e-6)
    t = vectorops.smallest_box_turn(pts, "width")
    assert bar[0].transformed(Transform.rotate(t)).bbox().width == pytest.approx(20, abs=1e-6)


def test_the_command_turns_each_vector_about_its_middle_or_the_selection_as_one():
    bar = shapes.rectangle(0, 0, 200, 20).transformed(Transform.rotate(math.radians(25), (100, 10)))
    other = shapes.rectangle(300, 0, 50, 50).transformed(Transform.rotate(math.radians(-10), (325, 25)))
    p, s, objs = make_project([bar, other])
    mid = objs[0].bbox().center
    ctx = CommandContext(p, s, [o.id for o in objs])
    run_command(REGISTRY.commands["xform.smallest_box"], ctx, {"lie": "wide"})
    assert ctx.data["turns"] == pytest.approx([-25.0, 10.0], abs=1e-6)
    bb = s.vectors[0].bbox()
    assert (bb.width, bb.height) == pytest.approx((200, 20), abs=1e-6) and bb.center == pytest.approx(mid)
    ctx = CommandContext(p, s, [o.id for o in objs])
    run_command(REGISTRY.commands["xform.smallest_box"], ctx, {"each": False})
    assert len(ctx.data["turns"]) == 1


def test_the_menus_read_in_turkish():
    from iyicam import i18n
    i18n.set_language("tr")
    try:
        assert i18n.tr("Straighten Lines (0\u00b0 / 90\u00b0)...") != "Straighten Lines (0\u00b0 / 90\u00b0)..."
        assert "derece döndü" in i18n.tr("Turned -12.50 degrees: it takes 60.0 x 60.0 now")
    finally:
        i18n.set_language("en")


def test_the_least_room_is_the_smallest_area_not_the_narrowest_side():
    # a long thin bar with a short spur: lying flat it takes the least room, standing on its spur it is narrower
    part = [Contour.polyline([(0, 0), (300, 0), (300, 10), (160, 10), (150, 60), (140, 10), (0, 10)], closed=True)]
    pts = [q for c in part for q in c.flatten(0.05)]
    t = vectorops.smallest_box_turn(pts)
    bb = part[0].transformed(Transform.rotate(t)).bbox()
    best = min(part[0].transformed(Transform.rotate(math.radians(a / 10))).bbox().width *
               part[0].transformed(Transform.rotate(math.radians(a / 10))).bbox().height for a in range(-1800, 1800))
    assert bb.width * bb.height <= best + 1e-6


def test_the_desktop_straightens_the_lines_between_the_nodes_picked(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from gui_robot import rwin_gen
    from iyicam.gui.tools import NodeTool, SelectTool
    gen = rwin_gen(tmp_path, monkeypatch)
    win, _ = next(gen)
    try:
        c = win.ctrl
        from iyicam.core.document import VectorObject
        c.add_vectors([VectorObject([askew()], c.layer_id, "kutu")], "Draw")
        o = c.sheet.vectors[-1]
        c.select([o.id])
        canvas = win.canvas
        tool = NodeTool(canvas)
        canvas.set_tool(tool)
        tool.sel = {(o.id, 0, 1), (o.id, 0, 2)}
        assert c.run_command(REGISTRY.commands["edit.straighten"], {}, show_report=False)
        nodes = c.sheet.vector(o.id).contours[0].nodes()
        assert c.last_result["data"]["lines"] == 1 and nodes[1][0] == nodes[2][0] and nodes[0] == (0, 0)
        tool.straighten(o.id, 0, {0})                          # (the node tool's own menu: this line)
        nodes = c.sheet.vector(o.id).contours[0].nodes()
        assert nodes[0][1] == nodes[1][1]
        canvas.set_tool(SelectTool(canvas))
        assert c.node_tool is None
    finally:
        gen.close()


def test_a_closed_sliver_is_never_flattened_into_a_line():
    sliver = Contour.polyline([(0, 0), (1, 0.0001), (0.5, 0.00005)], closed=True)
    out, n = vectorops.straighten(sliver)
    assert n == 0 and out is sliver
