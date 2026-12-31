"""Fewer and cheaper plates: after the first layouts, the parts on fewer plates or on a cheaper mix of the sizes.

A layout fills one plate after the other, the biggest parts first. That leaves two kinds of waste no polishing of the last
plate takes back:

* **a plate for what was left over.** A long thin part comes late (its area is small), finds no room and gets a plate of its
  own, though everything fits when the others are laid *round it*. So the parts that were left over go to the front and
  the same plates less one are filled again; who is left over then goes to the front next, and so on.
* **the wrong sizes.** With several sizes in the stock, one size is filled until it is used up. The cheapest answer is often
  a mix (one 150 x 300 and one 100 x 200 instead of four 100 x 200). With the order of the plates ``best`` every mix of the
  sizes that costs less than what was found is listed (cost: the area of its plates, leftovers are free), those with too
  little room for the parts are left out, and the promising ones are really laid out.

A *recipe* is the plates of one layout in the order they are filled (container indices, one entry per plate).
"""
from __future__ import annotations

import math
import random
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable

GIVE_UP = 12        # layouts of a recipe that did not take everything, then it is left alone
CLOSE = 0.05        # ... four times as many when it was this near (the part of the parts' area that was left over)
BATCH = 4           # recipes (or orders of one) laid out in a round: the same number whatever the processors
MOST = 4000         # recipes listed at most
OWN_TIME = 10.0     # seconds the search has at least, also when the first layouts used the time limit up


@dataclass
class Recipe:
    plates: tuple[int, ...]
    cost: float
    room: float                    # free area of its plates
    order: list = field(default_factory=list)
    fails: int = 0
    left: float = math.inf         # area of the parts that were left over at best
    weight: Counter = field(default_factory=Counter)      # how often a part was left over


def cost_of(n, plates) -> float:
    return sum(n.boxes[i].material for i in plates if not n.boxes[i].c.leftover)


def _placeable(n, items) -> list:
    """The items that fit on some plate at all (the others are left over by every recipe)."""
    ok: dict[int, bool] = {}
    for si, _c in items:
        if si not in ok:
            ok[si] = bool(n.angles[si]) and any(n._try_sheet(b, [], si, None) is not None for b in n.boxes if b.usable)
    return [it for it in items if ok[it[0]]]


def _density(n, res) -> float:
    """How full the plates that are full are, 0..1 (the last one is not)."""
    full = res.utilization[:-1] or res.utilization
    return max(full) if full else 0.0


def recipes(n, res, area: float) -> list[Recipe]:
    """The plates worth trying instead of those of ``res``: with the order ``best`` every cheaper mix of the sizes (as cheap
    with fewer plates too), else, and always, its own plates without the last one."""
    out: dict[tuple, Recipe] = {}
    now = (cost_of(n, res.stock), len(res.stock))

    def same(i: int) -> tuple:
        """Plates that are as good as one another (a blank sheet of the project and a stock plate of its size)."""
        b = n.boxes[i]
        if b.rect is None or b.c.obstacles or b.c.leftover:
            return (1, i)
        return (0, *(round(v, 3) for v in b.rect))

    def add(plates) -> None:
        plates = tuple(plates)
        key = tuple(sorted(map(same, plates)))
        cost = cost_of(n, plates)
        if plates and key not in out and ((cost, len(plates)) < (now[0] - 1e-6, 0) or
                                          (cost <= now[0] + 1e-6 and len(plates) < now[1])):
            out[key] = Recipe(plates, cost, sum(n.boxes[i].free for i in plates))

    if len(res.stock) > 1:
        add(res.stock[:-1])
    if n.st.stock_order != "best":
        return list(out.values())
    lead = [i for i in res.stock if n.boxes[i].c.leftover]
    sizes = sorted((b for b in n.boxes if b.usable and not b.c.leftover and not b.c.reserve), key=lambda b: (-b.free, b.index))
    if not sizes:
        return list(out.values())
    room0 = sum(n.boxes[i].free for i in lead)
    # (of a big job the first plates stay as they are: what is left to choose is the mix of the last ones)
    body = [i for i in res.stock if not n.boxes[i].c.leftover]
    smallest = min(b.material for b in sizes)
    kept: list[int] = []
    while len(sizes) > 1 and body and not n.boxes[body[0]].c.reserve and \
            math.comb(int(cost_of(n, body) / smallest) + len(sizes), len(sizes)) > MOST:
        kept.append(body.pop(0))
    used = Counter(kept)
    left_to_spend = now[0] - cost_of(n, kept)
    base_room = room0 + sum(n.boxes[i].free for i in kept)

    def go(k: int, chosen: list[int], spent: float, room: float) -> None:
        if len(out) >= MOST:
            return
        if k == len(sizes):
            if chosen and base_room + room >= area:
                add(lead + kept + chosen)
            return
        b = sizes[k]
        most = int((left_to_spend - spent + 1e-6) / b.material)
        if b.c.quantity > 0:
            most = min(most, b.c.quantity - used[b.index])
        for c in range(max(0, most), -1, -1):
            go(k + 1, chosen + [b.index] * c, spent + c * b.material, room + c * b.free)

    go(0, [], 0.0, 0.0)
    return list(out.values())


