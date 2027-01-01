"""Turn vector objects into nestable parts and apply nesting results to a project."""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Callable

from ..core import clip, vectorops
from ..core.document import Project, Sheet, ToolpathDef, VectorObject
from ..core.geom import Transform, polygon_area
from ..core.stock import StockItem
from .nest import Container, NestResult, NestSettings, NestShape, Squeeze, nest


ROTATION_MODES = [
    ("default", "As set above"),
    ("none", "Never rotate"),
    ("flip", "0 / 180° only"),
    ("limit", "Tilt up to ±"),
    ("limit_flip", "Tilt up to ± or flipped 180°"),
    ("step", "Steps of"),
]
RULE_USES_VALUE = {"limit", "limit_flip", "step"}


def parse_angles(text: str) -> list[float]:
    """Angles in degrees from text like ``0, 45, 90.5`` (commas, semicolons or spaces)."""
    parts = [t for t in text.replace(";", " ").replace(",", " ").split() if t]
    angles = [float(t) for t in parts]  # raises ValueError for anything else
    return sorted(set(angles)) or [0.0]


def parse_rule(text: str) -> dict:
    """A rotation rule from text: ``none``, ``flip``, ``limit:10``, ``limit-flip:10``, ``step:15``, ``default``."""
    mode, _, value = text.strip().lower().replace("-", "_").partition(":")
    if mode not in dict(ROTATION_MODES) and mode != "inherit":
        raise ValueError(f"unknown rotation rule {text!r}")
    return {"mode": mode, "value": float(value) if value else 0.0}


def rotation_angles(rule: dict | None, tilt_step: float = 5.0) -> list[float] | None:
    """The angles a part may take under a rule (degrees); ``None``: the angles of the settings."""
    mode = (rule or {}).get("mode", "default")
    v = float((rule or {}).get("value", 0.0))
    if mode == "none":
        return [0.0]
    if mode == "flip":
        return [0.0, 180.0]
    if mode in ("limit", "limit_flip"):
        step = max(0.01, tilt_step)
        n = int(v / step + 1e-9)
        angles = [round(k * step, 6) for k in range(-n, n + 1)]
        if mode == "limit_flip":
            angles += [a + 180.0 for a in angles]
        once: dict[float, float] = {}
        for a in angles:                                              # (each angle once: a wide limit does not repeat angles)
            once.setdefault(round(a % 360.0, 6), a)
        return list(once.values())
    if mode == "step":
        return [0.0] if v <= 0 else [round(k * v, 6) for k in range(max(1, int(round(360.0 / v))))]
    return None


def rule_allows_tilt(rule: dict | None) -> bool:
    """Whether squeezing may tilt a part off its angles: not when it is told not to rotate (or only a little)."""
    return (rule or {}).get("mode", "default") not in ("none", "flip", "limit", "limit_flip")


def squeeze_lines(parts, squeezed) -> list[str]:
    """Plain words for the parts that were (or would be) squeezed in."""
    groups: dict[tuple, int] = {}
    for q in squeezed:
        key = (q.shape, round(abs(q.tilt), 3), round(q.relief, 3))
        groups[key] = groups.get(key, 0) + 1
    lines = []
    for (shape, tilt, relief), n in groups.items():
        how = []
        if tilt > 1e-9:
            how.append(f"tilted {tilt:g}°")
        if relief > 1e-9:
            how.append(f"{relief:g} mm closer to the edge")
        name = parts[shape].root.name or f"Part {shape + 1}"
        lines.append(f"  {name}{f' x{n}' if n > 1 else ''}: " + " and ".join(how))
    return lines


find_duplicates = vectorops.find_duplicates  # vectors drawn twice in the same place (see nesting in the GUI)


WASTE_LAYER = "Waste"            # what Vectors > Draw the Waste Material draws: no part, and in nobody's way


def no_part_layers() -> tuple[str, ...]:
    """The names of the layers whose vectors are no part."""
    from .align import LAYER as LINES
    from .plate_holes import LAYER as SCREWS
    return WASTE_LAYER, SCREWS, LINES


def not_parts(project: Project, sheet: Sheet) -> set[str]:
    """The vectors of a sheet that are drawn there but are no part to cut out: its waste, its screw holes, its alignment lines,
    its pictures."""
    names = {l.id for l in project.layers if l.name in no_part_layers()}
    return {o.id for o in sheet.vectors if o.layer_id in names or o.picture is not None}


