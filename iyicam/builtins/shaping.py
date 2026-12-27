"""Shaping as in CorelDRAW (combine, break apart, inside from outside, divide, cut with a line ...), colours, the order the
vectors lie in, and the waste of a sheet as vectors."""
from __future__ import annotations

from ..core import clip, colour, vectorops
from ..core.commands import Command, CommandError
from ..core.document import Layer, VectorObject
from ..core.params import Param
from ..nesting.parts import WASTE_LAYER, not_parts

SHAPE = "Vectors/Shaping"
COLOUR = "Vectors/Colours"
ORDER = "Vectors/Order"

MOST_PIECES = 3000            # of a division: more is a mistake (hundreds of shapes over one another)
SLIT = 0.002                  # mm: the width of a cut "without a gap"


def shapes_of(ctx) -> list[VectorObject]:
    return [o for o in ctx.selected if o.picture is None]


def with_area(ctx, what: str, shaping=None) -> list:
    """The selected vectors a command that joins or cuts areas works on.  An open line has none: it stays as it is, which is
    said, instead of going with the ones it was selected with.  ``shaping``: the vector that shapes the others."""
    sel = [o for o in ctx.selected if o.picture is None and any(c.closed for c in o.contours)]
    if not sel:
        raise CommandError(f"{what} works on closed vectors")
    if shaping is not None and shaping not in sel:
        raise CommandError(f"{what}: the vector that shapes the others is open, it has to be closed")
    lines = len(shapes_of(ctx)) - len(sel)
    if lines:
        ctx.warn(f"{what}: {lines} open vector(s) have no area and stay as they are")
    return sel


def lines_of(o) -> list:
    """The open contours of a vector: they stay in it when its area is cut."""
    return [c for c in o.contours if not c.closed]


# -- combine / break apart ---------------------------------------------------------------------------------------------

def _combine(ctx, v):
    """One vector of all the selected ones: where they lie over one another is a hole (even-odd), as CorelDRAW's Combine."""
    from ..core import vecgroups
    sel = shapes_of(ctx)
    if len(sel) < 2:
        raise CommandError("Select at least two vectors to combine")
    ids = [o.id for o in sel]
    ctx.remove(ids)
    new = ctx.add_object(vecgroups.combine(sel, sel[0].layer_id, sel[0].name or "Combined").look_like(sel[0]))
    ctx.became.update({i: [new.id] for i in ids})
    ctx.select([new.id])


def _break_apart(ctx, v):
    """Every contour a vector of its own, in the colours of the whole; the smaller ones over the bigger ones."""
    ids, kept = [], []
    for o in shapes_of(ctx):
        if len(o.contours) < 2:
            kept.append(o.id)
            continue
        made = []
        for i, c in enumerate(o.contours):
            n = VectorObject([c], o.layer_id, o.name).look_like(o)
            n.locked_starts = [0] if i in o.locked_starts else []
            made.append(n)
        # (a letter's hole would lie hidden under the letter)
        made.sort(key=lambda n: -(n.bbox().width * n.bbox().height))
        at = next(k for k, q in enumerate(ctx.sheet.vectors) if q.id == o.id)
        ctx.sheet.vectors[at:at + 1] = made
        ctx.changed = True
        ctx.became[o.id] = [n.id for n in made]
        ids += [n.id for n in made]
    if not ids:
        raise CommandError("Nothing to break apart: every selected vector is one contour")
    ctx.select(ids + kept)
    ctx.message(f"{len(ids)} vectors")


