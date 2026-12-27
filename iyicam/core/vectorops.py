"""Vector editing operations working on :class:`~iyicam.core.geom.Contour` lists.

Every function is pure: inputs are left untouched and new contours are returned.
"""
from __future__ import annotations

import math
from typing import Iterable, Iterator, Sequence

from . import arcfit, clip
from .geom import (Arc, Bezier, Contour, Line, Pt, Segment, Transform, add, cross, dist, dot, lerp, mul, perp, point_in_polygon,
                   same, simplify_polyline, sub, unit)

FLAT_TOL = 0.002
FIT_TOL = 0.005


# ---------------------------------------------------------------------------
# regions / offsets / booleans
# ---------------------------------------------------------------------------

def region(contours: Iterable[Contour], tol: float = FLAT_TOL) -> list[clip.Poly]:
    """Even-odd region of the closed contours (outer CCW, holes CW)."""
    return clip.normalize(clip.contours_to_polys(contours, tol), "evenodd")


def polys_to_contours(polys: Iterable[Sequence[Pt]], fit_tol: float = FIT_TOL) -> list[Contour]:
    return [arcfit.fit_contour(p, True, fit_tol) for p in polys if len(p) >= 3]


def offset(contours: Sequence[Contour], distance: float, join: str = "round",
           tol: float = FLAT_TOL, fit_tol: float = FIT_TOL) -> list[Contour]:
    """Offset closed contours as a region (positive = outwards).

    Open contours are turned into a closed outline at ``|distance|``.
    """
    out: list[Contour] = []
    closed = [c for c in contours if c.closed]
    opened = [c for c in contours if not c.closed]
    if closed:
        out += polys_to_contours(clip.offset(region(closed, tol), distance, join), fit_tol)
    if opened and abs(distance) > 0:
        polys = clip.offset_lines([c.flatten(tol) for c in opened], abs(distance), "round", join)
        out += polys_to_contours(clip.normalize(polys, "nonzero"), fit_tol)
    return out


SUBSTEP = 100.0      # mm: a round outline far from the drawing is grown in steps of at most this (see offset_steps)


def _grow(polys, by: float, join: str):
    """``polys`` grown (shrunk) by ``by``; round corners in steps of at most :data:`SUBSTEP` (exactly the same outline:
    a far outline of a detailed drawing grown at once crossed itself at every corner, and took minutes)."""
    # (each time the points that lie on a line with their neighbours left out first: the whole numbers of the clipper
    # leave a zigzag of them, and grown again each was a corner that grew a loop)
    if join != "round":
        return clip.offset(polys, by, join, tidy=0.002)
    left, sign = abs(by), 1.0 if by > 0 else -1.0
    while left > 1e-9 and polys:
        s = min(SUBSTEP, left)
        polys = clip.offset(polys, sign * s, join, tidy=0.002)
        left -= s
    return polys


def offset_steps(contours: Sequence[Contour], step: float, count: int, join: str = "round",
                 tol: float = FLAT_TOL, fit_tol: float = FIT_TOL) -> Iterator[list[Contour]]:
    """The outlines at ``step``, ``2 step``, ... ``count step`` from the contours (positive = outwards), one list per
    step, until there is nothing left (inwards). Each is the one before grown by ``step``, as CorelDRAW's Contour makes
    them (with round corners the same outline as the drawing grown by ``k step``, to a few hundredths of a millimetre
    metres away, and many times quicker)."""
    closed = region([c for c in contours if c.closed], tol)
    opened = [c.flatten(tol) for c in contours if not c.closed]
    polys: list = []
    for k in range(1, count + 1):
        if k == 1:
            polys = _grow(closed, step, join) if closed else []
            if opened and step > 0:
                polys = clip.normalize(polys + clip.offset_lines(opened, step, "round", join), "nonzero")
        else:
            polys = _grow(polys, step, join)
        if not polys:
            return
        yield polys_to_contours(polys, fit_tol)


