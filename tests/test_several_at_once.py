"""Several layers, sheets and toolpaths selected and worked on together; layers left with nothing on them; files opened from outside."""
import json
import subprocess
import sys

import pytest

pytest.importorskip("PySide6.QtWidgets")
from gui_robot import rwin_gen  # noqa: E402
from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtGui import QContextMenuEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from iyicam.core import shapes  # noqa: E402
from iyicam.core.document import Project, Selection, ToolpathDef, VectorObject  # noqa: E402
from conftest import end_mill  # noqa: E402
from iyicam.gui import several  # noqa: E402


@pytest.fixture()
def win(tmp_path, monkeypatch):
    for w, robot in rwin_gen(tmp_path, monkeypatch):
        w.ctrl.settings.auto_recalculate = False
        w.robot = robot
        yield w


def layers(c, *names):
    """Layers with one circle each, on the sheet open."""
    made = []
    for k, n in enumerate(names):
        l = c.project.add_layer(n)
        c.sheet.vectors.append(VectorObject([shapes.circle((60 + 70 * k, 60), 20)], l.id))
        made.append(l)
    c.changed.emit()
    return made


def choose(tree, ids):
    tree.clearSelection()
    for it in tree.findItems("", Qt.MatchContains | Qt.MatchRecursive):
        if it.data(0, Qt.UserRole) in ids:
            it.setSelected(True)


def click(tree, it, mod=Qt.NoModifier):
    QTest.mouseClick(tree.viewport(), Qt.LeftButton, mod, tree.visualItemRect(it).center())
    QApplication.processEvents()


def test_moving_several_rows_keeps_them_together():
    assert several.shifted(list("abcde"), {"b", "c"}, -1) == list("bcade")
    assert several.shifted(list("abcde"), {"b", "d"}, 1) == list("acbed")
    assert several.shifted(list("abcde"), {"a", "c"}, -1) is None


def test_layers_are_coloured_grouped_moved_hidden_and_deleted_together(win, monkeypatch):
    c, lp = win.ctrl, win.layers_panel
    first = c.project.layers[0]
    a, b, d = layers(c, "A", "B", "D")
    choose(lp.tree, {a.id, b.id})
    assert lp.selected_ids() == [a.id, b.id]
    lp.move(1)
    assert [l.id for l in c.project.layers] == [first.id, d.id, a.id, b.id]
    assert lp.selected_ids() == [a.id, b.id]                     # (they stay selected)
    lp._set_state("visible", False)
    assert not a.visible and not b.visible and d.visible
    lp._set_state("visible", True)
    lp._set_group("X")
    assert (a.group, b.group, d.group) == ("X", "X", "")
    lp.select_layer()
    assert len(c.selection) == 2
    monkeypatch.setattr("iyicam.gui.panels.QMessageBox.question", lambda *a_, **k: __import__("PySide6.QtWidgets").QtWidgets.QMessageBox.No)
    lp.delete()
    assert [l.id for l in c.project.layers] == [first.id, d.id] and len(c.sheet.vectors) == 1
    c.undo()
    assert len(c.project.layers) == 4 and len(c.sheet.vectors) == 3


def test_the_box_of_a_selected_layer_is_that_of_all_the_selected(win):
    c, lp = win.ctrl, win.layers_panel
    a, b, d = layers(c, "A", "B", "D")
    choose(lp.tree, {a.id, d.id})
    it = next(i for i in lp.tree.findItems("", Qt.MatchContains | Qt.MatchRecursive) if i.data(0, Qt.UserRole) == a.id)
    it.setCheckState(2, Qt.Checked)
    assert a.locked and d.locked and not b.locked


def test_layers_dragged_with_their_heading_keep_their_group(win):
    c, lp = win.ctrl, win.layers_panel
    a, b, d = layers(c, "A", "B", "D")
    a.group = b.group = "X"
    c.changed.emit()
    lp.drop_layers(([a.id, b.id], {"X"}), (d.id, ""), "below")
    assert [l.name for l in c.project.layers][-3:] == ["D", "A", "B"] and a.group == b.group == "X"
    lp.drop_layers(([a.id, b.id], set()), (d.id, ""), "on")
    assert a.group == b.group == d.group != ""


def test_layers_left_empty_are_offered_together(win):
    c = win.ctrl
    a, b, d = layers(c, "A", "B", "D")
    t = ToolpathDef("cut", "profile", end_mill(6), {"through": True}, Selection("layers", [], [b.id]))
    c.project.toolpaths.append(t)
    seen = []

    def look(dlg):
        if isinstance(dlg, several.EmptyLayersDialog):
            seen.append((dlg.list.count(), dlg.chosen()))
    win.robot.hook = look
    c.select([v.id for v in c.sheet.vectors if v.layer_id in (a.id, b.id)])
    win.delete()
    assert seen == [(2, [a.id])]                       # (the one a toolpath cuts is listed, not ticked)
    assert c.project.layer(a.id) is None and c.project.layer(b.id) is not None and c.project.layer(d.id) is not None


def test_refused_the_layers_stay_and_it_can_be_switched_off(win):
    c = win.ctrl
    a, b = layers(c, "A", "B")
    win.robot.refuse = True
    win.robot.hook = lambda dlg: dlg.ask.setChecked(False) if isinstance(dlg, several.EmptyLayersDialog) else None
    c.select([v.id for v in c.sheet.vectors if v.layer_id == a.id])
    win.delete()
    assert c.project.layer(a.id) is not None
    n = len(win.robot.dialogs)
    c.select([v.id for v in c.sheet.vectors if v.layer_id == b.id])
    win.delete()
    assert len(win.robot.dialogs) == n and not c.sheet.vectors
    win.robot.refuse, win.robot.hook = False, None
    win.layers_panel.delete_empty()                    # (asked for: every empty layer)
    assert len(c.project.layers) == 1


