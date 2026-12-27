"""The toolpaths proposed for a new drawing are those most jobs of before had in a plate as thick; made only when asked for."""
import copy
import os

import pytest

from iyicam.cam import jobhistory as H
from iyicam.core import shapes
from iyicam.core.document import Project, Selection, Sheet, Tool, ToolpathDef, VectorObject
from test_drawing_check import OPTS, dxf, read, spin, win  # noqa: F401  (the window is a fixture)


def job(folder, name="job", thickness=4.0, feed=4800, allowance=0.0, dia=4.0, depth=None, when=0, drill=False, groove=False,
        enabled=True):
    p = Project()
    p.material.thickness = thickness
    p.sheets = [Sheet("S", 1000, 1000)]
    s = p.sheets[0]
    s.vectors = [VectorObject([shapes.rectangle(100, 100, 100, 100)], p.layers[0].id)]

    def add(name, op, vs, depth, **kw):
        t = ToolpathDef(name, op, Tool("EM", "end_mill", dia, feed_rate=feed), {"cut_depth": depth, **kw},
                        Selection("vectors", [v.id for v in vs]), enabled)
        t.sequence["order"] = [f"{vs[0].id}:0"]
        p.toolpaths.append(t)
    add("kesim01", "profile", s.vectors[:1], thickness if depth is None else depth, side="outside", allowance=allowance)
    for on, layer, op, d, kw in ((drill, "d", "drill", thickness, {}), (groove, "derz", "profile", 2.0, {"side": "on"})):
        if on:
            la = p.add_layer(layer)
            v = VectorObject([shapes.circle((300, 300), 6)], la.id)
            s.vectors.append(v)
            add(layer + "01", op, [v], d, **kw)
    f = folder / f"{name}.icam"
    f.parent.mkdir(parents=True, exist_ok=True)
    p.save(f)
    os.utime(f, (1_700_000_000 + when, 1_700_000_000 + when))
    return p


def new(thickness=4.0, layers=("Default",)):
    p = Project()
    p.material.thickness = thickness
    p.sheets = [Sheet("S", 1000, 1000)]
    for i, n in enumerate(layers):
        la = p.layer_by_name(n) or p.add_layer(n)
        p.sheets[0].vectors.append(VectorObject([shapes.circle((100 + 100 * i, 100), 20)], la.id))
    return p, [v.id for v in p.sheets[0].vectors]


def test_the_folders_beside_the_drawing_and_beside_its_month_are_read(tmp_path):
    job(tmp_path / "2026" / "may" / "ali", when=1)
    job(tmp_path / "2026" / "may" / "veli", when=3)
    job(tmp_path / "2026" / "june" / "can", when=2)
    (tmp_path / "2026" / "may" / "ali" / "bad.icam").write_text("{no project")
    (tmp_path / "2026" / "may" / "ali" / "list.icam").write_text("[]")
    got = H.jobs([str(tmp_path / "2026" / "may" / "new" / "a.dxf")])
    assert [os.path.basename(os.path.dirname(j.path)) for j in got] == ["veli", "can", "ali"]


def test_what_most_jobs_have_is_proposed_with_the_speed_used_most(tmp_path):
    for i, feed in enumerate((4800, 4800, 5280, 50000)):
        job(tmp_path / "m" / f"c{i}", feed=feed, when=i)
    job(tmp_path / "m" / "c8", feed=100, dia=6.0, when=8)
    job(tmp_path / "m" / "c9", feed=100, thickness=8.0, when=9)
    p, ids = new()
    (s,) = H.suggest(p, ids, H.jobs([str(tmp_path / "m" / "x" / "a.dxf")]))
    t = s.tdef
    assert (s.role, s.uses, s.of) == ("cut", 4, 5)
    assert (t.tool.diameter, t.tool.feed_rate, t.params["cut_depth"], t.params["side"]) == (4.0, 4800, 4.0, "outside")
    assert t.selection.vector_ids == ids and not t.sequence and t.sheet_ids is None
    assert not p.toolpaths                                  # (nothing is made)
    t.name = "kesim01"
    p.toolpaths.append(t)
    assert H.suggest(p, ids, H.jobs([str(tmp_path / "m" / "x" / "a.dxf")])) == []


