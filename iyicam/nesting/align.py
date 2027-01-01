"""Alignment lines: short open lines cut along the edges of a sheet, to lay it on the machine again later exactly as it was.

A line on the right or the left edge runs along Y and gives the X of the machine, one on the top or the bottom edge runs along X
and gives the Y. All the lines of an edge have the same coordinate, so two of them also show whether the sheet lies straight. They
are in line with the screw holes of the edge when it has some, between the screws and away from them, and off the parts. As the
material between and beside the parts that are cut is gone, they are put on what is left past the parts when there is room.

The values are the ones of the G-code (from the XY origin of the project), whole millimetres wherever that is possible: they are
written on the sheet beside the lines. The layer "Alignment lines" is no part: nothing is nested onto a line, and a line that is there
stays when the sheet is nested onto again."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from ..core import clip, shapes
from ..core.document import Layer, Project, Selection, Sheet, ToolpathDef, VectorObject
from ..core.params import Param

LAYER = "Alignment lines"
NAME = "Alignment line"
SIDES = ("right", "top", "left", "bottom")
COUNTS = {"right": 1, "top": 2, "left": 0, "bottom": 0}
STEP = 0.5                  # mm between the places looked at along an edge
APART = 10.0                # mm between two lines, at least
STRIP = 60.0                # what is left between the parts and an edge, narrower than this, goes with the parts
EDGE_ZONE = 80.0            # a screw hole nearer to an edge than this is one of that edge


def align_params(prefix: str = "", group: str | None = None, visible: dict | None = None) -> list[Param]:
    """The settings of the lines (of the command, and with a prefix of a nesting)."""
    def p(name, *args, **kw):
        if group:
            kw["group"] = group
        if visible:
            kw["visible"] = visible
        return Param(prefix + name, *args, **kw)
    return [
        p("right", "Lines on the right edge (for X)", "int", COUNTS["right"], min=0, max=10),
        p("top", "Lines on the top edge (for Y)", "int", COUNTS["top"], min=0, max=10,
          help="Two lines on an edge have the same value: with both of them on it, the sheet lies straight"),
        p("left", "Lines on the left edge (for X)", "int", COUNTS["left"], min=0, max=10),
        p("bottom", "Lines on the bottom edge (for Y)", "int", COUNTS["bottom"], min=0, max=10),
        p("length", "Length of a line", "length", 40.0, min=2.0),
        p("with_screws", "In line with the screw holes of the edge", "bool", True,
          help="When the edge has screw holes. Off, or without any: at the distance below"),
        p("margin", "Distance from the edge", "length", 10.0, min=0.5),
        p("screw_room", "Room to the screws (from the edge of the hole)", "length", 15.0, min=0.0,
          help="The head of the screw must be clear of the tool"),
        p("vector_distance", "Distance from the parts", "length", 8.0, min=0.0,
          help="At least how far the cuts round the parts reach"),
        p("past", "On what is left past the parts", "bool", True,
          help="What lies beside the parts is cut away with them. When there is no room past them, the whole edge is used"),
        p("tool", "Toolpath with the tool (none = only the lines)", "tool", None),
        p("depth", "Depth of the lines", "length", 0.5, min=0.01)]


def complete(values: dict | None, prefix: str = "") -> dict:
    """The settings with what is missing or not right as the program comes."""
    from .plate_holes import _tool
    values = values or {}
    out = {}
    for p in align_params():
        v = values.get(prefix + p.name, p.default)
        if p.kind == "tool":
            out[p.name] = _tool(v)
            continue
        try:
            out[p.name] = p.coerce(v)
        except (TypeError, ValueError, KeyError, IndexError):
            out[p.name] = p.default
    return out


def is_line(project: Project, o: VectorObject) -> bool:
    layer = project.layer(o.layer_id)
    return layer is not None and layer.name == LAYER


@dataclass
class Mark:
    """A line: the edge it belongs to, the axis it gives, its value and its middle (both as the G-code has them)."""
    side: str
    axis: str
    value: float
    middle: tuple[float, float]
    id: str = ""


@dataclass
class Made:
    sheet: Sheet
    lines: list[VectorObject] = field(default_factory=list)
    missing: dict[str, int] = field(default_factory=dict)      # edge -> lines that found no room
    beside: int = 0                                            # lines beside the parts: no room past them


def origin(project: Project, sheet: Sheet) -> tuple[float, float]:
    from ..post.engine import ORIGINS
    fx, fy = ORIGINS.get(project.material.xy_origin, (0.0, 0.0))
    return fx * sheet.width, fy * sheet.height


def marks_of(project: Project, sheet: Sheet) -> list[Mark]:
    """The lines on a sheet as they are now (also when they were moved by hand), in the order of the edges."""
    ox, oy = origin(project, sheet)
    out = []
    for o in sheet.vectors:
        if o.picture is not None or not o.contours or not is_line(project, o):
            continue
        b = o.bbox()
        x, y = (b.xmin + b.xmax) / 2, (b.ymin + b.ymax) / 2
        if b.height >= b.width:
            side, axis, value = ("right" if x > sheet.width / 2 else "left"), "X", x - ox
        else:
            side, axis, value = ("top" if y > sheet.height / 2 else "bottom"), "Y", y - oy
        out.append(Mark(side, axis, value, (x - ox, y - oy), o.id))
    return sorted(out, key=lambda m: (SIDES.index(m.side), m.middle[1] if m.axis == "X" else m.middle[0]))


def _inside(places: np.ndarray, half: int) -> np.ndarray:
    """Which places have ``half`` free places on either side of them, too."""
    n = len(places)
    total = np.concatenate([[0], np.cumsum(~places)])
    at = np.arange(n)
    lo, hi = at - half, at + half + 1
    ok = (lo >= 0) & (hi <= n)
    out = np.zeros(n, bool)
    out[ok] = total[hi[ok]] == total[lo[ok]]
    return out


def _spread(centres: np.ndarray, n: int, there: list[float], apart: float) -> list[float]:
    """Up to ``n`` of the places ``centres``, as far from each other as they can be (one alone: the last, which is the
    farthest from where the cutting starts); ``there``: lines that are on the edge already and count."""
    if not len(centres) or n <= 0:
        return []
    a, b = float(min([centres[0], *there])), float(max([centres[-1], *there]))
    want = [b] if n == 1 else [b - (b - a) * k / (n - 1) for k in range(n)]
    for t in there:                                 # (the ones that are there stand for the places nearest to them)
        if want:
            want.remove(min(want, key=lambda w: abs(w - t)))
    got: list[float] = []
    for w in want:
        free = centres
        for t in there + got:
            free = free[np.abs(free - t) >= apart]
        if len(free):
            got.append(float(free[np.argmin(np.abs(free - w))]))
    return got


def _box_of_parts(project: Project, sheet: Sheet, room: float) -> list[clip.Poly]:
    """The rectangle round the parts of a sheet: what is cut, or falls away with it (a narrow strip at an edge, too)."""
    from .parts import not_parts
    aside = not_parts(project, sheet)
    boxes = [o.bbox() for o in sheet.vectors if o.id not in aside and o.contours]
    boxes = [b for b in boxes if b.xmax > 0 and b.ymax > 0 and b.xmin < sheet.width and b.ymin < sheet.height]
    if not boxes:
        return []
    x0, y0 = min(b.xmin for b in boxes) - room, min(b.ymin for b in boxes) - room
    x1, y1 = max(b.xmax for b in boxes) + room, max(b.ymax for b in boxes) + room
    x0, y0 = -1.0 if x0 < STRIP else x0, -1.0 if y0 < STRIP else y0
    x1, y1 = sheet.width + 1.0 if x1 > sheet.width - STRIP else x1, sheet.height + 1.0 if y1 > sheet.height - STRIP else y1
    return [[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]]


def draw(project: Project, sheet: Sheet, values: dict | None, replace: bool = False) -> Made:
    """The lines of ``sheet`` drawn (and their toolpath made). Lines that are there stay and count, new ones go in line with
    them; ``replace``: they are made anew."""
    from ..core import scope
    from .parts import WASTE_LAYER
    from .plate_holes import LAYER as SCREWS, reach_of
    v = complete(values)
    made = Made(sheet)
    if replace:
        old = {o.id for o in sheet.vectors if is_line(project, o)}
        sheet.vectors = [o for o in sheet.vectors if o.id not in old]
        project.toolpaths = [t for t in project.toolpaths if not (
            t.selection.mode == "vectors" and t.selection.vector_ids and set(t.selection.vector_ids) <= old)]
    w, h = sheet.width, sheet.height
    ox, oy = origin(project, sheet)
    name = {la.id: la.name for la in project.layers}
    screws = []
    for o in sheet.vectors:
        if name.get(o.layer_id) == SCREWS and o.contours and o.picture is None:
            b = o.bbox()
            screws.append(((b.xmin + b.xmax) / 2, (b.ymin + b.ymax) / 2, max(b.width, b.height) / 2))
    r = v["tool"].diameter / 2.0 if v["tool"] is not None else 0.0
    keep = max(r, 0.5)
    parts = [o for o in sheet.vectors if name.get(o.layer_id) not in (SCREWS, LAYER, WASTE_LAYER)]
    reach = reach_of(parts, v["vector_distance"])
    reach = clip.offset(reach, keep, "round", arc_tol=0.05) if reach else []
    heads = [shapes.circle((x, y), q + v["screw_room"] + keep).flatten(0.05) for x, y, q in screws]
    gone = _box_of_parts(project, sheet, v["vector_distance"] + keep) if v["past"] else []
    material = clip.offset(clip.normalize(sheet.region()), -(keep + 0.1), "miter")
    half = int(np.ceil(v["length"] / 2.0 / STEP))
    lines: list[tuple[str, tuple, tuple]] = []
    taken = [o.bbox() for o in sheet.vectors if is_line(project, o) and o.contours]     # (lines of every edge, corner to corner)
    there = marks_of(project, sheet)
    for side in SIDES:
        n = v[side]
        if n <= 0:
            continue
        upright = side in ("left", "right")
        span, across = (h, w) if upright else (w, h)
        o_along, o_across = (oy, ox) if upright else (ox, oy)
        mine = [m for m in there if m.side == side]
        if mine:                                    # (in line with the ones that are there, whatever was asked for)
            at = mine[0].value + o_across
        else:
            off = [(q[0] if upright else q[1]) for q in screws]
            off = [c for c in off if (across - c if side in ("right", "top") else c) <= EDGE_ZONE] if v["with_screws"] else []
            at = float(np.median(off)) if off else across - v["margin"] if side in ("right", "top") else v["margin"]
            whole = round(at - o_across) + o_across
            at = whole if keep <= whole <= across - keep else at
        t = np.arange(0.0, span + STEP / 2, STEP)
        pts = np.column_stack((np.full(len(t), at), t) if upright else (t, np.full(len(t), at)))
        free = clip.region_mask(pts, material) if material else np.zeros(len(t), bool)
        for polys in ([p] for p in heads):
            free &= ~clip.region_mask(pts, polys)
        if reach:
            free &= ~clip.region_mask(pts, reach)
        for b in taken:
            g = APART + keep
            free &= ~((pts[:, 0] > b.xmin - g) & (pts[:, 0] < b.xmax + g) & (pts[:, 1] > b.ymin - g) & (pts[:, 1] < b.ymax + g))
        past = free & ~clip.region_mask(pts, gone) if gone else free
        whole = np.abs((t - o_along) - np.round(t - o_along)) < 1e-6         # (a middle that is easy to write down)
        if not whole.any():
            whole[:] = True
        # a line that is there counts when it lies on what is left: one in the part that was cut is gone
        stay = [(m.middle[1] if upright else m.middle[0]) + o_along for m in mine]
        room = _inside(past, half) & whole
        left = [c for c in stay if not gone or not clip.point_in_region((at, c) if upright else (c, at), gone)]
        beside = bool(gone) and not left and not room.any()                 # (nothing is left of this edge: as it was)
        if not beside:
            stay = left
        apart = 2 * half * STEP + APART + 2 * keep
        need = max(0, n - len(stay))
        got = _spread(t[room], n, stay, apart)[:need]
        if len(got) < need and gone:
            more = _spread(t[_inside(free, half) & whole], n, stay + got, apart)[:need - len(got)]
            made.beside += len(more)
            got += more
        if len(got) < need:
            made.missing[side] = need - len(got)
        for c in got:
            a, b = c - v["length"] / 2.0, c + v["length"] / 2.0
            ends = ((at, a), (at, b)) if upright else ((a, at), (b, at))
            lines.append((side, *ends))
            taken.append(VectorObject([shapes.line(*ends)], "").bbox())
    if not lines:
        return made
    layer = scope.layer_for(project, project.layer_by_name(LAYER) or Layer(LAYER, "#00897b"), sheet)
    made.lines = [VectorObject([shapes.line(a, b)], layer.id, NAME) for _, a, b in lines]
    sheet.vectors += made.lines
    if v["tool"] is not None:
        ids = [o.id for o in made.lines]
        # (after the screw holes are drilled, before anything is cut out)
        k = max((i + 1 for i, t in enumerate(project.toolpaths) if t.op == "drill" and t.selection.mode == "vectors"
                 and any(name.get(o.layer_id) == SCREWS for o in sheet.pick(t.selection.vector_ids))), default=0)
        project.toolpaths.insert(k, ToolpathDef(f"{LAYER} - {sheet.name}", "engrave", v["tool"], {"cut_depth": v["depth"]},
                                                Selection("vectors", ids), sheet_ids=[sheet.id]))
    return made


SIDE_TEXT = {"right": "Right edge", "top": "Top edge", "left": "Left edge", "bottom": "Bottom edge"}


def rows(project: Project, sheet: Sheet, fmt=lambda mm: f"{round(mm, 2):g} mm", say=str) -> list[tuple[str, str]]:
    """The values to write on a sheet beside its lines: ``(edge, "X = ... (middle of the line: X ..., Y ...)")``."""
    return [(say(SIDE_TEXT[m.side]), f"{m.axis} = {fmt(m.value)}   ({say('middle of the line')}: X {fmt(m.middle[0])}, "
             f"Y {fmt(m.middle[1])})") for m in marks_of(project, sheet)]


def notes(made: Made) -> list[str]:
    """What is to be said about the lines just made."""
    out = [f"{made.sheet.name}: {n} alignment line(s) found no room on the {side} edge" for side, n in made.missing.items()]
    if made.beside:
        out.append(f"{made.sheet.name}: {made.beside} alignment line(s) lie beside the parts, there is no room past them")
    return out
