"""Vectors made into one another: grouped, named together, and the toolpaths that go on with what they became.

Plain functions on vectors (no window), used by the commands of the desktop, the web page and the scripts.
"""
from __future__ import annotations

from typing import Sequence

import numpy as np

from . import clip
from .document import VectorObject
from .geom import polygon_area

TOL = 0.02                # mm: outlines flattened this finely to see what lies in what


# -- groups ---------------------------------------------------------------------------------------------------------
def combine(objs: Sequence[VectorObject], layer_id: str, name: str) -> VectorObject:
    """One vector of the contours of ``objs`` (a group); start points set by hand stay where they were set."""
    out = VectorObject([], layer_id, name)
    for o in objs:
        out.locked_starts += [len(out.contours) + i for i in o.locked_starts]
        out.contours += o.contours
    return out


def _rings(o: VectorObject) -> list[np.ndarray]:
    out = []
    for c in o.contours:
        if c.closed and c.segs:
            pts = c.flatten(TOL)
            if len(pts) >= 3 and abs(polygon_area(pts)) > 1e-6:
                out.append(np.asarray(pts, float))
    return out


def _inside(pts: np.ndarray, ring: np.ndarray, outlines: Sequence[np.ndarray], lines: Sequence[list]) -> bool:
    """Whether these outlines (or open lines) of the points ``pts`` lie wholly in ``ring``."""
    if not clip.region_mask(pts, [ring]).all():
        return False
    poly = [tuple(p) for p in ring]                  # (all corners inside is not all: an edge may go through a notch)
    for o in outlines:
        if clip.area(clip.boolean([[tuple(p) for p in o]], [poly], "difference")) > 1e-3:
            return False
    return not lines or not clip.clip_lines(lines, [poly], inside=False)


def nested(objs: Sequence[VectorObject], whole: bool = False, open_lines: bool = False) -> list[list[VectorObject]]:
    """The vectors in groups of an outline and what lies wholly in it, the outline first.

    A piece lying in a hole is a part of its own (cut out on its own) with its own holes, unless ``whole``: then
    everything inside the outermost outline is one group. ``open_lines``: lines that are not closed go with the outline
    they lie in, too. Vectors that only touch or cross are never grouped. Only groups of two and more are returned."""
    rings = [_rings(o) for o in objs]
    flat = []                                        # (object, ring, area) of every closed outline
    for i, rs in enumerate(rings):
        flat += [(i, r, abs(polygon_area([tuple(p) for p in r]))) for r in rs]
    if not flat:
        return []
    boxes = np.array([(*r.min(axis=0), *r.max(axis=0)) for _, r, _ in flat])
    areas = np.array([a for _, _, a in flat])
    owner = np.array([i for i, _, _ in flat])
    parent: dict[int, int] = {}
    depth: dict[int, int] = {}
    for i, o in enumerate(objs):
        lines = not rings[i]
        if lines and not (open_lines and any(c.segs for c in o.contours)):
            continue
        if lines:
            opened = [c.flatten(TOL) for c in o.contours if c.segs]
            pts = np.asarray([p for line in opened for p in line], float)
        else:
            pts = np.concatenate(rings[i])
        x0, y0 = pts.min(axis=0)
        x1, y1 = pts.max(axis=0)
        near = np.flatnonzero((owner != i) & (boxes[:, 0] <= x0) & (boxes[:, 1] <= y0) & (boxes[:, 2] >= x1)
                              & (boxes[:, 3] >= y1))
        holding = [k for k in near if _inside(pts, flat[k][1], rings[i], opened if lines else [])]
        depth[i] = len(holding)
        if holding:
            parent[i] = flat[min(holding, key=lambda k: areas[k])][0]

    def root(i: int) -> int:
        seen = {i}
        # (a line goes with whatever it lies in; an outline with an even number of outlines round it is a part)
        while i in parent and (whole or not rings[i] or depth[i] % 2 == 1) and parent[i] not in seen:
            i = parent[i]
            seen.add(i)
        return i
    groups: dict[int, list[int]] = {}
    for i in depth:
        groups.setdefault(root(i), []).append(i)
    return [[objs[r]] + [objs[i] for i in members if i != r] for r, members in sorted(groups.items()) if len(members) > 1]


# -- names ----------------------------------------------------------------------------------------------------------
def in_rows(objs: Sequence[VectorObject], columns: bool = False) -> list[VectorObject]:
    """The vectors as they are read: row after row from the top, each from the left (``columns``: column after column from
    the left, each from the top). Those whose middle is within the height of the first one of a row are in that row."""
    info = []
    for o in objs:
        bb = o.bbox()
        lo, hi = (bb.xmin, bb.ymin), (bb.xmax, bb.ymax)
        # (counted downwards and to the right)
        span = (lo[0], hi[0]) if columns else (-hi[1], -lo[1])
        across = -(lo[1] + hi[1]) / 2 if columns else (lo[0] + hi[0]) / 2
        info.append((span, across, o))
    info.sort(key=lambda t: t[0][0])
    rows: list[list] = []
    end = None
    for span, across, o in info:
        mid = (span[0] + span[1]) / 2
        if end is None or mid > end:
            rows.append([])
            end = span[1]
        rows[-1].append((across, o))
    return [o for row in rows for _, o in sorted(row, key=lambda t: t[0])]