def nested_groups(objects: Sequence[Sequence[Contour]], tol: float = FLAT_TOL) -> list[list[int]]:
    """The objects (each a list of contours) in groups that lie inside one another: a closed outline inside another
    object's outline is a hole of it (or an island in that hole), so they are offset as one region, as if they were one
    vector. Objects that only overlap, or lie apart, stay alone. The groups are in the order of their first object."""
    polys = [clip.contours_to_polys([c for c in cs if c.closed], tol) for cs in objects]
    boxes = []
    for ps in polys:
        pts = [q for poly in ps for q in poly]
        boxes.append(None if not pts else (min(q[0] for q in pts), min(q[1] for q in pts),
                                           max(q[0] for q in pts), max(q[1] for q in pts)))
    up = list(range(len(objects)))

    def top(i: int) -> int:
        while up[i] != i:
            up[i] = up[up[i]]
            i = up[i]
        return i

    def inside(i: int, j: int) -> bool:        # every outline of i inside an outline of j (none crossing)
        bi, bj = boxes[i], boxes[j]
        if bi[0] < bj[0] or bi[1] < bj[1] or bi[2] > bj[2] or bi[3] > bj[3]:
            return False
        for poly in polys[i]:
            if not any(all(clip.point_in(q, outer) == 1 for q in poly) for outer in polys[j]):
                return False
        return True

    for i in range(len(objects)):
        for j in range(len(objects)):
            if i != j and boxes[i] is not None and boxes[j] is not None and inside(i, j):
                up[top(i)] = top(j)
    groups: dict[int, list[int]] = {}
    for i in range(len(objects)):
        groups.setdefault(top(i), []).append(i)
    return sorted(groups.values(), key=lambda g: g[0])


def boolean(a: Sequence[Contour], b: Sequence[Contour], op: str,
            tol: float = FLAT_TOL, fit_tol: float = FIT_TOL) -> list[Contour]:
    """``op`` in union / difference / intersection / xor between two regions."""
    return polys_to_contours(clip.boolean(region(a, tol), region(b, tol), op), fit_tol)


def sticks_out(contours: Sequence[Contour], cut: Sequence[Contour]) -> bool:
    """Whether a shape goes on outside of what it is cut to (more than a hair: a line on the edge of it does not count)."""
    cut_to = region(cut, 0.02)
    closed = [c for c in contours if c.closed]
    if closed and abs(clip.area(clip.boolean(region(closed, 0.02), cut_to, "difference"))) > 0.5:
        return True
    wide = clip.offset(cut_to, 0.1)
    return any(sum(point_in_polygon(p, poly) for poly in wide) % 2 == 0
               for c in contours if not c.closed for p in c.flatten(0.05))


def weld(groups: Sequence[Sequence[Contour]], tol: float = FLAT_TOL, fit_tol: float = FIT_TOL) -> list[Contour]:
    """Union of several objects (each object is its own even-odd region)."""
    polys: list[clip.Poly] = []
    for g in groups:
        polys += region(g, tol)
    return polys_to_contours(clip.union(polys, "nonzero"), fit_tol)


# ---------------------------------------------------------------------------
# joining / closing
# ---------------------------------------------------------------------------

def _snap_start(c: Contour, p: Pt) -> Contour:
    segs = list(c.segs)
    segs[0] = segs[0].with_ends(p, segs[0].b)
    return Contour(segs, c.closed)


def close(c: Contour, tol: float = 1e-3) -> Contour:
    """Close an open contour (snapping the end if it is already near the start)."""
    if c.closed or not c.segs:
        return c
    segs = list(c.segs)
    if same(c.start, c.end, tol):
        if len(segs) == 1 and isinstance(segs[0], Line):
            return c
        segs[-1] = segs[-1].with_ends(segs[-1].a, segs[0].a)
    else:
        segs.append(Line(c.end, c.start))
    return Contour(segs, True)


def join(contours: Sequence[Contour], tol: float = 0.01, close_tol: float | None = None) -> list[Contour]:
    """Chain open contours whose end points meet (within ``tol``) into longer ones."""
    close_tol = tol if close_tol is None else close_tol
    result = [c for c in contours if c.closed]
    pending = [c for c in contours if not c.closed and c.segs]
    if not pending:
        return result
    cell = max(tol, 1e-6) * 2

    def key(p: Pt) -> tuple[int, int]:
        return (math.floor(p[0] / cell), math.floor(p[1] / cell))

    grid: dict[tuple[int, int], set[int]] = {}

    def index(i: int) -> None:
        for p in (pending[i].start, pending[i].end):
            grid.setdefault(key(p), set()).add(i)

    def unindex(i: int) -> None:
        for p in (pending[i].start, pending[i].end):
            grid.get(key(p), set()).discard(i)

    def find(p: Pt, used: list[bool]) -> tuple[int, bool] | None:
        kx, ky = key(p)
        best = None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for i in grid.get((kx + dx, ky + dy), ()):
                    if used[i]:
                        continue
                    c = pending[i]
                    ds, de = dist(p, c.start), dist(p, c.end)
                    if ds <= tol and (best is None or ds < best[2]):
                        best = (i, False, ds)
                    if de <= tol and (best is None or de < best[2]):
                        best = (i, True, de)
        return None if best is None else (best[0], best[1])

    for i in range(len(pending)):
        index(i)
    used = [False] * len(pending)
    for i in range(len(pending)):
        if used[i]:
            continue
        used[i] = True
        unindex(i)
        segs = list(pending[i].segs)
        # grow forward
        while True:
            f = find(segs[-1].b, used)
            if f is None:
                break
            j, rev = f
            used[j] = True
            unindex(j)
            nxt = pending[j].reversed() if rev else pending[j]
            nxt = _snap_start(nxt, segs[-1].b)
            segs += nxt.segs
        # grow backward
        while True:
            f = find(segs[0].a, used)
            if f is None:
                break
            j, rev = f
            used[j] = True
            unindex(j)
            prv = pending[j] if rev else pending[j].reversed()
            pseg = list(prv.segs)
            pseg[-1] = pseg[-1].with_ends(pseg[-1].a, segs[0].a)
            segs = pseg + segs
        c = Contour(segs, False)
        if len(segs) > 1 and same(c.start, c.end, close_tol):
            c = close(c, close_tol)
        result.append(c)
    return result


