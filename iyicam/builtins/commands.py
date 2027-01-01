"""Built-in vector commands (creation, editing, transforms, arrays, alignment)."""
from __future__ import annotations

import math

from ..core import colour, doors, shapes, vecgroups, vectorops
from ..core.commands import Command, CommandContext, CommandError
from ..core.geom import BBox, Contour, Transform
from ..core.params import Param
from . import shaping
from ..nesting.align import align_params
from ..nesting.plate_holes import LAYER as SCREW_LAYER, edges_of, screw_params

CREATE = "Vectors/Create"
EDIT = "Vectors/Edit"
CORNER = "Vectors/Corners"
XFORM = "Vectors/Transform"
SHAPE = "Vectors/Shaping"
ARRANGE = "Vectors/Arrange"
MODEL = "Model"
SELECT = "Edit/Select"


def _sel_bbox(ctx: CommandContext) -> BBox:
    bb = BBox()
    for o in ctx.selected:
        bb = bb.union(o.bbox())
    return bb


def _centre(ctx: CommandContext, values: dict) -> tuple[float, float]:
    x, y = values.get("x"), values.get("y")
    return (ctx.sheet.width / 2 if x is None else x, ctx.sheet.height / 2 if y is None else y)


def _pos_params(label: str = "Centre") -> list[Param]:
    return [Param("x", f"{label} X (empty = sheet centre)", "length", None, group="Position"),
            Param("y", f"{label} Y (empty = sheet centre)", "length", None, group="Position")]


# ---------------------------------------------------------------------------
# creation
# ---------------------------------------------------------------------------

def _rect(ctx, v):
    cx, cy = _centre(ctx, v)
    ctx.add(shapes.rectangle_centered(cx, cy, v["width"], v["height"], corner_radius=v["radius"],
                                      corner=v["corner"], rotation=v["angle"]), name="Rectangle")


def _circle(ctx, v):
    ctx.add(shapes.circle(_centre(ctx, v), v["diameter"] / 2), name="Circle")


def _ellipse(ctx, v):
    ctx.add(shapes.ellipse(_centre(ctx, v), v["width"] / 2, v["height"] / 2, v["angle"]), name="Ellipse")


def _polygon(ctx, v):
    ctx.add(shapes.polygon(_centre(ctx, v), v["radius"], v["sides"], v["angle"], v["inscribed"],
                           v["corner_radius"]), name="Polygon")


def _star(ctx, v):
    ctx.add(shapes.star(_centre(ctx, v), v["outer"], v["inner"], v["points"], v["angle"]), name="Star")


def _slot(ctx, v):
    cx, cy = _centre(ctx, v)
    a = math.radians(v["angle"])
    h = v["length"] / 2 - v["width"] / 2
    p0 = (cx - h * math.cos(a), cy - h * math.sin(a))
    p1 = (cx + h * math.cos(a), cy + h * math.sin(a))
    ctx.add(shapes.slot(p0, p1, v["width"]), name="Slot")


def _arc(ctx, v):
    ctx.add(shapes.arc(_centre(ctx, v), v["radius"], v["start"], v["end"], v["ccw"]), name="Arc")


def _spiral(ctx, v):
    ctx.add(shapes.spiral(_centre(ctx, v), v["start_radius"], v["pitch"], v["turns"]), name="Spiral")


def _bbox_rect(ctx, v):
    bb = _sel_bbox(ctx)
    if bb.empty:
        raise CommandError("Nothing selected")
    bb = bb.inflated(v["offset"])
    ctx.add(shapes.rectangle(bb.xmin, bb.ymin, bb.width, bb.height, v["radius"]), name="Boundary")




def _screw_holes(ctx, v):
    """Screw holes along the edges of the sheet that hold the material down, where the tool does not go (see
    cam.screwholes); circles on the layer "Screw holes", for a drilling toolpath to drill at their centres."""
    from ..cam import screwholes as SH
    from ..core import scope
    from ..core.document import Layer
    sheet, project = ctx.sheet, ctx.project
    edges = edges_of(v)
    if not any(e.on for e in edges.values()):
        raise CommandError("Switch on at least one edge")
    old = [o for o in sheet.vectors if (l := project.layer(o.layer_id)) is not None and l.name == SCREW_LAYER]
    old_ids = {o.id for o in old}
    screw_layers = {l.id for l in project.layers if l.name == SCREW_LAYER}

    def drills_the_holes(tp) -> bool:          # (the drilling of the screw holes themselves is no obstacle)
        t = project.toolpath(tp.def_id) if tp.def_id else None
        if t is None:
            return False
        sel = t.selection
        if sel.mode == "layers":
            return bool(sel.layer_ids) and set(sel.layer_ids) <= screw_layers
        return bool(sel.vector_ids) and set(sel.vector_ids) <= old_ids

    tps = [tp for tp in (getattr(ctx, "toolpaths", None) or []) if not drills_the_holes(tp)]
    if v["keep_from"] == "toolpaths" and tps:
        m = project.material
        top = 0.0 if m.z_zero == "top" else project.sheet_thickness(sheet)
        reach = SH.toolpath_reach(tps, top)
        what = "the calculated toolpaths"
    else:
        closed, lines = [], []
        for o in sheet.vectors:
            if o.id in old_ids or o.picture is not None:
                continue
            for c in o.contours:
                (closed if c.closed else lines).append(c.flatten(0.05))
        reach = SH.vector_reach(closed, lines, v["vector_distance"])
        what = ("the vectors (no toolpaths calculated)" if v["keep_from"] == "toolpaths" else "the vectors")
    res = SH.place(sheet.width, sheet.height, edges, reach, v["diameter"], v["room"], v["along_tolerance"],
                   v["edge_tolerance"], sheet.outline or None)
    if v["replace"] and old:
        ctx.remove(list(old_ids))
    layer = scope.layer_for(project, project.layer_by_name(SCREW_LAYER) or Layer(SCREW_LAYER, "#d62728"), sheet)
    for p in res.holes:
        ctx.add(shapes.circle(p, v["diameter"] / 2.0), layer.id, "Screw hole")
    ctx.messages.append(f"{len(res.holes)} screw hole(s), kept clear of {what}"
                        + (f"; {res.moved} moved off their even place" if res.moved else ""))
    if res.missing:
        ctx.warnings.append(f"{len(res.missing)} screw hole(s) found no free place within the tolerances: "
                            + ", ".join(f"({x:.0f}, {y:.0f})" for x, y in res.missing[:8])
                            + (" ..." if len(res.missing) > 8 else ""))
    if not res.holes:
        raise CommandError("No screw hole found a free place: a smaller distance from the edge, wider tolerances "
                           "or less room round a hole")


def _align_report(ctx) -> None:
    from ..nesting import align
    rows = align.rows(ctx.project, ctx.sheet)
    if not rows:
        raise CommandError("There are no alignment lines on this sheet")
    ctx.title = f"Alignment lines - {ctx.sheet.name}"
    ctx.section("Write these values on the sheet beside the lines", rows)
    ctx.data["lines"] = [{"side": m.side, "axis": m.axis, "value": round(m.value, 4), "middle": [round(c, 4) for c in m.middle],
                          "id": m.id} for m in align.marks_of(ctx.project, ctx.sheet)]


def _align_lines(ctx, v):
    """Lines at the edges of the sheet to lay it on the machine again later (see nesting.align); their values are reported."""
    from ..nesting import align
    if not any(v[s] for s in align.SIDES):
        raise CommandError("Set how many lines are made on at least one edge")
    made = align.draw(ctx.project, ctx.sheet, v, v["replace"])
    if not made.lines:
        raise CommandError("No new alignment line: the ones asked for are there already" if not made.missing else
                           "No alignment line found room: a shorter line, another distance from the edge or less room to the parts")
    ctx.changed = True
    ctx.messages.append(f"{len(made.lines)} alignment line(s) made")
    for n in align.notes(made):
        ctx.warn(n)
    _align_report(ctx)


def _align_values(ctx, v):
    _align_report(ctx)