def waste_ids(project: Project, sheet: Sheet) -> set[str]:
    """The waste drawn on a sheet: material that is there, nothing that uses it."""
    waste = {l.id for l in project.layers if l.name == WASTE_LAYER}
    return {o.id for o in sheet.vectors if o.layer_id in waste}


def lines_and_waste(project: Project, sheet: Sheet) -> set[str]:
    """What is drawn on a sheet and takes nothing off a leftover of it: its waste and its alignment lines."""
    from .align import is_line
    return waste_ids(project, sheet) | {o.id for o in sheet.vectors if is_line(project, o)}


def nestable(project: Project, sheets: list[Sheet]) -> list[VectorObject]:
    """What is nested when nobody says which vectors: the parts of ``sheets``; what is no part, and what lies on a locked or
    hidden layer, stays where it is."""
    out = []
    for s in sheets:
        aside = not_parts(project, s)
        for o in s.vectors:
            layer = project.layer(o.layer_id)
            if o.id not in aside and (layer is None or (layer.visible and not layer.locked and layer.applies(s))):
                out.append(o)
    return out


@dataclass
class Part:
    root: VectorObject
    members: list[VectorObject] = field(default_factory=list)  # holes, engraving, ... (root excluded)
    quantity: int = 1
    holes: list[list[tuple[float, float]]] = field(default_factory=list)  # outlines of its holes (nested into)

    @property
    def objects(self) -> list[VectorObject]:
        return [self.root] + self.members


def _region(o: VectorObject, tol: float) -> list[clip.Poly]:
    closed = [c for c in o.contours if c.closed]
    return vectorops.region(closed, tol) if closed else []


def _rep_point(o: VectorObject):
    c = o.contours[0]
    return c.segs[0].point_at(0.5)


def group_parts(objects: list[VectorObject], tol: float = 0.05, group_inner: bool = False) -> list[Part]:
    """Group objects so that holes and decorations travel with their outline.

    An object nested inside an odd number of closed objects belongs to the
    smallest of them; even depths (0, 2, ...) start a new part (part in a hole),
    unless ``group_inner`` is set: then everything inside an outline (the inner pieces,
    the pieces in its holes too) belongs to that outline and moves with it.

    ``Part.holes`` are the outlines of the closed objects that are holes of the part: those directly
    inside the outline, with nothing of the part inside them (nothing can be nested into a hole that holds
    a piece that stays)."""
    import numpy as np
    objs = [o for o in objects if o.contours and o.contours[0].segs and o.picture is None]      # (a picture is not a part)
    info = []
    regs: dict[str, list] = {}                   # (each region once: worked out again below for the holes)
    for o in objs:
        reg = regs[o.id] = _region(o, tol)
        info.append((o, reg, o.bbox(), abs(clip.area(reg)) if reg else 0.0))
    parent: dict[str, VectorObject | None] = {}
    depth: dict[str, int] = {}
    # the outlines that may hold a vector: larger, with a region, and their box around its box (all of them at once:
    # thousands of vectors)
    boxes = np.array([(bb.xmin, bb.ymin, bb.xmax, bb.ymax) for _, _, bb, _ in info], dtype=float).reshape(-1, 4)
    areas = np.array([a if reg else -1.0 for _, reg, _, a in info], dtype=float)
    for i, (o, _, bb, area) in enumerate(info):
        p = _rep_point(o)
        containers = []
        cand = np.flatnonzero((areas > area) & (boxes[:, 0] - tol <= bb.xmin) & (boxes[:, 1] - tol <= bb.ymin)
                              & (boxes[:, 2] + tol >= bb.xmax) & (boxes[:, 3] + tol >= bb.ymax))
        for j in cand:
            c, creg, cbb, carea = info[j]
            if c is o:
                continue
            if clip.point_in_region(p, creg):
                containers.append((carea, c))
        depth[o.id] = len(containers)
        parent[o.id] = min(containers, key=lambda t: t[0])[1] if containers else None
    by_id = {o.id: o for o in objs}

    def root_of(o: VectorObject) -> VectorObject:
        seen = set()
        while parent[o.id] is not None and o.id not in seen and (group_inner or depth[o.id] % 2 == 1):
            seen.add(o.id)
            o = parent[o.id]
        return o

    parts: dict[str, Part] = {}
    order: list[str] = []
    for o in objs:
        r = root_of(o)
        if r.id not in parts:
            parts[r.id] = Part(r)
            order.append(r.id)
        if r is not o:
            parts[r.id].members.append(o)
    for part in parts.values():
        occupied = {parent[m.id].id for m in part.members if parent[m.id] is not None}  # holding something
        for m in part.members:
            if parent[m.id] is part.root and depth[m.id] % 2 == 1 and m.id not in occupied \
                    and all(c.closed for c in m.contours):
                part.holes += [[tuple(pt) for pt in poly] for poly in regs[m.id]]
        # holes drawn inside the outline's own object (a letter O is one object of two contours)
        for poly in regs[part.root.id]:
            if polygon_area(poly) < 0 and not any(
                    clip.point_in_region(_rep_point(m), [poly]) for m in part.members):
                part.holes.append([tuple(pt) for pt in poly])
    return [parts[i] for i in order if i in by_id]


