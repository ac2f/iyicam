"""Stock plates for nesting: leftovers drawn as vectors, the leftover of a cut sheet, free areas of sheets."""
from __future__ import annotations

from ..core import clip
from ..core.document import Project, Sheet, VectorObject
from ..core.stock import StockItem, normalized
from .nest import Container
from .parts import _region, group_parts, part_outline

__all__ = ["AREAS", "RESTS", "StockItem", "draw_rest", "free_area", "to_container", "sheet_container", "stock_from_vectors", "leftover_of_sheet", "use_up"]


def wide_enough(polys, min_width: float):
    """The part of the material ``polys`` where a disc of ``min_width`` fits (its corners kept sharp): strips and pockets
    narrower than that are left out."""
    if min_width <= 0 or not polys:
        return polys
    opened = clip.offset(clip.offset(polys, -min_width / 2, "round"), min_width / 2, "miter")
    return clip.boolean(opened, polys, "intersection") if opened else []


def to_container(item: StockItem, min_width: float = 0.0) -> Container:
    """A plate of the stock; a leftover of a shape of its own without its arms narrower than ``min_width``. A plain
    rectangle, and a plate narrower than that as a whole, are as they are: they were kept on purpose."""
    region = item.region()
    if min_width > 0 and item.leftover and item.outline and min(item.width, item.height) >= min_width:
        wide = wide_enough(clip.normalize(region), min_width)
        if wide:
            region = wide
    return Container(region, [], item.quantity, item.leftover, item.name, item)


AREAS = ("free", "past", "drawn")   # which part of a sheet with parts on it is nested onto (see free_area)


def _rect(r) -> clip.Poly:
    x0, x1 = sorted((float(r[0]), float(r[2])))
    y0, y1 = sorted((float(r[1]), float(r[3])))
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def free_area(sheet: Sheet, moving: set[str] | None = None, area: str = "free", drawn=(), min_width: float = 0.0,
              aside: set[str] | None = None, tol: float = 0.05, room: float = 0.0,
              groups: list | None = None, farther: float = 0.0) -> tuple[list[clip.Poly], list[clip.Poly]]:
    """``(the material of the sheet that may be nested onto, the parts that stay on it)``, in the coordinates of the sheet.

    ``area``: "free" - every free spot; "past" - only past the parts that stay: the whole of the rectangle round them (and
    ``room`` more) is taken for gone, as the material between and around parts that were cut is; "drawn" - only inside the
    rectangles ``drawn`` (x0, y0, x1, y1), all of it as it was drawn on purpose (none drawn: every free spot). What is
    narrower than ``min_width`` is left out of the first two. ``moving``: ids of vectors that do not stay, ``aside``: ids
    of vectors that stay but are no part (screw holes): the rectangle round the parts does not reach out to them.
    ``groups``: the parts that stay and their outlines, when they are known already. ``farther``: so much more is kept off the
    parts that stay than off anything else (they are taken for that much bigger)."""
    if groups is None:
        fixed = [o for o in sheet.vectors if not moving or o.id not in moving]
        groups = [(part, part_outline(part, tol)) for part in group_parts(fixed, tol)]
    if farther > 0:
        groups = [(part, outline if aside and part.root.id in aside else
                   [p for p, _ in clip.polytree(clip.offset(clip.normalize(outline, "nonzero"), farther, "round", arc_tol=tol), "nonzero")])
                  for part, outline in groups]
    obstacles = [p for _, outline in groups for p in outline]
    material = clip.normalize(sheet.region())
    usable = clip.boolean(material, clip.normalize(obstacles, "nonzero"), "difference") if obstacles and material else material
    if area == "drawn" and drawn:
        return (clip.boolean(usable, clip.union([_rect(r) for r in drawn]), "intersection") if usable else []), obstacles
    if area == "past" and usable:
        parts = [p for part, outline in groups if not aside or part.root.id not in aside for p in outline]
        on = clip.boolean(clip.normalize(parts, "nonzero"), material, "intersection") if parts else []
        pts = [pt for p in on for pt in p]                # (a part that lies beside the sheet was not cut from it)
        if pts:
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            box = _rect((min(xs) - room, min(ys) - room, max(xs) + room, max(ys) + room))
            usable = clip.boolean(usable, [box], "difference")
    if min_width > 0 and obstacles and min(sheet.width, sheet.height) >= min_width:   # (a narrow sheet as a whole: as it is)
        usable = wide_enough(usable, min_width)
    return usable, obstacles