def _door(ctx, v):
    from ..core.document import Selection, ToolpathDef
    try:
        d = doors.door(0.0, 0.0, v["width"], v["height"], v["frame"], v["panels"], v["rail"], v["style"],
                       v["radius"], v["arch"], v["outer_radius"], v["grooves"], v["groove_spacing"],
                       v["groove_side"])
    except ValueError as exc:
        raise CommandError(str(exc)) from None
    cx, cy = _centre(ctx, v)
    T = Transform.translate(cx - v["width"] / 2, cy - v["height"] / 2)

    def layer(name):
        lay = ctx.project.layer_by_name(name) or ctx.project.add_layer(name)
        return lay.id

    outline = ctx.add(d.outline.transformed(T), layer("Door outline"), "Door")
    panels = [ctx.add(c.transformed(T), layer("Door panels"), "Panel") for c in d.panels]
    grooves = [ctx.add(c.transformed(T), layer("Door grooves"), "Groove") for c in d.grooves]
    jobs = [("Door grooves", "engrave", v["groove_tool"], grooves, {"cut_depth": v["groove_depth"]}),
            ("Door pocket", "pocket", v["pocket_tool"], panels, {"cut_depth": v["pocket_depth"]}),
            ("Door panel edge", "engrave", v["edge_tool"], panels, {"cut_depth": v["pocket_depth"]}),
            ("Door cut-out", "profile", v["cut_tool"], [outline], {"side": "outside", "through": True})]
    for name, op, tool, objs, params in jobs:
        if tool is not None and objs:
            ctx.project.toolpaths.append(ToolpathDef(name, op, tool, params,
                                                     Selection("vectors", [o.id for o in objs])))


# ---------------------------------------------------------------------------
# editing
# ---------------------------------------------------------------------------

def _offset(ctx, v):
    d = v["distance"] * (1 if v["direction"] == "outward" else -1)
    join = "miter" if v["corners"] == "sharp" else "round"
    new = []
    sel = ctx.selected
    # (vectors inside one another are one region: inwards the outline shrinks and the holes in it grow)
    for g in vectorops.nested_groups([o.contours for o in sel]):
        o = sel[g[0]]
        cs = vectorops.offset([c for i in g for c in sel[i].contours], d, join)
        if cs:
            new.append(ctx.add(cs, o.layer_id if v["layer"] == "same" else None, "Offset"))
    if not new:
        raise CommandError("Offset produced no vectors (distance too large?)")
    if not v["keep"]:
        ctx.remove([o.id for o in ctx.selected])
    ctx.select([o.id for o in new])


MAX_PIXELS = 12_000_000   # the picture a centre line is found in: bigger takes minutes and gigabytes


def _centerline(ctx, v):
    from ..core.trace import contour_centerlines
    new = []
    for o in ctx.selected:
        bb = o.bbox()
        px = max(v["pixel_size"], 1e-6)
        if v["pixel_size"] > 0 and (bb.width / px + 4) * (bb.height / px + 4) > MAX_PIXELS:   # 0 = chosen by the program
            raise CommandError(f"A pixel of {v['pixel_size']:g} is too small for a vector of "
                               f"{bb.width:g} x {bb.height:g}: use at least "
                               f"{math.sqrt(max(bb.width * bb.height, 1e-12) / MAX_PIXELS):.3g}")
        cs = contour_centerlines(o.contours, v["pixel_size"], v["smoothing"])
        if cs:
            new.append(ctx.add(cs, o.layer_id, (o.name or "Vector") + " centre line"))
    if not new:
        raise CommandError("Select closed vectors (for example text) to find their centre lines")
    if not v["keep"]:
        ctx.remove([o.id for o in ctx.selected])
    ctx.select([o.id for o in new])


def _weld(ctx, v):
    sel = shaping.with_area(ctx, "Weld")
    out = vectorops.weld([o.contours for o in sel])
    if not out:
        raise CommandError("Weld works on closed vectors: nothing to weld in the selection")
    out += [c for o in sel for c in shaping.lines_of(o)]
    ctx.remove([o.id for o in sel])
    new = ctx.add(out, sel[0].layer_id, "Welded").look_like(sel[0])
    ctx.select([new.id])


def _subtract(ctx, v):
    sel = shaping.with_area(ctx, "Subtract", ctx.selected[0] if v["base"] != "largest" else None)
    base = max(sel, key=lambda o: o.bbox().width * o.bbox().height) if v["base"] == "largest" else sel[0]
    others = [c for o in sel if o is not base for c in o.contours]
    out = vectorops.boolean(base.contours, others, "difference") + shaping.lines_of(base)
    ctx.remove([o.id for o in sel])
    if out:
        ctx.select([ctx.add(out, base.layer_id, "Subtracted").look_like(base).id])


def _intersect(ctx, v):
    sel = shaping.with_area(ctx, "Intersect")
    cur = sel[0].contours
    for o in sel[1:]:
        cur = vectorops.boolean(cur, o.contours, "intersection")
    ctx.remove([o.id for o in sel])
    if cur:
        ctx.select([ctx.add(cur, sel[0].layer_id, "Intersection").look_like(sel[0]).id])


# -- shaping, as in CorelDRAW: the selection order says which vector shapes the others ------------------------------

def _trim(ctx, v):
    """The trimming vector (the last selected, or the first) cuts its shape out of the others and stays as it is."""
    tool = ctx.selected[-1 if v["trimmer"] == "last" else 0]
    sel = shaping.with_area(ctx, "Trim", tool)
    keep = []
    for o in sel:
        if o is tool:
            continue
        out = vectorops.boolean(o.contours, tool.contours, "difference") + shaping.lines_of(o)
        if out:
            ctx.replace(o, out)
            keep.append(o.id)
        else:
            ctx.remove([o.id])                       # (wholly inside the trimming vector: nothing is left of it)
    if not v["keep_trimmer"]:
        ctx.remove([tool.id])
    ctx.select(keep + ([tool.id] if v["keep_trimmer"] else []))
    ctx.message(f"{len(keep)} vector(s) trimmed")


def _simplify_shapes(ctx, v):
    """Every vector loses what the vectors drawn over it (later on the sheet) cover: overlapping shapes no longer overlap."""
    sel = shaping.with_area(ctx, "Simplify")
    order = {o.id: i for i, o in enumerate(ctx.sheet.vectors)}
    sel = sorted(sel, key=lambda o: order.get(o.id, 0))
    keep = []
    for i, o in enumerate(sel):
        above = [c for q in sel[i + 1:] for c in q.contours if c.closed]
        out = vectorops.boolean(o.contours, above, "difference") + shaping.lines_of(o) if above else list(o.contours)
        if out:
            ctx.replace(o, out)
            keep.append(o.id)
        else:
            ctx.remove([o.id])
    ctx.select(keep)


def _minus(front: bool):
    def run(ctx, v):
        """Front minus back: the last selected vector less the others; back minus front: the first less the others.
        Only what is left stays."""
        base = ctx.selected[-1 if front else 0]
        sel = shaping.with_area(ctx, "Front Minus Back" if front else "Back Minus Front", base)
        others = [c for o in sel if o is not base for c in o.contours]
        out = vectorops.boolean(base.contours, others, "difference") + shaping.lines_of(base)
        ctx.remove([o.id for o in sel])
        if out:
            ctx.select([ctx.add(out, base.layer_id, "Front minus back" if front else "Back minus front").look_like(base).id])
    return run


def _boundary(ctx, v):
    """A new vector round the selection (its outline, welded); the selected vectors stay."""
    sel = ctx.selected
    out = vectorops.weld([o.contours for o in sel])
    if not out:
        raise CommandError("Boundary works on closed vectors: nothing to go round in the selection")
    if v["outer_only"]:
        out = [c for c in out if c.is_ccw()] or out                    # (the holes of the welded shape left out)
    ctx.select([ctx.add(out, sel[0].layer_id if v["layer"] == "same" else None, "Boundary").id])


_CONTOUR_JOIN = {"round": "round", "sharp": "miter", "bevel": "square"}
CONTOUR_MOST = 200            # outlines to the centre at most (as many as the steps outside or inside may be)


