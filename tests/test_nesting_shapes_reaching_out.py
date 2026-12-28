"""A closed shape that travels with a part but reaches out of its outline (a drawing whose lines cross) has its place in the
layout: the next part keeps the spacing from it too."""
from iyicam.core import clip, shapes
from iyicam.core.document import Project, VectorObject
from iyicam.nesting.nest import NestSettings
from iyicam.nesting.parts import group_parts, nest_objects, part_outline


def project():
    """A U with a bar across its bay, both ends of it in the legs, and a plate that would fit into the bay without it."""
    p = Project()
    s = p.sheets[0] if p.sheets else p.add_sheet("Sheet 1", 212, 212)
    s.width, s.height = 212, 212
    lid = p.layers[0].id
    u = VectorObject([shapes.polyline([(0, 0), (60, 0), (60, 140), (140, 140), (140, 0), (200, 0), (200, 200), (0, 200)], True)], lid)
    bar = VectorObject([shapes.polyline([(40, 80), (40, 60), (160, 60), (160, 80)], True)], lid)
    hole = VectorObject([shapes.circle((20, 100), 5)], lid)
    plates = [VectorObject([shapes.rectangle(300, 0, 60, 100)], lid)]
    s.vectors += [u, bar, hole, *plates]
    return p, s, u, bar, plates


def test_what_reaches_out_of_the_outline_is_part_of_it():
    p, s, u, bar, plates = project()
    part = next(q for q in group_parts(list(s.vectors)) if q.root is u)
    assert bar in part.members
    out = part_outline(part)
    assert not clip.offset(clip.boolean(part_outline(type(part)(bar)), out, "difference"), -0.05)
    part.members.remove(bar)                                   # (a hole that is inside changes nothing)
    assert abs(clip.area(part_outline(part)) - clip.area(part_outline(type(part)(u)))) < 1e-6


def test_the_next_part_keeps_its_distance_from_it():
    p, s, u, bar, plates = project()
    nest_objects(p, list(s.vectors), NestSettings(sheet_width=212, sheet_height=212, spacing=6, margin=5, time_limit=1,
                                                  rotations=[0.0]))
    where = next(q for q in p.sheets if bar in q.vectors)
    assert u in where.vectors and plates[0] not in where.vectors          # (it lay across the bar)
    assert any(plates[0] in q.vectors for q in p.sheets)
