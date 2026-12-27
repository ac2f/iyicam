"""The lead-in and lead-out of a cut never run into a part: not into the neighbour of a tight nest, not into the wall of a
small hole across from the start. Where the whole lead has no room it is made shorter, or left out, and that is said."""
import math

import pytest

from iyicam.builtins import ensure_registered
from iyicam.cam.job import compute_toolpath
from iyicam.cam.moves import ArcMove
from iyicam.core import clip, shapes, vectorops
from iyicam.core.document import Project, Selection, ToolpathDef, VectorObject
from iyicam.core.tooling import Tool

ensure_registered()


def cut(parts, **params):
    p = Project()
    if not p.sheets:
        p.add_sheet(None, 600, 400)
    s = p.sheets[0]
    objs = [VectorObject(list(cs), p.layers[0].id) for cs in parts]
    s.vectors += objs
    t = ToolpathDef("cut", "profile", Tool(diameter=4.0), {"side": "outside", "through": True, "lead_length": 5.0, **params},
                    Selection("vectors", [o.id for o in objs]))
    r = compute_toolpath(p, t, s)
    assert not r.error, r.error
    return r


def ways(result) -> list:
    """The ways of the centre of the tool below the top of the material."""
    lines, last = [], None
    for m in (m for tp in result.toolpaths for m in tp.moves if hasattr(m, "x")):
        if last is not None and min(last[2], m.z) < -0.01:
            if isinstance(m, ArcMove):
                a0, a1 = math.atan2(last[1] - m.cy, last[0] - m.cx), math.atan2(m.y - m.cy, m.x - m.cx)
                r, d = math.hypot(m.x - m.cx, m.y - m.cy), (a1 - a0) % math.tau or math.tau
                d, n = (d - math.tau if m.cw else d), 60
                lines.append([(m.cx + r * math.cos(a0 + d * k / n), m.cy + r * math.sin(a0 + d * k / n)) for k in range(n + 1)])
            elif math.dist(last[:2], (m.x, m.y)) > 1e-6:
                lines.append([last[:2], (m.x, m.y)])
        last = (m.x, m.y, m.z)
    return lines


def damage(result, material, radius=1.9) -> float:
    """How far (mm) the tool goes where it takes more than a tenth of a millimetre off the material."""
    near = clip.offset(material, radius)
    return sum(math.dist(a, b) for w in clip.clip_lines(ways(result), near) for a, b in zip(w, w[1:]))


def material(parts):
    return [poly for cs in parts for poly in vectorops.region(cs, 0.01)]


SHORT = "shorter lead"
ROW = [[shapes.rectangle(60 + i * 75, 60 + j * 75, 70, 70)] for i in range(3) for j in range(2)]     # (5 mm between them)


@pytest.mark.parametrize("ramp", ["none", "linear", "helix"])
@pytest.mark.parametrize("direction", ["climb", "conventional"])
@pytest.mark.parametrize("lead", ["arc", "line"])
def test_the_neighbour_of_a_tight_nest_is_left_whole(lead, direction, ramp):
    r = cut(ROW, lead=lead, direction=direction, ramp=ramp, overlap=3.0)
    assert damage(r, material(ROW)) < 0.01
    assert any(SHORT in w for w in r.warnings)


@pytest.mark.parametrize("radius", [2.5, 4.0, 6.0])
@pytest.mark.parametrize("lead", ["arc", "line"])
def test_the_wall_of_a_small_hole_is_left_whole(lead, radius):
    part = [[shapes.rectangle(60, 60, 70, 70), shapes.circle((95, 95), radius)]]
    r = cut(part, lead=lead)
    assert damage(r, material(part)) < 0.01
    assert any(SHORT in w for w in r.warnings) or (lead, radius) == ("line", 6.0)      # (across that one a line of 5 mm fits)


@pytest.mark.parametrize("lead", ["arc", "line"])
def test_an_inside_cut_stays_inside(lead):
    slot = [[shapes.rectangle(60, 60, 60, 7)]]
    r = cut(slot, lead=lead, side="inside")
    around = clip.boolean([[(0, 0), (300, 0), (300, 200), (0, 200)]], material(slot), "difference")
    assert damage(r, around) < 0.01
    assert any(SHORT in w for w in r.warnings)


@pytest.mark.parametrize("lead, chord", [("arc", 5.0 * math.sqrt(2)), ("line", 5.0)])
def test_with_room_the_lead_is_the_one_asked_for(lead, chord):
    r = cut([[shapes.rectangle(60, 60, 70, 70)]], lead=lead)
    assert not any(SHORT in w for w in r.warnings)
    low = [(m.x, m.y) for tp in r.toolpaths for m in tp.moves if hasattr(m, "x") and m.z < -0.01]
    assert math.dist(low[0], low[1]) == pytest.approx(chord, abs=0.01)      # (down, and along the lead to the cut)


def test_a_neighbour_that_comes_nearer_is_seen_though_the_part_did_not_change():
    """(The moves of a cut are kept for the next calculation: the lead depends on what stands round it as well.)"""
    alone = [[shapes.rectangle(60, 60, 70, 70)]]
    cut(alone, lead="arc")
    both = alone + [[shapes.rectangle(135, 60, 70, 70)], [shapes.rectangle(60, 135, 70, 70)], [shapes.rectangle(-15 + 0.5, 60, 69.5, 70)],
                    [shapes.rectangle(60, 5, 70, 50)]]
    assert damage(cut(both, lead="arc"), material(both)) < 0.01
