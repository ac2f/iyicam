"""Compute toolpaths for a project (per toolpath definition and sheet)."""
from __future__ import annotations

import traceback
from dataclasses import dataclass, field

import numpy as np

from ..core import clip
from ..core.document import Project, Sheet, ToolpathDef
from ..core.geom import BBox
from ..core.plate import Plate
from ..core.registry import REGISTRY, Registry
from .moves import ArcMove, DrillCycle, Feed, Toolpath
from .operation import OpContext


@dataclass
class ComputeResult:
    toolpaths: list[Toolpath] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None
    order: list[str] | None = None                          # cut order (vector contour keys)
    start_updates: dict = field(default_factory=dict)       # key -> better start point of the vector
    strategy: str | None = None                             # the order strategy used (what "auto" chose)
    problem_vectors: list[str] = field(default_factory=list)  # vectors that kept it from being cut (cutcheck)


class ComputeCancelled(BaseException):
    """A calculation that was cancelled by the user. It is not an ``Exception``, so that the strategies'
    own ``except Exception`` (a broken strategy must not crash the program) do not swallow it."""


def shown_on(project: Project, tdef: ToolpathDef, sheet: Sheet) -> bool:
    """Whether a toolpath belongs on this sheet (it is calculated there: ``sheets_for``). A toolpath kept to a group of sheets
    or to some sheets is listed only on those, so the toolpaths of one group do not crowd the list of another."""
    return any(s.id == sheet.id for s in sheets_for(project, tdef))


def sheets_for(project: Project, tdef: ToolpathDef) -> list[Sheet]:
    """:func:`_sheets_for`, never beyond the toolpath's side of the project: a toolpath of an isolated group is on its sheets
    only, one of the rest of the project never on a sheet of an isolated group (whatever sheets it was kept to, wherever
    its vectors went)."""
    from ..core.scope import is_isolated, sheets_of_scope
    side = tdef.sheet_group if is_isolated(project, tdef.sheet_group) else ""
    allowed = {s.id for s in sheets_of_scope(project, side)}
    return [s for s in _sheets_for(project, tdef) if s.id in allowed]


def _sheets_for(project: Project, tdef: ToolpathDef) -> list[Sheet]:
    """The sheets a toolpath is calculated on: the ones listed, else the sheets of its sheet group, else every sheet.

    A toolpath of chosen vectors is calculated where its vectors are: on those of the sheets above that hold some of them,
    and when none of them does (the vectors were nested onto another sheet, or chosen on another sheet than the one the
    window was opened on), on the sheets that hold them. A toolpath of layers kept to sheets where those layers have no
    vector goes to the sheets where they have (not one whose sheets were all deleted: its parts went with them, and it would
    cut those of another sheet a second time). Before, it was calculated on a sheet without its vectors and made nothing,
    without a word."""
    if tdef.sheet_ids is None and tdef.sheet_group:
        base = [s for s in project.sheets if s.group == tdef.sheet_group]
    elif tdef.sheet_ids is None:                   # (the project's: on every sheet that is not isolated)
        base = [s for s in project.sheets if not (s.isolated and s.group)]
    else:
        wanted = set(tdef.sheet_ids)
        base = [s for s in project.sheets if s.id in wanted]
    sel = tdef.selection
    if tdef.sheet_ids is None:                     # (every sheet, or the sheets of a group: as they are)
        return base
    if sel.mode != "layers" and sel.vector_ids:
        ids = set(sel.vector_ids)
        holding = [s for s in project.sheets if any(v.id in ids for v in s.vectors)]
        if holding:
            hold = {s.id for s in holding}
            return [s for s in base if s.id in hold] or holding
    elif sel.mode == "layers" and sel.layer_ids:
        # (a toolpath of layers kept to some sheets where those layers have nothing: on the sheets where they have)
        lids = set(sel.layer_ids)
        if base and not any(v.layer_id in lids for s in base for v in s.vectors):
            holding = [s for s in project.sheets if any(v.layer_id in lids for v in s.vectors)]
            if holding:
                return holding
    return base


def project_tools(project: Project, sheet: Sheet | None = None) -> list:
    """The tools of the project's toolpaths, those that cut on ``sheet`` first."""
    here = {t.id for t in project.toolpaths if sheet is not None and sheet in sheets_for(project, t)}
    return [t.tool for t in sorted(project.toolpaths, key=lambda t: t.id not in here)]


