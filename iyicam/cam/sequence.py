"""Cut order: which vector is machined when.

Every strategy obeys the rule that keeps material supported: whatever lies
inside a closed cut is machined before that cut (holes before their outline, a
part nested in a hole before the hole). Between parts the chosen strategy
decides: shortest travel, rows / columns / diagonals from a corner, zig-zag
sweeps, smallest parts first, ...

Orders are lists of item keys (``"<vector id>:<contour index>"``) so they
survive geometry edits such as a moved start point. A frozen (manual) order is
kept as it is: new items are appended and only the support rules may move an
item.

Cut areas of neighbouring parts can also enclose scrap together (a small part
nested between bigger ones): :func:`island_constraints` removes every cut area
from the sheet at once, finds the material islands that would end up loose and
requires whatever lies in such an island to be cut before its surroundings are
complete. :func:`verify_support` replays an order cut by cut and reports any
cut made in material that is no longer connected to the sheet frame.
"""
from __future__ import annotations

import math
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field

import numpy as np

from ..core import clip
from ..core.geom import BBox, Contour, Pt, dist, point_in_polygon, polygon_area
from .pathutil import PathWalker
from .startpoints import DEFAULT_HOLD, EDGE_HOLD, _span_distance, closing_zone, corners, sample

STRATEGIES: list[tuple[str, str]] = [
    ("auto", "Auto: columns from the bottom left (diagonal columns for round parts in staggered rows), another one only where it holds the parts better"),
    ("smart", "Smart: shortest route (optimised)"),
    ("nearest", "Shortest travel (nearest next)"),
    ("follow", "Follow on: the next start point nearest the end of the last cut"),
    ("rows_bl", "Rows: bottom left → top right"),
    ("rows_br", "Rows: bottom right → top left"),
    ("rows_tl", "Rows: top left → bottom right"),
    ("rows_tr", "Rows: top right → bottom left"),
    ("zigzag_up", "Bottom → top (zig-zag rows)"),
    ("zigzag_down", "Top → bottom (zig-zag rows)"),
    ("zigzag_right", "Left → right (zig-zag columns)"),
    ("zigzag_left", "Right → left (zig-zag columns)"),
    ("cols_bl", "Columns: bottom left → top right"),
    ("cols_br", "Columns: bottom right → top left"),
    ("cols_tl", "Columns: top left → bottom right"),
    ("cols_tr", "Columns: top right → bottom left"),
    ("diag_bl", "Diagonal: bottom left → top right"),
    ("diag_br", "Diagonal: bottom right → top left"),
    ("diag_tl", "Diagonal: top left → bottom right"),
    ("diag_tr", "Diagonal: top right → bottom left"),
    ("small_first", "Smallest parts first"),
    ("centre_out", "From the sheet centre outwards"),
    ("edges_in", "From the sheet edges inwards"),
]

COMMON_STRATEGIES = ("cols_bl", "rows_bl", "smart", "nearest")      # what people use: first in every list

#: the strategies in groups (the lists show them under these headings, the groups in this order)
STRATEGY_GROUPS: list[tuple[str, tuple[str, ...]]] = [
    ("Automatic", ("auto",)),
    ("Columns", ("cols_bl", "cols_br", "cols_tl", "cols_tr")),
    ("Rows", ("rows_bl", "rows_br", "rows_tl", "rows_tr")),
    ("Route (shortest travel)", ("smart", "nearest", "follow")),
    ("Zig-zag", ("zigzag_up", "zigzag_down", "zigzag_right", "zigzag_left")),
    ("Diagonal", ("diag_bl", "diag_br", "diag_tl", "diag_tr")),
    ("Other", ("small_first", "centre_out", "edges_in")),
]
ROUTE_STRATEGIES = ("nearest", "smart", "follow")   # no sweep: the next cut is the one nearest the tool
AUTO_CANDIDATES = ("cols_bl", "diag_bl", "rows_bl", "smart")   # what "auto" tries, in this order: the first that keeps every part held


def strategy_group(key: str) -> str:
    for g, keys in STRATEGY_GROUPS:
        if key in keys:
            return g
    return "Other"


def strategy_list() -> list[tuple[str, str]]:
    """:data:`STRATEGIES` group by group (:data:`STRATEGY_GROUPS`; what is in no group comes last)."""
    by = dict(STRATEGIES)
    keys = [k for _, ks in STRATEGY_GROUPS for k in ks if k in by]
    return [(k, by[k]) for k in keys] + [(k, v) for k, v in STRATEGIES if k not in keys]


def grouped_strategies() -> list[tuple[str, str, str]]:
    """``(key, label, group)`` of every strategy, in the order of :func:`strategy_list`."""
    return [(k, v, strategy_group(k)) for k, v in strategy_list()]


GROUPINGS: list[tuple[str, str]] = [
    ("depth", "Inner pieces of all parts first, then the outlines"),
    ("part", "Part by part (its inner pieces, then its outline)"),
]

DIRECTIONS: list[tuple[str, str]] = [
    ("toolpath", "As the toolpath says"),
    ("climb", "Climb milling"),
    ("conventional", "Conventional milling"),
    ("cw", "Outlines clockwise"),
    ("ccw", "Outlines counter-clockwise"),
    ("mirror", "Mirrored with the sweep (clockwise for bottom left → top right)"),
]

DEFAULTS: dict = {
    "auto_order": True,        # re-order with the strategy on every calculation
    "strategy": "auto",       # see STRATEGIES; "auto" picks one of AUTO_CANDIDATES for the vectors
    "big_last": True,          # a big part after the smaller parts beside it and between its arms (big_last_constraints)
    "grouping": "depth",
    "band": 0.0,               # row / column width for the row strategies (0 = automatic)
    "order": [],               # the current (or frozen) order of item keys
    "smart_starts": False,     # move the vectors' start points to the best places
    "start_margin": 1.0,       # keep the plunge this far from machined areas
    "corner_distance": 0.0,    # keep the start this far from corners (0 = automatic)
    "direction": "toolpath",   # cutting direction of part outlines, see DIRECTIONS
    "directions": {},          # the same per strategy: {strategy: direction}, over "direction"
}

_CORNERS = {"bl": (1.0, 1.0), "br": (-1.0, 1.0), "tl": (1.0, -1.0), "tr": (-1.0, -1.0)}
_ZIGZAG = {"zigzag_up": ("rows", 1.0, 1.0), "zigzag_down": ("rows", 1.0, -1.0),
           "zigzag_right": ("cols", 1.0, 1.0), "zigzag_left": ("cols", -1.0, 1.0)}


_ZIGZAG_HOLD = {"zigzag_up": (0.0, 1.0), "zigzag_down": (0.0, -1.0), "zigzag_right": (1.0, 0.0),
                "zigzag_left": (-1.0, 0.0)}


def hold_direction(strategy: str, centre: Pt = (0.0, 0.0), sheet: BBox | None = None) -> Pt | None:
    """Where the sheet is held most firmly while a part at ``centre`` is cut: towards the
    material the sweep has not reached yet (right and top for bottom left -> top right)."""
    if strategy in _ZIGZAG_HOLD:
        return _ZIGZAG_HOLD[strategy]
    if strategy.split("_")[-1] in _CORNERS and strategy.split("_")[0] in ("rows", "cols", "diag"):
        sx, sy = _CORNERS[strategy.split("_")[-1]]
        return (sx * math.sqrt(0.5), sy * math.sqrt(0.5))
    if strategy in ("centre_out", "edges_in") and sheet is not None and not sheet.empty:
        dx, dy = centre[0] - sheet.center[0], centre[1] - sheet.center[1]
        n = math.hypot(dx, dy)
        if n > 1e-6:
            k = 1.0 if strategy == "centre_out" else -1.0
            return (k * dx / n, k * dy / n)
    return None


def mirrored_clockwise(strategy: str) -> bool | None:
    """Outline direction of 'mirrored with the sweep': clockwise for bottom left -> top right and
    every sweep that is a turn of it, counter-clockwise for its mirror images."""
    h = hold_direction(strategy)
    if h is None or strategy in ("centre_out", "edges_in"):
        return None
    if h[0] == 0.0 or h[1] == 0.0:  # zig-zag sweeps: up and right as bottom left -> top right
        return h[0] + h[1] > 0
    return h[0] * h[1] > 0


def direction_for(cfg: dict) -> str:
    """The cutting direction chosen for the strategy in use (see DIRECTIONS)."""
    s = settings(cfg)
    return (s.get("directions") or {}).get(s["strategy"], s["direction"])


def milling(cfg: dict, side: str, climb: bool) -> tuple[bool, bool | None]:
    """``(climb, clockwise)`` for a profile cut on ``side`` whose own setting is ``climb``.

    Climb milling runs clockwise around the outside of a part and counter-clockwise
    inside it. ``clockwise`` is only set for cuts on the line, which have no side
    to mill on: their closed vectors are then turned that way.
    """
    d = direction_for(cfg)
    if d in ("climb", "conventional"):
        return (d == "climb", None)
    cw = {"cw": True, "ccw": False}.get(d)
    if d == "mirror":
        cw = mirrored_clockwise(settings(cfg)["strategy"])
    if cw is None:
        return (climb, None)
    if side == "outside":
        return (cw, None)
    if side == "inside":
        return (not cw, None)
    return (climb, cw)


def settings(d: dict | None) -> dict:
    """Sequencing settings with defaults filled in."""
    out = dict(DEFAULTS)
    out.update(d or {})
    out["order"] = list(out.get("order") or [])
    out["directions"] = dict(out.get("directions") or {})
    return out


@dataclass(eq=False)
class SeqItem:
    """Something cut in one go: a vector contour, or a machined loop standing for it."""

    key: str
    contour: Contour             # decides containment, position and size
    frees: bool = True           # a closed cut through the material sets its inside free
    kerf: list | None = None     # machined area polygons, for the geometric support check
    solid: list | None = None    # part material this cut leaves (outline minus holes), if known
    parent: str | None = None    # innermost closed item around this one
    depth: int = 0
    loop: Contour | None = None  # the loop the tool walks, in cutting direction (where the cut closes is judged on it)
    radius: float = 0.0          # tool radius of that loop
    fixed: Pt | None = None      # where its cut closes when that is set by hand and kept
    bbox: BBox = field(init=False)
    poly: list = field(init=False)
    area: float = field(init=False)

    def __post_init__(self) -> None:
        self.bbox = self.contour.bbox()
        self.poly = self.contour.flatten(0.05) if self.contour.closed else []
        self.area = abs(polygon_area(self.poly)) if self.poly else 0.0

    @property
    def closed(self) -> bool:
        return self.contour.closed

    @property
    def center(self) -> Pt:
        return self.bbox.center

    def start_entry(self, pos: Pt) -> tuple[Pt, Pt]:
        """Entered at its own start point (the vector is not turned round): where, and where the tool is after."""
        c = self.contour
        return (c.start, c.start) if c.closed else (c.start, c.end)

    def entry(self, pos: Pt) -> tuple[Pt, Pt]:
        """Where the item is entered from ``pos`` and where the tool is when it is done."""
        c = self.contour
        if c.closed:
            q = c.nearest(pos)[2]
            return q, q
        if dist(pos, c.end) < dist(pos, c.start):
            return c.end, c.start
        return c.start, c.end


# ---------------------------------------------------------------------------
# containment
# ---------------------------------------------------------------------------

def containment(items: list[SeqItem]) -> None:
    """Set ``parent`` (innermost closed item around each item) and ``depth``."""
    closed = sorted((it for it in items if it.closed and it.area > 0), key=lambda it: it.area)
    if closed:
        cb = np.array([[o.bbox.xmin, o.bbox.ymin, o.bbox.xmax, o.bbox.ymax] for o in closed])
        ca = np.array([o.area for o in closed])
    for it in items:
        it.parent, it.depth = None, 0
        if not closed:
            continue
        b = it.bbox
        fits = ((cb[:, 0] <= b.xmin) & (cb[:, 1] <= b.ymin) & (cb[:, 2] >= b.xmax) & (cb[:, 3] >= b.ymax)
                & ((ca > it.area) if it.closed else True))
        cand = np.flatnonzero(fits)
        if not len(cand):
            continue
        c = it.contour
        L = c.length()
        probes = [c.point_at_length(L * f) for f in ((0.0, 1 / 3, 2 / 3) if c.closed else (0.0, 0.5, 1.0))]
        for i in cand:  # smallest first: the first one found is the innermost
            o = closed[i]
            if o is not it and sum(point_in_polygon(p, o.poly) for p in probes) >= 2:
                it.parent = o.key
                break
    by_key = {it.key: it for it in items}
    for it in items:
        d, p, seen = 0, it.parent, set()
        while p is not None and p not in seen:
            seen.add(p)
            d += 1
            p = by_key[p].parent if p in by_key else None
        it.depth = d


# ---------------------------------------------------------------------------
# strategies
# ---------------------------------------------------------------------------

def _plan(strategy: str) -> tuple[str, float, float, bool]:
    """``(pattern, x sign, y sign, zig-zag)`` of a sweep strategy."""
    if strategy in _ZIGZAG:
        pat, sx, sy = _ZIGZAG[strategy]
        return pat, sx, sy, True
    pat, corner = strategy.split("_")
    sx, sy = _CORNERS[corner]
    return pat, sx, sy, False


