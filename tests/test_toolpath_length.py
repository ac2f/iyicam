"""Toolpaths > Toolpath Length: how many metres the selected toolpaths, those of a sheet or all of them go."""
import math

import pytest

from conftest import end_mill
from iyicam.cam.job import compute_all
from iyicam.cam.lengths import toolpath_lengths
from iyicam.core import shapes
from iyicam.core.document import Project, Selection, Sheet, ToolpathDef, VectorObject


def cut(p, sheet, contour, side="on", depth=2.0, **kw):
    v = VectorObject([contour], p.layers[0].id, "")
    sheet.vectors.append(v)
    t = ToolpathDef(kw.pop("name", "T"), "profile", end_mill(4.0), {"side": side, "cut_depth": depth, "through": False},
                    Selection("vectors", [v.id]), **kw)
    p.toolpaths.append(t)
    return t


def two_sheets():
    p = Project("x")
    a = p.sheets[0]
    b = Sheet("Sheet 2", 600, 400)
    p.sheets.append(b)
    for s in p.sheets:
        s.thickness = 18.0
    one = cut(p, a, shapes.rectangle(20, 20, 100, 50), name="one")
    two = cut(p, b, shapes.circle((200, 200), 50), name="two")
    off = cut(p, a, shapes.rectangle(200, 20, 100, 100), name="off", enabled=False)
    return p, a, b, one, two, off


def test_the_metres_are_those_of_the_shapes():
    p, a, b, one, two, off = two_sheets()
    got = toolpath_lengths(p, compute_all(p), [one, two], p.sheets)
    by = {r.tdef.id: r for r in got.rows}
    assert by[one.id].sheet is a and by[two.id].sheet is b
    assert by[one.id].stats.feed_length == pytest.approx(300, abs=8)      # (and the way down)
    assert by[two.id].stats.feed_length == pytest.approx(2 * math.pi * 50, abs=8)
    assert got.total.feed_length == pytest.approx(sum(r.stats.feed_length for r in got.rows))
    assert got.total.time_s == pytest.approx(sum(r.stats.time_s for r in got.rows))
    assert not got.missing and not got.off


def test_every_pass_counts_and_what_is_left_out_is_said():
    p, a, _b, one, two, off = two_sheets()
    once = toolpath_lengths(p, compute_all(p), [one], p.sheets).total.feed_length
    one.params["cut_depth"] = 3 * one.tool.stepdown
    assert toolpath_lengths(p, compute_all(p), [one], p.sheets).total.feed_length == pytest.approx(3 * once, rel=0.1)
    res = compute_all(p)
    res = {k: v for k, v in res.items() if k[0] != two.id}
    got = toolpath_lengths(p, res, p.toolpaths, p.sheets, switched_off=False)
    assert got.off == [off] and got.missing == [two] and [r.tdef for r in got.rows] == [one]


def test_the_window_follows_the_selection(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtTest import QTest
    from gui_robot import process, rwin_gen
    gen = rwin_gen(tmp_path, monkeypatch)
    win, robot = next(gen)
    try:
        c = win.ctrl
        p, a, b, one, two, off = two_sheets()
        p.save(tmp_path / "two.icam")
        c.open_project(tmp_path / "two.icam")
        p = c.project
        c.recalculate()
        process()
        c.settings.toolpaths_of_sheet_only = False
        win.toolpaths_panel.select_ids([one.id])
        win.toolpath_length()
        d = win._length_dialog
        assert d.which.currentData() == "selected" and [r.tdef.id for r in d.lengths.rows] == [one.id]
        d.show()
        win.toolpaths_panel.select_ids([one.id, two.id])
        QTest.qWait(80)
        assert {r.tdef.id for r in d.lengths.rows} == {one.id, two.id} and d.table.rowCount() == 2
        both = d.lengths.total.feed_length
        assert f"{both / 1000:.2f} m" in d.total.text()
        d.which.setCurrentIndex(d.which.findData("sheet"))
        assert [r.tdef.id for r in d.lengths.rows] == [one.id] and len(d.lengths.off) == 1
        d.which.setCurrentIndex(d.which.findData("all"))
        assert d.lengths.total.feed_length == pytest.approx(both)
        d.off.setChecked(True)
        assert not d.lengths.off
        with c.edit("remove"):                      # (a deleted toolpath leaves the list by itself)
            p.toolpaths.remove(p.toolpath(two.id))
        c.toolpaths_changed.emit()
        QTest.qWait(80)
        assert two.id not in {r.tdef.id for r in d.lengths.rows}
        c.settings.units = "inch"
        d.refresh()
        assert " ft" in d.total.text()
        d.close()
        assert not robot.problems()
    finally:
        gen.close()