def test_once_is_no_habit_and_what_is_off_or_stops_in_the_plate_does_not_count(tmp_path):
    job(tmp_path / "m" / "a")
    job(tmp_path / "m" / "b", enabled=False)
    job(tmp_path / "m" / "c", depth=1.3)
    p, ids = new()
    assert H.suggest(p, ids, H.jobs([str(tmp_path / "m" / "x" / "a.dxf")])) == []


def test_layers_are_drilled_cut_or_left_as_they_were_before(tmp_path):
    for i in range(3):
        job(tmp_path / "m" / f"c{i}", when=i, drill=True, groove=True)
    past = H.jobs([str(tmp_path / "m" / "x" / "a.dxf")])
    assert H.layer_roles(past, 4.0) == {"default": "cut", "d": "drill", "derz": "other"}
    p, ids = new(layers=("Default", "D", "derz", "Logo"))
    got = {s.role: s for s in H.suggest(p, ids, past)}
    assert list(got) == ["drill", "cut"]                    # (the holes first)
    assert got["drill"].tdef.selection.vector_ids == [ids[1]]
    assert got["cut"].tdef.selection.vector_ids == [ids[0], ids[3]]


def test_the_plate_drawn_round_the_parts_open_lines_and_two_thicknesses(tmp_path):
    for i in range(2):
        job(tmp_path / "m" / f"c{i}")
    past = H.jobs([str(tmp_path / "m" / "x" / "a.dxf")])
    p, ids = new(layers=("Default", "Default"))
    s = p.sheets[0]
    s.vectors += [VectorObject([c], p.layers[0].id) for c in (shapes.rectangle(0, 0, 1000, 1000), shapes.line((0, 500), (90, 500)))]
    (got,) = H.suggest(p, [v.id for v in s.vectors], past)
    assert got.tdef.selection.vector_ids == ids
    p.sheets.append(Sheet("T", 500, 500, thickness=8.0))
    p.sheets[1].vectors = [VectorObject([shapes.circle((50, 50), 20)], p.layers[0].id)]
    assert H.suggest(p, [v.id for x in p.sheets for v in x.vectors], past) == []


def test_the_number_in_the_name_goes_on():
    p, _ids = new()
    t = ToolpathDef("kesim01C{cut_depth}", "profile", Tool())
    p.toolpaths = [t]
    assert H._next_name(p, "kesim01C{cut_depth}") == "kesim02C{cut_depth}"
    t2 = copy.deepcopy(t)
    t2.name = "kesim02C{cut_depth}"
    p.toolpaths.append(t2)
    assert H._next_name(p, "kesim01C{cut_depth}") == "kesim03C{cut_depth}"
    t.name = "Cut"
    assert H._next_name(p, "Cut") == "Cut 2"


def test_a_part_with_a_hole_is_cut_out_and_its_hole_kept(tmp_path):
    """What is proposed cuts the hole on its inside, also when it is a vector of its own."""
    from iyicam.cam.job import compute_toolpath
    for i in range(2):
        job(tmp_path / "m" / f"c{i}")
    p, _ = new()
    s = p.sheets[0]
    s.vectors = [VectorObject([shapes.rectangle(100, 100, 200, 200)], p.layers[0].id),
                 VectorObject([shapes.circle((200, 200), 20)], p.layers[0].id)]
    (got,) = H.suggest(p, [v.id for v in s.vectors], H.jobs([str(tmp_path / "m" / "x" / "a.dxf")]))
    p.toolpaths = [got.tdef]
    (tp,) = compute_toolpath(p, got.tdef, s).toolpaths
    low = min(m.z for m in tp.moves if hasattr(m, "z"))
    xs = [m.x for m in tp.moves if hasattr(m, "z") and m.z == low]
    assert min(xs) == pytest.approx(98, abs=0.01)
    assert any(abs(x - 218) < 0.01 or abs(x - 182) < 0.01 for x in xs)


