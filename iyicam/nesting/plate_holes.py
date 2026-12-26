"""Screw holes of the plates of a nesting: every plate (a sheet, a plate of the stock, the new ones) has settings of its own,
or none.

The holes are made first and the parts keep clear of them, or the parts are placed first and the holes go where there is room.
They are the circles that Draw > Screw Holes makes, on the layer "Screw holes" (its places are worked out by
``cam.screwholes``); a drilling toolpath for them can be made at the same time."""
from __future__ import annotations

from ..cam import screwholes as SH
from ..core import clip, shapes
from ..core.document import Layer, Project, Selection, Sheet, ToolpathDef, VectorObject
from ..core.params import Param

LAYER = "Screw holes"
NAME = "Screw hole"
RESERVE = "reserve"             # the key of the new (reserve) sheets among the settings by plate


def screw_params() -> list[Param]:
    """The settings of screw holes (of the command, and of a plate in a nesting)."""
    out = [
        Param("diameter", "Hole diameter", "length", 4.0, min=0.1,
              help="Circles of this size are made: a drilling toolpath drills at their centres"),
        Param("room", "Free room round a hole", "length", 1.0, min=0.0,
              help="From the edge of the hole to where the tool cuts, and between two holes"),
        Param("keep_from", "Keep clear of", "choice", "toolpaths",
              choices=[("toolpaths", "What the calculated toolpaths cut (else the vectors)"),
                       ("vectors", "The vectors, grown by the distance below")]),
        Param("vector_distance", "The tool reaches from the vectors", "length", 6.0, min=0.0,
              help="For the vectors: about the tool's radius and its allowance (also when no toolpath is calculated)"),
        Param("along_tolerance", "May move along the edge by up to", "length", 60.0, min=0.0,
              help="A hole whose even place is where the tool cuts goes to the nearest free place this far"),
        Param("edge_tolerance", "May come nearer to / go farther from the edge by up to", "length", 4.0, min=0.0),
        Param("replace", "Replace the screw holes made before (this sheet)", "bool", True)]
    for k, group in (("bottom", "Bottom edge"), ("top", "Top edge"), ("left", "Left edge"), ("right", "Right edge")):
        out += [Param(f"{k}_on", "Holes on this edge", "bool", True, group=group),
                Param(f"{k}_margin", "From the edge (to the centre)", "length", 10.0, min=0.0, group=group),
                Param(f"{k}_spacing", "Spacing (at most)", "length", 300.0, min=10.0, group=group, visible={f"{k}_on": True})]
    return out


def plate_params() -> list[Param]:
    """The settings of the holes of one plate of a nesting: those of the command, and what a nesting adds."""
    return [Param("when", "The holes and the parts", "choice", "first",
                  choices=[("first", "The holes first: the parts keep clear of them"),
                           ("after", "The parts first: the holes go where there is room")]),
            Param("outline", "On a plate with a shape of its own: along its outline", "bool", True,
                  help="With the distance and the spacing of the bottom edge. Off: along the box round the plate, where there is material")
            ] + [p for p in screw_params() if p.name != "keep_from"] + [
        Param("tool", "Drilling toolpath with the tool (none = only the circles)", "tool", None, group="Drilling"),
        Param("through", "Drill through the material", "bool", True, group="Drilling"),
        Param("depth", "Hole depth", "length", 10.0, min=0.0, group="Drilling", visible={"through": False})]


def complete(values: dict | None) -> dict | None:
    """The settings of a plate with what is missing or not right as the program comes (``None``: no holes)."""
    if not isinstance(values, dict):
        return None
    out = {}
    for p in plate_params():
        if p.kind == "tool":
            out[p.name] = _tool(values.get(p.name))
            continue
        try:
            out[p.name] = p.coerce(values.get(p.name, p.default))
        except (TypeError, ValueError, KeyError, IndexError):
            out[p.name] = p.default
    return out


def stored(values: dict | None) -> dict | None:
    """The settings as they are kept in a file."""
    if values is None:
        return None
    t = values.get("tool")
    return {**values, "tool": t.to_dict() if hasattr(t, "to_dict") else t}


def _tool(v):
    from ..core.tooling import Tool
    if isinstance(v, dict):
        try:
            return Tool.from_dict(v)
        except (KeyError, TypeError, ValueError):
            return None
    return v


def edges_of(v: dict) -> dict[str, SH.Edge]:
    return {k: SH.Edge(bool(v[f"{k}_on"]), v[f"{k}_margin"], v[f"{k}_spacing"]) for k in SH.EDGES}


