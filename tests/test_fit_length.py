"""Lengths of whole cutting steps: an LED neon strip is cut only at its marks (every 10 mm on many), what is left after the last
one does not light.  ``edit.fit_length`` makes every line of the selection a whole number of steps long."""
import math

import pytest

from conftest import make_project
from iyicam.core import shapes, vectorops
from iyicam.core.commands import CommandContext, run_command
from iyicam.core.geom import Arc, Bezier, Contour, Line
from iyicam.core.registry import REGISTRY


def whole(length, step):
    return abs(length / step - round(length / step)) * step < 1e-3


def mixed():
    """A line, an arc and a curve, one after the other."""
    return Contour([Line((0, 0), (53.3, 0)), Arc((53.3, 0), (73.3, 20), math.tan(math.pi / 8)),
                    Bezier((73.3, 20), (73.3, 60), (120, 50), (131, 88))], False)


@pytest.mark.parametrize("step", [5.0, 10.0, 25.0, 50.0])
@pytest.mark.parametrize("rounding", ["down", "nearest", "up"])
@pytest.mark.parametrize("ends", ["both", "start", "end"])
def test_open_lines_become_whole_steps_and_keep_their_path(step, rounding, ends):
    c = mixed()
    n = vectorops.fit_length(c, step, rounding, ends)
    L, M = c.length(), n.length()
    assert whole(M, step) and abs(M - L) < step
    assert {"down": M <= L, "up": M >= L, "nearest": abs(M - L) <= step / 2 + 1e-6}[rounding]
    assert (math.dist(n.start, c.start) < 1e-6) == (ends == "end")
    assert (math.dist(n.end, c.end) < 1e-6) == (ends == "start")
    if M < L:                                   # what is left lies on the drawing
        assert max(c.nearest(p)[3] for p in n.flatten(0.01)) < 0.02
    for a, b in zip(n.segs, n.segs[1:]):
        assert math.dist(a.b, b.a) < 1e-6


def test_15_mm_is_cut_to_10():
    n = vectorops.fit_length(Contour.polyline([(0, 0), (15, 0)]), 10.0)
    assert n.length() == pytest.approx(10.0)
    assert n.start == pytest.approx((2.5, 0)) and n.end == pytest.approx((12.5, 0))


def test_a_whole_length_stays_and_a_short_one_is_told():
    c = Contour.polyline([(0, 0), (120, 0)])
    assert vectorops.fit_length(c, 10.0) is c
    short = Contour.polyline([(0, 0), (7, 0)])
    assert vectorops.fit_length(short, 10.0) is None
    assert vectorops.fit_length(short, 10.0, "up").length() == pytest.approx(10.0)


def test_closed_lines():
    c = shapes.circle((40, 30), 50)
    s = vectorops.fit_length(c, 10.0)
    assert s.closed and s.length() == pytest.approx(310.0) and s.bbox().center == pytest.approx((40, 30))
    g = vectorops.fit_length(c, 10.0, "up", closed="gap")      # a gap cannot make it longer
    assert not g.closed and g.length() == pytest.approx(310.0)
    assert vectorops.fit_length(c, 10.0, closed="keep") is c


def test_the_command(tmp_path):
    p, s, objs = make_project([Contour.polyline([(0, 0), (153, 0)]), shapes.circle((200, 200), 50),
                               Contour.polyline([(0, 50), (6, 50)])])
    ctx = CommandContext(p, s, [o.id for o in objs])
    run_command(REGISTRY.commands["edit.fit_length"], ctx, {"step": 10.0})
    lengths = [o.contours[0].length() for o in s.vectors]
    assert lengths == pytest.approx([150.0, 310.0, 6.0])
    assert ctx.data["steps"] == 46 and ctx.data["too_short"] == 1 and len(ctx.warnings) == 1