def set_thickness(project: Project, sheet: Sheet, value: float, which: str = "same") -> tuple[list[Sheet], list]:
    """A new thickness for ``sheet`` and, ``which``: ``same``, the other sheets of its side that had the same thickness
    (the material of the job), ``all`` every sheet of its side, ``this`` that sheet only.  The project's thickness (that
    of a new sheet) follows unless only one sheet changed.  A toolpath that cut exactly as deep as the old thickness without
    being a through cut (a depth typed or put in by a package as "the thickness") goes as deep as the new one, when every
    sheet it cuts on changed.  Answers the sheets and the toolpaths that changed."""
    from ..core.scope import sheets_with
    old = project.sheet_thickness(sheet)
    if which == "all":
        sheets = sheets_with(project, sheet)
    elif which == "same":
        sheets = [s for s in sheets_with(project, sheet) if abs(project.sheet_thickness(s) - old) < 1e-6]
    else:
        sheets = [sheet]
    if sheet not in sheets:
        sheets.append(sheet)
    changed = [s for s in sheets if abs(project.sheet_thickness(s) - value) > 1e-9 or s.thickness is None]
    for s in sheets:
        s.thickness = value
    if which != "this" and abs(project.material.thickness - old) < 1e-6:
        for s in project.sheets:                   # (a sheet of the other side without a thickness of its own keeps the old one)
            if s.thickness is None:
                s.thickness = project.material.thickness
        project.material.thickness = value
    followed = []
    if abs(old - value) > 1e-9:
        ids = {s.id for s in sheets}
        for t in project.toolpaths:
            d = t.params.get("cut_depth")
            if t.params.get("through") or not isinstance(d, (int, float)) or isinstance(d, bool) or abs(d - old) > 1e-6:
                continue
            on = [s for s in sheets_for(project, t) if project.vectors_for(t, s)]
            if on and all(s.id in ids for s in on):
                t.params["cut_depth"] = value
                followed.append(t)
    return changed, followed


def compute_toolpath(project: Project, tdef: ToolpathDef, sheet: Sheet,
                     registry: Registry = REGISTRY, tolerance: float = 0.005,
                     previous: list[Toolpath] | None = None, force_smart: bool = False,
                     events: list | None = None, check_cut: bool = True) -> ComputeResult:
    """Calculate one toolpath on one sheet. ``events`` (a list): the ``toolpath_computed`` hooks are not run
    but appended to it as ``(hook, args)``, for the caller to run where it is safe (a calculation in a thread).
    ``check_cut``: vectors that cannot be cut (cutcheck) are refused (False: only for tests of the strategies on any
    input)."""
    cls = registry.operations.get(tdef.op)
    res = ComputeResult()
    if cls is None:
        res.error = f"Unknown toolpath type '{tdef.op}' (missing plugin?)"
        return res
    objects = project.vectors_for(tdef, sheet)
    if not objects:
        if tdef.selection.mode != "layers" and tdef.selection.vector_ids and \
                not any(v.id in set(tdef.selection.vector_ids) for s in project.sheets for v in s.vectors):
            res.warnings.append("The vectors of this toolpath are gone: select vectors and edit the toolpath")
        return res
    reach = 2.0 * max(sheet.width, sheet.height, 100.0)
    if tdef.tool.diameter > reach:                       # (a cutter wider than the sheet makes the offset ask the geometry for the impossible)
        res.error = (f"The tool diameter ({tdef.tool.diameter:g} mm) is more than twice the sheet: "
                     "check the tool (millimetres, not micrometres?)")
        return res
    # vectors on one another, parts closer together than the tool needs, holes it does not fit in: not cut
    from .cutcheck import Problems, check_toolpath
    try:
        problems = check_toolpath(cls, cls(tdef.params).values, objects, tdef.tool.diameter) if check_cut else Problems()
    except clip.TooComplex as exc:
        res.error = str(exc)
        return res
    if problems:
        res.error = ("Not cut: " + problems.text() + ". Select them with Vectors > Select ... or fix the drawing "
                     "(move them apart, weld or delete the copy, a smaller tool).")
        res.problem_vectors = problems.vector_ids()
        return res
    if cls.tool_types and tdef.tool.type not in cls.tool_types:
        res.warnings.append(f"{cls.label} is not meant for a {tdef.tool.type.replace('_', ' ')} tool")
    ctx = OpContext(project, sheet, tdef, objects, tolerance, previous=list(previous or []),
                    force_smart=force_smart)
    if ctx.clearance > ctx.safe_z + 1e-9:
        res.warnings.append(f"The rapid-down clearance ({ctx.clearance:g} mm) is higher than the safe Z "
                            f"({ctx.safe_z:g} mm): set them in Toolpaths > Material Setup")
    try:
        res.toolpaths = cls(tdef.params).compute(ctx)
        res.order, res.start_updates, res.strategy = ctx.order, dict(ctx.start_updates or {}), ctx.strategy
    except clip.TooComplex as exc:      # (shapes piled on one spot: said as it is, no traceback)
        res.error = str(exc)
    except Exception as exc:  # strategies (and plugins) must never crash the application
        res.error = f"{type(exc).__name__}: {exc}"
        res.warnings.append(traceback.format_exc(limit=4))
    res.warnings = (ctx.warnings + res.warnings + safety_warnings(project, sheet, res.toolpaths)
                    + loose_cut_warnings(previous or [], res.toolpaths))
    for tp in res.toolpaths:
        tp.warnings = list(res.warnings)
    if events is None:
        registry.emit("toolpath_computed", project, tdef, sheet, res)
    else:
        events.append(("toolpath_computed", (project, tdef, sheet, res)))
    return res


