"""How much material a toolpath takes away: the volume of the chips, worked out on a height map of the material (as the
simulation does): every cell of the map keeps the lowest the tool came there, and the material above that, down to the bottom
of the sheet, is what was cut away. The tools' shapes count (a V-bit's groove, a ball nose's round bottom), and where two
toolpaths cut the same place it is counted once for them together."""
from __future__ import annotations

import math
from typing import Callable, Sequence

import numpy as np

from ..core import clip
from .moves import Toolpath
from .simulate import Simulator

#: the cells of the height map at most (the cell size follows the area the toolpaths cover)
CELLS = 2_500_000


def _extent(toolpaths: Sequence[Toolpath]) -> tuple[float, float, float, float] | None:
    x0 = y0 = math.inf
    x1 = y1 = -math.inf
    for tp in toolpaths:
        st = tp.stats(timed=False)
        if st.xmin > st.xmax or st.zmin >= 0.0:
            continue
        r = tp.tool.radius
        x0, y0 = min(x0, st.xmin - r), min(y0, st.ymin - r)
        x1, y1 = max(x1, st.xmax + r), max(y1, st.ymax + r)
    return None if x0 > x1 else (x0, y0, x1, y1)


def removed_volume(toolpaths: Sequence[Toolpath], thickness: float, sheet: tuple[float, float] | None = None,
                   outline: list | None = None, cells: int = CELLS, progress: Callable[[int, int], None] | None = None,
                   cancel: Callable[[], bool] | None = None) -> float:
    """The material the toolpaths cut away together, in mm³ (about: the cells of the map are the precision).
    ``sheet``: its width and height, nothing is cut beyond them; ``outline``: the material of a leftover plate."""
    ext = _extent(toolpaths)
    if ext is None or thickness <= 0:
        return 0.0
    x0, y0, x1, y1 = ext
    if sheet is not None:
        x0, y0, x1, y1 = max(x0, 0.0), max(y0, 0.0), min(x1, sheet[0]), min(y1, sheet[1])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    w, h = x1 - x0, y1 - y0
    smallest = min((tp.tool.radius for tp in toolpaths if tp.tool.radius > 0), default=1.0)
    # (fine enough for the narrowest tool, as far as the number of cells allows)
    res = max(math.sqrt(w * h / cells), min(0.5, smallest / 4.0), 0.02)
    # (the points of the map in the middle of their cells: a cut along the edge of a cell is not counted a row too wide)
    x0, y0 = x0 + res / 2, y0 + res / 2
    sim = Simulator(w - res, h - res, thickness, res, x0, y0)
    hm = sim.hm
    if outline:                                             # (no material beyond the outline of a leftover)
        xs = x0 + np.arange(hm.z.shape[1]) * res
        for i in range(hm.z.shape[0]):
            row = np.c_[xs, np.full(len(xs), y0 + i * res)]
            hm.z[i, ~clip.region_mask(row, outline)] = -thickness
        before = float(np.clip(-hm.z, 0.0, thickness).sum())
    else:
        before = 0.0
    sim.run(toolpaths, progress, cancel)
    cut = float(np.clip(-hm.z, 0.0, thickness).sum()) - before
    return max(0.0, cut) * res * res
