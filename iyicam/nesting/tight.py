"""Tightening a layout with fine angles: steps of every size together, and edges laid flush.

Trying every part at every angle of a fine step on every layout does not end: 5 degree steps are 72 angles, and each is a new
no-fit polygon against every part already there. So the layouts are made with the few plain angles (:func:`split`), and the
fine ones are used here, where they pay: a few neighbouring parts are taken out of the layout and put back, each at some
angles picked for it:

* its plain angles and the one it had,
* the next finer steps round the one it had,
* angles that lay one of its long edges **flush** against an edge of the plate or of a part beside it, which no fixed step hits
  (only when any angle is allowed: ``NestSettings.flush``),
* some of the others at random.

Most of those angles are of no use, and an exact place costs many no-fit polygons, so a **sieve** comes first: the part at
every angle and what lies there as small bitmaps, all places at once (a correlation), in about a millisecond an angle. Only
the angles that promise most are then placed exactly; the bitmaps never decide whether something fits.

What is better is kept. With several plates (or parts that found no place) parts of the last one are put into the gaps of the
ones before it as well, so that plates run empty. It can be stopped at any time and has a whole layout then.
"""
from __future__ import annotations

import math
import time

import numpy as np

from ..core import clip

MANY = 8             # up to this many angles every layout tries them all
GRID = 90.0          # pixels across the window the sieve looks at
EXACT = 1            # angles placed exactly, of those the sieve liked
OWN_TIME = 20.0      # seconds the tightening has at least (a limit of a second would leave it nothing)
COMBINED = (90.0, 45.0, 15.0, 5.0, 1.0)
CACHE_MOST = 30000   # no-fit polygons kept turned; then they are turned again


class OutOfTime(Exception):
    """The time limit passed in the middle of a layout: what was there before stays."""


def combined_angles(steps) -> list[float]:
    """The angles of several steps together, each once: those of the coarse steps first."""
    out: dict[float, None] = {}
    for step in sorted({float(s) for s in steps if float(s) > 0}, reverse=True):
        for k in range(max(1, int(round(360.0 / step)))):
            out.setdefault(round(k * step % 360.0, 6))
    return list(out) or [0.0]


def split(angles: list[float]) -> tuple[list[float], list[float]]:
    """``(plain, fine)``: the angles every layout tries and those left to the tightening."""
    angles = list(dict.fromkeys(round(float(a) % 360.0, 6) for a in angles))
    if len(angles) <= MANY:
        return angles, []
    plain = [a for a in angles if abs((a + 45.0) % 90.0 - 45.0) < 1e-6]
    if not plain:
        by = sorted(angles, key=lambda a: (abs((a + 45.0) % 90.0 - 45.0), a))
        plain = by[:4]
    keep = set(plain)
    return plain, sorted(a for a in angles if a not in keep)


def long_edges(polys, most: int = 5) -> list[float]:
    """The directions (degrees) of the long straight edges of an outline, the longest first."""
    xs = [x for p in polys for x, _ in p]
    ys = [y for p in polys for _, y in p]
    if not xs:
        return []
    size = max(max(xs) - min(xs), max(ys) - min(ys))
    found: list[list[float]] = []                     # [direction, length]
    for p in polys:
        for (ax, ay), (bx, by) in zip(p, p[1:] + p[:1]):
            ln = math.hypot(bx - ax, by - ay)
            if ln < 0.06 * size:
                continue
            d = math.degrees(math.atan2(by - ay, bx - ax)) % 360.0
            for f in found:
                if abs((f[0] - d + 180.0) % 360.0 - 180.0) < 0.3:
                    f[1] += ln
                    break
            else:
                found.append([d, ln])
    found.sort(key=lambda f: -f[1])
    return [round(d, 3) for d, ln in found[:most] if ln >= 0.12 * size]


def _round(polys) -> bool:
    """Whether the outline is a circle (turning it changes nothing)."""
    pts = [q for p in polys for q in p]
    if len(polys) != 1 or len(pts) < 16:
        return False
    cx = (min(x for x, _ in pts) + max(x for x, _ in pts)) / 2
    cy = (min(y for _, y in pts) + max(y for _, y in pts)) / 2
    r = [math.hypot(x - cx, y - cy) for x, y in pts]
    return max(r) - min(r) < 0.004 * max(r) + 0.1