def _contour(ctx, v):
    """Outlines at a distance from the selection, outside, inside or to the centre, ``steps`` of them, as CorelDRAW's
    Contour: for a sign's letters drawn larger (outside), a frame of steps, a cut inside a shape."""
    sel = ctx.selected
    d, steps = v["distance"], int(v["steps"])
    if d <= 0:
        raise CommandError("The distance has to be more than 0")
    join = _CONTOUR_JOIN[v["corners"]]
    sign = 1.0 if v["direction"] == "outside" else -1.0
    centre = v["direction"] == "centre"
    most = steps if not centre else CONTOUR_MOST
    new = []
    for g in vectorops.nested_groups([o.contours for o in sel]):
        o = sel[g[0]]
        cs = [c for i in g for c in sel[i].contours]
        if v["direction"] != "outside":
            # (an open line has no inside: offset "inwards" it grew outwards at every step and never came to an end)
            cs = [c for c in cs if c.closed]
            if not cs:
                continue
        outs = []
        # (to the centre: one step more, to see whether that is the end; each step from the one before)
        for k, got in enumerate(vectorops.offset_steps(cs, sign * d, most + (1 if centre else 0), join), 1):
            if k > most:
                # (a small distance to the centre of a big shape made thousands of outlines, for minutes)
                raise CommandError(f"To the centre at {d:g} mm this makes more than {CONTOUR_MOST} outlines: "
                                   f"choose a larger distance")
            outs += got
        if not outs:
            continue
        lid = o.layer_id if v["layer"] == "same" else None
        if v["together"]:
            new.append(ctx.add(outs, lid, "Contour", select=False))
        else:
            new += [ctx.add([c], lid, "Contour", select=False) for c in outs]
    if not new:
        if v["direction"] != "outside" and not any(c.closed for o in sel for c in o.contours):
            raise CommandError("Inside and to the centre need closed shapes (an open line has no inside)")
        raise CommandError("Contour made nothing (inwards the distance is bigger than the shape?)")
    if not v["keep"]:
        ctx.remove([o.id for o in sel])
    ctx.select([o.id for o in new])


def _outline_to_object(ctx, v):
    """Lines made shapes: every contour of the selection becomes the closed outline of a line ``width`` wide round it
    (an open line a slot with ends as chosen, a closed one a ring)."""
    from ..core import clip
    w = v["width"]
    if w <= 0:
        raise CommandError("The width has to be more than 0")
    new = []
    for o in ctx.selected:
        polys = []
        for c in o.contours:
            polys += clip.offset_lines([c.flatten(vectorops.FLAT_TOL)], w / 2, "round" if v["ends"] == "round" else "butt",
                                       _CONTOUR_JOIN[v["corners"]], closed=c.closed)
        out = vectorops.polys_to_contours(clip.normalize(polys, "nonzero"))
        if out:
            new.append(ctx.add(out, o.layer_id, "Outline", select=False))
            if o.stroke:                             # (the shape of a line is filled with the colour the line had)
                new[-1].fill, new[-1].stroke = (o.stroke, colour.NONE) if o.stroke != colour.NONE else (None, None)
    if not new:
        raise CommandError("Nothing to make shapes of")
    if not v["keep"]:
        ctx.remove([o.id for o in ctx.selected])
    ctx.select([o.id for o in new])


def _join(ctx, v):
    sel = ctx.selected
    by_layer: dict[str, list[Contour]] = {}
    for o in sel:
        by_layer.setdefault(o.layer_id, []).extend(o.contours)
    ctx.remove([o.id for o in sel])
    ids = []
    for lid, cs in by_layer.items():
        for c in vectorops.join(cs, v["tolerance"]):
            ids.append(ctx.add([c], lid, select=False).id)
    ctx.select(ids)
    ctx.message(f"{len(sel)} vectors joined into {len(ids)}")


def _lost_size(old: Contour, new: Contour) -> bool:
    """Whether ``new`` has lost a dimension that ``old`` had (a shape squeezed to a line or a point)."""
    a, b = old.bbox(), new.bbox()
    return (a.width > 1e-6 and b.width < 1e-9) or (a.height > 1e-6 and b.height < 1e-9)


def _map_contours(fn):
    """A command that replaces every contour by ``fn(contour, values)``; nothing is changed if a vector would be
    destroyed by it (a tolerance bigger than the shape)."""
    def run(ctx, v):
        results = [(o, [fn(c, v) for c in o.contours]) for o in ctx.selected]
        for o, new in results:
            if any(_lost_size(c, n) for c, n in zip(o.contours, new)):
                raise CommandError("That would destroy the vector (the tolerance is bigger than the shape): "
                                   "use a smaller one")
        for o, new in results:
            ctx.replace(o, new)
    return run


def _close(c, v):
    return vectorops.close(c, v["tolerance"])


def _fit_length(ctx, v):
    """Every line of the selection a whole number of steps long (the cutting marks of an LED strip)."""
    step = v["step"]
    fitted = short = kept = 0
    steps = 0
    for o in ctx.selected:
        new, changed = [], False
        for c in o.contours:
            n = vectorops.fit_length(c, step, v["rounding"], v["ends"], v["closed"])
            if n is None:
                short += 1
                n = c
            elif c.closed and v["closed"] == "keep":
                kept += 1
            else:
                fitted += 1
                steps += round(n.length() / step)
            changed = changed or n is not c
            new.append(n)
        if changed:
            ctx.replace(o, new)
    ctx.data.update(fitted=fitted, too_short=short, kept=kept, steps=steps, length=steps * step)
    ctx.message(f"{fitted} lines are whole steps long: {steps} steps, {steps * step:g} mm in all")
    if short:
        ctx.warn(f"{short} lines are shorter than one step and stay as they are: a strip that short does not light")


def _straighten(ctx, v):
    """Straight lines a little off level or plumb made exactly 0 or 90 degrees.  With nodes picked in the node tool only
    the lines between two picked nodes; otherwise every line of the selection no more than the angle off."""
    picked = getattr(ctx, "nodes", None) or {}
    lines = vectors = 0
    for o in ctx.selected:
        new, n_o = [], 0
        for ci, c in enumerate(o.contours):
            mine = picked.get(o.id, {}).get(ci) if picked else None
            if picked and not mine:
                new.append(c)
                continue
            segs = vectorops.segments_between(c, mine) if mine else None
            n, k = vectorops.straighten(c, segs, v["max_angle"])
            new.append(n)
            n_o += k
        if n_o:
            ctx.replace(o, new)
            lines += n_o
            vectors += 1
    ctx.data.update(lines=lines, vectors=vectors)
    if not lines:
        ctx.warn("No straight line to straighten: lines between two picked nodes, or lines no more than "
                 f"{v['max_angle']:g} degrees off level or plumb (curves stay as they are)")
    ctx.message(f"{lines} lines made exactly level or plumb in {vectors} vectors")


def _smallest_box(ctx, v):
    """Every vector (or the selection as one) turned about its middle to where it takes the smallest box."""
    groups = [[o] for o in ctx.selected] if v["each"] else [list(ctx.selected)]
    turned = []
    for objs in groups:
        pts = [p for o in objs for c in o.contours for p in c.flatten(0.05)]
        if len(pts) < 2:
            continue
        t = vectorops.smallest_box_turn(pts, v["keep"], v["lie"])
        bb = objs[0].bbox()
        for o in objs[1:]:
            bb = bb.union(o.bbox())
        if abs(t) > 1e-9:
            for o in objs:
                o.transform(Transform.rotate(t, bb.center))
            ctx.changed = True
        b2 = objs[0].bbox()
        for o in objs[1:]:
            b2 = b2.union(o.bbox())
        turned.append((math.degrees(t), b2.width, b2.height))
    ctx.data["turns"] = [round(a, 4) for a, _, _ in turned]
    if len(turned) == 1:
        a, w, h = turned[0]
        ctx.message(f"Turned {a:.2f} degrees: it takes {w:.1f} x {h:.1f} now")
    else:
        ctx.message(f"{sum(1 for a, _, _ in turned if abs(a) > 1e-6)} of {len(turned)} vectors turned to their smallest box")


def _ungroup(ctx, v):
    ids = []
    for o in ctx.selected:
        if len(o.contours) < 2:
            ids.append(o.id)
            continue
        for i, c in enumerate(o.contours):
            n = ctx.add([c], o.layer_id, o.name, select=False).look_like(o)
            n.locked_starts = [0] if i in o.locked_starts else []
            ids.append(n.id)
        ctx.remove([o.id])
    ctx.select(ids)


