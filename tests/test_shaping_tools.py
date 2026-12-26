"""Shaping (combine, break apart, inside from outside, divide, knife ...), colours, order, and the waste as vectors."""
import math

import numpy as np
import pytest

from conftest import make_project
from iyicam.builtins import ensure_registered
from iyicam.core import colour, shapes
from iyicam.core.commands import CommandContext, CommandError, run_command
from iyicam.core.document import VectorObject
from iyicam.core.geom import Contour
from iyicam.core.picture import Picture, frame, png
from iyicam.core.registry import REGISTRY


def do(p, s, cid, objs=(), **values):
    ensure_registered(REGISTRY)
    ctx = CommandContext(p, s, [o.id for o in objs])
    run_command(REGISTRY.commands[cid], ctx, values)
    ctx.now = s.pick(ctx.new_selection or [])
    return ctx


def area(o):
    from iyicam.core import clip, vectorops
    return abs(clip.area(vectorops.region(o.contours)))


def rect(x, y, w, h):
    return shapes.rectangle(x, y, w, h)


def test_combine_and_break_apart_keep_colours_and_toolpaths():
    from iyicam.core.document import Selection, ToolpathDef
    from conftest import end_mill
    p, s, (a, b) = make_project([rect(0, 0, 100, 100), rect(30, 30, 40, 40)])
    a.fill, a.stroke = "#e31e24", colour.NONE
    p.toolpaths.append(ToolpathDef("t", "profile", end_mill(6.0), {}, Selection("vectors", [a.id, b.id])))
    one, = do(p, s, "shape.combine", [a, b]).now
    assert len(s.vectors) == 1 and one.fill == "#e31e24" and abs(area(one) - 8400) < 1
    assert p.toolpaths[0].selection.vector_ids == [one.id]
    two = do(p, s, "shape.break_apart", [one]).now
    assert [round(area(o)) for o in two] == [10000, 1600] and all(o.fill == "#e31e24" for o in two)
    assert set(p.toolpaths[0].selection.vector_ids) == {o.id for o in two}
    with pytest.raises(CommandError):
        do(p, s, "shape.break_apart", two)


def rings():
    """A word of two letters O, one with an island: one vector."""
    cs = [shapes.circle((50, 50), 40), shapes.circle((50, 50), 20), shapes.circle((50, 50), 5),
          shapes.circle((150, 50), 40), shapes.circle((150, 50), 20)]
    p, s, _ = make_project([])
    o = VectorObject(cs, p.layers[0].id, "OO")
    s.vectors.append(o)
    return p, s, o


def test_separate_inside_from_outside():
    p, s, o = rings()
    out, inn = do(p, s, "shape.separate", [o]).now
    assert len(out.contours) == 2 and len(inn.contours) == 3 and "inside" in inn.name
    p, s, o = rings()
    lv = do(p, s, "shape.separate", [o], how="levels").now
    assert [len(k.contours) for k in lv] == [2, 2, 1]
    p, s, o = rings()
    letters = do(p, s, "shape.separate", [o], how="pieces").now
    assert sorted(len(k.contours) for k in letters) == [1, 2, 2]
    assert sorted(round(area(k)) for k in letters)[1:] == [round(math.pi * 1200)] * 2 or \
        all(abs(area(k) - math.pi * 1200) < 5 for k in letters if len(k.contours) == 2)
    p, s, o = rings()
    do(p, s, "shape.separate", [o], inside="delete")
    assert len(s.vectors) == 1 and len(s.vectors[0].contours) == 2
    p, s, o = rings()
    ctx = do(p, s, "shape.separate", [o], inside="layer", select="inside")
    assert p.layer(ctx.now[0].layer_id).name == "Inside" and len(ctx.now) == 1


def test_exclude_divide_and_knife():
    mk = lambda: make_project([rect(0, 0, 100, 100), rect(50, 50, 100, 100)])
    p, s, objs = mk()
    x, = do(p, s, "shape.exclude", objs).now
    assert abs(area(x) - 15000) < 1
    p, s, objs = mk()
    objs[1].fill = "#00a0e3"
    pcs = do(p, s, "shape.divide", objs).now
    assert sorted(round(area(o)) for o in pcs) == [2500, 7500, 7500]
    assert sum(o.fill == "#00a0e3" for o in pcs) == 2 and len(s.vectors) == 3
    p, s, objs = make_project([rect(0, 0, 100, 100)])
    line = VectorObject([Contour.polyline([(-10, 30), (110, 30)], closed=False)], p.layers[0].id)
    short = VectorObject([Contour.polyline([(50, 80), (50, 60)], closed=False)], p.layers[0].id)
    s.vectors += [line, short]
    got = do(p, s, "shape.knife", [objs[0], line]).now
    assert sorted(round(area(o)) for o in got) == [3000, 7000] and line not in s.vectors
    with pytest.raises(CommandError):
        do(p, s, "shape.knife", [got[0], short])


