"""Curves written as hundreds of tiny lines (DXF exports): cut along the vector they must not become a G1 every 0.3 mm."""
import math

import pytest
from conftest import add_tp, end_mill, make_project

from iyicam.cam.job import compute_all, sheet_toolpaths
from iyicam.cam.moves import ArcMove, Feed
from iyicam.cam.pathutil import machinable
from iyicam.core.geom import Contour, dist


def wave(step=0.33, length=200.0):
    n = round(length / step)
    return [(x, 30 + 15 * math.sin(x / 18)) for x in (length * i / n for i in range(n + 1))]


def ring(r=40.0, n=700):
    return [(60 + r * math.cos(2 * math.pi * i / n), 60 + 0.7 * r * math.sin(2 * math.pi * i / n)) for i in range(n)]


@pytest.mark.parametrize("pts,closed", [(wave(), False), (ring(), True)])
def test_tiny_lines_become_few_moves_on_the_same_path(pts, closed):
    c = Contour.polyline(pts, closed)
    m = machinable(c, 0.005)
    assert len(m.segs) < len(c.segs) / 8 and m.closed == closed
    assert m.start == c.start and m.end == c.end
    assert all(dist(a.b, b.a) < 1e-9 for a, b in zip(m.segs, m.segs[1:]))
    assert max(m.nearest(p)[3] for p in pts) <= 0.0051
    assert max(c.nearest(p)[3] for p in m.flatten(0.001)) <= 0.0051 + 0.001


def test_corners_and_long_lines_stay_as_drawn():
    square = Contour.polyline([(0, 0), (50, 0), (50, 30), (0, 30)], True)
    assert machinable(square) is square
    hexagon = Contour.polyline([(0.5 * math.cos(math.radians(a)), 0.5 * math.sin(math.radians(a)))
                                for a in range(0, 360, 60)], True)
    assert machinable(hexagon) is hexagon
    zigzag = Contour.polyline([(i * 0.5, 0.4 * (i % 2)) for i in range(40)], False)   # short, but every corner is meant
    assert machinable(zigzag) is zigzag
    # a sharp corner between two dense curves is still reached
    w = wave(length=60.0)
    v = w + [(60.0, w[-1][1] - 0.4 * i) for i in range(1, 60)]
    m = machinable(Contour.polyline(v, False))
    assert len(m.segs) < 25 and dist(m.nearest(w[-1])[2], w[-1]) <= 0.0051


@pytest.mark.parametrize("op,params", [("profile", {"side": "on", "cut_depth": 2.0, "tabs": False}),
                                       ("engrave", {"cut_depth": 2.0})])
def test_toolpath_along_a_dense_vector(op, params):
    p, s, objs = make_project([Contour.polyline(wave(), False), Contour.polyline(ring(), True)], thickness=4)
    add_tp(p, op, end_mill(6), params, objs)
    moves = [m for tp in sheet_toolpaths(p, compute_all(p), s) for m in tp.moves]
    cuts = [m for m in moves if isinstance(m, (Feed, ArcMove))]
    assert 10 < len(cuts) < 250          # (1300 points)
