"""True shape nesting with no-fit polygons.

Every part is inflated by half the spacing, then placed one by one: the
feasible positions on a plate are the plate's usable area minus the union of
the no-fit polygons (Minkowski differences) of the parts already placed.  The
best vertex of that region is chosen with a gravity rule.  Several randomised
orders can be tried and the best layout is kept.

Besides this free nesting there are **rows** (the parts lined up along X, a row at a time) and **columns** (along Y):
:meth:`Nester._fill_strips` puts the parts in strips of the plate, each strip as thick as its thickest part, from a chosen
corner, with the outlines of the parts checked against the plate (and what is fixed on it) as in the free nesting.  The
parts are tidy and in order, the material use is that of their bounding boxes; ``gravity_only`` keeps the free nesting to
the one direction chosen instead of trying the others too.

Plates are :class:`Container`s: any shape (leftovers with cut-outs, damaged
corners, holes), possibly with parts already fixed on them, in any number of
sizes and quantities.  They are filled one after the other, leftovers first, so
new sheets are only started when the leftovers are full.
"""
from __future__ import annotations

import hashlib
import itertools
import math
import os
import random
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Sequence

import numpy as np
import pyclipper

from ..core import clip
from . import parallel as P
from . import tight as T
from ..core.geom import Pt, polygon_area, simplify_polyline

IntPath = list[tuple[int, int]]


class NestCancelled(Exception):
    """Raised by a nesting that was cancelled (the ``cancel`` callback said so)."""


@dataclass
class NestShape:
    polys: list[list[Pt]]          # outline polygons (holes are ignored)
    quantity: int = 1
    payload: Any = None
    rotations: list[float] | None = None  # degrees; None = NestSettings.rotations
    tilt: bool = True              # may be tilted a little off its angles to squeeze it in (NestSettings.squeeze_*)
    holes: list[list[Pt]] = field(default_factory=list)  # holes that other parts may be placed in


@dataclass
class Container:
    """A plate the parts can be placed on.

    ``region`` are the outlines of its material (outer boundaries and holes; even-odd,
    in the plate's own coordinates); ``obstacles`` are parts already on the plate, which
    new parts keep the spacing to.  ``quantity`` is how many such plates there are
    (0 = as many as needed); ``leftover`` plates are used before new ones and the ``reserve`` plate last of all."""

    region: list[list[Pt]]
    obstacles: list[list[Pt]] = field(default_factory=list)
    quantity: int = 0
    leftover: bool = False
    name: str = ""
    payload: Any = None
    reserve: bool = False          # the reserve plate: only started when every other plate is used up or cannot take more

    @classmethod
    def rect(cls, width: float, height: float, **kw) -> "Container":
        return cls([[(0.0, 0.0), (width, 0.0), (width, height), (0.0, height)]], **kw)


@dataclass
class NestSettings:
    sheet_width: float = 2800.0    # the plate when no ``containers`` are given
    sheet_height: float = 2100.0
    margin: float = 10.0
    spacing: float = 8.0
    rotations: list[float] = field(default_factory=lambda: [0.0, 90.0, 180.0, 270.0])
    gravity: str = "left"          # left | bottom | compact | reach_x | reach_y | diag
    gravity_only: bool = False     # free nesting: only this gravity is tried (not the others as well)
    arrange: str = "free"          # free | rows (lined up along X, a row at a time) | columns (along Y)
    corner: str = "bl"             # rows / columns start in this corner: bl | br | tl | tr
    max_sheets: int = 100
    iterations: int = 1            # layouts tried (see nest()), the best is kept
    time_limit: float = 0.0        # seconds after which no further attempt is started (0 = no limit)
    seed: int = 1
    tolerance: float = 0.5         # outline simplification (parts get this much extra spacing at most)
    max_points: int = 300          # a part outlined with more points is simplified more: faster, a little looser
    #                               (40, the old default, made the letters of a text up to 6 mm fatter on every side)
    containers: list[Container] | None = None  # the stock; None = unlimited sheets of the size above
    stock_order: str = "leftovers"  # leftovers (leftovers first, then the plates small to large) | listed (as listed) |
    #                               largest (the plates large to small) | best (the order of the plates that uses the least
    #                               material is looked for); the reserve plate is always last
    reserve_quantity: int = 0      # how many plates of the reserve size may be started (0 = as many as needed)
    # squeezing in: a part that does not fit may be tilted off its angles by up to ``squeeze_angle`` degrees
    # (in steps of ``squeeze_step``) and / or come up to ``squeeze_margin`` mm closer to the edge of the plate
    # than the border gap; 0 = not used. The result is a suggestion (NestResult.suggestion) if it is better.
    squeeze_angle: float = 0.0
    squeeze_margin: float = 0.0
    squeeze_step: float = 2.0
    # on the free area of a sheet with parts on it and on leftover plates: what is narrower than this (mm) is not used: the
    # strips between the cuts already made (a gap of 4.1 mm beside a cut of a 4 mm tool) and the pockets the parts close
    # in. 0 = everything is used
    min_leftover: float = 0.0
    # how the helper processes (every processor) run: "low" (the computer stays smooth while it works), "normal", or
    # "high" (fastest; other programs slow down meanwhile)
    priority: str = "low"
    # experimental: the layouts made on the graphics card (NVIDIA, CuPy; see gpu.py), many at once; what the card does not
    # do, or a computer without one, is nested the usual way. ``gpu_pixel``: its bitmaps' pixel (mm, 0 = about 2500 along
    # the plate)
    gpu: bool = False
    gpu_pixel: float = 0.0
    # the parts may turn to any angle that lays an edge flush against another part or the edge of the plate (tight.py), next
    # to the ``rotations``: for steps of every size together
    flush: bool = False
    # the gap of every edge of the plate on its own: (left, bottom, right, top); None = ``margin`` on every edge
    margins: tuple[float, float, float, float] | None = None


GRAVITIES = ("left", "bottom", "compact", "reach_x", "reach_y", "diag")
# the same directions judged by the far edge of the part (where it reaches up / right), not by the near one: of the angles
# of a part the one that keeps the layout lowest (narrowest) wins. Tried next to ``bottom`` / ``left``, the better
# layout is kept (each is better for some parts: letters lie down, rectangles keep their columns).
FAR = {"bottom": "bottom_far", "left": "left_far"}

# The directions offered in the nesting window: ``(gravity, gravity_only)``. A direction chosen is tried alone, so the
# layout keeps it (with the others tried too the one with the least area wins, whatever was chosen).
DIRECTIONS = {
    "along_x": ("bottom", True),     # the parts fill the width first; the leftover is a strip across the top
    "along_y": ("left", True),       # the parts fill the height first; the leftover is on the right
    "auto": ("bottom", False),       # every direction is tried, the least area is kept
    "compact": ("compact", True),    # the smallest rectangle round the parts
    "diag": ("diag", True),          # towards the lower left corner
}
DEFAULT_DIRECTION = "along_x"


def direction_of(gravity: str | None, gravity_only: bool | None) -> str:
    """The direction of the window for settings stored before it had one (``gravity`` / ``gravity_only``)."""
    if not gravity_only:
        return DEFAULT_DIRECTION
    return {"bottom": "along_x", "reach_y": "along_x", "left": "along_y", "reach_x": "along_y",
            "compact": "compact", "diag": "diag"}.get(gravity or "", DEFAULT_DIRECTION)
STOCK_ORDERS = ("leftovers", "listed", "largest", "best")
ARRANGEMENTS = ("free", "rows", "columns")
CORNERS = ("bl", "br", "tl", "tr")


@dataclass
class Placement:
    shape: int
    copy: int
    sheet: int     # index into NestResult.stock / utilization (the plates used, in order)
    angle: float   # degrees, rotation about the shape's own coordinate origin
    x: float       # translation applied after the rotation
    y: float


@dataclass
class Squeeze:
    """A part that only fits squeezed in: tilted by ``tilt`` degrees off its nearest angle and / or
    ``relief`` mm closer to the edge of the plate than the border gap."""

    shape: int
    copy: int
    sheet: int
    tilt: float
    relief: float


@dataclass
class NestResult:
    placements: list[Placement] = field(default_factory=list)
    sheets: int = 0
    unplaced: list[tuple[int, int]] = field(default_factory=list)
    utilization: list[float] = field(default_factory=list)  # part area / free area, per plate used
    stock: list[int] = field(default_factory=list)          # container index of every plate used
    units: list[int] = field(default_factory=list)          # which of the container's plates (0, 1, ...)
    squeezed: list[Squeeze] = field(default_factory=list)   # parts that were squeezed in (squeeze runs only)
    suggestion: "NestResult | None" = None                  # a better layout with parts squeezed in, if there is one
    used: list[tuple[float, float, float, float]] = field(default_factory=list)  # bounding box of the parts, per plate
    layout: list[list[tuple]] = field(default_factory=list, repr=False)  # per plate: what was placed (for polishing)
    notes: list[str] = field(default_factory=list)          # how it was made, when that is worth saying (the graphics card)
    # the plates (container indices, sorted) everything was found to fit on -> what they cost (area; leftovers are free)
    mixes: dict[tuple[int, ...], float] = field(default_factory=dict)
    recipe: tuple[int, ...] | None = field(default=None, repr=False)   # made on just these plates, in this order (mix.py)


def is_convex(path: IntPath) -> bool:
    """True for a counter-clockwise polygon that is convex up to integer rounding noise."""
    n = len(path)
    for i in range(n):
        ax, ay = path[i - 1]
        bx, by = path[i]
        cx, cy = path[(i + 1) % n]
        cr = (bx - ax) * (cy - by) - (by - ay) * (cx - bx)
        if cr < -2.0 * (math.hypot(bx - ax, by - ay) + math.hypot(cx - bx, cy - by)):
            return False
    return True


def convex_hull(pts: IntPath) -> IntPath:
    """Counter-clockwise convex hull (monotone chain)."""
    P = sorted(set(pts))
    if len(P) < 3:
        return P

    def half(points):
        h: list = []
        for p in points:
            while len(h) >= 2 and (h[-1][0] - h[-2][0]) * (p[1] - h[-2][1]) - \
                    (h[-1][1] - h[-2][1]) * (p[0] - h[-2][0]) <= 0:
                h.pop()
            h.append(p)
        return h

    lower, upper = half(P), half(reversed(P))
    return lower[:-1] + upper[:-1]


def prepare_convex(p: IntPath) -> tuple[tuple[int, int], list[tuple[int, int]]]:
    """A counter-clockwise convex polygon ready for :func:`convex_minkowski`: its lowest (then leftmost) vertex and its
    edges from there. A piece is summed with many others, so this is done once."""
    n = len(p)
    k = min(range(n), key=lambda i: (p[i][1], p[i][0]))
    q = p[k:] + p[:k]
    q.append(q[0])
    return q[0], [(q[i + 1][0] - q[i][0], q[i + 1][1] - q[i][1]) for i in range(n)]


def convex_minkowski(a, b) -> IntPath:
    """Minkowski sum of two counter-clockwise convex polygons (O(n + m) edge merge); each is a path or
    already :func:`prepare_convex`d. (The hottest loop of nesting: a million sums for a sheet of curved parts.)"""
    (ax, ay), ea = prepare_convex(a) if isinstance(a, list) else a
    (bx, by), eb = prepare_convex(b) if isinstance(b, list) else b
    x, y = ax + bx, ay + by
    out = [(x, y)]
    put = out.append
    na, nb = len(ea), len(eb)
    i = j = 0
    while i < na and j < nb:
        ex, ey = ea[i]
        fx, fy = eb[j]
        cr = ex * fy - ey * fx
        if cr > 0:
            x += ex
            y += ey
            i += 1
        elif cr < 0:
            x += fx
            y += fy
            j += 1
        else:
            x += ex + fx
            y += ey + fy
            i += 1
            j += 1
        put((x, y))
    for ex, ey in ea[i:]:
        x += ex
        y += ey
        put((x, y))
    for fx, fy in eb[j:]:
        x += fx
        y += fy
        put((x, y))
    out.pop()  # back at the start
    return out


# No-fit polygons kept between nestings (the same parts nested again, with another sheet, gap ... changed: the pairs of
# outlines that are the same are not worked out again). Keyed by a digest of the two outlines exactly as they are and the
# merging of their pieces; kept as arrays, at most NFP_STORE_POINTS points (about 16 bytes a point), the oldest go first.
NFP_STORE_POINTS = 2_000_000
_nfp_store: "OrderedDict[tuple, tuple]" = OrderedDict()
_nfp_store_points = 0
_nfp_store_lock = threading.Lock()


def _stored_nfp(key) -> list | None:
    with _nfp_store_lock:
        hit = _nfp_store.get(key)
        if hit is None:
            return None
        _nfp_store.move_to_end(key)
    return [[tuple(q) for q in arr.tolist()] for arr in hit]


def _store_nfp(key, paths: list) -> None:
    global _nfp_store_points
    arrs = tuple(np.asarray(p, dtype=np.int64).reshape(-1, 2) for p in paths)
    n = sum(len(a) for a in arrs)
    if n > NFP_STORE_POINTS // 4:
        return
    with _nfp_store_lock:
        if key in _nfp_store:
            return
        _nfp_store[key] = arrs
        _nfp_store_points += n
        while _nfp_store_points > NFP_STORE_POINTS and _nfp_store:
            _, old = _nfp_store.popitem(last=False)
            _nfp_store_points -= sum(len(a) for a in old)


def _cross(o, a, b) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _in_triangle(p, a, b, c) -> bool:
    return _cross(a, b, p) >= 0 and _cross(b, c, p) >= 0 and _cross(c, a, p) >= 0


