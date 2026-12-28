"""What changes on a calculated toolpath without calculating it again (cam/retune.py): its safe Z (its own or the
project's), feed and plunge rates, spindle, tool number; the values window of Save G-code; a new thickness for the sheets
of the same material; start points of letters cut out from Vectors > Start Points, checked as smart ones are."""
import math

import pytest

from conftest import add_tp, end_mill, make_project
from iyicam.builtins import ensure_registered
from iyicam.cam import job
from iyicam.cam.moves import ArcMove, DrillCycle, Feed, Rapid
from iyicam.core import shapes
from iyicam.core.geom import Contour
from iyicam.core.registry import REGISTRY

ensure_registered(REGISTRY)

CASES = [
    ("profile", {"through": True}),
    ("profile", {"through": True, "ramp": "linear", "lead": "arc", "finish_pass": 0.5, "tabs": True}),
    ("profile", {"through": True, "ramp": "helix", "side": "inside"}),
    ("pocket", {"cut_depth": 6.0}),
    ("drill", {"cut_depth": 8.0, "peck": 2.0}),
]


def moves_of(c, t):
    out = []
    for r in c.results_for(t):
        for tp in r.toolpaths:
            for m in tp.moves:
                if isinstance(m, (Rapid, Feed, ArcMove, DrillCycle)):
                    out.append((type(m).__name__,) + tuple(round(float(getattr(m, k)), 6) if not isinstance(getattr(m, k), bool)
                                                           else getattr(m, k) for k in m.__slots__))
    return out