def safety_warnings(project: Project, sheet: Sheet, toolpaths: list[Toolpath],
                    spoilboard: float = 1.0, margin: float = 0.01) -> list[str]:
    """Checks every machine operator wants before pressing start."""
    out = []
    thick = project.sheet_thickness(sheet)
    for tp in toolpaths:
        st = tp.stats(timed=False)
        if not st.feed_length:
            continue
        below = -st.zmin - thick
        if below > spoilboard + 1e-6:
            out.append(f"{tp.name}: goes {below:.2f} mm below the material (into the spoilboard)")
        wraps = project.material.rotary  # Y beyond the circumference just turns further
        if (st.xmin < -margin or st.xmax > sheet.width + margin
                or (not wraps and (st.ymin < -margin or st.ymax > sheet.height + margin))):
            out.append(f"{tp.name}: cuts outside the sheet ({st.xmin:.1f}, {st.ymin:.1f}) - "
                       f"({st.xmax:.1f}, {st.ymax:.1f})")
        if sheet.outline and not wraps:
            pts = tp.cut_points()
            if pts:
                out_of = ~Plate.of(sheet).contains(np.asarray(pts), margin)
                if out_of.any():
                    x, y = pts[int(np.argmax(out_of))]
                    out.append(f"{tp.name}: cuts outside the outline of the plate ({sheet.name}) at "
                               f"({x:.1f}, {y:.1f})")
        fl = tp.tool.flute_length
        if fl > 0 and -st.zmin > fl + 1e-6 and tp.tool.type in ("end_mill", "ball_nose", "bull_nose"):
            out.append(f"{tp.name}: {-st.zmin:.2f} mm deep but the tool's flutes are only {fl:g} mm long")
    return out


_LOOSE = "' has already cut free: move it before '"


def _freed(tp: Toolpath) -> list[tuple[list, BBox]]:
    """What a toolpath cuts free: the polygons of each piece and their box (kept with the toolpath: asked for each time the
    list before saving is made)."""
    kept = tp._stats_cache.get("freed")
    if kept is None:
        kept = []
        for c in tp.cuts:
            if c.get("frees") and c.get("loop") is not None and not c.get("finish"):
                inner = clip.offset([c["loop"].flatten(0.1)], -c.get("radius", 0.0))
                if inner:
                    kept.append((inner, BBox.of_points([q for poly in inner for q in poly])))
        tp._stats_cache["freed"] = kept
    return kept


def loose_cuts(previous: list[Toolpath], toolpaths: list[Toolpath]) -> list[tuple[Toolpath, str, BBox]]:
    """Cuts made inside material that an earlier toolpath already cut free (and holds no tabs): each toolpath once, with what
    is wrong and where the first such part is."""
    regions = [(prev.name, inner, bb) for prev in previous for inner, bb in _freed(prev)]
    if not regions:
        return []
    out = []
    for tp in toolpaths:
        if not any(isinstance(m, (Feed, ArcMove, DrillCycle)) and m.z < -1e-6 for m in tp.moves):
            continue
        # (all along the cuts: a groove right across a part has both its ends beside it)
        pts = np.asarray(tp.cut_points(), float).reshape(-1, 2)
        for name, inner, bb in regions:
            near = pts[(pts[:, 0] >= bb.xmin) & (pts[:, 0] <= bb.xmax) & (pts[:, 1] >= bb.ymin) & (pts[:, 1] <= bb.ymax)]
            if len(near) and clip.region_mask(near, inner).any():
                out.append((tp, f"{tp.name} cuts inside parts that '{name}{_LOOSE}{name}'", bb))
                break
    return out


