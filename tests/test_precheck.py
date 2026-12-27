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
    got = precheck.run(p, MACH3, [tps], [(s, tps)], stale=["Kesim"], empty=[("Boş", "it cuts nothing")])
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
    assert dlg.checks.isVisibleTo(dlg) and dlg.checks.level() == "wrong" and dlg.checks.rows.count() == 5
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
    lines = [x.text for x in precheck.run(p, MACH3, [tps], [(s, tps)], ["a"], [("b", "it cuts nothing")])]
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