def test_the_window_proposes_and_makes_them_only_when_asked(win, tmp_path):
    for i in range(3):
        job(tmp_path / "m" / f"c{i}", thickness=win.ctrl.project.sheet_thickness(win.ctrl.sheet), when=i)
    (tmp_path / "m" / "new").mkdir()
    f = dxf(tmp_path / "m" / "new", shapes.rectangle(50, 50, 100, 100), shapes.circle((300, 200), 20))
    win.import_vectors(f, OPTS)
    read(win)
    w, c = win.drawing_check, win.ctrl
    assert w.isVisible() and w.list.isHidden() and not w.apply_button.isHidden()
    assert [r.check.text.split(":")[0] for r in w.offer.rows] == ["Cut out 2 part(s)"] and not c.project.toolpaths
    w.offer.rows[0].clicked.emit()
    assert len(c.selection) == 2
    n = len(c.undo_stack._undo)
    w.apply_button.click()
    assert [t.name for t in c.project.toolpaths] == ["kesim01"] and len(c.undo_stack._undo) == n + 1
    spin(10)
    assert win.drawing_check is None
    c.undo()
    assert not c.project.toolpaths
    spin(400)
    assert win.drawing_check is None                        # (asked once)


def test_another_thickness_later_and_a_toolpath_made_by_hand(win, tmp_path):
    for i in range(2):
        job(tmp_path / "m" / f"c{i}", thickness=7.0)
    (tmp_path / "m" / "new").mkdir()
    win.ctrl.new_project(600, 400, 4.0)
    win.import_vectors(dxf(tmp_path / "m" / "new", shapes.rectangle(50, 50, 100, 100)), OPTS)
    read(win)
    w, c = win.drawing_check, win.ctrl
    assert w is not None and not w.isVisible()              # (nothing is known about 4 mm)
    with c.edit("Thickness"):
        c.sheet.thickness = c.project.material.thickness = 7.0
    spin(500)
    assert w.isVisible() and "7 mm" in w.offer.head.text()
    c.add_toolpath(ToolpathDef("mine", "profile", Tool(), {"cut_depth": 1.0}, Selection("vectors", [c.sheet.vectors[0].id])))
    spin(500)
    assert win.drawing_check is None


def test_the_line_in_turkish():
    from iyicam import i18n
    i18n.set_language("tr")
    try:
        for s in ("Drill 3 hole(s): tool 4 mm, depth 4 mm, 80 mm/s (as in 5 of 6 jobs)",
                  "Cut out 3 part(s): tool 4 mm, depth 4 mm, 80 mm/s (as in 5 of 6 jobs)"):
            assert "80 mm/s (6 işin 5 tanesindeki gibi)" in i18n.tr(s)
        assert "3 parçayı -2.1 mm payla dıştan kes: bıçak 4 mm" in i18n.tr(
            "Cut out 3 part(s) with an allowance of -2.1 mm: tool 4 mm, depth 4 mm, 80 mm/s (as in 5 of 6 jobs)")
    finally:
        i18n.set_language("en")


def more(folder, name="job", when=0, step=True, fold=False, curved=False):
    """A job of 3 mm with a step round its part, or grooves along lines."""
    p = job(folder, name, thickness=3.0, when=when)
    s, cut = p.sheets[0], p.toolpaths[0]
    if step:
        t = copy.deepcopy(cut)
        t.id, t.name = "step", "kanal01"
        t.params.update(cut_depth=1.3, allowance=-2.1)
        p.toolpaths.insert(0, t)
    if fold:
        line = shapes.polyline([(500 + 9 * i, 500 + 60 * (i % 2)) for i in range(9)]) if curved else shapes.line((500, 0), (500, 900))
        v = VectorObject([line], p.layers[0].id)
        s.vectors.append(v)
        p.toolpaths.insert(0, ToolpathDef("derz01", "profile", Tool("EM", "end_mill", 4.0, feed_rate=4000),
                                          {"cut_depth": 2.0, "side": "on"}, Selection("vectors", [v.id])))
    p.save(folder / f"{name}.icam")


