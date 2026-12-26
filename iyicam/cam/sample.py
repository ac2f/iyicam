"""What a toolpath does in depth, on a small shape: the real strategy calculated with the settings, the tool and the heights as
they are, seen from the side.  The window of a toolpath plays it (gui/depth_view.py)."""
from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field

from ..core import shapes
from ..core.document import Project, Selection, ToolpathDef, VectorObject
from ..core.registry import REGISTRY, Registry
from ..core.tooling import Tool
from .job import compute_toolpath
from .moves import ArcMove, DrillCycle, Dwell, Feed, Rapid, arc_sweep, drill_expand

RAPID, CUT, PLUNGE, WAIT = range(4)
MOST_PASSES = 40                      # more than this are not told apart: the sample is cut in this many
MOST_POINTS = 60000


@dataclass
class Sample:
    #: (x, z, kind of the move that ends here, in front?) - a move behind the section that is shown (the far side of an outline)
    points: list[tuple[float, float, int, bool]] = field(default_factory=list)
    passes: list[float] = field(default_factory=list)      # the depths it cuts along, from the top down
    count: int = 0                                         # how many passes the settings really give
    pecks: int = 0                                         # how many times a drill goes in for one hole
    zmin: float = 0.0
    depth: float | None = None                             # as deep as the settings say
    start_depth: float = 0.0
    tool: Tool | None = None
    error: str = ""


def _num(v, default: float = 0.0) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else default


def _shape(op_id: str, values: dict, tool: Tool) -> list:
    """Something to cut that is long enough to see the ramps and wide enough for the tool: ``contours``."""
    D = max(tool.diameter, 0.2)
    ramp = _num(values.get("ramp_length")) if values.get("ramp", values.get("entry", "none")) not in ("none", "plunge", None) else 0.0
    length = max(9.0 * D, 2.6 * ramp, 30.0)
    if values.get("tabs"):
        length = max(length, 5.0 * (_num(values.get("tab_length")) + D), 1.6 * _num(values.get("tab_min_length")))
    if op_id == "drill":
        return [shapes.circle((i * 5.0 * D, 0.0), D / 2) for i in range(2)]
    if op_id == "fluting":
        if values.get("ramp_units") == "length":
            length = max(length, 1.6 * (_num(values.get("ramp_start")) + _num(values.get("ramp_end"))))
        return [shapes.line((0.0, 0.0), (length, 0.0))]
    if op_id in ("vcarve", "inlay"):
        flat = _num(values.get("flat_depth"))
        wide = 0.7 * D if not flat else 2.0 * flat * math.tan(tool.half_angle()) + 0.6 * D
        return [shapes.rectangle(0, 0, max(length, 4 * wide), wide)]
    if op_id == "pocket":
        return [shapes.rectangle(0, 0, length, 4.0 * D + 2.5 * _num(values.get("helix_radius")))]
    return [shapes.rectangle(0, 0, length, 4.0 * D)]


