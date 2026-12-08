"""The toolpaths of several sheets side by side (cam.parallel): the same results as one after the other."""
from conftest import add_tp, end_mill, make_project
from iyicam.cam import job, parallel
from iyicam.core import shapes
from iyicam.core.document import VectorObject


def _project():
    p, a, objs = make_project([shapes.circle((30 + 40 * i, 40), 15) for i in range(6)])
    b = p.add_sheet("B", 600, 400)
    for i in range(5):
        b.vectors.append(VectorObject([shapes.rectangle(20 + 60 * i, 100, 40, 30)], p.layers[0].id))
    t1 = add_tp(p, "profile", end_mill(6), {"through": True, "side": "outside"}, [])
    t1.selection.mode, t1.selection.layer_ids = "layers", [p.layers[0].id]
    t2 = add_tp(p, "pocket", end_mill(3), {"depth": 2.0}, [])
    t2.selection.mode, t2.selection.layer_ids = "layers", [p.layers[0].id]
    return p


def _moves(res):
    return {k: [[repr(m) for m in tp.moves] for tp in r.toolpaths] for k, r in res.items()}


def test_side_by_side_gives_the_same_toolpaths(monkeypatch):
    p = _project()
    monkeypatch.setenv("IYICAM_SERIAL_TOOLPATHS", "1")
    serial = job.compute_all(p)
    monkeypatch.delenv("IYICAM_SERIAL_TOOLPATHS")
    monkeypatch.setattr(parallel, "MIN_SEGMENTS", 1)
    jobs = [(t, s) for t in p.toolpaths for s in job.sheets_for(p, t)]
    assert parallel.plan(p, job.REGISTRY, jobs, None) is not None
    progress = []
    side = job.compute_all(p, progress=lambda done, total, name: progress.append((done, total)))
    assert list(side) == list(serial)                               # (in the same order)
    assert _moves(side) == _moves(serial) and any(_moves(side).values())
    assert progress[0] == (0, len(jobs)) and progress[-1] == (len(jobs), len(jobs))
    for (tid, _), r in side.items():                                # (the toolpath's own tool)
        assert all(tp.tool is p.toolpath(tid).tool for tp in r.toolpaths)
    # only one toolpath again: the other one's results are what it sees
    again = job.compute_all(p, only={p.toolpaths[1].id}, existing=serial)
    assert _moves(again) == {k: v for k, v in _moves(serial).items() if k[0] == p.toolpaths[1].id}


def test_not_side_by_side_for_little_work_or_a_plugin_listening():
    p = _project()
    jobs = [(t, s) for t in p.toolpaths for s in job.sheets_for(p, t)]
    assert parallel.plan(p, job.REGISTRY, jobs, None) is None       # (a few vectors: quicker in this process)
    from iyicam.core.registry import Registry
    reg = Registry()
    reg.operations.update(job.REGISTRY.operations)
    reg.hooks["toolpath_computed"] = [("plugin", lambda *a: None)]
    old = parallel.MIN_SEGMENTS
    try:
        parallel.MIN_SEGMENTS = 1
        assert parallel.plan(p, reg, jobs, None) is None
    finally:
        parallel.MIN_SEGMENTS = old


def test_one_after_the_other_where_there_are_no_processes(monkeypatch):
    """In a browser (Pyodide) a pool cannot start (no ``_multiprocessing``): several sheets are calculated in turn."""
    import sys
    from iyicam.core import processes
    from iyicam.nesting import nest
    p = _project()
    serial = job.compute_all(p)
    monkeypatch.setattr(parallel, "MIN_SEGMENTS", 1)
    monkeypatch.setitem(sys.modules, "_multiprocessing", None)       # (``import _multiprocessing`` fails, as there)
    assert not processes.available() and nest.nest_processes() == 0
    monkeypatch.setattr(parallel, "_get_pool", lambda: (_ for _ in ()).throw(AssertionError("a pool was started")))
    jobs = [(t, s) for t in p.toolpaths for s in job.sheets_for(p, t)]
    assert parallel.plan(p, job.REGISTRY, jobs, None) is None
    assert _moves(job.compute_all(p)) == _moves(serial)
    monkeypatch.setattr(sys, "platform", "emscripten")
    monkeypatch.delitem(sys.modules, "_multiprocessing")
    assert not processes.available()
