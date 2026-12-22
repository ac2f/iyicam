"""Isolation kept strictly: nothing of another side of the project, and nothing of another sheet, shows on a sheet: not
the layers (the package window, the vector's properties), not the toolpaths of the cut order, not a toolpath calculated
where it does not belong."""
import pytest

from conftest import end_mill
from iyicam.cam import tp_packages as P
from iyicam.cam.job import sheets_for
from iyicam.core import scope
from iyicam.core.document import Selection
from iyicam.core.registry import REGISTRY
from test_isolation import project


def isolated():
    p, (a, b, c), (t_all, t_bc), (vb, vc), cut = project()
    scope.isolate(p, [b.id])
    return p, (a, b, c), (t_all, t_bc), (vb, vc), cut


def test_a_toolpath_of_the_rest_is_never_calculated_on_an_isolated_sheet():
    p, (a, b, c), (t_all, t_bc), (vb, vc), cut = isolated()
    t_all.sheet_ids = [a.id, b.id]                       # (kept to sheets, one of which is isolated now)
    assert [s.name for s in sheets_for(p, t_all)] == ["A"]
    t_bc.sheet_ids = [a.id]
    t_bc.selection.vector_ids = [vb.id]                  # (its vectors went to the isolated sheet)
    assert sheets_for(p, t_bc) == []


def test_the_cut_order_lists_the_toolpaths_of_the_sheet_open_only():
    p, (a, b, c), (t_all, t_bc), (vb, vc), cut = project()
    names = lambda s: [t.name for t in scope.toolpaths_on_sheet(p, s)]
    assert names(a) == ["every sheet"]                   # ("B and C" cuts nothing on A)
    assert names(b) == ["every sheet", "B and C"]
    scope.isolate(p, [b.id])
    assert [t.sheet_group for t in scope.toolpaths_on_sheet(p, b)] == ["B", "B"]
    assert all(t.sheet_group == "" for t in scope.toolpaths_on_sheet(p, c))


def test_the_engine_cut_order_keeps_to_its_sheet():
    from iyicam.service import ops
    p, (a, b, c), (t_all, t_bc), (vb, vc), cut = isolated()
    d = p.to_dict()
    on_a = {t["id"] for t in ops.op_cut_order({"project": d, "sheet": a.id})["toolpaths"]}
    on_b = {t["id"] for t in ops.op_cut_order({"project": d, "sheet": b.id})["toolpaths"]}
    assert on_a == {t_all.id} and on_b and not on_b & {t_all.id, t_bc.id}


def test_a_package_on_layers_takes_the_layer_of_its_own_side():
    p, (a, b, c), (t_all, t_bc), (vb, vc), cut = isolated()
    mine = p.layer(vb.layer_id)                          # (the group's copy of "Cut")
    assert mine.id != cut.id and mine.name == cut.name
    pkg = P.check({"name": "k", "tool": end_mill(4).to_dict(), "make_group": False, "this_sheet": False,
                   "items": [{"name": "kesim", "op": "profile", "params": {"through": True}, "layers": ["Cut"]}]})
    on_b, _ = P.build(pkg, p, b, Selection("layers", [], [cut.id]), REGISTRY)
    on_c, _ = P.build(pkg, p, c, Selection("layers", [], [cut.id]), REGISTRY)
    assert on_b[0].selection.layer_ids == [mine.id] and on_c[0].selection.layer_ids == [cut.id]


def test_the_windows_offer_the_layers_of_the_sheet_open(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from gui_robot import rwin_gen
    from iyicam.gui.packages import PackageApplyDialog
    gen = rwin_gen(tmp_path, monkeypatch)
    win, _ = next(gen)
    try:
        c = win.ctrl
        p, (a, b, cc), _t, (vb, vc), cut = project()
        c._replace(p)
        c.set_sheet(a.id)
        c.isolate([b.id])
        pkg = P.check({"name": "k", "tool": end_mill(4).to_dict(), "items": [{"name": "kesim", "op": "profile",
                                                                              "params": {"through": True}}]})
        for sheet, side in ((a, ""), (b, "B")):
            c.set_sheet(sheet.id)
            dlg = PackageApplyDialog(c, pkg, [], win)
            ids = [dlg.layer_list.item(i).data(0x0100) for i in range(dlg.layer_list.count())]
            combo = dlg.layer_boxes[0][0]
            ids += [combo.itemData(i) for i in range(1, combo.count())]
            dlg.close()
            assert ids and all(p.layer(i).applies(sheet) for i in ids), side
        from iyicam.gui.cutorder_panel import sequenced_toolpaths
        c.set_sheet(b.id)
        assert sequenced_toolpaths(c) and all(t.sheet_group == "B" for t in sequenced_toolpaths(c))
    finally:
        gen.close()


def test_save_gcode_tells_the_toolpath_groups_apart(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from gui_robot import rwin_gen
    from iyicam.gui.dialogs import ExportDialog
    gen = rwin_gen(tmp_path, monkeypatch)
    win, _ = next(gen)
    try:
        c = win.ctrl
        p, (a, b, cc), (t_all, t_bc), _v, _cut = project()
        t_all.group, t_bc.group = "Panel", "Harf"
        c._replace(p)
        dlg = ExportDialog(c, win)
        rows = [dlg.list.item(i) for i in range(dlg.list.count())]
        dlg.close()
        assert rows[0].text().startswith("▌Panel ▸ ") and rows[1].text().startswith("▌Harf ▸ ")
        assert rows[0].background().color() != rows[1].background().color()
    finally:
        gen.close()