def part_outline(part: Part, tol: float = 0.05) -> list[clip.Poly]:
    polys = _region(part.root, tol)
    opened = [c.flatten(tol) for o in part.objects for c in o.contours if not c.closed]
    if opened:
        polys += clip.offset_lines(opened, 0.5, "round")
    if polys and part.members:
        # a closed shape that goes with the outline but reaches out of it (a drawing whose lines cross): what is outside takes
        # its place too, or the next part would lie on it
        inner = [p for m in part.members for p in _region(m, tol) if polygon_area(p) > 0]
        filled = [p for p, _ in clip.polytree(polys, "nonzero")]
        try:
            if inner and clip.offset(clip.boolean(inner, filled, "difference"), -tol):   # (more than one drawn on the line itself)
                polys = filled + clip.union(inner)
        except clip.TooComplex:                          # (shapes piled on one spot: the outline alone, as it was)
            pass
    if not polys:
        bb = part.root.bbox()
        polys = [bb.corners()]
    return [p for p, _ in clip.polytree(polys, "nonzero")]


@dataclass
class NestOutcome:
    result: NestResult
    sheets: list[Sheet]
    placed: int
    unplaced: int
    plates: list = field(default_factory=list)  # what each sheet was made from: StockItem, Sheet or None (new)
    parts: list[Part] = field(default_factory=list)  # the parts, in the order the results refer to them
    squeezed: list[Squeeze] = field(default_factory=list)  # parts squeezed in (tilted / closer to the edge)
    suggestion: NestResult | None = None  # a better layout with parts squeezed in that was not taken
    holes: list = field(default_factory=list)   # the screw holes made: (sheet, how many, how many found no free place)
    containers: list = field(default_factory=list)     # the plates there were to choose from (``result.stock`` refers to them)
    lines: list = field(default_factory=list)   # the alignment lines made (align.Made, one for every sheet)

    def plate_lines(self, fmt: Callable | None = None) -> list[str]:
        """The plates used in square metres and the other mixes of the sizes all parts fitted on (:func:`mix.report`)."""
        from . import mix
        return mix.report(self.containers, self.result, fmt) if self.containers else []


@dataclass
class NestJob:
    """Everything a nesting needs, made up front so that the heavy part (:func:`run_nesting`) can run in
    another thread while the rest of the program stays alive."""

    project: Project
    parts: list[Part]
    shapes: list[NestShape]
    settings: NestSettings
    use_plates: bool
    target_sheets: list[Sheet]
    holes: list = field(default_factory=list)   # by container: (settings of its screw holes, their places or None), or None