def explode(c: Contour) -> list[Contour]:
    return [Contour([s], False) for s in c.segs]


# ---------------------------------------------------------------------------
# corner treatments
# ---------------------------------------------------------------------------

def _corner_lines(c: Contour) -> list[int]:
    """Indices of nodes joining two line segments (node i = start of segs[i])."""
    n = len(c.segs)
    idx = []
    for i in range(n):
        if i == 0 and not c.closed:
            continue
        if isinstance(c.segs[i - 1], Line) and isinstance(c.segs[i], Line):
            idx.append(i)
    return idx


def _rebuild_corners(c: Contour, corners: dict[int, tuple[Pt, Pt, list[Segment]]]) -> Contour:
    """Replace node ``i`` by ``q1 -> q2`` via ``extra`` segments (all lines around are trimmed)."""
    n = len(c.segs)
    starts = [s.a for s in c.segs]
    ends = [s.b for s in c.segs]
    for i, (q1, q2, _) in corners.items():
        ends[(i - 1) % n] = q1
        starts[i] = q2
    out: list[Segment] = []
    for i in range(n):
        if i in corners:
            out.extend(corners[i][2])
        s = c.segs[i]
        if not same(starts[i], ends[i], 1e-9):
            out.append(s.with_ends(starts[i], ends[i]))
    if c.closed and 0 in corners:
        # corner at the start node: rotate so the corner pieces end the contour
        k = len(corners[0][2])
        out = out[k:] + out[:k]
    return Contour(out, c.closed)


def fillet(c: Contour, radius: float, nodes: Iterable[int] | None = None) -> Contour:
    """Round line-line corners with tangent arcs of ``radius``."""
    if radius <= 0:
        return c
    cand = _corner_lines(c)
    if nodes is not None:
        wanted = set(nodes)
        cand = [i for i in cand if i in wanted]
    n = len(c.segs)
    corners = {}
    # a line can be shared by two corners: allow each to use at most half of it
    for i in cand:
        sin, sout = c.segs[i - 1], c.segs[i]
        v = sout.a
        d1 = unit(sub(sin.a, v))
        d2 = unit(sub(sout.b, v))
        cosang = max(-1.0, min(1.0, dot(d1, d2)))
        ang = math.acos(cosang)
        if ang < 1e-3 or ang > math.pi - 1e-3:
            continue
        t = radius / math.tan(ang / 2)
        lim_in = sin.length() * (0.5 if (i - 1) % n in cand else 1.0)
        lim_out = sout.length() * (0.5 if (i + 1) % n in cand else 1.0)
        if t > lim_in + 1e-9 or t > lim_out + 1e-9:
            continue
        q1 = add(v, mul(d1, t))
        q2 = add(v, mul(d2, t))
        turn = cross(sub(v, sin.a), sub(sout.b, v))
        sweep = math.pi - ang
        bulge = math.tan(sweep / 4) * (1 if turn > 0 else -1)
        corners[i] = (q1, q2, [Arc(q1, q2, bulge)])
    return _rebuild_corners(c, corners)


def chamfer(c: Contour, distance: float, nodes: Iterable[int] | None = None) -> Contour:
    """Cut line-line corners by ``distance`` along each side."""
    if distance <= 0:
        return c
    cand = _corner_lines(c)
    if nodes is not None:
        wanted = set(nodes)
        cand = [i for i in cand if i in wanted]
    n = len(c.segs)
    corners = {}
    for i in cand:
        sin, sout = c.segs[i - 1], c.segs[i]
        v = sout.a
        lim_in = sin.length() * (0.5 if (i - 1) % n in cand else 1.0)
        lim_out = sout.length() * (0.5 if (i + 1) % n in cand else 1.0)
        if distance > lim_in + 1e-9 or distance > lim_out + 1e-9:
            continue
        if abs(cross(unit(sub(v, sin.a)), unit(sub(sout.b, v)))) < 1e-6:
            continue
        q1 = add(v, mul(unit(sub(sin.a, v)), distance))
        q2 = add(v, mul(unit(sub(sout.b, v)), distance))
        corners[i] = (q1, q2, [Line(q1, q2)])
    return _rebuild_corners(c, corners)


