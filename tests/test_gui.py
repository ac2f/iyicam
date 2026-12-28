"""Offscreen GUI smoke tests: drive the main window like a user would."""
import math
import re

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from iyicam.core import shapes  # noqa: E402
from iyicam.core.document import VectorObject  # noqa: E402
from iyicam.core.geom import BBox, Bezier  # noqa: E402


@pytest.fixture
def win(tmp_path, monkeypatch):
    """The main window on a fresh settings folder, with the robot that answers its questions (a question box left
    open waited for a click for ever, and the whole file hung)."""
    from gui_robot import rwin_gen
    gen = rwin_gen(tmp_path, monkeypatch)
    w, _robot = next(gen)
    w.ctrl.settings.auto_recalculate = False
    w.canvas.zoom_extents()
    yield w
    gen.close()


def at(canvas, x, y) -> QPoint:
    return canvas.world_to_screen(x, y).toPoint()


def drag(canvas, a, b, mods=Qt.NoModifier):
    pa, pb = at(canvas, *a), at(canvas, *b)
    QTest.mousePress(canvas, Qt.LeftButton, mods, pa)
    for t in (0.25, 0.5, 0.75, 1.0):
        p = QPoint(int(pa.x() + (pb.x() - pa.x()) * t), int(pa.y() + (pb.y() - pa.y()) * t))
        QTest.mouseMove(canvas, p)
    QTest.mouseRelease(canvas, Qt.LeftButton, mods, pb)
    QApplication.processEvents()


def test_draw_rectangle_circle_and_polyline(win):
    cv, ctrl = win.canvas, win.ctrl
    ctrl.settings.snap_objects = False
    win.set_tool("rectangle")
    drag(cv, (100, 100), (300, 200))
    assert len(ctrl.sheet.vectors) == 1
    bb = ctrl.sheet.vectors[0].bbox()
    assert bb.width == pytest.approx(200, abs=2) and bb.height == pytest.approx(100, abs=2)
    win.set_tool("circle")
    drag(cv, (450, 150), (480, 150))
    c = ctrl.sheet.vectors[-1]
    assert c.contours[0].closed and c.bbox().width == pytest.approx(60, abs=2)
    win.set_tool("polyline")
    for x, y in ((50, 300), (150, 350), (250, 300)):
        QTest.mouseClick(cv, Qt.LeftButton, Qt.NoModifier, at(cv, x, y))
    QTest.keyClick(cv, Qt.Key_Return)
    pl = ctrl.sheet.vectors[-1]
    assert not pl.closed and len(pl.contours[0].segs) == 2
    # bezier by dragging
    drag(cv, (50, 50), (50, 50))
    drag(cv, (150, 50), (200, 80))
    QTest.keyClick(cv, Qt.Key_Return)
    assert isinstance(ctrl.sheet.vectors[-1].contours[0].segs[0], Bezier)
    assert len(ctrl.sheet.vectors) == 4
    ctrl.undo()
    assert len(ctrl.sheet.vectors) == 3
    ctrl.redo()
    assert len(ctrl.sheet.vectors) == 4


def test_select_move_and_band(win):
    cv, ctrl = win.canvas, win.ctrl
    ctrl.settings.snap_objects = False
    ctrl.add_vectors([VectorObject([shapes.rectangle(100, 100, 50, 50)], ctrl.layer_id),
                      VectorObject([shapes.rectangle(300, 100, 50, 50)], ctrl.layer_id)])
    ctrl.select([])
    QTest.mouseClick(cv, Qt.LeftButton, Qt.NoModifier, at(cv, 100, 135))
    assert len(ctrl.selection) == 1
    drag(cv, (100, 135), (140, 175))  # grab the edge away from the scale handles
    o = ctrl.sheet.vector(ctrl.selection[0])
    assert o.bbox().xmin == pytest.approx(140, abs=2) and o.bbox().ymin == pytest.approx(140, abs=2)
    drag(cv, (50, 50), (500, 300))  # window selection
    assert len(ctrl.selection) == 2
    QTest.keyClick(cv, Qt.Key_Delete)
    assert not ctrl.sheet.vectors


def test_scale_and_rotate_handles(win):
    cv, ctrl = win.canvas, win.ctrl
    ctrl.settings.snap_objects = False
    ctrl.add_vectors([VectorObject([shapes.rectangle(100, 100, 100, 50)], ctrl.layer_id)])
    o = ctrl.sheet.vectors[0]
    # the NE handle stands a little outside the corner; dragging it by (100, 50) mm moves the corner as much (proportional)
    pa = cv.tool._handles()["ne"].toPoint()
    d = at(cv, 300, 200) - at(cv, 200, 150)
    QTest.mousePress(cv, Qt.LeftButton, Qt.NoModifier, pa)
    for t in (0.5, 1.0):
        QTest.mouseMove(cv, QPoint(int(pa.x() + d.x() * t), int(pa.y() + d.y() * t)))
    QTest.mouseRelease(cv, Qt.LeftButton, Qt.NoModifier, pa + d)
    QApplication.processEvents()
    bb = o.bbox()
    assert bb.width == pytest.approx(200, abs=3) and bb.xmin == pytest.approx(100, abs=1)
    handles = cv.tool._handles()
    rot = handles["rot"]
    cx, cy = o.bbox().center
    pa = rot.toPoint()
    pb = at(cv, cx + 200, cy)  # drag the rotation handle to the right of the centre: -90 degrees
    QTest.mousePress(cv, Qt.LeftButton, Qt.ShiftModifier, pa)
    QTest.mouseMove(cv, pb)
    QTest.mouseRelease(cv, Qt.LeftButton, Qt.ShiftModifier, pb)
    bb2 = o.bbox()  # QTest moves carry no Shift, so the angle is only about 90 degrees
    assert bb2.width == pytest.approx(bb.height, rel=0.03) and bb2.height == pytest.approx(bb.width, rel=0.03)


def test_node_editing(win):
    cv, ctrl = win.canvas, win.ctrl
    ctrl.settings.snap_objects = False
    ctrl.add_vectors([VectorObject([shapes.rectangle(100, 100, 100, 100)], ctrl.layer_id)])
    o = ctrl.sheet.vectors[0]
    win.set_tool("nodes")
    drag(cv, (200, 200), (250, 250))
    assert o.contours[0].bbox().xmax == pytest.approx(250, abs=2)
    QTest.mouseDClick(cv, Qt.LeftButton, Qt.NoModifier, at(cv, 150, 100))
    assert len(o.contours[0].segs) == 5
    QTest.mouseClick(cv, Qt.LeftButton, Qt.NoModifier, at(cv, 150, 100))
    QTest.keyClick(cv, Qt.Key_Delete)
    assert len(o.contours[0].segs) == 4
    ctrl.undo()
    assert len(ctrl.sheet.vectors[0].contours[0].segs) == 5