def _nearest(items: list[SeqItem], pos: Pt, wait: dict[str, set[str]] | None = None, own_start: bool = False
             ) -> list[SeqItem]:
    """Greedy nearest next item (exact distances, pruned with bounding boxes). ``own_start``: every item is entered
    at its own start point (the ``follow`` strategy: where the last cut ended, the nearest start point is next).

    ``wait[key]`` are items that have to be cut before ``key``; an item waits for them as long as another
    item can be taken (when everything left waits, the nearest goes: a ring of waiting items is broken)."""
    n = len(items)
    if n <= 1:
        return list(items)
    bb = np.array([[it.bbox.xmin, it.bbox.ymin, it.bbox.xmax, it.bbox.ymax] for it in items])
    alive = np.ones(n, bool)
    index = {it.key: i for i, it in enumerate(items)}
    need = np.zeros(n, int)                       # how many of the items it waits for are still to be cut
    after: dict[int, list[int]] = defaultdict(list)
    for k, owners in (wait or {}).items():
        if k in index:
            for o in owners:
                if o in index and o != k:
                    need[index[k]] += 1
                    after[index[o]].append(index[k])
    out = []
    for _ in range(n):
        x, y = pos
        lb = np.hypot(np.maximum(0.0, np.maximum(bb[:, 0] - x, x - bb[:, 2])),
                      np.maximum(0.0, np.maximum(bb[:, 1] - y, y - bb[:, 3])))
        usable = alive & (need == 0)
        if not usable.any():
            usable = alive
        lb[~usable] = np.inf
        best, best_d, best_exit = -1, math.inf, pos
        for i in np.argsort(lb, kind="stable"):
            if lb[i] > best_d or not usable[i]:
                break
            q, e = items[i].start_entry(pos) if own_start else items[i].entry(pos)
            d = dist(pos, q)
            if d < best_d - 1e-9:
                best, best_d, best_exit = int(i), d, e
        alive[best] = False
        for j in after.get(best, ()):
            need[j] -= 1
        out.append(items[best])
        pos = best_exit
    return out


def route_length(items: list[SeqItem], pos: Pt) -> float:
    """How far the tool travels between the cuts when ``items`` are cut in this order, starting from ``pos``
    (every item is entered where it is nearest to the tool, as the cut does)."""
    total = 0.0
    for it in items:
        q, out = it.entry(pos)
        total += dist(pos, q)
        pos = out
    return total


SMART_LIMIT = 400     # more items than this: the smart strategy stays with the nearest-next order (it is O(n^2))


def _two_opt(pts: np.ndarray, start: np.ndarray, passes: int = 60, before: list[tuple[int, int]] | None = None
             ) -> list[int]:
    """A short path through ``pts`` from ``start`` (2-opt: reverse stretches of the path while that shortens it).
    ``before`` are pairs ``(a, b)`` of points ``a`` has to be visited before ``b``: no stretch that holds both is reversed."""
    n = len(pts)
    P = np.vstack([start[None, :], pts])
    D = np.hypot(P[:, None, 0] - P[None, :, 0], P[:, None, 1] - P[None, :, 1])
    tour = list(range(n + 1))                 # (0 is the start: it stays first)
    pa = np.array([a + 1 for a, _ in before or ()], int)
    pb = np.array([b + 1 for _, b in before or ()], int)
    at = np.arange(n + 1)                    # where every point stands in the tour
    for _ in range(passes):
        improved = False
        for i in range(1, n):
            a = tour[i - 1]
            ti = tour[i]
            js = np.arange(i + 1, n + 1)
            tj = np.array([tour[j] for j in js])
            nxt = np.array([tour[j + 1] if j + 1 <= n else -1 for j in js])
            old = D[a, ti] + np.where(nxt >= 0, D[tj, np.maximum(nxt, 0)], 0.0)
            new = D[a, tj] + np.where(nxt >= 0, D[ti, np.maximum(nxt, 0)], 0.0)
            gain = old - new
            for k in np.argsort(-gain)[:8 if len(pa) else 1]:
                if gain[k] <= 1e-9:
                    break
                j = int(js[k])
                if len(pa) and np.any((at[pa] >= i) & (at[pa] <= j) & (at[pb] >= i) & (at[pb] <= j)):
                    continue
                tour[i:j + 1] = tour[i:j + 1][::-1]
                at[tour[i:j + 1]] = np.arange(i, j + 1)
                improved = True
                break
        if not improved:
            break
    return [k - 1 for k in tour[1:]]


def _smart(items: list[SeqItem], pos: Pt, wait: dict[str, set[str]] | None = None) -> list[SeqItem]:
    """Nearest-next, then the route shortened by 2-opt; never longer than nearest-next."""
    greedy = _nearest(items, pos, wait)
    if len(greedy) < 4 or len(greedy) > SMART_LIMIT:
        return greedy
    pts = np.array([it.center for it in greedy], float)
    where = {it.key: i for i, it in enumerate(greedy)}
    before = [(where[a], where[b]) for b, owners in (wait or {}).items() for a in owners
              if a in where and b in where and where[a] < where[b]]
    better = [greedy[i] for i in _two_opt(pts, np.asarray(pos, float), before=before)]
    return better if route_length(better, pos) < route_length(greedy, pos) - 1e-9 else greedy


def _rows(ys: np.ndarray, sizes: list[float], band: float) -> np.ndarray:
    """Row number (0, 1, 2, ... without gaps) of every item along ``ys`` (the edge where the sweep reaches it; ``sizes``:
    how far it reaches on from there).

    With a ``band`` the rows are bands of that height. Otherwise a row is no wider than the typical size of the items (their
    median) from its first item, and a new row also starts where an item lies beyond everything of the row so far (a clear
    gap: nested parts make their own rows). So a row is never a sliver: the rule before (a new row more than half the smaller of two neighbours
    further on) made a row of almost every part where small and big parts lie together, and the sweep ran up and down
    the sheet for each of them.
    """
    n = len(ys)
    if n == 0:
        return np.zeros(0, int)
    if band > 0:                                   # (a band given: bands of exactly that width, as the person asked)
        raw = np.floor((ys - ys.min()) / band + 1e-9)
        return np.searchsorted(np.unique(raw), raw)
    sz = np.asarray(sizes, float)
    width = max(1.0, float(np.median(sz)))
    order = np.argsort(ys, kind="stable")
    row = np.empty(n, int)
    r = 0
    start = reach = None
    for i in order:
        y = float(ys[i])
        if start is not None and (y - start >= width - 1e-9 or y > reach + 1e-6):
            r += 1
            start = reach = None
        if start is None:
            start, reach = y, y + float(sz[i])
        else:
            reach = max(reach, y + float(sz[i]))
        row[i] = r
    return row


def rank(items: list[SeqItem], strategy: str, pos: Pt, band: float = 0.0,
         sheet: BBox | None = None, wait: dict[str, set[str]] | None = None) -> list[SeqItem]:
    """Order ``items`` (which do not contain each other) by ``strategy``. ``wait``: see :func:`_nearest`
    (the route strategies take it into account)."""
    items = list(items)
    if len(items) > 1 and strategy == "smart":
        return _smart(items, pos, wait)
    if len(items) > 1 and strategy == "follow":
        return _nearest(items, pos, wait, own_start=True)
    if len(items) <= 1 or strategy == "nearest":
        return _nearest(items, pos, wait)
    cx = np.array([it.center[0] for it in items])
    cy = np.array([it.center[1] for it in items])
    idx = list(range(len(items)))
    if strategy == "small_first":
        idx.sort(key=lambda i: (round(items[i].area, 6), cy[i], cx[i]))
    elif strategy in ("centre_out", "edges_in"):
        if sheet is None or sheet.empty:
            sheet = BBox.of_points([it.center for it in items])
        mx, my = sheet.center
        d = np.hypot(cx - mx, cy - my)
        sign = 1.0 if strategy == "centre_out" else -1.0
        idx.sort(key=lambda i: (sign * round(d[i], 6), cy[i], cx[i]))
    else:
        pat, sx, sy, zig = _plan(strategy)
        # a part is where the sweep first reaches it: its corner on the side the sweep starts from (parts that
        # stand on a common line are in one row however tall they are)
        ex = np.array([it.bbox.xmin if sx > 0 else it.bbox.xmax for it in items])
        ey = np.array([it.bbox.ymin if sy > 0 else it.bbox.ymax for it in items])
        xs, ys = sx * ex, sy * ey
        if pat == "diag":
            idx = _diagonal(items, sx, sy)
        else:
            across = [it.bbox.height if pat == "rows" else it.bbox.width for it in items]    # (along the rows' axis)
            along = [it.bbox.width if pat == "rows" else it.bbox.height for it in items]     # (along a row)
            if pat == "cols":
                xs, ys = ys, xs  # columns are rows of the transposed layout
            row = _rows(ys, across, band)
            idx.sort(key=lambda i: (row[i], -xs[i] if zig and row[i] % 2 else xs[i], ys[i]))
            idx = _side_by_side_first(idx, row, xs, ys, across, along)
    return [items[i] for i in idx]


LINK_REACH = 1.3       # parts one after the other in a diagonal column: their centres no further apart than this many times
                        # the sum of their half sizes (neighbours of a nesting; the next but one is further)


def _diagonal(items: list[SeqItem], sx: float, sy: float) -> list[int]:
    """The order of a diagonal sweep (seen from the corner it starts at: bottom left): diagonal columns, each from its
    bottom right end to its top left one, the next column starting next to where the last one started (along the bottom,
    then up the right side), so the sheet up and right of every cut is still there.

    A column is a chain of neighbours, each one up and to the left of the one before: the slanted columns of round or
    square parts nested in staggered rows (circles in a hexagonal layout lean 30° from the upright, squares 45°). Sorting
    by x + y (the way it was) mixed two such columns for every step of a staggered row."""
    n = len(items)
    c = np.array([[sx * it.center[0], sy * it.center[1]] for it in items], float)
    half = np.array([0.5 * max(it.bbox.width, it.bbox.height) for it in items], float)
    nxt = np.full(n, -1)
    prev = np.full(n, -1)
    links = []
    for lo in range(0, n, 512):
        d = c[None, :, :] - c[lo:lo + 512, None, :]            # (from each of these to every part)
        dist = np.hypot(d[..., 0], d[..., 1])
        reach = LINK_REACH * (half[lo:lo + 512, None] + half[None, :])
        up_left = (d[..., 1] >= 0.3 * dist) & (-d[..., 0] >= 0.15 * dist) & (dist <= reach) & (dist > 1e-9)
        for a, b in zip(*np.nonzero(up_left)):
            links.append((float(dist[a, b] / max(1e-9, half[lo + a] + half[b])), lo + int(a), int(b)))
    for _, a, b in sorted(links):                             # (the nearest first: each part has one before and one after)
        if nxt[a] < 0 and prev[b] < 0:
            nxt[a], prev[b] = b, a
    out: list[int] = []
    starts = [i for i in range(n) if prev[i] < 0]
    starts.sort(key=lambda i: (round(float(c[i, 0] + c[i, 1]), 6), -float(c[i, 0])))
    seen = set()
    for s in starts:
        i = s
        while i >= 0 and i not in seen:
            seen.add(i)
            out.append(int(i))
            i = int(nxt[i])
    return out if len(out) == n else sorted(range(n), key=lambda i: (round(float(c[i, 0] + c[i, 1]), 6), -float(c[i, 0])))


def staggered(items: list[SeqItem], least: int = 8) -> bool:
    """Whether the parts are mostly round or square-ish ones nested in staggered rows (a hexagonal layout of circles):
    the neighbour right above most of them stands half a part to the side. Columns from the bottom left then zig-zag from
    one row to the next; the diagonal columns (:func:`_diagonal`) follow the rows' slant."""
    parts = [it for it in items if it.closed and it.depth % 2 == 0 and it.poly]
    compact = [it for it in parts if it.area >= COMPACT * max(1e-9, it.bbox.width * it.bbox.height)
               and max(it.bbox.width, it.bbox.height) <= 1.3 * min(it.bbox.width, it.bbox.height)]   # (not bars)
    if len(compact) < least or len(compact) < 0.7 * len(parts):
        return False
    c = np.array([it.center for it in compact], float)
    half = np.array([0.5 * max(it.bbox.width, it.bbox.height) for it in compact], float)
    aside = upright = 0
    for i in range(len(compact)):
        d = c - c[i]
        dist = np.hypot(d[:, 0], d[:, 1])
        up = np.flatnonzero((d[:, 1] >= 0.3 * dist) & (dist > 1e-9) & (dist <= LINK_REACH * (half + half[i])))
        if not len(up):
            continue
        j = up[np.argmin(dist[up])]
        if abs(d[j, 0]) >= 0.25 * dist[j]:
            aside += 1
        else:
            upright += 1
    return aside >= least and aside >= 0.6 * (aside + upright)


def _side_by_side_first(idx: list[int], row: np.ndarray, xs: np.ndarray, ys: np.ndarray, across, along,
                        step: float = 1.0, facing: float = 4.0) -> list[int]:
    """In a row (a column, for the column strategies) a part that stands wholly before another one across the rows and
    beside it (they face each other) is cut first: two parts side by side in one column go left one first, then up, the
    way a person reads the column (``audit``'s column rule). The order is changed as little as can be."""
    import heapq
    pos = {i: k for k, i in enumerate(idx)}
    after: dict[int, list[int]] = defaultdict(list)
    need = dict.fromkeys(idx, 0)
    by_row: dict[int, list[int]] = defaultdict(list)
    for i in idx:
        by_row[int(row[i])].append(i)
    for members in by_row.values():
        if len(members) < 2:
            continue
        for a in members:
            for b in members:
                if a == b or ys[a] + across[a] > ys[b] + step:
                    continue                                     # (a not wholly before b across the rows)
                lo, hi = max(xs[a], xs[b]), min(xs[a] + along[a], xs[b] + along[b])
                if hi - lo > facing and pos[b] < pos[a]:
                    after[a].append(b)
                    need[b] += 1
    if not after:
        return idx
    ready = [(pos[i], i) for i in idx if need[i] == 0]
    heapq.heapify(ready)
    out = []
    while ready:
        _, i = heapq.heappop(ready)
        out.append(i)
        for b in after[i]:
            need[b] -= 1
            if need[b] == 0:
                heapq.heappush(ready, (pos[b], b))
    return out if len(out) == len(idx) else idx