def prepare_nesting(project: Project, objects: list[VectorObject], settings: NestSettings,
                    quantities: dict[str, int] | None = None, target_sheets: list[Sheet] | None = None,
                    stock: list[StockItem] | None = None, use_sheets: list[Sheet] | None = None,
                    new_sheets: bool = True, rotation_rules: dict[str, dict] | None = None,
                    layer_rules: dict[str, dict] | None = None, tilt_step: float = 5.0,
                    group_inner: bool = False, fill_holes: bool = False,
                    plate_holes: dict[str, dict] | None = None, area: str = "free",
                    drawn: dict[str, list] | None = None, fixed_gap: float = 0.0) -> NestJob:
    """The parts, their outlines and the plates of a nesting (see :func:`nest_objects`); changes nothing. ``area`` and ``drawn``
    (sheet id -> rectangles): which part of the sheets with parts on them is used (:func:`stock.free_area`). ``fixed_gap``: the
    gap to the parts that are on those sheets already, when it is more than the one between parts."""
    from . import plate_holes as PH
    from .stock import sheet_container, to_container
    parts = group_parts(objects, group_inner=group_inner)
    shapes = []
    for p in parts:
        q = (quantities or {}).get(p.root.id, p.quantity)
        rule = (rotation_rules or {}).get(p.root.id)
        if (rule or {}).get("mode", "inherit") == "inherit":
            rule = (layer_rules or {}).get(p.root.layer_id)
        shapes.append(NestShape(part_outline(p), q, p, rotation_angles(rule, tilt_step), rule_allows_tilt(rule),
                                list(p.holes) if fill_holes else []))
    use_plates = stock is not None or use_sheets is not None
    moving_ids = {o.id for p in parts for o in p.objects}
    # (a sheet that is filled as a blank one must be blank once the parts have left it: they would lie on what stays there)
    target_sheets = [s for s in target_sheets or [] if
                     not {o.id for o in s.vectors if o.picture is None} - moving_ids - waste_ids(project, s)]
    if use_plates:
        wanted = plate_holes or {}
        # (the holes a sheet had, which are made again, are in nobody's way; nor is the waste drawn on it)
        gone = {s.id: waste_ids(project, s)
                | ({o.id for o in s.vectors if PH.is_hole(project, o)} if (PH.complete(wanted.get(s.id)) or {}).get("replace")
                   else set()) for s in use_sheets or []}
        containers = [sheet_container(s, moving_ids | gone[s.id], min_width=settings.min_leftover, area=area,
                                      drawn=(drawn or {}).get(s.id) or (), aside=not_parts(project, s),
                                      farther=max(0.0, fixed_gap - settings.spacing))
                      for s in use_sheets or []]
        if stock and settings.stock_order == "best":
            # (the cheapest mix of the sizes is looked for: a sheet with nothing left on it costs its area as a new one does)
            for c in containers:
                c.leftover = bool(c.obstacles)
        containers += [to_container(it, settings.min_leftover) for it in stock or []]
        if new_sheets:          # the reserve plate: used last, when the plates before it are full
            containers.append(Container.rect(settings.sheet_width, settings.sheet_height, quantity=settings.reserve_quantity,
                                             name="Reserve", reserve=True))
    elif (plate_holes or {}).get(PH.RESERVE):
        wanted, use_plates = plate_holes, True
        containers = [Container.rect(settings.sheet_width, settings.sheet_height)]
    holes = []
    if use_plates:
        settings = replace(settings, containers=containers)
        for c in containers:
            item = c.payload
            v = PH.complete(getattr(item, "holes", None) if isinstance(item, StockItem) else None) or \
                PH.complete(wanted.get(item.id if item is not None else PH.RESERVE))
            if v is None:
                holes.append(None)
                continue
            stay = [o for o in item.vectors if o.id not in moving_ids and o.id not in gone[item.id]] if isinstance(item, Sheet) else []
            holes.append((v, PH.reserve_on(c, v, stay, settings.spacing)))
    return NestJob(project, parts, shapes, settings, use_plates, target_sheets, holes)


def run_nesting(job: NestJob, progress: Callable | None = None,
                cancel: Callable[[], bool] | None = None, enough: Callable[[], bool] | None = None) -> NestResult:
    """The layout of a prepared nesting. Reads nothing of the project, so it can run in a thread;
    ``NestCancelled`` is raised when ``cancel()`` says yes; ``enough()``: the best layout so far is wanted now."""
    return nest(job.shapes, job.settings, progress, cancel, enough)


def _follow_layers(project: Project, took: list[tuple[ToolpathDef, set[str]]], sheets: list[Sheet], source: dict[str, str]) -> None:
    """A toolpath of layers that is kept to some sheets goes along with the parts it cut (``took``: the vectors, before the
    nesting) to the other sheets they are on now; not to a sheet where it would cut more than those, nor to one where a
    toolpath that cuts the same way is already. ``source``: a copy -> the vector it was made from."""
    from ..cam.job import sheets_for

    def way(t: ToolpathDef):
        return t.op, t.tool, t.params, t.selection.mode, sorted(t.selection.layer_ids), t.safe_z, t.clearance, t.corner_stop
    for t, ids in took:
        for s in sheets:
            if s.id in t.sheet_ids or not ids:
                continue
            here = project.vectors_for(t, s)
            if not here or any(source.get(v.id, v.id) not in ids for v in here):
                continue
            if any(u is not t and way(u) == way(t) and (u.sheet_ids is None or s.id in u.sheet_ids) and s in sheets_for(project, u)
                   for u in project.toolpaths):
                continue
            t.sheet_ids = [*t.sheet_ids, s.id]


