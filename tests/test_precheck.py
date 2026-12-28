"""The list of checks shown before the G-code is saved."""
import copy

import pytest

from conftest import add_tp, end_mill, make_project
from iyicam.builtins import ensure_registered
from iyicam.cam import precheck
from iyicam.cam.job import compute_all, sheet_toolpaths
from iyicam.core import shapes
from iyicam.core.registry import REGISTRY
from iyicam.post.engine import PostProcessor

ensure_registered(REGISTRY)
MACH3 = REGISTRY.posts["mach3"]


def job(*specs, size=(600, 300)):
    """``(x, tool diameter, tool number, depth)`` for each part: a rectangle 50 x 40 cut round its outside."""
    p, s, objs = make_project([[shapes.rectangle(x, 20, 50, 40)] for x, *_ in specs], size=size)
    for (x, d, n, depth), o in zip(specs, objs):
        add_tp(p, "profile", end_mill(d, number=n), {"cut_depth": depth, "through": False}, [o])
    return p, s, sheet_toolpaths(p, compute_all(p, REGISTRY), s)


def level(checks, kind):
    return {c.level for c in checks if c.kind == kind}


def test_a_job_that_is_right_is_green_all_over():
    p, s, tps = job((20, 6.0, 1, 3.0), (120, 6.0, 1, 3.0))
    got = precheck.run(p, MACH3, [tps], [(s, tps)])
    assert precheck.worst(got) == "ok" and [c.kind for c in got] == ["tools", "flutes", "outside", "layers", "stale"]


def test_tools_by_hand_and_by_the_machine():
    p, s, tps = job((20, 4.0, 1, 3.0), (120, 6.0, 1, 3.0))
    got = precheck.run(p, MACH3, [tps], [(s, tps)])
    assert got[0].kind == "tools" and got[0].level == "wrong" and "T1" in got[0].text
    # a file for each toolpath (the tool changed by hand between two files): right as it is
    assert level(precheck.run(p, MACH3, [[t] for t in tps], [(s, tps)]), "tools") == {"ok"}
    # numbers of their own (a machine that changes its tools): right, and it says that the tool is changed
    p, s, tps = job((20, 4.0, 1, 3.0), (120, 6.0, 2, 3.0))
    ok = next(c for c in precheck.run(p, MACH3, [tps], [(s, tps)]) if c.kind == "tools")
    assert ok.level == "ok" and "1 time" in ok.text
    d = copy.deepcopy(MACH3.definition)
    d["options"]["split_by_tool"] = True
    ok = next(c for c in precheck.run(p, PostProcessor(d), [tps], [(s, tps)]) if c.kind == "tools")
    assert ok.level == "ok" and ok.text == "One tool in every file"


def test_a_cut_deeper_than_the_flutes_is_shown_once():
    p, s, tps = job((20, 6.0, 1, 17.0))
    tps[0].tool.flute_length = 12.0
    got = [c for c in precheck.run(p, MACH3, [tps], [(s, tps), (s, tps)]) if c.kind == "flutes"]
    assert len(got) == 1 and got[0].level == "look" and "17.00 mm" in got[0].text and got[0].def_id == tps[0].def_id


@pytest.mark.parametrize("x,want", [(20, "ok"), (0, "look"), (-40, "wrong"), (590, "wrong")])
def test_a_cut_outside_the_sheet(x, want):
    p, s, tps = job((x, 6.0, 1, 3.0))
    assert level(precheck.run(p, MACH3, [tps], [(s, tps)]), "outside") == {want}


def test_what_changed_and_what_cuts_nothing():
    p, s, tps = job((20, 6.0, 1, 3.0))
    got = precheck.run(p, MACH3, [tps], [(s, tps)], stale=[("Kesim", "1")], empty=[("Boş", "it cuts nothing", "2")])
    assert [(c.kind, c.level) for c in got[:2]] == [("stale", "look"), ("empty", "look")]
    assert "Kesim" in got[0].text and "Boş" in got[1].text
    assert precheck.run(p, MACH3, [], [])[0].kind == "stale"             # (nothing ticked: nothing to say about tools)