def order_items(items: list[SeqItem], strategy: str = "nearest", grouping: str = "depth",
                pos: Pt = (0.0, 0.0), band: float = 0.0, sheet: BBox | None = None,
                wait: dict[str, set[str]] | None = None) -> list[str]:
    """Keys in cutting order; ``containment`` must have been run on the full item set."""
    present = {it.key for it in items}
    out: list[str] = []

    def exit_of(it: SeqItem, p: Pt) -> Pt:
        return (it.start_entry(p) if strategy == "follow" else it.entry(p))[1]

    if grouping == "part":
        kids: dict[str | None, list[SeqItem]] = defaultdict(list)
        for it in items:
            kids[it.parent if it.parent in present else None].append(it)

        def emit(group: list[SeqItem], p: Pt) -> Pt:
            for it in rank(group, strategy, p, band, sheet, wait):
                p = emit(kids.get(it.key, []), p)
                out.append(it.key)
                p = exit_of(it, p)
            return p

        emit(kids[None], pos)
        return out
    for d in sorted({it.depth for it in items}, reverse=True):
        for it in rank([it for it in items if it.depth == d], strategy, pos, band, sheet, wait):
            out.append(it.key)
            pos = exit_of(it, pos)
    return out


def repair(order: list[str], items: dict[str, SeqItem]) -> tuple[list[str], bool]:
    """Move inner items in front of the closed items around them; otherwise keep the order."""
    kids: dict[str, list[str]] = defaultdict(list)
    for k in order:
        p = items[k].parent
        if p is not None and p in items:
            kids[p].append(k)
    out: list[str] = []
    placed: set[str] = set()

    def place(k: str) -> None:
        if k in placed:
            return
        placed.add(k)
        for c in kids.get(k, []):
            place(c)
        out.append(k)

    for k in order:
        place(k)
    return out, out != order


def together(order: list[str], items: dict[str, SeqItem]) -> list[str]:
    """``order`` with what lies inside a part right before its outline (part by part): nothing else comes between them."""
    kids: dict[str, list[str]] = defaultdict(list)
    roots = []
    present = set(order)
    for k in order:
        p = items[k].parent
        (kids[p] if p in present else roots).append(k)
    out: list[str] = []

    def emit(k: str) -> None:
        for c in kids.get(k, ()):
            emit(c)
        out.append(k)

    for k in roots:
        emit(k)
    return out if len(out) == len(order) else list(order)


def unheld_cuts(order: list[str], items: dict[str, SeqItem], sheet: BBox | None = None,
                big: list[tuple[str, str]] = ()) -> tuple[int, int]:
    """``(cuts that run in loose scrap, parts cut after a neighbour on their hold side)`` for an order; ``big``: the pairs
    that are so on purpose (a big part last)."""
    loose = 0
    if len(order) <= SMART_LIMIT:                       # (a replay of thousands is too slow)
        loose = int(Replayer(items, sheet).first_loose([k for k in order if k in items]) is not None)
    return loose, len(order_faults(order, items, False, big))


def order_faults(order: list[str], items: dict[str, SeqItem], columns: bool = True,
                 big: list[tuple[str, str]] = ()) -> list[tuple[str, str, str]]:
    """``audit.violations`` of the parts an order cuts free. Parts are compared with those that lie in the same piece of
    material (a part in a hole is cut before the part round it, whatever stands beside that), grooves and open cuts
    set nothing free, and the pairs ``big`` (a big part last) are so on purpose."""
    from .audit import violations
    moved = {k for pair in big for k in pair}
    level: dict[str | None, dict[str, BBox]] = defaultdict(dict)
    for k in order:
        it = items[k]
        if it.depth % 2 == 0 and it.closed and it.frees:
            level[it.parent][k] = it.bbox
    pos = {k: i for i, k in enumerate(order)}
    out = []
    for boxes in level.values():
        found = violations([k for k in order if k in boxes], boxes, columns)
        seen = {(a, b) for a, b, _ in found}
        found += [(a, b, "support") for a, b in centre_holds([items[k] for k in boxes])       # (a cut before b: too early)
                  if pos[a] < pos[b] and (a, b) not in seen]
        out += [v for v in found if v[0] not in moved and v[1] not in moved]
    return out


COMPACT = 0.7          # a part fills this much of its box at least (a circle 0.79, a hexagon 0.75): round or square-ish
HOLD_SIDE = 0.2        # a neighbour is on the hold side when the line between the centres leans that way this much (cosine)


def centre_holds(parts: list[SeqItem], reach: float | None = None, hold: Pt = (math.sqrt(0.5), math.sqrt(0.5))
                 ) -> list[tuple[str, str]]:
    """``(a, b)``: ``a`` is to be cut after ``b``, because it stands on the side where the sheet holds ``b`` (up and right):
    for round and square-ish parts, whose boxes overlap when they are nested in staggered rows, so that the boxes say
    nothing (``audit.hold_pairs`` sees two parts side by side only when their boxes stand clear of each other). The
    neighbours within ``reach`` mm whose centre lies on the hold side of ``b``'s."""
    pts = [it for it in parts if it.poly and it.area >= COMPACT * max(1e-9, it.bbox.width * it.bbox.height)]
    if len(pts) < 2:
        return []
    reach = HOLD_REACH if reach is None else reach
    c = np.array([it.center for it in pts], float)
    half = np.array([0.5 * min(it.bbox.width, it.bbox.height) for it in pts], float)
    out = []
    H = np.asarray(hold, float)
    for i, b in enumerate(pts):
        d = c - c[i]
        dist = np.hypot(d[:, 0], d[:, 1])
        near = np.flatnonzero((dist > 1e-9) & (dist - half - half[i] <= reach) & ((d @ H) >= HOLD_SIDE * dist))
        for j in near:
            a = pts[j]
            if not (a.bbox.xmin >= b.bbox.xmax - 1.0 or a.bbox.ymin >= b.bbox.ymax - 1.0
                    or a.bbox.xmax > b.bbox.xmin and a.bbox.ymax > b.bbox.ymin):
                continue
            if _min_dist(_samples(a.poly, 120), _samples(b.poly, 120)) <= reach:
                out.append((a.key, b.key))
    return out


def descendants(key: str, items: dict[str, SeqItem]) -> set[str]:
    out = set()
    for k, it in items.items():
        p, seen = it.parent, set()
        while p is not None and p not in seen:
            if p == key:
                out.add(k)
                break
            seen.add(p)
            p = items[p].parent if p in items else None
    return out


def sequence(items: list[SeqItem], cfg: dict, pos: Pt = (0.0, 0.0),
             sheet: BBox | None = None, zones: bool = False, info: dict | None = None) -> tuple[list[str], list[str]]:
    """The cutting order of ``items`` for the settings ``cfg`` and notes for the user.

    Automatic: the strategy decides. Frozen: the stored order is kept, new items
    follow it in strategy order. Either way inner items come first and, when cut
    areas touch, the geometric support check has the last word.

    An automatic order keeps every cut **supported**, whatever the settings: a part is cut before the neighbours that
    stand on the side where the sheet holds it (:func:`hold_blockers`) and never in scrap that the cuts before it have
    set loose (:func:`mend_loose`); only the strategies with a purpose of their own (smallest first, from the centre, ...)
    are left as they are. With ``zones`` (the start points are placed by the program) the order is also made to
    respect the closing zones: a cut is made before the neighbours that lie next to the place where it
    closes, so that it closes held by sheet that is still there (:func:`apply_zones`).
    """
    s = settings(cfg)
    by_key = {it.key: it for it in items}
    if s["strategy"] == "auto":
        # columns from the bottom left, unless a cut of them is not held (it runs in loose scrap, or a neighbour on its hold
        # side is cut before it) and another candidate does better: holding the material counts, not the travel
        cands = AUTO_CANDIDATES if len(items) <= SMART_LIMIT else tuple(c for c in AUTO_CANDIDATES if c not in ROUTE_STRATEGIES)
        if staggered(items):                                # (round parts in staggered rows: diagonal columns first)
            cands = ("diag_bl",) + tuple(c for c in cands if c != "diag_bl")
        best = None
        for c in cands:
            got: dict = {}
            o, n = sequence(items, {**s, "strategy": c}, pos, sheet, zones, got)
            bad = unheld_cuts(o, by_key, sheet, got.get("big_last", [])) if len(cands) > 1 else (0, 0)
            if best is None or bad < best[0]:
                best = (bad, c, o, n, got)
            if best[0] == (0, 0):
                break
        if info is not None:
            info.update(best[4])
        return list(best[2]), list(best[3])
    if info is not None:
        info["strategy"] = s["strategy"]
        info["big_last"] = []
    containment(items)
    notes: list[str] = []
    sig = _signature(items, s, pos, sheet, zones)
    hit = _ORDER_CACHE.get(sig)
    if hit is not None:
        _ORDER_CACHE.move_to_end(sig)
        if info is not None:
            info["big_last"] = list(hit[2])
        return list(hit[0]), list(hit[1])
    islands = island_constraints(items, sheet)
    loose_fixed: list[str] = []
    # an automatic order cuts a big part after the smaller parts beside it and between its arms (a frozen order and the
    # orders with a purpose of their own are left as they are)
    big = (big_last_constraints(items, strategy=s["strategy"], sheet=sheet) if s["big_last"] and (s["auto_order"] or not s["order"])
           and s["strategy"] not in POLICY_STRATEGIES else [])
    if info is not None:
        info["big_last"] = list(big)

    def settle(order: list[str]) -> tuple[list[str], bool, list[str]]:
        order, changed = repair(order, by_key)
        if big:
            order = apply_before(order, big, by_key)
        order, moved = apply_islands(order, islands, by_key)
        return order, changed, moved

    if s["auto_order"] or not s["order"]:
        supporting = s["strategy"] not in POLICY_STRATEGIES   # (support is kept by every order that has no purpose of its own)
        zoning = zones and supporting                          # (where a cut closes is only asked for with smart start points)
        blockers = zone_blockers(items, s, sheet) if zoning else {}
        holds, hold_w = hold_blockers(items, s, sheet) if supporting else ({}, {})
        route = s["strategy"] in ROUTE_STRATEGIES
        wait: dict[str, set[str]] = defaultdict(set)      # a route strategy keeps the neighbours that would take the
        if route and blockers:                             # sheet away from the closing zone of a cut for after it
            plain = order_items(items, s["strategy"], s["grouping"], pos, s["band"], sheet)
            wishes = _acyclic({a: set(bs) for a, bs in blockers.items()}, {k: i for i, k in enumerate(plain)})
            for a, bs in wishes.items():                   # (wishes that can all be had: none waits for itself)
                for b in bs:
                    wait[b].add(a)
        n = len(items)
        rp = Replayer(by_key, sheet) if n <= REPLAY_LIMIT else None    # (bigger jobs are not replayed: it takes too long)

        def made(wait_for) -> tuple[list[str], bool, list]:
            order, _, shifted = settle(order_items(items, s["strategy"], s["grouping"], pos, s["band"], sheet, wait_for))
            loose_fixed.extend(shifted)
            if rp is None:
                return order, False, []
            order, fixed, snaps = mend_loose(order, by_key, rp)
            loose_fixed.extend(fixed)
            return order, bool(snaps) or rp.nothing or rp.slow, snaps

        order, ok, snaps = made(wait if route and wait else None)
        if route and wait and rp is not None and not ok:
            order, ok, snaps = made(None)                                 # (the plain route)
        if supporting and (blockers or holds) and (rp is None or ok):
            # the wishes: a cut before the neighbours next to where it closes (a few places), and before the neighbours
            # that stand on the side where the sheet holds it (wherever they are in the order)
            reach = pull_reach(n) if rp is not None else 2
            base = {k: i for i, k in enumerate(order)}
            wish = {a: {b for b in bs if base.get(a, 0) - base.get(b, 0) <= reach} for a, bs in blockers.items()}
            weight = {(a, b): ZONE_WISH for a, bs in wish.items() for b in bs}
            for a, bs in holds.items():
                for b in bs:
                    if rp is not None or base.get(a, 0) - base.get(b, 0) <= reach:
                        wish.setdefault(a, set()).add(b)
                        weight[(a, b)] = max(weight.get((a, b), 0.0), hold_w[(a, b)])
            order = zone_order(order, wish, by_key, n, settle, sheet if rp is not None else None,
                               tries=60, replayer=rp, snaps=snaps, weight=weight)
            if rp is not None and hold_w:
                order = hold_repair(order, hold_w, by_key, settle, sheet, rp)
        if zoning and rp is not None and ok:
            # every cut has to close held by sheet that is still there: whatever is not yet, goes in front of what takes it
            order, unheld = support_order(order, by_key, SupportMap(items, s, sheet), settle, sheet, rp, holds=hold_w)
            if unheld:
                notes.append(f"{len(unheld)} cut(s) cannot be made to close held by sheet that is still there: "
                             "parts packed round them are cut before them whatever the order")
        if supporting and hold_w and rp is not None:
            order = enforce_holds(order, hold_w, by_key, rp, settle)
        if s["grouping"] == "part":
            whole = settle(together(order, by_key))[0]           # (what was brought forward may stand between a part and its holes)
            if whole != order and (rp is None or rp.first_loose(whole) is None or rp.first_loose(order) is not None):
                order = whole
    else:
        order = list(dict.fromkeys(k for k in s["order"] if k in by_key))
        known = set(order)
        rest = [it for it in items if it.key not in known]
        if rest:
            last = by_key[order[-1]].entry(pos)[1] if order else pos
            order += order_items(rest, s["strategy"], s["grouping"], last, s["band"], sheet)
    order, changed, moved = settle(order)
    if changed and not s["auto_order"]:
        notes.append("Cut order adjusted: vectors inside others are cut first")
    moved = list(dict.fromkeys(moved + loose_fixed))
    if moved:
        notes.append(f"Cut order adjusted: {len(moved)} cut(s) moved forward, they lie in scrap that the "
                     "cuts around them set free")
    bad = gouges(items)
    if bad:
        notes.append(f"{len(bad)} cut(s) run into neighbouring parts: the parts are closer than the tool allows")
    _ORDER_CACHE[sig] = (list(order), list(notes), list(big))
    while len(_ORDER_CACHE) > 8:
        _ORDER_CACHE.popitem(last=False)
    return order, notes