def apply_nesting(job: NestJob, res: NestResult, choose: Callable[[NestResult, NestResult], bool] | None = None
                  ) -> NestOutcome:
    """Move the parts to where the layout ``res`` puts them; ``choose(layout, better)`` says whether to
    take the layout with parts squeezed in instead (``None``: no)."""
    project, parts, settings, use_plates = job.project, job.parts, job.settings, job.use_plates
    suggestion = res.suggestion
    if suggestion is not None and choose is not None and choose(res, suggestion):
        res, suggestion = suggestion, None  # the layout with parts squeezed in
    # the sheet of every plate that was used
    spare = list(job.target_sheets)
    # (a sheet the nesting adds is of the material of the sheets it nests onto: their thickness, not another sheet's)
    roots = {p.root.id for p in parts}
    like = job.target_sheets[0] if job.target_sheets else next((s for s in project.sheets if any(v.id in roots for v in s.vectors)), None)
    sheets: list[Sheet] = []
    for k in range(res.sheets):
        c = settings.containers[res.stock[k]] if use_plates else None
        if c is not None and isinstance(c.payload, Sheet):
            sheets.append(c.payload)  # an existing sheet keeps its size and what is on it
            continue
        s = spare.pop(0) if spare else project.add_sheet(None, settings.sheet_width, settings.sheet_height, like=like)
        item = c.payload if c is not None else None
        if isinstance(item, StockItem):
            s.width, s.height = item.width, item.height
            s.outline = [list(p) for p in item.outline] if item.outline else None
            s.thickness = item.thickness
            if item.name:
                s.name = item.name if item.quantity == 1 else f"{item.name} {res.units[k] + 1}"
        else:
            s.width, s.height = settings.sheet_width, settings.sheet_height
            s.outline = None
            if c is not None and c.reserve and any(not x.reserve for x in settings.containers):
                s.name = f"Reserve {res.units[k] + 1}"       # (the plates were full: the sheets started after them)
        sheets.append(s)
    # parts that were placed leave their old position; unplaced parts stay untouched
    placed_parts = {pl.shape for pl in res.placements}
    moving = {o.id for i in placed_parts for o in parts[i].objects}
    pristine = {i: [o.copy(keep_id=True) for o in parts[i].objects] for i in placed_parts}
    from ..cam.job import sheets_for
    took = [(t, {v.id for s in sheets_for(project, t) for v in project.vectors_for(t, s)} & moving) for t in project.toolpaths
            if t.selection.mode == "layers" and t.sheet_ids is not None]
    source: dict[str, str] = {}
    for s in project.sheets:
        s.vectors = [v for v in s.vectors if v.id not in moving]
    of: dict[str, list[ToolpathDef]] = {}                  # vector -> the toolpaths of chosen vectors it is in
    for t in project.toolpaths:
        if t.selection.mode != "layers":
            for vid in t.selection.vector_ids:
                of.setdefault(vid, []).append(t)
    for pl in res.placements:
        part = parts[pl.shape]
        T = Transform.translate(pl.x, pl.y) @ Transform.rotate(math.radians(pl.angle))
        if pl.copy == 0:
            objs = part.objects
            for o, src in zip(objs, pristine[pl.shape]):
                o.contours = [c.copy() for c in src.contours]
        else:
            objs = [o.copy() for o in pristine[pl.shape]]
        for o, src in zip(objs, pristine[pl.shape]):
            o.transform(T)
            sheets[pl.sheet].vectors.append(o)
            source[o.id] = src.id
            for t in of.get(src.id, ()):                   # (a copy is cut as the vector it is a copy of, on the sheet it is on)
                if o.id != src.id:
                    t.selection.vector_ids.append(o.id)
                if t.sheet_ids is not None and sheets[pl.sheet].id not in t.sheet_ids:
                    t.sheet_ids = [*t.sheet_ids, sheets[pl.sheet].id]
    _follow_layers(project, took, list({s.id: s for s in sheets}.values()), source)
    drilled = []
    if any(job.holes):
        from . import plate_holes as PH
        for k, i in enumerate(res.stock):
            if job.holes[i] is not None:
                made = PH.draw(project, sheets[k], *job.holes[i])
                if made is not None:
                    drilled.append((sheets[k], len(made.holes), len(made.missing)))
    made_from = [settings.containers[i].payload for i in res.stock] if use_plates else [None] * res.sheets
    return NestOutcome(res, sheets, len(res.placements), len(res.unplaced), made_from, parts, list(res.squeezed),
                       suggestion, drilled, list(settings.containers or []) if use_plates else [])


