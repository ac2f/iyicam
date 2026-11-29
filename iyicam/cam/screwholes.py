"""Screw holes that hold the material down: along the edges of a sheet, where the tool does not go.

Every edge has its own distance from the edge and its own spacing (or none at all). The holes are spread evenly
along an edge, from corner to corner; one that lands where the tool cuts (the calculated toolpaths, or the vectors
grown by how far the tool reaches from them) is moved along the edge, and nearer to or farther from it, within the
tolerances given, to the nearest place that is free. One that finds no such place is left out (and counted).

The holes are circles: the drilling toolpath drills at their centres, and the screws go in there."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Sequence

import numpy as np

from ..core import clip
from ..core.geom import Pt

EDGES = ("bottom", "top", "left", "right")


@dataclass
class Edge:
    on: bool = True
    margin: float = 10.0       # from the edge of the sheet to the centre of the holes
    spacing: float = 300.0     # between two holes along the edge (at most: they are spread evenly)


@dataclass
class Placed:
    holes: list[Pt] = field(default_factory=list)
    moved: int = 0             # holes not at their even place (moved to a free one)
    missing: list[Pt] = field(default_factory=list)   # the even places of holes that found no free place


def _flatten(moves, top: float, tol: float = 0.05) -> list[list[Pt]]:
    """The paths a toolpath cuts along (below the top of the material) as polylines; drill cycles as one point each."""
    from .moves import ArcMove, DrillCycle, Feed, Rapid
    out: list[list[Pt]] = []
    cur: list[Pt] = []
    x = y = z = None

    def flush():
        nonlocal cur
        if len(cur) >= 2:
            out.append(cur)
        elif len(cur) == 1:
            out.append([cur[0], (cur[0][0] + 0.01, cur[0][1])])
        cur = []

    for m in moves:
        if isinstance(m, DrillCycle):
            flush()
            out.append([(m.x, m.y), (m.x + 0.01, m.y)])
            x, y, z = m.x, m.y, m.r
            continue
        if not isinstance(m, (Feed, ArcMove, Rapid)):
            continue
        cutting = not isinstance(m, Rapid) and (m.z < top - 1e-6 or (z is not None and z < top - 1e-6))
        if not cutting:
            flush()
        else:
            if not cur and x is not None:
                cur.append((x, y))
            if isinstance(m, ArcMove) and x is not None:
                r = math.hypot(x - m.cx, y - m.cy)
                a0 = math.atan2(y - m.cy, x - m.cx)
                a1 = math.atan2(m.y - m.cy, m.x - m.cx)
                if m.cw:
                    while a1 >= a0:
                        a1 -= 2 * math.pi
                else:
                    while a1 <= a0:
                        a1 += 2 * math.pi
                if abs(a1 - a0) < 1e-9 and math.hypot(m.x - x, m.y - y) < 1e-9:
                    a1 = a0 + (-2 * math.pi if m.cw else 2 * math.pi)
                step = 2 * math.acos(max(-1.0, 1 - tol / max(r, tol))) if r > tol else math.pi / 4
                n = max(2, int(abs(a1 - a0) / max(step, 1e-3)) + 1)
                for k in range(1, n + 1):
                    a = a0 + (a1 - a0) * k / n
                    cur.append((m.cx + r * math.cos(a), m.cy + r * math.sin(a)))
            else:
                cur.append((m.x, m.y))
        x, y, z = m.x, m.y, m.z
    flush()
    return out


def toolpath_reach(toolpaths, top: float) -> list[list[Pt]]:
    """Where the tools of ``toolpaths`` cut the material: every cutting path grown by its tool's radius."""
    polys: list = []
    for tp in toolpaths:
        lines = _flatten(tp.moves, top)
        r = max(0.01, tp.tool.diameter / 2.0)
        if lines:
            polys += clip.offset_lines(lines, r, "round", "round", arc_tol=0.05)
    return clip.union(polys, "nonzero") if polys else []


def vector_reach(polys_closed: Sequence[Sequence[Pt]], lines_open: Sequence[Sequence[Pt]], distance: float) -> list[list[Pt]]:
    """Where a tool would cut around vectors: their areas grown by ``distance`` (open ones: a band of it)."""
    out: list = []
    if polys_closed:
        out += clip.offset(clip.normalize(polys_closed, "nonzero"), max(0.01, distance), "round", arc_tol=0.05)
    if lines_open:
        out += clip.offset_lines(lines_open, max(0.01, distance), "round", "round", arc_tol=0.05)
    return clip.union(out, "nonzero") if out else []