_ORDER_CACHE: "OrderedDict[tuple, tuple[list[str], list[str], list]]" = OrderedDict()


def _signature(items: list[SeqItem], s: dict, pos: Pt, sheet: BBox | None, zones: bool) -> tuple:
    """What an order depends on: the settings, the sheet and every item's place, size and cut area (not where along
    its outline it starts: moving the start points does not change the order)."""
    sh = None if sheet is None else (round(sheet.xmin, 3), round(sheet.ymin, 3), round(sheet.xmax, 3), round(sheet.ymax, 3),
                                     repr(getattr(sheet, "region", None)))
    cfg = (s["strategy"], s["grouping"], s["band"], s["auto_order"], bool(s["big_last"]), () if s["auto_order"] else tuple(s["order"]),
           s["corner_distance"], s["start_margin"], bool(zones))   # (an automatic order does not depend on the one made last time)
    rows = tuple((it.key, round(it.bbox.xmin, 3), round(it.bbox.ymin, 3), round(it.bbox.xmax, 3), round(it.bbox.ymax, 3),
                  round(it.area, 0), it.frees, round(it.radius, 3), None if it.fixed is None else tuple(round(v, 3) for v in it.fixed),
                  len(it.kerf or ()), len(it.solid or ()),
                  hash(tuple((round(sg.a[0], 3), round(sg.a[1], 3), round(sg.b[0], 3), round(sg.b[1], 3), round(getattr(sg, "bulge", 0.0), 6))
                             for sg in it.contour.segs))) for it in items)     # (the shape too: two shapes with the same box are not the same order)
    return (cfg, sh, tuple(round(v, 3) for v in pos), rows)


# ---------------------------------------------------------------------------
# big parts last
# ---------------------------------------------------------------------------

BIG_RATIO = 2.5        # a part is "big" next to another one with at least this many times its area
NEAR_TOOLS = 3.0       # "beside": closer than this many tool diameters (NEAR_GAP when the tool is not known)
NEAR_GAP = 12.0
HULL_SHARE = 0.5       # "between its arms": at least this share of the smaller part lies in the convex hull of the big one