def sheet_container(sheet: Sheet, moving: set[str] | None = None, tol: float = 0.05, min_width: float = 0.0,
                    area: str = "free", drawn=(), aside: set[str] | None = None, farther: float = 0.0) -> Container:
    """The free area of a sheet: its material, with the parts that stay on it as obstacles.

    Vectors in ``moving`` (the ones being nested) do not count. With ``min_width`` the material left between those parts
    that is narrower than that (strips between cuts, pockets closed in by parts) is an obstacle too: no part is put there.
    ``area``, ``drawn``, ``aside``, ``farther``: which part of the sheet is nested onto (:func:`free_area`); the rest is an obstacle."""
    usable, obstacles = free_area(sheet, moving, area, drawn, min_width, aside, tol, farther=farther)
    limited = (min_width > 0 and obstacles) or (area == "past" and obstacles) or (area == "drawn" and drawn)
    if limited:
        taken = clip.normalize(obstacles, "nonzero") if obstacles else []
        material = clip.normalize(sheet.region())
        free = clip.boolean(material, taken, "difference") if taken else material
        rest = (clip.boolean(free, usable, "difference") if usable else free) if free else []
        # (a ring that is left out is closed: what may be used inside it lies in it as a hole, which an obstacle keeps)
        rest = [q for q in rest if abs(clip.area([q])) > 1.0 or clip.area([q]) < 0]
        obstacles = obstacles + rest
    return Container(sheet.region(), obstacles, 1, True, sheet.name, sheet)


def stock_from_vectors(objects: list[VectorObject], quantity: int = 1, leftover: bool = True,
                       tol: float = 0.05) -> list[StockItem]:
    """One plate per closed outline among the vectors; closed vectors inside it are holes of the plate.

    This is how a leftover is entered by drawing (or importing) its outline."""
    items = []
    for part in group_parts(objects, tol):
        polys = _region(part.root, tol)
        for m in part.members:
            polys += _region(m, tol)
        polys = clip.normalize(polys)
        if not polys:
            continue
        w, h, outline = normalized(polys)
        items.append(StockItem(part.root.name or f"Leftover {len(items) + 1}", w, h, outline, quantity, leftover))
    return items


def waste_of_sheet(sheet: Sheet, vectors: list[VectorObject], clearance: float = 3.0, min_width: float = 30.0,
                   min_area: float = 2500.0, holes: bool = True, edge: float = 0.0,
                   tol: float = 0.05) -> list[tuple[clip.Poly, list[clip.Poly]]]:
    """What is left of a sheet once the parts among ``vectors`` are cut out, piece by piece (outline, holes), the biggest first.

    ``clearance``: how far the cuts reach round the parts; strips narrower than ``min_width`` and pieces smaller than
    ``min_area`` are left out; ``holes``: the material in the holes of the parts counts, too; ``edge``: a border of the
    sheet that does not."""
    material = clip.normalize(sheet.region())
    if edge > 0:
        material = clip.offset(material, -edge, "miter")
    parts = [(part, part_outline(part, tol)) for part in group_parts(vectors, tol)]
    used = [p for _, outline in parts for p in outline]
    left = clip.boolean(material, clip.offset(used, clearance), "difference") if used else material
    if holes:                                   # (a hole of a part is cut out as well: a piece that falls out)
        gaps = [(ring, abs(clip.area([ring]))) for part, _ in parts for ring in part.holes]
        sizes = [(o, abs(clip.area(o))) for _, o in parts]
        for ring, size in gaps:
            piece = clip.offset(clip.normalize([ring], "nonzero"), -clearance)
            within = [q for o, a in sizes if a < size for q in o]          # (parts that lie in the hole)
            if piece and within:
                piece = clip.boolean(piece, clip.offset(within, clearance), "difference")
            if piece:
                left = clip.boolean(left, clip.boolean(piece, material, "intersection"), "union")
    if min_width > 0 and left:
        opened = clip.offset(clip.offset(left, -min_width / 2, "round"), min_width / 2, "miter")
        left = clip.boolean(opened, left, "intersection")  # the opening only ever takes material away
    out = []
    for outer, inner in clip.polytree(left):
        area = abs(clip.area([outer])) - sum(abs(clip.area([h])) for h in inner)
        if area >= max(min_area, 1e-6):
            out.append((area, outer, inner))
    out.sort(key=lambda p: -p[0])
    return [(outer, inner) for _, outer, inner in out]