def _explode(ctx, v):
    ids = []
    for o in ctx.selected:
        for c in o.contours:
            for piece in vectorops.explode(c):
                n = ctx.add([piece], o.layer_id, select=False)
                n.stroke, n.stroke_width = o.stroke, o.stroke_width
                ids.append(n.id)
        ctx.remove([o.id])
    ctx.select(ids)


def _group(ctx, v):
    sel = ctx.selected
    ctx.remove([o.id for o in sel])
    ctx.select([ctx.add_object(vecgroups.combine(sel, sel[0].layer_id, v["name"] or "Group").look_like(sel[0])).id])


def _changeable(ctx) -> list:
    """The selected vectors, or with nothing selected all of the sheet that can be seen and changed."""
    if ctx.selected:
        return list(ctx.selected)
    out = []
    for o in ctx.sheet.vectors:
        l = ctx.project.layer(o.layer_id)
        if o.picture is None and (l is None or (l.visible and not l.locked and l.applies(ctx.sheet))):
            out.append(o)
    return out


def _group_nested(ctx, v):
    """Every outline with what lies in it as one vector (the outline's name, layer and place in the drawing order)."""
    objs = _changeable(ctx)
    sets = [objs]
    if not v["layers"]:
        by: dict = {}
        for o in objs:
            by.setdefault(o.layer_id, []).append(o)
        sets = list(by.values())
    made = {}
    gone = set()
    for some in sets:
        for g in vecgroups.nested(some, v["inside"] == "all", v["lines"]):
            made[g[0].id] = vecgroups.combine(g, g[0].layer_id, g[0].name or "Group").look_like(g[0])
            gone |= {o.id for o in g}
    if not made:
        ctx.message("No outline has another one inside it: nothing to group")
        return
    ctx.sheet.vectors = [made.get(o.id, o) for o in ctx.sheet.vectors if o.id in made or o.id not in gone]
    ctx.changed = True
    ctx.select([o.id for o in made.values()])
    ctx.message(f"{len(gone)} vectors made into {len(made)} group(s)")


def _rename(ctx, v):
    objs = list(ctx.selected)
    if v["order"] in ("rows", "columns"):
        objs = vecgroups.in_rows(objs, v["order"] == "columns")
    elif v["order"] == "drawn":                                  # (the selection is in the order it was clicked)
        at = {o.id: k for k, o in enumerate(ctx.sheet.vectors)}
        objs.sort(key=lambda o: at[o.id])
    names = vecgroups.new_names(objs, v["name"], int(v["start"]), int(v["digits"]), {l.id: l.name for l in ctx.project.layers})
    for o, n in zip(objs, names):
        o.name = n
    ctx.changed = True
    ctx.select(ctx.selection_ids)
    ctx.message(f"{len(objs)} vector(s) renamed")


def _dedupe(ctx, v):
    objs = [o for o in (ctx.sheet.vectors if v["scope"] == "sheet" else ctx.selected) if o.picture is None]
    dupes = []
    for group in vectorops.find_duplicates(objs, max(0.001, v["tolerance"])):
        for o in group[1:]:
            dupes.append(o.id)
            ctx.became[o.id] = [group[0].id]          # (a toolpath of the copy goes on with the one that stays)
    ctx.remove(dupes)
    ctx.message(f"{len(dupes)} duplicate vector(s) deleted")


def _doctor(ctx, v):
    """Find (and optionally fix) open, nearly closed, tiny, duplicate and self-crossing vectors."""
    from ..core.intersect import nearly_closed, self_intersects
    gap, small = v["gap"], v["min_size"]
    objs = [o for o in ctx.selected or ctx.sheet.vectors if o.picture is None]
    found = {"open": [], "gaps": [], "tiny": [], "crossing": [], "duplicate": []}
    dupes = {o.id for group in vectorops.find_duplicates(objs) for o in group[1:]}
    for o in objs:
        if o.id in dupes:
            found["duplicate"].append(o)
            continue
        bb = o.bbox()
        if max(bb.width, bb.height) < small:
            found["tiny"].append(o)
            continue
        for c in o.contours:
            if nearly_closed(c, gap):
                found["gaps"].append(o)
                break
            if not c.closed:
                found["open"].append(o)
                break
            if self_intersects(c):
                found["crossing"].append(o)
                break
    if v["fix"]:
        for o in found["gaps"]:
            ctx.replace(o, [vectorops.close(c, gap) if nearly_closed(c, gap) else c for c in o.contours])
        ctx.remove([o.id for o in found["tiny"] + found["duplicate"]])
        problems = found["open"] + found["crossing"]
        fixed = f"Fixed: closed {len(found['gaps'])}, deleted {len(found['tiny']) + len(found['duplicate'])}."
    else:
        problems = [o for k in found for o in found[k]]
        fixed = ""
    ctx.select([o.id for o in problems])
    parts = [f"{len(found[k])} {k}" for k in ("open", "gaps", "tiny", "crossing", "duplicate") if found[k]]
    ctx.message("Vector check: " + ", ".join(parts) + "." if parts else "Vector check: no problems found.")
    if fixed:
        ctx.message(fixed)


# ---------------------------------------------------------------------------
# transforms / arrangement
# ---------------------------------------------------------------------------

def _apply(ctx, T: Transform, copy: bool = False):
    ids = []
    for o in ctx.selected:
        if copy:
            n = o.copy()
            n.transform(T)
            ids.append(ctx.add_object(n, select=False).id)
        else:
            o.transform(T)
            ctx.changed = True
            ids.append(o.id)
    ctx.select(ids)


def _pivot(ctx, v) -> tuple[float, float]:
    if v.get("about") == "origin":
        return (0.0, 0.0)
    if v.get("about") == "point":
        return (v["px"], v["py"])
    return _sel_bbox(ctx).center


def _move(ctx, v):
    _apply(ctx, Transform.translate(v["dx"], v["dy"]), v["copy"])


def _move_to(ctx, v):
    bb = _sel_bbox(ctx)
    fx, fy = {"bottom_left": (0, 0), "center": (0.5, 0.5), "top_left": (0, 1), "top_right": (1, 1),
              "bottom_right": (1, 0)}[v["anchor"]]
    ax, ay = bb.xmin + bb.width * fx, bb.ymin + bb.height * fy
    _apply(ctx, Transform.translate(v["x"] - ax, v["y"] - ay))


def _rotate(ctx, v):
    _apply(ctx, Transform.rotate(math.radians(v["angle"]), _pivot(ctx, v)), v["copy"])


def _scale(ctx, v):
    sx = v["sx"] / 100.0
    sy = sx if v["uniform"] else v["sy"] / 100.0
    _apply(ctx, Transform.scale(sx, sy, _pivot(ctx, v)), v["copy"])


SIZE_EPS = 1e-6                 # mm: a selection narrower than this has no width (or height) to set


def _size(ctx, v):
    bb = _sel_bbox(ctx)
    wide, tall = bb.width > SIZE_EPS, bb.height > SIZE_EPS      # (a straight up line of 1e-300 width has no width to scale)
    if not wide and not tall:
        raise CommandError("Selection has no size")
    if v["uniform"]:
        sx = sy = v["width"] / bb.width if wide else v["height"] / bb.height
    else:
        sx = v["width"] / bb.width if wide else 1.0
        sy = v["height"] / bb.height if tall else 1.0
    _apply(ctx, Transform.scale(sx, sy, bb.center))


def _mirror(ctx, v):
    _apply(ctx, Transform.mirror(v["axis"] == "horizontal", _pivot(ctx, v)), v["copy"])


def _slant(ctx, v):
    try:
        T = Transform.skew(math.radians(v["angle_x"]), math.radians(v["angle_y"]), _pivot(ctx, v))
    except ValueError as exc:
        raise CommandError(str(exc)) from None
    _apply(ctx, T, v["copy"])


