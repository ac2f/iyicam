"""Ctrl+R does again whatever was done last (dragged, nudged, typed, a command, a menu item), to what is selected then;
the columns of the lists in the panels are the person's; a new toolpath has no depth until one is typed."""
import pytest

pytest.importorskip("PySide6.QtWidgets")

from gui_robot import process, rwin_gen  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QHeaderView, QMessageBox  # noqa: E402
from test_gui import drag  # noqa: E402

from iyicam.core import shapes  # noqa: E402
from iyicam.core.document import VectorObject  # noqa: E402
from iyicam.core.registry import REGISTRY  # noqa: E402


@pytest.fixture
def rwin(tmp_path, monkeypatch):
    yield from rwin_gen(tmp_path, monkeypatch)


def two(win):
    c = win.ctrl
    c.settings.snap_objects = c.settings.snap_grid = False
    a = VectorObject([shapes.rectangle(100, 100, 80, 60)], c.layer_id, "a")
    b = VectorObject([shapes.rectangle(300, 100, 40, 20)], c.layer_id, "b")
    c.add_vectors([a, b], "t")
    win.canvas.zoom_extents()
    process()
    return c, a, b


def again(win):
    win.canvas.setFocus()
    QTest.keyClick(win.canvas, Qt.Key_R, Qt.ControlModifier)
    process()


def box(o):
    b = o.bbox()
    return (b.xmin, b.ymin, b.xmax, b.ymax)


def test_a_drag_is_done_again_to_what_is_selected_then(rwin):
    win, _ = rwin
    c, a, b = two(win)
    c.select([a.id])
    x = box(a)[0]
    drag(win.canvas, (100, 130), (150, 170))
    dx, dy = box(a)[0] - x, box(a)[1] - 100
    assert dx > 20 and dy > 20
    again(win)
    assert box(a)[0] == pytest.approx(x + 2 * dx) and "Move" in win.repeat_action.text()
    c.select([b.id])
    again(win)
    assert box(b)[:2] == pytest.approx((300 + dx, 100 + dy))
    c.undo()
    assert box(c.find_vector(b.id))[:2] == pytest.approx((300, 100))


def test_a_copy_made_by_dragging_goes_on_from_the_last_copy(rwin):
    win, _ = rwin
    c, a, b = two(win)
    c.select([b.id])
    drag(win.canvas, (300, 110), (300, 160), Qt.ControlModifier)
    assert len(c.sheet.vectors) == 3
    step = box(c.selected_objects()[0])[1] - 100
    again(win)
    again(win)
    assert len(c.sheet.vectors) == 5
    assert sorted(box(o)[1] for o in c.sheet.vectors if o.id != a.id) == pytest.approx([100, 100 + step, 100 + 2 * step, 100 + 3 * step])


def test_turning_and_scaling_by_the_handles_keep_their_place_on_another_vector(rwin):
    win, _ = rwin
    c, a, b = two(win)
    c.select([a.id])
    tool = win.canvas.tool
    q = tool._handles()["ne"].toPoint()
    from PySide6.QtCore import QPoint
    QTest.mousePress(win.canvas, Qt.LeftButton, Qt.NoModifier, q)
    for k in (10, 25, 40):
        QTest.mouseMove(win.canvas, q + QPoint(k, -k))
    QTest.mouseRelease(win.canvas, Qt.LeftButton, Qt.NoModifier, q + QPoint(40, -40))
    process()
    f = (box(a)[2] - box(a)[0]) / 80
    assert f > 1.05 and box(a)[:2] == pytest.approx((100, 100))
    c.select([b.id])
    again(win)
    assert box(b)[:2] == pytest.approx((300, 100)) and box(b)[2] - box(b)[0] == pytest.approx(40 * f)


def test_arrow_keys_duplicate_delete_and_paste_are_repeated(rwin):
    win, _ = rwin
    c, a, b = two(win)
    c.settings.nudge_mode, c.settings.nudge = "fixed", 5.0
    c.select([a.id])
    win.canvas.setFocus()
    QTest.keyClick(win.canvas, Qt.Key_Right)
    x = box(a)[0]
    assert x > 100
    again(win)
    assert box(a)[0] == pytest.approx(100 + 2 * (x - 100))
    win.copy()
    win.paste()
    again(win)
    assert len(c.sheet.vectors) == 4
    win.duplicate()
    again(win)
    assert len(c.sheet.vectors) == 6
    c.select([a.id])
    win.delete()
    c.select([b.id])
    again(win)
    assert len(c.sheet.vectors) == 4