def dogbone(c: Contour, tool_diameter: float, cut: str = "inside", style: str = "dogbone",
            clearance: float = 0.05, min_angle: float = 10.0, max_angle: float = 170.0) -> Contour:
    """Add dog-bone / T-bone relief to corners a round tool cannot reach.

    ``cut`` is ``inside`` (pockets, slots, holes: relieve convex corners of the
    contour) or ``outside`` (parts, tenons: relieve concave corners).  The relief
    circle is ``clearance`` larger than the tool so the tool really fits in it.
    """
    if not c.closed or tool_diameter <= 0:
        return c
    ccw = c.is_ccw()
    work = c if ccw else c.reversed()
    r = tool_diameter / 2
    rr = r + max(0.0, clearance)
    tool_left = cut == "inside"
    corners = {}
    for i in _corner_lines(work):
        sin, sout = work.segs[i - 1], work.segs[i]
        v = sout.a
        da, db = unit(sub(v, sin.a)), unit(sub(sout.b, v))
        turn = cross(da, db)
        interior = math.degrees(math.pi - math.acos(max(-1.0, min(1.0, dot(da, db)))))
        if abs(turn) < 1e-9 or not (min_angle <= interior <= max_angle):
            continue
        if (turn > 0) != tool_left:
            continue
        na = perp(da) if tool_left else mul(perp(da), -1)
        nb = perp(db) if tool_left else mul(perp(db), -1)
        back = mul(da, -1)  # from v towards the previous node
        # the tool centre that just touches the corner point
        u = nb if style == "tbone" else unit(add(na, nb))
        centre = add(v, mul(u, r))

        def hit(d: Pt) -> float:
            # distance along direction d from v to the relief circle (centre, rr)
            k = r * dot(d, u)
            return k + math.sqrt(max(0.0, k * k + rr * rr - r * r))

        s1, s2 = hit(back), hit(db)
        if s1 > sin.length() - 1e-6 or s2 > sout.length() - 1e-6:
            continue
        q1 = add(v, mul(back, s1))
        q2 = add(v, mul(db, s2))
        far = add(centre, mul(na if style == "tbone" else u, -rr))
        corners[i] = (q1, q2, [Arc.through(q1, far, q2)])
    out = _rebuild_corners(work, corners)
    return out if ccw else out.reversed()


# ---------------------------------------------------------------------------
# smoothing
# ---------------------------------------------------------------------------

def smooth(c: Contour, tol: float = 0.02) -> Contour:
    """Replace the contour by fitted lines and arcs (ArtCAM 'smooth / fit arcs')."""
    return arcfit.fit_contour(c.flatten(tol / 4), c.closed, tol, keep_start=True)


def simplify(c: Contour, tol: float = 0.05) -> Contour:
    pts = c.flatten(tol / 4)
    if c.closed:
        pts = pts + [pts[0]]
    pts = simplify_polyline(pts, tol)
    return Contour.polyline(pts, c.closed)


def to_polyline(c: Contour, tol: float = 0.01) -> Contour:
    return Contour.polyline(c.flatten(tol), c.closed)


# ---------------------------------------------------------------------------
# node editing
# ---------------------------------------------------------------------------

def node_count(c: Contour) -> int:
    return len(c.segs) if c.closed else len(c.segs) + 1


def move_node(c: Contour, node: int, p: Pt) -> Contour:
    segs = list(c.segs)
    n = len(segs)
    if node < n:
        segs[node] = segs[node].with_ends(p, segs[node].b)
    if c.closed or node > 0:
        k = (node - 1) % n
        segs[k] = segs[k].with_ends(segs[k].a, p)
    return Contour(segs, c.closed)


def move_control(c: Contour, seg: int, which: int, p: Pt) -> Contour:
    s = c.segs[seg]
    if not isinstance(s, Bezier):
        return c
    segs = list(c.segs)
    segs[seg] = Bezier(s.a, p, s.c2, s.b) if which == 1 else Bezier(s.a, s.c1, p, s.b)
    return Contour(segs, c.closed)


def insert_node(c: Contour, seg: int, t: float) -> Contour:
    segs = list(c.segs)
    s1, s2 = segs[seg].split(t)
    segs[seg:seg + 1] = [s1, s2]
    return Contour(segs, c.closed)