def test_sheets_are_picked_with_ctrl_and_shift(win):
    c, sp = win.ctrl, win.sheets_panel
    for _ in range(4):
        c.project.add_sheet()
    c.sheet_changed.emit()
    win.show()
    sp.tree.resize(400, 400)
    rows = sp.sheet_items()
    ids = [s.id for s in c.project.sheets]
    click(sp.tree, rows[1])
    assert c.sheet_id == ids[1]
    click(sp.tree, sp.sheet_items()[3], Qt.ControlModifier)
    assert sorted(sp.selected_ids(), key=ids.index) == [ids[1], ids[3]] and c.sheet_id == ids[3]
    click(sp.tree, sp.sheet_items()[0])
    click(sp.tree, sp.sheet_items()[2], Qt.ShiftModifier)
    assert sorted(sp.selected_ids(), key=ids.index) == ids[:3]


def test_sheets_are_moved_copied_changed_and_deleted_together(win):
    c, sp = win.ctrl, win.sheets_panel
    for _ in range(3):
        c.project.add_sheet()
    c.sheet_changed.emit()
    a, b, d, e = list(c.project.sheets)
    c.set_sheet(b.id)
    choose(sp.tree, {b.id, d.id})
    sp.move(1)
    assert c.project.sheets == [a, e, b, d]
    assert set(sp.selected_ids()) == {b.id, d.id}
    win.robot.hook = lambda dlg: dlg.form.set_values({"set_size": True, "width": 900.0, "height": 500.0, "set_thickness": True,
                                                      "thickness": 5.0}) if isinstance(dlg, several.SeveralSheetsDialog) else None
    sp.properties()
    win.robot.hook = None
    assert [(s.width, s.height, s.thickness) for s in (b, d)] == [(900.0, 500.0, 5.0)] * 2 and a.width != 900.0
    sp.duplicate()
    assert len(c.project.sheets) == 6
    c.undo()
    c.set_sheet(c.project.sheets[2].id)
    choose(sp.tree, {s.id for s in c.project.sheets[2:]})
    sp.delete()
    assert [s.id for s in c.project.sheets] == [a.id, e.id] and c.sheet is not None
    choose(sp.tree, {a.id, e.id})
    c.set_sheet(a.id)
    choose(sp.tree, {a.id, e.id})
    sp.delete()
    assert len(c.project.sheets) == 1 and c.project.sheets[0].width == a.width


def test_toolpaths_are_moved_switched_and_set_together(win):
    c, tp = win.ctrl, win.toolpaths_panel
    (l,) = layers(c, "A")
    for n in "abcd":
        c.project.toolpaths.append(ToolpathDef(n, "profile", end_mill(6), {"through": True}, Selection("layers", [], [l.id])))
    c.toolpaths_changed.emit()
    t = {x.name: x for x in c.project.toolpaths}
    tp.select_ids([t["b"].id, t["c"].id])
    tp.move(-1)
    assert [x.name for x in c.project.toolpaths] == list("bcad")
    row = next(r for r in tp._rows() if r.data(0, Qt.UserRole) == t["b"].id)
    row.setCheckState(0, Qt.Unchecked)
    assert [x.enabled for x in c.project.toolpaths] == [False, False, True, True]
    QApplication.processEvents()
    tp.select_ids([t["b"].id, t["c"].id])
    win.robot.hook = lambda dlg: dlg.form.set_values({"set_feed_rate": True, "feed_rate": 4321.0}) \
        if isinstance(dlg, several.SeveralToolpathsDialog) else None
    tp.edit_several()
    assert [round(x.tool.feed_rate) == 4321 for x in c.project.toolpaths] == [True, True, False, False]
    c.undo()
    assert not any(round(x.tool.feed_rate) == 4321 for x in c.project.toolpaths)


def test_the_right_button_on_the_palette_opens_no_menu(win):
    from iyicam.gui.colours import PaletteBar
    bar = win.findChild(PaletteBar)
    ev = QContextMenuEvent(QContextMenuEvent.Mouse, QPoint(10, 30), bar.mapToGlobal(QPoint(10, 30)))
    QApplication.sendEvent(bar, ev)
    assert ev.isAccepted()


def test_a_file_opened_from_outside_comes_to_the_window_that_is_open(win, tmp_path):
    from iyicam.gui.handover import Receiver, hand_over
    p = Project()
    p.name = "dışarıdan"
    file = tmp_path / "dışarıdan gelen.icam"
    p.save(file)
    assert hand_over([str(file)], 300) is False        # (nobody is there yet)
    rec = Receiver(win)
    code = ("import sys, json; from iyicam.gui.handover import hand_over; "
            "print(json.dumps(hand_over([sys.argv[1]])))")
    sub = subprocess.Popen([sys.executable, "-c", code, str(file)], stdout=subprocess.PIPE, text=True)
    for _ in range(400):
        QApplication.processEvents()
        QTest.qWait(25)
        if sub.poll() is not None and win.ctrl.project.path:
            break
    assert json.loads(sub.communicate()[0]) is True
    assert win.ctrl.title.startswith("dışarıdan gelen")
    dlg = QDialog(win)                                  # (a window waits for an answer: the file waits for it)
    dlg.setModal(True)
    dlg.show()
    n = len(win.documents())
    rec.waiting = [str(tmp_path / "x.icam")]
    p.save(tmp_path / "x.icam")
    rec._open()
    assert len(win.documents()) == n and rec.timer.isActive()
    dlg.close()
    rec._open()
    assert win.ctrl.title.startswith("x") and not rec.waiting