@pytest.fixture
def window(tmp_path, monkeypatch):
    """Save G-code with two toolpaths (4 and 6 mm, both T1) ticked; the questions asked are kept, answered with ``answer``."""
    pytest.importorskip("PySide6.QtWidgets")
    from gui_robot import rwin_gen
    from iyicam.core.document import Selection, ToolpathDef, VectorObject
    from iyicam.gui import dialogs
    gen = rwin_gen(tmp_path, monkeypatch)
    win, _ = next(gen)
    c = win.ctrl
    for k, d in enumerate((4.0, 6.0)):
        v = VectorObject([shapes.rectangle(20 + 90 * k, 20, 50, 40)], c.layer_id)
        c.add_vectors([v], "x")
        c.project.toolpaths.append(ToolpathDef(f"p{k}", "profile", end_mill(d, number=1), {"cut_depth": 3.0, "through": False},
                                               Selection("vectors", [v.id])))
    c.recalculate()
    asked = []
    B = dialogs.QMessageBox
    answer = {"is": B.No}
    monkeypatch.setattr(B, "question", staticmethod(lambda *a, **k: asked.append(a[2]) or answer["is"]))
    monkeypatch.setattr(B, "information", staticmethod(lambda *a, **k: B.Ok))
    dlg = dialogs.ExportDialog(c, win)
    dlg.folder.setText(str(tmp_path / "out"))
    dlg._tick(lambda t: t.enabled)
    dlg.preview()
    yield dlg, asked, answer, tmp_path / "out"
    next(gen, None)


def test_the_save_window_shows_the_list_and_asks_when_something_is_wrong(window):
    from PySide6.QtWidgets import QMessageBox
    dlg, asked, answer, out = window
    assert dlg.checks.isVisibleTo(dlg) and dlg.checks.level() == "wrong" and len(dlg.checks.rows) == 5
    assert not dlg._save() and len(asked) == 1 and "T1" in asked[0] and not out.exists()       # (No: nothing is written)
    answer["is"] = QMessageBox.Yes
    assert dlg._save() and list(out.rglob("*.*"))                                               # (the person's word goes)


def test_a_file_per_toolpath_is_saved_without_a_question(window):
    dlg, asked, _answer, out = window
    dlg.per_toolpath.setChecked(True)
    dlg.preview()
    assert dlg.checks.level() == "ok"
    assert len(dlg._save()) == 2 and not asked
    dlg._tick(lambda t: False)
    dlg.preview()
    assert not dlg.checks.isVisibleTo(dlg)


def test_every_line_is_in_turkish(window):
    from iyicam import i18n
    dlg, _asked, _answer, _out = window
    c = precheck.Check
    p, s, tps = job((20, 6.0, 1, 17.0), (-40, 8.0, 2, 3.0))
    tps[0].tool.flute_length = 12.0
    good = job((20, 6.0, 1, 3.0))
    lines = [x.text for x in precheck.run(p, MACH3, [tps], [(s, tps)], [("a", "1")], [("b", "it cuts nothing", "2")])]
    lines += [x.text for x in precheck.run(good[0], MACH3, [good[2]], [(good[1], good[2])])] + [dlg.checks.checks[0].text]
    for places in ([(97.0, 150.0)], [(30.0, 30.0)]):
        ps, ss, ts = with_screws(places)
        ps.toolpaths = ps.toolpaths[:1]
        ss.vectors.append(ss.vectors[0].copy() if hasattr(ss.vectors[0], "copy") else copy.deepcopy(ss.vectors[0]))
        ss.vectors[-1].id = "loose"
        lines += [x.text for x in precheck.run(ps, MACH3, [[t] for t in ts], [(ss, ts)])]
    assert any("without a toolpath" in x for x in lines) and any("over 1 screw" in x for x in lines)
    before = i18n.language()
    try:
        i18n.set_language("tr")
        heads = []
        for checks in ([c("tools", "wrong", "x"), c("stale", "look", "y")], [c("stale", "look", "y")], [c("stale", "ok", "y")]):
            dlg.checks.show_checks(checks)
            heads.append(i18n.tr(dlg.checks.head.text()))
        assert all("Kesmeden önce kontrol" in h for h in heads), heads
        assert [x for x in lines if i18n.tr(x) == x] == []
        assert not [x for x in map(i18n.tr, lines) if " the " in x or "cuts" in x]
    finally:
        i18n.set_language(before)