def fill(polys: list, x0: float, y0: float, px: float, w: int, h: int) -> np.ndarray:
    """The polygons (arrays n x 2, even-odd) as a bitmap of ``h`` rows and ``w`` columns: a pixel is set when its middle is in."""
    diff = np.zeros(h * (w + 1))
    ys = y0 + (np.arange(h) + 0.5) * px
    for p in polys:
        ax, ay = p[:, 0], p[:, 1]
        bx, by = np.roll(ax, -1), np.roll(ay, -1)
        up = ay != by
        ax, ay, bx, by = ax[up], ay[up], bx[up], by[up]
        row, e = np.nonzero(np.minimum(ay, by)[None, :] <= ys[:, None])
        on = ys[row] < np.maximum(ay, by)[e]
        row, e = row[on], e[on]
        if not len(row):
            continue
        x = ax[e] + (ys[row] - ay[e]) * (bx[e] - ax[e]) / (by[e] - ay[e])
        col = np.clip(np.ceil((x - x0) / px - 0.5), 0, w).astype(np.int64)
        diff += np.bincount(row * (w + 1) + col, minlength=len(diff))
    return (np.cumsum(diff.reshape(h, w + 1), axis=1)[:, :w].astype(np.int64) & 1).astype(np.float32)


_SMOOTH = sorted(2 ** a * 3 ** b * 5 ** c for a in range(1, 12) for b in range(4) for c in range(3) if 2 ** a * 3 ** b * 5 ** c <= 4096)


def _smooth(n: int) -> int:
    """The next size a Fourier transform is quick at."""
    return next((s for s in _SMOOTH if s >= n), n)


class _Looks:
    """What the keys of a place need of a part at an angle (``Nester._keys``)."""
    __slots__ = ("bbox",)

    def __init__(self, bbox):
        self.bbox = bbox