def test_commands_toolpaths_export_and_simulation(win, tmp_path):
    from iyicam.gui.dialogs import ExportDialog, ToolpathDialog
    ctrl = win.ctrl
    reg = ctrl.registry
    ctrl.run_command(reg.commands["create.rectangle"], {"width": 200, "height": 100, "radius": 10,
                                                        "x": 300, "y": 200})
    ctrl.run_command(reg.commands["create.circle"], {"diameter": 30, "x": 260, "y": 200})
    ctrl.select([v.id for v in ctrl.sheet.vectors])
    dlg = ToolpathDialog(ctrl, "profile", None, win)
    dlg.form.widgets["tabs"].setChecked(True)
    dlg.form.set_values({"through": True})             # (off until it is ticked)
    t = dlg.toolpath()
    assert t.params["tabs"] and t.selection.vector_ids
    ctrl.add_toolpath(t)
    assert ctrl.sheet_toolpaths()
    ctrl.select([ctrl.sheet.vectors[1].id])
    dlg = ToolpathDialog(ctrl, "pocket", None, win)
    dlg.form.set_values({"cut_depth": 5.0})            # (0 until a depth is typed)
    ctrl.add_toolpath(dlg.toolpath())
    assert len(ctrl.sheet_toolpaths()) == 2
    win.toolpaths_panel.refresh()
    assert win.toolpaths_panel.tree.topLevelItemCount() == 2
    ex = ExportDialog(ctrl, win)
    ex._tick(lambda t: t.enabled)      # (it opens with nothing ticked)
    for i in range(ex.post.count()):
        ex.post.setCurrentIndex(i)
        text = ex.text.toPlainText()
        assert ("G1" in text or "G01" in text) and "error" not in text.lower()
    ex.tile.setChecked(True)  # 100 mm tiles along Y: the rectangle (y 150..250) spans two of them
    ex.tile_len.setValue(ctrl.units.to_display(100.0))
    assert ex.text.toPlainText().count("_tile") >= 2
    from iyicam.post.export import write_gcode
    files = write_gcode(tmp_path / "job", ctrl.project, ctrl.sheet, ctrl.sheet_toolpaths(), reg.posts["mach3"])
    assert not re.search(r"(?<![A-Z\d.])G0?[23](?![\d.])", files[0].read_text())   # (arcs as short lines: no G2 / G3)
    ctrl.settings.sim_resolution = 1.0
    win.simulate()                                     # (the 2D simulation of what is calculated)
    assert win.sim_panel.view is not None and win.canvas.sim2d is win.sim_panel
    win.sim_panel.stop()
    win.shaded_simulation()
    assert win.canvas.sim_image is not None and win.canvas.show_sim
    win.canvas.grab()  # paint everything once
    html = __import__("iyicam.gui.main_window", fromlist=["job_report_html"]).job_report_html(ctrl)
    assert "Total" in html
    # moving geometry marks toolpaths stale; recalculation clears it
    ctrl.select([ctrl.sheet.vectors[0].id])
    ctrl.run_command(reg.commands["xform.move"], {"dx": 10, "dy": 0})
    assert ctrl.stale
    ctrl.recalculate()
    assert not ctrl.stale


def test_nesting_dialog(win):
    from iyicam.gui.dialogs import NestingDialog
    ctrl = win.ctrl
    objs = [VectorObject([shapes.rectangle(10 + 120 * i, 10, 100, 60)], ctrl.layer_id) for i in range(3)]
    ctrl.add_vectors(objs)
    dlg = NestingDialog(ctrl, win)
    dlg.qty[0].setValue(5)
    out = dlg.run()
    assert out.placed == 7 and out.unplaced == 0
    assert sum(len(s.vectors) for s in ctrl.project.sheets) == 7
    ctrl.undo()
    assert sum(len(s.vectors) for s in ctrl.project.sheets) == 3


L_PLATE = [(0, 0), (500, 0), (500, 200), (250, 200), (250, 400), (0, 400)]


def test_stock_dialog_and_nesting_onto_a_leftover(win, tmp_path):
    from iyicam.core.stock import StockItem
    from iyicam.gui.dialogs import NestingDialog, StockDialog
    ctrl = win.ctrl
    # a leftover drawn as an outline with a hole, entered from the selected vectors
    outline = VectorObject([shapes.polyline([(1000 + x, 1000 + y) for x, y in L_PLATE], True)], ctrl.layer_id)
    hole = VectorObject([shapes.circle((1100, 1100), 30)], ctrl.layer_id)
    ctrl.add_vectors([outline, hole])
    ctrl.select([outline.id, hole.id])
    dlg = StockDialog(ctrl, win)
    dlg._from_vectors()
    assert len(dlg.items) == 1 and len(dlg.items[0].outline) == 2 and dlg.items[0].quantity == 1
    dlg.items.append(StockItem("Offcut", 700, 300, None, 2, True))
    dlg._build()
    dlg.table.qty[0].setValue(1)
    dlg.accept()
    assert [(i.name, i.quantity) for i in ctrl.project.stock][1:] == [("Offcut", 2)]
    ctrl.undo()
    assert ctrl.project.stock == []
    ctrl.redo()
    assert len(ctrl.project.stock) == 2
    # parts to nest onto the plates of the stock only
    ctrl.select([])
    ctrl.project.sheets[0].vectors = []
    ctrl.add_vectors([VectorObject([shapes.rectangle(0, 0, 120, 80)], ctrl.layer_id)])
    nd = NestingDialog(ctrl, win)
    nd.form.widgets["target"].setCurrentIndex(nd.form.widgets["target"].findData("new"))
    nd.form.widgets["new_sheets"].setChecked(False)
    nd.qty[0].setValue(14)
    out = nd.run()
    # the plates are used smallest first: the shaped leftover, then the two offcuts; what does not fit is reported
    assert out.placed + out.unplaced == 14 and out.placed > 8
    assert out.sheets[0].outline and out.sheets[0].name.startswith("Leftover")
    assert [sh.name for sh in out.sheets[1:]] == [f"Offcut {k + 1}" for k in range(len(out.sheets) - 1)]
    shaped = [sh for sh in out.sheets if sh.outline]
    assert len(shaped) == 1 and shaped[0].width == pytest.approx(500) and shaped[0].height == pytest.approx(400)
    # the shaped leftover (one only) is used up and leaves the stock, the offcuts are counted down
    used_offcuts = len(out.sheets) - 1
    left = {i.name: i.quantity for i in ctrl.project.stock}
    assert left == ({"Offcut": 2 - used_offcuts} if used_offcuts < 2 else {})
    ctrl.undo()
    assert len(ctrl.project.stock) == 2 and [i.quantity for i in ctrl.project.stock][1] == 2
    ctrl.redo()
    # the canvas draws a leftover and the simulator takes the outline
    ctrl.set_sheet(shaped[0].id)
    win.canvas.zoom_extents()
    QApplication.processEvents()
    assert not win.canvas.grab().isNull()
    # saving and loading keeps the plates
    ctrl.project.save(tmp_path / "x.icam")
    from iyicam.core.document import Project
    assert [sh.outline is not None for sh in Project.load(tmp_path / "x.icam").sheets].count(True) == len(shaped)