def convex_parts(path: IntPath) -> list[IntPath] | None:
    """Split a simple counter-clockwise polygon into convex pieces.

    Ear clipping followed by Hertel-Mehlhorn merging.  Returns ``None`` when the
    polygon is degenerate (the caller then falls back to Clipper's Minkowski).
    """
    P = list(path)
    idx = list(range(len(P)))
    tris: list[list[int]] = []
    guard = 0
    # (whether a corner lies in the ear: all the corners left at once, in integers, the same test as _in_triangle)
    XY = np.asarray(P, dtype=np.int64).reshape(-1, 2)
    while len(idx) > 3 and guard < 10 * len(P) + 10:
        guard += 1
        m = len(idx)
        ia = np.asarray(idx)
        X, Y = XY[ia, 0], XY[ia, 1]
        for k in range(m):
            i0, i1, i2 = idx[k - 1], idx[k], idx[(k + 1) % m]
            a, b, c = P[i0], P[i1], P[i2]
            cr = _cross(a, b, c)
            if cr == 0:
                idx.pop(k)  # collinear vertex: no area to lose
                break
            if cr < 0:
                continue
            ins = (((b[0] - a[0]) * (Y - a[1]) - (b[1] - a[1]) * (X - a[0]) >= 0)
                   & ((c[0] - b[0]) * (Y - b[1]) - (c[1] - b[1]) * (X - b[0]) >= 0)
                   & ((a[0] - c[0]) * (Y - c[1]) - (a[1] - c[1]) * (X - c[0]) >= 0))
            if ins.any() and any(j not in (i0, i1, i2) and P[j] not in (a, b, c) for j in ia[ins].tolist()):
                continue
            tris.append([i0, i1, i2])
            idx.pop(k)
            break
        else:
            return None
    if len(idx) == 3 and _cross(P[idx[0]], P[idx[1]], P[idx[2]]) > 0:
        tris.append(idx)
    elif len(idx) > 3:
        return None
    # Hertel-Mehlhorn: take away every diagonal whose two pieces together are still convex (each diagonal is
    # looked at once; ``owner`` says which piece has the directed edge u -> v, so none is searched for)
    pieces = dict(enumerate(tris))
    owner = {(pc[k], pc[(k + 1) % len(pc)]): pid for pid, pc in pieces.items() for k in range(len(pc))}
    for u, v in [e for e in owner if e[0] < e[1] and (e[1], e[0]) in owner]:
        a, b = owner.get((u, v)), owner.get((v, u))
        if a is None or b is None or a == b:
            continue
        pa, pb = pieces[a], pieces[b]
        i, j = pa.index(u), pb.index(u)
        rest = [pb[(j + 1 + k) % len(pb)] for k in range(len(pb) - 2)]       # the other piece's corners but u, v
        cand = pa[:i + 1] + rest + pa[i + 1:]
        if not is_convex([P[t] for t in cand]):
            continue
        keep, drop = (a, b) if len(pa) >= len(pb) else (b, a)
        for pid in (a, b):
            for k, w in enumerate(pieces[pid]):
                owner.pop((w, pieces[pid][(k + 1) % len(pieces[pid])]), None)
        del pieces[drop]
        pieces[keep] = cand
        for k in range(len(cand)):
            owner[(cand[k], cand[(k + 1) % len(cand)])] = keep
    pieces = list(pieces.values())
    return [[P[t] for t in pc] for pc in pieces]


def _pocket_depth(pts: IntPath, hull: IntPath) -> float:
    """How far the points lie inside the boundary of their convex hull at most (units)."""
    m = len(hull)
    worst = 0.0
    for px, py in pts:
        best = math.inf
        for k in range(m):
            ax, ay = hull[k]
            bx, by = hull[(k + 1) % m]
            dx, dy = bx - ax, by - ay
            L2 = dx * dx + dy * dy
            t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
            d = math.hypot(px - ax - t * dx, py - ay - t * dy)
            if d < best:
                best = d
                if best <= worst:
                    break
        worst = max(worst, best)
    return worst


def merge_pieces(pieces: list[IntPath], tol: float) -> list[IntPath]:
    """Fewer convex pieces: two pieces that share an edge become their convex hull when it lies within ``tol`` of the
    two (a shallow pocket between them is filled). The work of a no-fit polygon grows with the pieces of both parts
    multiplied, and the curves of letters make many small ones; the hulls only add up to ``tol`` to the outline, on the
    safe side."""
    pieces = [list(p) for p in pieces]
    changed = True
    while changed and len(pieces) > 1:
        changed = False
        owners: dict[frozenset, list[int]] = {}
        for i, p in enumerate(pieces):
            for k in range(len(p)):
                owners.setdefault(frozenset((p[k], p[(k + 1) % len(p)])), []).append(i)
        gone: set[int] = set()
        for ids in owners.values():
            if len(ids) != 2 or ids[0] == ids[1] or ids[0] in gone or ids[1] in gone:
                continue
            i, j = ids
            both = pieces[i] + pieces[j]
            hull = convex_hull(both)
            if len(hull) >= 3 and _pocket_depth(both, hull) <= tol:
                pieces[i] = hull
                gone.add(j)
                changed = True
        pieces = [p for k, p in enumerate(pieces) if k not in gone]
    return pieces


class _Variant:
    __slots__ = ("paths", "bbox", "area", "_convex", "_pieces", "_merge", "sig", "holes", "solid", "_prep", "_negprep",
                 "_digest", "_straight", "_turned")

    def __init__(self, paths: list[IntPath], holes: list[IntPath] | None = None, merge: float = 0.0):
        self.paths = paths
        self.holes = holes or []          # the room inside the part, counter-clockwise like the outline
        # outline minus holes as one set of paths (non-zero fill): what is really solid
        self.solid = paths + [list(reversed(h)) for h in self.holes]
        xs = [p[0] for path in paths for p in path]
        ys = [p[1] for path in paths for p in path]
        self.bbox = (min(xs), min(ys), max(xs), max(ys))
        # the shape wherever it lies: two angles with the same one only differ by a move (a rectangle at
        # 0 and 180 degrees)
        self.sig = frozenset([(x - self.bbox[0], y - self.bbox[1]) for path in paths for x, y in path]
                             + [(x - self.bbox[0], y - self.bbox[1], 1) for path in self.holes for x, y in path])
        self.area = sum(abs(pyclipper.Area(p)) for p in paths)
        self._merge = merge
        self._convex = self._pieces = None      # (made when first asked for: the graphics card needs neither)
        self._prep = None
        self._negprep = None
        self._digest = None
        self._straight, self._turned = None, 0.0    # (the part not turned, and how far this one is)

    @property
    def convex(self) -> list:
        """Per outline its hull when it is convex (nearly: a slightly larger, safe no-fit polygon), else None."""
        if self._convex is None:
            self._convex = [convex_hull(p) if is_convex(p) else None for p in self.paths]
        return self._convex

    @property
    def pieces(self) -> list[IntPath] | None:
        """The outlines split into convex pieces (None: one could not be split)."""
        if self._pieces is None and self._straight is not None and self._straight.pieces:
            # (the pieces of the part not turned, turned: splitting it again at every angle took half of the time)
            r = math.radians(self._turned)
            rot = np.array([[math.cos(r), math.sin(r)], [-math.sin(r), math.cos(r)]])
            self._pieces = []
            for p in self._straight.pieces:
                h = convex_hull([tuple(q) for q in np.rint(np.asarray(p, dtype=float) @ rot).astype(np.int64).tolist()])
                if len(h) >= 3:
                    self._pieces.append(h)
        if self._pieces is None:
            pieces: list[IntPath] | None = []
            for p, hull in zip(self.paths, self.convex):
                parts = [hull] if hull else convex_parts(p)
                if parts is None:
                    pieces = None
                    break
                if self._merge > 0 and len(parts) > 2:
                    parts = merge_pieces(parts, self._merge)
                pieces += parts
            self._pieces = pieces if pieces is not None else False
        return self._pieces if self._pieces is not False else None

    def digest(self) -> bytes:
        """The outline and the holes exactly (16 bytes): what a no-fit polygon kept between nestings is found by."""
        if self._digest is None:
            h = hashlib.blake2b(digest_size=16)
            for tag, group in ((b"p", self.paths), (b"h", self.holes)):
                for path in group:
                    h.update(tag)
                    h.update(np.asarray(path, dtype=np.int64).tobytes())
            self._digest = h.digest()
        return self._digest

    def prep(self) -> list:
        """The convex pieces ready for summing (made once)."""
        if self._prep is None:
            self._prep = [prepare_convex(pc) for pc in self.pieces or []]
        return self._prep

    def negprep(self) -> list:
        """The pieces turned half round about the origin (negated), ready for summing (made once)."""
        if self._negprep is None:
            self._negprep = [prepare_convex([(-x, -y) for x, y in pc]) for pc in self.pieces or []]
        return self._negprep


def _rotate_int(paths: list[list[Pt]], ang: float) -> list[IntPath]:
    c, s = math.cos(math.radians(ang)), math.sin(math.radians(ang))
    out = []
    for p in paths:
        rp = [(x * c - y * s, x * s + y * c) for x, y in p]
        ip = clip.to_int(rp)
        if pyclipper.Orientation(ip) is False:
            ip.reverse()
        out.append(ip)
    return out


def _same_outline(a: np.ndarray, b: np.ndarray, tol: float = 0.02) -> bool:
    """Whether two outlines (n x 2 points, the lower left of their bounding boxes at the origin) have the
    same points, whatever their order and start point, within ``tol`` mm."""
    if len(a) != len(b):
        return False
    xs = b[np.argsort(b[:, 0])]
    for x, y in a:
        lo, hi = np.searchsorted(xs[:, 0], [x - tol, x + tol])
        if lo == hi or not np.any(np.abs(xs[lo:hi, 1] - y) <= tol):
            return False
    return True


def _outline(outer: list[list[Pt]], half: float, tol: float, max_points: int) -> list[list[Pt]]:
    """The outline of a part for nesting: grown by half the gap and simplified.

    Round joins lie within tol/2 and the simplification within tol inside the true outline, so growing by
    an extra 1.5 tol keeps the simplified outline on the safe side. A part with more than ``max_points``
    points is simplified more (the tolerance grows by half each time, up to 4 mm), which makes the
    nesting a lot faster and leaves the part a little further from its neighbours."""
    t = max(0.01, tol)
    while True:
        grown = clip.offset(outer, half + 1.5 * t, "round", arc_tol=t / 2)
        grown = [q for q in (simplify_polyline(p + [p[0]], t)[:-1] for p in grown) if len(q) >= 3]
        grown = [p for p, _ in clip.polytree(grown, "nonzero")]
        if max_points <= 0 or sum(len(p) for p in grown) <= max_points or t >= 4.0:
            return grown
        t = min(4.0, t * 1.5)


def _rooms(holes: list[list[Pt]], half: float, tol: float, most: int = 6) -> list[list[Pt]]:
    """The room in the holes of a part for other (grown) parts: the holes shrunk by half the gap and a
    little more, simplified towards the inside. At most the ``most`` biggest holes are kept."""
    if not holes:
        return []
    t = max(0.01, tol)
    out = []
    for h in sorted(holes, key=lambda q: -abs(polygon_area(q)))[:most]:
        if polygon_area(h) < 0:
            h = h[::-1]   # counter-clockwise, so that a negative offset shrinks it
        shrunk = clip.offset([h], -(half + 1.5 * t), "round", arc_tol=t / 2)
        for q in shrunk:
            q = simplify_polyline(q + [q[0]], t)[:-1]
            if len(q) >= 3 and abs(polygon_area(q)) > 1.0:
                out.append(q)
    return out


def _turn(paths: list[IntPath], angle: float) -> list[IntPath]:
    """The paths turned by ``angle`` degrees about the origin (exact for quarter turns)."""
    angle = angle % 360.0
    k = round(angle / 90.0)
    if abs(angle - 90.0 * k) < 1e-9:
        k %= 4
        if k == 0:
            return paths
        f = ((lambda x, y: (-y, x)), (lambda x, y: (-x, -y)), (lambda x, y: (y, -x)))[k - 1]
        return [[f(x, y) for x, y in p] for p in paths]
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    return [[(round(x * c - y * s), round(x * s + y * c)) for x, y in p] for p in paths]


def _translate(paths: list[IntPath], dx: int, dy: int) -> list[IntPath]:
    return [[(x + dx, y + dy) for x, y in p] for p in paths]


def _region_box(polys: list[list[Pt]]) -> tuple[float, float, float, float] | None:
    pts = [q for p in polys for q in p]
    if not pts:
        return None
    return (min(x for x, _ in pts), min(y for _, y in pts), max(x for x, _ in pts), max(y for _, y in pts))


def _axis_rect(polys: list[list[Pt]]) -> tuple[float, float, float, float] | None:
    """``(x0, y0, x1, y1)`` when the polygons are one axis-parallel rectangle."""
    if len(polys) != 1 or len(polys[0]) != 4:
        return None
    xs, ys = sorted({round(x, 6) for x, _ in polys[0]}), sorted({round(y, 6) for _, y in polys[0]})
    if len(xs) != 2 or len(ys) != 2:
        return None
    a, b, c, d = polys[0]
    if not ((a[0] == b[0] or a[1] == b[1]) and (b[0] == c[0] or b[1] == c[1])
            and (c[0] == d[0] or c[1] == d[1]) and (d[0] == a[0] or d[1] == a[1])):
        return None
    return (min(x for x, _ in polys[0]), min(y for _, y in polys[0]),
            max(x for x, _ in polys[0]), max(y for _, y in polys[0]))