class Tightener:
    """The tightening of one layout after the other with the same nester. ``tilt`` / ``relief``: squeezing in, every part that
    may be tilted also up to ``tilt`` degrees off its angles, and ``relief`` mm closer to the edge of the plate."""

    def __init__(self, n, rng, tilt: float = 0.0, step: float = 1.0, relief: float = 0.0):
        self.n, self.rng, self.tilt, self.relief = n, rng, tilt, relief
        self.fine: list[list[float]] = []
        for si, sh in enumerate(n.shapes):
            fine = list(n.fine[si])
            if tilt > 0 and sh.tilt and n.angles[si]:
                have = set(n.angles[si]) | set(fine)
                k = 1
                while k * step <= tilt + 1e-9 and k <= 360:
                    for a in n.angles[si]:
                        for s in (1, -1):
                            b = round((a + s * k * step) % 360.0, 6)
                            if b not in have:
                                have.add(b)
                                fine.append(b)
                    k += 1
                fine.sort()
            c = n.cls[si]
            self.fine.append([] if c >= 0 and _round(n._grown[c]) else fine)
        self.edges: dict[int, list[float]] = {}
        self._possible: dict[int, bool] = {}
        self._pts = [[np.asarray(p, dtype=float).reshape(-1, 2) * clip.SCALE for p in g] for g in n._grown]
        self._plates: dict[int, list] = {}

    # -- angles --------------------------------------------------------------------------
    def _edges(self, c: int) -> list[float]:
        e = self.edges.get(c)
        if e is None:
            e = self.edges[c] = long_edges(self.n._grown[c])
        return e

    def _allowed(self, si: int, a: float) -> bool:
        """A flush angle: any when the settings let the part turn freely, else within the tilt."""
        n = self.n
        if n.free_turn(si):
            return True
        if self.tilt <= 0 or not n.shapes[si].tilt:
            return False
        return any(abs((a - b + 180.0) % 360.0 - 180.0) <= self.tilt for b in n.angles[si])

    def angles(self, si: int, cur: float | None, near: list) -> list[float]:
        n, rng, fine = self.n, self.rng, self.fine[si]
        plain = n.angles[si]
        out = list(plain)
        if cur is not None:
            out.append(cur)
        if fine:
            if cur is not None and rng.random() < 0.7:            # (the finer steps round the angle it has)
                by = sorted(fine, key=lambda a: abs((a - cur + 180.0) % 360.0 - 180.0))[:8]
                out += rng.sample(by, min(4, len(by)))
            out += rng.sample(fine, min(4, len(fine)))
        mine = self._edges(n.cls[si]) if (fine or n.free_turn(si)) else []
        if mine:
            for _ in range(6):
                d = mine[min(len(mine) - 1, int(rng.expovariate(1.2)))]
                other = rng.choice(near) if near and rng.random() < 0.7 else None
                e = self._edges(other[0]) if other is not None else None
                # (two edges lie flush when they run opposite ways; an edge of the plate has the part on its left)
                a = other[1] + e[min(len(e) - 1, int(rng.expovariate(1.2)))] + 180.0 - d if e else rng.choice((0.0, 90.0, 180.0, 270.0)) - d
                a = round(a % 360.0, 3)
                if self._allowed(si, a):
                    out.append(a)
        return list(dict.fromkeys(out))

    def possible(self, si: int) -> bool:
        """Whether a part fits on some plate at all, at one of its angles."""
        hit = self._possible.get(si)
        if hit is None:
            n = self.n
            some = n.angles[si] + self.fine[si][::max(1, len(self.fine[si]) // 24)]
            hit = self._possible[si] = any(b.usable and n._feasible(self._box(b), n.cls[si], a) for b in n.boxes for a in some)
        return hit

    # -- placing -------------------------------------------------------------------------
    def _box(self, box):
        return self.n._relieved(box, self.relief) if self.relief > 0 else box

    def _material(self, box) -> list:
        """The usable area of a plate (units), even-odd: the plate without what is fixed on it."""
        got = self._plates.get(box.index)
        if got is None:
            r = box.rect or box.plate
            got = [np.array([(r[0], r[1]), (r[2], r[1]), (r[2], r[3]), (r[0], r[3])], dtype=float)] if r else []
            got += [np.asarray(p, dtype=float) for p in box.paths] if box.rect is None and box.plate is None else []
            fixed = [] if box.plate is None else [[np.asarray(q, dtype=float).reshape(-1, 2) * clip.SCALE for q in [o, *rooms]]
                                                   for o, rooms in box.obstacles]
            got = self._plates[box.index] = [got, fixed]
        return got

    def sieve(self, box, placed: list, si: int, angs: list[float], window, used) -> list[float]:
        """The angles that promise a place, the best first (see above)."""
        n = self.n
        bb = box.bbox if box.bbox is not None else box.plate
        x0, y0, x1, y1 = bb
        if window is not None:
            x0, y0, x1, y1 = max(x0, window[0]), max(y0, window[1]), min(x1, window[2]), min(y1, window[3])
        if x1 - x0 < 1 or y1 - y0 < 1:
            return []
        px = max(clip.SCALE * 0.5, max(x1 - x0, y1 - y0) / (GRID if window is not None else 2.0 * GRID))
        w, h = int((x1 - x0) / px) + 1, int((y1 - y0) / px) + 1
        plate, fixed = self._material(box)
        taken = np.float32(1.0) - fill(plate, x0, y0, px, w, h)
        for polys in fixed:
            taken = np.maximum(taken, fill(polys, x0, y0, px, w, h))
        for c, a, x, y in placed:
            b = n._variant(c, a).bbox
            if x + b[2] < x0 or x + b[0] > x1 or y + b[3] < y0 or y + b[1] > y1:
                continue
            j0, j1 = max(0, int((y + b[1] - y0) / px)), min(h, int((y + b[3] - y0) / px) + 2)
            i0, i1 = max(0, int((x + b[0] - x0) / px)), min(w, int((x + b[2] - x0) / px) + 2)
            if j1 <= j0 or i1 <= i0:
                continue
            polys = [np.asarray(p, dtype=float) + (x, y) for p in n._variant(c, a).solid]
            part = taken[j0:j1, i0:i1]
            np.maximum(part, fill(polys, x0 + i0 * px, y0 + j0 * px, px, i1 - i0, j1 - j0), out=part)
        size = (_smooth(h), _smooth(w))
        F = np.fft.rfft2(taken, size)
        found = []
        c = n.cls[si]
        for a in angs:
            r = math.radians(a)
            rot = np.array([[math.cos(r), math.sin(r)], [-math.sin(r), math.cos(r)]])
            pts = [p @ rot for p in self._pts[c]]
            lo = np.min([p.min(axis=0) for p in pts], axis=0)
            hi = np.max([p.max(axis=0) for p in pts], axis=0)
            pw, ph = int(math.ceil((hi[0] - lo[0]) / px)), int(math.ceil((hi[1] - lo[1]) / px))
            if pw > w + 1 or ph > h + 1:
                continue
            pw, ph = min(pw, w), min(ph, h)
            m = fill(pts, lo[0], lo[1], px, pw, ph)
            over = np.fft.irfft2(F * np.conj(np.fft.rfft2(m, size)), size)[:h - ph + 1, :w - pw + 1]
            # (a pixel or two of its rim may lie over another part: the bitmaps are only that fine)
            js, is_ = np.nonzero(over < 0.5 + 0.12 * (pw + ph))
            if not len(js):
                continue
            V = np.stack([x0 + is_ * px - lo[0], y0 + js * px - lo[1]], axis=1)
            k1, k2 = n._keys(V, _Looks((lo[0], lo[1], hi[0], hi[1])), used)
            q = np.round(k1 / (px if n.gravity != "compact" else px * max(hi[0] - lo[0], hi[1] - lo[1])))
            i = np.lexsort((k2, q))[0]
            found.append((float(k1[i]), float(k2[i]), a))
        found.sort()
        return [a for _, _, a in found]

    def _put(self, box, items: list, part: tuple, near: list, window=None):
        """``items`` with ``part`` (shape, copy, angle it had or None) placed where it fits best, or None."""
        n = self.n
        si, ci, cur = part
        placed = [(c, a, x, y) for _, _, c, a, x, y in items]
        cand = self.place(self._box(box), placed, si, n._bbox_of(items) if items else None, self.angles(si, cur, near), window)
        if cand is None:
            return None
        _, a, x, y = cand
        return items + [(si, ci, n.cls[si], a, x, y)]

    def place(self, box, placed: list, si: int, used, angs: list[float], window=None):
        """The best place of a part over the angles that promise most, ``(score, angle, x, y)``, or None."""
        n = self.n
        if len(angs) > 3:
            angs = self.sieve(box, placed, si, angs, window, used)
        cand, left = None, EXACT
        for a in angs[:4]:
            got = n._best_at_angle(box, placed, n.cls[si], a, used, window)
            if got is not None:
                cand = got if cand is None or got[0] < cand[0] else cand
                left -= 1
                if not left:
                    break
        return cand

    def layout(self, order: list, gravity: str, plates=None):
        """A whole layout in this order, every part at the best of many of its angles (the sieve looks at them all)."""
        n, rng = self.n, self.rng

        def try_sheet(box, placed, si, used, angles=None, window=None):
            angs = self.angles(si, None, [(p[0], p[1]) for p in rng.sample(placed, min(4, len(placed)))])
            if self.fine[si]:
                angs = list(dict.fromkeys(angs + rng.sample(self.fine[si], min(20, len(self.fine[si])))))
            return self.place(self._box(box), placed, si, used, angs)
        n._try_sheet = try_sheet
        try:
            return n.run_order(order, None, n.cancel, gravity=gravity, plates=plates)
        finally:
            del n._try_sheet

    # -- the search ----------------------------------------------------------------------
    def run(self, res, deadline: float | None, patience: int, trials: int = 0) -> int:
        """Tighten ``res`` in place until ``deadline`` (or ``trials`` without one) or until ``patience`` tries in a row brought
        nothing; the number of changes kept."""
        n, rng = self.n, self.rng
        if not res.layout or not res.used or n.st.arrange != "free":
            return 0
        axis = n.growth_axis()
        boxes = [n.boxes[i] for i in res.stock]
        plates = [list(p) for p in res.layout]
        out: list[tuple[int, int]] = [p for p in res.unplaced if self.possible(p[0])]
        never = [p for p in res.unplaced if not self.possible(p[0])]      # (too big for every plate: not tried again and again)
        gravs = {1: ("bottom", "bottom_far"), 0: ("left", "left_far")}.get(axis, ("compact", "bottom_far", "left_far"))

        def area(its) -> float:
            return sum(n.areas[it[0]] for it in its)

        def centre(it):
            b = n._variant(it[2], it[3]).bbox
            return it[4] + (b[0] + b[2]) / 2, it[5] + (b[1] + b[3]) / 2

        def cost(its):
            if not its:
                return (0.0, 0.0), 0.0
            pot = 0.0
            for it in its:
                cx, cy = centre(it)
                pot += n.areas[it[0]] * (cy if axis == 1 else cx if axis == 0 else cx + cy)
            return n._extent_cost(*n._bbox_of(its)), pot

        def better(new, cur) -> bool:
            (n0, n1), np_ = new
            (c0, c1), cp = cur
            if abs(n0 - c0) > 1.0:
                return n0 < c0
            if abs(n1 - c1) > 1.0:
                return n1 < c1
            return np_ < cp * (1 - 1e-6)

        def refill(box, rest: list, parts: list, near_at, window, over: list | None = None) -> list | None:
            """``rest`` with all ``parts`` put back, or None when one finds no place (those go to ``over`` when it is given)."""
            n.gravity = rng.choice(gravs)
            its = rest
            for p in parts:
                near = [(it[2], it[3]) for it in sorted(its, key=lambda it: math.dist(centre(it), near_at))[:5]] if its else []
                more = self._put(box, its, p, near, window)
                if more is None:
                    if over is None:
                        return None
                    over.append(p)
                    continue
                its = more
            return its

        costs = [cost(p) for p in plates]
        kept = fails = t = dry = 0                    # dry: tries in a row that brought no part into a plate before the last
        saved, until = n.gravity, n.until
        if deadline is not None:
            n.until = deadline if until is None else min(deadline, until)
        try:
            while fails < patience and (deadline is not None or t < trials):
                t += 1
                if n.enough is not None and n.enough():
                    break
                n._check()
                if len(n._nfp_np_cache) > CACHE_MOST:
                    n._nfp_cache.clear()
                    n._nfp_np_cache.clear()
                last = len(plates) - 1
                spare = bool(out) or last > 0
                k = last
                if spare and rng.random() < max(0.25, 0.85 * 0.985 ** dry):
                    k = rng.randrange(last + 1) if out else rng.randrange(last)
                its, box = plates[k], boxes[k]
                # what comes out: the parts at the far end, or a part and the ones beside it
                taken: list = []
                at = (0.0, 0.0)
                if its:
                    bb = n._bbox_of(its)
                    if k == last and rng.random() < 0.4:
                        tol = 0.02 * max(bb[2] - bb[0], bb[3] - bb[1])

                        def far(it):
                            b = n._variant(it[2], it[3]).bbox
                            return (axis != 0 and it[5] + b[3] >= bb[3] - tol) or (axis != 1 and it[4] + b[2] >= bb[2] - tol)
                        pool = [it for it in its if far(it)] or its
                        taken = rng.sample(pool, min(rng.choice((1, 1, 2, 3)), len(pool)))
                        at = centre(taken[0])
                    else:
                        at = centre(rng.choice(its))
                        near = sorted(its, key=lambda it: math.dist(centre(it), at))
                        taken = near[:rng.choice((1, 2, 2, 3, 4) if k == last and not out else (0, 1, 1, 2, 3))]
                gone = {id(it) for it in taken}
                rest = [it for it in its if id(it) not in gone]
                back = [(it[0], it[1], it[3]) for it in taken]
                # what comes in: parts that found no place, or parts of the last plate
                new: list = []
                src = None
                if spare and (out or k < last):
                    dry += 1
                if spare and (out or k < last) and (not taken or rng.random() < 0.7):
                    room = box.free - area(rest) - sum(n.areas[p[0]] for p in back)
                    if out:
                        pool_in = [(si, ci, None) for si, ci in out if n.angles[si]]
                    else:
                        src = last if rng.random() < 0.8 or last - k < 2 else rng.randrange(k + 1, last + 1)
                        pool_in = [(it[0], it[1], it[3]) for it in plates[src]]
                    swap = rng.random() < 0.5
                    if swap:                        # (a bigger one in, smaller ones out)
                        room += sum(n.areas[p[0]] for p in back)
                    pool_in = [p for p in pool_in if n.areas[p[0]] <= room + 1e-6]
                    if pool_in:
                        new = rng.sample(pool_in, min(rng.choice((1, 1, 2)), len(pool_in)))
                        if sum(n.areas[p[0]] for p in new) > room:
                            new = new[:1]
                        if swap and back:
                            new.sort(key=lambda p: -n.areas[p[0]])
                if not new and not taken:
                    fails += 1
                    continue
                parts = back + new
                if rng.random() < 0.7:
                    parts.sort(key=lambda p: -n.areas[p[0]])
                else:
                    rng.shuffle(parts)
                # (mostly only where the parts came out and a little round it: the parts far away need not be looked at)
                window = None
                if taken and rng.random() < 0.8:
                    w = n._bbox_of(taken)
                    grow = rng.choice((0.1, 0.25, 0.5)) * max(w[2] - w[0], w[3] - w[1])
                    window = (w[0] - grow, w[1] - grow, w[2] + grow, w[3] + grow)
                over: list = []
                made = refill(box, rest, parts, at, window, over if new else None)
                if new and over:
                    # what found no place any more goes where the new ones came from, when the plate is fuller for it
                    fell = {(p[0], p[1]) for p in over}
                    new = [p for p in new if (p[0], p[1]) not in fell]
                    over = [p for p in over if any((p[0], p[1]) == (b[0], b[1]) for b in back)]
                    if made is None or not new or (over and area(made) <= area(its) + 1e-6):
                        made = None
                    elif over and src is not None:
                        ids = {(p[0], p[1]) for p in new}
                        theirs = refill(boxes[src], [it for it in plates[src] if (it[0], it[1]) not in ids], over, (0.0, 0.0), None)
                        if theirs is None:
                            made = None
                        else:
                            plates[src] = theirs
                    elif over:
                        out += [(p[0], p[1]) for p in over]
                if made is None:
                    fails += 1
                    continue
                if new:
                    ids = {(p[0], p[1]) for p in new}
                    plates[k], costs[k] = made, cost(made)
                    if out:
                        out = [p for p in out if p not in ids]
                    else:
                        plates[src] = [it for it in plates[src] if (it[0], it[1]) not in ids]
                        costs[src] = cost(plates[src])
                        if not plates[src]:                       # (a plate saved)
                            del plates[src], boxes[src], costs[src]
                    kept, fails, dry = kept + 1, 0, 0
                    continue
                c = cost(made)
                if better(c, costs[k]):
                    plates[k], costs[k], kept, fails = made, c, kept + 1, 0
                else:
                    fails += 1
        except OutOfTime:
            pass
        finally:
            n.gravity, n.until = saved, until
        if kept:
            self._store(res, plates, boxes, never + out)
        return kept

    def _store(self, res, plates: list, boxes: list, out: list) -> None:
        n = self.n
        res.layout = plates
        res.used = [tuple(v / clip.SCALE for v in n._bbox_of(p)) for p in plates]
        res.unplaced = out
        res.sheets = len(plates)
        res.stock = [b.index for b in boxes]
        seen: dict[int, int] = {}
        res.units = []
        for b in boxes:
            res.units.append(seen.get(b.index, 0))
            seen[b.index] = seen.get(b.index, 0) + 1
        res.placements = [n._placement(si, ci, k, a, x, y) for k, p in enumerate(plates) for si, ci, _, a, x, y in p]
        res.utilization = [sum(n.areas[it[0]] for it in p) / b.free if b.free > 0 else 0.0 for p, b in zip(plates, boxes)]
        res.recipe = tuple(res.stock) if res.recipe is not None else None
        res.squeezed = self.squeezed(plates, boxes) if (self.tilt > 0 or self.relief > 0) else []

    def squeezed(self, plates: list, boxes: list) -> list:
        """Which parts of a layout only lie as they do because they were squeezed in."""
        from .nest import Squeeze
        n, got = self.n, []
        for k, (p, box) in enumerate(zip(plates, boxes)):
            for si, ci, c, a, x, y in p:
                tilt = 0.0
                if not n.free_turn(si):
                    tilt = min((((a - b + 180.0) % 360.0) - 180.0 for b in n.angles[si] + n.fine[si]), key=abs)
                relief = 0.0
                if self.relief > 0:
                    v = n._variant(c, a)
                    if box.rect is not None:
                        x0, y0, x1, y1 = box.rect
                        b = v.bbox
                        over = max(x0 - x - b[0], y0 - y - b[1], x + b[2] - x1, y + b[3] - y1) / clip.SCALE
                        relief = min(self.relief, math.ceil(over * 10.0 - 1e-6) / 10.0) if over > 0.005 else 0.0
                    elif not n._inside(box, v, x, y):
                        relief = self.relief
                if abs(tilt) > 1e-6 or relief > 0:
                    got.append(Squeeze(si, ci, k, round(tilt, 3), relief))
        return got


def layout_of(n, res) -> list[list[tuple]]:
    """The parts of a layout made another way (``rects.py``) as the tightening takes them, plate by plate."""
    plates: list[list[tuple]] = [[] for _ in range(res.sheets)]
    for p in res.placements:
        mx, my = n.offset[p.shape]
        ca, sa = math.cos(math.radians(p.angle)), math.sin(math.radians(p.angle))
        plates[p.sheet].append((p.shape, p.copy, n.cls[p.shape], round(p.angle % 360.0, 6), round((p.x + mx * ca - my * sa) * clip.SCALE),
                                round((p.y + mx * sa + my * ca) * clip.SCALE)))
    return plates


def copied(res):
    """A layout of its own (the tightening changes it in place)."""
    from dataclasses import replace
    return replace(res, placements=list(res.placements), unplaced=list(res.unplaced), utilization=list(res.utilization),
                   stock=list(res.stock), units=list(res.units), squeezed=list(res.squeezed), used=list(res.used),
                   layout=[list(p) for p in res.layout], notes=list(res.notes), mixes=dict(res.mixes), suggestion=None)


DULL = 4                 # so many rounds without a better layout and the search ends before its time


def round_time(count: int) -> float:
    """Seconds of a round of the search for ``count`` parts: a few whole layouts of them, tightened."""
    return max(min(6.0, 0.6 * count), 0.018 * count * count)


def search(n, best, order, grav, gravs, rng, deadline, tries: int, fresh: bool = False, tilt: float = 0.0, relief: float = 0.0):
    """``best`` tightened, then other layouts made (the order shaken up, every part with some of its fine angles) and
    tightened, until ``deadline``; the best. ``fresh``: start with another layout (one of several searches at once).
    It ends before when nothing better came for a while. Returns ``(layout, order, gravity)``; the layout given is not changed."""
    st = n.st
    gained = time.perf_counter()
    tg = Tightener(n, rng, tilt, st.squeeze_step or 1.0, relief)
    count = max(1, len(order))
    until = n.until
    far = [g for g in gravs if g.endswith("_far")] or (["compact"] if n.growth_axis() is None else gravs)
    first = True
    bq = n.quality(best)
    try:
        while True:
            if first and not fresh:
                r, o, g = copied(best), order, grav
            else:
                # (the best order, or the biggest first by one measure or another, shaken a little)
                o = list(order) if rng.random() < 0.35 else n.order_by(rng.choice(("area", "area", "height", "width", "side", "perimeter")))
                for _ in range(rng.randint(0, max(1, len(o) // 4))):
                    i = rng.randrange(len(o))
                    j = min(len(o) - 1, i + rng.randint(1, 4))
                    o[i], o[j] = o[j], o[i]
                g = rng.choice(far) if rng.random() < 0.8 else rng.choice(gravs)
                n.until = deadline
                try:
                    r = tg.layout(o, g, best.recipe)
                finally:
                    n.until = until
            q = n.quality(r)
            # (a layout takes a second or a few, tightening it many: only one that is nearly as good as the best is worth it)
            if first or q < bq or (q[:3] == bq[:3] and q[4] <= bq[4] * (1.04 if r.sheets == 1 else 1.3)):
                tg.run(r, deadline, 40 + 5 * count, trials=min(12 * tries, 20 * count))
                q = n.quality(r)
            first = False
            if q < bq:
                best, bq, order, grav = r, q, o, g
                gained = time.perf_counter()
            if time.perf_counter() - gained > DULL * round_time(count):
                break
            if deadline is None or time.perf_counter() >= deadline or len(order) < 2 or (n.enough is not None and n.enough()):
                break
    except OutOfTime:
        pass
    finally:
        n.until = until
    return best, order, grav