def summary(values: dict | None, fmt=lambda mm: f"{mm:g} mm", say=str) -> str:
    """The settings of a plate in a few words (``say``: into the language of the window)."""
    v = complete(values)
    if v is None:
        return say("none")
    on = [k for k in SH.EDGES if v[f"{k}_on"]]
    if not on:
        return say("none")
    gaps = sorted({v[f"{k}_spacing"] for k in on})
    text = f"Ø{fmt(v['diameter'])}, {say('every')} {' / '.join(fmt(g) for g in gaps)}"
    if len(on) < 4:
        text += " (" + ", ".join(map(say, on)) + ")"
    return text + (f", {say('drilled')}" if v["tool"] is not None else "")


def is_hole(project: Project, o: VectorObject) -> bool:
    layer = project.layer(o.layer_id)
    return layer is not None and layer.name == LAYER


def _places(width: float, height: float, outline, reach, v: dict) -> SH.Placed:
    if outline and v["outline"]:
        return SH.place_along(outline, v["bottom_margin"], v["bottom_spacing"], reach, v["diameter"], v["room"],
                              v["along_tolerance"])
    return SH.place(width, height, edges_of(v), reach, v["diameter"], v["room"], v["along_tolerance"], v["edge_tolerance"],
                    outline or None)


def reach_of(vectors: list[VectorObject], distance: float) -> list:
    closed, lines = [], []
    for o in vectors:
        if o.picture is not None:
            continue
        for c in o.contours:
            (closed if c.closed else lines).append(c.flatten(0.05))
    return SH.vector_reach(closed, lines, distance)


def reserve_on(container, values: dict | None, fixed: list[VectorObject], spacing: float) -> SH.Placed | None:
    """The holes of a plate before anything is nested onto it: their places, which become obstacles of the plate.
    ``fixed``: the parts that stay on it."""
    v = complete(values)
    if v is None or v["when"] != "first":
        return None
    region = clip.normalize(container.region)
    xs = [x for p in region for x, _ in p]
    ys = [y for p in region for _, y in p]
    if not xs:
        return None
    w, h = max(xs), max(ys)
    plain = len(region) == 1 and len(region[0]) == 4 and abs(abs(clip.area(region)) - w * h) < 1e-6 * w * h
    res = _places(w, h, None if plain else region, reach_of(fixed, v["vector_distance"]), v)
    # (the nesting keeps the gap between parts to an obstacle: what the tool needs beyond it is added to the hole)
    r = v["diameter"] / 2.0 + max(0.0, v["vector_distance"] + v["room"] - spacing)
    container.obstacles = list(container.obstacles) + [shapes.circle(p, r).flatten(0.05) for p in res.holes]
    return res


def draw(project: Project, sheet: Sheet, values: dict | None, placed: SH.Placed | None = None) -> SH.Placed | None:
    """The holes of ``sheet`` drawn as circles (and their toolpath made); ``placed``: where they were reserved."""
    from ..core import scope
    v = complete(values)
    if v is None:
        return None
    old = {o.id for o in sheet.vectors if is_hole(project, o)}
    if placed is None:
        placed = _places(sheet.width, sheet.height, sheet.outline, reach_of([o for o in sheet.vectors if o.id not in old],
                                                                             v["vector_distance"]), v)
    if v["replace"] and old:
        sheet.vectors = [o for o in sheet.vectors if o.id not in old]
        # (the toolpath that drilled nothing but those holes goes with them)
        project.toolpaths = [t for t in project.toolpaths if not (
            t.op == "drill" and t.selection.mode == "vectors" and t.selection.vector_ids and set(t.selection.vector_ids) <= old)]
    if not placed.holes:
        return placed
    layer = scope.layer_for(project, project.layer_by_name(LAYER) or Layer(LAYER, "#d62728"), sheet)
    made = [VectorObject([shapes.circle(p, v["diameter"] / 2.0)], layer.id, NAME) for p in placed.holes]
    sheet.vectors += made
    if v["tool"] is not None:
        params = {"through": True} if v["through"] else {"through": False, "cut_depth": v["depth"]}
        project.toolpaths.insert(0, ToolpathDef(f"{LAYER} - {sheet.name}", "drill", v["tool"], params,
                                                Selection("vectors", [o.id for o in made]), sheet_ids=[sheet.id]))
    return placed
