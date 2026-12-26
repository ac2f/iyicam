"""Screw holes of the plates of a nesting: every plate its own settings."""
import math

from conftest import end_mill, make_project
from iyicam.core import clip, shapes
from iyicam.core.document import VectorObject, project_from_dict, project_to_dict
from iyicam.core.stock import StockItem, shaped_plate
from iyicam.nesting import plate_holes as PH
from iyicam.nesting.nest import NestSettings
from iyicam.nesting.parts import nest_objects


def holes_of(p, s):
    return [o.bbox() for o in s.vectors if PH.is_hole(p, o)]


def centre(bb):
    return ((bb.xmin + bb.xmax) / 2, (bb.ymin + bb.ymax) / 2)


def clear(p, s, least):
    """No part comes nearer to a hole than ``least`` (edge to edge)."""
    parts = [o for o in s.vectors if not PH.is_hole(p, o)]
    for bb in holes_of(p, s):
        c, r = centre(bb), bb.width / 2
        for o in parts:
            assert not clip.point_in_region(c, [k.flatten(0.05) for k in o.contours])
            assert min(k.nearest(c)[3] for k in o.contours) - r >= least - 0.1


def job(n=14, size=(120.0, 90.0)):
    p, s, objs = make_project([shapes.rectangle(0, 0, *size)], size=(600, 400))
    return p, s, objs, {objs[0].id: n}


SETTINGS = NestSettings(600, 400, margin=20.0, spacing=8.0, iterations=2)


def test_holes_first_the_parts_keep_clear_and_every_plate_has_its_own():
    p, s, objs, q = job(20)
    small = StockItem("Small", 420, 300, None, 1, True, holes={"diameter": 6.0, "bottom_spacing": 100.0, "top_on": False,
                                                                "left_on": False, "right_on": False})
    out = nest_objects(p, objs, SETTINGS, q, stock=[small], plate_holes={PH.RESERVE: {"diameter": 3.0}})
    assert not out.unplaced and len(out.sheets) >= 2
    a = next(s for s, m in zip(out.sheets, out.plates) if isinstance(m, StockItem))
    bbs = holes_of(p, a)
    assert bbs and {round(b.width, 3) for b in bbs} == {6.0} and all(abs(centre(b)[1] - 10) < 1e-6 for b in bbs)
    clear(p, a, 7.0)
    for b in out.sheets:
        if b is not a:
            assert {round(k.width, 3) for k in holes_of(p, b)} == {3.0}
            clear(p, b, 7.0)
    assert len(out.holes) == len(out.sheets) and all(miss == 0 for _s, _n, miss in out.holes)


def test_a_plate_without_settings_gets_none_and_after_keeps_the_layout():
    p, s, objs, q = job(6)
    out = nest_objects(p, objs, SETTINGS, q, stock=[StockItem("A", 600, 400, None, 0)])
    assert not any(holes_of(p, k) for k in out.sheets) and not out.holes
    q0 = job(6)
    o0 = nest_objects(q0[0], q0[2], SETTINGS, q0[3], stock=[StockItem("A", 600, 400, None, 0)])
    p, s, objs, q = job(6)
    out = nest_objects(p, objs, SETTINGS, q, stock=[StockItem("A", 600, 400, None, 0, holes={"when": "after"})])
    assert [(pl.x, pl.y) for pl in out.result.placements] == [(pl.x, pl.y) for pl in o0.result.placements]
    assert holes_of(p, out.sheets[0])
    clear(p, out.sheets[0], 6.0)


def test_along_the_outline_of_a_leftover_and_the_drilling_toolpath():
    p, s, objs, q = job(3, (60, 40))
    disc = shaped_plate("circle", "Disc", 1, True, None, diameter=400.0)
    disc.holes = PH.stored({"bottom_margin": 15.0, "bottom_spacing": 150.0, "tool": end_mill(4.0), "through": False, "depth": 7.0})
    out = nest_objects(p, objs, SETTINGS, q, stock=[disc])
    sh = out.sheets[0]
    c = [centre(b) for b in holes_of(p, sh)]
    assert len(c) == math.ceil(math.pi * 370 / 150) and all(abs(math.dist(k, (200, 200)) - 185) < 0.6 for k in c)
    t = p.toolpaths[0]
    assert t.op == "drill" and t.tool.diameter == 4.0 and t.params["cut_depth"] == 7.0 and t.sheet_ids == [sh.id]
    assert len(p.vectors_for(t, sh)) == len(c)


def test_the_holes_of_a_sheet_are_made_again_not_twice():
    p, s, objs, q = job(2)
    own = {s.id: {"diameter": 5.0}}
    nest_objects(p, objs, SETTINGS, q, use_sheets=[s], new_sheets=False, plate_holes=own)
    n = len(holes_of(p, s))
    assert n
    objs = [o for o in s.vectors if not PH.is_hole(p, o)]
    nest_objects(p, objs, SETTINGS, None, use_sheets=[s], new_sheets=False, plate_holes={s.id: {"diameter": 7.0}})
    assert len(holes_of(p, s)) == n and {round(b.width, 3) for b in holes_of(p, s)} == {7.0}


def test_the_settings_are_kept_with_the_plate_in_the_project():
    p, s, objs, q = job()
    p.stock = [StockItem("A", 600, 400, None, 2, holes=PH.stored(PH.complete({"diameter": 6.0, "tool": end_mill(6.0)})))]
    import json
    back = project_from_dict(json.loads(json.dumps(project_to_dict(p)))).stock[0]
    v = PH.complete(back.holes)
    assert v["diameter"] == 6.0 and v["tool"].diameter == 6.0 and back.copy().holes == back.holes
    assert PH.summary(None) == "none" and PH.summary({"diameter": 6.0}).startswith("Ø6 mm, every 300 mm")
    assert StockItem.from_dict({"width": 5, "height": 5, "holes": "x"}).holes is None


def test_a_picture_is_no_part_and_no_obstacle():
    from iyicam.core.picture import Picture, frame, png
    import numpy as np
    p, s, objs, q = job(1)
    s.vectors.append(VectorObject([frame((0, 0), (600, 0), (600, 400), (0, 400))], p.layers[0].id, "Photo",
                                  picture=Picture(png(np.zeros((2, 3, 3), np.uint8)), 3, 2)))
    out = nest_objects(p, list(s.vectors), SETTINGS, q, use_sheets=[s], new_sheets=False)
    assert out.placed == 1 and any(o.picture for o in s.vectors)
