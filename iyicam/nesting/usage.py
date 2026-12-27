"""How much of a sheet a layout takes: the share of the sheet the parts cover, the part of the sheet they take up (the rest
being one piece of material left at its end, as wide as the sheet), and a long strip that runs on past the rest towards the
end of the sheet, told apart.

A layout of 150 x 300 whose parts end at 200 takes "150 x 200 of 150 x 300 (66.7 %)". When one long narrow part (a strip)
runs on alone to 290, the sheet is not taken up to 290 in any sense that matters for the material left: the layout ends at
200 and the strip covers a share of the 150 x 90 beyond it, said on its own line.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..core import clip
from ..core.geom import polygon_area

STRIP_SHARE = 0.25     # across the sheet, the parts cover less than this share of its width all along the strip
STRIP_MIN = 0.04       # ... and the strip runs on at least this share of the sheet's length past the rest of the layout


@dataclass
class Usage:
    axis: str              # "y": the sheet is used from the bottom up (what is left is on top); "x": from the left
    width: float           # the sheet across that axis
    length: float          # the sheet along it
    covered: float         # share of the sheet's area the parts cover (0..1)
    reach: float           # how far along the axis the layout takes the sheet (the strip left out)
    strip_end: float = 0.0     # how far the strip runs on (0: no strip)
    strip_width: float = 0.0   # how wide it is across the sheet
    strip_covered: float = 0.0  # share of the material from ``reach`` to ``strip_end`` (the full width) it covers

    @property
    def taken(self) -> float:
        """The share of the sheet the layout takes up (its length up to ``reach``)."""
        return self.reach / self.length if self.length > 0 else 0.0

    def size(self, a: float, b: float) -> tuple[float, float]:
        """``(x, y)`` sizes of a piece ``a`` across the axis and ``b`` along it."""
        return (b, a) if self.axis == "x" else (a, b)


def _outlines(sheet, skip=()) -> list[list]:
    """The outline (the biggest closed contour) of every vector of the sheet: the parts as they are cut out."""
    out = []
    for v in sheet.vectors:
        if v.id in skip:
            continue
        best, area = None, 0.0
        for c in v.contours:
            if not c.closed:
                continue
            p = c.flatten(0.5)
            a = abs(polygon_area(p)) if len(p) >= 3 else 0.0
            if a > area:
                best, area = p, a
        if best is not None:
            out.append(best)
    return out


def _cover(intervals: list[tuple[float, float]]) -> float:
    """Length of a union of intervals."""
    total, end = 0.0, -np.inf
    for a, b in sorted(intervals):
        if b <= end:
            continue
        total += b - max(a, end)
        end = b
    return total


def sheet_usage(sheet, axis: str | None = None, skip=()) -> Usage | None:
    """How the parts of ``sheet`` use it (``None``: nothing on it). ``axis``: the axis it is used along; by default the one
    with the more of the sheet left over at its end. ``skip``: ids of vectors that are no part (``parts.not_parts``)."""
    W, H = float(sheet.width), float(sheet.height)
    box = [(0.0, 0.0), (W, 0.0), (W, H), (0.0, H)]
    polys = [q for p in _outlines(sheet, skip) for q in clip.boolean([p], [box], "intersection")]   # (what lies on the sheet)
    polys = [p for p in polys if len(p) >= 3 and abs(polygon_area(p)) > 1e-6]
    if not polys:
        return None
    pts = np.vstack([np.asarray(p, float) for p in polys])
    xmax, ymax = float(pts[:, 0].max()), float(pts[:, 1].max())
    if axis is None:
        axis = "x" if (W - xmax) / max(W, 1e-9) > (H - ymax) / max(H, 1e-9) else "y"
    k = 0 if axis == "x" else 1                         # (the index of the axis along the sheet)
    across, length = (H, W) if axis == "x" else (W, H)
    parts_area = clip.area(clip.union(polys))
    covered = parts_area / (W * H) if W * H > 0 else 0.0
    end = float(pts[:, k].max())
    # what the parts cover across the sheet, slab by slab along it
    n = int(min(600, max(50, end / 2.0)))
    edges = np.linspace(0.0, end, n + 1)
    spans: list[list[tuple[float, float]]] = [[] for _ in range(n)]
    for p in polys:
        q = np.asarray(p, float)
        q = np.vstack([q, q[:1]])
        seg = np.hypot(*np.diff(q, axis=0).T)
        step = max(1.0, (edges[1] - edges[0]) / 2)
        dense = [q[:1]]
        for i in np.flatnonzero(seg > step):           # (points close enough that every slab a part crosses gets some)
            m = int(seg[i] // step)
            t = (np.arange(1, m + 1) / (m + 1))[:, None]
            dense.append(q[i] + t * (q[i + 1] - q[i]))
        dense.append(q)
        d = np.vstack(dense)
        slab = np.clip(np.searchsorted(edges, d[:, k], side="right") - 1, 0, n - 1)
        for s in np.unique(slab):
            c = d[slab == s, 1 - k]
            spans[s].append((float(c.min()), float(c.max())))
    share = np.array([_cover(sp) / across if across > 0 else 0.0 for sp in spans])
    full = np.flatnonzero(share >= STRIP_SHARE)
    u = Usage(axis, across, length, covered, end)
    if len(full) and end - edges[full[-1] + 1] >= STRIP_MIN * length:
        reach = float(edges[full[-1] + 1])
        beyond = [(float(a), float(b)) for sp in spans[full[-1] + 1:] for a, b in sp]
        if axis == "x":
            band = [(reach, 0.0), (end, 0.0), (end, H), (reach, H)]
        else:
            band = [(0.0, reach), (W, reach), (W, end), (0.0, end)]
        strip_area = clip.area(clip.boolean(polys, [band], "intersection"))
        u.reach = reach
        u.strip_end = end
        u.strip_width = (max(b for _, b in beyond) - min(a for a, _ in beyond)) if beyond else 0.0
        u.strip_covered = strip_area / (across * (end - reach)) if end > reach else 0.0
    return u


def usage_lines(sheet, units=None, skip=()) -> list[str]:
    """What :func:`sheet_usage` found, as lines for a report (sizes in mm unless ``units`` formats them)."""
    u = sheet_usage(sheet, skip=skip)
    if u is None:
        return []
    f = (lambda v: units.fmt(v)) if units is not None and hasattr(units, "fmt") else (lambda v: f"{v:g}" if v == round(v)
                                                                                    else f"{v:.1f}")
    ux, uy = u.size(u.width, u.reach)
    lines = [f"    parts cover {u.covered * 100:.1f}% of the sheet; the layout takes {f(round(ux, 1))} x {f(round(uy, 1))} "
             f"of {f(sheet.width)} x {f(sheet.height)} ({u.taken * 100:.1f}%)"]
    if u.strip_end:
        bx, by = u.size(u.width, u.strip_end - u.reach)
        lines.append(f"    a strip {f(round(u.strip_width, 1))} wide runs on to {f(round(u.strip_end, 1))}: it covers "
                     f"{u.strip_covered * 100:.1f}% of the {f(round(bx, 1))} x {f(round(by, 1))} beyond the layout")
    return lines


def usage_dict(sheet, skip=()) -> dict | None:
    """:func:`sheet_usage` for the service (numbers only)."""
    u = sheet_usage(sheet, skip=skip)
    if u is None:
        return None
    return {"axis": u.axis, "covered": round(u.covered, 4), "reach": round(u.reach, 2), "taken": round(u.taken, 4),
            "strip_end": round(u.strip_end, 2), "strip_width": round(u.strip_width, 2), "strip_covered": round(u.strip_covered, 4)}