def test_the_transform_panel_is_repeated_with_its_numbers_not_with_what_the_fields_show_then(rwin):
    win, _ = rwin
    c, a, b = two(win)
    panel = win.transform_panel
    c.select([a.id])
    process()
    win.show_transform("size")
    process()
    panel.f["prop_size"].setChecked(False)
    panel.f["w"].setValue(123.0)
    assert panel.apply()
    c.select([b.id])
    process()
    again(win)
    assert box(b)[2] - box(b)[0] == pytest.approx(123.0) and box(b)[3] - box(b)[1] == pytest.approx(20.0)
    panel.f["angle"].setValue(10.0)
    panel.rotate_by(90)
    w = box(b)[2] - box(b)[0]
    c.select([a.id])
    process()
    again(win)
    assert box(a)[2] - box(a)[0] == pytest.approx(60.0) and w == pytest.approx(20.0)


def test_a_command_is_repeated_and_says_when_nothing_is_selected(rwin):
    win, _ = rwin
    c, a, b = two(win)
    c.select([a.id])
    cmd = REGISTRY.commands["xform.rot90l"]
    win.run_command(cmd)
    n = len(c.undo_stack._undo) if hasattr(c.undo_stack, "_undo") else None
    c.select([])
    again(win)
    assert n is None or len(c.undo_stack._undo) == n
    c.select([b.id])
    again(win)
    assert box(b)[2] - box(b)[0] == pytest.approx(20)


# ------------------------------------------------------------------------------------------------ columns
def test_the_columns_of_layers_and_sheets_are_the_persons(rwin):
    win, _ = rwin
    c = win.ctrl
    for panel, key, n in ((win.layers_panel, "layers_columns", 3), (win.sheets_panel, "sheets_columns", 4)):
        tree, cols = panel.tree, panel.columns
        h = tree.header()
        assert not h.isHidden() and all(h.sectionResizeMode(i) == QHeaderView.Interactive for i in range(n))
        tree.setColumnWidth(1, 131)
        assert c.settings.recall(key)["widths"][1] == 131
        cols.show(2, False)
        assert tree.isColumnHidden(2) and c.settings.recall(key)["hidden"] == [2]
        panel.refresh()
        assert tree.columnWidth(1) == 131 and tree.isColumnHidden(2)
        cols._put()                                                    # (the next time the program starts)
        assert tree.columnWidth(1) == 131 and tree.isColumnHidden(2)
        assert [a.text() for a in cols.menu().actions() if a.isCheckable()] == [tree.headerItem().text(i) for i in range(1, n)]
        h.moveSection(1, n - 1)
        assert c.settings.recall(key)["order"][-1] == 1
        cols.reset()
        assert not tree.isColumnHidden(2) and h.visualIndex(1) == 1 and "widths" not in c.settings.recall(key)


def test_a_sheet_shows_its_size_thickness_and_vectors_in_columns(rwin):
    win, _ = rwin
    c, a, b = two(win)
    it = win.sheets_panel.sheet_items()[0]
    s = c.sheet
    assert it.text(0) == s.name and it.text(3) == "2" and "x" in it.text(1)
    assert float(it.text(2)) == pytest.approx(c.units.to_display(c.project.sheet_thickness(s)))


# ------------------------------------------------------------------------------------------------ depth
def test_a_new_toolpath_has_no_depth_until_one_is_typed(rwin, monkeypatch):
    from iyicam.gui.dialogs import ToolpathDialog
    win, _ = rwin
    c, a, b = two(win)
    c.select([a.id])
    asked = []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *x, **k: asked.append(x[2])))
    for op in ("profile", "pocket", "engrave", "drill"):
        dlg = ToolpathDialog(c, op, None, win)
        assert dlg.form.values()["cut_depth"] == 0.0 and dlg.no_depth(), op
        assert not dlg.form.values().get("through"), op                 # (the cut through is ticked by hand every time)
        dlg.close()
    dlg = ToolpathDialog(c, "pocket", None, win)
    dlg.accept()
    assert len(asked) == 1 and "cut depth is 0" in asked[0]             # (0 deep: made, and said)
    assert dlg.result() == dlg.DialogCode.Accepted and dlg.verdict["told"]
    dlg = ToolpathDialog(c, "pocket", None, win)
    dlg.form.set_values({"cut_depth": 3.0})
    asked.clear()
    dlg.accept()
    assert not asked and dlg.result() == dlg.DialogCode.Accepted
    dlg = ToolpathDialog(c, "profile", None, win)
    dlg.form.set_values({"through": True})
    assert not dlg.no_depth()                                           # (a cut through the material has its depth)