def _turn_model(how: str):
    """A command that turns or mirrors the whole sheet (core.sheetturn)."""
    def run(ctx, v):
        from ..core.sheetturn import turn_sheet
        turn_sheet(ctx.project, ctx.sheet, how)
        ctx.changed = True
        s = ctx.sheet
        ctx.messages.append(f"{s.name}: {s.width:g} × {s.height:g}")
    return run


def _about_centre(make):
    """A command with nothing to ask: ``make(centre of the selection)`` is the transformation."""
    def run(ctx, v):
        _apply(ctx, make(_sel_bbox(ctx).center))
    return run


def _align(ctx, v):
    sel = ctx.selected
    ref = BBox(0, 0, ctx.sheet.width, ctx.sheet.height) if v["relative"] == "sheet" else _sel_bbox(ctx)
    mode = v["mode"]
    for group in ([[o] for o in sel] if v["each"] else [sel]):
        bb = BBox()
        for o in group:
            bb = bb.union(o.bbox())
        dx = dy = 0.0
        if mode in ("left", "right", "hcenter", "center"):
            dx = {"left": ref.xmin - bb.xmin, "right": ref.xmax - bb.xmax}.get(mode, ref.center[0] - bb.center[0])
        if mode in ("bottom", "top", "vcenter", "center"):
            dy = {"bottom": ref.ymin - bb.ymin, "top": ref.ymax - bb.ymax}.get(mode, ref.center[1] - bb.center[1])
        for o in group:
            o.transform(Transform.translate(dx, dy))
    ctx.changed = True


def _distribute(ctx, v):
    sel = sorted(ctx.selected, key=lambda o: o.bbox().center[0 if v["axis"] == "x" else 1])
    if len(sel) < 3:
        return
    k = 0 if v["axis"] == "x" else 1
    a, b = sel[0].bbox().center[k], sel[-1].bbox().center[k]
    for i, o in enumerate(sel[1:-1], 1):
        target = a + (b - a) * i / (len(sel) - 1)
        d = target - o.bbox().center[k]
        o.transform(Transform.translate(d, 0) if k == 0 else Transform.translate(0, d))
    ctx.changed = True


MAX_COPIES = 20000   # vectors one command may make: more is a mistake that would only hang the program


def _check_copies(n: int) -> None:
    if n > MAX_COPIES:
        raise CommandError(f"That would make {n} vectors; at most {MAX_COPIES} are made at once")


def _array_rect(ctx, v):
    _check_copies(v["rows"] * v["cols"] * len(ctx.selected))
    bb = _sel_bbox(ctx)
    px = v["dx"] + (bb.width if v["spacing"] == "gap" else 0.0)
    py = v["dy"] + (bb.height if v["spacing"] == "gap" else 0.0)
    ids = [o.id for o in ctx.selected]
    for r in range(v["rows"]):
        for c in range(v["cols"]):
            if r == 0 and c == 0:
                continue
            T = Transform.translate(c * px, r * py)
            for o in ctx.selected:
                n = o.copy()
                n.transform(T)
                ids.append(ctx.add_object(n, select=False).id)
    ctx.select(ids)


def _array_circ(ctx, v):
    _check_copies(v["count"] * len(ctx.selected))
    centre = (v["cx"], v["cy"]) if v["about"] == "point" else (0.0, 0.0)
    if v["about"] == "sheet":
        centre = (ctx.sheet.width / 2, ctx.sheet.height / 2)
    total = v["angle"]
    n = v["count"]
    step = total / n if abs(total - 360.0) < 1e-9 else total / max(1, n - 1)
    ids = [o.id for o in ctx.selected]
    for i in range(1, n):
        ang = math.radians(step * i)
        for o in ctx.selected:
            nobj = o.copy()
            if v["rotate_copies"]:
                nobj.transform(Transform.rotate(ang, centre))
            else:
                c0 = o.bbox().center
                c1 = Transform.rotate(ang, centre).apply(c0)
                nobj.transform(Transform.translate(c1[0] - c0[0], c1[1] - c0[1]))
            ids.append(ctx.add_object(nobj, select=False).id)
    ctx.select(ids)


def _along_path(ctx, v):
    """Copy the selection along the open (or last selected) vector of the selection."""
    sel = ctx.selected
    path_obj = next((o for o in sel if not o.closed), sel[-1])
    items = [o for o in sel if o is not path_obj]
    if not items:
        raise CommandError("Select the vectors to copy and the path vector")
    _check_copies(v["count"] * len(items))
    path = path_obj.contours[0]
    L = path.length()
    n = v["count"]
    if path.closed:
        positions = [L * k / n for k in range(n)]
    else:
        positions = [L * k / max(1, n - 1) for k in range(n)] if n > 1 else [0.0]
    bb = BBox()
    for o in items:
        bb = bb.union(o.bbox())
    ref = bb.center
    ids = []
    for s in positions:
        p = path.point_at_length(s)
        T = Transform.translate(p[0] - ref[0], p[1] - ref[1])
        if v["rotate"]:
            tang = path.tangent_at_length(s)
            ang = math.atan2(tang[1], tang[0])
            T = Transform.rotate(ang, p) @ T
        for o in items:
            n_obj = o.copy()
            n_obj.transform(T)
            ids.append(ctx.add_object(n_obj, select=False).id)
    if v["delete_originals"]:
        ctx.remove([o.id for o in items])
    ctx.select(ids)


# ---------------------------------------------------------------------------
# selection helpers
# ---------------------------------------------------------------------------

def _select_open(ctx, v):
    ctx.select([o.id for o in ctx.sheet.vectors if not o.closed])


def _select_all(ctx, v):
    ctx.select([o.id for o in ctx.sheet.vectors])


def _select_similar(ctx, v):
    if not ctx.selected:
        raise CommandError("Select a vector first")
    ref = ctx.selected[0]
    tol = v["tolerance"]
    rl = sum(c.length() for c in ref.contours)
    rb = ref.bbox()
    ids = []
    for o in ctx.sheet.vectors:
        ob = o.bbox()
        if (abs(sum(c.length() for c in o.contours) - rl) <= tol and len(o.contours) == len(ref.contours)
                and abs(ob.width * ob.height - rb.width * rb.height) <= tol * (rb.width + rb.height + 1)):
            ids.append(o.id)
    ctx.select(ids)


def _invert(ctx, v):
    sel = set(ctx.selection_ids)
    ctx.select([o.id for o in ctx.sheet.vectors if o.id not in sel])


#: the shaping menu from the top (``None``: a line between two groups); the panel and the right-click menu show the same
SHAPE_ORDER = ("edit.weld", "shape.trim", "edit.intersect", "edit.subtract", "shape.simplify", "shape.front_minus_back",
               "shape.back_minus_front", "shape.exclude", "shape.divide", "shape.knife", None,
               "shape.boundary", "shape.contour", "edit.offset", "shape.outline", None,
               "shape.combine", "shape.break_apart", "shape.separate", None, "shape.picture_in", "shape.picture_out")


def commands() -> list[Command]:
    made = _commands() + shaping.commands()
    at = {cid: k for k, cid in enumerate(SHAPE_ORDER) if cid}
    first = next(k for k, c in enumerate(made) if c.menu == SHAPE)
    mine = sorted((c for c in made if c.menu == SHAPE), key=lambda c: at.get(c.id, len(at) + 9))
    made = [c for c in made[:first] if c.menu != SHAPE] + mine + [c for c in made[first:] if c.menu != SHAPE]
    for c in made:
        if c.menu in (EDIT, CORNER, SHAPE) and c.id not in shaping.WITH_PICTURES:
            c.run = shaping.without_pictures(c.run)
    return made