def test_leftover_of_a_sheet_goes_to_the_stock_and_the_outline_is_set_from_vectors(win):
    ctrl = win.ctrl
    ctrl.project.sheets[0].width, ctrl.project.sheets[0].height = 600, 400
    parts = [VectorObject([shapes.rectangle(20, 20, 250, 360)], ctrl.layer_id)]
    ctrl.add_vectors(parts, select=False)
    items = ctrl.leftover_to_stock(ctrl.sheet, 3.0, 30.0, 2500.0)
    assert len(items) == 1 and items[0].leftover
    assert items[0].area == pytest.approx(600 * 400 - 256 * 366 - 0, rel=0.4) and ctrl.project.stock == items
    ctrl.undo()
    assert ctrl.project.stock == []
    # a drawn outline makes the sheet a plate of that shape; everything on it moves with it
    ctrl.project.sheets[0].vectors = []
    mark = VectorObject([shapes.circle((1200, 1100), 10)], ctrl.layer_id)
    outline = VectorObject([shapes.polyline([(1000 + x, 1000 + y) for x, y in L_PLATE], True)], ctrl.layer_id)
    ctrl.add_vectors([mark, outline], select=False)
    ctrl.select([outline.id])
    assert ctrl.set_sheet_outline_from_selection()
    sh = ctrl.sheet
    assert (sh.width, sh.height) == pytest.approx((500, 400)) and sh.outline and sh.vector(outline.id) is None
    assert mark.bbox().center == pytest.approx((200, 100))  # moved with the sheet
    ctrl.undo()
    assert ctrl.sheet.outline is None and ctrl.sheet.vector(outline.id) is not None
    ctrl.redo()
    ctrl.set_sheet_outline(None)
    assert ctrl.sheet.outline is None
    ctrl.select([])
    assert not ctrl.set_sheet_outline_from_selection()  # nothing selected


def _bars(ctrl, n=2, length=300):
    """Bars that fit a 100 x 400 strip of the stock only turned, one per layer; the strip is the only plate."""
    from iyicam.core.stock import StockItem
    ctrl.project.sheets[0].vectors = []
    second = ctrl.project.add_layer("Grain")
    objs = [VectorObject([shapes.rectangle(0, 120 * i, length, 20)], ctrl.layer_id if i == 0 else second.id)
            for i in range(n)]
    ctrl.add_vectors(objs)
    ctrl.project.stock = [StockItem("strip", 100, 400, None, 1, True)]
    return objs


def _nest_dialog(win, **values):
    from iyicam.gui.dialogs import NestingDialog
    nd = NestingDialog(win.ctrl, win)
    w = nd.form.widgets
    w["target"].setCurrentIndex(w["target"].findData("new"))
    w["new_sheets"].setChecked(False)
    w["use_up"].setChecked(False)
    w["margin"].setValue(win.ctrl.units.to_display(5.0))
    w["spacing"].setValue(win.ctrl.units.to_display(4.0))
    for k, v in values.items():
        wd = w[k]
        if hasattr(wd, "findData"):
            wd.setCurrentIndex(wd.findData(v))
        elif hasattr(wd, "setText"):
            wd.setText(v)
        else:
            wd.setValue(v)
    return nd


def test_nesting_dialog_free_angles_and_rotation_rules(win, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    ctrl = win.ctrl
    objs = _bars(ctrl)
    # a list of any angles: 0 and 45 do not let a 300 mm bar into the strip, 0 and 90 do
    nd = _nest_dialog(win, rotation="list", angles="0, 45")
    assert nd.rotations(nd.form.values()) == [0.0, 45.0]
    out = nd.run()
    assert out.placed == 0 and out.unplaced == 2
    ctrl.undo()
    out = _nest_dialog(win, rotation="list", angles="0, 90").run()
    assert out.placed == 2
    ctrl.undo()
    # own step: 30 degrees (90 is a multiple)
    nd = _nest_dialog(win, rotation="custom", rotation_step=30.0)
    assert nd.rotations(nd.form.values()) == [float(a) for a in range(0, 360, 30)]
    assert nd.run().placed == 2
    ctrl.undo()
    # a bad list is refused before the dialog closes
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a[2]))
    nd = _nest_dialog(win, rotation="list", angles="0, ninety")
    nd.accept()
    assert warned and nd.result() == 0
    # rules by layer: "Grain" never rotates
    nd = _nest_dialog(win)
    names = [nd.layer_table.item(r, 0).text() for r in range(nd.layer_table.rowCount())]
    nd.layer_rules[names.index("Grain")].set_rule({"mode": "none"})
    out = nd.run()
    assert out.placed == 1 and out.unplaced == 1
    saved = ctrl.project.metadata["nesting"]
    assert list(saved["layer_rules"].values()) == [{"mode": "none", "value": pytest.approx(10.0)}]
    ctrl.undo()
    # ... which the dialog remembers, and a part's own rule beats its layer
    nd = _nest_dialog(win)
    assert nd.layer_rules[names.index("Grain")].rule()["mode"] == "none"
    nd.rules[1].set_rule({"mode": "default"})
    assert nd.run().placed == 2
    ctrl.undo()
    # rules for several selected parts at once
    nd = _nest_dialog(win)
    nd.table.selectAll()
    nd.bulk.set_rule({"mode": "limit", "value": 15.0})
    nd._apply_bulk()
    assert [r.rule()["mode"] for r in nd.rules] == ["limit", "limit"]
    assert nd.run().placed == 0  # 15 degrees does not get a bar into the strip
    ctrl.undo()
    assert objs[0].id in {p.root.id for p in nd.parts}


def test_nesting_dialog_squeezing_in_asks_applies_or_is_off(win):
    from iyicam.core.stock import StockItem
    ctrl = win.ctrl
    ctrl.project.sheets[0].vectors = []
    ctrl.add_vectors([VectorObject([shapes.rectangle(0, 0, 280, 100)], ctrl.layer_id)])
    ctrl.project.stock = [StockItem("plate", 300, 200, None, 1, True)]
    asked = []

    def run(answer, **values):
        nd = _nest_dialog(win, margin=10.0, spacing=8.0, rotation="90", **values)
        nd._ask_squeeze = lambda text: (asked.append(text), answer)[1]
        out = nd.run()
        ctrl.undo()
        return out

    # off: it does not fit and nothing is said
    out = run(True)
    assert out.unplaced == 1 and not asked
    # suggest: the parts that would fit are named, the answer decides
    out = run(False, squeeze="ask", squeeze_margin=4.0, squeeze_angle=0.0)
    assert out.unplaced == 1 and len(asked) == 1
    assert "place 1 part(s) that do not fit" in asked[0] and "1 mm closer to the edge" in asked[0]
    out = run(True, squeeze="ask", squeeze_margin=4.0, squeeze_angle=0.0)
    assert out.unplaced == 0 and out.placed == 1 and len(asked) == 2
    assert [q.relief for q in out.squeezed] == [pytest.approx(1.0)]
    # automatic: it is done without asking
    out = run(False, squeeze="auto", squeeze_margin=4.0, squeeze_angle=0.0)
    assert out.unplaced == 0 and len(asked) == 2
    # the limits are only offered while squeezing is on
    nd = _nest_dialog(win)
    nd.form.widgets["squeeze"].setCurrentIndex(nd.form.widgets["squeeze"].findData("ask"))
    assert nd.form.widgets["squeeze_angle"].isEnabled()