def new_names(objs: Sequence[VectorObject], pattern: str, start: int = 1, digits: int = 1,
              layers: dict[str, str] | None = None) -> list[str]:
    """The names ``pattern`` gives: ``{n}`` the number (counted from ``start``, at least ``digits`` long), ``{name}`` the name
    the vector has, ``{layer}`` its layer. Without any of them every vector gets the same name."""
    out = []
    for k, o in enumerate(objs):
        out.append(pattern.replace("{n}", str(start + k).zfill(max(1, digits)))
                   .replace("{layer}", (layers or {}).get(o.layer_id, "")).replace("{name}", o.name).strip())
    return out


def follow_to(project, sheet, ids) -> None:
    """Vectors (``ids``) were put on ``sheet``: a toolpath of chosen vectors that has some of them and is kept to other sheets
    goes along (not into another isolated group, whose toolpaths are its own)."""
    from .scope import is_isolated, sheets_of_scope
    ids = set(ids)
    for t in project.toolpaths:
        if t.selection.mode == "layers" or t.sheet_ids is None or sheet.id in t.sheet_ids or not ids & set(t.selection.vector_ids):
            continue
        side = t.sheet_group if is_isolated(project, t.sheet_group) else ""
        if any(s is sheet for s in sheets_of_scope(project, side)):
            t.sheet_ids = [*t.sheet_ids, sheet.id]


# -- toolpaths of vectors that became others ---------------------------------------------------------------------------
class Follower:
    """What the vectors of the toolpaths became in a command: made before it runs, asked after it.

    Welding, joining, grouping ... delete the vectors they work on and make new ones. A toolpath of those vectors had none
    left, and had to be made again from nothing. Now it goes on with the new ones, but only where that is sure: when
    every vector the new one was made of is cut by that toolpath. Otherwise (a hole of one toolpath grouped with the
    outline of another) it is left without, and said (:attr:`lost`): it must never cut what it was not told to."""

    def __init__(self, project, sheet):
        self.project, self.sheet = project, sheet
        self.used = {i for t in project.toolpaths if t.selection.mode != "layers" for i in t.selection.vector_ids}
        # (the contours are kept too: a group is made of the very same ones)
        self.before = {o.id: (o, list(o.contours), o.bbox(), o.layer_id) for o in sheet.vectors} if self.used else {}
        self.lost: list[str] = []

    def follow(self, became: dict[str, list[str]] | None = None) -> None:
        if not self.used:
            return
        there = {o.id for s in self.project.sheets for o in s.vectors}
        gone = {i: v for i, v in self.before.items() if i not in there}
        if not self.used & set(gone):
            return
        made = [o for o in self.sheet.vectors if o.id not in self.before]
        keys: dict[str, str] = {}                              # (old contour key -> new one: a cut order set by hand)
        by_contour = {id(c): (i, k) for i, (_o, cs, _b, _l) in gone.items() for k, c in enumerate(cs)}
        sources: dict[str, set[str]] = {}
        for n in made:
            src = set()
            for k, c in enumerate(n.contours):
                if id(c) in by_contour:
                    i, j = by_contour[id(c)]
                    src.add(i)
                    keys[f"{i}:{j}"] = f"{n.id}:{k}"
            if not src:                                       # (new lines: of what was where it is, on its layer)
                bb = n.bbox()
                src = {i for i, (_o, _cs, b, lay) in gone.items() if lay == n.layer_id and bb.xmin <= b.xmax + 1e-6
                       and b.xmin <= bb.xmax + 1e-6 and bb.ymin <= b.ymax + 1e-6 and b.ymin <= bb.ymax + 1e-6}
            if src:
                sources[n.id] = src
        for t in self.project.toolpaths:
            sel = t.selection
            if sel.mode == "layers":
                continue
            mine = set(sel.vector_ids)
            mine_gone = mine & set(gone)
            if not mine_gone:
                continue
            new_for: dict[str, list[str]] = {}
            for old in mine_gone:
                new_for[old] = [i for i in (became or {}).get(old, []) if i in there]
                new_for[old] += [n.id for n in made if old in sources.get(n.id, ()) and sources[n.id] <= mine]
            if any(not v and any(i in s for s in sources.values()) for i, v in new_for.items()):
                self.lost.append(t.name)                     # (made into something with what it does not cut)
            ids: list[str] = []
            for i in sel.vector_ids:
                ids += new_for.get(i) or [i]                  # (one that is simply deleted stays: undo brings it back)
            sel.vector_ids = list(dict.fromkeys(ids))
            if t.sequence.get("order"):
                t.sequence["order"] = [keys.get(k, k) for k in t.sequence["order"]]