def _commands() -> list[Command]:
    pos = _pos_params
    about = [Param("about", "About", "choice", "center",
                   choices=[("center", "Selection centre"), ("origin", "Origin (0,0)"), ("point", "Point")]),
             Param("px", "Point X", "length", 0.0, visible={"about": "point"}),
             Param("py", "Point Y", "length", 0.0, visible={"about": "point"})]
    copy = [Param("copy", "Make a copy", "bool", False)]
    corner_ch = [("round", "Round"), ("chamfer", "Chamfer"), ("inverted", "Inverted round")]
    return [
        # create
        Command("create.rectangle", "Rectangle...", _rect, CREATE, [
            Param("width", "Width", "length", 100.0, min=0.001), Param("height", "Height", "length", 60.0, min=0.001),
            Param("radius", "Corner radius", "length", 0.0, min=0.0),
            Param("corner", "Corner type", "choice", "round", choices=corner_ch),
            Param("angle", "Angle", "angle", 0.0)] + pos()),
        Command("create.circle", "Circle...", _circle, CREATE,
                [Param("diameter", "Diameter", "length", 50.0, min=0.001)] + pos()),
        Command("create.ellipse", "Ellipse...", _ellipse, CREATE, [
            Param("width", "Width", "length", 80.0, min=0.001), Param("height", "Height", "length", 40.0, min=0.001),
            Param("angle", "Angle", "angle", 0.0)] + pos()),
        Command("create.polygon", "Polygon...", _polygon, CREATE, [
            Param("sides", "Sides", "int", 6, min=3, max=500), Param("radius", "Radius", "length", 40.0, min=0.001),
            Param("inscribed", "Vertices on radius", "bool", True), Param("angle", "Angle", "angle", 0.0),
            Param("corner_radius", "Corner radius", "length", 0.0, min=0.0)] + pos()),
        Command("create.star", "Star...", _star, CREATE, [
            Param("points", "Points", "int", 5, min=3, max=200), Param("outer", "Outer radius", "length", 40.0),
            Param("inner", "Inner radius", "length", 18.0), Param("angle", "Angle", "angle", 0.0)] + pos()),
        Command("create.slot", "Slot...", _slot, CREATE, [
            Param("length", "Overall length", "length", 60.0, min=0.001), Param("width", "Width", "length", 10.0),
            Param("angle", "Angle", "angle", 0.0)] + pos()),
        Command("create.arc", "Arc...", _arc, CREATE, [
            Param("radius", "Radius", "length", 30.0, min=0.001), Param("start", "Start angle", "angle", 0.0),
            Param("end", "End angle", "angle", 90.0), Param("ccw", "Counter-clockwise", "bool", True)] + pos()),
        Command("create.spiral", "Spiral...", _spiral, CREATE, [
            Param("start_radius", "Start radius", "length", 2.0, min=0.0), Param("pitch", "Pitch", "length", 5.0),
            Param("turns", "Turns", "float", 5.0, min=0.1)] + pos()),
        Command("create.boundary", "Bounding Box", _bbox_rect, CREATE, [
            Param("offset", "Offset", "length", 0.0), Param("radius", "Corner radius", "length", 0.0, min=0.0)],
                min_selection=1),
        Command("create.screw_holes", "Screw Holes (Hold-Down)...", _screw_holes, CREATE, screw_params(),
                tooltip="Screw holes along the edges of the sheet that hold the material down, where the tool does not go: "
                   "every edge its own distance and spacing; drill them with a drilling toolpath, then put the screws in"),
        Command("create.align_lines", "Alignment Lines...", _align_lines, CREATE, align_params() + [
            Param("replace", "Replace the lines made before (this sheet)", "bool", False,
                  help="Off: the ones that are there stay and count, new ones go in line with them")],
                tooltip="Short lines cut at the edges of the sheet: laid on the machine again later, its X and Y are set on them, "
                        "so that the work goes on exactly where it was. Their values are shown, to be written on the sheet"),
        Command("create.align_values", "Values of the Alignment Lines", _align_values, CREATE,
                tooltip="The X and Y to set on the alignment lines of this sheet, and their middles"),
        Command("create.door", "Door / Panel...", _door, CREATE, [
            Param("width", "Door width", "length", 400.0, min=10.0, group="Door"),
            Param("height", "Door height", "length", 700.0, min=10.0, group="Door"),
            Param("outer_radius", "Outer corner radius", "length", 0.0, min=0.0, group="Door"),
            Param("frame", "Frame width", "length", 70.0, min=1.0, group="Panels",
                  help="From the door edge to the panel line"),
            Param("panels", "Panels (stacked)", "int", 1, min=1, max=6, group="Panels"),
            Param("rail", "Rail between panels", "length", 70.0, min=1.0, group="Panels"),
            Param("style", "Panel shape", "choice", "square", choices=doors.PANEL_STYLES, group="Panels"),
            Param("radius", "Corner radius / chamfer", "length", 15.0, min=0.0, group="Panels",
                  visible={"style": ["round", "cove", "chamfer"]}),
            Param("arch", "Arch rise", "length", 60.0, min=0.0, group="Panels", visible={"style": "arch"}),
            Param("grooves", "Groove lines", "int", 0, min=0, max=10, group="Grooves"),
            Param("groove_spacing", "Groove spacing", "length", 8.0, min=0.1, group="Grooves"),
            Param("groove_side", "Grooves on", "choice", "panel",
                  choices=[("panel", "The panel (inside)"), ("frame", "The frame (outside)")], group="Grooves"),
            Param("pocket_tool", "Panel pocket tool (none = no toolpath)", "tool", None, group="Toolpaths"),
            Param("pocket_depth", "Panel depth", "length", 6.0, min=0.0, group="Toolpaths"),
            Param("edge_tool", "Panel edge tool (V-bit / profile bit)", "tool", None, group="Toolpaths"),
            Param("groove_tool", "Groove tool", "tool", None, group="Toolpaths"),
            Param("groove_depth", "Groove depth", "length", 2.0, min=0.0, group="Toolpaths"),
            Param("cut_tool", "Cut-out tool", "tool", None, group="Toolpaths"),
        ] + pos(), tooltip="Cabinet door with stacked panels, decorative grooves and optional toolpaths"),
        # edit
        # shaping (CorelDRAW's Shaping docker): all of it in one menu, in the order of SHAPE_ORDER
        Command("edit.weld", "Weld (Union)", _weld, SHAPE, min_selection=2, shortcut="Ctrl+Shift+W"),
        Command("shape.trim", "Trim...", _trim, SHAPE, [
            Param("trimmer", "Cuts the others", "choice", "last",
                  choices=[("last", "The last selected"), ("first", "The first selected")]),
            Param("keep_trimmer", "Keep the trimming vector", "bool", True)], min_selection=2,
                tooltip="The last selected vector cuts its shape out of the others (it stays as it is)"),
        Command("edit.intersect", "Intersect", _intersect, SHAPE, min_selection=2),
        Command("edit.subtract", "Subtract", _subtract, SHAPE, [
            Param("base", "Keep", "choice", "first", choices=[("first", "First selected"), ("largest", "Largest")])],
                min_selection=2),
        Command("shape.simplify", "Simplify Overlaps", _simplify_shapes, SHAPE, min_selection=2,
                tooltip="Every vector loses what the vectors over it cover: overlapping shapes no longer overlap"),
        Command("shape.front_minus_back", "Front Minus Back", _minus(True), SHAPE, min_selection=2,
                tooltip="The last selected vector less the others: only what is left of it stays"),
        Command("shape.back_minus_front", "Back Minus Front", _minus(False), SHAPE, min_selection=2,
                tooltip="The first selected vector less the others: only what is left of it stays"),
        Command("shape.boundary", "Boundary...", _boundary, SHAPE, [
            Param("outer_only", "Only the outside (no holes)", "bool", True),
            Param("layer", "Layer", "choice", "same", choices=[("same", "Same as the selection"), ("active", "Active layer")])],
                min_selection=1, tooltip="A new vector round the selection; the selected vectors stay"),
        Command("shape.contour", "Contour (Outside / Inside)...", _contour, SHAPE, [
            Param("direction", "Direction", "choice", "outside",
                  choices=[("outside", "Outside"), ("inside", "Inside"), ("centre", "To the centre")]),
            Param("distance", "Distance", "length", 3.0, min=0.0),
            Param("steps", "Steps", "int", 1, min=1, max=200, visible={"direction": ["outside", "inside"]}),
            Param("corners", "Corners", "choice", "round",
                  choices=[("round", "Round"), ("sharp", "Sharp (mitred)"), ("bevel", "Bevelled")]),
            Param("together", "The outlines as one vector", "bool", False),
            Param("keep", "Keep original", "bool", True),
            Param("layer", "Layer", "choice", "same", choices=[("same", "Same as original"), ("active", "Active layer")])],
                min_selection=1, shortcut="Ctrl+F9",
                tooltip="Outlines at a distance outside or inside the selection (steps of them, or to the centre), "
                        "as CorelDRAW's Contour"),
        Command("shape.outline", "Line to Shape (Outline to Object)...", _outline_to_object, SHAPE, [
            Param("width", "Line width", "length", 3.0, min=0.0),
            Param("ends", "Ends of open lines", "choice", "round", choices=[("round", "Round"), ("butt", "Flat")]),
            Param("corners", "Corners", "choice", "round",
                  choices=[("round", "Round"), ("sharp", "Sharp (mitred)"), ("bevel", "Bevelled")]),
            Param("keep", "Keep original", "bool", False)],
                min_selection=1, tooltip="Every line becomes the closed outline of a line that wide round it"),
        Command("edit.offset", "Offset...", _offset, SHAPE, [
            Param("distance", "Distance", "length", 3.0, min=0.0),
            Param("direction", "Direction", "choice", "outward", choices=[("outward", "Outward"), ("inward", "Inward")]),
            Param("corners", "Corners", "choice", "round", choices=[("round", "Round"), ("sharp", "Sharp")]),
            Param("keep", "Keep original", "bool", True),
            Param("layer", "Layer", "choice", "same", choices=[("same", "Same as original"), ("active", "Active layer")])],
                min_selection=1, shortcut="Ctrl+Shift+O"),
        Command("edit.join", "Join Vectors...", _join, EDIT, [Param("tolerance", "Gap tolerance", "length", 0.1, min=0.0)],
                min_selection=1, shortcut="Ctrl+J"),
        Command("edit.close", "Close Vectors", _map_contours(_close), EDIT,
                [Param("tolerance", "Snap tolerance", "length", 0.1, min=0.0)], min_selection=1),
        Command("edit.reverse", "Reverse Direction", _map_contours(lambda c, v: c.reversed()), EDIT, min_selection=1),
        Command("edit.group", "Group", _group, EDIT, [Param("name", "Name", "str", "")], min_selection=2,
                shortcut="Ctrl+G"),
        Command("edit.group_nested", "Group Inner and Outer...", _group_nested, EDIT, [
            Param("inside", "Pieces inside a hole", "choice", "parts",
                  choices=[("parts", "Are parts of their own"), ("all", "Go with the outermost outline")]),
            Param("layers", "Also what is on other layers (it goes to the outline's layer)", "bool", False),
            Param("lines", "Also the open lines inside", "bool", False)], shortcut="Ctrl+Alt+G",
                tooltip="Every outline and the holes inside it become one group by themselves: of the selection, or of the "
                        "whole sheet when nothing is selected"),
        Command("edit.rename", "Rename Vectors...", _rename, EDIT, [
            Param("name", "New name", "str", "Part {n}",
                  help="{n}: the number, {name}: the name it has, {layer}: its layer. Without {n} all get the same name"),
            Param("start", "First number", "int", 1, min=0),
            Param("digits", "Digits of the number", "int", 1, min=1, max=8),
            Param("order", "Numbered", "choice", "rows", choices=[
                ("rows", "Row by row, from the top left"), ("columns", "Column by column, from the top left"),
                ("clicked", "As they were selected"), ("drawn", "As they were drawn")])], min_selection=1, shortcut="F2",
                tooltip="Give all selected vectors a name at once"),
        Command("edit.ungroup", "Ungroup", _ungroup, EDIT, min_selection=1, shortcut="Ctrl+Shift+G"),
        Command("edit.explode", "Explode into Segments", _explode, EDIT, min_selection=1),
        Command("edit.smooth", "Smooth / Fit Arcs...", _map_contours(lambda c, v: vectorops.smooth(c, v["tolerance"])),
                EDIT, [Param("tolerance", "Tolerance", "length", 0.02, min=0.001)], min_selection=1),
        Command("edit.simplify", "Simplify...", _map_contours(lambda c, v: vectorops.simplify(c, v["tolerance"])),
                EDIT, [Param("tolerance", "Tolerance", "length", 0.05, min=0.001)], min_selection=1),
        Command("edit.fit_length", "Fit Length to Cutting Steps (LED Neon)...", _fit_length, EDIT, [
            Param("step", "Cutting step", "length", 10.0, min=0.1, max=10000.0,
                  help="The distance between two cutting marks of the strip (10 mm on many neon strips, 25 or 50 mm on "
                       "others): what is left after the last mark does not light"),
            Param("rounding", "Length", "choice", "down", choices=[
                ("down", "Shorter: down to a whole step"), ("nearest", "The nearest whole step"),
                ("up", "Longer: up to a whole step")]),
            Param("ends", "Open lines change at", "choice", "both", choices=[
                ("both", "Both ends (half each)"), ("start", "The start"), ("end", "The end")]),
            Param("closed", "Closed lines", "choice", "scale", choices=[
                ("scale", "Scale them a little"), ("gap", "Open them at the start (a gap)"),
                ("keep", "Leave them as they are")])],
                min_selection=1, tooltip="Every selected line becomes a whole number of cutting steps long, so that the whole "
                                         "LED strip lights"),
        Command("edit.straighten", "Straighten Lines (0° / 90°)...", _straighten, EDIT, [
            Param("max_angle", "Lines off by at most", "angle", 10.0, min=0.01, max=45.0,
                  help="Lines that stand at most this far off level or plumb become exactly level or plumb; lines between "
                       "two nodes picked in the node tool go to the nearer one however far off they stand")],
                min_selection=1, tooltip="Lines that stand a little askew become exactly 0 or 90 degrees, the nodes moved as "
                                         "little as they can be; curves stay curves"),
        Command("edit.polyline", "Convert to Polyline...", _map_contours(lambda c, v: vectorops.to_polyline(c, v["tolerance"])),
                EDIT, [Param("tolerance", "Tolerance", "length", 0.01, min=0.001)], min_selection=1),
        Command("edit.centerline", "Centre Line (Single Line)...", _centerline, EDIT, [
            Param("pixel_size", "Resolution (0 = automatic)", "length", 0.0, min=0.0,
                  help="The shapes are rasterised at this pixel size; smaller is finer and slower"),
            Param("smoothing", "Smoothing (pixels)", "float", 0.8, min=0.1, max=10.0),
            Param("keep", "Keep the outlines", "bool", False)], min_selection=1,
                tooltip="Single lines along the middle of closed shapes, e.g. text for single line engraving"),
        Command("edit.doctor", "Vector Doctor...", _doctor, EDIT, [
            Param("gap", "Close gaps up to", "length", 0.1, min=0.0),
            Param("min_size", "Tiny if smaller than", "length", 0.05, min=0.0),
            Param("fix", "Fix automatically", "bool", True)],
                tooltip="Checks the selection (or the whole sheet) for open, nearly closed, tiny, duplicate and "
                        "self-crossing vectors, fixes what it can and selects the rest."),
        Command("edit.dedupe", "Delete Duplicates...", _dedupe, EDIT, [
            Param("tolerance", "Tolerance", "length", 0.01, min=0.0001),
            Param("scope", "Search in", "choice", "sheet", choices=[("sheet", "Whole sheet"), ("selection", "Selection")])]),
        # corners
        Command("corner.fillet", "Fillet Corners...", _map_contours(lambda c, v: vectorops.fillet(c, v["radius"])),
                CORNER, [Param("radius", "Radius", "length", 3.0, min=0.0)], min_selection=1),
        Command("corner.chamfer", "Chamfer Corners...", _map_contours(lambda c, v: vectorops.chamfer(c, v["distance"])),
                CORNER, [Param("distance", "Distance", "length", 3.0, min=0.0)], min_selection=1),
        Command("corner.dogbone", "Dog-bone / T-bone Corners...",
                _map_contours(lambda c, v: vectorops.dogbone(c, v["diameter"], v["cut"], v["style"], v["clearance"])),
                CORNER, [Param("diameter", "Tool diameter", "length", 6.0, min=0.01),
                         Param("cut", "Cut", "choice", "inside", choices=[("inside", "Inside (pockets, slots)"),
                                                                          ("outside", "Outside (parts, tenons)")]),
                         Param("style", "Style", "choice", "dogbone", choices=[("dogbone", "Dog-bone"), ("tbone", "T-bone")]),
                         Param("clearance", "Clearance", "length", 0.05, min=0.0)], min_selection=1),
        # transforms
        Command("xform.move", "Move...", _move, XFORM, [Param("dx", "Move X", "length", 0.0),
                                                       Param("dy", "Move Y", "length", 0.0)] + copy,
                min_selection=1, shortcut="Ctrl+M"),
        Command("xform.move_to", "Position...", _move_to, XFORM, [
            Param("anchor", "Anchor", "choice", "bottom_left",
                  choices=[("bottom_left", "Bottom left"), ("center", "Centre"), ("top_left", "Top left"),
                           ("top_right", "Top right"), ("bottom_right", "Bottom right")]),
            Param("x", "X", "length", 0.0), Param("y", "Y", "length", 0.0)], min_selection=1),
        Command("xform.rotate", "Rotate...", _rotate, XFORM, [Param("angle", "Angle", "angle", 90.0)] + about + copy,
                min_selection=1, shortcut="Ctrl+Shift+R"),     # (Ctrl+R repeats the last action, as in CorelDRAW)
        Command("xform.smallest_box", "Turn to the Smallest Box...", _smallest_box, XFORM, [
            Param("keep", "Smallest", "choice", "area", choices=[
                ("area", "Width x height (the least room)"), ("width", "Width (along X)"), ("height", "Height (along Y)")]),
            Param("lie", "Long side", "choice", "nearest", choices=[
                ("nearest", "Where the smaller turn puts it"), ("wide", "Along X"), ("tall", "Along Y")]),
            Param("each", "Each vector on its own", "bool", True,
                  help="Off: the selection is turned as one, about its middle")],
                min_selection=1, tooltip="Turns the vector until it takes the least room (an S, a slanted part): both its "
                                         "width and height as small as they can be together"),
        Command("xform.scale", "Scale...", _scale, XFORM, [
            Param("sx", "Scale X %", "percent", 100.0, min=0.001), Param("sy", "Scale Y %", "percent", 100.0, min=0.001),
            Param("uniform", "Keep proportions", "bool", True)] + about + copy, min_selection=1),
        Command("xform.size", "Set Size...", _size, XFORM, [
            Param("width", "Width", "length", 100.0, min=0.001), Param("height", "Height", "length", 100.0, min=0.001),
            Param("uniform", "Keep proportions (use width)", "bool", True)], min_selection=1),
        Command("xform.mirror", "Mirror...", _mirror, XFORM, [
            Param("axis", "Mirror", "choice", "horizontal",
                  choices=[("horizontal", "Left / right"), ("vertical", "Top / bottom")])] + about + copy,
                min_selection=1),
        Command("xform.slant", "Slant...", _slant, XFORM, [
            Param("angle_x", "Horizontal slant", "angle", 15.0, min=-80.0, max=80.0),
            Param("angle_y", "Vertical slant", "angle", 0.0, min=-80.0, max=80.0)] + about + copy, min_selection=1),
        Command("xform.rot90l", "Rotate 90° Left", _about_centre(lambda c: Transform.rotate(math.pi / 2, c)), XFORM,
                min_selection=1, tooltip="Turn the selection a quarter turn counter-clockwise about its centre"),
        Command("xform.rot90r", "Rotate 90° Right", _about_centre(lambda c: Transform.rotate(-math.pi / 2, c)), XFORM,
                min_selection=1, tooltip="Turn the selection a quarter turn clockwise about its centre"),
        Command("xform.rot180", "Rotate 180°", _about_centre(lambda c: Transform.rotate(math.pi, c)), XFORM,
                min_selection=1),
        Command("xform.flip_h", "Flip Left / Right", _about_centre(lambda c: Transform.mirror(True, c)), XFORM,
                min_selection=1, tooltip="Mirror the selection about its own centre line"),
        Command("xform.flip_v", "Flip Top / Bottom", _about_centre(lambda c: Transform.mirror(False, c)), XFORM,
                min_selection=1, tooltip="Mirror the selection about its own centre line"),
        # the whole model (sheet): turned or mirrored with everything on it, as ArtCAM's Model > Rotate / Mirror
        Command("model.rot90l", "Rotate Model 90° Left", _turn_model("left"), MODEL,
                tooltip="Turn the sheet a quarter turn counter-clockwise with everything on it (width and height swap)"),
        Command("model.rot90r", "Rotate Model 90° Right", _turn_model("right"), MODEL,
                tooltip="Turn the sheet a quarter turn clockwise with everything on it (width and height swap)"),
        Command("model.rot180", "Rotate Model 180°", _turn_model("half"), MODEL,
                tooltip="Turn the sheet half a turn with everything on it"),
        Command("model.mirror_lr", "Mirror Model Left / Right", _turn_model("mirror_lr"), MODEL,
                tooltip="Mirror the sheet with everything on it, left to right (the back side of the plate)"),
        Command("model.mirror_tb", "Mirror Model Top / Bottom", _turn_model("mirror_tb"), MODEL,
                tooltip="Mirror the sheet with everything on it, top to bottom (the back side of the plate)"),
        Command("arrange.align", "Align...", _align, ARRANGE, [
            Param("mode", "Align", "choice", "left", choices=[
                ("left", "Left"), ("hcenter", "Centre horizontally"), ("right", "Right"), ("bottom", "Bottom"),
                ("vcenter", "Centre vertically"), ("top", "Top"), ("center", "Centre")]),
            Param("relative", "Relative to", "choice", "selection",
                  choices=[("selection", "Selection"), ("sheet", "Sheet")]),
            Param("each", "Move each vector separately", "bool", True)], min_selection=1),
        Command("arrange.center", "Centre on Sheet", lambda ctx, v: _align(ctx, {"mode": "center", "relative": "sheet",
                                                                                 "each": False}),
                ARRANGE, min_selection=1, shortcut="F9"),
        Command("arrange.distribute", "Distribute...", _distribute, ARRANGE, [
            Param("axis", "Direction", "choice", "x", choices=[("x", "Horizontally"), ("y", "Vertically")])],
                min_selection=3),
        Command("arrange.array", "Rectangular Array...", _array_rect, ARRANGE, [
            Param("rows", "Rows", "int", 2, min=1, max=1000), Param("cols", "Columns", "int", 3, min=1, max=1000),
            Param("spacing", "Spacing is", "choice", "gap", choices=[("gap", "Gap between copies"), ("pitch", "Pitch")]),
            Param("dx", "X spacing", "length", 10.0), Param("dy", "Y spacing", "length", 10.0)], min_selection=1),
        Command("arrange.circular", "Circular Array...", _array_circ, ARRANGE, [
            Param("count", "Number of copies", "int", 6, min=2, max=1000),
            Param("angle", "Total angle", "angle", 360.0),
            Param("about", "Centre", "choice", "point", choices=[("point", "Point"), ("sheet", "Sheet centre"),
                                                                ("origin", "Origin")]),
            Param("cx", "Centre X", "length", 0.0, visible={"about": "point"}),
            Param("cy", "Centre Y", "length", 0.0, visible={"about": "point"}),
            Param("rotate_copies", "Rotate copies", "bool", True)], min_selection=1),
        Command("arrange.along", "Copy Along Vector...", _along_path, ARRANGE, [
            Param("count", "Number of copies", "int", 5, min=1, max=10000),
            Param("rotate", "Rotate copies to follow the vector", "bool", True),
            Param("delete_originals", "Delete the originals", "bool", False)], min_selection=2,
                tooltip="Select the vectors to copy and one open vector (or select the path last)."),
        # selection
        Command("select.all", "Select All", _select_all, SELECT, shortcut="Ctrl+A"),
        Command("select.invert", "Invert Selection", _invert, SELECT, shortcut="Ctrl+Shift+I"),
        Command("select.open", "Select Open Vectors", _select_open, SELECT),
        Command("select.similar", "Select Similar...", _select_similar, SELECT,
                [Param("tolerance", "Tolerance", "length", 0.1, min=0.0)], min_selection=1),
    ]