def with_screws(places, d=6.0, drill=True):
    from iyicam.core.document import Layer, VectorObject
    from iyicam.nesting import plate_holes
    p, s, objs = make_project([[shapes.rectangle(100, 100, 200, 100)]], size=(600, 300))
    add_tp(p, "profile", end_mill(d), {"cut_depth": 3.0, "through": False}, objs)          # (outside: the tool's middle is d / 2 off)
    la = Layer(plate_holes.LAYER)
    p.layers.append(la)
    holes = [VectorObject([shapes.circle(at, 2.0)], la.id) for at in places]
    s.vectors += holes
    if drill:
        add_tp(p, "drill", end_mill(4.0, number=1), {"through": True}, holes)
    return p, s, sheet_toolpaths(p, compute_all(p, REGISTRY), s)


def test_a_cut_over_a_screw_hole():
    # the tool cuts from x = 94 to 100 beside the part: a hole at 97 is in it, one at 91.9 is just beside it (radius 2)
    p, s, tps = with_screws([(97.0, 150.0), (91.9, 150.0), (30.0, 30.0)])
    assert len(tps) == 2
    got = [c for c in precheck.run(p, MACH3, [[t] for t in tps], [(s, tps)]) if c.kind == "screws"]
    assert len(got) == 1 and got[0].level == "wrong" and "over 1 screw hole" in got[0].text and got[0].def_id == p.toolpaths[0].id
    p, s, tps = with_screws([(92.1, 150.0), (150.0, 208.0 - 0.1)], drill=False)            # (just inside; no toolpath drills them)
    got = [c for c in precheck.run(p, MACH3, [tps], [(s, tps)]) if c.kind == "screws"]
    assert len(got) == 1 and "over 2 screw hole" in got[0].text


def test_screw_holes_beside_the_cuts_are_green_and_no_holes_say_nothing():
    p, s, tps = with_screws([(91.9, 150.0), (30.0, 30.0)])
    assert level(precheck.run(p, MACH3, [[t] for t in tps], [(s, tps)]), "screws") == {"ok"}
    p, s, tps = job((20, 6.0, 1, 3.0))
    assert level(precheck.run(p, MACH3, [tps], [(s, tps)]), "screws") == set()


def test_a_cut_in_a_drawing_measured_from_the_bottom_sees_the_screws_too():
    p, s, _ = with_screws([(97.0, 150.0), (30.0, 30.0)])
    p.material.z_zero = "bottom"
    tps = sheet_toolpaths(p, compute_all(p, REGISTRY), s)
    assert level(precheck.run(p, MACH3, [[t] for t in tps], [(s, tps)]), "screws") == {"wrong"}


def test_vectors_that_no_toolpath_takes():
    from iyicam.core.document import Layer, VectorObject
    from iyicam.nesting import plate_holes
    p, s, tps = job((20, 6.0, 1, 3.0))
    logo, hidden, screws = Layer("Logo"), Layer("Gizli", visible=False), Layer(plate_holes.LAYER)
    p.layers += [logo, hidden, screws]
    for la, n in ((logo, 3), (hidden, 1), (screws, 2)):
        s.vectors += [VectorObject([shapes.circle((200 + 20 * k, 200), 4)], la.id) for k in range(n)]

    def said():
        return [c.text for c in precheck.run(p, MACH3, [tps], [(s, tps)]) if c.kind == "layers" and c.level == "look"]
    assert len(said()) == 1 and "Logo: 3 vector" in said()[0]          # (not the hidden layer, not the screws)
    # one of the three gets a toolpath, switched off or not
    add_tp(p, "profile", end_mill(6.0), {}, [next(v for v in s.vectors if v.layer_id == logo.id)]).enabled = False
    assert "Logo: 2 vector" in said()[0]
    p.metadata[precheck.NOT_CUT] = [logo.id]
    assert said() == []
    s.vectors.append(VectorObject([shapes.circle((300, 100), 4)], p.layers[0].id))          # (another layer is still asked about)
    assert len(said()) == 1 and "1 vector" in said()[0]
    p.metadata[precheck.NOT_CUT] = "damaged"
    assert len(said()) == 2


