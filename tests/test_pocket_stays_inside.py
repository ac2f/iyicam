"""The tool of a pocket never goes into its wall or its islands, whatever the way of clearing and of going down."""
import math

import numpy as np
import pytest

from iyicam.builtins import ensure_registered
from iyicam.cam.job import compute_toolpath
from iyicam.cam.moves import ArcMove
from iyicam.core import clip, shapes, vectorops
from iyicam.core.document import Project, Selection, ToolpathDef, VectorObject
from iyicam.core.geom import Contour
from iyicam.core.tooling import Tool

ensure_registered()


def star(cx, cy, r, n=5):
    return Contour.polyline([(cx + (r if i % 2 else r * 0.6) * math.cos(0.3 + i * math.pi / n),
                              cy + (r if i % 2 else r * 0.6) * math.sin(0.3 + i * math.pi / n)) for i in range(2 * n)], True)


AREAS = {"star": lambda: [star(100, 100, 24)],
         "round, with an island": lambda: [shapes.circle((100, 100), 30), shapes.rectangle(94, 95, 14, 9)]}


def pocket(contours, **params):
    p = Project()
    if not p.sheets:
        p.add_sheet(None, 400, 300)
    s = p.sheets[0]
    v = VectorObject(contours, p.layers[0].id)
    s.vectors.append(v)
    t = ToolpathDef("pocket", "pocket", Tool(diameter=4.0), {"through": False, "cut_depth": 3.0, **params},
                    Selection("vectors", [v.id]))
    r = compute_toolpath(p, t, s)
    assert not r.error, r.error
    return r


def centres(result):
    """Where the centre of the tool is below the top of the material, every 0.1 mm."""
    out, last = [], None
    for m in (m for tp in result.toolpaths for m in tp.moves if hasattr(m, "x")):
        if last is not None and min(last[2], m.z) < -0.01:
            if isinstance(m, ArcMove):
                a0, a1 = math.atan2(last[1] - m.cy, last[0] - m.cx), math.atan2(m.y - m.cy, m.x - m.cx)
                r, d = math.hypot(m.x - m.cx, m.y - m.cy), (a1 - a0) % math.tau or math.tau
                d = d - math.tau if m.cw else d
                n = max(1, math.ceil(abs(d) * r / 0.1))
                out += [(m.cx + r * math.cos(a0 + d * k / n), m.cy + r * math.sin(a0 + d * k / n)) for k in range(n + 1)]
            else:
                n = max(1, math.ceil(math.dist(last[:2], (m.x, m.y)) / 0.1))
                out += [(last[0] + (m.x - last[0]) * k / n, last[1] + (m.y - last[1]) * k / n) for k in range(n + 1)]
        last = (m.x, m.y, m.z)
    return np.array(out)


@pytest.mark.parametrize("entry", ["plunge", "ramp", "helix"])
@pytest.mark.parametrize("way", [{"strategy": "offset"}, *({"strategy": "raster", "raster_dir": d, "profile_pass": b}
                                                         for d in ("x", "y") for b in ("none", "first", "last"))],
                         ids=lambda w: "-".join(w.values()))
@pytest.mark.parametrize("area", list(AREAS))
def test_the_wall_is_left_whole(area, way, entry):
    contours = AREAS[area]()
    pts = centres(pocket(contours, entry=entry, **way))
    allowed = clip.offset(vectorops.region(contours, 0.005), -(2.0 - 0.03))
    assert len(pts) and clip.region_mask(pts, allowed).all()


@pytest.mark.parametrize("bounds", ["none", "last"])
def test_away_from_the_wall_nothing_is_left(bounds):
    """(A stepover close to the tool leaves cusps where the lines end at an island: those are still cleaned up.)"""
    contours = AREAS["round, with an island"]()
    pts = centres(pocket(contours, strategy="raster", profile_pass=bounds, stepover=3.8))
    region = vectorops.region(contours, 0.005)
    keep = clip.offset(region, -4.05 if bounds == "none" else -0.05)          # (none: what a pass along the wall would take stays)
    x, y = np.meshgrid(np.arange(70, 131, 0.7), np.arange(70, 131, 0.7))
    grid = np.c_[x.ravel(), y.ravel()]
    grid = grid[clip.region_mask(grid, clip.offset(clip.offset(keep, -2.0), 1.95) if bounds == "last" else keep)]
    d2 = np.min(((grid[:, None, :] - pts[None, :, :]) ** 2).sum(-1), axis=1)
    assert len(grid) > 100 and np.sqrt(d2.max()) < 2.02
