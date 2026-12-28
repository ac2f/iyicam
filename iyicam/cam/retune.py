"""What can be changed on a toolpath that is calculated, without calculating it again: the safe Z, the feed and plunge rates,
the spindle, the tool number and the name.  They are written into the moves that are there (the same moves, with the new
heights and feeds), so the G-code of a toolpath that took minutes to make changes at once.  Everything else (the tool's
size, the depths, the cut order, the vectors) changes the path itself and needs the calculation.

Used by the toolpath window, Material Setup (the project's safe Z) and the values of a toolpath in Save G-code: one rule.
"""
from __future__ import annotations

import copy
from dataclasses import replace

from ..core.tooling import Tool
from .moves import ArcMove, DrillCycle, Feed, Rapid, Toolpath

#: the fields of a tool that the moves do not depend on but through their feeds (written in again) or not at all
TOOL_FIELDS = ("feed_rate", "plunge_rate", "spindle_speed", "spindle_dir", "coolant", "number", "name", "notes", "group",
               "id")
EPS = 1e-6


def same_path(a: Tool, b: Tool) -> bool:
    """Whether two tools cut the same path (only fields of :data:`TOOL_FIELDS` differ)."""
    da, db = a.to_dict(), b.to_dict()
    for k in TOOL_FIELDS:
        da.pop(k, None)
        db.pop(k, None)
    return da == db


def _feed(f: float, vertical: bool, of: float, nf: float, op: float, np_: float) -> float:
    """The new rate of a move cut at ``f``: the plunge rate for a plunge, the feed rate for a cut, and a rate that was a share
    of the feed rate (a slower corner, a finishing pass) the same share of the new one."""
    if abs(f - op) < EPS and (vertical or abs(of - op) > EPS):
        return np_
    if abs(f - of) < EPS:
        return nf
    return f * nf / of if of > EPS else f


def retune(tp: Toolpath, old_tool: Tool, new_tool: Tool, old_safe: float, new_safe: float) -> int:
    """Put the new heights and feeds into the moves of a calculated toolpath.  The moves that change are new ones: the ones
    that were there may be another toolpath's too, and are what the calculation keeps to use again (cam/profile.py).  Rapids at the old safe Z go to the new
    one; when it is lower, no rapid stays above it (the short hops between cuts, at the clearance over the surface, are
    lowered with it when they were higher).  How many moves changed."""
    of, nf = old_tool.feed_rate, new_tool.feed_rate
    op, np_ = old_tool.plunge_rate, new_tool.plunge_rate
    refeed = abs(of - nf) > EPS or abs(op - np_) > EPS
    lift = abs(old_safe - new_safe) > EPS
    n = 0
    pos = None
    out = []
    for m in tp.moves:
        if isinstance(m, Rapid):
            if lift and (abs(m.z - old_safe) < EPS or (new_safe < old_safe and new_safe < m.z <= old_safe + EPS)):
                m = replace(m, z=new_safe)
                n += 1
        elif isinstance(m, (Feed, ArcMove)) and refeed:
            vertical = pos is not None and abs(pos[0] - m.x) < EPS and abs(pos[1] - m.y) < EPS and m.z < pos[2] - EPS
            f = _feed(m.f, vertical, of, nf, op, np_)
            if abs(f - m.f) > EPS:
                m = replace(m, f=f)
                n += 1
        elif isinstance(m, DrillCycle) and refeed:
            f = _feed(m.f, True, of, nf, op, np_)
            if abs(f - m.f) > EPS:
                m = replace(m, f=f)
                n += 1
        if isinstance(m, (Rapid, Feed, ArcMove)):
            pos = (m.x, m.y, m.z)
        elif isinstance(m, DrillCycle):
            pos = (m.x, m.y, m.r)
        out.append(m)
    tp.moves = out
    tp.safe_z = new_safe
    tp.tool = copy.deepcopy(new_tool)
    tp._stats_cache.clear()                    # (the time of the moves changed with their feeds)
    return n