class _Box:
    """A container prepared for nesting: the area the inflated parts must stay inside."""

    POINT_BUDGET = 400   # points of the usable area (see the simplification below)

    def __init__(self, index: int, c: Container, margin, spacing: float, tol: float, relief: float = 0.0):
        """``margin``: the gap kept off the edge of the plate, one for every edge or ``(left, bottom, right, top)``."""
        S = clip.SCALE
        half = spacing / 2.0
        self.index, self.c = index, c
        edges = tuple(float(m) for m in margin) if isinstance(margin, (tuple, list)) else (float(margin),) * 4
        # parts may come ``relief`` closer to the edge of the plate (never past the edge itself)
        self.relief = min(relief, max(0.0, max(edges)))
        ml, mb, mr, mt = (max(0.0, m - self.relief) for m in edges)
        margin = min(ml, mb, mr, mt)
        region = clip.normalize(c.region)
        self.material = abs(clip.area(region))
        # a rectangular plate with parts that stay on it: the plate is the rectangle and the parts are obstacles, taken out
        # with their no-fit polygons like parts placed on it (cheap, from convex pieces). Taken out of the outline of the
        # plate instead, they made it a polygon of hundreds of points, and where every part fits in it cost a second or
        # more for every part and angle: three minutes before the first part was placed
        self.plate = None
        self.obstacles: list[tuple[list[list[Pt]], list[list[Pt]]]] = []      # (outline, its holes), grown by half the gap
        prect = _axis_rect(region) if c.obstacles else None
        if prect:
            x0, y0, x1, y1 = prect
            self.plate = (round((x0 + ml - half) * S), round((y0 + mb - half) * S),
                          round((x1 - mr + half) * S), round((y1 - mt + half) * S))
            t0 = min(max(0.02, tol / 2), 0.1)
            grown = clip.offset(clip.normalize(c.obstacles, "nonzero"), half + 1.5 * t0, "round", arc_tol=t0 / 2)
            for outer, holes in clip.polytree(grown):
                o = simplify_polyline(list(outer) + [outer[0]], t0)[:-1]
                if len(o) < 3:
                    continue
                if polygon_area(o) < 0:
                    o = o[::-1]
                rooms = []
                for h in holes:
                    h = simplify_polyline(list(h) + [h[0]], t0)[:-1]
                    if len(h) >= 3 and abs(polygon_area(h)) > 1.0:
                        rooms.append(h if polygon_area(h) > 0 else h[::-1])
                self.obstacles.append((o, rooms))
        rect = None if c.obstacles else _axis_rect(region)
        if rect:
            x0, y0, x1, y1 = rect
            self.rect = (round((x0 + ml - half) * S), round((y0 + mb - half) * S),
                         round((x1 - mr + half) * S), round((y1 - mt + half) * S))
            self.paths: list[IntPath] = []
            self.bbox = self.rect
            self.free = max(0.0, (x1 - x0) * (y1 - y0))
            return
        # the margin keeps off the plate's edge, the spacing off the parts fixed on it; the outline
        # is simplified towards the inside so the parts stay on the safe side of it. A plate with a lot
        # of detail (many parts fixed on it, drawn with many points) is simplified more: every point costs
        # time in the no-fit polygons of every part, and the parts end up a little further from the detail
        ct = min(max(0.02, tol / 2), 0.1)
        fixed = clip.normalize(c.obstacles, "nonzero") if c.obstacles else []
        while True:
            usable = clip.offset(region, half - margin - 1.5 * ct, "round", arc_tol=ct / 2)
            usable = [q for q in (simplify_polyline(p + [p[0]], ct)[:-1] for p in usable) if len(q) >= 3]
            if max(ml, mb, mr, mt) > margin:      # (edges of their own: a plate of any shape, kept off the sides of its box)
                bx = _region_box(region)
                if bx is not None:
                    x0, y0, x1, y1 = bx[0] + ml - half, bx[1] + mb - half, bx[2] - mr + half, bx[3] - mt + half
                    usable = clip.boolean(usable, [[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]], "intersection") \
                        if x1 > x0 and y1 > y0 else []
            if fixed:
                grown = clip.offset(fixed, half + 1.5 * ct, "round", arc_tol=ct / 2)
                grown = [q for q in (simplify_polyline(p + [p[0]], ct)[:-1] for p in grown) if len(q) >= 3]
                usable = clip.boolean(usable, grown, "difference")
            if sum(len(q) for q in usable) <= self.POINT_BUDGET or ct >= 1.0:
                break
            ct = min(1.0, ct * 1.6)
        usable = clip.normalize(usable)
        self.free = abs(clip.area(clip.boolean(region, c.obstacles, "difference"))) if c.obstacles else self.material
        self.rect = None
        r = _axis_rect(usable)
        if r:
            self.rect = (round(r[0] * S), round(r[1] * S), round(r[2] * S), round(r[3] * S))
            self.paths = []
            self.bbox = self.rect
            return
        self.paths = [clip.to_int(p) for p in usable]
        if self.paths:
            xs = [q[0] for path in self.paths for q in path]
            ys = [q[1] for path in self.paths for q in path]
            self.bbox = (min(xs), min(ys), max(xs), max(ys))
        else:
            self.bbox = None

    @property
    def usable(self) -> bool:
        return self.bbox is not None and (self.rect is None or (self.rect[2] >= self.rect[0]
                                                                and self.rect[3] >= self.rect[1]))


def nfp_of(VA: "_Variant", VB: "_Variant") -> list[IntPath]:
    """The no-fit polygon of ``VB`` against ``VA``: where the reference of B may not be put (both at the origin)."""
    A, B = VA.paths, VB.paths
    if len(A) == 1 and len(B) == 1 and VA.convex[0] and VB.convex[0]:
        res = [convex_minkowski(VA.convex[0], [(-x, -y) for x, y in VB.convex[0]])]
    elif VA.pieces is not None and VB.pieces is not None:
        # Minkowski sums distribute over unions: combine the convex pieces
        # (all the sums turn counter-clockwise: they are joined a few at a time, which is far faster than all at once)
        negs = VB.negprep()
        res = clip.union_all([convex_minkowski(pa, nb) for pa in VA.prep() for nb in negs])
    else:
        pc = clip.Clipper()
        added = False
        for pa in A:
            for pb in B:
                # pyclipper.MinkowskiDiff(p, q) = {q - p}: the NFP {a - b} is (pb, pa).  The
                # result only covers the band swept along the boundary, so the interior is
                # filled with A shifted by one point of B.
                for r in pyclipper.MinkowskiDiff(pb, pa):
                    if len(r) >= 3:
                        pc.AddPath(r, pyclipper.PT_SUBJECT, True)
                        added = True
                bx, by = pb[0]
                pc.AddPath([(x - bx, y - by) for x, y in pa], pyclipper.PT_SUBJECT, True)
        res = pc.Execute(pyclipper.CT_UNION, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO) if added else []
    if VA.holes or VB.holes:
        res = list(res) + room_terms(VA, VB)
    return res


def room_terms(VA: "_Variant", VB: "_Variant") -> list[IntPath]:
    """Where the no-fit polygon of two parts does not apply: when one lies inside a hole of the other.
    They are clockwise paths, which cancel the (counter-clockwise) no-fit polygon where they lie."""
    terms: list[IntPath] = []
    wb, hb = VB.bbox[2] - VB.bbox[0], VB.bbox[3] - VB.bbox[1]
    for h in VA.holes:  # B inside a hole of A
        xs, ys = [q[0] for q in h], [q[1] for q in h]
        if max(xs) - min(xs) >= wb and max(ys) - min(ys) >= hb:
            terms += [list(reversed(p)) for p in Nester._ifp_paths([h], VB)]
    wa, ha = VA.bbox[2] - VA.bbox[0], VA.bbox[3] - VA.bbox[1]
    for h in VB.holes:  # A inside a hole of B: B's reference is where A's would be, mirrored
        xs, ys = [q[0] for q in h], [q[1] for q in h]
        if max(xs) - min(xs) >= wa and max(ys) - min(ys) >= ha:
            terms += [list(reversed([(-x, -y) for x, y in p])) for p in Nester._ifp_paths([h], VA)]
    return terms


# The no-fit polygons of a sheet of many different curved parts are worked out on the processors of the computer at once
# (the first layout spent half a minute making them one after the other). Below this many sums of convex pieces (about
# 5 s on one processor) it is not worth starting the helpers. IYICAM_NEST_PROCESSES: how many helpers (0 or 1: none).
PARALLEL_WORK = 300_000