def delete_node(c: Contour, node: int) -> Contour:
    segs = list(c.segs)
    n = len(segs)
    if not c.closed:
        if n <= 1:
            return c
        if node == 0:
            return Contour(segs[1:], False)
        if node >= n:
            return Contour(segs[:-1], False)
        merged = Line(segs[node - 1].a, segs[node].b)
        segs[node - 1:node + 1] = [merged]
        return Contour(segs, False)
    if n <= 3:
        return c
    prev = (node - 1) % n
    merged = Line(segs[prev].a, segs[node].b)
    if node == 0:
        segs = segs[1:-1] + [merged]
    else:
        segs[prev:node + 1] = [merged]
    return Contour(segs, True)


def convert_segment(c: Contour, seg: int, kind: str) -> Contour:
    s = c.segs[seg]
    segs = list(c.segs)
    if kind == "line":
        new: list[Segment] = [Line(s.a, s.b)]
    elif kind == "arc":
        if isinstance(s, Arc):
            return c
        if isinstance(s, Bezier):
            try:
                new = [Arc.through(s.a, s.point_at(0.5), s.b)]
            except ValueError:                     # (a loop whose ends meet: a full circle is two arcs, one a half)
                try:
                    new = [Arc.through(h.a, h.point_at(0.5), h.b) for h in s.split(0.5)]
                except ValueError:                 # (a loop too small to tell: it stays as it is)
                    return c
        else:
            m = lerp(s.a, s.b, 0.5)
            h = dist(s.a, s.b) * 0.2
            new = [Arc.through(s.a, add(m, mul(perp(unit(sub(s.b, s.a))), -h)), s.b)]
    elif kind == "bezier":
        if isinstance(s, Bezier):
            return c
        new = list(s.to_beziers()) if isinstance(s, Arc) else [
            Bezier(s.a, lerp(s.a, s.b, 1 / 3), lerp(s.a, s.b, 2 / 3), s.b)]
    else:
        raise ValueError(kind)
    segs[seg:seg + 1] = new
    return Contour(segs, c.closed)


def set_start_node(c: Contour, node: int) -> Contour:
    if not c.closed:
        return c
    node %= len(c.segs)
    return Contour(c.segs[node:] + c.segs[:node], True)


def set_start_point(c: Contour, p: Pt) -> Contour:
    """Move the start of a closed contour to the closest point to ``p``."""
    if not c.closed:
        return c
    i, t, q, _ = c.nearest(p)
    seg = c.segs[i]
    if t <= 1e-6 or dist(q, seg.a) < 1e-4:
        return set_start_node(c, i)
    if t >= 1 - 1e-6 or dist(q, seg.b) < 1e-4:
        return set_start_node(c, i + 1)
    c2 = insert_node(c, i, t)
    return set_start_node(c2, i + 1)


_FEATURE_WEIGHT = {"node": 1.0, "quadrant": 1.1, "mid": 1.1}      # (the nearer wins; a corner before a middle)


def start_features(c: Contour, mids: bool = True) -> list[tuple[Pt, str, float]]:
    """The places a start point sits on exactly, in the order along the contour: ``(point, kind, distance along)``.
    The kinds are ``node`` (a corner or a joint), ``quadrant`` (where an arc is at its leftmost, topmost ... point:
    the north and south of a circle) and, with ``mids``, ``mid`` (the middle of a segment). For a closed contour
    the first one is its start."""
    out: list[tuple[Pt, str, float]] = []
    pos = 0.0
    for seg in c.segs:
        length = seg.length()
        out.append((seg.a, "node", pos))
        if isinstance(seg, Arc):
            try:
                centre, r, sa, sw = seg.center, seg.radius, seg.start_angle, seg.sweep
            except (ValueError, ZeroDivisionError):
                centre = None
            if centre is not None and abs(sw) > 1e-12:
                for q in range(4):
                    ang = q * math.pi / 2
                    rel = (ang - sa) % math.tau if sw >= 0 else (sa - ang) % math.tau
                    if 1e-9 < rel < abs(sw) - 1e-9:
                        out.append(((centre[0] + r * math.cos(ang), centre[1] + r * math.sin(ang)), "quadrant",
                                    pos + length * rel / abs(sw)))
        if mids:
            out.append((seg.point_at(0.5), "mid", pos + length * 0.5))
        pos += length
    out.sort(key=lambda f: f[2])
    return out