def nest_objects(project: Project, objects: list[VectorObject], settings: NestSettings,
                 quantities: dict[str, int] | None = None, target_sheets: list[Sheet] | None = None,
                 progress: Callable | None = None, cancel: Callable[[], bool] | None = None,
                 stock: list[StockItem] | None = None, use_sheets: list[Sheet] | None = None,
                 new_sheets: bool = True, rotation_rules: dict[str, dict] | None = None,
                 layer_rules: dict[str, dict] | None = None, tilt_step: float = 5.0,
                 choose: Callable[[NestResult, NestResult], bool] | None = None,
                 group_inner: bool = False, fill_holes: bool = False,
                 plate_holes: dict[str, dict] | None = None, area: str = "free", drawn: dict[str, list] | None = None,
                 rest: str = "", fixed_gap: float = 0.0, lines: dict | None = None) -> NestOutcome:
    """Nest ``objects`` onto plates and move them there.

    Without ``stock`` and ``use_sheets`` the parts go onto sheets of ``settings`` size
    (``target_sheets`` are reused, in order, before new sheets are created; one on which something stays is not).

    With them the plates are, in the order they are filled: the free areas of ``use_sheets`` (around
    what stays on them), the ``stock`` plates (leftovers of any shape first) and, when ``new_sheets``
    is set, as many new sheets of ``settings`` size as needed. Stock plates become sheets with their
    own size, outline and thickness.

    ``quantities`` maps a part's root object id to the number of copies.

    ``rotation_rules`` (part root id) and ``layer_rules`` (layer id) say how far parts may turn, see
    :func:`rotation_angles`; a part's own rule wins over its layer's (``{"mode": "inherit"}`` or none
    means its layer's), then the angles of ``settings`` are used. ``tilt_step`` is the step of limited rotation.

    With squeezing set in ``settings`` (squeeze_angle / squeeze_margin) the nesting may find a better
    layout with parts tilted a little or closer to the edge: ``choose(layout, better)`` says whether to
    take it (``None``: no).

    ``group_inner``: the inner pieces of a part, the pieces in its holes, stay with it and move
    with it; otherwise they are parts of their own. ``fill_holes``: other parts may be placed in the holes of
    a part (a hole that holds a piece that stays is not used).

    ``plate_holes``: the screw holes to make on every plate, by the id of a sheet, of a plate of the stock (one that carries
    ``holes`` needs no entry) or ``"reserve"`` (the new sheets): settings as in :mod:`iyicam.nesting.plate_holes`.

    ``area`` ("free", "past", "drawn") and ``drawn`` (sheet id -> rectangles): which part of the sheets with parts on them
    is nested onto (:func:`iyicam.nesting.stock.free_area`). ``rest`` ("past", "all"): what is left of every sheet is drawn
    on it afterwards (:func:`iyicam.nesting.stock.draw_rest`). ``fixed_gap``: the gap to the parts that are on those sheets
    already, when it is more than the one between parts. ``lines``: the settings of the alignment lines made on every sheet
    used (:mod:`iyicam.nesting.align`).

    ``cancel()`` is asked all the time; when it says yes ``NestCancelled`` is raised and nothing is changed.
    The three steps are also available alone: :func:`prepare_nesting`, :func:`run_nesting` (the long one,
    for a thread) and :func:`apply_nesting`.
    """
    job = prepare_nesting(project, objects, settings, quantities, target_sheets, stock, use_sheets, new_sheets,
                          rotation_rules, layer_rules, tilt_step, group_inner, fill_holes, plate_holes, area, drawn, fixed_gap)
    out = apply_nesting(job, run_nesting(job, progress, cancel), choose)
    if lines is not None:
        from . import align
        out.lines = [align.draw(project, s, lines) for s in {s.id: s for s in out.sheets}.values()]
    if rest:
        from .stock import draw_rest
        draw_rest(project, out.sheets, rest, settings.spacing, settings.min_leftover)
    return out
