"""The toolpaths of several sheets at once, one sheet per helper process.

A toolpath sees what the toolpaths before it cut on its own sheet, never on another one: the sheets are independent.
Each helper calculates the toolpaths of one sheet one after the other, exactly as ``compute_all`` does, so the results
are the same; only the sheets are done side by side. It is worth it only when there is enough to calculate on at
least two sheets (a helper takes a moment to start the first time; the helpers stay for the next calculation).

It is not used for toolpaths of plugins (a helper has only the built-in toolpaths), nor when a plugin listens to the
toolpaths as they are calculated (``toolpath_computed``: it runs in this process, with its own objects), nor in a
helper process itself. ``IYICAM_SERIAL_TOOLPATHS=1`` turns it off.
"""
from __future__ import annotations

import concurrent.futures as cf
import os
import pickle
import threading

MIN_SEGMENTS = 400          # (a sheet with less than this to cut is quick: not worth a helper)
_lock = threading.Lock()
_pool: cf.ProcessPoolExecutor | None = None
_size = 0


def _follow_parent() -> None:
    """A helper ends when the program that started it is gone (closed by force, crashed): left behind it waited for
    work for ever."""
    import multiprocessing as mp
    parent = mp.parent_process()
    if parent is None:
        return

    def watch():
        parent.join()
        os._exit(0)
    threading.Thread(target=watch, name="iyicam-parent-watch", daemon=True).start()


def _workers() -> int:
    return max(1, min(8, (os.cpu_count() or 2) - 1))


def _get_pool() -> cf.ProcessPoolExecutor:
    global _pool, _size
    with _lock:
        if _pool is None:
            import multiprocessing as mp
            _size = _workers()
            _pool = cf.ProcessPoolExecutor(max_workers=_size, mp_context=mp.get_context("spawn"),
                                           initializer=_follow_parent)
        return _pool


def shutdown(kill: bool = False) -> None:
    """End the helpers (``kill``: at once, also in the middle of a toolpath: a cancelled calculation)."""
    global _pool
    with _lock:
        pool, _pool = _pool, None
    if pool is None:
        return
    if kill:
        for p in list(getattr(pool, "_processes", {}).values()):
            try:
                p.terminate()
            except Exception:  # noqa: BLE001
                pass
    pool.shutdown(wait=False, cancel_futures=True)


def _segments(project, tdef, sheet) -> int:
    return sum(len(c.segs) for v in project.vectors_for(tdef, sheet) for c in v.contours)


def plan(project, registry, jobs, events) -> dict | None:
    """``{sheet id: segments to cut}`` when the jobs ``[(toolpath, sheet)]`` are worth doing side by side, else None."""
    from ..core import processes
    if os.environ.get("IYICAM_SERIAL_TOOLPATHS") or not processes.available():   # (a browser: no processes)
        return None
    import multiprocessing as mp
    if mp.current_process().name != "MainProcess":
        return None
    if registry.hooks.get("toolpath_computed"):
        return None
    from ..core.registry import REGISTRY
    from ..builtins import ensure_registered
    ensure_registered()
    for tdef, _ in jobs:
        cls = registry.operations.get(tdef.op)
        if cls is None or REGISTRY.operations.get(tdef.op) is not cls or not cls.__module__.startswith("iyicam."):
            return None
    work: dict[str, int] = {}
    for tdef, sheet in jobs:
        work[sheet.id] = work.get(sheet.id, 0) + _segments(project, tdef, sheet)
    if sum(1 for n in work.values() if n >= MIN_SEGMENTS) < 2:
        return None
    return work


def _sheet(blob: bytes) -> bytes:
    """In a helper: the toolpaths of one sheet, in order (``compute_all``'s loop for that sheet)."""
    from ..builtins import ensure_registered
    from ..core.registry import REGISTRY
    from .job import compute_toolpath
    ensure_registered()
    project, sheet_id, steps = pickle.loads(blob)
    sheet = next(s for s in project.sheets if s.id == sheet_id)
    by_id = {t.id: t for t in project.toolpaths}
    done, out = [], {}
    for tid, compute, force, existing in steps:
        tdef = by_id[tid]
        if compute:
            r = compute_toolpath(project, tdef, sheet, REGISTRY, previous=done, force_smart=force, events=[])
            out[tid] = r
        else:
            r = existing
        if r is not None and tdef.enabled:
            done = done + list(r.toolpaths)
    return pickle.dumps(out, protocol=pickle.HIGHEST_PROTOCOL)


def compute_sheets(project, jobs, only, existing, force_smart, cancel, progress) -> dict:
    """``{(toolpath id, sheet id): result}`` of the jobs, the sheets side by side (see the module)."""
    from .job import ComputeCancelled, sheets_for
    existing = existing or {}
    sheets = []
    for _, s in jobs:
        if s not in sheets:
            sheets.append(s)
    # (each sheet with the toolpaths in the order compute_all goes through them: those not calculated again bring
    # their results, for what the next ones see)
    blobs = {}
    for s in sheets:
        steps = []
        for tdef in project.toolpaths:
            if not any(x.id == s.id for x in sheets_for(project, tdef)):
                continue
            compute = only is None or tdef.id in only
            steps.append((tdef.id, compute, bool(force_smart) and tdef.id in force_smart,
                          None if compute else existing.get((tdef.id, s.id))))
        blobs[s.id] = pickle.dumps((project, s.id, steps), protocol=pickle.HIGHEST_PROTOCOL)
    pool = _get_pool()
    # the biggest sheets first: the helpers end at about the same time
    futs = {pool.submit(_sheet, blobs[s.id]): s for s in sorted(sheets, key=lambda s: -_work_of(project, jobs, s))}
    per_sheet = {s.id: sum(1 for _, x in jobs if x.id == s.id) for s in sheets}
    got: dict[str, dict] = {}
    n_done = 0
    pending = set(futs)
    try:
        while pending:
            if cancel is not None and cancel():
                raise ComputeCancelled()
            finished, pending = cf.wait(pending, timeout=0.1, return_when=cf.FIRST_COMPLETED)
            for f in finished:
                s = futs[f]
                got[s.id] = pickle.loads(f.result())
                n_done += per_sheet[s.id]
                if progress is not None:
                    progress(n_done, len(jobs), s.name)
    except BaseException:
        shutdown(kill=True)                # (a cancelled or failed calculation: the helpers stop where they are)
        raise
    out = {}
    tdefs = {t.id: t for t in project.toolpaths}
    for tdef, s in jobs:                   # (in the order compute_all makes them)
        r = got[s.id][tdef.id]
        main = tdefs[tdef.id]
        for tp in r.toolpaths:             # (the toolpath's own tool, not the helper's copy of it)
            if tp.tool == main.tool:
                tp.tool = main.tool
        out[(tdef.id, s.id)] = r
    return out


def _work_of(project, jobs, sheet) -> int:
    return sum(_segments(project, t, s) for t, s in jobs if s.id == sheet.id)