def snap_on_contour(c: Contour, p: Pt, reach: float, features: list | None = None) -> tuple[Pt, str]:
    """Where a start point goes for a pointer at ``p``: the feature of the contour (a node, an arc's extreme point,
    the middle of a segment) that is within ``reach`` of the point of the line nearest to ``p`` (so a pointer that
    slides along the vector and wanders off it still clings; a node counts as a little nearer than the others), else
    that nearest point itself (``"edge"``). ``features`` are those of :func:`start_features`, if they are at hand."""
    q = c.nearest(p)[2]
    best = None
    for pt, kind, _ in (features if features is not None else start_features(c)):
        d = dist(pt, q) * _FEATURE_WEIGHT.get(kind, 1.0)
        if d <= reach and (best is None or d < best[0]):
            best = (d, pt, kind)
    if best is not None:
        return best[1], best[2]
    return q, "edge"


def step_start(c: Contour, direction: int = 1) -> Pt | None:
    """The next (``direction`` 1) or the previous (-1) corner or arc extreme of a closed contour from where it starts
    now (``None``: there is no other). It is where the start point goes one step along or back."""
    if not c.closed or not c.segs:
        return None
    stops = [f[0] for f in start_features(c, mids=False)]
    if len(stops) < 2:
        return None
    return stops[1] if direction > 0 else stops[-1]


def break_at(c: Contour, seg: int, t: float) -> list[Contour]:
    """Cut the contour at ``(seg, t)``; a closed contour becomes one open contour."""
    segs = list(c.segs)
    if 1e-9 < t < 1 - 1e-9:
        s1, s2 = segs[seg].split(t)
        segs[seg:seg + 1] = [s1, s2]
        cut = seg + 1
    else:
        cut = seg + (1 if t >= 0.5 else 0)
    if c.closed:
        return [Contour(segs[cut:] + segs[:cut], False)]
    out = []
    if segs[:cut]:
        out.append(Contour(segs[:cut], False))
    if segs[cut:]:
        out.append(Contour(segs[cut:], False))
    return out


def steps_of(length: float, step: float, rounding: str = "down") -> int:
    """How many whole steps a line of ``length`` is made: ``down``, ``nearest`` or ``up`` (0: shorter than that)."""
    n = length / step
    if abs(n - round(n)) * step < 1e-4:          # it is a whole number of steps as it is
        return int(round(n))
    return int({"down": math.floor, "up": math.ceil}.get(rounding, lambda x: math.floor(x + 0.5))(n))


def cut_ends(c: Contour, at_start: float, at_end: float) -> Contour:
    """An open contour less these lengths at its ends; a negative one makes it longer, straight on."""
    segs = list(c.segs)
    if at_start < 0:
        a, u = c.start, unit(c.segs[0].tangent_at(0.0))
        segs.insert(0, Line(sub(a, mul(u, -at_start)), a))
        at_start = 0.0
    if at_end < 0:
        b, u = c.end, unit(c.segs[-1].tangent_at(1.0))
        segs.append(Line(b, add(b, mul(u, -at_end))))
        at_end = 0.0

    def less(part: list[Segment], s: float) -> list[Segment]:
        while part and s > 1e-9:
            L = part[0].length()
            if L > s + 1e-9:
                return [part[0].split(part[0].t_at_length(s))[1]] + part[1:]
            part, s = part[1:], s - L
        return part
    segs = less(segs, at_start)
    segs = [s.reversed() for s in less([s.reversed() for s in reversed(segs)], at_end)][::-1]
    return Contour(segs, False)


def fit_length(c: Contour, step: float, rounding: str = "down", ends: str = "both", closed: str = "scale") -> Contour | None:
    """The contour with a length of whole ``step``s: an LED strip can only be cut every so many millimetres, and what is
    left after the last cutting mark does not light.

    An open line is cut (or goes on straight) at ``ends``: ``both``, ``start`` or ``end``.  A closed one is scaled a
    little about its middle (``scale``), or opened at its start with the rest as a gap (``gap``, always rounded down), or
    stays (``keep``).  ``None``: shorter than one step, nothing of it would light."""
    L = c.length()
    n = steps_of(L, step, "down" if c.closed and closed == "gap" else rounding)
    if n < 1:
        return None
    off = L - n * step
    if abs(off) < 1e-6 or (c.closed and closed == "keep"):
        return c
    if c.closed and closed == "scale":
        return c.transformed(Transform.scale(n * step / L, about=c.bbox().center))
    if c.closed:
        return cut_ends(Contour(c.segs, False), off / 2, off / 2)
    a = {"both": off / 2, "start": off, "end": 0.0}[ends]
    return cut_ends(c, a, off - a)


AXIS_EXACT = 1e-7          # radians: a line this close to 0 or 90 degrees is straight already (and is kept so)