def test_colours_and_order():
    p, s, (a, b, c) = make_project([rect(0, 0, 10, 10), rect(20, 0, 10, 10), rect(40, 0, 10, 10)])
    do(p, s, "colour.fill", [a], kind="linear", colour="#ff0000", colour2="#0000ff", angle=90)
    g = colour.gradient(a.fill)
    assert g.kind == "linear" and g.at == (90,) and g.stops[1][1] == "#0000ff"
    do(p, s, "colour.line", [a, b], line="own", colour="#009846", width=2.0)
    assert a.stroke == b.stroke == "#009846" and b.stroke_width == 2.0
    do(p, s, "colour.copy", [c, a])
    assert (c.fill, c.stroke) == (a.fill, a.stroke)
    assert len(do(p, s, "colour.select", [a]).now) == 2
    do(p, s, "colour.layers", by="line")
    assert p.layer(a.layer_id).name == "Colour #009846" and p.layer(a.layer_id).color == "#009846"
    do(p, s, "colour.none", [a])
    assert a.fill is None and a.stroke is None
    do(p, s, "order.front", [a])
    assert s.vectors[-1] is a
    do(p, s, "order.backward", [a])
    assert s.vectors[1] is a
    do(p, s, "order.back", [c])
    assert s.vectors[0] is c
    do(p, s, "order.forward", [c])
    assert s.vectors[1] is c


def photo(p, box=(0, 0, 60, 40)):
    x, y, w, h = box
    return VectorObject([frame((x, y), (x + w, y), (x + w, y + h), (x, y + h))], p.layers[0].id, "Photo",
                        picture=Picture(png(np.zeros((4, 6, 3), np.uint8)), 6, 4))


def test_pictures_are_put_in_shapes_and_left_alone_by_the_rest():
    p, s, (a, b) = make_project([rect(10, 10, 20, 20), rect(20, 20, 20, 20)])
    pic = photo(p)
    s.vectors.append(pic)
    do(p, s, "shape.picture_in", [pic, a])
    assert len(pic.contours) == 2 and a in s.vectors
    do(p, s, "shape.picture_out", [pic])
    assert len(pic.contours) == 1
    do(p, s, "edit.weld", [a, b, pic])
    assert pic in s.vectors and len(pic.contours) == 1 and not pic.locked_starts
    for cid in ("edit.reverse", "edit.explode", "corner.fillet"):
        with pytest.raises(CommandError):
            do(p, s, cid, [pic])


def test_the_waste_of_a_sheet_as_vectors():
    from iyicam.core import clip
    p, s, objs = make_project([rect(50, 50, 200, 200)], size=(600, 400))
    hole = VectorObject([shapes.circle((150, 150), 60)], p.layers[0].id)
    s.vectors += [hole, photo(p, (300, 100, 200, 200))]
    ctx = do(p, s, "create.waste", clearance=5.0, min_width=20.0, min_area=1000.0)
    outer, inner = ctx.now                              # (what is round the part, the piece that falls out of its hole)
    assert abs(area(outer) - (600 * 400 - 210 ** 2 + (4 - math.pi) * 25)) < 60
    assert abs(area(inner) - math.pi * 55 ** 2) < 20
    assert p.layer(outer.layer_id).name == "Waste" and abs(ctx.data["percent"] - 100 * ctx.data["area"] / 240000) < 1e-6
    n = len(s.vectors)
    do(p, s, "create.waste", clearance=5.0, min_width=20.0, min_area=1000.0)         # (made again, not on top of the old one)
    assert len(s.vectors) == n
    do(p, s, "create.waste", clearance=5.0, holes=False, together=True)
    assert sum(p.layer(o.layer_id).name == "Waste" for o in s.vectors) == 1
    # narrow strips and small pieces are left out; a border too
    ctx = do(p, s, "create.waste", clearance=5.0, min_width=60.0, min_area=1.0, holes=False)
    region = [k.flatten(0.05) for o in ctx.now for k in o.contours]
    assert clip.point_in_region((500, 200), region) and not clip.point_in_region((20, 150), region)
    ctx = do(p, s, "create.waste", edge=20.0, min_width=0.0, min_area=1.0)
    assert min(o.bbox().xmin for o in ctx.now) >= 19.9
    # what is drawn as waste is in nobody's way when parts are nested onto the sheet
    from iyicam.nesting.nest import NestSettings
    from iyicam.nesting.parts import nest_objects
    extra = VectorObject([rect(1000, 0, 100, 100)], p.layers[0].id)
    s.vectors.append(extra)
    out = nest_objects(p, [extra], NestSettings(600, 400, margin=5, spacing=5, iterations=1), use_sheets=[s], new_sheets=False)
    assert out.placed == 1


def test_waste_of_a_part_in_a_hole_of_another():
    p, s, objs = make_project([rect(50, 50, 300, 300), rect(100, 100, 200, 200), rect(170, 170, 60, 60)], size=(600, 400))
    ctx = do(p, s, "create.waste", clearance=0.0, min_width=0.0, min_area=1.0)
    assert sorted(round(area(o)) for o in ctx.now) == [200 * 200 - 60 * 60, 600 * 400 - 300 * 300]
