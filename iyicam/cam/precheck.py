"""The last look before the G-code is saved: what would cost a tool or a plate, in one list.

Every kind of check gives one line that says it is right (``ok``) or a line for each thing to ``look`` at or that is probably
``wrong``.  Nothing here changes a toolpath or a file; the window (or the page) shows the list and asks when something is wrong."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable

import numpy as np

from ..core.document import Project, Sheet, VectorObject
from .moves import Toolpath

LEVELS = ("ok", "look", "wrong")
KINDS = ("tools", "flutes", "outside", "order", "screws", "layers", "stale", "empty")
MILLS = ("end_mill", "ball_nose", "bull_nose")
NOT_CUT = "layers_not_cut"         # (in the metadata of the project: the layers that are left without a toolpath on purpose)


@dataclass
class Check:
    kind: str                  # one of KINDS
    level: str                 # one of LEVELS
    text: str
    sheet_id: str = ""         # where it is (empty: not of one place)
    def_id: str = ""           # the toolpath it is about
    vectors: list[str] = field(default_factory=list)        # the vectors it is about ...
    box: tuple[float, float, float, float] | None = None    # ... and where to look on the sheet (xmin, ymin, xmax, ymax)
    layer_id: str = ""         # the layer without a toolpath


def _tools(files: list[list[Toolpath]], post) -> list[Check]:
    from ..post.export import same_number_tools, tool_groups
    bad: list[str] = []
    changes = 0
    for tps in files:
        bad += [w for w in same_number_tools(tps, post) if w not in bad]
        for g in tool_groups(post, tps):
            changes = max(changes, sum(a.tool.number != b.tool.number for a, b in zip(g, g[1:])))
    if bad:
        return [Check("tools", "wrong", w) for w in bad]
    # (for a machine that changes its tools by itself: it is meant to; by hand: here the machine has to stop)
    return [Check("tools", "ok", f"The tool is changed {changes} time(s) in a file, every tool has a number of its own" if changes
                  else "One tool in every file")]


def _flutes(sheets: list[tuple[Sheet, list[Toolpath]]]) -> list[Check]:
    worst: dict[str, tuple[float, Toolpath, Sheet]] = {}
    for sheet, tps in sheets:
        for tp in tps:
            t = tp.tool
            if t.type not in MILLS or t.flute_length <= 0:
                continue
            deep = -tp.stats(timed=False).zmin
            key = tp.def_id or str(id(tp))
            if deep > t.flute_length + 1e-6 and deep > worst.get(key, (0.0,))[0]:
                worst[key] = (deep, tp, sheet)
    return [Check("flutes", "look", f"{tp.name}: {deep:.2f} mm deep but the tool's flutes are only {tp.tool.flute_length:g} mm long",
                  sheet.id, tp.def_id) for deep, tp, sheet in worst.values()] \
        or [Check("flutes", "ok", "The tools are long enough for the depths")]


def _outside(project: Project, sheets: list[tuple[Sheet, list[Toolpath]]], margin: float = 0.01) -> list[Check]:
    """A cut round a part at the edge runs outside the sheet by its tool's radius: to look at. Farther than the tool is wide:
    the part itself is not on the material."""
    out = []
    for sheet, tps in sheets:
        for tp in tps:
            st = tp.stats(timed=False)
            if not st.feed_length:
                continue
            over = max(-st.xmin, st.xmax - sheet.width)
            if not project.material.rotary:            # (Y beyond the circumference just turns further)
                over = max(over, -st.ymin, st.ymax - sheet.height)
            if over > margin:
                out.append(Check("outside", "wrong" if over > tp.tool.diameter + margin else "look",
                                 f"{tp.name}: cuts {over:.1f} mm outside the sheet ({sheet.name})", sheet.id, tp.def_id,
                                 box=(st.xmin, st.ymin, st.xmax, st.ymax)))
    return out or [Check("outside", "ok", "Every cut is on the sheet")]


def _order(sheets: list[tuple[Sheet, list[Toolpath]]]) -> list[Check]:
    """A hole drilled in a part that an earlier toolpath has cut out: the part lies loose by then. (Said only when it is so:
    the order is the one of the files, which may be another than when the toolpaths were calculated.)"""
    from .job import loose_cuts
    out = []
    for sheet, tps in sheets:
        for k, tp in enumerate(tps):
            out += [Check("order", "look", f"{text} ({sheet.name})", sheet.id, tp.def_id, box=(b.xmin, b.ymin, b.xmax, b.ymax))
                    for _tp, text, b in (loose_cuts(tps[:k], [tp]) if k else ())]
    return out


def _screw_places(project: Project, sheet: Sheet) -> dict[str, tuple[float, float, float]]:
    """The screw holes drawn on the sheet: ``{vector: (x, y, radius)}``."""
    from ..nesting.plate_holes import is_hole
    out = {}
    for o in sheet.vectors:
        if o.picture is None and o.contours and is_hole(project, o):
            b = o.bbox()
            out[o.id] = ((b.xmin + b.xmax) / 2, (b.ymin + b.ymax) / 2, max(b.width, b.height) / 2)
    return out


def _nearest(tp: Toolpath, top: float, at: np.ndarray) -> np.ndarray:
    """How near the middle of the tool comes to each of the places ``at`` while it cuts."""
    from .screwholes import _flatten
    best = np.full(len(at), np.inf)
    lines = [np.asarray(ln, float) for ln in _flatten(tp.moves, top)]
    if not lines:
        return best
    a, b = np.vstack([ln[:-1] for ln in lines]), np.vstack([ln[1:] for ln in lines])
    d = b - a
    long = np.maximum((d * d).sum(1), 1e-12)
    for i, p in enumerate(at):
        t = np.clip(((p - a) * d).sum(1) / long, 0.0, 1.0)
        q = a + d * t[:, None] - p
        best[i] = math.sqrt(float((q * q).sum(1).min()))
    return best


def _screws(project: Project, sheets: list[tuple[Sheet, list[Toolpath]]]) -> list[Check]:
    """A tool that cuts where a screw holds the material down breaks. The toolpath that drills a hole is not over it."""
    out, holes = [], 0
    for sheet, tps in sheets:
        places = _screw_places(project, sheet)
        holes += len(places)
        if not places:
            continue
        top = 0.0 if project.material.z_zero == "top" else project.sheet_thickness(sheet)
        for tp in tps:
            t = project.toolpath(tp.def_id) if tp.def_id else None
            own = {v.id for v in project.vectors_for(t, sheet)} if t is not None else set()
            ids = [k for k in places if k not in own]
            left = np.asarray([places[k] for k in ids], float).reshape(-1, 3)
            if not len(left):
                continue
            hit = np.flatnonzero(_nearest(tp, top, left[:, :2]) < left[:, 2] + tp.tool.diameter / 2 - 0.01)
            if len(hit):
                lo, hi = (left[hit, :2] - left[hit, 2:]).min(0), (left[hit, :2] + left[hit, 2:]).max(0)
                out.append(Check("screws", "wrong", f"{tp.name}: cuts over {len(hit)} screw hole(s) ({sheet.name})", sheet.id, tp.def_id,
                                 [ids[i] for i in hit], (*map(float, lo), *map(float, hi))))
    return out or ([Check("screws", "ok", "No cut goes over a screw hole")] if holes else [])


def _no_part(v: VectorObject, sheet: Sheet, cut: list) -> bool:
    """A vector that is not forgotten: it lies beside the sheet, or it is the frame of the material (it reaches the edge of
    the sheet and what is cut lies in it)."""
    b, e = v.bbox(), 1.0
    if b.xmax < -e or b.ymax < -e or b.xmin > sheet.width + e or b.ymin > sheet.height + e:
        return True
    edge = min(abs(b.xmin), abs(b.ymin), abs(b.xmax - sheet.width), abs(b.ymax - sheet.height)) <= e
    return edge and v.contours[0].closed and any(
        b.xmin <= c.xmin and b.ymin <= c.ymin and b.xmax >= c.xmax and b.ymax >= c.ymax for c in cut)


def not_cut(project: Project, sheets: Iterable[Sheet]) -> list[tuple[str, str, list[VectorObject], list[Sheet]]]:
    """The layers seen on ``sheets`` with vectors that no toolpath takes: ``[(layer id, name, vectors, sheets)]``. (A toolpath
    that is switched off or not saved now takes its vectors all the same: that was decided. Screw holes and the drawn waste need no toolpath,
    nor does what lies beside the sheet or frames the material.)"""
    from ..nesting.parts import WASTE_LAYER
    from ..nesting.plate_holes import LAYER
    from .job import shown_on
    found: dict[str, tuple[list[VectorObject], list[Sheet]]] = {}
    for sheet in sheets:
        seen = {la.id for la in project.layers if la.visible and la.name not in (LAYER, WASTE_LAYER) and la.applies(sheet)}
        taken = {v.id for t in project.toolpaths if shown_on(project, t, sheet) for v in project.vectors_for(t, sheet)}
        cut = [v.bbox() for v in sheet.vectors if v.id in taken and v.contours]
        for v in sheet.vectors:
            if v.layer_id in seen and v.picture is None and v.contours and v.id not in taken and not _no_part(v, sheet, cut):
                vs, where = found.setdefault(v.layer_id, ([], []))
                vs.append(v)
                if sheet not in where:
                    where.append(sheet)
    return [(la.id, la.name, *found[la.id]) for la in project.layers if la.id in found]


def forgotten_sheets(project: Project, sheets: Iterable[Sheet]) -> list[tuple[Sheet, list[VectorObject]]]:
    """The sheets beside ``sheets`` (of the same groups) that no toolpath cuts on, with their vectors of layers that are cut
    elsewhere: a sheet a nesting added, say. (They are in no file, so nothing else says a word about them.)"""
    from .job import sheets_for
    sheets, meant = list(sheets), left_on_purpose(project)
    groups, there = {s.group for s in sheets}, {s.id for s in sheets}
    used, layers = set(), set()
    for t in project.toolpaths:
        for s in sheets_for(project, t):
            vs = project.vectors_for(t, s)
            if vs:
                used.add(s.id)
                layers |= {v.layer_id for v in vs}
    out = []
    for s in project.sheets:
        if s.id in there or s.id in used or s.group not in groups:
            continue
        vs = [v for lid, _name, found, _on in not_cut(project, [s]) if lid in layers and lid not in meant for v in found]
        if vs:
            out.append((s, vs))
    return out


def left_on_purpose(project: Project) -> set[str]:
    ids = project.metadata.get(NOT_CUT)
    return {i for i in ids if isinstance(i, str)} if isinstance(ids, list) else set()


def _layers(project: Project, sheets: list[Sheet]) -> list[Check]:
    meant = left_on_purpose(project)
    out = []
    for lid, name, vs, where in not_cut(project, sheets):
        if lid not in meant:
            on = where[0].name + (" ..." if len(where) > 1 else "")
            out.append(Check("layers", "look", f"Layer {name}: {len(vs)} vector(s) without a toolpath ({on})", where[0].id,
                             vectors=[v.id for v in vs], layer_id=lid))
    out += [Check("layers", "look", f"No toolpath on {s.name}: {len(vs)} vector(s) there are not cut", s.id, vectors=[v.id for v in vs])
            for s, vs in forgotten_sheets(project, sheets)]
    return out or [Check("layers", "ok", "Everything that is to be cut has a toolpath")]


def run(project: Project, post, files: Iterable[list[Toolpath]], sheets: Iterable[tuple[Sheet, list[Toolpath]]],
        stale: Iterable[tuple[str, str]] = (), empty: Iterable[tuple[str, str, str]] = ()) -> list[Check]:
    """The list for what is about to be saved: ``files`` are the toolpaths of each file (before a post that splits by tool
    does), ``sheets`` what is cut on each sheet, ``stale`` the toolpaths changed since they were calculated
    (``(name, id)``), ``empty`` those that cut nothing with why (``(name, why, id)``)."""
    files, sheets = [list(f) for f in files], [(s, list(t)) for s, t in sheets]
    out: list[Check] = []
    if any(files):
        out += _tools(files, post) + _flutes(sheets) + _outside(project, sheets) + _order(sheets) + _screws(project, sheets)
        out += _layers(project, [s for s, _t in sheets])
    names = list(stale)
    out += [Check("stale", "look", f"{n}: changed after it was calculated", def_id=tid) for n, tid in names] or \
        [Check("stale", "ok", "The toolpaths are calculated as the drawing is now")]
    out += [Check("empty", "look", f"{n}: not in the files, {why}", def_id=tid) for n, why, tid in empty]
    return sorted(out, key=lambda c: -LEVELS.index(c.level))        # (what matters first; else in the order of the kinds)


def place_of(project: Project, c: Check) -> tuple[Sheet, list[str], tuple[float, float, float, float]] | None:
    """Where a check is seen: its sheet, the vectors to select there and the part of the sheet to look at. None: nowhere."""
    from .job import shown_on
    sheet, ids, t = project.sheet(c.sheet_id) if c.sheet_id else None, set(c.vectors), project.toolpath(c.def_id) if c.def_id else None
    if t is not None and not ids:
        sheets = [sheet] if sheet is not None else [s for s in project.sheets if shown_on(project, t, s)]
        sheet, vs = next(((s, vs) for s in sheets if (vs := project.vectors_for(t, s))), (sheet, []))
    else:
        vs = [v for v in sheet.vectors if v.id in ids] if sheet is not None else []
    if sheet is None or not (vs or c.box):
        return None
    boxes = [(b.xmin, b.ymin, b.xmax, b.ymax) for b in (v.bbox() for v in vs)] if c.box is None else [c.box]
    return sheet, [v.id for v in vs], (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def own_numbers(tools: Iterable, taken: Iterable[int] = ()) -> list[int]:
    """A tool number of its own for each of these tools: the one it has, or the lowest that is free when another has it."""
    out: list[int] = []
    tools, taken = list(tools), set(taken)
    for t in tools:
        n = t.number
        if n < 1 or n in out:
            n = next(k for k in range(1, 100_000) if k not in taken and k not in out and all(k != x.number for x in tools))
        out.append(n)
    return out


def worst(checks: Iterable[Check]) -> str:
    return max((c.level for c in checks), key=LEVELS.index, default="ok")
