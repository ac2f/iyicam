"""What the jobs of before say about a new one: the toolpaths that are always made in a plate of this thickness.

The jobs are the project files that lie beside the drawing that came in (``customer/job.icam``: the folders of the other customers
too). They are only read. Of each one the toolpaths that go through the plate are looked at: what cuts the parts out, what drills,
and which layers were drilled or cut otherwise. The settings most jobs agree on are proposed (:func:`suggest`); nothing is made
here."""
from __future__ import annotations

import json
import os
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from ..core.document import Project, Selection, Sheet, ToolpathDef, VectorObject, toolpath_from_dict

MOST = 400               # project files looked at (the newest)
LAST = 40                # jobs of one thickness that have a say (the newest)
LEAST = 2                # jobs that must agree: once is no habit
SAME = 0.05              # mm: the same thickness


@dataclass
class Job:
    path: str
    when: float
    toolpaths: list[tuple[float, dict]] = field(default_factory=list)         # (thickness of what it cuts, as saved)
    layers: dict[str, set[str]] = field(default_factory=dict)                 # name of a layer -> what was done with it


@dataclass
class Suggestion:
    role: str                      # "drill" | "cut"
    tdef: ToolpathDef
    uses: int                      # jobs that did it like this ...
    of: int                        # ... of those that did it at all
    thickness: float


_read: dict[str, tuple[tuple[int, int], Job | None]] = {}


def role_of(t: dict, thickness: float) -> str:
    """``cut`` (outside, through the plate), ``drill`` (through it) or ``other``."""
    p = t.get("params") or {}
    depth = p.get("cut_depth")
    if not isinstance(depth, (int, float)):
        depth = 0.0
    whole = bool(p.get("through")) or thickness - SAME <= depth <= thickness + 1.0
    if whole and t.get("op") == "profile" and p.get("side", "outside") == "outside":
        return "cut"
    return "drill" if t.get("op") == "drill" else "other"


def _job(path: str, when: float) -> Job | None:
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    base = float((d.get("material") or {}).get("thickness") or 0.0)
    names = {la["id"]: la.get("name", "") for la in d.get("layers", [])}
    thick = {s["id"]: float(s.get("thickness") or base) for s in d.get("sheets", [])}
    where = {v["id"]: (names.get(v.get("layer"), ""), s["id"]) for s in d.get("sheets", []) for v in s.get("vectors", [])}
    out = Job(path, when)
    for t in d.get("toolpaths", []):
        if not t.get("enabled", True):
            continue
        sel = t.get("selection") or {}
        if sel.get("mode") == "layers":
            lids = {names.get(i) for i in sel.get("layers", [])}
            on = {w for w in where.values() if w[0] in lids}
        else:
            on = {where[i] for i in sel.get("vectors", []) if i in where}
        if t.get("sheets"):
            on = {w for w in on if w[1] in t["sheets"]}
        depths = {thick[s] for _n, s in on}
        if len(depths) != 1:                             # (nothing is left of what it cut, or plates of several thicknesses)
            continue
        th = depths.pop()
        out.toolpaths.append((th, t))
        for n in {n for n, _s in on}:
            out.layers.setdefault(n.casefold(), set()).add(role_of(t, th))
    return out


def read(path: str) -> Job | None:
    """The job of a project file (kept until the file changes). None: it cannot be read, or cuts nothing."""
    try:
        st = os.stat(path)
        key = (st.st_mtime_ns, st.st_size)
        kept = _read.get(path)
        if kept is None or kept[0] != key:
            try:
                job = _job(path, st.st_mtime)
            except (ValueError, KeyError, TypeError, AttributeError):         # (no project, or a damaged one)
                job = None
            _read[path] = kept = (key, job if job is not None and job.toolpaths else None)
        return kept[1]
    except OSError:
        return None


def files(places: Iterable[str], limit: float = 3.0) -> list[str]:
    """The project files in the folder of each of ``places`` (files) and in the folders beside it, up to two levels above
    it (``month/customer/job.icam``), the newest first."""
    until = time.monotonic() + limit
    found: dict[str, float] = {}
    seen: dict[str, list[str]] = {}

    def look(folder: str) -> list[str]:
        if folder in seen or time.monotonic() > until:
            return seen.get(folder, [])
        inner = seen[folder] = []
        try:
            with os.scandir(folder) as it:
                for e in it:
                    if e.name.lower().endswith(".icam") and e.is_file():
                        found[e.path] = e.stat().st_mtime
                    elif not e.name.startswith((".", "$")) and e.is_dir(follow_symlinks=False):
                        inner.append(e.path)
        except OSError:
            pass
        return inner
    for p in places:
        here = os.path.dirname(os.path.abspath(p))
        look(here)
        folders, up = [here], here
        for _ in range(2):                               # (month/customer/job.icam: the folders beside it, and beside the month)
            up = os.path.dirname(up)
            if os.path.dirname(up) == up or Path(up) in (Path.home(), Path.home() / "Documents", Path.home() / "Desktop"):
                break                                    # (never the whole disk or everything the person has)
            folders.append(up)
        for top in folders[1:]:
            level = [top]
            for _ in range(folders.index(top) + 1):
                level = sorted((f for x in level for f in look(x)), reverse=True)
    return sorted(found, key=lambda f: -found[f])[:MOST]


def jobs(places: Iterable[str], limit: float = 20.0) -> list[Job]:
    """The jobs of before, the newest first (what is read in ``limit`` seconds)."""
    until, out = time.monotonic() + limit, []
    for f in files(places, limit / 2):
        if time.monotonic() > until:
            break
        j = read(f)
        if j is not None:
            out.append(j)
    return out