def _samples(poly: list, most: int = 600) -> np.ndarray:
    """Points along a closed polygon, at most ``most`` of them, no further apart than 2 mm (or what ``most`` allows)."""
    P = np.asarray(poly, float)
    if len(P) < 2:
        return P
    Q = np.vstack([P[1:], P[:1]])
    seg = np.hypot(*(Q - P).T)
    step = max(2.0, float(seg.sum()) / most)
    out = [P]
    for k in np.flatnonzero(seg > step):
        n = int(seg[k] // step)
        t = (np.arange(1, n + 1) / (n + 1))[:, None]
        out.append(P[k] + t * (Q[k] - P[k]))
    pts = np.vstack(out)
    if len(pts) > most * 2:
        pts = pts[:: int(math.ceil(len(pts) / (most * 2)))]
    return pts


def _hull(pts: np.ndarray) -> np.ndarray:
    """Convex hull, counter-clockwise (monotone chain)."""
    P = np.unique(pts, axis=0)
    if len(P) < 3:
        return P

    def half(seq):
        h: list = []
        for p in seq:
            while len(h) >= 2 and (h[-1][0] - h[-2][0]) * (p[1] - h[-2][1]) - (h[-1][1] - h[-2][1]) * (p[0] - h[-2][0]) <= 0:
                h.pop()
            h.append(p)
        return h
    lower, upper = half(P), half(P[::-1])
    return np.array(lower[:-1] + upper[:-1])


def _in_hull(pts: np.ndarray, hull: np.ndarray) -> np.ndarray:
    if len(hull) < 3:
        return np.zeros(len(pts), bool)
    A, B = hull, np.roll(hull, -1, axis=0)
    cross = ((B[:, 0] - A[:, 0])[None, :] * (pts[:, 1:2] - A[:, 1][None, :])
             - (B[:, 1] - A[:, 1])[None, :] * (pts[:, 0:1] - A[:, 0][None, :]))
    return (cross >= -1e-9).all(axis=1)


def _min_dist(a: np.ndarray, b: np.ndarray) -> float:
    best = math.inf
    for i in range(0, len(a), 256):
        d = a[i:i + 256, None, :] - b[None, :, :]
        best = min(best, float(np.sqrt((d * d).sum(axis=2)).min()))
    return best


def _on_hold_side(a: BBox, b: BBox, hold: Pt, step: float = 1.0) -> bool:
    """Whether box ``a`` stands on the hold side of box ``b``: its centre lies that way, or it is wholly beyond ``b`` in
    one of the directions the hold points to (right / up for columns from the bottom left)."""
    hx, hy = hold
    if (a.center[0] - b.center[0]) * hx + (a.center[1] - b.center[1]) * hy > 0:
        return True
    return ((hx > 1e-9 and a.xmin >= b.xmax - step) or (hx < -1e-9 and a.xmax <= b.xmin + step)
            or (hy > 1e-9 and a.ymin >= b.ymax - step) or (hy < -1e-9 and a.ymax <= b.ymin + step))


def big_last_constraints(items: list[SeqItem], ratio: float = BIG_RATIO, strategy: str | None = None,
                         sheet: BBox | None = None) -> list[tuple[str, str]]:
    """``(small, big)``: the smaller part is cut before the big one, because cutting the big part first takes the sheet
    away round the smaller one. It is so when the smaller part lies (mostly) between the arms of the big one (in its convex
    hull) or beside it (closer than :data:`NEAR_TOOLS` tool diameters) and the big one has ``ratio`` times its area.

    A part beside the big one on the side where the sheet still holds it (the side the sweep of ``strategy`` has not
    reached: up and right for columns from the bottom left) keeps that hold when the big one is cut first, so it is not
    moved: the order of the sweep stays. Between the arms it is moved wherever it is.

    Only parts cut through (not holes, not open cuts, not one inside the other) count; ``containment`` must have been run.
    Every pair goes from a smaller area to a bigger one, so the rules never wait for each other in a ring."""
    by_key = {it.key: it for it in items}
    parts = [it for it in items if it.closed and it.frees and it.area > 0 and it.depth % 2 == 0 and len(it.poly) >= 3]
    if len(parts) < 2:
        return []
    bb = np.array([[it.bbox.xmin, it.bbox.ymin, it.bbox.xmax, it.bbox.ymax] for it in parts])
    area = np.array([it.area for it in parts])
    rad = np.array([it.radius for it in parts])
    lineage = {it.key: ancestors(it, by_key) for it in parts}
    pts: dict[int, np.ndarray] = {}
    hulls: dict[int, np.ndarray] = {}

    def P(i):
        if i not in pts:
            pts[i] = _samples(parts[i].poly)
        return pts[i]

    def H(i):
        if i not in hulls:
            hulls[i] = _hull(np.asarray(parts[i].poly, float))
        return hulls[i]

    out = []
    for j, big in enumerate(parts):
        r = max(float(rad[j]), 0.0)
        gap = NEAR_TOOLS * 2 * r if r > 0 else NEAR_GAP
        cand = np.flatnonzero((area * ratio <= area[j]) & (bb[:, 0] <= bb[j, 2] + gap) & (bb[:, 2] >= bb[j, 0] - gap)
                              & (bb[:, 1] <= bb[j, 3] + gap) & (bb[:, 3] >= bb[j, 1] - gap))
        for i in cand:
            small = parts[i]
            if big.key in lineage[small.key] or small.key in lineage[big.key]:
                continue
            q = P(i)
            overlap = (bb[i, 0] < bb[j, 2]) & (bb[i, 2] > bb[j, 0]) & (bb[i, 1] < bb[j, 3]) & (bb[i, 3] > bb[j, 1])
            if overlap and _in_hull(q, H(j)).mean() >= HULL_SHARE:
                out.append((small.key, big.key))
            elif _min_dist(q, P(j)) < gap:
                if strategy and _on_hold_side(small.bbox, big.bbox, hold_direction(strategy, big.center, sheet) or DEFAULT_HOLD):
                    continue                    # (on the side the sheet still holds: it stays held)
                out.append((small.key, big.key))
    return out


def apply_before(order: list[str], pairs: list[tuple[str, str]], items: dict[str, SeqItem]) -> list[str]:
    """``order`` changed as little as can be so that every ``(a, b)`` of ``pairs`` has ``a`` before ``b`` (and what lies
    inside a cut stays before it): of the cuts that may come next, the one that was first in ``order`` comes."""
    import heapq
    at = {k: i for i, k in enumerate(order)}
    after: dict[str, list[str]] = defaultdict(list)
    need = dict.fromkeys(order, 0)
    edges = {(a, b) for a, b in pairs if a in at and b in at and a != b}
    edges |= {(k, items[k].parent) for k in order if items[k].parent in at}
    for a, b in edges:
        after[a].append(b)
        need[b] += 1
    ready = [(at[k], k) for k in order if need[k] == 0]
    heapq.heapify(ready)
    out = []
    while ready:
        _, k = heapq.heappop(ready)
        out.append(k)
        for b in after[k]:
            need[b] -= 1
            if need[b] == 0:
                heapq.heappush(ready, (at[b], b))
    if len(out) < len(order):          # (a ring, which the areas do not allow: the order is kept)
        return list(order)
    return out


# ---------------------------------------------------------------------------
# closing zones
# ---------------------------------------------------------------------------

REPLAY_LIMIT = 5000     # a zone order is replayed (:func:`is_supported`) up to this many cuts (a step costs what lies near the cut); more: only neighbours swap places
POLICY_STRATEGIES = ('small_first', 'centre_out', 'edges_in')   # an order with a purpose of its own: left as it is
ZONE_RINGS = (1.5, 5.0)     # how far beyond the cut the material has to be there (the two rings next to it)


FULL_SUPPORT = 0.99    # a cut is held when what is beyond it where it closes is there (all but a speck)
ZONE_BAND = 8.0        # mm along the loop from the target of the closing zone that still count as closing in it
ZONE_BAND_FRACTION = 0.08   # ... or this fraction of the part (its longer side), whichever is more


class SupportMap:
    """Where along its outline every cut could close held by sheet that is still there, and which other cuts would take
    that sheet away: the places and the cuts are worked out once, then asked for any order.

    The sheet beyond a cut is probed in the two rings next to it (1.5 and 5 mm beyond the cut width) at ``samples``
    places along the loop; a place holds the cut when the rings are there at it, at its neighbours and along the stretch
    cut last before it (6 tool radii), the way :func:`startpoints.choose_start` judges it. A place is also only usable
    when the plunging tool keeps ``start_margin`` from the cut areas of the cuts before it (it never goes down in
    them): :func:`startpoints.choose_start` leaves such places out, so this map does too.
    """

    def __init__(self, items: list[SeqItem], cfg: dict, sheet: BBox | None = None):
        cand = [it for it in items if it.loop is not None and it.closed and it.frees and it.depth % 2 == 0 and it.radius > 0]
        kerfed = [it for it in items if it.kerf]
        boxes = _bboxes([it.kerf for it in kerfed])
        by_key = {it.key: it for it in items}
        self.info: dict[str, dict] = {}
        region = getattr(sheet, "region", None)
        margin = float(cfg.get("start_margin", 1.0))
        grown: dict[tuple[str, float], list] = {}                  # the cut area of a cut grown by what the plunge keeps clear
        for it in cand:
            loop = it.loop
            walker = PathWalker(loop.segs, True)
            L = walker.length
            if L <= 1e-6:
                continue
            r = it.radius
            corner = cfg.get("corner_distance") or max(2.0, r)
            corner = min(corner, L / 8)
            S = int(min(240, max(64, L / 1.5)))                  # (the places choose_start samples the loop at)
            ss = np.arange(S) * L / S
            P, T = sample(walker, ss)
            cw = not loop.is_ccw()
            N = np.c_[-T[:, 1], T[:, 0]] if cw else np.c_[T[:, 1], -T[:, 0]]
            spans = corners(walker, tight=2 * r + 1.0)
            valid = _span_distance(ss, spans, L) >= corner - 1e-6
            if it.fixed is not None:                       # a start set by hand stays: only that place
                i0, t0, _, _ = loop.nearest(it.fixed)
                s0 = walker.cum[i0] + t0 * (walker.cum[i0 + 1] - walker.cum[i0])
                near = np.abs(((ss - s0 + L / 2) % L) - L / 2) <= L / S
                valid = near
            rings = []
            for d in ZONE_RINGS:
                Q = P + N * (r + d)
                if region:
                    on = clip.region_mask(Q, region)
                    p_on = clip.region_mask(P, region)
                elif sheet is not None:
                    on = (Q[:, 0] >= sheet.xmin) & (Q[:, 0] <= sheet.xmax) & (Q[:, 1] >= sheet.ymin) & (Q[:, 1] <= sheet.ymax)
                    p_on = (P[:, 0] >= sheet.xmin) & (P[:, 0] <= sheet.xmax) & (P[:, 1] >= sheet.ymin) & (P[:, 1] <= sheet.ymax)
                else:
                    on, p_on = np.ones(len(Q), bool), np.ones(len(Q), bool)
                edge = np.where(on, 1.0, np.where(p_on, EDGE_HOLD, 1.0))     # (off the sheet: its rim is still held)
                rings.append((Q, edge))
            lo, hi = np.min([q.min(axis=0) for q, _ in rings], axis=0), np.max([q.max(axis=0) for q, _ in rings], axis=0)
            hits: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
            related = ancestors(it, by_key) | descendants(it.key, by_key)
            for j in _near(boxes, (*lo, *hi), 0.01):
                o = kerfed[j]
                if o is it or o.key in related:
                    continue
                h = [clip.region_mask(q, o.kerf) for q, _ in rings]
                g = grown.get((o.key, round(r, 3)))
                if g is None:
                    g = grown[(o.key, round(r, 3))] = clip.offset(o.kerf, r + margin)
                h0 = clip.region_mask(P, g)                       # (the tool going down here would touch that cut area)
                if h[0].any() or h[1].any() or h0.any():
                    hits[o.key] = (h[0], h[1], h0)
            m = max(1, int(math.floor(min(L / 3, 6 * r + corner) / (L / S) + 0.5)))      # (the samples cut last before a place)
            zone = closing_zone(walker, hold_direction(cfg["strategy"], it.center, sheet), cw, corner, spans)
            target = zone.target / L * S
            u = ((zone.corner[0] - ss) if zone.before else (ss - zone.corner[1])) % L       # mm from the corner of the zone
            gap = np.where(u <= L / 2, np.abs(u - zone.delta), 1e9)                          # (past the corner: not the zone)
            width = max(ZONE_BAND, ZONE_BAND_FRACTION * max(float(np.ptp(P[:, 0])), float(np.ptp(P[:, 1]))))
            band = valid & (gap <= width)
            self.info[it.key] = dict(S=S, m=min(m, S - 1), valid=valid, band=band if band.any() else valid,
                                     edge=(rings[0][1], rings[1][1]), hits=hits, target=target, gap=gap, width=width)

    def best(self, key: str, earlier: set[str], band: bool = False) -> tuple[float, int, set[str]]:
        """``(support, place, cuts that take it away)`` of the best place for the cut ``key`` to close at when the cuts
        ``earlier`` have been made: the place with the most support, the zone deciding among equals. With ``band``
        only the places that still count as the closing zone are looked at."""
        inf = self.info[key]
        S, m = inf["S"], inf["m"]
        any1 = np.zeros(S, bool)
        any5 = np.zeros(S, bool)
        any0 = np.zeros(S, bool)
        for b, (h1, h5, h0) in inf["hits"].items():
            if b in earlier:
                any1 |= h1
                any5 |= h5
                any0 |= h0
        loc = 0.6 * np.where(any1, 0.0, inf["edge"][0]) + 0.4 * np.where(any5, 0.0, inf["edge"][1])
        near = np.minimum.reduce([np.roll(loc, d) for d in (-1, 0, 1)])
        c = np.concatenate([[0.0], np.cumsum(np.concatenate([loc, loc]))])
        idx = np.arange(S) + S                                      # (the stretch before a place: the m samples in front of it)
        mean = (c[idx] - c[idx - m]) / m
        ok = (inf["band"] if band else inf["valid"]) & ~any0
        sup = np.where(ok, np.minimum(near, mean), -1.0)
        k = int(np.argmax(np.round(sup, 3) - 1e-4 * inf["gap"]))
        blockers = {b for b, (h1, h5, h0) in inf["hits"].items() if b in earlier
                    and ((h1 | h5)[(np.arange(k - m, k + 2)) % S].any() or h0[k])}
        return float(sup[k]), k, blockers

    def cheapest(self, key: str, earlier: set[str], band: bool = False) -> set[str]:
        """The fewest cuts that would have to come after ``key`` for some place to hold it fully (the zone deciding
        among equals); with ``band`` only the places that still count as the closing zone."""
        inf = self.info[key]
        S, m = inf["S"], inf["m"]
        cover = []
        names = [b for b in inf["hits"] if b in earlier]
        for b in names:
            h1, h5, h0 = inf["hits"][b]
            x = (h1 | h5)
            c = np.concatenate([[0], np.cumsum(np.concatenate([x, x, x]).astype(int))])
            idx = np.arange(S) + S
            cover.append(((c[idx + 2] - c[idx - m]) > 0) | h0)        # the stretch before a place and its neighbour, the plunge
        if not names:
            return set()
        M = np.array(cover)                                         # (cuts x places): does the cut take this place away
        ok = inf["band"] if band else inf["valid"]
        cost = np.where(ok, M.sum(axis=0), 10 ** 6)
        k = int(np.argmin(cost * 1000.0 + inf["gap"]))
        return {names[i] for i in range(len(names)) if M[i, k]}


def support_order(order: list[str], items: dict[str, SeqItem], smap: SupportMap, settle, sheet: BBox | None,
                  replayer: Replayer | None = None, tries: int = 6,
                  holds: dict[tuple[str, str], float] | None = None) -> tuple[list[str], list[str]]:
    """``(order, keys still not held)``: every cut that would not close held by sheet that is still there, in its
    closing zone (a neighbour that is cut before it takes the sheet away from every place of the zone), is brought in
    front of the fewest cuts that make a place of the zone hold it. What cannot be had in the zone is then asked
    anywhere along the cut. Pulls that would leave a cut in loose scrap are given up (:func:`zone_order`)."""
    def hold_cost(o: list[str]) -> float:
        """mm of outline that face, on their hold side, a neighbour that is cut first (``holds``: (a, b) = a before b)."""
        if not holds:
            return 0.0
        ps = {k: i for i, k in enumerate(o)}
        return sum(w for (a, b), w in holds.items() if a in ps and b in ps and ps[b] < ps[a])

    def unheld(order: list[str], band: bool) -> dict[str, set[str]]:
        pos = {k: i for i, k in enumerate(order)}
        out: dict[str, set[str]] = {}
        for k in order:
            if k in smap.info:
                earlier = set(order[:pos[k]])
                if smap.best(k, earlier, band)[0] < FULL_SUPPORT:
                    out[k] = smap.cheapest(k, earlier, band)
        return out

    snaps: list = []
    if replayer is not None:
        replayer.first_loose(order, snaps)
    for band in (True, False):
        for _ in range(tries):
            wishes = {k: w for k, w in unheld(order, band).items() if w}
            if not wishes:
                break
            progressed = False
            if replayer is not None and len(wishes) > 1:        # all at once first (a few replays), then the rest
                fresh = []
                batch = zone_order(order, wishes, items, len(order), settle, sheet, tries=6,
                                   replayer=replayer, snaps=snaps, out_snaps=fresh)
                if batch != order and hold_cost(batch) <= hold_cost(order) + 1e-6:
                    order, snaps, progressed = batch, fresh, True
            for k in [k for k in order if k in wishes]:         # one cut at a time: a pull that leaves scrap loose is
                pos = {x: i for i, x in enumerate(order)}      # given up without the harmless ones going with it
                earlier = set(order[:pos[k]])
                if smap.best(k, earlier, band)[0] >= FULL_SUPPORT:
                    continue                                    # (an earlier pull has held it already)
                w = smap.cheapest(k, earlier, band)
                if not w:
                    continue
                fresh: list = []
                new = zone_order(order, {k: w}, items, len(order), settle, sheet if replayer is not None else None,
                                 replayer=replayer, snaps=snaps if replayer is not None else None, out_snaps=fresh)
                if new == order or hold_cost(new) > hold_cost(order) + 1e-6:
                    continue                                    # (nor a pull that puts a cut on the hold side of another)
                if replayer is not None:
                    snaps = fresh
                order = new
                progressed = True
            if not progressed:
                break
    if replayer is not None:
        # what is left: bring the cut in front of what takes its sheet away, and the cuts that would then be cut in loose
        # scrap in front of what closes it; kept when the cuts close nearer their zones than before (a cut that cannot be
        # held is worth a lot) and none gets worse
        def excess(o: list[str]) -> float:
            ps = {k: i for i, k in enumerate(o)}
            tot = 0.0
            for k in o:
                if k in smap.info:
                    sup, place, _ = smap.best(k, set(o[:ps[k]]), False)
                    inf = smap.info[k]
                    tot += 1000.0 if sup < FULL_SUPPORT else max(0.0, float(inf["gap"][place]) - inf["width"])
            return tot

        cur = excess(order)
        for _ in range(3):
            improved = False
            for band in (True, False):
                for k in list(unheld(order, band)):
                    pos = {x: i for i, x in enumerate(order)}
                    earlier = set(order[:pos[k]])
                    if smap.best(k, earlier, band)[0] >= FULL_SUPPORT:
                        continue
                    w = smap.cheapest(k, earlier, band)
                    if not w:
                        continue
                    pulled = settle(_pull(order, {k: w}, items))[0]
                    if pulled == order:
                        continue
                    mended, _, ok = mend_loose(pulled, items, replayer)
                    if not ok:
                        continue
                    now = (len(unheld(order, False)), len(unheld(order, True)))
                    new = (len(unheld(mended, False)), len(unheld(mended, True)))
                    ex = excess(mended)
                    if hold_cost(mended) > hold_cost(order) + 1e-6:
                        continue
                    if new[0] <= now[0] and ((new[1] <= now[1] and new != now) or ex < cur - 1e-6):
                        order, cur, improved = mended, ex, True
            if not improved:
                break
    return order, list(unheld(order, False))


def zone_blockers(items: list[SeqItem], cfg: dict, sheet: BBox | None = None) -> dict[str, set[str]]:
    """``{item key: keys of the items whose cut areas lie next to where its cut closes}``.

    A cut closes in its closing zone (:func:`startpoints.closing_zone`: a little above the bottom right
    corner for a sweep from bottom left to top right). What that stretch faces, and the stretch cut last
    before it, has to be sheet that is still there. The items listed are the ones that would take that
    away if they were cut first; the cut should be made before them. Only outlines are looked at: the
    inner cuts of a part are made while it is whole.
    """
    cand = [it for it in items if it.loop is not None and it.closed and it.frees and it.depth % 2 == 0
            and it.radius > 0]
    kerfed = [it for it in items if it.kerf]
    if not cand or not kerfed:
        return {}
    boxes = _bboxes([it.kerf for it in kerfed])
    by_key = {it.key: it for it in items}
    out: dict[str, set[str]] = {}
    for it in cand:
        loop = it.loop
        walker = PathWalker(loop.segs, True)
        L = walker.length
        if L <= 1e-6:
            continue
        r = it.radius
        corner = cfg.get("corner_distance") or max(2.0, r)
        cw = not loop.is_ccw()
        hold = hold_direction(cfg["strategy"], it.center, sheet)
        zone = closing_zone(walker, hold, cw, corner, corners(walker, tight=2 * r + 1.0))
        target = zone.target
        if it.fixed is not None:
            i, t, _, _ = loop.nearest(it.fixed)
            target = walker.cum[i] + t * (walker.cum[i + 1] - walker.cum[i])
        bridge = min(L / 3, 6 * r)
        span = bridge + corner                      # the stretch cut last (6 tool radii), then the close itself
        m = int(max(8, min(40, span / 2.0)))
        s_probe = (target - bridge + np.arange(m + 1) * span / m) % L
        P, T = sample(walker, s_probe)
        N = np.c_[-T[:, 1], T[:, 0]] if cw else np.c_[T[:, 1], -T[:, 0]]   # away from what the cut sets free
        Q = np.concatenate([P + N * (r + d) for d in ZONE_RINGS])
        near_close = np.tile(np.abs(np.arange(m + 1) * span / m - bridge) <= corner, len(ZONE_RINGS))
        lo, hi = Q.min(axis=0), Q.max(axis=0)
        anc = ancestors(it, by_key) | descendants(it.key, by_key)
        blockers: set[str] = set()
        for j in _near(boxes, (*lo, *hi), 0.01):
            o = kerfed[j]
            if o is it or o.key in anc:
                continue
            hit = clip.region_mask(Q, o.kerf)
            if hit[near_close].any() or hit.mean() >= 0.1:
                blockers.add(o.key)
        if blockers:
            out[it.key] = blockers
    return out


HOLD_REACH = 30.0       # mm beyond a cut that count as its neighbourhood for the sheet that holds it
HOLD_FACING = 0.05      # the part of an outline whose outward normal points this far towards the hold side (cosine)
HOLD_MIN = 4.0          # mm of outline that have to face a neighbour (and more than it faces back) to make a wish of it
HOLD_ASYM = 0.15        # ... and by at least this fraction of the longer of the two (about equal: they interlock, no wish)
ZONE_WISH = 5.0         # how a wish for the closing zone counts against the ones for the hold side when they contradict
BOX_WISH = 1e5         # a neighbour that stands clear on the hold side (box_holds) counts this much on top of its mm of outline:
                        # these never contradict each other, so in a ring of wishes one read off slanted or hooked outlines gives way


def hold_contacts(items: list[SeqItem], cfg: dict, sheet: BBox | None = None, reach: float = HOLD_REACH,
                  ) -> dict[str, dict[str, float]]:
    """``{key of a cut: {key of a neighbour: mm of its outline that face the neighbour on the hold side}}``.

    A part is held by the sheet that is still there on the side the sweep has not reached (up and to the right for
    bottom left -> top right). The part of its outline that faces that side (the outward normal points towards the
    hold direction) is looked at with rays up to ``reach`` mm beyond the cut area: what they run into is a neighbour
    that stands on its hold side. If that neighbour is cut first, the part is cut with nothing but loose scrap and
    void on the side where the sheet should be (:func:`hold_blockers`).
    """
    cand = [it for it in items if it.loop is not None and it.closed and it.frees and it.depth % 2 == 0 and it.radius > 0
            and it.kerf]
    if len(cand) < 2:
        return {}
    # what a neighbour takes up: the loop its tool walks, filled, and the cut width round it (not only the band the tool
    # cuts: with parts as close as the tool is wide the ray would pass through the band into the part and see nothing)
    foot = {it.key: clip.offset([it.loop.flatten(0.1)], it.radius) or it.kerf for it in cand}
    boxes = _bboxes([foot[it.key] for it in cand])
    by_key = {it.key: it for it in items}
    out: dict[str, dict[str, float]] = {}
    for it in cand:
        hold = hold_direction(cfg["strategy"], it.center, sheet) or DEFAULT_HOLD     # (a route has no sweep: as the start points)
        H = np.asarray(hold, float)
        H = H / (np.hypot(*H) or 1.0)
        walker = PathWalker(it.loop.segs, True)
        L = walker.length
        if L <= 1e-6:
            continue
        r = it.radius
        n = int(max(12, min(600, L / 2.0)))
        a0 = np.arange(360) * L / 360                       # (the samples start at the outline's lowest left point, not at
        Pa, _ = sample(walker, a0)                          # its start point: moving the start does not change the wishes)
        ss = (a0[int(np.argmin(Pa @ np.array([1.0, 1.0]) + 1e-9 * np.arange(360)))] + np.arange(n) * L / n) % L
        P, T = sample(walker, ss)
        cw = not it.loop.is_ccw()
        N = np.c_[-T[:, 1], T[:, 0]] if cw else np.c_[T[:, 1], -T[:, 0]]
        face = (N @ H) > HOLD_FACING
        if not face.any():
            continue
        Pf, Nf = P[face], N[face]
        rhos = np.arange(r + 1.0, r + reach + 1e-9, 2.0)
        Q = (Pf[:, None, :] + Nf[:, None, :] * rhos[None, :, None]).reshape(-1, 2)
        lo, hi = Q.min(axis=0), Q.max(axis=0)
        related = ancestors(it, by_key) | descendants(it.key, by_key)
        found: dict[str, float] = {}
        for j in _near(boxes, (*lo, *hi), 0.01):
            o = cand[j]
            if o is it or o.key in related:
                continue
            hit = clip.region_mask(Q, foot[o.key]).reshape(len(Pf), len(rhos)).any(axis=1)
            if hit.any():
                found[o.key] = float(hit.sum()) * L / n
        if found:
            out[it.key] = found
    return out


def hold_blockers(items: list[SeqItem], cfg: dict, sheet: BBox | None = None,
                  ) -> tuple[dict[str, set[str]], dict[tuple[str, str], float]]:
    """``(wishes, strength)``: ``wishes[a]`` are the cuts that ``a`` is to be made before because they stand on the side
    where the sheet holds ``a`` (:func:`hold_contacts`) more than ``a`` stands on theirs; ``strength[(a, b)]`` is by how
    many mm of outline. Neighbours that face each other about equally cannot both have it and are left alone."""
    face = hold_contacts(items, cfg, sheet)
    wishes: dict[str, set[str]] = {}
    strength: dict[tuple[str, str], float] = {}
    for a, nb in face.items():
        for b, mm in nb.items():
            back = face.get(b, {}).get(a, 0.0)
            net = mm - back
            if net >= HOLD_MIN and net >= HOLD_ASYM * max(mm, back):
                wishes.setdefault(a, set()).add(b)
                strength[(a, b)] = net
    # two parts whose boxes stand clear of each other, one wholly beyond the other towards the hold side: there is no doubt
    # which one stands on the other's hold side (the rays of a slanted edge that looks almost away from the hold side can
    # find a neighbour that stands wholly behind it, on the side the sweep comes from)
    for a, b in box_holds(items, cfg):
        against = strength.pop((b, a), 0.0)
        if against and b in wishes:
            wishes[b].discard(a)
            if not wishes[b]:
                del wishes[b]
        wishes.setdefault(a, set()).add(b)
        strength[(a, b)] = max(strength.get((a, b), 0.0), against) + BOX_WISH
    return wishes, strength


def box_holds(items: list[SeqItem], cfg: dict, reach: float = HOLD_REACH) -> list[tuple[str, str]]:
    """``(a, b)``: ``a`` is to be cut before ``b``, because ``b`` stands on the side where the sheet holds ``a`` as a person
    sees it on the plate: wholly beyond it towards the hold side (right / up for bottom left -> top right), within
    ``reach`` mm, the two facing each other (``audit``'s support rule). Letters that lock into each other (C, G, S beside
    each other in a staggered layout) have no outline that faces the other one, and the rays of :func:`hold_contacts` pass
    them by; the eye sees the one above standing on the one below all the same."""
    strategy = cfg.get("strategy", "")
    corner = strategy.split("_")[-1]
    along_x = along_y = True
    if strategy in _ZIGZAG:                              # (a zig-zag is held on one side only: up, down, right or left)
        hx, hy = _ZIGZAG_HOLD[strategy]
        sx, sy = (hx or 1.0), (hy or 1.0)
        along_x, along_y = hx != 0.0, hy != 0.0
    elif corner in _CORNERS and strategy.split("_")[0] in ("rows", "cols", "diag"):
        sx, sy = _CORNERS[corner]
    else:
        return []
    from .audit import FACING, STEP
    cand = [it for it in items if it.closed and it.frees and it.depth % 2 == 0]
    if len(cand) < 2:
        return []
    # the boxes turned so that the hold side is right / up
    bb = np.array([[it.bbox.xmin, it.bbox.ymin, it.bbox.xmax, it.bbox.ymax] for it in cand], float)
    x0, x1 = (bb[:, 0], bb[:, 2]) if sx > 0 else (-bb[:, 2], -bb[:, 0])
    y0, y1 = (bb[:, 1], bb[:, 3]) if sy > 0 else (-bb[:, 3], -bb[:, 1])
    by_key = {it.key: it for it in items}
    out = []
    for i, it in enumerate(cand):
        oy = np.minimum(y1, y1[i]) - np.maximum(y0, y0[i])
        ox = np.minimum(x1, x1[i]) - np.maximum(x0, x0[i])
        gx, gy = x0 - x1[i], y0 - y1[i]
        hit = (along_x & (gx >= -STEP) & (gx <= reach) & (oy > FACING)) | (along_y & (gy >= -STEP) & (gy <= reach) & (ox > FACING))
        hit[i] = False
        if not hit.any():
            continue
        related = ancestors(it, by_key) | descendants(it.key, by_key)
        out.extend((it.key, cand[j].key) for j in np.nonzero(hit)[0] if cand[j].key not in related)
    return out


def hold_repair(order: list[str], strength: dict[tuple[str, str], float], items: dict[str, SeqItem], settle,
                sheet: BBox | None, replayer: Replayer, rounds: int = 3) -> list[str]:
    """The wishes for the hold side (``strength[(a, b)]``: a before b) that the pulls all together could not have, one at
    a time, the strongest first: a pull that leaves a cut in loose scrap is given up without the harmless ones going with
    it. Kept when the mm of outline that face a neighbour cut first become fewer."""
    def cost(o: list[str]) -> float:
        ps = {k: i for i, k in enumerate(o)}
        return sum(w for (a, b), w in strength.items() if a in ps and b in ps and ps[b] < ps[a])

    wanting: dict[str, list[str]] = defaultdict(list)             # who wants to be before a cut
    for (x, y) in strength:
        wanting[y].append(x)

    def with_owners(a: str, b: str) -> dict[str, set[str]]:
        """The wish a before b and, so that a does not leave them behind, the wishes of those that are to be before a
        (and before them): they come along."""
        edges: dict[str, set[str]] = {a: {b}}
        seen, stack = {a}, [a]
        while stack and len(seen) < 40:
            y = stack.pop()
            for x in wanting.get(y, ()):
                edges.setdefault(x, set()).add(y)
                if x not in seen:
                    seen.add(x)
                    stack.append(x)
        return edges

    snaps: list = []
    replayer.first_loose(order, snaps)
    cur = cost(order)
    for _ in range(rounds):
        ps = {k: i for i, k in enumerate(order)}
        todo = sorted((ab for ab in strength if ab[0] in ps and ab[1] in ps and ps[ab[1]] < ps[ab[0]]),
                      key=lambda ab: -strength[ab])
        progressed = False
        for a, b in todo:
            ps = {k: i for i, k in enumerate(order)}
            if ps[b] > ps[a]:
                continue                                          # (an earlier pull has done it)
            fresh: list = []
            new = zone_order(order, with_owners(a, b), items, len(order), settle, sheet, tries=6, replayer=replayer,
                             snaps=snaps, out_snaps=fresh)
            if new != order and cost(new) < cur - 1e-6:
                order, snaps, cur, progressed = new, fresh, cost(new), True
        if not progressed:
            break
    return order


def apply_zones(order: list[str], blockers: dict[str, set[str]], items: dict[str, SeqItem],
                reach: int | None = None) -> list[str]:
    """Bring every cut in front of the neighbours that would be cut away next to its closing zone.

    The cut is pulled forward to just before the first of them (with what has to come before it: the
    inner cuts of the part and the cuts that in turn want to come before it), so the sweep stays as it
    was and only the neighbours trade places. A cut is only brought forward past ``reach`` places of the
    order (its own neighbourhood in the sweep, not from one row to another): further than that its start
    point goes where the sheet is held instead. When two cuts want to come before each other the order
    the strategy made is kept for them.
    """
    old = {k: i for i, k in enumerate(order)}
    reach = pull_reach(len(order)) if reach is None else reach
    edges = _acyclic({a: {b for b in bs if old.get(a, 0) - old.get(b, 0) <= reach}
                      for a, bs in blockers.items() if bs}, old)
    return _pull(order, edges, items) if edges else order


def touching(kerfs: list[tuple[str, list]], loose: list, grow: float = 0.3) -> list[str]:
    """Keys of the cut areas ``(key, polygons)`` that touch (or reach into) the loose material ``loose``: only the loose
    polygons next to a cut area are looked at, the loose material can be hundreds of polygons."""
    if not loose or not kerfs:
        return []
    boxes = _bboxes([[p] for p in loose])
    out = []
    for key, polys in kerfs:
        if not polys:
            continue
        a = np.asarray([q for poly in polys for q in poly])
        lo, hi = a.min(axis=0) - grow, a.max(axis=0) + grow
        near = _near(boxes, (*lo, *hi), 0.0)
        if not len(near):
            continue
        grown = clip.offset([loose[i] for i in near], grow)
        if clip.area(clip.boolean(polys, grown, "intersection")) > 1e-3:
            out.append(key)
    return out


def zone_order(order: list[str], blockers: dict[str, set[str]], items: dict[str, SeqItem], reach: int,
               settle, sheet: BBox | None = None, tries: int = 24, replayer: Replayer | None = None,
               snaps: list | None = None, out_snaps: list | None = None,
               weight: dict[tuple[str, str], float] | None = None) -> list[str]:
    """:func:`apply_zones` that never leaves a cut in loose scrap (with a ``sheet``, the order is replayed).

    When the pulls leave a cut in scrap that the cuts around it have set loose, the cut that was brought in
    front of it from behind it and closes the scrap is the cause: it is left where the strategy had it, and
    the order is made again, until nothing is loose. ``replayer`` and ``snaps`` (the cut areas before every cut
    of ``order``, see :meth:`Replayer.first_loose`) save replaying what the pulls leave as it was."""
    base = {k: i for i, k in enumerate(order)}
    edges = _acyclic({a: {b for b in bs if base.get(a, 0) - base.get(b, 0) <= reach}
                      for a, bs in blockers.items() if bs}, base, weight)
    rp = replayer if replayer is not None else (Replayer(items, sheet) if sheet is not None else None)
    for _ in range(tries):
        if not edges:
            return order
        zoned = _pull(order, edges, items)
        if zoned == order:
            return order
        zoned = settle(zoned)[0]
        if rp is None:
            return zoned
        d = _first_difference(order, zoned)
        fresh = list(snaps[:d + 1]) if snaps else []
        found = rp.first_loose(zoned, fresh, d)
        if found is None:
            if out_snaps is not None:
                out_snaps[:] = fresh
            return zoned
        i, loose = found
        x = zoned[i]
        new = {k: j for j, k in enumerate(zoned)}
        culprits = {zoned[j] for j in range(i) if base.get(zoned[j], -1) > base.get(x, -1)}   # brought in front of it
        if loose:
            culprits = set(touching([(k, items[k].kerf) for k in culprits if items[k].kerf], loose))
        if not culprits:
            return order
        last = max(culprits, key=new.get)         # the one that closes the ring: without it the scrap is not loose yet
        edges = {a: bs for a, bs in edges.items() if a != last}
    return order


def pull_reach(n: int) -> int:
    """How many places earlier than the strategy put it a cut may be brought for its closing zone."""
    return max(6, min(25, round(0.35 * n)))


def enforce_holds(order: list[str], strength: dict[tuple[str, str], float], items: dict[str, SeqItem], rp: "Replayer",
                  settle, most: int = 150) -> list[str]:
    """The last word about the support: every wish "a before b" (``strength``: a stands on the side where the sheet holds
    b... the other way round: b stands on the hold side of a) that can be had together is had. Each cut keeps its place
    except that those that have to be before it come first (stable); a cut may not run in loose scrap because of it.

    All of them at once when that is so; else one at a time, the strongest first, each kept when it leaves no cut in loose
    scrap (at most ``most`` tries). Before, one wish that set scrap loose threw all of them away, and the parts that a long
    bar or a big letter beside them stood on were cut after it, held by nothing."""
    pos = {k: i for i, k in enumerate(order)}

    def made(pairs) -> list[str]:
        edges: dict[str, set[str]] = {}
        for (a, b) in pairs:
            edges.setdefault(a, set()).add(b)
        wishes = _acyclic(edges, pos, strength)
        first: dict[str, list[str]] = defaultdict(list)          # what has to be before a cut
        for a, bs in wishes.items():
            for b in bs:
                first[b].append(a)
        placed: set[str] = set()
        out: list[str] = []

        def place(k: str) -> None:
            if k in placed:
                return
            placed.add(k)
            for a in sorted(first.get(k, ()), key=pos.get):
                place(a)
            out.append(k)

        for k in order:
            place(k)
        if out == order:
            return order
        out, _, _ = settle(out)
        return out

    every = made(strength)
    if every == order:
        return order
    if rp.first_loose(order) is not None or rp.first_loose(every) is None:
        return every
    kept: list[tuple[str, str]] = []
    cur = order
    tries = 0
    most = min(most, max(0, 20000 // max(1, len(order))))      # (every try replays the order: a big job tries fewer)
    for ab in sorted(strength, key=lambda ab: -strength[ab]):
        at = {k: i for i, k in enumerate(cur)}
        a, b = ab
        if a not in at or b not in at or at[a] < at[b]:
            continue                                            # (kept already)
        if tries >= most:
            break
        tries += 1
        trial = made(kept + [ab])
        if trial != cur and rp.first_loose(trial) is None:
            kept.append(ab)
            cur = trial
    return cur


def _acyclic(edges: dict[str, set[str]], pos: dict[str, int], weight: dict[tuple[str, str], float] | None = None
             ) -> dict[str, set[str]]:
    """The wishes "a before b" that can all be had at once. When some contradict each other (a wants to be
    before b, b before a) the ones the strategy's order already fulfils win, then the smallest changes; with
    ``weight`` the strongest wishes first."""
    wishes = sorted(((a, b) for a, bs in edges.items() for b in bs if a in pos and b in pos),
                    key=lambda ab: (-(weight or {}).get(ab, 0.0), pos[ab[0]] > pos[ab[1]], abs(pos[ab[0]] - pos[ab[1]])))
    out: dict[str, set[str]] = defaultdict(set)

    def reaches(src: str, dst: str) -> bool:
        seen, stack = {src}, [src]
        while stack:
            for nxt in out.get(stack.pop(), ()):
                if nxt == dst:
                    return True
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        return False

    for a, b in wishes:
        if a != b and not reaches(b, a):
            out[a].add(b)
    return dict(out)


def _pull(order: list[str], edges: dict[str, set[str]], items: dict[str, SeqItem]) -> list[str]:
    """``order`` with every owner placed before the items it wants to precede (stable otherwise)."""
    owners: dict[str, list[str]] = defaultdict(list)
    for a, bs in edges.items():
        for b in bs:
            owners[b].append(a)
    pos = {k: i for i, k in enumerate(order)}
    kids: dict[str, list[str]] = defaultdict(list)
    for k in order:
        p = items[k].parent
        if p is not None and p in items:
            kids[p].append(k)
    out: list[str] = []
    placed: set[str] = set()
    active: set[str] = set()

    def place(k: str) -> None:
        if k in placed or k in active:
            return
        active.add(k)
        for c in kids.get(k, []):        # the inner cuts first
            place(c)
        for a in sorted(owners.get(k, []), key=lambda x: pos.get(x, 0)):   # who wants to be cut before this one
            place(a)
        active.discard(k)
        placed.add(k)
        out.append(k)

    for k in order:
        place(k)
    return out


def manual_from(order: list[str], index: int, picked: list[str]) -> list[str]:
    """Put ``picked`` (in that order) at position ``index`` (0 based); the rest keeps its order."""
    chosen = list(dict.fromkeys(picked))
    taken = set(chosen)
    rest = [k for k in order if k not in taken]
    index = max(0, min(index, len(rest)))
    return rest[:index] + chosen + rest[index:]


def manual_from_end(order: list[str], offset: int, picked: list[str]) -> list[str]:
    """Numbering from the end: the first of ``picked`` is cut last (``offset`` places before the last one), the
    next one just before it, ...; the rest keeps its order."""
    chosen = list(dict.fromkeys(picked))
    taken = set(chosen)
    rest = [k for k in order if k not in taken]
    offset = max(0, min(offset, len(rest)))
    cut = len(rest) - offset
    return rest[:cut] + chosen[::-1] + rest[cut:]


def swapped(order: list[str], pairs: list[tuple[str, str]]) -> list[str]:
    """``order`` with the places of every pair of keys exchanged, one pair after the other."""
    out = list(order)
    for a, b in pairs:
        if a in out and b in out and a != b:
            i, j = out.index(a), out.index(b)
            out[i], out[j] = b, a
    return out


# ---------------------------------------------------------------------------
# geometric support check
# ---------------------------------------------------------------------------

def ancestors(it: SeqItem, items: dict[str, SeqItem]) -> set[str]:
    out, p = set(), it.parent
    while p is not None and p not in out:
        out.add(p)
        p = items[p].parent if p in items else None
    return out


def _bboxes(polys_list: list[list]) -> np.ndarray:
    out = np.full((len(polys_list), 4), np.nan)
    for i, polys in enumerate(polys_list):
        pts = [p for poly in polys or [] for p in poly]
        if pts:
            a = np.asarray(pts)
            out[i] = (*a.min(axis=0), *a.max(axis=0))
    return out


def _near(boxes: np.ndarray, bb: tuple, pad: float = 0.01) -> np.ndarray:
    return np.flatnonzero(~np.isnan(boxes[:, 0]) & (boxes[:, 0] <= bb[2] + pad) & (boxes[:, 2] >= bb[0] - pad)
                          & (boxes[:, 1] <= bb[3] + pad) & (boxes[:, 3] >= bb[1] - pad))


def island_constraints(items: list[SeqItem], sheet: BBox | None = None,
                       tol: float = 0.01) -> list[tuple[set[str], set[str]]]:
    """``(inner keys, surrounding keys)`` pairs: the inner items must be cut before the last
    surrounding one, or they would be cut in loose material.

    All cut areas of freeing cuts are removed from the sheet at once; every piece
    of material left that does not reach the sheet frame is an island. The cuts
    whose areas border an island from outside close it; items bordering it from
    inside, or lying in it, are in it.
    """
    freeing = [it for it in items if it.frees and it.kerf]
    if not freeing:
        return []
    frame = _frame(items, sheet)
    cut = clip.union([p for it in freeing for p in it.kerf])
    material = frame.material(cut)
    kerfed = [it for it in items if it.kerf]
    boxes = _bboxes([it.kerf for it in kerfed])
    by_key = {it.key: it for it in items}
    anc = {it.key: ancestors(it, by_key) for it in kerfed}
    ib = np.array([[it.bbox.xmin, it.bbox.ymin, it.bbox.xmax, it.bbox.ymax] for it in items])
    out = []
    for outer, holes in clip.polytree(material):
        if frame.touches(outer):
            continue  # still part of the sheet
        a = np.asarray(outer)
        lo, hi = a.min(axis=0), a.max(axis=0)
        if not np.any((ib[:, 0] >= lo[0]) & (ib[:, 2] <= hi[0]) & (ib[:, 1] >= lo[1]) & (ib[:, 3] <= hi[1])):
            continue  # nothing can lie in it: a loose scrap with no cut after it
        near = _near(boxes, (*lo, *hi), 2 * tol)
        keys = [kerfed[i].key for i in near]
        if all(x in anc[y] or y in anc[x] for i, x in enumerate(keys) for y in keys[i + 1:]):
            continue  # one family (a part and what is inside it): the containment rule covers it
        grown = clip.offset([outer] + holes, tol)
        inner, around = set(), set()
        for i in near:
            it = kerfed[i]
            if clip.area(clip.boolean(it.kerf, grown, "intersection")) <= tol * tol:
                continue
            probe = it.contour.point_at_length(0.0)
            (inner if point_in_polygon(probe, outer) else around).add(it.key)
        if inner and around:
            out.append((inner, around))
    return out


def apply_islands(order: list[str], constraints: list[tuple[set[str], set[str]]],
                  items: dict[str, SeqItem]) -> tuple[list[str], list[str]]:
    """Move inner items (with what lies inside them) in front of the last surrounding cut."""
    moved: list[str] = []
    for _ in range(len(order) + 1):
        pos = {k: i for i, k in enumerate(order)}
        change = None
        for inner, around in constraints:
            last = max((pos[k] for k in around if k in pos), default=-1)
            late = [k for k in inner if pos.get(k, -1) > last >= 0]
            if late:
                change = (last, late)
                break
        if change is None:
            return order, moved
        last, late = change
        block_keys = set(late)
        for k in late:
            block_keys |= descendants(k, items)
        block = [k for k in order if k in block_keys and order.index(k) > last]
        rest = [k for k in order if k not in set(block)]
        at = rest.index(order[last])
        order = rest[:at] + block + rest[at:]
        moved += [k for k in late if k not in moved]
    return order, moved


def gouges(items: list[SeqItem], tol: float = 0.05) -> list[tuple[str, str]]:
    """``(cut, part)`` pairs where a cut area reaches into another part's material."""
    solids = [it for it in items if it.solid]
    if not solids:
        return []
    by_key = {it.key: it for it in items}
    boxes = _bboxes([it.solid for it in solids])
    out = []
    for it in items:
        if not it.kerf:
            continue
        a = np.asarray([p for poly in it.kerf for p in poly])
        mine = ancestors(it, by_key) | {it.key}
        for i in _near(boxes, (*a.min(axis=0), *a.max(axis=0))):
            other = solids[i]
            if other.key in mine or it.key in ancestors(other, by_key):
                continue
            if clip.area(clip.boolean(it.kerf, other.solid, "intersection")) > tol:
                out.append((it.key, other.key))
    return out


class _Frame:
    """The sheet with a rim of held material round it: pieces of material that reach the rim's outer
    edge are still part of the sheet. A leftover's rim follows its outline."""

    RIM = 5.0

    def __init__(self, items: list[SeqItem], sheet: BBox | None):
        bb = BBox() if sheet is None else BBox(sheet.xmin, sheet.ymin, sheet.xmax, sheet.ymax)
        region = getattr(sheet, "region", None)
        if not region:  # a rectangle: the rim also takes in cuts that leave the sheet
            for it in items:
                for poly in it.kerf or []:
                    for p in poly:
                        bb.add_point(p)
        self.bb = bb.inflated(self.RIM)
        if region:
            self.base = clip.offset(region, self.RIM)
            self.inner = clip.offset(region, self.RIM - 1.0)
        else:
            f = self.bb
            self.base = [[(f.xmin, f.ymin), (f.xmax, f.ymin), (f.xmax, f.ymax), (f.xmin, f.ymax)]]
            self.inner = None

    def material(self, cut: list) -> list:
        return clip.boolean(self.base, cut, "difference")

    def touches(self, outer, border: float = 1.0) -> bool:
        """Whether a piece of material (its outer polygon) reaches the outer edge of the rim."""
        if self.inner is not None:
            return abs(clip.area(clip.boolean([outer], self.inner, "difference"))) > 1e-6
        f = self.bb
        return any(x <= f.xmin + border or x >= f.xmax - border or y <= f.ymin + border or y >= f.ymax - border
                   for x, y in outer)


def _frame(items: list[SeqItem], sheet: BBox | None) -> _Frame:
    return _Frame(items, sheet)


def _detached(cut_union: list, frame: _Frame) -> list:
    """Material pieces (polygons, holes included) that no longer touch the sheet frame."""
    out = []
    for outer, holes in clip.polytree(frame.material(cut_union)):
        if not frame.touches(outer):
            out += [outer] + holes
    return out


def _lean(paths: list, tol: int) -> list:
    """Integer paths with the points that lie within ``tol`` of the line between their neighbours taken out."""
    out = []
    for q in paths:
        c = clip.pyclipper.CleanPolygon(q, tol)
        if len(c) >= 3:
            out.append(c)
    return out


def _box(paths: list) -> tuple[int, int, int, int]:
    xs = [q[0] for path in paths for q in path]
    ys = [q[1] for path in paths for q in path]
    return min(xs), min(ys), max(xs), max(ys)


def _meet(a: tuple, b: tuple) -> bool:
    """Whether two boxes ``(x0, y0, x1, y1)`` touch or overlap."""
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


class _Piece:
    """A connected piece of the cut areas made so far: its outer boundary and the holes in it (the material it
    encloses), integer paths, with their boxes."""
    __slots__ = ("paths", "box", "holes")

    def __init__(self, outer: list, holes: list[list], loose: list[list] | None = None):
        self.paths = [outer] + holes
        self.box = _box([outer])
        # (``loose``: the holes that are loose material, when not all are: those of the outside of a sheet that is not
        # a rectangle reach the sheet's rim and are held)
        self.holes = [(h, _box([h])) for h in (holes if loose is None else loose)]


class Replayer:
    """Replays cut orders of one set of items cut by cut and says whether a cut would run in material the earlier
    cuts have set loose (:func:`verify_support` worked out faster).

    The cut areas made so far are kept as connected *pieces* (integer paths, simplified by 0.3 mm); a piece of material
    that the cut areas enclose is a hole of such a piece, and is loose (nothing holds it). A new cut area joins only the pieces
    it touches, so a step costs what is near the cut, not the whole sheet. The state before every cut is remembered (it
    shares the pieces that did not change), so an order that only changes late in the sequence is replayed from there.

    A sheet of any other shape than a rectangle (a leftover, sheets welded into one) starts with the outside of it
    (beyond its rim, as :class:`_Frame` has it) as a piece already cut: the material of the sheet is a hole of that
    piece, and such a hole is held as long as it reaches the outer edge of the rim, as :func:`verify_support` judges
    it.  ``slow`` (judged by :func:`verify_support`, which gives no paths of the loose material) is left for a
    sheet whose outline cannot be worked with."""

    def __init__(self, items: dict[str, SeqItem], sheet: BBox | None = None):
        self.items, self.sheet = items, sheet
        all_ = list(items.values())
        self.nothing = not any(it.kerf and it.frees for it in all_)    # (nothing is cut free: nothing can be loose)
        self.slow = False
        if self.nothing:
            return
        frame = _frame(all_, sheet)
        tol = round(0.3 * clip.SCALE)             # (the cut areas are simplified by 0.3 mm: a third of the points, the same answer)
        self.start: list[_Piece] = []             # (the cut areas before the first cut: the outside of a shaped sheet)
        self._big = None
        if frame.inner is not None:
            try:
                self._shaped(frame, all_, tol)
            except (ValueError, TypeError, IndexError):
                self.slow = True                  # (an outline that cannot be worked with: the whole sheet each time)
                return
        else:
            f = frame.bb
            if not all(math.isfinite(v) for v in (f.xmin, f.ymin, f.xmax, f.ymax)):
                self.nothing = True                # (no sheet and no cut areas to go by)
                return
        kerf = {it.key: _lean(clip._clean(it.kerf), tol) for it in all_ if it.kerf}
        solids = {it.key: _lean(clip._clean(it.solid), tol) for it in all_ if it.solid}
        self.kerf = {k: v for k, v in kerf.items() if v}           # (an area that is nothing at this size is no area)
        self.solids = {k: v for k, v in solids.items() if v}
        self.kbox = {k: _box(v) for k, v in self.kerf.items()}
        self.sbox = {k: _box(v) for k, v in self.solids.items()}
        self._skeys = list(self.sbox)
        # the cut areas after a set of cuts, by that set: a union is the same whatever the order of the cuts, and the
        # orders tried one after the other (mending, zones) come back to the same sets again and again
        self._known: dict[tuple, tuple[frozenset, list]] = {}
        self._true: dict[str, tuple] = {}        # (the cut area and the part of a cut as they are, for _sure)
        self._asked: dict[tuple, tuple] = {}     # (what loose_for said: by the cut areas before (kept with it) and the cut)

    def _shaped(self, frame: _Frame, all_: list, tol: int) -> None:
        """The outside of a sheet that is not a rectangle, as the first piece of the cut areas (see the class)."""
        pc_ = clip.pyclipper
        base = _lean(clip._clean(frame.base), tol)
        self._inner = _lean(clip._clean(frame.inner), tol)
        if not base or not self._inner:
            raise ValueError("no outline")
        pts = [q for path in base for q in path] + [q for it in all_ for poly in (it.kerf or []) for q in clip.to_int(poly)]
        m = round(100 * clip.SCALE)
        x0, y0 = min(q[0] for q in pts) - m, min(q[1] for q in pts) - m
        x1, y1 = max(q[0] for q in pts) + m, max(q[1] for q in pts) + m
        self._big = (x0, y0, x1, y1)
        pc = clip.Clipper()
        pc.AddPath([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], pc_.PT_SUBJECT, True)
        pc.AddPaths(base, pc_.PT_CLIP, True)
        self.start = self._pieces(pc.Execute2(pc_.CT_DIFFERENCE, pc_.PFT_NONZERO, pc_.PFT_NONZERO))

    def _held(self, hole: list) -> bool:
        """Whether a hole of the outside piece (material) reaches the outer edge of the rim (it is held)."""
        pc_ = clip.pyclipper
        pc = clip.Clipper()
        pc.AddPath(hole, pc_.PT_SUBJECT, True)
        pc.AddPaths(self._inner, pc_.PT_CLIP, True)
        out = pc.Execute(pc_.CT_DIFFERENCE, pc_.PFT_NONZERO, pc_.PFT_NONZERO)
        return abs(sum(pc_.Area(q) for q in out)) / (clip.SCALE * clip.SCALE) > 1e-6

    def _pieces(self, tree) -> list[_Piece]:
        """The pieces of a union (a polygon tree): every outer boundary with its holes; what lies inside a hole is a
        piece of its own."""
        out: list[_Piece] = []

        def walk(node) -> None:
            for ch in node.Childs:
                if not ch.IsHole:
                    holes = [h.Contour for h in ch.Childs]
                    if self._big is not None and _box([ch.Contour]) == self._big:      # (the outside of the sheet)
                        out.append(_Piece(ch.Contour, holes, [h for h in holes if not self._held(h)]))
                    else:
                        out.append(_Piece(ch.Contour, holes))
                for h in ch.Childs:
                    walk(h)
        walk(tree)
        return out

    def add(self, state: list, key: str) -> list:
        """The cut areas ``state`` with the cut area of ``key`` joined to them."""
        pc_ = clip.pyclipper
        kb = self.kbox[key]
        near = [c for c in state if _meet(c.box, kb)]
        pc = clip.Clipper()
        pc.AddPaths([p for c in near for p in c.paths] + self.kerf[key], pc_.PT_SUBJECT, True)
        tree = pc.Execute2(pc_.CT_UNION, pc_.PFT_NONZERO, pc_.PFT_NONZERO)
        return [c for c in state if not _meet(c.box, kb)] + self._pieces(tree)

    def _exact(self, key: str) -> tuple:
        """The cut area and the part of a cut, not simplified."""
        if key not in self._true:
            it = self.items[key]
            self._true[key] = (clip._clean(it.kerf) if it.kerf else [], clip._clean(it.solid) if it.solid else [])
        return self._true[key]

    def _sure(self, it: SeqItem, loose: list, done) -> bool:
        """Whether the cut of ``it`` really runs in ``loose``. The cut areas are simplified by 0.3 mm: between parts as close
        as the tool is wide that leaves slivers along the edges of a part cut before, as long as the part, that look like
        loose material. So what was found is looked at again with the areas as they are: what lies in loose material by the
        simplified areas was either cut or is loose."""
        pc_ = clip.pyclipper
        kb = self.kbox[it.key]
        pc = clip.Clipper()
        pc.AddPaths(self._exact(it.key)[0], pc_.PT_SUBJECT, True)
        pc.AddPaths(loose, pc_.PT_CLIP, True)
        hit = pc.Execute(pc_.CT_INTERSECTION, pc_.PFT_NONZERO, pc_.PFT_NONZERO)
        mine = ancestors(it, self.items)
        cut = [p for k in done if self._joins(k) and _meet(self.kbox[k], kb) for p in self._exact(k)[0]]
        parts = [q for k in self._skeys if k != it.key and k not in mine and _meet(self.sbox[k], kb)
                 for q in self._exact(k)[1]]
        for sub in (cut, parts):
            if sub and hit:
                pc = clip.Clipper()
                pc.AddPaths(hit, pc_.PT_SUBJECT, True)
                pc.AddPaths(sub, pc_.PT_CLIP, True)
                hit = pc.Execute(pc_.CT_DIFFERENCE, pc_.PFT_NONZERO, pc_.PFT_NONZERO)
        return abs(sum(pc_.Area(q) for q in hit)) / (clip.SCALE * clip.SCALE) > 0.05

    def loose_for(self, it: SeqItem, state: list, done):
        """The loose material (integer paths) that the cut of ``it`` would run in when the cut areas ``state`` (those of
        the cuts ``done``) have been cut before it, or ``None``."""
        if it.key not in self.kerf or not state:
            return None
        pc_ = clip.pyclipper
        kb = self.kbox[it.key]
        loose = [h[::-1] for c in state if _meet(c.box, kb) for h, hb in c.holes if _meet(hb, kb)]
        if not loose:
            return None
        pc = clip.Clipper()
        pc.AddPaths(self.kerf[it.key], pc_.PT_SUBJECT, True)
        pc.AddPaths(loose, pc_.PT_CLIP, True)
        hit = pc.Execute(pc_.CT_INTERSECTION, pc_.PFT_NONZERO, pc_.PFT_NONZERO)
        if not hit:
            return None
        cut = [p for c in state if _meet(c.box, kb) for p in c.paths]      # (what lies in the loose material but was cut already)
        mine = ancestors(it, self.items)
        others = [q for k in self._skeys if k != it.key and k not in mine and _meet(self.sbox[k], kb)
                  for q in self.solids[k]]
        for sub in (cut, others):
            if sub and hit:
                pc = clip.Clipper()
                pc.AddPaths(hit, pc_.PT_SUBJECT, True)
                pc.AddPaths(sub, pc_.PT_CLIP, True)
                hit = pc.Execute(pc_.CT_DIFFERENCE, pc_.PFT_NONZERO, pc_.PFT_NONZERO)
        if abs(sum(pc_.Area(q) for q in hit)) / (clip.SCALE * clip.SCALE) > 0.05 and self._sure(it, loose, done):
            return loose
        return None

    def first_loose(self, order: list[str], snaps: list | None = None, valid: int = 0):
        """``(index, loose paths)`` of the first cut of ``order`` that would run in loose material, or ``None``.

        ``snaps`` (a list, filled in) keeps the cut areas before every cut; those up to index ``valid`` are
        taken as they are (the order is the same up to there), the rest is worked out again."""
        if self.nothing:
            return None
        if self.slow:
            bad = verify_support(order, self.items, self.sheet)
            return (bad[0], []) if bad else None
        snaps = snaps if snaps is not None else []
        if not snaps:
            snaps.append(list(self.start))
            valid = 0
        valid = min(valid, len(snaps) - 1)
        del snaps[valid + 1:]
        state = snaps[valid]
        done = [k for k in order[:valid] if self._joins(k)]
        sig = self._sig(done)
        for i in range(valid, len(order)):
            if i > valid:
                snaps.append(state)
            it = self.items[order[i]]
            asked = (id(state), it.key)           # (the same cut after the same cut areas: the same answer)
            hit = self._asked.get(asked)
            if hit is not None and hit[0] is state:
                loose = hit[1]
            else:
                loose = self.loose_for(it, state, done)
                if len(self._asked) > 200000:
                    self._asked.clear()
                self._asked[asked] = (state, loose)
            if loose is not None:
                return i, [clip.from_int(q) for q in loose]
            if self._joins(it.key):
                done.append(it.key)
                sig = (sig[0] ^ hash(it.key), (sig[1] + hash(it.key)) & 0xFFFFFFFFFFFFFFFF, sig[2] + 1)
                hit = self._known.get(sig)
                if hit is not None and len(hit[0]) == len(done) and hit[0] == frozenset(done):
                    state = hit[1]
                else:
                    state = self.add(state, it.key)
                    if len(self._known) > 20000:
                        self._known.clear()
                    self._known[sig] = (frozenset(done), state)
        return None

    def _joins(self, key: str) -> bool:
        """Whether the cut of ``key`` adds to the cut areas (it frees what it goes round, and it has an area)."""
        return key in self.kerf and self.items[key].frees

    @staticmethod
    def _sig(keys: list[str]) -> tuple[int, int, int]:
        """A key of a set of cuts that can be added to one cut at a time."""
        x = t = 0
        for k in keys:
            h = hash(k)
            x ^= h
            t = (t + h) & 0xFFFFFFFFFFFFFFFF
        return x, t, len(keys)


def first_loose(order: list[str], items: dict[str, SeqItem], sheet: BBox | None = None):
    """``(index, loose paths)`` of the first cut of ``order`` in loose material, or ``None`` (see :class:`Replayer`)."""
    return Replayer(items, sheet).first_loose([k for k in order if k in items])


def is_supported(order: list[str], items: dict[str, SeqItem], sheet: BBox | None = None) -> bool:
    """Whether no cut of ``order`` runs in loose material (see :func:`first_loose`)."""
    return first_loose(order, items, sheet) is None


def _first_difference(a: list[str], b: list[str]) -> int:
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return i
    return min(len(a), len(b))


def mend_loose(order: list[str], items: dict[str, SeqItem], rp: Replayer, tries: int = 30
               ) -> tuple[list[str], list[str], list]:
    """``(order, keys moved, cut areas before every cut)``: a cut that would run in scrap earlier cuts have set loose
    is brought in front of the last of the cuts that close the scrap round it (with what lies inside it), until
    nothing is loose. Gives up (and keeps what it has) when a cut cannot be helped: then the third part is empty."""
    moved: list[str] = []
    snaps: list = []
    valid = 0
    for _ in range(tries):
        found = rp.first_loose(order, snaps, valid)
        if found is None:
            return order, moved, snaps
        i, loose = found
        x = order[i]
        block_keys = {x} | descendants(x, items)
        walls = set(touching([(order[j], items[order[j]].kerf) for j in range(i)
                              if order[j] not in block_keys and items[order[j]].kerf], loose))
        if not walls:
            break
        last = max(j for j in range(i) if order[j] in walls)
        if not rp.slow and len(snaps) > i:
            # the latest place in front of it where its cut is not in loose material (the cut areas before every place
            # are known): in front of the cut that closes the scrap, or earlier when that is loose still
            while last > 0 and rp.loose_for(items[x], snaps[last], order[:last]) is not None:
                last -= 1
        block = [k for k in order if k in block_keys]
        rest = [k for k in order if k not in block_keys]
        at = rest.index(order[last])
        new = rest[:at] + block + rest[at:]
        new, _ = repair(new, items)
        if new == order:
            break
        valid = _first_difference(order, new)
        order = new
        moved.append(x)
    return order, moved, []


def fix_loose(order: list[str], items: dict[str, SeqItem], sheet: BBox | None = None,
              tries: int = 30) -> tuple[list[str], list[str]]:
    """``(order, keys moved)`` with nothing loose where that can be had (see :func:`mend_loose`)."""
    new, moved, _ = mend_loose(order, items, Replayer(items, sheet), tries)
    return new, moved


def verify_support(order: list[str], items: dict[str, SeqItem], sheet: BBox | None = None) -> list[int]:
    """Indices of cuts that would run in material earlier cuts have already set free.

    Replays the order: after every freeing cut its area is removed from the sheet
    and each following cut must stay in material connected to the sheet frame.
    Running into another part's material is gouging (see :func:`gouges`), not
    a question of order, and is not counted here.
    """
    seq = [items[k] for k in order if k in items]
    frame = _frame(seq, sheet)
    union: list = []
    bad = []
    for i, it in enumerate(seq):
        if it.kerf and union:
            loose = _detached(union, frame)
            if loose:
                mine = ancestors(it, items)
                others = [p for o in seq if o.solid and o is not it and o.key not in mine for p in o.solid]
                hit = clip.boolean(it.kerf, loose, "intersection")
                if others and hit:
                    hit = clip.boolean(hit, others, "difference")
                if abs(clip.area(hit)) > 0.05:
                    bad.append(i)
        if it.frees and it.kerf:
            union = clip.union(union + it.kerf)
    return bad