def test_a_layer_is_left_out_on_purpose_from_the_window(window, tmp_path):
    from iyicam.core.document import Layer, Project, VectorObject
    dlg, _asked, _answer, _out = window
    c = dlg.ctrl
    assert not dlg.checks.not_cut.isVisibleTo(dlg)
    c.project.layers.append(la := Layer("Kılavuz & ölçü"))
    c.add_vectors([VectorObject([shapes.circle((300, 200), 9)], la.id)], "x")
    dlg.preview()

    def asked_about():
        return [x for x in dlg.checks.checks if x.kind == "layers" and x.level == "look"]
    act = dlg.checks.not_cut.menu().actions()
    assert len(asked_about()) == 1 and dlg.checks.not_cut.isVisibleTo(dlg) and len(act) == 1 and not act[0].isChecked()
    act[0].trigger()
    dlg.preview()
    assert not asked_about() and dlg.checks.not_cut.menu().actions()[0].isChecked() and c.dirty          # (it can be taken back)
    c.save_project(tmp_path / "a.icam")
    assert precheck.left_on_purpose(Project.load(tmp_path / "a.icam")) == {la.id}
    dlg.checks.not_cut.menu().actions()[0].trigger()
    dlg.preview()
    assert len(asked_about()) == 1


@pytest.mark.parametrize("frame,asked", [
    ((0, 0, 600, 300), False), ((0, 0, 400, 300), False), ((200, 0, 400, 300), True),      # (the material; a plate; nothing cut in it)
    ((10, 10, 580, 280), True),                                                            # (a sign whose outline was forgotten)
    ((700, 20, 50, 40), False), ((20, 340, 50, 40), False), ((580, 20, 50, 40), True)])    # (beside the sheet; partly on it)
def test_the_frame_of_the_material_and_what_lies_beside_it_are_not_asked_about(frame, asked):
    from iyicam.core.document import VectorObject
    p, s, _tps = job((20, 6.0, 1, 3.0), (120, 6.0, 1, 3.0))
    s.vectors.append(VectorObject([shapes.rectangle(*frame)], p.layers[0].id))
    assert bool(precheck.not_cut(p, [s])) == asked


def test_a_row_shows_the_place_in_the_drawing(window):
    from iyicam.core.document import Layer, VectorObject
    dlg, _asked, _answer, _out = window
    c, canvas = dlg.ctrl, dlg.parent().canvas
    c.project.layers.append(la := Layer("Logo"))
    s2 = c.project.add_sheet("Plaka 2", 600, 400)
    s2.vectors.append(VectorObject([shapes.rectangle(400, 300, 20, 10)], la.id))
    first = c.sheet
    c.set_sheet(s2.id)                                               # (cut there too: its layers are looked at)
    s2.vectors.append(cut := VectorObject([shapes.rectangle(20, 20, 30, 30)], c.project.layers[0].id))
    t = c.project.toolpaths[0]
    t.selection.vector_ids.append(cut.id)
    c.recalculate()
    c.set_sheet(first.id)
    dlg.preview()
    row = next(r for r in dlg.checks.rows if r.check.layer_id == la.id)
    assert row.has_place and not next(r for r in dlg.checks.rows if r.check.kind == "tools").has_place
    row.clicked.emit()
    assert c.sheet is s2 and c.selection == [s2.vectors[0].id]
    p = canvas.world_to_screen(410, 305)
    assert 0 < p.x() < canvas.width() and 0 < p.y() < canvas.height() and canvas.scale > 2
    # pressed with the mouse, on its text as well
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    c.select([])
    dlg.show()
    row = next(r for r in dlg.checks.rows if r.check.layer_id == la.id)
    QTest.mouseClick(row.text, Qt.LeftButton)
    assert c.selection == [s2.vectors[0].id]