def straighten(c: Contour, segs: Iterable[int] | None = None, max_angle: float = 10.0) -> tuple[Contour, int]:
    """Straight lines that stand a little off level or plumb made exactly level (0 degrees) or plumb (90 degrees), with
    the nodes moved as little as they can be: the nodes a level line joins get one height (their mean) and the nodes a
    plumb line joins one x.  Lines that are level or plumb already stay so; a curve (an arc, a bezier) is never made
    straight, only its ends follow the nodes that move.

    ``segs``: only these segments (lines picked by hand go to the nearer of the two however far off they stand);
    otherwise every line no more than ``max_angle`` degrees off.  Answers the contour and how many lines it changed."""
    nodes = c.nodes()
    n = len(nodes)
    if n < 2:
        return c, 0
    picked = None if segs is None else set(segs)
    limit = math.radians(max_angle)

    def end(i: int) -> int:
        return (i + 1) % n

    parent_x, parent_y = list(range(n)), list(range(n))

    def find(par: list[int], i: int) -> int:
        while par[i] != i:
            par[i] = par[par[i]]
            i = par[i]
        return i

    changed = 0
    for i, s in enumerate(c.segs):
        if not isinstance(s, Line) or s.length() < 1e-9:
            continue
        dx, dy = s.b[0] - s.a[0], s.b[1] - s.a[1]
        level = math.atan2(abs(dy), abs(dx))              # 0 .. 90 degrees off level
        plumb = math.pi / 2 - level
        off, par = (level, parent_y) if level <= plumb else (plumb, parent_x)
        if off > AXIS_EXACT:
            if picked is not None and i not in picked or picked is None and off > limit:
                continue
            changed += 1
        a, b = find(par, i), find(par, end(i))
        if a != b:
            par[a] = b
    if not changed:
        return c, 0

    def means(par: list[int], k: int) -> list[float]:
        sums: dict[int, list[float]] = {}
        for i, p in enumerate(nodes):
            r = sums.setdefault(find(par, i), [0.0, 0])
            r[0] += p[k]
            r[1] += 1
        return [sums[find(par, i)][0] / sums[find(par, i)][1] for i in range(n)]
    xs, ys = means(parent_x, 0), means(parent_y, 1)
    new = [(xs[i], ys[i]) for i in range(n)]
    out = []
    for i, s in enumerate(c.segs):
        a, b = new[i], new[end(i)]
        out.append(Line(a, b) if isinstance(s, Line) else s.with_ends(a, b))
    made = Contour(out, c.closed)
    if c.closed:      # (a closed shape is never flattened into a line: a sliver whose every edge is nearly level stays)
        old, now = c.bbox(), made.bbox()
        if old.width > 1e-9 and now.width <= 1e-9 or old.height > 1e-9 and now.height <= 1e-9:
            return c, 0
    return made, changed


def segments_between(c: Contour, picked_nodes: Iterable[int]) -> set[int]:
    """The segments of ``c`` both of whose nodes are among ``picked_nodes``."""
    p = set(picked_nodes)
    n = len(c.nodes())
    return {i for i in range(len(c.segs)) if i in p and (i + 1) % n in p}


def _hull(pts: Sequence[Pt]) -> list[Pt]:
    """Convex hull, counter-clockwise (monotone chain)."""
    ps = sorted(set((round(x, 9), round(y, 9)) for x, y in pts))
    if len(ps) < 3:
        return ps

    def half(seq):
        h: list[Pt] = []
        for q in seq:
            while len(h) >= 2 and cross(sub(h[-1], h[-2]), sub(q, h[-2])) <= 0:
                h.pop()
            h.append(q)
        return h[:-1]
    return half(ps) + half(reversed(ps))


def smallest_box_turn(pts: Sequence[Pt], keep: str = "area", lie: str = "nearest") -> float:
    """The turn (radians, counter-clockwise, -180 .. 180 degrees) after which ``pts`` take the smallest box: a side of
    that box always lies along an edge of their convex hull, so every edge is tried.

    ``keep``: ``area`` (the smallest width x height), ``width`` (the narrowest along X) or ``height`` (the lowest along Y).
    ``lie`` (for ``area``): ``nearest`` (the smallest turn), ``wide`` (the long side along X) or ``tall`` (along Y)."""
    h = _hull(pts)
    if len(h) < 2:
        return 0.0
    turns = {0.0}
    for i in range(len(h)):
        (x1, y1), (x2, y2) = h[i], h[(i + 1) % len(h)]
        if (x1, y1) == (x2, y2):
            continue
        a = -math.atan2(y2 - y1, x2 - x1)
        for k in range(4):
            t = math.remainder(a + k * math.pi / 2, 2 * math.pi)
            turns.add(0.0 if abs(t) < 1e-12 else t)

    def size(t: float) -> tuple[float, float]:
        co, si = math.cos(t), math.sin(t)
        xs = [x * co - y * si for x, y in h]
        ys = [x * si + y * co for x, y in h]
        return max(xs) - min(xs), max(ys) - min(ys)

    def rank(t: float):
        w, ht = size(t)
        scale = max(w, ht, 1e-9)
        main = {"width": w, "height": ht}.get(keep, w * ht)
        wrong = (lie == "wide" and w < ht - 1e-6 * scale) or (lie == "tall" and ht < w - 1e-6 * scale)
        other = ht if keep == "width" else w if keep == "height" else 0.0
        return (round(main, 6), keep == "area" and wrong, round(other, 6), round(abs(t), 9))
    return min(turns, key=rank)