def nest_processes() -> int:
    from ..core import processes
    if not processes.available():            # (a browser: no processes)
        return 0
    import multiprocessing as mp
    if mp.parent_process() is not None:      # (in a helper, or a script without a __main__ guard started again: no helpers)
        return 0
    raw = os.environ.get("IYICAM_NEST_PROCESSES", "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            return 0
    # every processor: the helpers run at a lower priority (the computer stays usable) and the main process waits
    return max(1, os.cpu_count() or 1)


_worker_variants: dict = {}


def _nfp_batch(task):
    """In a helper process: the no-fit polygons of one part against a few others."""
    a, merge, (apaths, aholes), others = task

    def variant(cls, rel, paths, holes):
        # (a part's outline at an angle, split into convex pieces once per helper: it comes again in many batches; it
        # was made again for every pair, which cost more than the no-fit polygons themselves)
        key = (cls, rel, merge, len(paths), sum(len(p) for p in paths), tuple(paths[0][0]) if paths and paths[0] else None)
        v = _worker_variants.get(key)
        if v is None:
            if len(_worker_variants) > 4096:
                _worker_variants.clear()
            v = _worker_variants[key] = _Variant(paths, holes, merge)
        return v
    VA = variant(a, 0.0, apaths, aholes)
    out = []
    for b, rel, bpaths, bholes in others:
        out.append((b, rel, [list(map(tuple, p)) for p in nfp_of(VA, variant(b, rel, bpaths, bholes))]))
    return a, out


class Nester:
    def __init__(self, shapes: Sequence[NestShape], settings: NestSettings, every_angle: bool = False):
        """``every_angle``: every layout tries all the angles; else many of them are left to the tightening (``fine``)."""
        self.shapes = list(shapes)
        # the outlines are simplified, and what the simplification adds is gap: a small spacing asks for a small
        # tolerance (the gap between two curved parts is then the spacing and a few hundredths of it more)
        settings = replace(settings, tolerance=min(settings.tolerance, max(0.05, settings.spacing * 0.025)))
        self.st = settings
        half = settings.spacing / 2.0
        # convex pieces that lie this close to their hull are one piece (the pocket between them filled): a tenth of the
        # gap, at most 0.6 mm; the no-fit polygons of curved parts get several times cheaper, the layouts stay the same
        self._merge = min(0.6, 0.1 * settings.spacing) * clip.SCALE
        conts = settings.containers or [Container.rect(settings.sheet_width, settings.sheet_height)]
        self.boxes = [_Box(i, c, self.edge_gaps(), settings.spacing, settings.tolerance)
                      for i, c in enumerate(conts)]
        # shapes with the same outline share their work: ``cls`` is the class of a shape; its outline is
        # kept with the lower left corner of the part's bounding box at the origin (``offset`` is where
        # that corner was) and turned about that corner
        self.cls: list[int] = []
        self.offset: list[tuple[float, float]] = []
        self.angles: list[list[float]] = []            # the angles of every shape, each look once
        self.fine: list[list[float]] = []              # the angles only the tightening uses (tight.py)
        self.skey: list[tuple] = []                    # shapes that are the same for placing
        self._grown: list[list[list[Pt]]] = []         # per class: its outline
        self._rooms: list[list[list[Pt]]] = []         # per class: the holes other parts may be placed in
        self._vcache: list[dict[float, _Variant]] = []  # per class: the outline at an angle, made when asked
        self._relieved_boxes: dict[tuple[int, float], _Box] = {}
        self.areas: list[float] = []                    # the material of a part: its outline minus its holes
        self.gross: list[float] = []                    # the area inside its outline
        classes: list[tuple[np.ndarray, float, np.ndarray]] = []  # per class: outline as drawn, area, holes as drawn
        for sh in self.shapes:
            outer = [p for p, _ in clip.polytree(sh.polys, "nonzero")] or sh.polys
            self.gross.append(sum(abs(polygon_area(p)) for p in outer))
            holes = [h for h in sh.holes if len(h) >= 3]
            hole_area = sum(abs(polygon_area(h)) for h in holes)
            self.areas.append(max(0.0, self.gross[-1] - hole_area))
            grown = _outline(outer, half, settings.tolerance, settings.max_points)
            if not grown:
                self.cls.append(-1)
                self.offset.append((0.0, 0.0))
                self.angles.append([])
                self.fine.append([])
                self.skey.append(())
                continue
            # the part as drawn decides what is the same (copies drawn anywhere, with any start point)
            mx = min(x for p in outer for x, _ in p)
            my = min(y for p in outer for _, y in p)
            pts = np.array([(x - mx, y - my) for p in outer for x, y in p])
            hpts = np.array([(x - mx, y - my) for h in holes for x, y in h]).reshape(-1, 2)
            c = next((i for i, (q, area, hq) in enumerate(classes)
                      if len(q) == len(pts) and abs(area - self.areas[-1]) <= 1e-4 * area + 1e-6
                      and np.allclose(q.max(axis=0), pts.max(axis=0), atol=0.05) and _same_outline(pts, q)
                      and len(hq) == len(hpts) and (not len(hq) or _same_outline(hpts, hq))), None)
            if c is None:
                c = len(classes)
                classes.append((pts, self.areas[-1], hpts))
                self._grown.append([[(x - mx, y - my) for x, y in p] for p in grown])
                self._rooms.append(_rooms([[(x - mx, y - my) for x, y in h] for h in holes], half,
                                          settings.tolerance))
                self._vcache.append({})
            self.cls.append(c)
            self.offset.append((mx, my))
            seen, keep, looks = set(), [], []
            src = classes[c][0]
            wanted = list(sh.rotations if sh.rotations is not None else settings.rotations)
            plain, fine = (wanted, []) if every_angle or settings.arrange != "free" else T.split(wanted)
            self.fine.append(fine)
            for ang in plain:
                a = round(float(ang) % 360.0, 6)
                v = self._variant(c, a)
                if a in keep or v.sig in seen:
                    continue
                # (the outline as drawn turned by this angle: a part that looks the same turned is tried once, also when the
                # grown, simplified outlines differ a little)
                r = math.radians(a)
                q = src @ np.array([[math.cos(r), math.sin(r)], [-math.sin(r), math.cos(r)]])
                q = q - q.min(axis=0)
                if any(_same_outline(q, o) for o in looks):
                    continue
                seen.add(v.sig)
                looks.append(q)
                keep.append(a)
            self.angles.append(keep)
            self.skey.append((c, tuple(keep), sh.tilt))
        self.mixes: dict[tuple[int, ...], float] = {}   # what choose_plate_order found everything to fit on
        self._rank: dict[int, int] = {}                 # the place of every plate in the order ``best`` found
        self._nfp_cache: dict[tuple, list[IntPath]] = {}
        self._nfp_np_cache: dict[tuple, list[tuple]] = {}   # the same as arrays with their bounding boxes
        self._nfp0_cache: dict[tuple, list[IntPath]] = {}
        self.stats = {"nfp": 0, "overlap_tests": 0}  # work done: no-fit polygons made, overlaps tested
        self.cancel: Callable[[], bool] | None = None
        self.enough: Callable[[], bool] | None = None   # (the best so far is asked for now)
        self.until: float | None = None            # (perf_counter: T.OutOfTime in the middle of a layout after it)
        self.squeeze_until: float | None = None    # (no more squeezing in after this time: perf_counter)
        self.gravity = settings.gravity
        self._feasible_cache: dict[tuple, tuple[list[IntPath], tuple] | None] = {}

    def free_turn(self, si: int) -> bool:
        """Whether a part may take any angle at all (NestSettings.flush, unless it has a rule of its own)."""
        return self.st.flush and self.shapes[si].rotations is None

    def edge_gaps(self) -> tuple[float, float, float, float]:
        """The gap kept off every edge of the plates: (left, bottom, right, top)."""
        m = self.st.margins
        if m is not None and len(m) == 4:
            return tuple(max(0.0, float(x)) for x in m)
        return (max(0.0, float(self.st.margin)),) * 4

    # -- geometry ----------------------------------------------------------------------
    def _nfp(self, a: int, aa: float, b: int, ba: float) -> list[IntPath]:
        """No-fit polygon of shape ``b`` at angle ``ba`` against shape ``a`` at angle ``aa``: where the
        reference of b may not be put. It only depends on the angle between the two, and turning the pair
        turns it, so one is computed per pair of shapes and angle between them and the others are turned
        copies of it (a reflected one for the pair the other way round)."""
        key = (a, aa, b, ba)
        hit = self._nfp_cache.get(key)
        if hit is not None:
            return hit
        if a <= b:
            res = _turn(self._nfp0(a, b, round((ba - aa) % 360.0, 6)), aa)
        else:  # NFP(A, B) = -NFP(B, A)
            res = _turn(self._nfp0(b, a, round((aa - ba) % 360.0, 6)), ba + 180.0)
        self._nfp_cache[key] = res
        return res

    def _nfp_np(self, a: int, aa: float, b: int, ba: float) -> list[tuple]:
        """:meth:`_nfp` as ``(array, x0, y0, x1, y1)`` per path: moving one is an addition, and whether it can
        matter somewhere is a test of its bounding box."""
        key = (a, aa, b, ba)
        hit = self._nfp_np_cache.get(key)
        if hit is None:
            hit = []
            for path in self._nfp(a, aa, b, ba):
                arr = np.asarray(path, dtype=np.int64).reshape(-1, 2)
                if len(arr):
                    lo, hi = arr.min(axis=0), arr.max(axis=0)
                    hit.append((arr, int(lo[0]), int(lo[1]), int(hi[0]), int(hi[1])))
            self._nfp_np_cache[key] = hit
        return hit

    def _nfp0(self, a: int, b: int, rel: float) -> list[IntPath]:
        """NFP of shape ``b`` turned by ``rel`` against shape ``a`` (not turned)."""
        key = (a, b, rel)
        hit = self._nfp0_cache.get(key)
        if hit is not None:
            return hit
        self._check()
        VA, VB = self._variant(a, 0.0), self._variant(b, rel)
        gkey = (VA.digest(), VB.digest(), self._merge)
        res = _stored_nfp(gkey)
        if res is not None:                       # (worked out in an earlier nesting)
            self._nfp0_cache[key] = res
            return res
        self.stats["nfp"] += 1
        res = nfp_of(VA, VB)
        self._nfp0_cache[key] = res
        _store_nfp(gkey, res)
        return res

    def pair_jobs(self) -> list[tuple[int, int, float]]:
        """Every no-fit polygon a layout can ask for (a pair of classes, the angle between them) that is not known yet."""
        angs: dict[int, set] = {}
        for i, c in enumerate(self.cls):
            if c >= 0:
                angs.setdefault(c, set()).update(self.angles[i])
        out = []
        cs = sorted(angs)
        for x in cs:
            for y in cs:
                if y < x:
                    continue
                for rel in sorted({round((by - ax) % 360.0, 6) for ax in angs[x] for by in angs[y]}):
                    if (x, y, rel) in self._nfp0_cache:
                        continue
                    VA, VB = self._variant(x, 0.0), self._variant(y, rel)
                    if (VA.digest(), VB.digest(), self._merge) in _nfp_store:
                        continue
                    out.append((x, y, rel))
        return out

    def precompute_worth(self) -> list | None:
        """The pairs whose no-fit polygons are worth working out on the helpers at once, or None (a few parts: they are
        done as they come)."""
        jobs = self.pair_jobs()
        if any(self._variant(a, 0.0).pieces is None or self._variant(b, r).pieces is None for a, b, r in jobs):
            return None
        work = sum(len(self._variant(a, 0.0).pieces) * len(self._variant(b, r).pieces) for a, b, r in jobs)
        return jobs if work >= PARALLEL_WORK else None

    def precompute(self, workers: int | None = None, progress: Callable[[int, int], None] | None = None,
                   pool=None) -> int:
        """Work out the no-fit polygons of every pair of parts at once on the processors of the computer (they are what the
        first layout spends nearly all its time on, one after the other). Only when it is worth it: a few parts are done
        as they come. Returns how many were made; anything that goes wrong leaves the rest to the usual way. ``pool``:
        helper processes already started (they are used and left running), else a pool is started for this."""
        workers = nest_processes() if workers is None else workers
        if workers < 2 and pool is None:
            return 0
        jobs = self.precompute_worth()
        if jobs is None:
            return 0
        by_first: dict[int, list] = {}
        for a, b, r in jobs:
            by_first.setdefault(a, []).append((b, r))
        tasks = []
        for a, rest in by_first.items():
            VA = self._variant(a, 0.0)
            for k in range(0, len(rest), 16):                # (small batches: the processors stay busy to the end)
                tasks.append((a, self._merge, (VA.paths, VA.holes),
                              [(b, r, self._variant(b, r).paths, self._variant(b, r).holes) for b, r in rest[k:k + 16]]))
        tasks.sort(key=lambda t: -len(self._variant(t[0], 0.0).pieces) * len(t[3]))   # (the biggest first)
        import concurrent.futures as cf
        import multiprocessing as mp
        done = 0
        own = pool is None
        if own:
            try:
                from .parallel import _init
                pool = cf.ProcessPoolExecutor(max_workers=min(workers, len(tasks)), mp_context=mp.get_context("spawn"),
                                              initializer=_init, initargs=(None, "normal"))
            except Exception:  # noqa: BLE001  (no processes here: the usual way)
                return 0
        try:
            pending = {pool.submit(_nfp_batch, t) for t in tasks}
            while pending:
                self._check()
                finished, pending = cf.wait(pending, timeout=0.2)
                if progress is not None:
                    progress(len(tasks) - len(pending), len(tasks))
                for f in finished:
                    a, results = f.result()
                    VA = self._variant(a, 0.0)
                    for b, r, res in results:
                        if (a, b, r) not in self._nfp0_cache:
                            self._nfp0_cache[(a, b, r)] = res
                            _store_nfp((VA.digest(), self._variant(b, r).digest(), self._merge), res)
                            self.stats["nfp"] += 1
                            done += 1
        except NestCancelled:
            if own:
                pool.shutdown(wait=False, cancel_futures=True)
            raise
        except Exception:  # noqa: BLE001  (a helper that failed: what is missing is made the usual way)
            if own:
                pool.shutdown(wait=False, cancel_futures=True)
            return done
        if own:
            pool.shutdown(wait=True)
        return done

    def _room_terms(self, VA: _Variant, VB: _Variant) -> list[IntPath]:
        return room_terms(VA, VB)

    def _check(self) -> None:
        if self.cancel is not None and self.cancel():
            raise NestCancelled()
        if self.until is not None and time.perf_counter() > self.until:
            raise T.OutOfTime()

    def _variant(self, c: int, ang: float) -> _Variant:
        """The outline of a class at an angle, made when first asked for."""
        ang = round(ang % 360.0, 6)
        v = self._vcache[c].get(ang)
        if v is None:
            v = self._vcache[c][ang] = _Variant(_rotate_int(self._grown[c], ang), _rotate_int(self._rooms[c], ang),
                                                self._merge)
            if ang % 45.0:
                v._straight, v._turned = self._variant(c, 0.0), ang
        return v

    def _relieved(self, box: _Box, relief: float) -> _Box:
        """The plate with parts allowed ``relief`` mm closer to its edge."""
        key = (box.index, relief)
        b = self._relieved_boxes.get(key)
        if b is None:
            b = self._relieved_boxes[key] = _Box(box.index, box.c, self.edge_gaps(), self.st.spacing,
                                                 self.st.tolerance, relief)
        return b

    def _feasible(self, box: _Box, c: int, ang: float) -> tuple[list[IntPath], tuple] | None:
        """Where the reference of a class can be placed on an empty plate: ``(paths, bbox)`` or ``None``."""
        ang = round(ang % 360.0, 6)
        key = (box.index, box.relief, c, ang)
        if key in self._feasible_cache:
            return self._feasible_cache[key]
        res = self._compute_feasible(box, self._variant(c, ang))
        self._feasible_cache[key] = res
        return res

    def _obstacle_variants(self, box: _Box) -> list[_Variant]:
        """The parts that stay on a plate as outlines with convex pieces (made once per plate)."""
        key = ("obstacles", box.index, box.relief)
        got = self._feasible_cache.get(key)
        if got is None:
            got = [_Variant([clip.to_int(o)], [clip.to_int(h) for h in rooms], self._merge) for o, rooms in box.obstacles]
            self._feasible_cache[key] = got
        return got

    def _compute_feasible(self, box: _Box, v: _Variant):
        if not box.usable:
            return None
        bx0, by0, bx1, by1 = v.bbox
        if box.rect is not None:
            ux0, uy0, ux1, uy1 = box.rect
            x0, x1, y0, y1 = ux0 - bx0, ux1 - bx1, uy0 - by0, uy1 - by1
            if x1 < x0 or y1 < y0:
                return None
            if x1 == x0:
                x1 += 1
            if y1 == y0:
                y1 += 1
            ifp = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
            return [ifp], (x0, y0, x1, y1)
        if box.plate is not None:
            ux0, uy0, ux1, uy1 = box.plate
            x0, x1, y0, y1 = ux0 - bx0, ux1 - bx1, uy0 - by0, uy1 - by1
            if x1 < x0 or y1 < y0:
                return None
            feas = [[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]]
            pc = clip.Clipper()
            added = 0
            for ov in self._obstacle_variants(box):
                ox0, oy0, ox1, oy1 = ov.bbox                    # (an obstacle the part cannot reach from the plate: left out)
                if ox1 - bx0 < x0 or ox0 - bx1 > x1 or oy1 - by0 < y0 or oy0 - by1 > y1:
                    continue
                gkey = (ov.digest(), v.digest(), self._merge)
                paths = _stored_nfp(gkey)
                if paths is None:
                    self._check()
                    paths = nfp_of(ov, v)
                    _store_nfp(gkey, paths)
                for path in paths:
                    pc.AddPath(path, pyclipper.PT_CLIP, True)
                    added += 1
            if added:
                pc.AddPaths(feas, pyclipper.PT_SUBJECT, True)
                feas = pc.Execute(pyclipper.CT_DIFFERENCE, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO)
        else:
            cx0, cy0, cx1, cy1 = box.bbox
            if bx1 - bx0 > cx1 - cx0 or by1 - by0 > cy1 - cy0:
                return None
            feas = self._ifp_paths(box.paths, v)
        if not feas:
            return None
        xs = [q[0] for p in feas for q in p]
        ys = [q[1] for p in feas for q in p]
        return feas, (min(xs), min(ys), max(xs), max(ys))

    @staticmethod
    def _ifp_paths(region: list[IntPath], v: _Variant) -> list[IntPath]:
        """Where the reference of a part can be put so that the part lies inside ``region`` (counter-clockwise
        outlines, holes clockwise): the inner fit polygon, as paths."""
        # The part can be anywhere inside the region R except where it touches R's boundary: the band of
        # the boundary swept by the part, plus the reference point of every outline must lie in R (the part
        # is then inside, not in a hole or outside).
        band = clip.Clipper()
        for pa in v.paths:
            for rb in region:
                for r in pyclipper.MinkowskiDiff(pa, rb):  # {rb - pa}
                    if len(r) >= 3:
                        band.AddPath(r, pyclipper.PT_SUBJECT, True)
        banned = band.Execute(pyclipper.CT_UNION, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO)
        inside = None
        for pa in v.paths:
            px, py = pa[0]
            moved = [[(x - px, y - py) for x, y in rb] for rb in region]
            if inside is None:
                inside = moved
            else:
                pc = clip.Clipper()
                pc.AddPaths(inside, pyclipper.PT_SUBJECT, True)
                pc.AddPaths(moved, pyclipper.PT_CLIP, True)
                inside = pc.Execute(pyclipper.CT_INTERSECTION, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO)
        pc = clip.Clipper()
        pc.AddPaths(inside or [], pyclipper.PT_SUBJECT, True)
        if banned:
            pc.AddPaths(banned, pyclipper.PT_CLIP, True)
        feas = pc.Execute(pyclipper.CT_DIFFERENCE, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO)
        return [p for p in feas if len(p) >= 3]

    def _keys(self, V: np.ndarray, v: _Variant, used_bbox) -> tuple[np.ndarray, np.ndarray]:
        """Score (primary, secondary: smaller is better) of each position (n x 2) of a part, by the gravity.

        It is where the part ends up that counts (the lower left of its bounding box), not where its
        reference is, so that angles can be compared; equal ones keep the first angle.

        * ``left`` / ``bottom``: the place where the part reaches least far right / up (its far edge lowest: a tall
          part lies down when that keeps the layout lower), then the lowest / leftmost
        * ``compact``: the place that makes the rectangle round all the parts smallest
        * ``reach_x`` / ``reach_y``: the place that makes the layout least longer (wider), then the lowest / leftmost
        * ``diag``: the place nearest the lower left corner (x + y)"""
        g = self.gravity
        bx0, by0, bx1, by1 = v.bbox
        x, y = V[:, 0], V[:, 1]
        if g == "bottom":
            return y + by0, x + bx0
        if g == "bottom_far":
            return y + by1, x + bx0
        if g == "left_far":
            return x + bx1, y + by0
        if g == "compact":
            if used_bbox is None:
                w = np.full(len(V), bx1 - bx0, float)
                h = np.full(len(V), by1 - by0, float)
            else:
                w = np.maximum(used_bbox[2], x + bx1) - np.minimum(used_bbox[0], x + bx0)
                h = np.maximum(used_bbox[3], y + by1) - np.minimum(used_bbox[1], y + by0)
            return w * h + (w + h) * 1e3, x + y
        if g == "reach_x":
            far = used_bbox[2] if used_bbox is not None else x + bx1
            return np.maximum(far, x + bx1), (y + by0) + 1e-6 * (x + bx0)
        if g == "reach_y":
            far = used_bbox[3] if used_bbox is not None else y + by1
            return np.maximum(far, y + by1), (x + bx0) + 1e-6 * (y + by0)
        if g == "diag":
            return (x + bx0) + (y + by0), x + bx0
        return x + bx0, y + by0

    # a part that sticks out of the plate by less than this (mm^2, in units) is inside it: rounding
    _OUTSIDE_TOL = 0.05 * clip.SCALE ** 2

    def _inside(self, box: _Box, v: _Variant, x: int, y: int) -> bool:
        """Whether the part at ``(x, y)`` lies inside the usable area of a plate of any shape.

        The feasible area has zero width slivers where a part only touches the plate's boundary with its
        reference point (entirely outside, or in a hole): their corners must not be taken."""
        pc = clip.Clipper()
        pc.AddPaths([[(px + x, py + y) for px, py in path] for path in v.paths], pyclipper.PT_SUBJECT, True)
        pc.AddPaths(box.paths, pyclipper.PT_CLIP, True)
        out = pc.Execute(pyclipper.CT_DIFFERENCE, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO)
        return sum(abs(pyclipper.Area(path)) for path in out) <= self._OUTSIDE_TOL

    # two parts overlap when more than this (mm^2, in units) is common: touching, as at the edge of a
    # no-fit polygon, is rounding
    _OVERLAP_TOL = 0.1 * clip.SCALE ** 2

    def _overlaps(self, other: tuple[int, float, int, int], c: int, ang: float, x: int, y: int) -> bool:
        """Whether the part at ``(x, y)`` overlaps a placed one ``(class, angle, x, y)``."""
        pi, pa, px, py = other
        VA, VB = self._variant(pi, pa), self._variant(c, ang)
        ax0, ay0, ax1, ay1 = VA.bbox
        bx0, by0, bx1, by1 = VB.bbox
        if px + ax1 <= x + bx0 or x + bx1 <= px + ax0 or py + ay1 <= y + by0 or y + by1 <= py + ay0:
            return False
        self.stats["overlap_tests"] += 1
        pc = clip.Clipper()
        pc.AddPaths([[(qx + px, qy + py) for qx, qy in path] for path in VA.solid], pyclipper.PT_SUBJECT, True)
        pc.AddPaths([[(qx + x, qy + y) for qx, qy in path] for path in VB.solid], pyclipper.PT_CLIP, True)
        out = pc.Execute(pyclipper.CT_INTERSECTION, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO)
        return sum(abs(pyclipper.Area(path)) for path in out) > self._OVERLAP_TOL

    def _cheap(self, a: int, aa: float, b: int, ba: float) -> bool:
        """Whether the no-fit polygon of two placed shapes is there or quick to make (few convex pieces)."""
        if (a, aa, b, ba) in self._nfp_cache:
            return True
        pa, pb = self._variant(a, aa).pieces, self._variant(b, ba).pieces
        return pa is not None and pb is not None and len(pa) * len(pb) <= 8

    def _best_at_angle(self, box: _Box, placed: list[tuple[int, float, int, int]], c: int, ang: float,
                       used_bbox, window=None):
        """The best position of a part at one angle, ``(score, angle, x, y)``, or ``None``.

        The feasible area is the plate minus the no-fit polygons of the parts placed, but only the
        ones that matter are made: the best position of the area so far is tried against all placed
        parts, and the ones it overlaps are added (their no-fit polygons) until it overlaps none. That
        position is the best of the full area too, which is a part of the first.

        ``window``: only where the part lies inside this rectangle (units)."""
        v = self._variant(c, ang)
        base = self._feasible(box, c, ang)
        if base is None:
            return None
        ifp, (ix0, iy0, ix1, iy1) = base
        if window is not None:
            b = v.bbox
            wx0, wy0, wx1, wy1 = (max(ix0, int(window[0] - b[0])), max(iy0, int(window[1] - b[1])),
                                  min(ix1, int(window[2] - b[2])), min(iy1, int(window[3] - b[3])))
            if wx1 <= wx0 or wy1 <= wy0:
                return None
            if (wx0, wy0, wx1, wy1) != (ix0, iy0, ix1, iy1):
                pc = clip.Clipper()
                pc.AddPaths(ifp, pyclipper.PT_SUBJECT, True)
                pc.AddPath([(wx0, wy0), (wx1, wy0), (wx1, wy1), (wx0, wy1)], pyclipper.PT_CLIP, True)
                ifp = pc.Execute(pyclipper.CT_INTERSECTION, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO)
                if not ifp:
                    return None
                ix0, iy0, ix1, iy1 = wx0, wy0, wx1, wy1
        # the no-fit polygons that cost nothing are in from the start, the others only when needed
        included: set[int] = {j for j, (pi, pa, _, _) in enumerate(placed) if self._cheap(pi, pa, c, ang)}
        off_plate: set[tuple[int, int]] = set()
        feas = ifp
        applied: set[int] = set()       # the no-fit polygons already taken out of ``feas``: only new ones are taken out next
        while True:
            self._check()
            fresh = included - applied
            if fresh:
                pc = clip.Clipper()
                n_added = 0
                for j in fresh:
                    pi, pa, px, py = placed[j]
                    shift = (px, py)
                    for arr, x0, y0, x1, y1 in self._nfp_np(pi, pa, c, ang):
                        if x1 + px < ix0 or x0 + px > ix1 or y1 + py < iy0 or y0 + py > iy1:
                            continue
                        pc.AddPath((arr + shift).tolist(), pyclipper.PT_CLIP, True)
                        n_added += 1
                applied |= fresh
                if n_added:
                    pc.AddPaths(feas, pyclipper.PT_SUBJECT, True)
                    feas = pc.Execute(pyclipper.CT_DIFFERENCE, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO)
            V = np.array([q for poly in feas for q in poly], dtype=np.int64).reshape(-1, 2)
            if not len(V):
                return None
            k1, k2 = self._keys(V, v, used_bbox)
            conflicts: list[int] = []
            for i in np.lexsort((k2, k1)):  # best first
                x, y = int(V[i, 0]), int(V[i, 1])
                if (x, y) in off_plate:
                    continue
                if box.rect is None and box.plate is None and not self._inside(box, v, x, y):   # (with obstacles the area is exact)
                    off_plate.add((x, y))
                    continue
                conflicts = [j for j in range(len(placed)) if j not in included
                             and self._overlaps(placed[j], c, ang, x, y)]
                if not conflicts:
                    return ((k1[i].item(), k2[i].item()), ang, x, y)
                break
            if not conflicts:
                return None  # no position is on the plate
            included.update(conflicts)

    def _try_sheet(self, box: _Box, placed: list[tuple[int, float, int, int]], si: int, used_bbox,
                   angles=None, window=None):
        """The best position of a part on a plate over its angles: ``(score, angle, x, y)`` or ``None``."""
        best = None
        c = self.cls[si]
        for ang in (self.angles[si] if angles is None else angles):
            cand = self._best_at_angle(box, placed, c, ang, used_bbox, window)
            if cand is not None and (best is None or cand[0] < best[0]):
                best = cand
        return best

    # -- main loop -----------------------------------------------------------------------
    def _plates(self) -> list[_Box]:
        """The containers in the order they are filled: leftovers (small ones first), then the plates (in the order
        ``stock_order`` says), the reserve plate last of all. ``listed`` keeps the order of the list as it is."""
        boxes = [b for b in self.boxes if b.usable]
        order = self.st.stock_order
        if order == "listed":
            return boxes

        def key(b: _Box):
            group = 0 if b.c.leftover else (2 if b.c.reserve else 1)
            if group == 1 and order == "best":
                return group, self._rank.get(b.index, b.index), b.index       # (the order found by choose_plate_order)
            return group, (-b.free if group == 1 and order == "largest" else b.free), b.index
        return sorted(boxes, key=key)

    def choose_plate_order(self, order: list[tuple[int, int]], gravity: str | None = None, limit: int = 6,
                           helpers=None, out_of_time: Callable[[], bool] | None = None) -> int:
        """``stock_order`` best: the plates (the sizes, each with its quantity) are tried in several orders with the first
        layout and the order that uses the least material is kept: the order listed, small to large, large to small, then
        every other size first, then the other ones (all of them for up to three sizes). On the ``helpers`` when there are any;
        ``out_of_time()``: no further one is started. Returns how many orders were tried."""
        sizes = [b for b in self.boxes if b.usable and not b.c.leftover and not b.c.reserve]
        if len(sizes) < 2:
            return 0
        cands: list[tuple[_Box, ...]] = []
        big = sorted(sizes, key=lambda b: (-b.free, b.index))
        plain = [tuple(sizes), tuple(sorted(sizes, key=lambda b: (b.free, b.index))), tuple(big)]
        plain += [(b, *(o for o in big if o is not b)) for b in sizes]
        limit = max(limit, min(12, len(sizes) + 2))
        same: set[tuple] = set()
        for perm in itertools.chain(plain, itertools.islice(itertools.permutations(sizes), 1000)):
            # (a size there is no end of: those after it are only reached by a part that does not fit it)
            endless = next((k for k, b in enumerate(perm) if b.c.quantity <= 0), len(perm))
            key = tuple(b.index for b in perm[:endless + 1])
            if key not in same:
                same.add(key)
                cands.append(perm)
            if len(cands) >= limit:
                break
        best = bq = None
        mixes: dict[tuple[int, ...], float] = {}
        ranks = [{b.index: k for k, b in enumerate(perm)} for perm in cands]
        if helpers is not None:
            done = zip(ranks, helpers.map(P._run_ranked, [(list(order), gravity, rank) for rank in ranks], self._check))
        else:
            done = ((rank, None) for rank in ranks)
        for rank, r in done:
            self._rank = rank
            if r is None:
                if best is not None and out_of_time is not None and out_of_time():
                    break
                r = self.run_order(list(order), None, self.cancel, gravity=gravity)
            q = self.quality(r)
            if not r.unplaced:
                mixes[tuple(sorted(r.stock))] = sum(self.boxes[i].material for i in r.stock if not self.boxes[i].c.leftover)
            if best is None or q < bq:
                best, bq, ranking = r, q, dict(self._rank)
        self._rank = ranking
        self.mixes = mixes
        return len(cands)

    def run_order(self, order: list[tuple[int, int]], progress: Callable | None = None,
                  cancel: Callable[[], bool] | None = None, squeeze: bool = False,
                  gravity: str | None = None, plates: Sequence[int] | None = None) -> NestResult:
        """Place the items in this order; ``squeeze``: parts that do not fit are tilted a little or come
        closer to the plate's edge (the NestSettings.squeeze_* limits) before the next plate is started.
        ``plates``: on just these plates (container indices, one entry per plate), in this order."""
        res = NestResult()
        res.recipe = tuple(plates) if plates is not None else None
        self.cancel = cancel
        self.gravity = gravity or self.st.gravity
        remaining = [it for it in order if self.angles[it[0]]]
        res.unplaced = [it for it in order if not self.angles[it[0]]]
        total = len(order)
        once = plates is not None
        pool = self._plates() if not once else [self.boxes[i] for i in plates]     # the plates that may still take something, in the order they are filled
        made: dict[int, int] = {}              # plates started of every container
        while remaining and pool and res.sheets < self.st.max_sheets:
            if not once:
                pool = [b for b in pool if b.c.quantity <= 0 or made.get(b.index, 0) < b.c.quantity]   # (used up: done with)
            if not pool:
                break
            box = pool[0]
            n = self._fill(box, remaining, res, progress, total, squeeze)
            if n == 0 or once:
                pool.pop(0)    # nothing fits on a plate like this: the next ones would not do better
            if n == 0:
                continue
            res.stock.append(box.index)
            res.units.append(made.get(box.index, 0))
            made[box.index] = made.get(box.index, 0) + 1
            res.sheets += 1
        res.unplaced += remaining
        for i in range(res.sheets):
            a = sum(self.areas[p.shape] for p in res.placements if p.sheet == i)
            free = self.boxes[res.stock[i]].free
            res.utilization.append(a / free if free > 0 else 0.0)
        return res

    def _squeeze_levels(self, si: int) -> list[tuple[float, float]]:
        """``(tilt, relief)`` to try for a part that does not fit, from the least to the most: tilting by
        one step, two steps, ..., then coming closer to the edge in four steps, then both."""
        st = self.st
        tilts = []
        if st.squeeze_angle > 0 and self.shapes[si].tilt and st.squeeze_step > 0:
            k = 1
            while k * st.squeeze_step <= st.squeeze_angle + 1e-9:
                tilts.append(k * st.squeeze_step)
                k += 1
        reliefs = [st.squeeze_margin * f for f in (0.25, 0.5, 0.75, 1.0)] if st.squeeze_margin > 0 else []
        levels = [(t, 0.0) for t in tilts] + [(0.0, r) for r in reliefs]
        if tilts and reliefs:
            levels += [(t, reliefs[-1]) for t in tilts]
        return levels

    def _squeeze(self, box: _Box, placed, si: int, used_bbox):
        """The gentlest way to squeeze a part onto the plate: ``(candidate, tilt, relief)`` or ``None``."""
        base = list(self.angles[si])
        for tilt, relief in self._squeeze_levels(si):
            if self.squeeze_until is not None and time.perf_counter() > self.squeeze_until:
                return None   # (out of its time: every tilt is new no-fit polygons, minutes with many parts)
            b = self._relieved(box, relief) if relief > 0 else box
            if b.relief == 0 and relief > 0:
                continue  # no border gap to take from
            angles = base if tilt == 0 else sorted({round(a + sg * tilt, 6) for a in base for sg in (1, -1)})
            c = self._try_sheet(b, placed, si, used_bbox, angles)
            if c is not None:
                dev = min((((c[1] - a + 180.0) % 360.0) - 180.0 for a in base), key=abs)
                return c, round(dev, 6), b.relief
        return None

    def _fill_strips(self, box: _Box, remaining: list[tuple[int, int]], res: NestResult, progress,
                     total: int) -> int:
        """Rows (or columns): place the parts in strips along X (or Y) from the corner ``settings.corner``, in the order
        they come, and return how many were placed.

        A strip is as thick as the first part put in it (so the biggest first makes tidy strips); a part goes in the first
        strip it fits in, at the angle that wastes the least of the strip's thickness; the last strip may grow while the
        plate has room.  The outline of the part, grown by half the spacing, is what is lined up: the bounding boxes
        touch, so the parts keep the spacing.  A plate that is not a rectangle (or has parts fixed on it) is
        asked whether each place is on it, and the part slides along its strip to one that is."""
        S = clip.SCALE
        st = self.st
        along_x = st.arrange == "rows"
        right, top = st.corner in ("br", "tr"), st.corner in ("tl", "tr")
        ux0, uy0, ux1, uy1 = box.rect if box.rect is not None else box.bbox
        # along: the direction of a strip, across: the direction the strips are stacked in; each from its start edge
        a0, a1, a_rev = (ux0, ux1, right) if along_x else (uy0, uy1, top)
        c0, c1, c_rev = (uy0, uy1, top) if along_x else (ux0, ux1, right)
        reach, depth = a1 - a0, c1 - c0
        strips: list[list[int]] = []       # [offset across (from the start edge), thickness, used along]
        items: list[tuple] = []
        left: list[tuple[int, int]] = []
        used_bbox = None
        free = box.free
        sheet = res.sheets
        dead: set[tuple] = set()
        for item in remaining:
            self._check()
            si, ci = item
            key = self.skey[si]
            if self.areas[si] > free + 1e-6 or key in dead:
                left.append(item)
                continue
            if progress:
                progress(total - len(remaining) + len(items), total)
            c = self.cls[si]
            opts = []                       # (angle, length along, thickness across)
            for ang in self.angles[si]:
                bx0, by0, bx1, by1 = self._variant(c, ang).bbox
                opts.append((ang, (bx1 - bx0) if along_x else (by1 - by0), (by1 - by0) if along_x else (bx1 - bx0)))
            best = None                     # (strip index, waste, length) -> (strip, angle, length, thickness)
            last = len(strips) - 1
            for k, sp in enumerate(strips):
                for ang, ln, th in opts:
                    if sp[2] + ln > reach:
                        continue
                    if th > sp[1] and not (k == last and sp[0] + th <= depth):
                        continue            # (only the last strip may grow)
                    cand = ((k, max(0, th - sp[1]), sp[1] - th if th <= sp[1] else 0, ln), k, ang, ln, th)
                    if best is None or cand[0] < best[0]:
                        best = cand
                if best is not None:
                    break                   # the first strip it fits in
            if best is None:                # a new strip: the thinnest way up
                at = (strips[-1][0] + strips[-1][1]) if strips else 0
                fits = [(th, ln, ang) for ang, ln, th in opts if ln <= reach and at + th <= depth]
                if fits:
                    th, ln, ang = min(fits)
                    strips.append([at, th, 0])
                    best = ((len(strips) - 1, 0, 0, ln), len(strips) - 1, ang, ln, th)
            placed_at = None
            if best is not None:
                _, k, ang, ln, th = best
                sp = strips[k]
                v = self._variant(c, ang)
                bx0, by0, bx1, by1 = v.bbox
                step = max(S, ln // 20)
                used = sp[2]
                while used + ln <= reach:
                    lo_a = (a1 - used - ln) if a_rev else (a0 + used)
                    pt = th                  # the part's own thickness: flush with the strip's start edge
                    lo_c = (c1 - sp[0] - pt) if c_rev else (c0 + sp[0])
                    x = (lo_a - bx0, lo_c - by0) if along_x else (lo_c - bx0, lo_a - by0)
                    if box.rect is not None or self._inside(box, v, x[0], x[1]):
                        placed_at = (ang, x[0], x[1], used, ln, th)
                        break
                    used += step            # (not on the plate here: along the strip to the next place)
                if placed_at is not None:
                    sp[1] = max(sp[1], th)
                    sp[2] = placed_at[3] + ln
            if placed_at is None:
                dead.add(key)
                left.append(item)
                continue
            ang, x, y = placed_at[0], placed_at[1], placed_at[2]
            items.append((si, ci, c, ang, x, y))
            free -= self.areas[si]
            bx0, by0, bx1, by1 = self._variant(c, ang).bbox
            nb = (x + bx0, y + by0, x + bx1, y + by1)
            used_bbox = nb if used_bbox is None else (min(used_bbox[0], nb[0]), min(used_bbox[1], nb[1]),
                                                      max(used_bbox[2], nb[2]), max(used_bbox[3], nb[3]))
            res.placements.append(self._placement(si, ci, sheet, ang, x, y))
        remaining[:] = left
        if items:
            res.used.append(tuple(v / S for v in used_bbox))
            res.layout.append(items)
        return len(items)

    def _fill(self, box: _Box, remaining: list[tuple[int, int]], res: NestResult, progress,
              total: int, squeeze: bool = False) -> int:
        """Place as many of ``remaining`` (largest first) on a new plate of ``box`` as fit; their count."""
        if self.st.arrange != "free":
            return self._fill_strips(box, remaining, res, progress, total)
        placed: list[tuple[int, float, int, int]] = []
        items: list[tuple] = []   # (shape, copy, class, angle, x, y) of what is placed
        used_bbox = None
        free = box.free
        sheet = res.sheets
        left = []
        dead: set[tuple] = set()  # shapes that do not fit any more: placing more parts only takes room away
        tight: set[tuple] = set()  # ... not without squeezing
        for k, item in enumerate(remaining):
            self._check()
            si, ci = item
            key = self.skey[si]
            if self.areas[si] > free + 1e-6 or key in dead:
                left.append(item)
                continue
            if progress:
                progress(total - len(remaining) + len(placed), total)
            squeezed = None
            b = None if key in tight else self._try_sheet(box, placed, si, used_bbox)
            if b is None:
                tight.add(key)
                if squeeze:
                    sq = self._squeeze(box, placed, si, used_bbox)
                    if sq is not None:
                        b, tilt, relief = sq
                        squeezed = Squeeze(si, ci, sheet, tilt, relief)
                if b is None:
                    dead.add(key)
                    left.append(item)
                    continue
            _, ang, x, y = b
            if squeezed is not None:
                res.squeezed.append(squeezed)
            c = self.cls[si]
            placed.append((c, ang, x, y))
            items.append((si, ci, c, ang, x, y))
            free -= self.areas[si]
            bx0, by0, bx1, by1 = self._variant(c, ang).bbox
            nb = (x + bx0, y + by0, x + bx1, y + by1)
            used_bbox = nb if used_bbox is None else (min(used_bbox[0], nb[0]), min(used_bbox[1], nb[1]),
                                                      max(used_bbox[2], nb[2]), max(used_bbox[3], nb[3]))
            res.placements.append(self._placement(si, ci, sheet, ang, x, y))
        remaining[:] = left
        if placed:
            res.used.append(tuple(v / clip.SCALE for v in used_bbox))
            res.layout.append(items)
        return len(placed)

    def _placement(self, si: int, ci: int, sheet: int, ang: float, x: int, y: int) -> Placement:
        """The placement of part ``si`` at ``(x, y)`` (units) turned by ``ang``: the outline was turned about the
        corner of its bounding box, the part about its origin."""
        mx, my = self.offset[si]
        ca, sa = math.cos(math.radians(ang)), math.sin(math.radians(ang))
        return Placement(si, ci, sheet, ang, x / clip.SCALE - (mx * ca - my * sa),
                         y / clip.SCALE - (mx * sa + my * ca))

    def default_order(self) -> list[tuple[int, int]]:
        return self.order_by("area")

    def order_by(self, how: str) -> list[tuple[int, int]]:
        """Every copy of every shape, in the order they are placed: biggest first by ``how`` (area, longest
        side, height, width, bounding box perimeter). Copies of a shape stay together."""
        S = clip.SCALE

        def size(i: int) -> tuple[float, float]:
            if self.cls[i] < 0 or not self.angles[i]:
                return 0.0, 0.0
            x0, y0, x1, y1 = self._variant(self.cls[i], self.angles[i][0]).bbox
            return (x1 - x0) / S, (y1 - y0) / S

        def key(i: int) -> tuple:
            w, h = size(i)
            major = {"area": 0.0, "side": max(w, h), "height": h, "width": w, "perimeter": w + h}[how]
            return (-round(major, 3), -self.gross[i], i)

        items = [(i, c) for i, sh in enumerate(self.shapes) for c in range(max(0, sh.quantity))]
        items.sort(key=lambda t: (key(t[0]), t[1]))
        return items

    def candidates(self, count: int) -> list[tuple[list[tuple[int, int]], str]]:
        """Up to ``count`` layouts to try, ``(order, gravity)``, the plainest first: the biggest parts first
        in the gravity chosen, then in the other gravities, then other ways to rank the parts."""
        g0 = self.st.gravity
        if self.st.arrange != "free":      # strips: the orders of the parts are what can differ (the thickest first)
            hows = ("height", "area", "width", "side", "perimeter") if self.st.arrange == "rows" \
                else ("width", "area", "height", "side", "perimeter")
            out, seen = [], set()
            for how in hows:
                order = self.order_by(how)
                if tuple(order) not in seen and len(out) < max(1, count):
                    seen.add(tuple(order))
                    out.append((order, g0))
            return out
        gravs = [g0] if self.st.gravity_only else \
            [g0] + [g for g in ("reach_x", "left", "reach_y", "bottom", "compact") if g != g0]
        far = FAR.get(g0)
        if far is None:
            plan = [("area", g) for g in gravs] + [("side", g) for g in gravs] + [
                ("height", gravs[0]), ("width", gravs[0]), ("perimeter", gravs[0])] + (
                [] if len(gravs) < 2 else [("height", gravs[1]), ("width", gravs[1]), ("perimeter", gravs[1])])
        else:   # by the far edge first when a direction was chosen (on letters the better one), then by the near edge
            first = (far, g0) if self.st.gravity_only else (g0, far)
            plan = [("area", first[0]), ("area", first[1])] + [(how, g) for how in ("side", "height", "width", "perimeter")
                                                                for g in (far, g0)] + [(how, g) for g in gravs[1:]
                                                                                       for how in ("area", "side")]
        out, seen = [], set()
        for how, g in plan:
            if len(out) >= max(1, count):
                break
            order = self.order_by(how)
            sig = (tuple(order), g)
            if sig not in seen:
                seen.add(sig)
                out.append((order, g))
        return out

    def growth_axis(self) -> int | None:
        """The axis the layout grows along when one direction was chosen (``gravity_only``): 1 (Y) when the parts
        fill the width first (``bottom``, ``reach_y``: the leftover is a strip across the top), 0 (X) when they fill
        the height first (``left``, ``reach_x``: the leftover is on the right); ``None``: any direction."""
        if not self.st.gravity_only or self.st.arrange != "free":
            return None
        return {"bottom": 1, "reach_y": 1, "left": 0, "reach_x": 0}.get(self.st.gravity)

    def _extent_cost(self, x0: float, y0: float, x1: float, y1: float) -> tuple[float, float]:
        """How much of the plate a layout takes (smaller is better): along the direction chosen its length there,
        then its area; with no direction its area, then its reach."""
        area = (x1 - x0) * (y1 - y0)
        axis = self.growth_axis()
        if axis == 1:
            return round(y1, 1), round(area, 1)
        if axis == 0:
            return round(x1, 1), round(area, 1)
        return round(area, 1), round(x1 + y1, 1)

    def quality(self, r: NestResult) -> tuple:
        """What is better: everything placed, then fewer (cheaper) plates, then the least of the last plate used:
        with a direction chosen the shortest layout along it (the biggest leftover strip), else the least area
        (the rectangle round the parts on it), then the shorter reach."""
        cost = sum(self.boxes[i].material for i in r.stock if not self.boxes[i].c.leftover)
        ext = self._extent_cost(*r.used[-1]) if r.used else (0.0, 0.0)
        return (len(r.unplaced), cost, r.sheets, -sum(r.utilization[:-1]) if r.sheets > 1 else 0.0) + ext

    # -- polishing ----------------------------------------------------------------------
    def _bbox_of(self, items: list[tuple]):
        bb = None
        for _, _, c, ang, x, y in items:
            b0 = self._variant(c, ang).bbox
            nb = (x + b0[0], y + b0[1], x + b0[2], y + b0[3])
            bb = nb if bb is None else (min(bb[0], nb[0]), min(bb[1], nb[1]), max(bb[2], nb[2]), max(bb[3], nb[3]))
        return bb

    def polish(self, res: NestResult, trials: int, rng: random.Random, deadline: float | None = None,
               patience: int | None = None) -> int:
        """Ruin and recreate on the last plate: a few parts are taken out (the ones that set its extent, or a part and its
        neighbours) and put back where they fit best now, the others staying where they are. A change is kept when the
        layout gets shorter along the direction chosen (its area without one), or as short and its parts lower down:
        parts sink step by step into the gaps, which makes room that a later step uses to get shorter.

        ``trials`` changes are tried at least; with a ``deadline`` the search goes on until then, or until ``patience``
        changes in a row brought nothing. Returns the number of changes that were kept."""
        if not res.layout or not res.used:
            return 0
        k = len(res.layout) - 1
        box = self.boxes[res.stock[k]]
        items = list(res.layout[k])
        if len(items) < 2:
            return 0
        axis = self.growth_axis()
        if patience is None:
            patience = max(150, 8 * len(items))

        def centre(it):
            b = self._variant(it[2], it[3]).bbox
            return it[4] + (b[0] + b[2]) / 2, it[5] + (b[1] + b[3]) / 2

        def potential(its) -> float:
            """How high (far right, far from the corner) the parts are, by their area: less is better."""
            tot = 0.0
            for it in its:
                cx, cy = centre(it)
                tot += self.areas[it[0]] * (cy if axis == 1 else cx if axis == 0 else cx + cy)
            return tot

        def cost(its):
            return self._extent_cost(*self._bbox_of(its)), potential(its)

        def better(new, cur) -> bool:
            (n0, n1), np_ = new
            (c0, c1), cp = cur
            if n0 < c0 * (1 - 1e-9) - 1e-6:
                return True
            if n0 > c0 + 1e-6:
                return False
            if n1 < c1 * (1 - 1e-9) - 1:
                return True
            return n1 <= c1 + 1 and np_ < cp * (1 - 1e-6)

        gravities = {1: ("bottom", "bottom_far"), 0: ("left", "left_far")}.get(axis, ("compact",))
        cur = cost(items)
        saved, kept, fails, t = self.gravity, 0, 0, 0
        try:
            while t < trials or (deadline is not None and fails < patience):
                t += 1
                self._check()
                if (deadline is not None and time.perf_counter() > deadline) or (self.enough is not None and self.enough()):
                    break
                n = len(items)
                bb = self._bbox_of(items)
                tol = 1e-6 * self.st.sheet_width * clip.SCALE
                if rng.random() < 0.4:        # the parts that set the extent
                    edge = [i for i, (_, _, c, ang, x, y) in enumerate(items)
                            if (lambda b: x + b[2] >= bb[2] - tol or y + b[3] >= bb[3] - tol)(self._variant(c, ang).bbox)]
                    pool = edge or list(range(n))
                    out = set(rng.sample(pool, min(rng.choice([1, 1, 2, 3]), len(pool))))
                else:                         # a part and the ones next to it
                    cx, cy = centre(items[rng.randrange(n)])
                    near = sorted(range(n), key=lambda i: math.hypot(centre(items[i])[0] - cx, centre(items[i])[1] - cy))
                    out = set(near[:rng.choice([1, 2, 2, 3, 4])])
                rest = [it for i, it in enumerate(items) if i not in out]
                taken = [items[i] for i in out]
                if rng.random() < 0.7:
                    taken.sort(key=lambda it: -self.areas[it[0]])
                else:
                    rng.shuffle(taken)
                self.gravity = rng.choice(gravities)
                new_rest = list(rest)
                ok = True
                for si, ci, c, ang, x, y in taken:
                    placed = [(c2, a2, x2, y2) for _, _, c2, a2, x2, y2 in new_rest]
                    cand = self._try_sheet(box, placed, si, self._bbox_of(new_rest))
                    if cand is None:
                        ok = False
                        break
                    _, a, px, py = cand
                    new_rest.append((si, ci, self.cls[si], a, px, py))
                if ok:
                    new = cost(new_rest)
                    if better(new, cur):
                        items, cur, kept, fails = new_rest, new, kept + 1, 0
                        continue
                fails += 1
        finally:
            self.gravity = saved
        if kept:
            res.layout[k] = items
            res.used[k] = tuple(v / clip.SCALE for v in self._bbox_of(items))
            res.placements = [p for p in res.placements if p.sheet != k] + [
                self._placement(si, ci, k, ang, x, y) for si, ci, _, ang, x, y in items]
        return kept



    def search(self, best: NestResult, order, grav, gravs, rng: random.Random, deadline: float | None,
               tries: int, share: int = 1):
        """The best layout polished, then (until ``deadline``) its order shaken up more and more (a few parts swapped,
        then more), laid out and polished again; kept when it is better (iterated local search). Stops at the time
        limit, or when nothing better came for long. ``(best, order, gravity)``; ``best`` is changed in place.

        ``share``: this is one of that many searches at once (on the helpers): the patience (how long nothing better may
        come) is shared out among them, so that together they try as much as one search would, that many times sooner."""
        self.polish(best, 12 * tries, rng, deadline)
        shake = stale = 0
        patience = max(8, -(-max(30, 3 * len(order)) // max(1, share)))
        while deadline is not None and len(order) > 2 and time.perf_counter() < deadline - 0.05 \
                and stale < patience:                       # (nothing better for long: it is as good as it gets)
            self._check()
            shake += 1
            stale += 1
            cand = list(order)
            for _ in range(1 + (shake % max(2, len(cand) // 3))):
                i = rng.randrange(len(cand))
                j = rng.randrange(len(cand)) if rng.random() < 0.3 else min(len(cand) - 1, i + rng.randint(1, 4))
                cand[i], cand[j] = cand[j], cand[i]
            if self.enough is not None and self.enough():
                break
            g = grav if rng.random() < 0.6 else rng.choice(gravs)
            r = self.run_order(cand, None, self.cancel, gravity=g, plates=best.recipe)
            if self.quality(r)[:3] > self.quality(best)[:3]:
                continue
            self.polish(r, 20, rng, deadline, patience=max(40, 2 * len(cand)))
            if self.quality(r) < self.quality(best):
                best, order, grav, stale = r, cand, g, 0
        return best, order, grav


def alt_order(best, order):
    """(the order of the free-form layout stays the one the squeeze below starts from)"""
    return order


POINT_STEPS = (300, 200, 150, 100, 80, 60, 40)   # point budgets tried, finest first, when the time limit is short for the job
PASS_COST = 0.6e-8     # seconds of a first pass, per (parts^2 x mean outline points^3): measured on letters
PASS_SHARE = 0.75      # the first pass may take this share of the time limit


def point_budget(shapes: Sequence[NestShape], settings: NestSettings) -> int:
    """The outline point budget to nest with: ``max_points``, or less when with that the first pass alone would take
    more than :data:`PASS_SHARE` of the time limit (hundreds of curved parts). The work grows with the number of parts
    squared and the outline points cubed; the points are counted on a sample of the parts."""
    mp = settings.max_points
    n = sum(max(0, sh.quantity) for sh in shapes)
    if settings.time_limit <= 0 or n <= 40 or settings.arrange != "free":
        return mp
    tol = min(settings.tolerance, max(0.05, settings.spacing * 0.025))
    step = max(1, len(shapes) // 30)
    sample = [sh for sh in list(shapes)[::step] if sh.polys][:30]
    if not sample:
        return mp
    budgets = [mp] + [b for b in POINT_STEPS if 0 < b < (mp if mp > 0 else 10 ** 9)]
    for b in budgets:
        pts = sum(sum(len(p) for p in _outline([q for q, _ in clip.polytree(sh.polys, "nonzero")] or sh.polys,
                                                settings.spacing / 2.0, tol, b)) for sh in sample) / len(sample)
        if PASS_COST * n * n * pts ** 3 <= PASS_SHARE * settings.time_limit:
            return b
    return budgets[-1]


def _originals_first(res: NestResult) -> None:
    """Of a part some copies of which found no place, the ones that did are the first (0, 1, ...): the copy 0 is the vector
    that is drawn, and it is not to be the one that is left out while a copy of it is placed. (Copies are all alike.)"""
    short = {si for si, _ in res.unplaced}
    if not short.intersection(p.shape for p in res.placements):
        return
    number: dict[tuple[int, int], tuple[int, int]] = {}
    for si in short:
        have = sorted(p.copy for p in res.placements if p.shape == si) + sorted(c for s, c in res.unplaced if s == si)
        number.update({(si, c): (si, k) for k, c in enumerate(have)})
    res.placements = [replace(p, copy=number.get((p.shape, p.copy), (0, p.copy))[1]) for p in res.placements]
    res.squeezed = [replace(s, copy=number.get((s.shape, s.copy), (0, s.copy))[1]) for s in res.squeezed]
    res.unplaced = [number[it] for it in res.unplaced]


def nest(shapes: Sequence[NestShape], settings: NestSettings, progress: Callable | None = None,
         cancel: Callable[[], bool] | None = None, enough: Callable[[], bool] | None = None) -> NestResult:
    """:func:`_nest`, the helper processes it starts always ended. ``enough()``: the search ends when it says yes, with the
    best layout so far."""
    opened: list = []
    try:
        res = _nest(shapes, settings, progress, cancel, opened, enough)
        for r in (res, res.suggestion):
            if r is not None:
                _originals_first(r)
        return res
    finally:
        for h in opened:
            h.close()


def _nest(shapes: Sequence[NestShape], settings: NestSettings, progress: Callable | None,
          cancel: Callable[[], bool] | None, opened: list, enough: Callable[[], bool] | None = None) -> NestResult:
    """Nest the shapes; ``cancel()`` is asked all the time and ``NestCancelled`` raised when it says yes.

    ``settings.iterations`` layouts are made and the one that uses the least material is kept: first the
    biggest parts first in the three gravities and a few other orders of the parts, then random changes
    of the best order; with more than one attempt the best layout is then polished (see
    :meth:`Nester.polish`). One attempt is the plain layout (biggest first, the gravity chosen).

    ``progress(done, total)`` counts the parts placed over all attempts."""
    started = time.perf_counter()
    budget = point_budget(shapes, settings)
    if budget != settings.max_points:          # (hundreds of curved parts and a short time limit: a little coarser)
        settings = replace(settings, max_points=budget)
    squeezing = (settings.squeeze_angle > 0 or settings.squeeze_margin > 0) and settings.arrange == "free"
    tries = max(1, settings.iterations)
    attempts = tries + (1 if squeezing else 0)
    count = sum(max(0, sh.quantity) for sh in shapes)
    total = max(1, attempts * count)
    extra = [0.0]                              # (seconds the tightening has past the limit: for the progress)
    shown = [0, 0.0, 0]                        # (what was said last, when, and the parts placed it came from)

    def report(k: int) -> None:
        """Progress never goes back, and with a time limit it also follows the clock: the first layout, which works out
        the no-fit polygons of every pair of parts, takes most of the time (it stood at 0 % for half a minute)."""
        if progress is None:
            return
        shown[2] = k = max(k, shown[2])
        if settings.time_limit > 0:
            # (the layouts are improved until the time is up: the clock moves it on, the parts placed half of what is left)
            tf = min(0.99, (time.perf_counter() - started) / (settings.time_limit + extra[0]))
            k = int(total * min(0.99, tf + (1.0 - tf) * 0.5 * k / total))
        k = min(total, max(k, shown[0]))
        shown[0], shown[1] = k, time.perf_counter()
        progress(k, total)

    def checking() -> bool:
        """``cancel`` as the nester asks it, all the time: the clock moves the progress on in the meantime."""
        if settings.time_limit > 0 and progress is not None and time.perf_counter() - shown[1] > 0.2:
            report(shown[2])
        return bool(cancel()) if cancel is not None else False

    gpu_note = None
    n = Nester(shapes, replace(settings, rotations=[a for a in settings.rotations if a % 5.0 == 0.0] or settings.rotations)
               if settings.gpu else settings, every_angle=settings.gpu)
    n.cancel, n.enough = checking, enough
    if settings.gpu:
        got, why = _on_gpu(n, settings, checking, report, count, attempts)
        if got is not None:
            best, order, grav = got
            if not best.unplaced and best.sheets <= 1 and len(shapes) <= 1:
                return best
            from . import rects
            if rects.boxable(n):
                plan0 = n.candidates(1)
                alt = rects.pack_rects(n, plan0[0][0] if plan0 else n.default_order(), tries,
                                       rects.time_for(n, settings.time_limit), settings.seed, checking)
                if alt is not None and n.quality(alt) < n.quality(best):
                    alt.notes = list(best.notes)
                    best = alt
            return best
        gpu_note = why
        n = Nester(shapes, settings)           # (the usual way: the fine angles are for the tightening)
        n.cancel, n.enough = checking, enough
    tightening = settings.arrange == "free" and (settings.flush or any(n.fine)) and count > 0
    if tightening and settings.time_limit > 0:
        extra[0] = max(0.0, T.OWN_TIME - settings.time_limit)
    workers = nest_processes()
    first_took = 0.0
    # (many curved parts: their no-fit polygons on every processor at once; most of the first layout, as progress). When
    # that is worth it, the helpers started for it stay for the layouts after it (they get the nester with them all).
    helpers = None
    if workers >= 2 and n.precompute_worth() is not None:
        try:
            helpers = P.Helpers(workers, settings.priority)
            opened.append(helpers)
        except Exception:  # noqa: BLE001  (no helper processes here: one processor, the same layouts)
            helpers = None
    n.precompute(workers, progress=lambda d, t: report(int(0.9 * count * d / max(1, t))),
                 pool=helpers.pool if helpers is not None else None)
    if helpers is not None:
        helpers.publish(n)
    plan = n.candidates(tries)

    def share(i: int):
        """Progress of attempt ``i`` as part of all of them."""
        return None if progress is None else (lambda k, t: report(i * count + k))

    rng = random.Random(settings.seed)
    best = order = grav = plain = None
    t0 = started                               # (the time limit counts from the start: the work before the layouts is in it)

    def out_of_time() -> bool:
        return (settings.time_limit > 0 and time.perf_counter() - t0 > settings.time_limit) or (enough is not None and enough())
    if settings.stock_order == "best" and plan:
        if n.choose_plate_order(*plan[0], helpers=helpers, out_of_time=out_of_time) and helpers is not None:
            helpers.publish(n)                 # (they go on in the order that was found)

    def swapped(order_):
        """A few swaps in the best order so far (the random variations after the plain orders)."""
        cand = list(order_)
        for _ in range(max(1, len(cand) // 4)):
            a = rng.randrange(len(cand))
            j = min(len(cand) - 1, a + rng.randint(1, 3))
            cand[a], cand[j] = cand[j], cand[a]
        return cand

    i = 0
    while i < tries:
        n._check()
        if best is not None and (out_of_time() or (tightening and settings.time_limit > 0
                                                   and time.perf_counter() - t0 > 0.2 * settings.time_limit)):
            break   # the layouts so far are what the time allowed
        if helpers is None and best is not None and i == 1 and P.worth_it(first_took, tries - 1, workers):
            try:
                helpers = P.Helpers(workers, settings.priority)
                opened.append(helpers)
                helpers.publish(n)
            except Exception:  # noqa: BLE001  (no helper processes here: one processor, the same layouts)
                helpers = None
        if helpers is None:
            if i < len(plan):
                cand, g = plan[i]
            else:
                if len(order) < 2:
                    break   # one part (or none) cannot be ordered any other way
                cand, g = swapped(order), grav
            began = time.perf_counter()
            r = n.run_order(cand, share(i), checking, gravity=g)
            if i == 0:
                first_took = time.perf_counter() - began
                plain = r, cand
            if best is None or n.quality(r) < n.quality(best):
                best, order, grav = r, cand, g
            i += 1
            continue
        # a round on the helpers: the plain orders left (they do not depend on one another), else as many random
        # variations of the best order as there are helpers; compared in the order one processor would make them
        if i < len(plan):
            batch = plan[i:min(tries, len(plan), i + helpers.workers)]   # (a round each: the clock is looked at)
        else:
            if best is None or len(order) < 2:
                break
            batch = [(swapped(order), grav) for _ in range(min(helpers.workers, tries - i))]
        base = i
        outs = helpers.map(P._run, batch, n._check, lambda k: report((base + k + 1) * count))
        if base == 0:
            plain = outs[0], batch[0][0]
        for (cand, g), r in zip(batch, outs):
            if best is None or n.quality(r) < n.quality(best):
                best, order, grav = r, cand, g
        i += len(batch)
    if tries > 1 and settings.arrange == "free" and best is not None and not (enough is not None and enough()) and (best.sheets > 1 or n.mixes or best.unplaced):
        # fewer plates, or a cheaper mix of the sizes: worth more than a shorter layout on the last one. It has a time of its
        # own when the first layouts used the limit up (it stops by itself when nothing promising is left)
        from . import mix
        best.mixes = dict(n.mixes)
        until = None if settings.time_limit <= 0 else \
            max(t0 + (0.4 if tightening else 0.7) * settings.time_limit, time.perf_counter() + min(mix.OWN_TIME, 5.0 * settings.time_limit))
        run = None
        if helpers is None and P.worth_it(first_took, 3, workers):
            try:
                helpers = P.Helpers(workers, settings.priority)
                opened.append(helpers)
                helpers.publish(n)
            except Exception:  # noqa: BLE001  (no helper processes here: one processor, the same layouts)
                helpers = None
        if helpers is not None:
            def run(jobs, pool=helpers):
                return pool.map(P._run, jobs, n._check)
        best, order, grav = mix.improve(n, best, order, grav, list(dict.fromkeys(g for _, g in plan))[:2] or [grav], rng, until,
                                        min(tries * mix.BATCH, 400), run, first=plain)
    mixes = dict(best.mixes) if best is not None else {}
    gravs = sorted({g for _, g in plan}) or [grav]

    def tightened(best_, seconds: float | None, tilt: float = 0.0, relief: float = 0.0, plain_first: bool = False):
        """The layout tightened with the fine angles, on every processor (a round at a time: each goes on from the best)."""
        nonlocal helpers, order, grav
        end = None if seconds is None else time.perf_counter() + seconds
        if helpers is None and workers >= 2 and end is not None and count > 2:
            try:
                helpers = P.Helpers(workers, settings.priority)
                opened.append(helpers)
                helpers.publish(n)
            except Exception:  # noqa: BLE001  (no helper processes here: one processor)
                helpers = None
        o_, g_ = order, grav
        if helpers is None or end is None:
            return T.search(n, best_, o_, g_, gravs, rng, end, tries, False, tilt, relief)
        if plain_first:
            # the plain angles first: their no-fit polygons are all there, so they try ten times as many layouts in a second
            left = min(0.35 * (end - time.perf_counter()), 4 * T.round_time(count))
            jobs = [(best_, o_, g_, gravs, rng.randrange(1 << 30), left, tries, helpers.workers) for _ in range(helpers.workers)]
            if helpers.workers > 1:                 # (one goes on packing the boxes round the parts)
                jobs[-1] = (None, plan[0][0] if plan else o_, g_, None, settings.seed, left, tries)
            for o in helpers.map(P._search, jobs, n._check, enough=enough):
                if o is None:
                    continue
                if n.quality(o[0]) < n.quality(best_):
                    best_, o_, g_ = o
        # (a round long enough for a few whole layouts on every processor)
        rounds = max(1, int((end - time.perf_counter()) / T.round_time(count)))
        dull = 0
        for k in range(rounds):
            left = (end - time.perf_counter()) / (rounds - k)
            if left <= 0.3 or (enough is not None and enough()):
                break
            outs_ = helpers.map(P._tight, [(best_, o_, g_, gravs, rng.randrange(1 << 30), left, tries,
                                            w > 0 and (k < rounds - 1 or w % 2 == 1), tilt, relief) for w in range(helpers.workers)],
                                n._check, enough=enough)
            before = n.quality(best_)
            for o in outs_:
                if n.quality(o[0]) < n.quality(best_):
                    best_, o_, g_ = o
            dull = 0 if n.quality(best_) < before else dull + 1
            if dull >= T.DULL:                          # (nothing better comes: the rest of the time is not waited for)
                break
        return best_, o_, g_

    if tightening and best is not None and (best.unplaced or best.sheets > 1 or count > 1):
        # (parts that are nearly rectangles lie better by their boxes: that layout is tightened then)
        from . import rects
        if rects.boxable(n):
            alt = rects.pack_rects(n, plan[0][0] if plan else n.default_order(), tries,
                                   3.0 if settings.time_limit <= 0 else min(8.0, max(2.0, 0.12 * settings.time_limit)),
                                   settings.seed, checking)
            if alt is not None and n.quality(alt) < n.quality(best):
                alt.layout = T.layout_of(n, alt)
                best = alt
    if tightening and best is not None and best.layout and not (enough is not None and enough()):
        best, order, grav = tightened(best, None if settings.time_limit <= 0 else
                                      max(T.OWN_TIME, t0 + settings.time_limit - time.perf_counter()), plain_first=True)
    elif tries > 1 and settings.arrange == "free" and not out_of_time():     # (strips are tidy: nothing to polish)
        deadline = None if settings.time_limit <= 0 else t0 + settings.time_limit
        if helpers is not None:
            # one search per helper, the first with the random numbers one processor would use; the best wins (the
            # first when they are as good: what one processor finds)
            left = None if deadline is None else max(0.0, deadline - time.perf_counter())
            seeds = [rng.getstate()] + [settings.seed * 1_000_003 + k for k in range(1, helpers.workers)]
            outs = helpers.map(P._search, [(best, order, grav, gravs, sd, left, tries, helpers.workers) for sd in seeds], n._check)
            pick = outs[0]
            for o in outs[1:]:
                if n.quality(o[0]) < n.quality(pick[0]):
                    pick = o
            best, order, grav = pick
        else:
            best, order, grav = n.search(best, order, grav, gravs, rng, deadline, tries)
    if settings.arrange == "free" and not squeezing and not tightening and (best.unplaced or best.sheets > 1 or len(shapes) > 1):
        # rectangles on rectangular plates: a rectangle packer, taken when it does better than the free-form layout;
        # also parts that are nearly rectangles (with tabs, notches, rounded corners), packed by the boxes round them: rows of
        # such parts, as ArtCAM lays them out, often take a plate less than parts fitted one by one
        from . import rects
        if rects.boxable(n):
            alt = rects.pack_rects(n, plan[0][0] if plan else n.default_order(), tries,
                                   rects.time_for(n, settings.time_limit), settings.seed, checking)
            if alt is not None and n.quality(alt) < n.quality(best):
                best, order = alt, alt_order(best, order)
    if squeezing and (best.unplaced or best.sheets > 1):
        # squeezing parts in may place what did not fit or save a plate: offered as a suggestion
        # (it has a time of its own, a quarter of the limit at least 10 s: past the limit it would go on for an hour)
        n.squeeze_until = None if settings.time_limit <= 0 else time.perf_counter() + max(10.0, 0.25 * settings.time_limit)
        try:
            r = n.run_order(order, share(attempts - 1), checking, squeeze=True, gravity=grav)
        finally:
            n.squeeze_until = None
        if r.squeezed and n.quality(r)[:3] < n.quality(best)[:3]:
            best.suggestion = r
    if squeezing and best.layout and count > 1 and not (enough is not None and enough()):
        # the layout itself tighter: parts tilted or nearer the edge, also when everything is on one plate
        base = best.suggestion or best
        r, _, _ = tightened(base, None if settings.time_limit <= 0 else max(10.0, 0.25 * settings.time_limit),
                            settings.squeeze_angle, settings.squeeze_margin)
        q, was = n.quality(r), n.quality(best)
        if r.squeezed and (q[:3] < was[:3] or (q[:3] == was[:3] and q[4] < was[4] * 0.995 - 0.5)) and q < n.quality(base):
            best.suggestion = r
    best.mixes = {**mixes, **best.mixes}
    if best.suggestion is not None:
        best.suggestion.mixes = dict(best.mixes)
    if gpu_note:
        best.notes.append(gpu_note)
    return best


# the GPU's backend: "cupy", or "numpy" (the same code on the processor: the tests)
GPU_BACKEND = "cupy"


def _on_gpu(n: Nester, settings: NestSettings, checking, report, count: int, attempts: int):
    """The layouts on the graphics card: ``((best, order, gravity), None)``, or ``(None, why)`` when they are not made
    there (no card, not what the card does, a failure): the usual way then, and ``why`` is said."""
    from . import gpu as G
    why = G.available() if GPU_BACKEND == "cupy" else None
    if why is None:
        why = G.supported(n)
    if why is not None:
        return None, f"not on the graphics card: {why}"
    total = max(1, attempts * count)
    try:
        got = G.nest_on_gpu(n, settings, n._check, lambda k, t: report(int(total * k / max(1, t))),
                            G.backend(GPU_BACKEND))
    except NestCancelled:
        raise
    except Exception as e:  # noqa: BLE001  (out of memory on the card, a driver error ...: the usual way)
        return None, f"the graphics card failed ({type(e).__name__}: {e}); nested the usual way"
    if got is None:
        return None, "no layout from the graphics card passed the exact check; nested the usual way"
    best, order, grav, _ = got
    return (best, order, grav), None
