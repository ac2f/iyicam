"""The first look at a drawing that came in: what would keep it from being cut, before any toolpath is set.

The same faults that a toolpath is refused for when it is calculated (:mod:`iyicam.cam.cutcheck`), and lines that do not meet:
one :class:`~iyicam.cam.precheck.Check` for each kind, with its vectors. Nothing is changed here. (Parts beside the sheet are no
fault yet: a drawing comes in where it was drawn and is nested after.)"""
from __future__ import annotations

import math

from ..core import vectorops
from ..core.document import Project, Sheet, Tool, VectorObject
from . import cutcheck
from .precheck import Check

GAP = 0.5                  # mm: the ends of a line this close were meant to meet
MOST = 4000                # contours: more than this are not compared with one another (it would hold the window)


def tool_for(project: Project, tools: list[Tool]) -> Tool | None:
    """The tool the distances are judged by: that of the last toolpath which cuts parts out, else the first of the list."""
    used = [t.tool for t in project.toolpaths if t.op == "profile"]
    if used:
        return used[-1]
    return next((t for t in tools if t.type == "end_mill"), None)


def copies(objects: list[VectorObject]) -> list[str]:
    """The vectors that lie exactly on another one (the first of each pile is not one of them)."""
    return [o.id for g in vectorops.find_duplicates(objects, 0.01) for o in g[1:]]


def gaps(objects: list[VectorObject]) -> list[tuple[VectorObject, int, float]]:
    """``(vector, contour, gap)`` of the lines whose ends nearly meet."""
    return [(o, i, math.dist(c.start, c.end)) for o in objects for i, c in enumerate(o.contours)
            if not c.closed and len(c.segs) > 1 and math.dist(c.start, c.end) <= min(GAP, 0.1 * c.length())]


def run(project: Project, sheet: Sheet, ids=None, tool: Tool | None = None) -> list[Check]:
    """What to look at among the parts of ``sheet`` (``ids``: only these vectors)."""
    from ..nesting.parts import nestable
    objs = [o for o in nestable(project, [sheet]) if ids is None or o.id in ids]
    out: list[Check] = []

    def look(kind: str, text: str, vectors) -> None:
        out.append(Check(kind, "look", text, sheet_id=sheet.id, vectors=list(dict.fromkeys(vectors))))
    twice = copies(objs)
    if twice:
        look("copies", f"{len(twice)} vector(s) lie exactly on another one: they would be cut twice", twice)
        gone = set(twice)
        objs = [o for o in objs if o.id not in gone]
    near = gaps(objs)
    if near:
        look("gaps", f"{len(near)} line(s) are nearly closed, their ends {max(g for _, _, g in near):.2g} mm apart at most",
             [o.id for o, _, _ in near])
    lines = {(o.id, i) for o, i, _ in near}
    opened = [o.id for o in objs for i, c in enumerate(o.contours) if not c.closed and c.segs and (o.id, i) not in lines]
    if opened:
        look("open", f"{len(opened)} open line(s): only a cut on the line can take them", opened)
    if sum(len(o.contours) for o in objs) <= MOST:
        d = tool.diameter if tool is not None else 0.0
        pr = cutcheck.check(objs, tool_diameter=d, side="outside" if d > 0 else None)

        def of(keys):
            return [k.split(":")[0] for k in keys]
        if pr.overlaps:
            vs = of(k for p in pr.overlaps for k in p)
            look("overlap", f"{len(set(vs))} vector(s) cross one another: one toolpath cannot cut them together", vs)
        if pr.tight:
            vs = of(k for a, b, _ in pr.tight for k in (a, b))
            look("tight", f"{len(pr.tight)} pair(s) of parts are closer together than a {d:g} mm tool needs", vs)
        if pr.narrow:
            look("narrow", f"{len(pr.narrow)} hole(s) are too narrow for a {d:g} mm tool", of(k for k, _ in pr.narrow))
    return out
