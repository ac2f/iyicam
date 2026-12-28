"""A depth of 0 cuts nothing, whatever the toolpath; a toolpath that has no depth kept in it is shown with the one it is cut with."""
import pytest

from conftest import add_tp, end_mill, make_project
from iyicam.builtins import ensure_registered
from iyicam.cam.job import compute_all
from iyicam.core import shapes
from iyicam.core.document import Selection, ToolpathDef, VectorObject
from iyicam.core.registry import REGISTRY
from iyicam.core.tooling import Tool

ensure_registered(REGISTRY)


@pytest.mark.parametrize("start", [0.0, 2.0])
@pytest.mark.parametrize("op", ["profile", "pocket", "drill", "engrave", "fluting"])
def test_nothing_is_cut_at_no_depth_and_it_is_said(op, start):
    p, s, objs = make_project([shapes.rectangle(10, 10, 100, 60), shapes.line((10, 100), (150, 100)), shapes.circle((200, 50), 2.5)])
    tool = Tool("d", "drill", 5.0) if op == "drill" else end_mill(6)
    t = add_tp(p, op, tool, {"cut_depth": 0.0, "through": False, "start_depth": start}, objs)
    r = compute_all(p, REGISTRY)[(t.id, s.id)]
    assert not r.error and not r.toolpaths
    assert sum("deeper than the start depth" in w or "cut depth is 0" in w for w in r.warnings) == 1, r.warnings


def test_a_toolpath_without_a_depth_is_shown_with_the_one_it_is_cut_with(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from gui_robot import rwin_gen
    from iyicam.gui.dialogs import ToolpathDialog
    gen = rwin_gen(tmp_path, monkeypatch)
    win, _ = next(gen)
    c = win.ctrl
    v = VectorObject([shapes.rectangle(10, 10, 100, 60)], c.layer_id)
    c.add_vectors([v], "x")
    for op in ("pocket", "profile", "drill", "fluting"):
        want = next(q.default for q in REGISTRY.operations[op].params() if q.name == "cut_depth")
        t = ToolpathDef("old", op, end_mill(6), {}, Selection("vectors", [v.id]))
        assert ToolpathDialog(c, op, t, win).form.values()["cut_depth"] == want, op
    dlg = ToolpathDialog(c, "fluting", None, win)
    dlg.form.set_values({"start_depth": 2.0})
    assert dlg.no_depth()                                        # (as deep as it starts: nothing would be cut)
    next(gen, None)


def test_the_page_knows_the_values_a_toolpath_without_them_is_cut_with():
    from iyicam.service import ops
    for o in ops.op_schema({})["operations"]:
        raw = {q.name: q.default for q in REGISTRY.operations[o["id"]].params()}
        for q in o["params"]:
            if q["name"] in ("cut_depth", "overcut", "through"):
                assert o["stored_defaults"][q["name"]] == raw[q["name"]]