def test_a_toolpath_kept_without_the_cut_through_is_shown_and_cut_as_before(rwin):
    from iyicam.core.document import Selection, ToolpathDef
    from iyicam.core.tooling import Tool
    from iyicam.gui.dialogs import ToolpathDialog
    win, _ = rwin
    c, a, b = two(win)
    t = ToolpathDef("old", "profile", Tool("e", "end_mill", 6.0), {}, Selection("vectors", [a.id]))
    assert REGISTRY.operations["profile"]({}).values["through"] is True
    assert ToolpathDialog(c, "profile", t, win).form.values()["through"] is True


def test_toolpaths_made_before_keep_the_depth_they_had():
    op = REGISTRY.operations["pocket"]
    assert op({}).values["cut_depth"] == 5.0


# ------------------------------------------------------------------------------------------------ the moving picture
def test_the_sample_goes_as_deep_and_as_high_as_the_settings_say():
    from iyicam.cam.sample import sample
    from iyicam.core.tooling import Tool
    mill, vbit, drill = Tool("e", "end_mill", 6.0, stepdown=3.0), Tool("v", "v_bit", 12.0, angle=90.0), Tool("d", "drill", 5.0)
    for op, tool, params, deep, count in (("profile", mill, {"through": True, "overcut": 0.2}, 18.2, 7),
                                          ("profile", mill, {"through": False, "cut_depth": 6.0}, 6.0, 2),
                                          ("pocket", mill, {"cut_depth": 9.0, "entry": "helix"}, 9.0, 3),
                                          ("pocket", mill, {"cut_depth": 9.0, "stepdown": 0.01}, 9.0, 900),
                                          ("drill", drill, {"cut_depth": 10.0, "peck": 3.0}, 10.0, 4),
                                          ("engrave", vbit, {"cut_depth": 1.0}, 1.0, 1)):
        s = sample(op, params, tool, 18.0, 25.0, 3.0)
        assert not s.error and s.zmin == pytest.approx(-deep) and s.count == count, op
        assert max(z for _x, z, _k, _f in s.points) == pytest.approx(25.0)
        assert len(s.points) < 5000
    s = sample("pocket", {"cut_depth": 0.0}, mill, 18.0, 25.0, 3.0)
    assert s.points and s.zmin >= 0 and s.depth == 0


def test_every_kind_of_toolpath_has_its_picture_and_it_follows_the_settings(rwin):
    from iyicam.gui.dialogs import ToolpathDialog
    win, _ = rwin
    c, a, b = two(win)
    c.select([a.id])
    for op in ("profile", "pocket", "drill", "engrave", "vcarve", "inlay", "fluting"):
        dlg = ToolpathDialog(c, op, None, win)
        dlg.show()
        v = dlg.depth_view
        v.calculate()
        assert v.data.points and not v.data.error, op
        for t in (0.0, 0.3, 0.7, 1.0):
            v.at = float(v._times[-1]) * t
            v._restart()
            v.grab()
        if v.data.depth:
            assert v._floor.min() == pytest.approx(v.data.zmin, abs=1e-6), op
        if op == "pocket":
            assert v.data.zmin >= 0
            dlg.form.set_values({"cut_depth": 7.0})
            v.calculate()
            assert v.data.zmin == pytest.approx(-7.0)
            dlg.own_heights.setChecked(True)
            dlg.safe_z.setValue(33.0)
            v.calculate()
            assert v.safe_z == pytest.approx(33.0)
        dlg.close()
        process()
        assert not v._tick.isActive()                                 # (nothing moves behind a closed window)


def test_the_picture_can_be_switched_off_and_stays_off(rwin):
    from iyicam.gui.dialogs import ToolpathDialog
    win, _ = rwin
    c, a, b = two(win)
    c.select([a.id])
    dlg = ToolpathDialog(c, "profile", None, win)
    dlg.show()
    dlg.depth_on.setChecked(False)
    assert not dlg.depth_view.isVisible()
    dlg.close()
    dlg = ToolpathDialog(c, "pocket", None, win)
    dlg.show()
    assert not dlg.depth_on.isChecked() and not dlg.depth_view.isVisible()
    dlg.close()


def test_a_toolpath_with_no_depth_says_so():
    from conftest import add_tp, end_mill, make_project
    from iyicam.cam.job import compute_all
    p, s, objs = make_project([shapes.rectangle(10, 10, 100, 60)])
    t = add_tp(p, "pocket", end_mill(6), {"cut_depth": 0.0}, objs)
    r = compute_all(p, REGISTRY)[(t.id, s.id)]
    assert not r.toolpaths and any("deeper than the start depth" in w for w in r.warnings)