RESTS = ("past", "all")      # what is drawn as the rest of a sheet: past its parts | everything round them


def draw_rest(project: Project, sheets: list[Sheet], how: str = "past", room: float = 4.0, min_width: float = 0.0,
              min_area: float = 2500.0) -> list[VectorObject]:
    """What is left of ``sheets`` as closed vectors in their place, on the layer Waste (the rest drawn there before goes).

    "past": what lies past the parts, the one piece that can be used again as a plate; "all": everything round the parts.
    ``room``: how far the cuts reach round the parts. Nothing of it is in the way of a later nesting."""
    from ..core import scope, vectorops
    from ..core.document import Layer
    from .parts import WASTE_LAYER, not_parts, waste_ids
    from .plate_holes import is_hole
    made: list[VectorObject] = []
    for sheet in {s.id: s for s in sheets}.values():
        old = waste_ids(project, sheet)
        if old:
            project.remove_vectors(old)
        aside = not_parts(project, sheet)
        if how == "past":
            holes = {o.id for o in sheet.vectors if is_hole(project, o)}
            usable, _ = free_area(sheet, aside, "past", min_width=min_width, room=room)
            if usable and holes:            # (the screw holes past the parts are holes of the piece)
                usable = clip.boolean(usable, clip.normalize([p for o in sheet.vectors if o.id in holes for p in _region(o, 0.05)],
                                                             "nonzero"), "difference")
            pieces = [(outer, inner) for outer, inner in clip.polytree(usable)
                      if abs(clip.area([outer])) - sum(abs(clip.area([h])) for h in inner) >= min_area]
            pieces.sort(key=lambda p: -abs(clip.area([p[0]])))
        else:
            pieces = waste_of_sheet(sheet, [o for o in sheet.vectors if o.id not in aside], room, min_width, min_area, False)
        if not pieces:
            continue
        layer = scope.layer_for(project, project.layer_by_name(WASTE_LAYER) or Layer(WASTE_LAYER, "#8d6e63"), sheet)
        for k, (outer, inner) in enumerate(pieces, 1):
            o = VectorObject(vectorops.polys_to_contours([outer] + inner), layer.id, f"Rest {k}")
            sheet.vectors.append(o)
            made.append(o)
    return made


def leftover_of_sheet(sheet: Sheet, clearance: float = 3.0, min_width: float = 30.0, min_area: float = 2500.0,
                      tol: float = 0.05, skip=()) -> list[StockItem]:
    """The material that is left on a sheet once its parts are cut out, as plates for the next job.

    ``clearance`` is how far the cuts reach round the parts (the tool radius and a little more),
    strips narrower than ``min_width`` and pieces smaller than ``min_area`` are not worth keeping. ``skip``: ids of vectors
    that use no material (the waste drawn on the sheet, ``parts.waste_ids``)."""
    material = clip.normalize(sheet.region())
    used = [p for part in group_parts([v for v in sheet.vectors if v.id not in skip], tol) for p in part_outline(part, tol)]
    left = clip.boolean(material, clip.offset(used, clearance), "difference") if used else material
    if min_width > 0 and left:
        opened = clip.offset(clip.offset(left, -min_width / 2, "round"), min_width / 2, "miter")
        left = clip.boolean(opened, left, "intersection")  # the opening only ever takes material away
    items = []
    for outer, holes in clip.polytree(left):
        if abs(clip.area([outer])) - sum(abs(clip.area([h])) for h in holes) < min_area:
            continue
        w, h, outline = normalized([outer] + holes)
        items.append(StockItem(f"{sheet.name} leftover {len(items) + 1}", w, h, outline, 1, True, sheet.thickness))
    items.sort(key=lambda it: -it.area)
    return items


def use_up(stock: list[StockItem], made_from: list) -> list[StockItem]:
    """The stock after plates were used: plates with a quantity are counted down, used up ones leave.

    ``made_from`` is what every sheet of a nesting was made from (``NestOutcome.plates``)."""
    used: dict[str, int] = {}
    for m in made_from:
        if isinstance(m, StockItem):
            used[m.id] = used.get(m.id, 0) + 1
    import dataclasses
    keep = []
    for it in stock:
        n = used.get(it.id, 0)
        if it.quantity > 0 and n:
            left = it.quantity - n
            if left <= 0:
                continue
            it = dataclasses.replace(it, quantity=left)        # (a copy: the item somebody else holds is not changed, and 0 means "as many as needed")
        keep.append(it)
    return keep