def _depths(contours) -> list[int]:
    """How many of the other closed contours each contour lies in (an open line: in how many closed ones)."""
    rings = [c.flatten(0.02) if c.closed else None for c in contours]
    boxes = [c.bbox() for c in contours]
    out = []
    for i, c in enumerate(contours):
        pts = rings[i] or c.flatten(0.02)
        n = 0
        for j, ring in enumerate(rings):
            if ring is None or j == i:
                continue
            a, b = boxes[i], boxes[j]
            if a.xmin < b.xmin - 1e-6 or a.ymin < b.ymin - 1e-6 or a.xmax > b.xmax + 1e-6 or a.ymax > b.ymax + 1e-6:
                continue
            if a.width * a.height >= b.width * b.height:           # (twins on one spot are not in each other)
                continue
            sides = [clip.point_in(p, ring) for p in pts[:: max(1, len(pts) // 24)]]
            if any(s == 1 for s in sides) and not any(s == 0 for s in sides):
                n += 1
        out.append(n)
    return out


def _separate(ctx, v):
    """The outside of a vector apart from what lies in it."""
    ids, inside_ids, done = [], [], 0
    layer = None
    for o in shapes_of(ctx):
        d = _depths(o.contours) if len(o.contours) > 1 else [0]
        if v["how"] == "pieces":
            groups = _pieces(o.contours, d)
        elif v["how"] == "levels":
            groups = [[i for i, k in enumerate(d) if k == lev] for lev in range(max(d) + 1)]
        else:
            groups = [[i for i, k in enumerate(d) if k == 0], [i for i, k in enumerate(d) if k > 0]]
        groups = [g for g in groups if g]
        if len(groups) < 2:
            ids.append(o.id)
            continue
        done += 1
        made = []
        for n, g in enumerate(groups):
            inner = n > 0 and v["how"] != "pieces"
            if inner and v["inside"] == "delete":
                continue
            lid = o.layer_id
            if inner and v["inside"] == "layer":
                if layer is None:
                    from ..core import scope
                    p = ctx.project
                    layer = scope.layer_for(p, p.layer_by_name("Inside") or Layer("Inside", "#8e24aa"), ctx.sheet)
                lid = layer.id
            q = VectorObject([o.contours[i] for i in g], lid, o.name if n == 0 or not inner else f"{o.name or 'Vector'} (inside)")
            q.look_like(o)
            q.locked_starts = [k for k, i in enumerate(g) if i in o.locked_starts]
            made.append(q)
            (inside_ids if inner else ids).append(q.id)
        at = next(k for k, q in enumerate(ctx.sheet.vectors) if q.id == o.id)
        ctx.sheet.vectors[at:at + 1] = made
        ctx.changed = True
        ctx.became[o.id] = [q.id for q in made]
    if not done:
        raise CommandError("Nothing to separate: no selected vector has an outline inside another one "
                           "(vectors that are apart already: Combine them first)")
    ctx.select(inside_ids if inside_ids and v["select"] == "inside" else ids if v["select"] == "outside" else ids + inside_ids)
    ctx.message(f"{done} vector(s) separated")


def _pieces(contours, d) -> list[list[int]]:
    """Every outline with the holes right in it (the letters of a word one by one)."""
    outs = [i for i, k in enumerate(d) if k % 2 == 0]
    groups = {i: [i] for i in outs}
    rings = {i: contours[i].flatten(0.02) for i in outs if contours[i].closed}
    for i, k in enumerate(d):
        if k % 2 == 0:
            continue
        p = contours[i].flatten(0.02)
        p = p[len(p) // 3]
        for j in outs:
            if d[j] == k - 1 and j in rings and clip.point_in(p, rings[j]) != 0:
                groups[j].append(i)
                break
        else:
            groups[i] = [i]
    return list(groups.values())


# -- overlaps ----------------------------------------------------------------------------------------------------------

def _exclude(ctx, v):
    """One vector of what the selected ones cover an odd number of times: where two lie over one another nothing is left."""
    sel = with_area(ctx, "Exclude Overlaps")
    out = vectorops.polys_to_contours(vectorops.region([c for o in sel for c in o.contours]))
    if not out:
        raise CommandError("Exclude Overlaps: nothing is left of the selection")
    out += [c for o in sel for c in lines_of(o)]
    ctx.remove([o.id for o in sel])
    ctx.select([ctx.add(out, sel[0].layer_id, "Excluded").look_like(sel[0]).id])


def _divide(ctx, v):
    """The selection cut up along every line of it: each piece a vector, in the colours of what lay on top there."""
    order = {o.id: i for i, o in enumerate(ctx.sheet.vectors)}
    sel = sorted(with_area(ctx, "Divide"), key=lambda o: order.get(o.id, 0))
    pieces: list[tuple[VectorObject, list]] = []
    seen: list = []
    for o in sel:
        r = vectorops.region(o.contours)
        new = []
        for who, p in pieces:
            both = clip.boolean(p, r, "intersection")
            if not both:
                new.append((who, p))
                continue
            new.append((o, both))
            rest = clip.boolean(p, r, "difference")
            if rest:
                new.append((who, rest))
        alone = clip.boolean(r, seen, "difference") if seen else r
        if alone:
            new.append((o, alone))
        seen = clip.boolean(seen, r, "union") if seen else r
        pieces = new
        if len(pieces) > MOST_PIECES:
            raise CommandError(f"That makes more than {MOST_PIECES} pieces: select fewer vectors")
    made = []
    for who, p in pieces:
        for outer, holes in clip.polytree(p):
            if abs(clip.area([outer])) < v["smallest"]:
                continue
            made.append(ctx.add(vectorops.polys_to_contours([outer] + holes), who.layer_id, who.name or "Piece",
                                select=False).look_like(who).id)
    if not v["keep"]:
        ctx.remove([o.id for o in sel])
    ctx.select(made)
    ctx.message(f"{len(made)} pieces")


def _knife(ctx, v):
    """The open lines of the selection cut its closed vectors apart."""
    sel = shapes_of(ctx)
    lines = [c.flatten(0.01) for o in sel for c in o.contours if not c.closed]
    solid = [o for o in sel if any(c.closed for c in o.contours) and all(c.closed for c in o.contours)]
    if not lines or not solid:
        raise CommandError("Select the vectors to cut and at least one open line across them")
    gap = max(SLIT, v["gap"])
    slit = clip.offset_lines(lines, gap / 2, "butt", "miter")
    ids, cut = [], 0
    for o in solid:
        r = vectorops.region(o.contours)
        before = clip.polytree(r)
        after = clip.polytree(clip.boolean(r, slit, "difference"))
        if len(after) <= len(before):                # (a line that ends in the shape cuts nothing off)
            ids.append(o.id)
            continue
        cut += 1
        made = [ctx.add(vectorops.polys_to_contours([outer] + holes), o.layer_id, o.name, select=False).look_like(o).id
                for outer, holes in after if abs(clip.area([outer])) > 1e-3]
        ctx.remove([o.id])
        ctx.became[o.id] = made
        ids += made
    if not cut:
        raise CommandError("No line goes right across a selected vector: nothing was cut")
    if not v["keep_line"]:
        ctx.remove([o.id for o in sel if all(not c.closed for c in o.contours)])
    ctx.select(ids)
    ctx.message(f"{cut} vector(s) cut into {len(ids)} pieces")


# -- pictures ----------------------------------------------------------------------------------------------------------

def _picture_in(ctx, v):
    """A picture shown only inside a shape (CorelDRAW's PowerClip)."""
    pics = [o for o in ctx.selected if o.picture is not None]
    forms = [o for o in shapes_of(ctx) if any(c.closed for c in o.contours)]
    if not pics or not forms:
        raise CommandError("Select a picture and the closed vector it is to be shown in")
    form = [c for o in forms for c in o.contours if c.closed]
    for o in pics:
        ctx.replace(o, o.contours[:1] + [c.copy() if hasattr(c, "copy") else c for c in form])
    if not v["keep"]:
        ctx.remove([o.id for o in forms])
    ctx.select([o.id for o in pics])


def _picture_out(ctx, v):
    """The whole picture again."""
    pics = [o for o in ctx.selected if o.picture is not None and len(o.contours) > 1]
    if not pics:
        raise CommandError("Select a picture that is shown in a shape")
    ids = []
    for o in pics:
        if v["keep"]:
            ids.append(ctx.add(list(o.contours[1:]), o.layer_id, "Shape", select=False).id)
        ctx.replace(o, o.contours[:1])
    ctx.select([o.id for o in pics] + ids)


# -- colours -----------------------------------------------------------------------------------------------------------

def _fill(ctx, v):
    kind = v["kind"]
    if kind == "none":
        fill = None
    elif kind == "colour":
        fill = v["colour"]
    else:
        stops = [(0.0, v["colour"]), (1.0, v["colour2"])]
        fill = colour.Gradient(kind, (v["angle"],) if kind == "linear" else (v["x"] / 100, v["y"] / 100), stops).text()
    if fill is not None and colour.valid_fill(fill) is None:
        raise CommandError("A colour is # and six digits (red, green, blue), for example #e31e24")
    n = 0
    for o in shapes_of(ctx):
        if fill is None or any(c.closed for c in o.contours):
            o.fill = fill
            n += 1
    if not n:
        raise CommandError("Only closed vectors can be filled")
    ctx.changed = True
    ctx.select(ctx.selection_ids)


def _line(ctx, v):
    if v["line"] == "own" and not colour.is_hex(v["colour"]):
        raise CommandError("A colour is # and six digits (red, green, blue), for example #e31e24")
    for o in shapes_of(ctx):
        o.stroke = {"none": colour.NONE, "layer": None}.get(v["line"], v["colour"])
        o.stroke_width = 0.0 if v["line"] == "none" else v["width"]
    ctx.changed = True
    ctx.select(ctx.selection_ids)


def _no_colours(ctx, v):
    for o in shapes_of(ctx):
        o.fill, o.stroke, o.stroke_width = None, None, 0.0
    ctx.changed = True
    ctx.select(ctx.selection_ids)


def _copy_colours(ctx, v):
    """The first selected vectors take the colours of the last selected one."""
    sel = shapes_of(ctx)
    if len(sel) < 2:
        raise CommandError("Select the vectors to change, then the one whose colours they take")
    for o in sel[:-1]:
        o.look_like(sel[-1])
    ctx.changed = True
    ctx.select(ctx.selection_ids)


def shown_colour(ctx, o: VectorObject, what: str) -> str:
    """The colour a vector is known by: of its fill, of its line, or of the fill (without one: the line)."""
    if what != "line" and o.fill:
        return colour.one_colour(o.fill)
    if what == "fill":
        return colour.NONE
    if o.stroke and o.stroke != colour.NONE:
        return o.stroke
    layer = ctx.project.layer(o.layer_id)
    return colour.NONE if o.stroke == colour.NONE else (layer.color.lower() if layer else "#000000")


def _select_colour(ctx, v):
    if not ctx.selected:
        raise CommandError("Select a vector first")
    want = {shown_colour(ctx, o, v["by"]) for o in shapes_of(ctx)}
    ctx.select([o.id for o in ctx.sheet.vectors if o.picture is None and shown_colour(ctx, o, v["by"]) in want])


def _layers_by_colour(ctx, v):
    """Every colour a layer of its own: a drawing that says with colours what is to be cut, engraved ..."""
    from ..core import scope
    p = ctx.project
    objs = shapes_of(ctx) or [o for o in ctx.sheet.vectors if o.picture is None and _free(ctx, o)]
    by: dict[str, list] = {}
    for o in objs:
        c = shown_colour(ctx, o, v["by"])
        if c != colour.NONE:
            by.setdefault(c, []).append(o)
    if not by:
        raise CommandError("No vector with a colour")
    if len(by) > 100:
        raise CommandError(f"{len(by)} colours would make as many layers: too many")
    for c, some in by.items():
        name = f"Colour {c}"
        layer = scope.layer_for(p, p.layer_by_name(name) or Layer(name, c), ctx.sheet)
        for o in some:
            o.layer_id = layer.id
    ctx.changed = True
    ctx.message(f"{sum(map(len, by.values()))} vectors on {len(by)} layers")


def _free(ctx, o) -> bool:
    layer = ctx.project.layer(o.layer_id)
    return layer is None or (layer.visible and not layer.locked)


# -- the order ---------------------------------------------------------------------------------------------------------

def _order(where: str):
    def run(ctx, v):
        chosen = set(ctx.selection_ids)
        vs = ctx.sheet.vectors
        if where in ("front", "back"):
            mine, others = [o for o in vs if o.id in chosen], [o for o in vs if o.id not in chosen]
            ctx.sheet.vectors = others + mine if where == "front" else mine + others
        else:
            vs = list(vs)
            idx = range(len(vs) - 2, -1, -1) if where == "forward" else range(1, len(vs))
            step = 1 if where == "forward" else -1
            for i in idx:
                if vs[i].id in chosen and vs[i + step].id not in chosen:
                    vs[i], vs[i + step] = vs[i + step], vs[i]
            ctx.sheet.vectors = vs
        ctx.changed = True
        ctx.select(ctx.selection_ids)
    return run


# -- the waste ---------------------------------------------------------------------------------------------------------

def _waste(ctx, v):
    """What is left of the sheet once its parts are cut out, as closed vectors in their place."""
    from ..core import scope
    from ..nesting.stock import waste_of_sheet
    sheet, project = ctx.sheet, ctx.project
    skip = not_parts(project, sheet)
    chosen = [o for o in ctx.selected if o.id not in skip] if v["parts"] == "selected" else \
        [o for o in sheet.vectors if o.id not in skip]
    if v["parts"] == "selected" and not chosen:
        raise CommandError("Select the parts first (or choose: every vector of the sheet)")
    pieces = waste_of_sheet(sheet, chosen, v["clearance"], v["min_width"], v["min_area"], v["holes"], v["edge"])
    old = {o.id for o in sheet.vectors if (l := project.layer(o.layer_id)) is not None and l.name == WASTE_LAYER}
    if v["replace"] and old:
        ctx.remove(old)
    if not pieces:
        raise CommandError("No waste that big is left on the sheet")
    layer = scope.layer_for(project, project.layer_by_name(WASTE_LAYER) or Layer(WASTE_LAYER, "#8d6e63"), sheet)
    made, total = [], 0.0
    for k, (outer, holes) in enumerate(pieces, 1):
        total += abs(clip.area([outer])) - sum(abs(clip.area([h])) for h in holes)
        made.append(VectorObject(vectorops.polys_to_contours([outer] + holes), layer.id, f"Waste {k}"))
    if v["together"]:
        one = VectorObject([c for o in made for c in o.contours], layer.id, "Waste")
        made = [one]
    for o in made:
        ctx.add_object(o, select=False)
    ctx.select([o.id for o in made])
    whole = abs(clip.area(clip.normalize(sheet.region())))
    ctx.data.update(pieces=len(pieces), area=total, percent=100 * total / whole if whole else 0.0)
    ctx.message(f"Waste: {len(pieces)} piece(s), {total / 1e6:.3f} m², {100 * total / max(whole, 1e-9):.1f}% of the sheet")


def commands() -> list[Command]:
    keep = Param("keep", "Keep original", "bool", False)
    return [
        Command("create.waste", "Draw the Waste Material...", _waste, "Vectors", [
            Param("parts", "The parts", "choice", "all",
                  choices=[("all", "Every vector of the sheet"), ("selected", "The selected vectors")]),
            Param("clearance", "The cuts reach round the parts", "length", 6.0, min=0.0,
                  help="The diameter of the cutter for parts that are cut out along their outside, and a little more"),
            Param("edge", "Leave out along the edge of the sheet", "length", 0.0, min=0.0,
                  help="A border of the sheet that is of no use (clamps, a rough edge)"),
            Param("min_width", "Leave out what is narrower than", "length", 30.0, min=0.0,
                  help="Strips between the parts that are of no use. 0 = all of the waste"),
            Param("min_area", "Leave out pieces smaller than (mm²)", "float", 2500.0, min=0.0, decimals=0),
            Param("holes", "Also the waste in the holes of the parts", "bool", True),
            Param("together", "All of it as one vector", "bool", False),
            Param("replace", "Replace the waste drawn before (this sheet)", "bool", True)],
                tooltip="What is left of the sheet once its parts are cut out, as closed vectors on the layer Waste, in their "
                        "place: to cut it up, to put something on it, or to keep it as a plate of the stock"),
        # shaping
        Command("shape.exclude", "Exclude Overlaps", _exclude, SHAPE, min_selection=2,
                tooltip="One vector; where two of the selected ones lie over one another nothing is left"),
        Command("shape.divide", "Divide into Pieces...", _divide, SHAPE, [
            keep, Param("smallest", "Leave out pieces smaller than (mm²)", "float", 0.01, min=0.0)], min_selection=2,
                tooltip="The overlapping vectors cut up along every line: each piece a vector of its own, with no overlap"),
        Command("shape.knife", "Cut with a Line (Knife)...", _knife, SHAPE, [
            Param("gap", "Gap between the pieces", "length", 0.0, min=0.0),
            Param("keep_line", "Keep the line", "bool", False)], min_selection=2,
                tooltip="The open lines of the selection cut its closed vectors apart"),
        Command("shape.combine", "Combine", _combine, SHAPE, min_selection=2, shortcut="Ctrl+L",
                tooltip="One vector of the selected ones; one inside another is its hole"),
        Command("shape.break_apart", "Break Apart", _break_apart, SHAPE, min_selection=1, shortcut="Ctrl+K",
                tooltip="Every contour of the selected vectors a vector of its own"),
        Command("shape.separate", "Separate Inside from Outside...", _separate, SHAPE, [
            Param("how", "Separate", "choice", "inside",
                  choices=[("inside", "The outside, and all that lies in it"),
                           ("levels", "Every level (outside, holes, islands in the holes ...)"),
                           ("pieces", "Every piece with its own holes (letter by letter)")]),
            Param("inside", "What lies inside", "choice", "keep", visible={"how": ["inside", "levels"]},
                  choices=[("keep", "Stays on its layer, as a vector of its own"), ("layer", "Goes to the layer Inside"),
                           ("delete", "Is deleted (only the outside stays)")]),
            Param("select", "Select afterwards", "choice", "both",
                  choices=[("both", "Both"), ("inside", "The inside"), ("outside", "The outside")])], min_selection=1,
                tooltip="The outer outline of a vector apart from the outlines in it"),
        Command("shape.picture_in", "Picture into a Shape...", _picture_in, SHAPE, [
            Param("keep", "Keep the shape as a vector", "bool", True)], min_selection=2,
                tooltip="The selected picture is shown only inside the selected vector (CorelDRAW's PowerClip)"),
        Command("shape.picture_out", "Take the Picture out of the Shape...", _picture_out, SHAPE, [
            Param("keep", "The shape becomes a vector", "bool", True)], min_selection=1),
        # colours
        Command("colour.fill", "Fill...", _fill, COLOUR, [
            Param("kind", "Fill", "choice", "colour",
                  choices=[("colour", "One colour"), ("linear", "From one colour to another"),
                           ("radial", "From the middle outwards"), ("none", "No fill")]),
            Param("colour", "Colour", "colour", "#e31e24", visible={"kind": ["colour", "linear", "radial"]}),
            Param("colour2", "To the colour", "colour", "#ffffff", visible={"kind": ["linear", "radial"]}),
            Param("angle", "Angle", "angle", 0.0, visible={"kind": "linear"}, help="0: from left to right"),
            Param("x", "Middle, from the left", "percent", 50.0, min=0.0, max=100.0, visible={"kind": "radial"}),
            Param("y", "Middle, from below", "percent", 50.0, min=0.0, max=100.0, visible={"kind": "radial"})],
                min_selection=1, shortcut="F11"),
        Command("colour.line", "Outline...", _line, COLOUR, [
            Param("line", "Outline", "choice", "own",
                  choices=[("own", "A colour of its own"), ("layer", "The colour of its layer"), ("none", "No outline")]),
            Param("colour", "Colour", "colour", "#2b2a29", visible={"line": "own"}),
            Param("width", "Width (0 = as thin as can be)", "length", 0.0, min=0.0, visible={"line": ["own", "layer"]})],
                min_selection=1, shortcut="F12", tooltip="How the line is drawn; the cut is not changed by it"),
        Command("colour.none", "Remove Colours", _no_colours, COLOUR, min_selection=1,
                tooltip="No fill, a thin line in the colour of the layer"),
        Command("colour.copy", "Take the Colours of the Last Selected", _copy_colours, COLOUR, min_selection=2),
        Command("colour.select", "Select the Same Colour...", _select_colour, COLOUR, [
            Param("by", "By", "choice", "any", choices=[("any", "The fill (without one: the line)"), ("fill", "The fill"),
                                                        ("line", "The line")])], min_selection=1),
        Command("colour.layers", "Colours to Layers...", _layers_by_colour, COLOUR, [
            Param("by", "By", "choice", "any", choices=[("any", "The fill (without one: the line)"), ("fill", "The fill"),
                                                        ("line", "The line")])],
                tooltip="Every colour gets a layer of its own (the selected vectors, else all of the sheet): so a toolpath "
                        "can cut what is of one colour"),
        # the order
        Command("order.front", "To the Front", _order("front"), ORDER, min_selection=1, shortcut="Shift+PgUp"),
        Command("order.back", "To the Back", _order("back"), ORDER, min_selection=1, shortcut="Shift+PgDown"),
        Command("order.forward", "One Forward", _order("forward"), ORDER, min_selection=1),
        Command("order.backward", "One Back", _order("backward"), ORDER, min_selection=1),
    ]


#: commands that also change pictures (every other one that changes outlines leaves them alone)
WITH_PICTURES = {"shape.picture_in", "shape.picture_out", "edit.rename"}


def without_pictures(run):
    """A command that changes outlines, kept off the pictures of the selection."""
    def wrapped(ctx, v):
        chosen = ctx.selected
        pics = [o.id for o in chosen if o.picture is not None]
        if not pics:
            return run(ctx, v)
        if len(pics) == len(chosen):
            raise CommandError("A picture has no outlines to change")
        ctx.selection_ids = [o.id for o in chosen if o.picture is None]
        return run(ctx, v)
    wrapped.__doc__ = run.__doc__
    return wrapped
