"""Screw holes along the edges of a sheet that hold the material down, where the tool does not go."""
import math

from conftest import make_project

from iyicam.cam import screwholes as SH
from iyicam.core import shapes
from iyicam.core.commands import CommandContext, run_command
from iyicam.core.registry import REGISTRY


def edges(**over):
    e = {k: SH.Edge(True, 10.0, 300.0) for k in SH.EDGES}
    for k, v in over.items():
        e[k] = v
    return e


def test_holes_spread_evenly_from_corner_to_corner_once_each():
    r = SH.place(1000, 600, edges(), [], 4.0)
    assert not r.missing and r.moved == 0
    xs = sorted(x for x, y in r.holes if abs(y - 10) < 1e-6)
    assert xs[0] == 10 and xs[-1] == 990 and len(xs) == 5           # (980 mm in at most 300 mm steps: 4 gaps)
    assert len(r.holes) == len({(round(x, 3), round(y, 3)) for x, y in r.holes})   # (no corner twice)
    assert len(r.holes) == 2 * 5 + 2 * 1                             # (the sides: only their middle, 580 mm)


def test_an_edge_switched_off_has_none_and_each_edge_its_own_spacing():
    r = SH.place(1000, 600, edges(top=SH.Edge(False, 10, 300), left=SH.Edge(True, 20, 100)), [], 4.0)
    top = [x for x, y in r.holes if abs(y - 590) < 1e-6]
    assert sorted(top) == [20, 990]                                  # (only the ends of the sides: their corners)
    left = [p for p in r.holes if abs(p[0] - 20) < 1e-6]
    assert len(left) >= 6                                            # (590 mm at 100 mm steps)


def test_a_hole_where_the_tool_cuts_moves_to_the_nearest_free_place():
    # a part reaching to 5 mm from the bottom edge across the middle: the 10 mm line there is taken
    part = [(400, 5), (600, 5), (600, 200), (400, 200)]
    r = SH.place(1000, 600, edges(), [part], 4.0, room=1.0, along_tolerance=150, edge_tolerance=3)
    bottom = [p for p in r.holes if p[1] < 20]
    for x, y in bottom:                                              # (none on the part, all keep the room)
        assert not (400 - 3 < x < 600 + 3)
    assert r.moved >= 1 and not r.missing


def test_no_free_place_within_the_tolerance_is_said():
    part = [(0, 0), (1000, 0), (1000, 40), (0, 40)]                  # (the whole bottom strip is cut)
    r = SH.place(1000, 600, edges(), [part], 4.0, along_tolerance=50, edge_tolerance=3)
    assert r.missing and all(p[1] > 40 for p in r.holes)


def test_the_command_makes_circles_on_their_own_layer_and_replaces_them():
    from iyicam.builtins import ensure_registered
    reg = ensure_registered(REGISTRY)
    p, s, objs = make_project([shapes.rectangle(100, 3, 300, 200)])
    for _ in range(2):
        ctx = CommandContext(p, s, [])
        run_command(reg.commands["create.screw_holes"], ctx, {"keep_from": "vectors", "vector_distance": 3.0})
    holes = [o for o in s.vectors if o.name == "Screw hole"]
    assert holes and len(holes) == len({o.id for o in holes})
    assert all(p.layer(o.layer_id).name == "Screw holes" for o in holes)
    n = len(holes)
    ctx = CommandContext(p, s, [])
    run_command(reg.commands["create.screw_holes"], ctx, {"keep_from": "vectors", "vector_distance": 3.0})
    assert len([o for o in s.vectors if o.name == "Screw hole"]) == n          # (made again, not added to)
    for o in holes:
        c = o.bbox().center
        assert not (100 - 3 - 3 < c[0] < 400 + 3 + 3 and c[1] < 203 + 5)          # (none on the part)
    assert math.isclose(holes[0].bbox().width, 4.0, rel_tol=1e-3)