def _wobbly_parts(ctrl, n, points=200):
    from iyicam.core.geom import Transform
    objs = []
    for i in range(n):
        rx, ry = 300.0 + 12 * i, 200.0 + 9 * i
        pts = [(rx + rx * math.cos(2 * math.pi * k / points) * (1 + 0.1 * math.sin(5 * 6.28 * k / points + i)),
                ry + ry * math.sin(2 * math.pi * k / points) * (1 + 0.08 * math.cos(3 * 6.28 * k / points + 2 * i)))
               for k in range(points)]
        o = VectorObject([shapes.polyline(pts, True)], ctrl.layer_id)
        o.transform(Transform.translate(700 * (i % 4), 500 * (i // 4)))
        objs.append(o)
    ctrl.add_vectors(objs)
    return objs


def _positions(ctrl):
    """Ids and positions of the vectors of the first sheet, for comparing (positions only roughly: they
    go through saving when an action is undone)."""
    vs = ctrl.project.sheets[0].vectors
    return [o.id for o in vs], [c for o in vs for c in (o.bbox().xmin, o.bbox().ymin)]


def _same_positions(ctrl, before) -> bool:
    ids, pos = _positions(ctrl)
    return ids == before[0] and pos == pytest.approx(before[1])


def test_nesting_does_not_freeze_the_program_and_cancel_changes_nothing(win, monkeypatch):
    import time

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QProgressDialog
    ctrl = win.ctrl
    ctrl.project.sheets[0].vectors = []
    _wobbly_parts(ctrl, 9)
    ctrl.project.stock = []
    before = _positions(ctrl)
    undo_before = len(ctrl.undo_stack._undo)

    def dialog():
        nd = _nest_dialog(win, max_points=0)  # slow on purpose: the real outlines
        w = nd.form.widgets
        w["target"].setCurrentIndex(w["target"].findData("new"))
        w["new_sheets"].setChecked(True)
        w["width"].setValue(ctrl.units.to_display(2800.0))
        w["height"].setValue(ctrl.units.to_display(2100.0))
        return nd

    # the program keeps running while it nests: a timer fires all the time
    ticks = []
    timer = QTimer()
    timer.setInterval(10)
    timer.timeout.connect(lambda: ticks.append(1))
    timer.start()
    t_full = time.time()
    out = dialog().run()
    t_full = time.time() - t_full
    timer.stop()
    assert out is not None and out.placed == 9
    assert len(ticks) >= 5, "the interface did not get a chance to run during the nesting"
    ctrl.undo()
    assert _same_positions(ctrl, before) and len(ctrl.undo_stack._undo) == undo_before
    # cancelling: nothing changes, no undo step is left, and it ends quickly
    monkeypatch.setattr(QProgressDialog, "wasCanceled", lambda self: True)
    t = time.time()
    assert dialog().run() is None
    # (quickly: in a second here, and well before the whole nesting on a machine busy with other work)
    assert time.time() - t < max(3.0, 0.6 * t_full)
    assert _same_positions(ctrl, before) and len(ctrl.undo_stack._undo) == undo_before
    assert len(ctrl.project.sheets) == 1


def test_text_and_import(win, tmp_path):
    from iyicam.formats.dxf import export_dxf
    from iyicam.gui.qtgeom import text_contours
    cs = text_contours("Ob", "DejaVu Sans", 20.0)
    assert len(cs) >= 4  # O (outer + inner), b (outer + inner)
    outer = max(cs, key=lambda c: c.area())
    assert outer.bbox().height == pytest.approx(20, rel=0.1)
    ctrl = win.ctrl
    p2 = type(ctrl.project)()
    p2.sheets[0].vectors.append(VectorObject([shapes.circle((50, 50), 20)], p2.layers[0].id))
    f = tmp_path / "c.dxf"
    export_dxf(f, p2, p2.sheets[0])
    objs = win.import_vectors(str(f), {"units": "1", "join": 0.05, "keep_layers": True, "center": True})
    assert len(objs) == 1
    assert objs[0].bbox().center == pytest.approx((ctrl.sheet.width / 2, ctrl.sheet.height / 2))


def test_import_onto_an_isolated_group_puts_the_vectors_on_its_layers(win, tmp_path):
    """Imported onto a sheet of an isolated group, the vectors are on that group's layers (shown, in the layer list),
    not on the layers of the rest of the project, where they were drawn nowhere."""
    from iyicam.formats.dxf import export_dxf
    ctrl = win.ctrl
    p2 = type(ctrl.project)()
    p2.layers[0].name = "Engrave"
    p2.sheets[0].vectors.append(VectorObject([shapes.circle((50, 50), 20)], p2.layers[0].id))
    f = tmp_path / "c.dxf"
    export_dxf(f, p2, p2.sheets[0])
    with ctrl.edit("sheet"):
        b = ctrl.project.add_sheet("B", 600, 400)
    ctrl.isolate([b.id])
    ctrl.set_sheet(b.id)
    ctrl.layer_id = ctrl.project.layers[0].id                 # (the layer of the rest, as it was left)
    layers_before = len(ctrl.project.layers)
    for opts in ({"units": "1", "join": 0.05, "keep_layers": True, "center": True},
                 {"units": "1", "join": 0.05, "keep_layers": False, "center": True}):
        objs = win.import_vectors(str(f), opts)
        assert len(objs) == 1 and objs[0] in ctrl.sheet.vectors
        layer = ctrl.project.layer(objs[0].layer_id)
        assert layer is not None and layer.applies(ctrl.sheet)
        assert layer in ctrl.project.layers_for(ctrl.sheet)
    # (no empty layer of the file was left behind on the rest of the project)
    assert all(any(v.layer_id == l.id for s in ctrl.project.sheets for v in s.vectors) or l.applies(ctrl.sheet)
               for l in ctrl.project.layers[layers_before:])


def test_save_open_roundtrip_and_layers(win, tmp_path):
    ctrl = win.ctrl
    ctrl.run_command(ctrl.registry.commands["create.star"], {})
    with ctrl.edit("layer"):
        l = ctrl.project.add_layer("Cut")
    ctrl.sheet.vectors[0].layer_id = l.id
    f = tmp_path / "p.icam"
    ctrl.save_project(f)
    ctrl.new_project()
    assert not ctrl.sheet.vectors
    ctrl.open_project(f)
    assert ctrl.project.layer_by_name("Cut") and len(ctrl.sheet.vectors) == 1
    win.layers_panel.refresh()
    assert win.layers_panel.tree.topLevelItemCount() == 2


def test_console_runs_code(win):
    con = win.console
    con.inp.setText("add(shapes.circle((10, 10), 5))")
    con.execute()
    assert len(win.ctrl.sheet.vectors) == 1
    con.inp.setText("1/0")
    con.execute()
    assert "ZeroDivisionError" in con.out.toPlainText()


def test_trim_tool(win):
    cv, ctrl = win.canvas, win.ctrl
    ctrl.add_vectors([VectorObject([shapes.line((100, 100), (300, 100))], ctrl.layer_id),
                      VectorObject([shapes.line((200, 50), (200, 150))], ctrl.layer_id)])
    win.set_tool("trim")
    QTest.mouseClick(cv, Qt.LeftButton, Qt.NoModifier, at(cv, 250, 100))
    h = ctrl.sheet.vectors[0]
    assert h.bbox().xmax == pytest.approx(200, abs=1e-3)
    ctrl.undo()
    assert ctrl.sheet.vectors[0].bbox().xmax == pytest.approx(300)


def test_trace_bitmap(win, tmp_path):
    from PySide6.QtGui import QColor, QImage, QPainter, QPen
    img = QImage(200, 100, QImage.Format_ARGB32)
    img.fill(QColor(0, 0, 0, 0))  # transparent background counts as white
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor("black"))
    p.drawEllipse(50, 0, 100, 100)
    p.end()
    f = tmp_path / "logo.png"
    img.save(str(f))
    objs = win.trace_bitmap(str(f), {"width": 100.0, "threshold": 128, "invert": False, "smoothing": 0.6,
                                     "min_area": 8, "center": True})
    assert len(objs) == 1 and len(objs[0].contours) == 1
    assert objs[0].contours[0].area() == pytest.approx(math.pi * 25 ** 2, rel=0.03)
    p = QPainter(img)
    p.setPen(QPen(QColor("black"), 10))
    p.drawLine(10, 50, 190, 50)
    p.end()
    img.save(str(f))
    line = win.trace_bitmap(str(f), {"width": 100.0, "mode": "centerline", "center": False})
    longest = max((c for o in line for c in o.contours), key=lambda c: c.length())
    assert not longest.closed and longest.length() > 80


def test_edit_tabs_tool(win):
    from iyicam.core.document import Selection, ToolpathDef
    cv, ctrl = win.canvas, win.ctrl
    obj = VectorObject([shapes.rectangle(100, 100, 200, 100)], ctrl.layer_id)
    ctrl.add_vectors([obj])
    t = ToolpathDef("p", "profile", ctrl.tools.tools[1].copy(), {"tabs": True, "tab_count": 4},
                    Selection("vectors", [obj.id]))
    ctrl.add_toolpath(t)
    win.edit_tabs(t.id)
    pts = ctrl.project.toolpath(t.id).params["tab_points"]
    assert len(pts) == 4 and ctrl.project.toolpath(t.id).params["tab_mode"] == "manual"
    QTest.mouseClick(cv, Qt.LeftButton, Qt.NoModifier, at(cv, 110, 100))  # add on the bottom edge
    assert len(ctrl.project.toolpath(t.id).params["tab_points"]) == 5
    first = ctrl.project.toolpath(t.id).params["tab_points"][0]
    QTest.mouseClick(cv, Qt.LeftButton, Qt.NoModifier, at(cv, *first))  # remove
    assert len(ctrl.project.toolpath(t.id).params["tab_points"]) == 4
    assert ctrl.sheet_toolpaths()


def test_open_gcode_backplot(win, tmp_path):
    f = tmp_path / "x.nc"
    f.write_text("G21 G90\nT1 M6\nG0 X10 Y10 Z5\nG1 Z-2 F500\nG2 X30 Y10 I10 J0\nG1 X30 Y40\nG0 Z5\nM30\n")
    tps = win.open_gcode(str(f))
    assert len(tps) == 1 and tps[0].stats().feed_length > 40
    win.canvas.grab()
    win.ctrl.settings.sim_resolution = 1.0
    win.simulate()
    assert win.sim_panel.view is not None and win.sim_panel.view.timeline.toolpaths == list(win.ctrl.backplot)
    win.sim_panel.stop()
    win.shaded_simulation()
    assert win.canvas.sim_image is not None
    win.clear_backplot()
    assert not win.ctrl.backplot


def test_feeds_dialog_applies_to_tool(win):
    from iyicam.gui.dialogs import FeedsDialog
    t = win.ctrl.tools.tools[1]
    dlg = FeedsDialog(win.ctrl, t, win)
    new = dlg.apply_to(t)
    assert new.feed_rate > 0 and new.id == t.id
    assert "Chip load" in dlg.result_label.text()


def test_text_on_curve(win):
    ctrl = win.ctrl
    circ = VectorObject([shapes.circle((300, 200), 100)], ctrl.layer_id)
    ctrl.add_vectors([circ])
    obj = win.text_on_curve({"text": "ABC", "font": "DejaVu Sans", "height": 10.0, "spacing": 1.0,
                             "offset": 0.0, "align": "center"})
    assert obj is not None and len(obj.contours) >= 4  # A (2), B (3), C (1)
    for c in obj.contours:
        for x, y in c.flatten(0.1):
            assert 88 < math.hypot(x - 300, y - 200) < 101  # letters stand on the circle, inside it


def test_rulers_and_guides(win):
    cv, ctrl = win.canvas, win.ctrl
    ctrl.settings.snap_grid = False
    start = QPoint(at(cv, 200, 0).x(), cv.RULER // 2)
    end = at(cv, 200, 150)
    QTest.mousePress(cv, Qt.LeftButton, Qt.NoModifier, start)
    QTest.mouseMove(cv, end)
    QTest.mouseRelease(cv, Qt.LeftButton, Qt.NoModifier, end)
    gs = cv.guides()
    assert len(gs) == 1 and gs[0][0] == "h" and gs[0][1] == pytest.approx(150, abs=1)
    y = gs[0][1]
    assert cv.snap((123.0, y + cv.px(3))) == pytest.approx((123.0, y))
    cv.grab()  # rulers and guides paint
    # pick it up on the left ruler and drop it back onto the ruler: deleted
    on_left = QPoint(cv.RULER // 2, int(cv.world_to_screen(0, y).y()))
    QTest.mousePress(cv, Qt.LeftButton, Qt.NoModifier, on_left)
    QTest.mouseRelease(cv, Qt.LeftButton, Qt.NoModifier, on_left)
    assert not cv.guides()
    ctrl.undo()
    assert len(cv.guides()) == 1
    ctrl.undo()
    assert not cv.guides()


def _parts_with_profile(win, n=3):
    from iyicam.core.document import Selection, ToolpathDef
    from iyicam.core.tooling import Tool
    ctrl = win.ctrl
    objs = [VectorObject([shapes.rectangle(50 + i * 120, 100, 100, 80)], ctrl.layer_id, f"P{i}") for i in range(n)]
    ctrl.add_vectors(objs)
    t = ToolpathDef("Cut out", "profile", Tool("EM6", "end_mill", 6.0, 1, stepdown=6.0),
                    {"through": True}, Selection("vectors", [o.id for o in objs]))
    ctrl.add_toolpath(t)
    win.canvas.zoom_extents()
    QApplication.processEvents()
    return ctrl, t, objs


def _order_panel(win, tid):
    """The cut order panel on show for a toolpath, applying changes at once (the preview has its own tests)."""
    win.cut_order(tid)
    QApplication.processEvents()
    panel = win.cutorder_panel
    panel.live.setChecked(True)
    return panel


def test_cut_order_panel_and_picking_the_order(win):
    ctrl, t, objs = _parts_with_profile(win)
    keys = [f"{o.id}:0" for o in objs]
    panel = _order_panel(win, t.id)
    panel.strategy.setCurrentIndex(panel.strategy.findData("rows_br"))  # from the right
    assert ctrl.cut_order(t.id) == keys[::-1]
    assert panel.list.topLevelItemCount() == 3 and panel.list.topLevelItem(0).text(1).startswith("P2")
    panel.list.setCurrentItem(panel.list.topLevelItem(2))
    panel._move(-1)
    assert ctrl.cut_order(t.id) == [keys[2], keys[0], keys[1]] and t.sequence["auto_order"] is False
    # pick the order on the drawing from #1: click inside P1 then P2
    panel.start_at.setValue(1)
    panel._pick()
    cv = win.canvas
    for o in (objs[1], objs[2]):
        QTest.mouseClick(cv, Qt.LeftButton, Qt.NoModifier, at(cv, *o.bbox().center))
    QTest.keyClick(cv, Qt.Key_Return)
    assert ctrl.cut_order(t.id) == [keys[1], keys[2], keys[0]]
    assert [c["key"] for c in ctrl.sheet_toolpaths()[0].cuts] == [keys[1], keys[2], keys[0]]
    ctrl.undo()
    ctrl.recalculate()
    assert ctrl.cut_order(t.id) == [keys[2], keys[0], keys[1]]
    win.canvas.grab()  # paints the cut numbers


def test_start_points_panel_and_tool(win):
    ctrl, t, objs = _parts_with_profile(win)
    starts = [o.contours[0].start for o in objs]
    panel = _order_panel(win, t.id)
    panel._optimise_now()  # optimise once: new nodes away from the corners, undoable
    moved = [o.contours[0].start for o in objs]
    assert all(m != s for m, s in zip(moved, starts))
    assert all(len(o.contours[0].segs) == 5 for o in objs)
    ctrl.undo()
    assert [o.contours[0].start for o in ctrl.sheet.vectors] == starts
    # the start point tool puts a start (and a node) where you click and keeps it there
    win.set_tool("start")
    cv = win.canvas
    ctrl.settings.snap_objects = False                      # (no clinging to the corners and middles)
    o = ctrl.sheet.vectors[0]
    QTest.mouseClick(cv, Qt.LeftButton, Qt.NoModifier, at(cv, 50, 150))
    assert o.contours[0].start == pytest.approx((50, 150), abs=0.5) and o.locked_starts == [0]
    panel.smart.setChecked(True)  # automatic: the other start points move, the hand-set one stays
    assert o.contours[0].start == pytest.approx((50, 150), abs=0.5)
    cut = next(c for c in ctrl.sheet_toolpaths()[0].cuts if c["key"] == f"{o.id}:0")
    assert cut["start"] == pytest.approx((47, 150), abs=0.5)
    QTest.mouseClick(cv, Qt.RightButton, Qt.NoModifier, at(cv, 50, 150))
    assert o.locked_starts == []


def test_cutting_direction_per_strategy(win):
    from iyicam.gui.cutorder_panel import DirectionsDialog
    ctrl, t, objs = _parts_with_profile(win)
    panel = _order_panel(win, t.id)
    panel.strategy.setCurrentIndex(panel.strategy.findData("rows_br"))
    panel.direction.setCurrentIndex(panel.direction.findData("conventional"))
    panel.strategy.setCurrentIndex(panel.strategy.findData("rows_bl"))
    assert panel.direction.currentData() == "toolpath"  # rows_bl keeps its own setting
    panel.direction.setCurrentIndex(panel.direction.findData("climb"))
    assert t.sequence["directions"] == {"rows_br": "conventional", "rows_bl": "climb"}
    cuts = ctrl.sheet_toolpaths()[0].cuts
    assert all(not c["loop"].is_ccw() for c in cuts)  # climb outside: clockwise
    panel.strategy.setCurrentIndex(panel.strategy.findData("rows_br"))
    assert panel.direction.currentData() == "conventional"
    assert all(c["loop"].is_ccw() for c in ctrl.sheet_toolpaths()[0].cuts)
    table = DirectionsDialog(ctrl, t.sequence, win)
    table.combos["diag_tr"].setCurrentIndex(table.combos["diag_tr"].findData("cw"))
    assert table.directions()["diag_tr"] == "cw" and table.directions()["rows_br"] == "conventional"
    # defaults for new toolpaths
    from iyicam.core.document import Selection, ToolpathDef
    ctrl.settings.strategy_directions = table.directions()
    t2 = ToolpathDef("Second", "profile", t.tool, {"through": True}, Selection("vectors", [objs[0].id]))
    ctrl.add_toolpath(t2)
    assert t2.sequence["directions"]["diag_tr"] == "cw"


def test_inner_pieces_first_is_one_click_on_the_project_and_new_toolpaths_start_with_the_default(win):
    from conftest import end_mill

    from iyicam.core.document import Selection, ToolpathDef
    from iyicam.gui.settings import Settings
    c = win.ctrl
    c.settings.inner_grouping = "depth"     # (Preferences: the inner pieces order of new toolpaths, "part" unless set)
    o = VectorObject([shapes.rectangle(0, 0, 50, 50)], c.project.layers[0].id)
    c.add_vectors([o], select=False)

    def make(name):
        t = ToolpathDef(name, "profile", end_mill(6), {"through": True}, Selection("vectors", [o.id]))
        c.add_toolpath(t)
        return t
    first = make("a")
    assert first.sequence.get("grouping", "depth") == "depth"
    win.inner_first_action.trigger()                     # the menu item: off -> part by part
    assert first.sequence["grouping"] == "part" and not win.inner_first_action.isChecked()
    assert not c.inner_first()                            # (the check mark follows the toolpaths of the project)
    b = make("b")
    assert b.sequence.get("grouping", "depth") == "depth"   # a new toolpath starts with the default: inner pieces first
    assert "grouping" not in Settings.load().sequence_defaults
    win.inner_first_action.trigger()
    assert first.sequence["grouping"] == "depth" and c.inner_first()


def test_nesting_dialog_inner_pieces_and_filled_holes(win):
    from iyicam.gui.dialogs import NestingDialog
    ctrl = win.ctrl
    lid = ctrl.project.layers[0].id
    plate = VectorObject([shapes.rectangle(0, 0, 500, 400)], lid, "Plate")
    hole = VectorObject([shapes.circle((250, 200), 170)], lid, "Hole")
    hub = VectorObject([shapes.circle((250, 200), 60)], lid, "Hub")
    smalls = [VectorObject([shapes.rectangle(700 + 120 * i, 0, 100, 60)], lid, f"Small {i}") for i in range(4)]
    ctrl.add_vectors([plate, hole, hub] + smalls, select=False)
    nd = NestingDialog(ctrl, win)
    assert [len(p.members) for p in nd.parts][:2] == [1, 0]            # plate + hole | hub on its own
    nd.qty[1].setValue(2)                                               # two hubs
    nd.form.widgets["group_inner"].setChecked(True)                    # the hub stays with the plate
    assert len(nd.parts) == 5 and nd.table.rowCount() == 5
    assert [len(p.members) for p in nd.parts][0] == 2
    nd.form.widgets["group_inner"].setChecked(False)                   # ... and back: quantities are kept
    assert len(nd.parts) == 6 and nd.qty[1].value() == 2
    w = nd.form.widgets
    w["target"].setCurrentIndex(w["target"].findData("current"))
    w["width"].setValue(ctrl.units.to_display(1200))
    w["height"].setValue(ctrl.units.to_display(450))
    w["margin"].setValue(ctrl.units.to_display(10))
    w["spacing"].setValue(ctrl.units.to_display(8))
    w["fill_holes"].setChecked(True)
    w["iterations"].setValue(4)
    nd.qty[1].setValue(1)
    out = nd.run()
    assert out is not None and out.unplaced == 0
    placed_ids = {o.id for s in ctrl.project.sheets for o in s.vectors}
    assert {plate.id, hole.id, hub.id} <= placed_ids and len(placed_ids) == 7   # nothing added, nothing lost


# -- CorelDRAW files (read through a converter program, away from the drawing, then put into it) ---------------

def _fake_converter(tmp_path, monkeypatch, mode="ok"):
    import sys
    script = tmp_path / "fake_conv.py"
    script.write_text(
        "import os, sys, time\n"
        "mode = os.environ.get('FAKE_MODE', 'ok')\n"
        "if mode == 'sleep': time.sleep(60)\n"
        "if mode == 'fail': print('boom', file=sys.stderr); sys.exit(3)\n"
        "open(sys.argv[2], 'w').write('<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"100mm\" height=\"50mm\" "
        "viewBox=\"0 0 100 50\"><rect x=\"10\" y=\"10\" width=\"30\" height=\"20\"/><path d=\"M50 10 L90 10 L90 40 Z\"/></svg>')\n")
    empty = tmp_path / "emptybin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setenv("IYICAM_CDR_CONVERTER", f'"{sys.executable}" "{script}" {{input}} {{output}}')
    monkeypatch.setenv("FAKE_MODE", mode)
    f = tmp_path / "drawing.cdr"
    f.write_bytes(b"RIFF" + (64).to_bytes(4, "little") + b"CDRD" + b"\0" * 64)
    return f


def test_import_cdr_into_the_open_drawing(win, tmp_path, monkeypatch):
    f = _fake_converter(tmp_path, monkeypatch)
    ctrl = win.ctrl
    with ctrl.edit("layer"):
        cut = ctrl.project.add_layer("Cut")
    ctrl.layer_id = cut.id
    before = len(ctrl.sheet.vectors)
    objs = win.import_vectors(str(f), {"scale": 50.0, "text_to_curves": True, "center": False})
    assert len(objs) == 2 and len(ctrl.sheet.vectors) == before + 2
    assert {o.layer_id for o in objs} == {cut.id}                      # on the layer that was current, not the scratch one
    bb = BBox()
    for o in objs:
        bb = bb.union(o.bbox())
    assert (bb.width, bb.height) == pytest.approx((40.0, 15.0))      # 50 %
    assert sorted(ctrl.selection) == sorted(o.id for o in objs)
    assert "CorelDRAW X3" in win.statusBar().currentMessage()
    ctrl.undo()                                                        # one step takes all of it away
    assert len(ctrl.sheet.vectors) == before


def test_import_cdr_that_cannot_be_read_changes_nothing_and_says_why(win, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    f = _fake_converter(tmp_path, monkeypatch, "fail")
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a[2]))
    ctrl = win.ctrl
    before, could_undo = len(ctrl.sheet.vectors), ctrl.undo_stack.can_undo
    assert win.import_vectors(str(f), {"scale": 100.0, "center": False}) == []
    assert len(ctrl.sheet.vectors) == before
    assert len(warned) == 1 and "drawing.cdr could not be opened" in warned[0] and "boom" in warned[0]
    assert ctrl.undo_stack.can_undo == could_undo                      # nothing was recorded for it


def test_the_import_dialog_for_cdr_has_its_own_questions(win, tmp_path, monkeypatch):
    from iyicam.gui.dialogs import ImportDialog
    f = _fake_converter(tmp_path, monkeypatch)
    names = [p.name for p in ImportDialog(win.ctrl, str(f), win).params]
    assert names == ["scale", "center"]       # not "use the file's layers", not units: a CorelDRAW file has neither


def test_import_cdr_with_the_built_in_reader_needs_no_program(win, tmp_path, monkeypatch):
    """No converter on the computer at all: the drawing is read by iyiCAM itself, and ends up on the current layer."""
    import sys
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
    from cdr_builder import Builder
    empty = tmp_path / "emptybin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.delenv("IYICAM_CDR_CONVERTER", raising=False)
    b = Builder(1300, page=(8.0, 6.0))
    b.add_page([b.rect(2.0, 1.0, (0, 0, 0, 0), 0, (1, 0, 1.0, 0, 1, 0.5)), b.ellipse(1.0, 1.0, 0, 0, False, (1, 0, -2.0, 0, 1, -1.0)),
                b.text(0, 0)])
    f = tmp_path / "plain.cdr"
    b.save(f)
    from PySide6.QtWidgets import QMessageBox
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a[2]))
    objs = win.import_vectors(str(f), {"scale": 100.0, "center": False})
    assert len(objs) == 2 and "CorelDRAW X3 (builtin)" in win.statusBar().currentMessage()
    assert len(warned) == 1 and "Text was left out" in warned[0]            # the text is said to be left out
    win.ctrl.undo()
    assert not win.ctrl.sheet.vectors


def test_plate_dialog_makes_plates_of_any_shape(win):
    from iyicam.gui.dialogs import PlateDialog
    dlg = PlateDialog(win.ctrl, win)
    w = dlg.form.widgets
    w["shape"].setCurrentIndex(w["shape"].findData("circle"))
    w["diameter"].setValue(win.ctrl.units.to_display(600.0))
    w["quantity"].setValue(2)
    it = dlg.item()
    assert (round(it.width), round(it.height), it.quantity) == (600, 600, 2) and it.outline and not it.is_rect
    assert it.name.startswith("Circle")
    w["shape"].setCurrentIndex(w["shape"].findData("rect"))
    w["width"].setValue(win.ctrl.units.to_display(1000.0))
    w["height"].setValue(win.ctrl.units.to_display(2000.0))
    it = dlg.item()
    assert it.is_rect and (it.width, it.height) == (1000.0, 2000.0)


def test_plates_with_quantities_then_the_reserve_in_the_nesting_dialog(win):
    """3 plates of one size, 2 of another, and parts left over go on the reserve (new sheet) size, which is used last
    although it is smaller than one of the plates above."""
    from iyicam.core.stock import StockItem
    from iyicam.gui.dialogs import NestingDialog
    ctrl = win.ctrl
    ctrl.project.sheets[0].vectors = []
    ctrl.add_vectors([VectorObject([shapes.rectangle(0, 0, 480, 480)], ctrl.layer_id)])
    ctrl.set_stock([StockItem("A", 1000, 2000, None, 1, False), StockItem("B", 1500, 2000, None, 1, False)])
    nd = NestingDialog(ctrl, win)
    w = nd.form.widgets
    w["target"].setCurrentIndex(w["target"].findData("new"))
    w["width"].setValue(ctrl.units.to_display(1200.0))          # the reserve: bigger than A, smaller than B
    w["height"].setValue(ctrl.units.to_display(2400.0))
    w["plate_order"].setCurrentIndex(w["plate_order"].findData("listed"))
    w["iterations"].setValue(1)
    nd.qty[0].setValue(40)
    # the list is the order: B can be moved above A
    nd.stock_table.selectRow(1)
    nd._move_plate(-1)
    assert [it.name for it in ctrl.project.stock] == ["B", "A"]
    out = nd.run()
    assert out.unplaced == 0
    names = [sh.name for sh in out.sheets]
    assert names[:2] == ["B", "A"] and all(n.startswith("Reserve") for n in names[2:]) and len(names) > 2
    assert all((round(sh.width), round(sh.height)) == (1200, 2400) for sh in out.sheets[2:])
    ctrl.undo()
    # a limit on the reserve: what does not fit is reported
    nd = NestingDialog(ctrl, win)
    w = nd.form.widgets
    w["target"].setCurrentIndex(w["target"].findData("new"))
    w["width"].setValue(ctrl.units.to_display(1200.0))
    w["height"].setValue(ctrl.units.to_display(2400.0))
    w["reserve_quantity"].setValue(1)
    w["iterations"].setValue(1)
    nd.qty[0].setValue(120)
    out = nd.run()
    assert out.unplaced > 0 and len(out.sheets) == 3


# -- dragging a small selection, the handles switch, the arrow key step -----------------------------------------------
def _small_rect(win, w=20.0, h=12.0):
    ctrl = win.ctrl
    ctrl.settings.snap_objects = False
    ctrl.settings.snap_align = False
    ctrl.add_vectors([VectorObject([shapes.rectangle(100, 100, w, h)], ctrl.layer_id)])
    win.canvas.zoom_extents()
    QApplication.processEvents()
    return ctrl.sheet.vectors[-1]


def test_a_small_selected_rectangle_is_dragged_from_inside_or_its_edge_not_resized(win):
    cv = win.canvas
    o = _small_rect(win)
    r = cv.tool._screen_box()
    assert r.width() < cv.tool.SMALL                  # small on the screen: only the corner handles, outside the box
    hs = cv.tool._handles()
    assert set(hs) == {"nw", "ne", "se", "sw", "rot"}
    assert not any(r.contains(q) for k, q in hs.items())
    drag(cv, (110, 106), (160, 136))                 # from the empty middle
    bb = o.bbox()
    assert (bb.xmin, bb.ymin) == (pytest.approx(150, abs=1.5), pytest.approx(130, abs=1.5))
    assert (bb.width, bb.height) == (pytest.approx(20, abs=0.01), pytest.approx(12, abs=0.01))
    drag(cv, (160, 130), (180, 130))                 # from the middle of its bottom edge: moved, not resized
    bb = o.bbox()
    assert bb.xmin == pytest.approx(170, abs=1.5) and bb.width == pytest.approx(20, abs=0.01)


def test_resize_handles_can_be_switched_off_in_vectors_edit(win):
    cv, ctrl = win.canvas, win.ctrl
    o = _small_rect(win, 200.0, 120.0)
    assert set(cv.tool._handles()) >= {"n", "e", "s", "w"}          # big enough: middle handles too
    vec = next(a.menu() for a in win.menuBar().actions() if a.text().replace("&", "") == "Vectors")
    edit = next(a.menu() for a in vec.actions() if a.menu() and a.text().replace("&", "") == "Edit")
    act = next(a for a in edit.actions() if "Resize Handles" in a.text().replace("&", ""))
    act.trigger()
    assert ctrl.settings.resize_handles is False and cv.tool._handles() == {}
    QTest.mousePress(cv, Qt.LeftButton, Qt.NoModifier, at(cv, 300, 220))  # the corner itself: a drag, not a resize
    QTest.mouseMove(cv, at(cv, 320, 220))
    QTest.mouseRelease(cv, Qt.LeftButton, Qt.NoModifier, at(cv, 320, 220))
    QApplication.processEvents()
    bb = o.bbox()
    assert bb.width == pytest.approx(200, abs=0.01) and bb.xmin == pytest.approx(120, abs=1.5)
    act.trigger()
    assert ctrl.settings.resize_handles is True


def test_the_arrow_key_step_follows_the_zoom_or_is_fixed(win):
    from iyicam.gui.tools import nice_step, nudge_step
    cv, ctrl = win.canvas, win.ctrl
    o = _small_rect(win)
    ctrl.settings.nudge_mode = "auto"
    far = nudge_step(ctrl.settings, cv.px(1.0))
    x = o.bbox().xmin
    QTest.keyClick(cv, Qt.Key_Right)
    assert o.bbox().xmin - x == pytest.approx(far)
    assert far == nice_step(far) and far == pytest.approx(10 * cv.px(1.0), rel=0.6)   # a round number of about 10 px
    cv.scale *= 20                                                                     # much closer
    near = nudge_step(ctrl.settings, cv.px(1.0))
    assert near < far
    x = o.bbox().xmin
    QTest.keyClick(cv, Qt.Key_Right, Qt.ShiftModifier)
    assert o.bbox().xmin - x == pytest.approx(10 * near)
    win.nudge_actions[1.0].trigger()                                   # (from the menu, as a click does)
    x = o.bbox().xmin
    QTest.keyClick(cv, Qt.Key_Left)
    assert x - o.bbox().xmin == pytest.approx(1.0) and win.nudge_actions[1.0].isChecked()
    ctrl.settings.snap_grid, ctrl.settings.grid = True, 5.0          # snapping to the grid: the fixed step is the grid
    y = o.bbox().ymin
    QTest.keyClick(cv, Qt.Key_Up)
    assert o.bbox().ymin - y == pytest.approx(5.0)
    win.nudge_actions["auto"].trigger()
    assert ctrl.settings.nudge_mode == "auto" and win.nudge_actions["auto"].isChecked()


def test_nice_steps():
    from iyicam.gui.tools import nice_step
    assert [nice_step(v) for v in (0.0004, 0.013, 0.7, 1.4, 3.3, 7.5, 40.0, 5000.0)] == \
        [0.001, 0.01, 0.5, 1.0, 5.0, 10.0, 50.0, 1000.0]


def test_preferences_set_the_handles_and_the_step(win):
    from iyicam.gui.dialogs import PreferencesDialog
    ctrl = win.ctrl
    dlg = PreferencesDialog(ctrl, win)
    dlg.form.set_values({"resize_handles": False, "nudge_mode": "fixed", "nudge_step": 2.5})
    dlg.accept()
    s = ctrl.settings
    assert (s.resize_handles, s.nudge_mode, s.nudge_step) == (False, "fixed", pytest.approx(2.5))
    assert not win.handles_action.isChecked() and win.nudge_actions["custom"].isChecked()


def test_a_toolpath_that_makes_nothing_says_why_in_a_window(win, monkeypatch):
    # (a pocket with a cut depth of 0 drew nothing and said why for 10 s in the status bar only: it was missed)
    from PySide6.QtWidgets import QMessageBox
    from iyicam.gui.dialogs import ToolpathDialog
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a[2]))
    ctrl = win.ctrl
    ctrl.run_command(ctrl.registry.commands["create.rectangle"], {"width": 200, "height": 100, "radius": 0,
                                                                 "x": 300, "y": 200})
    ctrl.select([ctrl.sheet.vectors[-1].id])
    t = ToolpathDialog(ctrl, "pocket", None, win).toolpath()
    t.params.update(cut_depth=0.0, start_depth=0.0, strategy="raster", raster_dir="y")
    ctrl.add_toolpath(t)
    ctrl.recalculate()
    win._report(t.id)
    assert len(warned) == 1 and "no toolpath was made" in warned[0] and "Cut depth must be deeper" in warned[0]
    t.params["cut_depth"] = 1.0
    ctrl.recalculate()
    warned.clear()
    win._report(t.id)
    assert not warned and sum(len(r.toolpaths) for r in ctrl.results_for(t)) == 1