def _ideal(width: float, height: float, edges: dict[str, Edge]) -> list[tuple[str, Pt, Pt, Pt]]:
    """``(edge, even place, along, inwards)`` of every hole: spread evenly from corner to corner. A corner is the
    bottom or top edge's when that edge has holes, else the side's."""
    m = {k: edges[k].margin for k in EDGES}
    out = []
    spans = {"bottom": ((m["left"], m["bottom"]), (width - m["right"], m["bottom"]), (1.0, 0.0), (0.0, 1.0)),
             "top": ((m["left"], height - m["top"]), (width - m["right"], height - m["top"]), (1.0, 0.0), (0.0, -1.0)),
             "left": ((m["left"], m["bottom"]), (m["left"], height - m["top"]), (0.0, 1.0), (1.0, 0.0)),
             "right": ((width - m["right"], m["bottom"]), (width - m["right"], height - m["top"]), (0.0, 1.0), (-1.0, 0.0))}
    for k in EDGES:
        e = edges[k]
        if not e.on:
            continue
        a, b, along, inward = spans[k]
        L = math.hypot(b[0] - a[0], b[1] - a[1])
        if L <= 1e-6:
            out.append((k, a, along, inward))
            continue
        n = max(1, math.ceil(L / max(1.0, e.spacing) - 1e-9))
        ts = [i / n for i in range(n + 1)]
        if k in ("left", "right"):          # (the corners are the bottom / top edge's when they have holes)
            ts = [t for t in ts if not (t == 0 and edges["bottom"].on) and not (t == 1 and edges["top"].on)]
        for t in ts:
            out.append((k, (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t), along, inward))
    return out


def place(width: float, height: float, edges: dict[str, Edge], reach: Sequence[Sequence[Pt]], diameter: float,
          room: float = 1.0, along_tolerance: float = 50.0, edge_tolerance: float = 3.0,
          material: Sequence[Sequence[Pt]] | None = None) -> Placed:
    """The holes (centres) along the edges of a ``width`` x ``height`` sheet that keep ``room`` from ``reach`` (where
    the tool cuts) and from one another. ``material``: the outline of the sheet when it is not a full rectangle."""
    r = diameter / 2.0
    keep = r + max(0.0, room)
    grown = clip.offset(reach, keep, "round", arc_tol=0.05) if reach else []
    inside = clip.offset(material, -(r + 0.5), "miter") if material else None
    res = Placed()
    step_s = max(0.5, min(2.0, along_tolerance / 50.0 if along_tolerance > 0 else 1.0))
    step_m = 0.5
    shifts = sorted(np.arange(-along_tolerance, along_tolerance + 1e-9, step_s).tolist() if along_tolerance > 0 else [0.0],
                    key=abs)
    offs = sorted(np.arange(-edge_tolerance, edge_tolerance + 1e-9, step_m).tolist() if edge_tolerance > 0 else [0.0],
                  key=abs)
    S, M = np.meshgrid(np.asarray(shifts), np.asarray(offs), indexing="ij")
    S, M = S.ravel(), M.ravel()
    cost = np.abs(S) + 4.0 * np.abs(M)          # (along the edge is moved first; off the distance chosen, little)
    order = np.argsort(cost, kind="stable")
    S, M = S[order], M[order]
    band_cache: dict = {}
    for k, p, along, inward in _ideal(width, height, edges):
        e = edges[k]
        X = p[0] + along[0] * S + inward[0] * M
        Y = p[1] + along[1] * S + inward[1] * M
        lo_d = r + 0.5                           # (the hole stays on the sheet)
        ok = (X >= lo_d) & (Y >= lo_d) & (X <= width - lo_d) & (Y <= height - lo_d)
        ok &= (e.margin + M) >= lo_d
        if k not in band_cache:                  # (only what is near this edge is looked at: fast with many parts)
            w = e.margin + edge_tolerance + keep + 1.0
            box = {"bottom": (-1, -1, width + 1, w), "top": (-1, height - w, width + 1, height + 1),
                   "left": (-1, -1, w, height + 1), "right": (width - w, -1, width + 1, height + 1)}[k]
            rect = [(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])]
            band_cache[k] = clip.boolean(grown, [rect], "intersection") if grown else []
        idx = np.nonzero(ok)[0]
        if len(idx) and band_cache[k]:
            hit = clip.region_mask(np.column_stack((X[idx], Y[idx])), band_cache[k])
            idx = idx[~hit]
        if len(idx) and inside is not None:
            idx = idx[clip.region_mask(np.column_stack((X[idx], Y[idx])), inside)]
        if len(idx) and res.holes:
            H = np.asarray(res.holes)
            d = np.min(np.hypot(X[idx, None] - H[None, :, 0], Y[idx, None] - H[None, :, 1]), axis=1)
            idx = idx[d >= 2 * keep]
        if not len(idx):
            res.missing.append(p)
            continue
        j = idx[0]
        res.holes.append((float(X[j]), float(Y[j])))
        if abs(S[j]) > 1e-9 or abs(M[j]) > 1e-9:
            res.moved += 1
    return res