@pytest.fixture
def win(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from gui_robot import rwin_gen
    gen = rwin_gen(tmp_path, monkeypatch)
    w, _ = next(gen)
    w.ctrl.settings.auto_recalculate = False
    yield w
    gen.close()


def job_in(c, op, params, extra=()):
    p, s, objs = make_project([shapes.rectangle(20, 20, 120, 80), shapes.circle((260, 80), 40)] + list(extra), size=(600, 400))
    t = add_tp(p, op, end_mill(6), dict(params), objs)
    c._replace(p)
    c.set_sheet(p.sheets[0].id)
    c.recalculate()
    return c.project.toolpath(t.id)


@pytest.mark.parametrize("op,params", CASES, ids=[f"{o}-{i}" for i, (o, _) in enumerate(CASES)])
def test_the_moves_take_the_new_heights_and_feeds_as_a_calculation_would(win, op, params):
    c = win.ctrl
    t = job_in(c, op, params)
    assert moves_of(c, t) and not c.stale
    assert c.retune_toolpath(t.id, {"safe_z": 27.5, "feed_rate": 4321.0, "plunge_rate": 777.0, "spindle_speed": 12000,
                                    "number": 7})
    assert not c.stale and c.project.toolpath(t.id).tool.number == 7
    retuned = moves_of(c, t)
    c.recalculate({t.id})
    assert retuned == moves_of(c, t)
    assert all(tp.safe_z == 27.5 and tp.tool.spindle_speed == 12000 for r in c.results_for(t) for tp in r.toolpaths)


def test_a_lower_safe_z_and_back_to_the_projects(win):
    c = win.ctrl
    t = job_in(c, "profile", {"through": True})
    c.project.material.clearance = 2.0
    c.recalculate()
    assert c.retune_toolpath(t.id, {"safe_z": 3.0})
    low = moves_of(c, t)
    assert max(m[3] for m in low if m[0] == "Rapid") == pytest.approx(3.0)
    c.recalculate({t.id})
    assert low == moves_of(c, t)
    assert c.retune_toolpath(t.id, {"safe_z": None})                     # (the project's again)
    assert max(m[3] for m in moves_of(c, t) if m[0] == "Rapid") == pytest.approx(c.project.material.safe_z)
    with pytest.raises(ValueError):
        c.retune_toolpath(t.id, {"safe_z": 1.0})                         # (below the clearance)


def test_what_changes_the_path_is_calculated_again_and_an_old_toolpath_stays_old(win):
    c = win.ctrl
    t = job_in(c, "profile", {"through": True})
    import copy
    e = copy.deepcopy(t)
    e.tool.diameter = 8.0
    e.tool.feed_rate = 5000.0
    calls = []
    orig = c.recalculate
    c.recalculate = lambda ids=None, *a, **k: (calls.append(ids), orig(ids, *a, **k))[1]
    c.apply_toolpath_edit(e)                                            # (a bigger tool: the path changes)
    assert calls == [{t.id}]
    e = copy.deepcopy(c.project.toolpath(t.id))
    e.safe_z, e.tool.feed_rate = 33.0, 2500.0
    c.apply_toolpath_edit(e)                                            # (heights and feeds only: no calculation)
    assert calls == [{t.id}] and not c.stale
    assert {m[3] for m in moves_of(c, t) if m[0] == "Rapid"} >= {33.0}
    c.sheet.vectors[0].contours = [shapes.rectangle(20, 20, 150, 80)]   # (the vectors changed: the toolpath is old)
    c.refresh_stale()
    assert not c.retune_toolpath(t.id, {"safe_z": 40.0}) and c.stale
    assert 40.0 not in {m[3] for m in moves_of(c, t) if m[0] == "Rapid"}


def test_material_setup_safe_z_goes_into_the_toolpaths_that_follow_it(win):
    from iyicam.gui.dialogs import MaterialDialog
    c = win.ctrl
    t = job_in(c, "profile", {"through": True})
    own = add_tp(c.project, "profile", end_mill(3), {"through": True}, c.sheet.vectors[:1])
    own.safe_z = 15.0
    c.recalculate()
    dlg = MaterialDialog(c, win)
    dlg.form.widgets["safe_z"].setValue(c.units.to_display(22.0))
    dlg.accept()
    assert not c.stale
    assert {m[3] for m in moves_of(c, t) if m[0] == "Rapid"} >= {22.0}
    assert 15.0 in {m[3] for m in moves_of(c, own) if m[0] == "Rapid"} and 22.0 not in {m[3] for m in moves_of(c, own) if m[0] == "Rapid"}


def test_the_values_window_of_save_gcode(win):
    from iyicam.gui.dialogs import ExportDialog, ToolpathValuesDialog
    c = win.ctrl
    t = job_in(c, "profile", {"through": True, "lead": "arc"})
    dlg = ExportDialog(c, win)
    v = ToolpathValuesDialog(c, t.id, dlg)
    shown = {}
    for i in range(v.table.topLevelItemCount()):
        head = v.table.topLevelItem(i)
        shown[head.text(0)] = [head.child(k).text(0) for k in range(head.childCount())]
    assert "Tool" in shown and "Diameter" in shown["Tool"] and any(k.startswith("Settings") for k in shown)
    v.form.widgets["own_safe"].setChecked(True)
    v.form.widgets["safe_z"].setValue(c.units.to_display(31.0))
    v.form.widgets["feed_rate"].setValue(c.units.feed_to_display(3600.0))
    v.accept()
    assert v.moved and not c.stale
    assert {m[3] for m in moves_of(c, t) if m[0] == "Rapid"} >= {31.0}
    assert c.project.toolpath(t.id).tool.feed_rate == pytest.approx(3600.0)
    dlg.close()


def test_a_new_thickness_reaches_the_sheets_of_the_same_material_and_a_depth_of_the_old_one():
    from iyicam.core.document import Sheet
    p, s, objs = make_project([shapes.rectangle(20, 20, 100, 60)], thickness=18.0)
    s2, s3 = Sheet("B", 600, 400), Sheet("C", 600, 400, thickness=5.0)
    p.sheets += [s2, s3]
    full = add_tp(p, "profile", end_mill(6), {"through": False, "cut_depth": 18.0}, objs)
    other = add_tp(p, "pocket", end_mill(6), {"cut_depth": 4.0}, objs)
    changed, followed = job.set_thickness(p, s, 12.0)
    assert [p.sheet_thickness(x) for x in p.sheets] == [12.0, 12.0, 5.0] and p.material.thickness == 12.0
    assert followed == [full] and full.params["cut_depth"] == 12.0 and other.params["cut_depth"] == 4.0
    job.set_thickness(p, s, 10.0, "this")
    assert [p.sheet_thickness(x) for x in p.sheets] == [10.0, 12.0, 5.0]
    job.set_thickness(p, s3, 6.0, "all")
    assert [p.sheet_thickness(x) for x in p.sheets] == [6.0, 6.0, 6.0]


def test_the_thickness_of_a_side_leaves_the_sheets_of_the_rest_of_the_project():
    from iyicam.core.document import Sheet
    from iyicam.core.scope import isolate
    p, s, _objs = make_project([shapes.rectangle(20, 20, 100, 60)], thickness=18.0)
    s.thickness = None
    p.sheets.append(Sheet("B", 600, 400))
    isolate(p, [s.id])
    job.set_thickness(p, s, 12.0)
    assert [p.sheet_thickness(x) for x in p.sheets] == [12.0, 18.0]


def test_a_thickness_given_in_the_properties_of_a_sheet_takes_the_depth_along(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from gui_robot import rwin_gen

    from iyicam.core.document import VectorObject
    from iyicam.gui.dialogs import SheetDialog
    for win, _robot in rwin_gen(tmp_path / "h", monkeypatch):
        c = win.ctrl
        old = c.project.sheet_thickness(c.sheet)
        v = VectorObject([shapes.rectangle(20, 20, 100, 60)], c.layer_id)
        c.sheet.vectors.append(v)
        full = add_tp(c.project, "profile", end_mill(6), {"through": False, "cut_depth": old}, [v])
        part = add_tp(c.project, "pocket", end_mill(6), {"cut_depth": old / 2}, [v])
        dlg = SheetDialog(c, c.sheet, win)
        dlg.form.widgets["thickness"].setValue(old / 3)
        dlg.accept()
        assert c.project.sheet_thickness(c.sheet) == pytest.approx(old / 3)
        t, q = (c.project.toolpath(x.id) for x in (full, part))
        assert t.params["cut_depth"] == pytest.approx(old / 3) and q.params["cut_depth"] == old / 2


def letters():
    """U shapes in a row, close together, as letters cut out of a panel."""
    def u(x):
        return Contour.polyline([(x, 0), (x + 60, 0), (x + 60, 90), (x + 42, 90), (x + 42, 20), (x + 18, 20), (x + 18, 90),
                                 (x, 90)], closed=True)
    return [u(20 + 75 * i) for i in range(6)]


def test_vectors_start_points_before_the_part_that_goes_in_are_those_of_the_toolpath_and_checked():
    from iyicam.cam import profile as P
    from iyicam.core.document import project_from_dict
    from iyicam.service import ops_draw
    p, s, objs = make_project(letters(), size=(600, 300))
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    r = ops_draw.op_start_points({"project": p.to_dict(), "sheet": s.id, "selection": [o.id for o in objs],
                                  "action": "inward"})
    assert r["moved"] == len(objs) and r["changed"]
    q = project_from_dict(r["project"])
    sh = q.sheets[0]
    assert all(o.locked_starts == [0] for o in sh.vectors)               # (kept: smart start points leave them)
    # the toolpath cut from those starts (kept as they are): no start close to a cut made before it or to a corner
    seen = {}
    orig = P.choose_start

    def spy(*a, **k):
        ch = orig(*a, **k)
        seen[len(seen)] = ch
        return ch
    P.choose_start = spy
    try:
        res = job.compute_toolpath(q, q.toolpath(t.id), sh)
    finally:
        P.choose_start = orig
    assert seen and all(ch.ok for ch in seen.values())
    assert not any("machined areas" in w for w in res.warnings)
    # (as set by the corner of the menu instead, the starts are on a corner: what it said before)
    from iyicam.core import startplace
    p2, s2, objs2 = make_project(letters(), size=(600, 300))
    add_tp(p2, "profile", end_mill(6), {"through": True}, objs2)
    startplace.starts_at_place(startplace.cut_keys(objs2), "sw")
    res2 = job.compute_toolpath(p2, p2.toolpaths[0], s2)
    assert any("close to machined areas or a corner" in w for w in res2.warnings)


def test_a_feed_that_was_changed_and_undone_is_not_in_the_next_calculation(win):
    """(the moves the calculation keeps to use again were changed in place: calculated again, the toolpath still had the other
    feed and safe Z, though its tool and the window said the right ones)"""
    c = win.ctrl
    t = job_in(c, "profile", {"through": True})
    was = moves_of(c, t)
    assert c.retune_toolpath(t.id, {"feed_rate": 1234.0, "safe_z": 31.0}) and moves_of(c, t) != was
    c.undo()
    assert t.id in c.stale_ids
    c.recalculate({t.id})
    t = c.project.toolpath(t.id)
    assert not c.stale and moves_of(c, t) == was


def test_a_changed_feed_stays_in_its_own_toolpath(win):
    c = win.ctrl
    a = job_in(c, "profile", {"through": True})
    b = add_tp(c.project, "profile", end_mill(6), {"through": True}, c.sheet.vectors)
    c.recalculate()
    was = moves_of(c, b)
    assert was == moves_of(c, a)
    assert c.retune_toolpath(a.id, {"feed_rate": 1234.0, "safe_z": 31.0})
    assert moves_of(c, b) == was != moves_of(c, a) and not c.stale


def test_a_deleted_toolpath_comes_back_calculated_or_waits_to_be(win):
    """(undo gave it back without its moves, shown as calculated: it was missing from the G-code)"""
    c = win.ctrl
    t = job_in(c, "profile", {"through": True})
    was = moves_of(c, t)
    c.remove_toolpaths({t.id})
    assert not c.results
    c.undo()
    assert not c.stale and moves_of(c, c.project.toolpath(t.id)) == was
    c.redo()
    c.undo()                                     # (gone and back once more: with its moves, or said to be old)
    assert c.stale or moves_of(c, c.project.toolpath(t.id)) == was
    c.results = {}
    assert t.id in c.refresh_stale()