def test_a_step_is_offered_beside_the_cut_and_lines_are_grooved(tmp_path):
    more(tmp_path / "m" / "a", fold=True)
    more(tmp_path / "m" / "b", fold=True)
    more(tmp_path / "m" / "c", step=False)
    p, ids = new(3.0)
    s = p.sheets[0]
    s.vectors += [VectorObject([c], p.layers[0].id) for c in (shapes.line((500, 0), (500, 900)), shapes.line((5, 5), (9, 9)))]
    got = H.suggest(p, [v.id for v in s.vectors], H.jobs([str(tmp_path / "m" / "x" / "a.dxf")]))
    assert [(g.role, g.uses, g.of) for g in got] == [("fold", 2, 2), ("step", 2, 3), ("cut", 3, 3)]
    fold, step, cut = (g.tdef for g in got)
    assert fold.selection.vector_ids == [s.vectors[1].id] and fold.params["cut_depth"] == 2.0
    assert step.selection.vector_ids == cut.selection.vector_ids == ids
    assert (step.params["cut_depth"], step.params["allowance"], cut.params["cut_depth"]) == (1.3, -2.1, 3.0)


def test_curved_lines_are_no_folds(tmp_path):
    for n in "ab":
        more(tmp_path / "m" / n, step=False, fold=True, curved=True)
    p, _ = new(3.0)
    p.sheets[0].vectors = [VectorObject([shapes.line((500, 0), (500, 900))], p.layers[0].id)]
    assert H.suggest(p, [p.sheets[0].vectors[0].id], H.jobs([str(tmp_path / "m" / "x" / "a.dxf")])) == []


def test_a_layer_means_what_it_means_in_this_thickness(tmp_path):
    past = [H.Job(str(i), 0, [(4.0, "cut", {})], {"derz": {(4.0, "fold")}, "x": {(8.0, "cut")}}) for i in range(3)]
    past += [H.Job("t" + str(i), 0, [(3.0, "cut", {})], {"derz": {(3.0, "cut")}}) for i in range(2)]
    assert H.layer_roles(past, 4.0) == {"derz": "fold", "x": "cut"}
    assert H.layer_roles(past, 3.0)["derz"] == "cut"
    assert H.layer_roles(past, 5.0)["derz"] == "fold"
    past = [H.Job(str(i), 0, [], {"kesim": {(4.0, r)}, "mix": {(4.0, q)}}) for i, (r, q) in
            enumerate((("cut", "cut"), ("other", "fold"), ("cut", "other"), ("other", "drill")))]
    assert H.layer_roles(past, 4.0) == {"kesim": "cut", "mix": "other"}


def test_the_step_is_made_only_when_it_is_ticked(win, tmp_path):
    for n in "ab":
        more(tmp_path / "m" / n)
    (tmp_path / "m" / "new").mkdir()
    win.ctrl.new_project(600, 400, 3.0)
    f = dxf(tmp_path / "m" / "new", shapes.rectangle(50, 50, 100, 100))
    for ticked, names in ((False, ["kesim01"]), (True, ["kanal01", "kesim01"])):
        win.import_vectors(f, OPTS)
        read(win)
        w = win.drawing_check
        assert [(r.check.kind, r.tick.isChecked()) for r in w.offer.rows] == [("step", False), ("cut", True)]
        assert w.height() <= w.list.height() * (not w.list.isHidden()) + w.offer.height() + 75      # (no empty room in it)
        if ticked:
            w.offer.rows[0].tick.click()
            w.refresh()
            assert w.offer.rows[0].tick.isChecked()         # (kept when the drawing changes)
        else:
            w.offer.rows[1].tick.click()
            assert not w.apply_button.isEnabled()
            w.offer.rows[1].tick.click()
        w.apply_button.click()
        assert [t.name for t in win.ctrl.project.toolpaths] == names
        spin(10)
        win.ctrl.new_project(600, 400, 3.0)