def reverse(c: Contour) -> Contour:
    return c.reversed()


# ---------------------------------------------------------------------------------------------------------
# the same vector twice
# ---------------------------------------------------------------------------------------------------------

def _near_polyline(points, poly, closed: bool, tol: float) -> bool:
    """Whether every point lies within ``tol`` of the polyline."""
    import numpy as np
    A = np.asarray(poly[:-1] if closed and len(poly) > 1 and poly[0] == poly[-1] else poly, float)
    B = np.roll(A, -1, axis=0) if closed else A[1:]
    A = A if closed else A[:-1]
    if len(A) == 0:
        return True
    AB = B - A
    L2 = np.maximum((AB * AB).sum(axis=1), 1e-18)
    P = np.asarray(points, float)
    t = np.clip(((P[:, None, :] - A) * AB).sum(axis=2) / L2, 0.0, 1.0)
    d = np.sqrt(((P[:, None, :] - (A + t[..., None] * AB)) ** 2).sum(axis=2)).min(axis=1)
    return bool((d <= tol).all())


def _sample(contour: Contour, n: int = 32) -> list[Pt]:
    """Points spread over the contour (its nodes and ``n`` points along it)."""
    pts = list(contour.nodes())
    L = contour.length()
    if L > 0:
        pts += [contour.point_at_length(L * k / n) for k in range(n)]
    return pts


def same_contour(a: Contour, b: Contour, tol: float = 0.05) -> bool:
    """Whether two contours are the same line in the same place (whatever their start and direction)."""
    if a.closed != b.closed or abs(a.length() - b.length()) > tol * 4 + 1e-4 * a.length():
        return False
    ba, bb = a.bbox(), b.bbox()
    if max(abs(ba.xmin - bb.xmin), abs(ba.ymin - bb.ymin), abs(ba.xmax - bb.xmax), abs(ba.ymax - bb.ymax)) > tol * 2:
        return False
    pa, pb = a.flatten(tol / 4), b.flatten(tol / 4)
    return (_near_polyline(_sample(a), pb, b.closed, tol) and _near_polyline(_sample(b), pa, a.closed, tol))


def same_vector(a, b, tol: float = 0.05) -> bool:
    """Whether two vectors are made of the same contours in the same place."""
    if len(a.contours) != len(b.contours):
        return False
    left = list(b.contours)
    for c in a.contours:
        k = next((i for i, d in enumerate(left) if same_contour(c, d, tol)), None)
        if k is None:
            return False
        del left[k]
    return True


def find_duplicates(objects: Sequence, tol: float = 0.05) -> list[list]:
    """Groups of vectors that are the same shape in the same place (a common fault of drawings): each group
    has the first of them and the others."""
    from collections import defaultdict
    cell = 20.0
    grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    boxes = []
    for i, o in enumerate(objects):
        bb = o.bbox()
        boxes.append(bb)
        if bb.empty or not all(math.isfinite(v) for v in (bb.xmin, bb.xmax, bb.ymin, bb.ymax)):     # (a vector with nothing in it is no duplicate of anything)
            continue
        grid[(int((bb.xmin + bb.xmax) / 2 // cell), int((bb.ymin + bb.ymax) / 2 // cell))].append(i)
    parent = list(range(len(objects)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, o in enumerate(objects):
        if not o.contours or not all(math.isfinite(v) for v in (boxes[i].xmin, boxes[i].xmax, boxes[i].ymin, boxes[i].ymax)):
            continue
        cx, cy = int((boxes[i].xmin + boxes[i].xmax) / 2 // cell), int((boxes[i].ymin + boxes[i].ymax) / 2 // cell)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for j in grid.get((cx + dx, cy + dy), ()):
                    if j > i and find(i) != find(j) and same_vector(o, objects[j], tol):
                        parent[find(j)] = find(i)
    groups: dict[int, list] = defaultdict(list)
    for i, o in enumerate(objects):
        groups[find(i)].append(o)
    return [g for g in groups.values() if len(g) > 1]