def _pick(pool: list[Recipe], area: float, density: float, now: float) -> Recipe:
    """The recipe to try next: what it saves, times how likely it takes everything (how full its plates would have to be
    against how full they were), less after every layout that did not."""
    def worth(r: Recipe) -> tuple:
        need = area / r.room if r.room > 0 else 9.0
        p = 1.0 / (1.0 + math.exp(min(50.0, (need - density) / 0.04)))
        close = 1.0 if math.isinf(r.left) else 0.3 + 0.7 * max(0.0, 1.0 - 8.0 * r.left / max(area, 1e-9))
        return max(now - r.cost, 0.02 * now) * p * close * 0.8 ** r.fails, -r.cost
    return max(pool, key=worth)


def improve(n, best, order, grav, gravs, rng: random.Random, deadline: float | None, most: int,
            run: Callable | None = None, progress: Callable | None = None, first=None):
    """``(best, order, gravity)`` after the search for fewer / cheaper plates. ``run(jobs)`` lays out ``[(order, gravity,
    plates)]`` (on the helpers; ``None``: here); ``most``: layouts tried at most; ``first``: another layout to start from,
    ``(layout, its order)`` (the plain one: what the best one left over is not always what is hard to place). The layouts
    that took everything are noted in ``best.mixes`` as ``{plates: cost}``."""
    from . import rects
    mixes = dict(best.mixes)
    can = _placeable(n, [it for it in order])
    cannot = set(order) - set(can)
    if not can:
        return best, order, grav
    area = sum(n.areas[si] for si, _ in can)

    def whole(r) -> bool:
        return cannot.issuperset(r.unplaced)

    def last_of(r) -> list:
        """The parts that were left for the last plate."""
        k = len(r.stock) - 1
        return [(p.shape, p.copy) for p in r.placements if p.sheet == k] if k > 0 else []

    def done_with(r: Recipe) -> bool:
        return r.fails >= GIVE_UP * (4 if r.left <= CLOSE * area else 1)

    if not whole(best):                        # (the stock was not enough: the same plates, those left over first)
        pool = [Recipe(tuple(best.stock), cost_of(n, best.stock), sum(n.boxes[i].free for i in best.stock))]
        blamed = set(best.unplaced) - cannot
    else:
        mixes[tuple(sorted(best.stock))] = cost_of(n, best.stock)
        pool = recipes(n, best, area)
        blamed = set(last_of(best))
    boxes = rects.boxable(n)
    density = _density(n, best)
    # (fuller than this the plates do not get; panels, which are boxes, can fill them to the last bit)
    full = 1.0 if boxes else min(0.97, max(0.8, density + 0.12))
    pool = [r for r in pool if r.room > 0 and area / r.room <= full]
    base = list(order)
    starts = [(base, blamed)]
    if first is not None and first[0] is not best:
        front = (set(first[0].unplaced) - cannot) or set(last_of(first[0]))
        if (list(first[1]), front) != (base, blamed):
            starts.append((list(first[1]), front))
    tried = 0

    def next_order(r: Recipe, twist: int) -> list:
        """The parts left over so far first (the more often, the sooner), the others as they were; then a few swaps."""
        if r.fails < len(starts) * len(gravs):
            o, front = starts[r.fails % len(starts)]
            return sorted(o, key=lambda it: it not in front)
        if not r.order:
            r.order = list(base)
        if not r.weight:
            r.weight.update(blamed)
        rank = {it: i for i, it in enumerate(r.order)}
        cand = sorted(r.order, key=lambda it: (-r.weight[it], rank[it]))
        for _ in range(twist * max(1, len(cand) // 12)):
            i = rng.randrange(len(cand))
            j = min(len(cand) - 1, max(0, i + rng.randint(-6, 6)))
            cand.insert(j, cand.pop(i))
        return cand

    def better(r) -> bool:
        return n.quality(r) < n.quality(best)

    def adopt(r, o, g) -> None:
        nonlocal best, order, grav, pool, density
        best, order, grav = r, o, g
        if whole(r):
            density = max(density, _density(n, r))
            known = {tuple(sorted(x.plates)): x for x in pool}
            pool = []
            for x in recipes(n, r, area):
                x = known.get(tuple(sorted(x.plates)), x)
                if not done_with(x) and area / x.room <= full:
                    pool.append(x)

    while pool and tried < most and (deadline is None or time.perf_counter() < deadline):
        n._check()
        now = cost_of(n, best.stock)
        jobs, of = [], []
        for _ in range(min(BATCH, most - tried)):
            r = _pick(pool, area, density, now)
            twist = max(0, r.fails - len(starts) * len(gravs)) // 2
            g = gravs[(r.fails // len(starts)) % len(gravs)]
            plates = r.plates if (r.fails + 1) % 4 else tuple(
                [i for i in r.plates if n.boxes[i].c.leftover] + [i for i in reversed(r.plates) if not n.boxes[i].c.leftover])
            jobs.append((next_order(r, twist), g, plates))
            of.append(r)
            r.fails += 1                       # (the next pick of this round is another one, or another order of it)
        if boxes:                              # (packed by the boxes round the parts: a moment, and the best for panels)
            hit = None
            for r in {id(x): x for x in of}.values():
                if r.fails <= BATCH:
                    got = rects.pack_on(n, base, r.plates, rng)
                    if got is not None and whole(got) and (hit is None or n.quality(got) < n.quality(hit[0])):
                        hit = got, r
            if hit is not None and better(hit[0]):
                mixes[tuple(sorted(hit[0].stock))] = cost_of(n, hit[0].stock)
                adopt(hit[0], order, grav)
                tried += 1
                continue
        outs = run(jobs) if run is not None else [n.run_order(o, None, n.cancel, gravity=g, plates=p) for o, g, p in jobs]
        for (o, g, _p), r, res in zip(jobs, of, outs):
            tried += 1
            left = [it for it in res.unplaced if it not in cannot]
            if left:
                a = sum(n.areas[si] for si, _ in left)
                if a <= r.left:
                    r.left, r.order = a, o
                r.weight.update(left)
            else:
                mixes[tuple(sorted(res.stock))] = cost_of(n, res.stock)
            if better(res):
                adopt(res, o, g)
        if progress is not None:
            progress(tried)
        pool = [r for r in pool if not done_with(r)]
    best.mixes = mixes
    return best, order, grav


def names(containers, plates, fmt: Callable | None = None) -> str:
    """``2 x (1000 x 2000) + 1 x (1500 x 3000)``: the plates of a layout by their sizes, the big ones first."""
    fmt = fmt or (lambda v: f"{v:g}")

    def size(c) -> tuple:
        pts = [p for poly in c.region for p in poly]
        return (max(x for x, _ in pts) - min(x for x, _ in pts), max(y for _, y in pts) - min(y for _, y in pts))
    count = Counter(size(containers[i]) for i in plates)
    return " + ".join(f"{count[s]} x ({fmt(s[0])} x {fmt(s[1])})" for s in sorted(count, key=lambda s: (-s[0] * s[1], s)))


def report(containers, res, fmt: Callable | None = None, most: int = 4) -> list[str]:
    """What the plates of a layout come to in square metres, and the other mixes everything fitted on, cheapest first
    (``fmt``: a length as the person reads it). Nothing when there was only one size to choose from."""
    if not res.stock or len({i for i, c in enumerate(containers) if not c.leftover}) < 2 or not res.mixes:
        return []

    def m2(plates) -> float:
        from ..core import clip
        return sum(abs(clip.area(clip.normalize(containers[i].region))) for i in plates if not containers[i].leftover) / 1e6
    mine = [i for i in res.stock if not containers[i].leftover]
    if not mine:
        return []
    out = [f"Plates used: {names(containers, mine, fmt)} = {m2(mine):.2f} m²"]
    seen = {names(containers, mine, fmt)}
    others = []
    for plates in sorted(res.mixes, key=lambda p: (res.mixes[p], len(p))):
        them = [i for i in plates if not containers[i].leftover]
        label = names(containers, them, fmt) if them else ""
        if label and label not in seen:
            seen.add(label)
            others.append(f"  {label} = {m2(them):.2f} m²")
    if others:
        out += ["All of them would also fit on:"] + others[:most]
    return out