def layer_roles(past: list[Job]) -> dict[str, str]:
    """What is done with the layers of a name, where the jobs agree: ``{name: role}``."""
    count: dict[str, Counter] = {}
    for j in past:
        for n, roles in j.layers.items():
            count.setdefault(n, Counter()).update(roles)
    out = {}
    for n, c in count.items():
        role, k = c.most_common(1)[0]
        if k >= LEAST and 2 * k > sum(c.values()):
            out[n] = role
    return out


def _habit(past: list[Job], role: str, thickness: float) -> tuple[dict, int, int] | None:
    """The toolpath of ``role`` most jobs of this thickness have: ``(as saved in the newest of them, jobs like it, jobs)``."""
    def how(t: dict) -> tuple:
        tool, p = t.get("tool") or {}, t.get("params") or {}
        return tool.get("type"), round(float(tool.get("diameter") or 0), 2), round(float(p.get("allowance") or 0), 2)

    def feed(t: dict) -> float:
        return float((t.get("tool") or {}).get("feed_rate") or 0)
    mine: list[list[dict]] = []
    for j in past:
        ts = [t for th, t in j.toolpaths if abs(th - thickness) <= SAME and role_of(t, th) == role]
        if role == "drill":                              # (one that stops in the plate is another thing)
            ts = [t for t in ts if (t.get("params") or {}).get("through")
                  or thickness - SAME <= float((t.get("params") or {}).get("cut_depth") or 0) <= thickness + 1.0]
        if ts:
            mine.append(ts)
        if len(mine) == LAST:
            break
    votes = Counter(k for ts in mine for k in dict.fromkeys(how(t) for t in ts))
    if not votes:
        return None
    key, n = votes.most_common(1)[0]                     # (as many: that of the newest job)
    if n < LEAST:
        return None
    like = [t for ts in mine for t in ts if how(t) == key]
    speed = Counter(feed(t) for t in like).most_common(1)[0][0]
    return next(t for t in like if feed(t) == speed), n, len(mine)


def _next_name(project: Project, name: str) -> str:
    """``name`` or the next free number in it (``kesim01``, ``kesim02`` ...)."""
    taken = {t.name for t in project.toolpaths}
    n, plain = 2, name
    while name in taken:
        m = re.search(r"\d+", plain.split("{")[0])
        if m:
            name = f"{plain[:m.start()]}{int(m.group()) + n - 1:0{len(m.group())}d}{plain[m.end():]}"
        else:
            name = f"{plain} {n}"
        n += 1
    return name


def _frame(v: VectorObject, sheet: Sheet, others: list[VectorObject]) -> bool:
    """The outline of the plate itself, drawn round the parts."""
    b, e = v.bbox(), 1.0
    edge = min(abs(b.xmin), abs(b.ymin), abs(b.xmax - sheet.width), abs(b.ymax - sheet.height)) <= e
    same = abs(b.width - sheet.width) <= e and abs(b.height - sheet.height) <= e
    return same or (edge and len(others) > 1 and all(
        o is v or (b.xmin <= c.xmin and b.ymin <= c.ymin and b.xmax >= c.xmax and b.ymax >= c.ymax)
        for o in others for c in (o.bbox(),)))


def suggest(project: Project, ids: Iterable[str], past: list[Job], tools: Iterable = ()) -> list[Suggestion]:
    """The toolpaths to propose for the vectors ``ids`` that no toolpath takes yet, and for the screw holes of their sheets: what is
    drilled first. Empty: the vectors lie on plates of several thicknesses, or the jobs do not say."""
    from ..nesting.parts import WASTE_LAYER
    from ..nesting.plate_holes import LAYER
    from .job import shown_on
    ids = set(ids)
    here = [s for s in project.sheets if any(v.id in ids for v in s.vectors)]
    thick = {round(project.sheet_thickness(s), 3) for s in here}
    if len(thick) != 1:
        return []
    th = thick.pop()
    own = os.path.normcase(os.path.abspath(project.path)) if project.path else None
    past = [j for j in past if os.path.normcase(os.path.abspath(j.path)) != own]
    known = {**layer_roles(past), LAYER.casefold(): "drill"}
    names = {la.id: la.name for la in project.layers if la.visible and not la.locked}
    todo: dict[str, list[str]] = {"drill": [], "cut": []}
    for s in here:
        taken = {v.id for t in project.toolpaths if shown_on(project, t, s) for v in project.vectors_for(t, s)}
        free = [v for v in s.vectors if v.id not in taken and v.layer_id in names and v.picture is None and v.contours
                and names[v.layer_id] != WASTE_LAYER and (v.id in ids or names[v.layer_id] == LAYER)]
        cut = [v for v in free if known.get(names[v.layer_id].casefold(), "cut") == "cut" and v.closed]
        todo["cut"] += [v.id for v in cut if not _frame(v, s, cut)]
        todo["drill"] += [v.id for v in free if known.get(names[v.layer_id].casefold()) == "drill" and v.closed]
    out = []
    for role, vectors in todo.items():
        habit = _habit(past, role, th) if vectors else None
        if habit is None:
            continue
        saved, n, of = habit
        old = toolpath_from_dict(saved)
        tool = old.tool.copy()
        now = next((t for t in tools if t.id == tool.id), None)
        if now is not None:
            tool.number = now.number                     # (where it is in the machine today)
        t = ToolpathDef(_next_name(project, old.name), old.op, tool, old.params, Selection("vectors", vectors),
                        safe_z=old.safe_z, clearance=old.clearance)
        out.append(Suggestion(role, t, n, of, th))
    return out