def loose_cut_warnings(previous: list[Toolpath], toolpaths: list[Toolpath]) -> list[str]:
    return [text for _tp, text, _box in loose_cuts(previous, toolpaths)]


def refresh_order_warnings(project: Project, results: dict[tuple[str, str], ComputeResult]) -> None:
    """The warnings that come from the order of the toolpaths, as the order is now (a toolpath moved before another is not
    calculated again for it)."""
    done: dict[str, list[Toolpath]] = {}
    for tdef in project.toolpaths:
        for sheet in sheets_for(project, tdef):
            r = results.get((tdef.id, sheet.id))
            if r is None:
                continue
            before = done.setdefault(sheet.id, [])
            r.warnings = [w for w in r.warnings if _LOOSE not in w] + loose_cut_warnings(before, r.toolpaths)
            if tdef.enabled:
                before.extend(r.toolpaths)


def compute_all(project: Project, registry: Registry = REGISTRY, only: set[str] | None = None,
                existing: dict[tuple[str, str], ComputeResult] | None = None,
                force_smart: set[str] | None = None, cancel=None, progress=None,
                events: list | None = None) -> dict[tuple[str, str], ComputeResult]:
    """Calculate the toolpaths (``only`` some of them); every toolpath sees what the ones
    before it on the sheet machine (from this run or ``existing`` results).

    ``cancel()`` is asked before every toolpath (``ComputeCancelled`` is raised when it says yes),
    ``progress(done, total, name)`` is told which toolpath is being calculated, ``events``: see
    :func:`compute_toolpath`."""
    out: dict[tuple[str, str], ComputeResult] = {}
    done: dict[str, list[Toolpath]] = {}
    jobs = [(t, s) for t in project.toolpaths for s in sheets_for(project, t) if only is None or t.id in only]
    from . import parallel
    if parallel.plan(project, registry, jobs, events) is not None:
        # (several sheets with much to cut: side by side, each sheet as below; the same results)
        if cancel is not None and cancel():
            raise ComputeCancelled()
        if progress is not None and jobs:
            progress(0, len(jobs), _shown_name(project, *jobs[0]))
        out = parallel.compute_sheets(project, jobs, only, existing, force_smart, cancel, progress)
        if events is not None:
            for tdef, sheet in jobs:
                events.append(("toolpath_computed", (project, tdef, sheet, out[(tdef.id, sheet.id)])))
        return out
    n_done = 0
    for tdef in project.toolpaths:
        for sheet in sheets_for(project, tdef):
            k = (tdef.id, sheet.id)
            if only is None or tdef.id in only:
                if cancel is not None and cancel():
                    raise ComputeCancelled()
                if progress is not None:
                    progress(n_done, len(jobs), _shown_name(project, tdef, sheet))
                n_done += 1
                out[k] = compute_toolpath(project, tdef, sheet, registry, previous=done.get(sheet.id, []),
                                          force_smart=bool(force_smart) and tdef.id in force_smart, events=events)
                r = out[k]
            else:
                r = (existing or {}).get(k)
            if r is not None and tdef.enabled:
                done.setdefault(sheet.id, []).extend(r.toolpaths)
    return out


def _shown_name(project: Project, tdef: ToolpathDef, sheet: Sheet) -> str:
    """The name of a toolpath as it is shown: its {variables} with their values."""
    from ..post.naming import toolpath_name
    return toolpath_name(project, tdef, sheet)


def sheet_toolpaths(project: Project, results: dict[tuple[str, str], ComputeResult], sheet: Sheet,
                    enabled_only: bool = True) -> list[Toolpath]:
    """Toolpaths of one sheet in machining order."""
    out: list[Toolpath] = []
    for tdef in project.toolpaths:
        if enabled_only and not tdef.enabled:
            continue
        r = results.get((tdef.id, sheet.id))
        if r:
            out += r.toolpaths
    return out