def sample(op_id: str, params: dict, tool: Tool, thickness: float, safe_z: float, clearance: float,
           registry: Registry = REGISTRY) -> Sample:
    """The moves of the operation on a small shape, projected on X and Z."""
    out = Sample(tool=tool)
    cls = registry.operations.get(op_id)
    if cls is None:
        out.error = "Unknown toolpath type"
        return out
    values = cls(dict(params)).values
    out.start_depth = _num(values.get("start_depth"))
    out.depth = cls(dict(params)).planned_depth(thickness, tool)
    p = Project("Sample")
    p.material.thickness, p.material.safe_z, p.material.clearance = thickness, safe_z, clearance
    params, tool = dict(params), copy.deepcopy(tool)
    # (as many passes and rows as can be seen: a fine pass is not worth the wait here)
    deep = max((out.depth or 0.0) - out.start_depth, 0.0)
    step = _num(values.get("peck")) or deep if op_id == "drill" else _num(values.get("stepdown")) or tool.stepdown
    out.count = max(1, math.ceil(deep / step - 1e-6)) if step > 0 else 1
    if op_id == "drill":
        out.pecks = out.count
    elif out.count > MOST_PASSES:
        tool.stepdown = deep / MOST_PASSES
        if "stepdown" in params:
            params["stepdown"] = 0.0
    tool.stepover = max(tool.stepover, 0.4 * tool.diameter)
    if "stepover" in params:
        params["stepover"] = 0.0
    params.pop("rest_from", None)
    if "resolution" in params:
        params["resolution"] = max(0.1, _num(params["resolution"], 0.1))
    contours = _shape(op_id, values, tool)
    boxes = [c.bbox() for c in contours]
    x0, y0 = min(b.xmin for b in boxes), min(b.ymin for b in boxes)
    x1, y1 = max(b.xmax for b in boxes), max(b.ymax for b in boxes)
    pad = 3.0 * tool.diameter + 60.0
    from ..core.geom import Transform
    move = Transform.translate(pad - x0, pad - y0)
    s = p.sheets[0]
    s.width, s.height = x1 - x0 + 2 * pad, y1 - y0 + 2 * pad
    objs = [VectorObject([c], p.layers[0].id) for c in contours]
    for o in objs:
        o.transform(move)
    s.vectors.extend(objs)
    d = ToolpathDef("Sample", op_id, tool, params, Selection("vectors", [o.id for o in objs]))
    p.toolpaths.append(d)
    res = compute_toolpath(p, d, s, registry, tolerance=0.02, events=[], check_cut=False)
    if res.error:
        out.error = res.error
        return out
    # an outline is shown as its near side is cut; what is done on the far side goes on behind it
    middle = pad + (y1 - y0) / 2 if op_id in ("profile", "engrave") else math.inf
    pts = out.points
    pos = None
    for tp in res.toolpaths:
        for m in tp.moves:
            if isinstance(m, Dwell):
                if pts:
                    pts.append((pts[-1][0], pts[-1][1], WAIT, True))
                continue
            steps = drill_expand(pos[2] if pos else safe_z, m) if isinstance(m, DrillCycle) else [m]
            for q in steps:
                if isinstance(q, Dwell):
                    pts.append((pts[-1][0], pts[-1][1], WAIT, True))
                    continue
                if not isinstance(q, (Rapid, Feed, ArcMove)):
                    continue
                if pos is None:
                    pos = (q.x, q.y, max(q.z, safe_z))
                    pts.append((pos[0], pos[2], RAPID, True))
                kind = RAPID if isinstance(q, Rapid) else PLUNGE if q.z < pos[2] - 1e-6 else CUT
                if isinstance(q, ArcMove):
                    sw = arc_sweep(pos[0], pos[1], q)
                    r = math.hypot(pos[0] - q.cx, pos[1] - q.cy)
                    a0 = math.atan2(pos[1] - q.cy, pos[0] - q.cx)
                    n = max(1, int(abs(sw) / 0.35) + 1)
                    for k in range(1, n + 1):
                        x, y = q.cx + r * math.cos(a0 + sw * k / n), q.cy + r * math.sin(a0 + sw * k / n)
                        pts.append((x, pos[2] + (q.z - pos[2]) * k / n, kind, y <= middle))
                else:
                    pts.append((q.x, q.z, kind, (q.y + pos[1]) / 2 <= middle))
                pos = (q.x, q.y, q.z)
                if len(pts) > MOST_POINTS:
                    out.error = "Too many moves to show"
                    return out
    if not pts and out.depth is not None and out.depth <= 1e-9:      # (nothing is cut: the tool stays over the material)
        pts += [(pad, safe_z, RAPID, True), (pad + x1 - x0, safe_z, RAPID, True)]
    if pts:
        out.zmin = min(z for _x, z, _k, _f in pts)
        level = {round(b[1], 3) for a, b in zip(pts, pts[1:]) if b[2] != RAPID and abs(a[1] - b[1]) < 1e-6 and b[1] < -1e-6}
        out.passes = sorted(level, reverse=True)
    return out