def test_the_place_is_shown_beside_the_window(window):
    from PySide6.QtCore import QRect
    from iyicam.core.geom import BBox
    canvas = window[0].parent().canvas
    W, H = canvas.width(), canvas.height()
    for covered, free in ((QRect(W // 2, 0, W, H), (0, W // 2)), (QRect(-50, 0, W // 2, H), (W // 2 - 52, W)), (QRect(-900, 0, 800, H), (0, W)),
                          (QRect(0, 0, W, H), (0, W))):
        canvas.zoom_beside(BBox(100, 100, 300, 160), covered)
        a, b = canvas.world_to_screen(100, 100), canvas.world_to_screen(300, 160)
        assert free[0] <= a.x() < b.x() <= free[1] and 0 <= b.y() < a.y() <= H, (covered, a, b)


def test_places_of_the_other_checks():
    p, s, tps = with_screws([(97.0, 150.0), (30.0, 30.0)])
    got = precheck.run(p, MACH3, [[t] for t in tps], [(s, tps)], [("x", p.toolpaths[0].id)], [("y", "it cuts nothing", "gone")])
    by = {(c.kind, c.level): c for c in got}
    sheet, ids, box = precheck.place_of(p, by["screws", "wrong"])
    assert sheet is s and ids == [s.vectors[1].id] and box == pytest.approx((95, 148, 99, 152))
    sheet, ids, box = precheck.place_of(p, by["stale", "look"])
    assert sheet is s and ids == [s.vectors[0].id] and box == pytest.approx((100, 100, 300, 200))
    assert precheck.place_of(p, by["empty", "look"]) is None and precheck.place_of(p, by["layers", "ok"]) is None


def press(dlg, kind, n=0):
    b = next(r for r in dlg.checks.rows if r.check.kind == kind and r.button is not None).button
    b.menu().actions()[n].trigger() if b.menu() is not None else b.click()
    dlg.preview()


def test_fix_a_file_for_each_toolpath(window):
    dlg, asked, _answer, _out = window
    press(dlg, "tools", 0)
    assert dlg.per_toolpath.isChecked() and dlg.checks.level() == "ok" and len(dlg._save()) == 2 and not asked


def test_fix_numbers_of_their_own(window, monkeypatch):
    from iyicam.gui import precheck_view as V
    dlg, _asked, _answer, _out = window
    c, said = dlg.ctrl, []
    # a third toolpath, not ticked, cut with the same 6 mm tool: it takes the number too
    t = copy.deepcopy(c.project.toolpaths[1])
    t.id = t.name = "third"
    c.add_toolpath(t)
    dlg.side_toolpaths = list(c.project.toolpaths)
    monkeypatch.setattr(V.QMessageBox, "warning", staticmethod(lambda *a, **k: said.append(a[2])))
    seen = []

    def run(d):
        seen.append(d.numbers())
        d.spins[1].setValue(1)
        d.accept()
        assert said and not d.result()                                # (two tools with one number are not taken)
        d.spins[1].setValue(7)
        d.accept()
        return d.result()
    monkeypatch.setattr(V.ToolNumbersDialog, "exec", run)
    before = {k: r for k, r in c.results.items()}
    press(dlg, "tools", 1)
    assert seen == [[1, 2]] and [x.tool.number for x in c.project.toolpaths] == [1, 7, 7]
    assert [x.text for x in dlg.checks.wrong()] == [] and "T7" in dlg.list.item(1).text() and not c.stale_ids - {"third"}
    assert before.keys() <= c.results.keys() and "T7" in dlg.text.toPlainText()


def test_own_numbers():
    tools = [end_mill(4, number=1), end_mill(6, number=1), end_mill(8, number=2), end_mill(10, number=0)]
    assert precheck.own_numbers(tools) == [1, 3, 2, 4] and precheck.own_numbers(tools, {3, 5}) == [1, 4, 2, 6]


def test_fix_calculate_again_and_not_meant_to_be_cut(window):
    from iyicam.core.document import Layer, VectorObject
    dlg, _asked, _answer, _out = window
    c = dlg.ctrl
    c.project.layers.append(la := Layer("Logo"))
    c.add_vectors([VectorObject([shapes.circle((300, 200), 9)], la.id)], "x")
    with c.edit("deeper"):
        c.project.toolpaths[0].params["cut_depth"] = 5.0
    dlg.preview()
    assert {k: [x.level for x in dlg.checks.checks if x.kind == k] for k in ("stale", "layers")} == {"stale": ["look"], "layers": ["look"]}
    press(dlg, "stale")
    assert not c.stale_ids and "Z-5" in dlg.text.toPlainText()
    press(dlg, "layers")
    assert precheck.left_on_purpose(c.project) == {la.id} and all(x.level == "ok" for x in dlg.checks.checks if x.kind in ("stale", "layers"))


@pytest.mark.parametrize("yes", [True, False])
def test_numbers_of_toolpaths_that_are_old_ask_for_the_calculation(window, monkeypatch, yes):
    from PySide6.QtWidgets import QMessageBox
    from iyicam.gui import precheck_view as V
    dlg, asked, answer, _out = window
    c = dlg.ctrl
    with c.edit("deeper"):
        c.project.toolpaths[1].params["cut_depth"] = 5.0
    dlg.preview()
    monkeypatch.setattr(V.ToolNumbersDialog, "exec", lambda d: 1)
    answer["is"] = QMessageBox.Yes if yes else QMessageBox.No
    press(dlg, "tools", 1)
    assert len(asked) == 1 and "Calculate them now?" in asked[0]
    assert (dlg.checks.level() == "ok") == yes and bool(c.stale_ids) != yes and ("Z-5" in dlg.text.toPlainText()) == yes


def test_the_service_gives_the_list_with_the_files():
    from iyicam.service.ops import op_gcode
    p, s, _tps = with_screws([(97.0, 150.0), (30.0, 30.0)])
    p.toolpaths[1].tool.number = p.toolpaths[0].tool.number = 1             # (6 mm and 4 mm, both T1)
    got = op_gcode({"project": p.to_dict(), "post": "mach3"})
    by = {c["kind"]: c for c in got["checks"]}
    assert got["ok"] and by["tools"]["level"] == by["screws"]["level"] == "wrong" and by["tools"]["place"] is None
    assert by["screws"]["place"] == {"sheet": s.id, "vectors": [s.vectors[1].id], "box": pytest.approx([95, 148, 99, 152])}
    assert [(t["number"], t["toolpaths"]) for t in got["tools"]] == [(1, [p.toolpaths[0].id]), (2, [p.toolpaths[1].id])]
    # a file for each toolpath, or the numbers it proposes: right
    per = op_gcode({"project": p.to_dict(), "post": "mach3", "per_toolpath": True})
    assert next(c for c in per["checks"] if c["kind"] == "tools")["level"] == "ok" and per["tools"] == []
    p.toolpaths[1].tool.number = 2
    assert next(c for c in op_gcode({"project": p.to_dict(), "post": "mach3"})["checks"] if c["kind"] == "tools")["level"] == "ok"
    import json
    json.dumps(got)


def drilled_part():
    """A part cut out first, then the hole in it: in this order the part lies loose when it is drilled."""
    p, s, objs = make_project([[shapes.rectangle(20, 20, 80, 80)], [shapes.circle((60, 60), 4)]], size=(200, 200))
    cut = add_tp(p, "profile", end_mill(6), {"through": True}, objs[:1])
    hole = add_tp(p, "drill", end_mill(5, type="drill", flute_length=60), {"cut_depth": 10}, objs[1:])
    return p, s, cut, hole


def test_a_hole_drilled_after_its_part_is_cut_out_is_said_by_the_order_of_the_files():
    p, s, cut, hole = drilled_part()
    a, b = sheet_toolpaths(p, compute_all(p, REGISTRY), s)
    got = [c for c in precheck.run(p, MACH3, [[a, b]], [(s, [a, b])]) if c.kind == "order"]
    assert len(got) == 1 and got[0].level == "look" and got[0].def_id == hole.id and "cut free" in got[0].text
    assert precheck.place_of(p, got[0])[0] is s
    assert not [c for c in precheck.run(p, MACH3, [[b, a]], [(s, [b, a])]) if c.kind == "order"]
    from iyicam import i18n
    try:
        i18n.set_language("tr")
        assert "serbest bırakılmış" in i18n.tr(got[0].text)
    finally:
        i18n.set_language("en")


def test_the_warning_follows_when_the_toolpaths_are_put_in_another_order():
    from PySide6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication([])
    from iyicam.gui.controller import Controller
    from iyicam.gui.settings import Settings
    p, s, cut, hole = drilled_part()
    c = Controller(REGISTRY, Settings())
    c.project = p
    c.results = compute_all(p, REGISTRY)

    def warned():
        return any("already cut free" in w for w in c.results[(hole.id, s.id)].warnings)
    assert warned()
    assert c.set_toolpath_order([hole.id, cut.id]) and not warned()
    c.move_toolpath(hole.id, 1)
    assert warned()
    c.undo()
    assert not warned()


def test_a_sheet_with_parts_and_no_toolpath_is_said():
    """(a sheet a nesting added is in no file: the list said everything has a toolpath)"""
    p, s, tps = job((20, 6.0, 1, 3.0))
    b = p.add_sheet("Reserve 1", 600, 300)
    b.vectors.append(s.vectors[0].copy())

    def said():
        return [c for c in precheck.run(p, MACH3, [tps], [(s, tps)]) if c.kind == "layers" and c.level == "look"]
    got = said()
    assert len(got) == 1 and "Reserve 1" in got[0].text and got[0].vectors == [b.vectors[0].id]
    assert precheck.place_of(p, got[0])[0] is b
    from iyicam import i18n
    try:
        i18n.set_language("tr")
        assert i18n.tr(got[0].text) == "Reserve 1 üzerinde takım yolu yok: oradaki 1 vektör kesilmiyor"
    finally:
        i18n.set_language("en")
    b.group = "Another job"                                              # (not beside what is saved)
    assert not said()
    b.group = s.group
    p.metadata[precheck.NOT_CUT] = [b.vectors[0].layer_id]               # (said not to be cut)
    assert not said()
    del p.metadata[precheck.NOT_CUT]
    add_tp(p, "profile", end_mill(6), {"through": True}, b.vectors).enabled = False      # (it has one, not saved now)
    assert not said()


def two(gap, second=None, apart=True):
    """Two parts ``gap`` mm apart, each in a toolpath of its own with a 4 mm tool; what the check of the parts says."""
    p, s, objs = make_project([[shapes.rectangle(20, 20, 100, 100)], [second or shapes.rectangle(120 + gap, 20, 100, 100)]], size=(400, 300))
    a = add_tp(p, "profile", end_mill(4), {"through": True, "side": "outside"}, objs[:1])
    b = add_tp(p, "profile", end_mill(4), {"through": True, "side": "outside"}, objs[1:])
    return p, s, a, b, objs


def parts_of(p, s):
    tps = sheet_toolpaths(p, compute_all(p, REGISTRY), s)
    return [c for c in precheck.run(p, MACH3, [tps], [(s, tps)]) if c.kind == "parts"]


def test_a_cut_that_goes_into_the_part_of_another_toolpath_is_said():
    p, s, a, b, objs = two(3.0)
    got = parts_of(p, s)
    assert [(c.level, c.def_id, c.vectors) for c in got] == [("wrong", a.id, [objs[1].id]), ("wrong", b.id, [objs[0].id])]
    b.params["allowance"] = -2.0                            # (the second is cut on its line: it reaches 2 mm, not the first)
    assert [c.def_id for c in parts_of(p, s)] == [a.id]
    p, s, *_ = two(4.0)
    assert parts_of(p, s) == []


def test_what_is_drawn_in_a_part_is_no_neighbour_but_a_part_in_a_hole_is():
    p, s, *_ = two(0, shapes.rectangle(50, 50, 20, 20))      # (raised letters on a part)
    assert parts_of(p, s) == []
    p, s, objs = make_project([[shapes.rectangle(20, 20, 200, 200)], [shapes.rectangle(60, 60, 100, 100)],
                               [shapes.rectangle(63, 63, 40, 40)]], size=(400, 300))
    hole = add_tp(p, "profile", end_mill(4), {"through": True, "side": "inside"}, objs[1:2])
    inner = add_tp(p, "profile", end_mill(4), {"through": True, "side": "outside"}, objs[2:])
    add_tp(p, "profile", end_mill(4), {"through": True, "side": "outside"}, objs[:1])
    got = parts_of(p, s)
    assert [(c.def_id, c.vectors) for c in got] == [(hole.id, [objs[2].id])]
    inner.enabled = False
    assert parts_of(p, s) == [] or all(c.def_id != inner.id for c in parts_of(p, s))


def test_the_same_part_cut_in_two_steps_is_no_neighbour():
    p, s, a, b, objs = two(50.0)
    b.selection = a.selection
    b.params["allowance"] = 1.0
    assert parts_of(p, s) == []


def test_a_file_for_each_tool_when_the_tools_have_one_number():
    d = copy.deepcopy(MACH3.definition)
    d.setdefault("options", {})["split_by_tool"] = True
    p, s, tps = job((20, 4.0, 1, 3.0), (120, 6.0, 1, 3.0))
    post = PostProcessor(d)
    from iyicam.post.export import post_toolpaths, same_number_tools, tool_groups
    assert len(tool_groups(post, tps)) == 2 and len(post_toolpaths(p, s, tps, post, "x")) == 2
    assert same_number_tools(tps, post) == []


def kinds(p, s, kind):
    tps = sheet_toolpaths(p, compute_all(p, REGISTRY), s)
    return [(c.level, c.text) for c in precheck.run(p, MACH3, [tps], [(s, tps)]) if c.kind == kind]


@pytest.mark.parametrize("op", ["profile", "drill"])
def test_a_cut_into_the_table_is_said(op):
    p, s, objs = make_project([[shapes.circle((100, 100), 3 if op == "drill" else 30)]], size=(300, 200), thickness=3.0)
    t = add_tp(p, op, end_mill(4), {"through": False, "cut_depth": 7.0}, objs)
    got = kinds(p, s, "deep")
    assert len(got) == 1 and got[0][0] == "wrong" and "4.00 mm below" in got[0][1] and "3 mm thick" in got[0][1]
    t.params["cut_depth"] = 3.5                              # (a little deeper, to come free)
    assert kinds(p, s, "deep") == []


def test_a_cut_beyond_the_outline_of_a_leftover_is_said():
    p, s, objs = make_project([[shapes.rectangle(200, 150, 50, 30)]], size=(300, 200), thickness=3.0)
    add_tp(p, "profile", end_mill(4), {"through": True, "side": "outside"}, objs)
    assert kinds(p, s, "outside") == [("ok", "Every cut is on the sheet")]
    s.outline = [[(0, 0), (300, 0), (300, 60), (120, 60), (120, 200), (0, 200)]]
    got = kinds(p, s, "outside")
    assert len(got) == 1 and got[0][0] == "wrong" and "outline of the plate" in got[0][1]


@pytest.mark.parametrize("ends", [(40, 210), (90, 160)])
def test_a_groove_across_a_part_that_is_already_cut_out_is_said(ends):
    """(the fold line of a panel, drawn a little longer than it: only the ends of the cut were looked at, and they are beside it)"""
    p, s, objs = make_project([[shapes.rectangle(50, 50, 150, 100)], [shapes.polyline([(ends[0], 100), (ends[1], 100)])]],
                              size=(300, 200), thickness=3.0)
    out = add_tp(p, "profile", end_mill(4), {"through": True, "side": "outside"}, objs[:1])
    groove = add_tp(p, "profile", end_mill(4), {"through": False, "cut_depth": 1.0, "side": "on"}, objs[1:])
    out.name, groove.name = "outline", "groove"
    got = kinds(p, s, "order")
    assert len(got) == 1 and "groove cuts inside parts that 'outline'" in got[0][1]
    p.toolpaths = [groove, out]
    assert not [t for _l, t in kinds(p, s, "order") if "already cut free" in t]
