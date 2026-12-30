"""Making toolpaths, in every order a person does it: a toolpath cuts what its window said, its settings are never lost, and one
that cannot be made stays in the list with what is wrong on it until the drawing is put right."""
import random

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QMessageBox  # noqa: E402

from gui_robot import rwin_gen  # noqa: E402
from iyicam.core import shapes  # noqa: E402
from iyicam.core.document import Selection, VectorObject  # noqa: E402
from iyicam.core.geom import Contour, Line  # noqa: E402
from iyicam.gui.dialogs import ToolpathDialog  # noqa: E402


@pytest.fixture
def job(tmp_path, monkeypatch):
    gen = rwin_gen(tmp_path / "h", monkeypatch)
    win, robot = next(gen)
    yield win, robot, win.ctrl
    gen.close()


def box(c, name, x, y=20, s=50, layer=None, sheet=None):
    o = VectorObject([shapes.rectangle(x, y, s, s)], layer or c.project.layers[0].id, name)
    (sheet or c.sheet).vectors.append(o)
    return o


def press(monkeypatch, label):
    """Every message box is answered with the button ``label``; what they said is returned."""
    said = []

    def exec_(b):
        said.append(b.text())
        b._hit = b.button(QMessageBox.Cancel) if label == "Cancel" else next(x for x in b.buttons() if x.text() == label)
        return 0
    monkeypatch.setattr(QMessageBox, "exec", exec_)
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda b: getattr(b, "_hit", None))
    return said


def new(win, objs, op="profile", **params):
    c = win.ctrl
    c.select([o.id for o in objs])
    d = ToolpathDialog(c, op, None, win)
    d.form.set_values({**d.form.values(), **({"through": True} if op == "profile" else {}), **params})     # (off until it is ticked)
    return shown(win, d)


def shown(win, d, tid=None):
    """The window ``d`` as the program opens it: Calculate (``d.accept()``) does what it does there."""
    c = win.ctrl
    d.check = lambda: win._check_toolpath(c, d)
    if tid is None:
        d.accepted.connect(lambda: win._toolpath_made(c, d, d.toolpath()))
    return d


def edit(win, t, monkeypatch, do):
    """Edit ``t`` through the program; ``do(window)`` is what the person does in it before Calculate."""
    def run(d, ok):
        do(d)
        d.accept()
        if d.result():
            ok()
        else:
            d.reject()
    monkeypatch.setattr(ToolpathDialog, "open_modeless", run)
    win.edit_toolpath(t.id)


def cut_vectors(c, t):
    """The names of the vectors a toolpath really cuts: those its moves go round."""
    out = set()
    for s in c.project.sheets:
        r = c.results.get((t.id, s.id))
        for tp in r.toolpaths if r else []:
            for k in (x["key"] for x in tp.cuts if x.get("key")):
                v = c.find_vector(k.split(":")[0])
                out |= {v.name} if v is not None else set()           # (deleted since, not calculated again)
    return out


def row(win, t):
    win.toolpaths_panel.refresh()
    return next(i for i in win.toolpaths_panel._rows() if i.data(0, Qt.UserRole) == t.id)


# -- which vectors ------------------------------------------------------------------------------------------------------
def test_a_toolpath_opened_for_its_settings_keeps_its_vectors_whatever_is_selected(job, monkeypatch):
    win, _robot, c = job
    a, b = box(c, "A", 20), box(c, "B", 120)
    new(win, [a]).accept()
    t = c.project.toolpaths[0]
    c.select([b.id])
    said = press(monkeypatch, "Its own, as before (1)")                                           # (asked, not guessed)
    edit(win, t, monkeypatch, lambda d: d.form.set_values({**d.form.values(), "allowance": 0.4}))
    assert len(said) == 1 and cut_vectors(c, t) == {"A"} and t.params["allowance"] == 0.4
    edit(win, t, monkeypatch, lambda d: (not d.take_btn.isHidden()) and d.take_btn.click())       # (asked for: the selected)
    assert cut_vectors(c, t) == {"B"}
    edit(win, t, monkeypatch, lambda d: c.select([a.id, b.id]))                                    # (selected while it is open)
    assert cut_vectors(c, t) == {"A", "B"}


@pytest.mark.parametrize("first", ["name", "vectors", "vectors before the window"])
@pytest.mark.parametrize("was", ["vectors", "layers"])
def test_a_new_toolpath_from_an_old_one_is_of_the_vectors_selected_in_any_order(job, monkeypatch, first, was):
    win, _robot, c = job
    a, b, _rest = box(c, "A", 20), box(c, "B", 120), box(c, "C", 220)
    new(win, [a], allowance=0.7).accept()
    t = c.project.toolpaths[0]
    if was == "layers":
        t.selection = Selection("layers", [], [a.layer_id])
    t.enabled = False
    c.recalculate()
    before = cut_vectors(c, t)
    c.select([b.id] if first == "vectors before the window" else [])

    def do(d):
        if first == "vectors":
            c.select([b.id])
        d.name.setText("Yeni")
        if first == "name":
            c.select([b.id])
    edit(win, t, monkeypatch, do)
    assert [x.name for x in c.project.toolpaths] == [t.name, "Yeni"]
    n = c.project.toolpaths[1]
    assert cut_vectors(c, n) == {"B"} and n.params["allowance"] == 0.7 and n.enabled
    assert cut_vectors(c, t) == before and not t.enabled and n.id != t.id


def test_a_copy_made_on_another_sheet_is_cut_there(job, monkeypatch):
    win, _robot, c = job
    a = box(c, "A", 20)
    lid = a.layer_id
    new(win, [a]).accept()
    t = c.project.toolpaths[0]
    t.selection, t.sheet_ids = Selection("layers", [], [lid]), [c.sheet_id]
    s2 = c.project.add_sheet("Iki", 600, 400)
    box(c, "Z", 40, sheet=s2)
    c.set_sheet(s2.id)
    edit(win, t, monkeypatch, lambda d: d.name.setText("Iki icin"))
    n = c.project.toolpaths[1]
    assert n.selection.mode == "layers" and n.sheet_ids == [s2.id] and cut_vectors(c, n) == {"Z"}
    assert cut_vectors(c, t) in ({"A"}, set()) and t.sheet_ids == [c.project.sheets[0].id]


def test_another_layer_is_cut_when_it_is_chosen(job, monkeypatch):
    win, _robot, c = job
    two = c.project.add_layer("Iki")
    a, _b = box(c, "A", 20), box(c, "B", 120, layer=two.id)
    new(win, [a]).accept()
    t = c.project.toolpaths[0]

    def do(d):
        for i in range(d.layer_list.count()):
            it = d.layer_list.item(i)
            it.setCheckState(Qt.Checked if it.data(Qt.UserRole) == two.id else Qt.Unchecked)
        assert d.rb_layers.isChecked() and "Iki" in d.cuts_label.text()
        c.select([a.id])                                                  # (looking at the drawing does not undo the choice)
    edit(win, t, monkeypatch, do)
    assert cut_vectors(c, t) == {"B"}


def test_no_layer_ticked_is_not_a_toolpath(job):
    win, robot, c = job
    d = new(win, [box(c, "A", 20)])
    d.rb_layers.setChecked(True)
    d.accept()
    assert d.result() == 0 and not c.project.toolpaths and "Tick the layers" in robot.messages[-1][1]
    d.close()


def test_names_are_never_the_same(job):
    win, _robot, c = job
    a = box(c, "A", 20)
    for _ in range(3):
        new(win, [a]).accept()
    c.remove_toolpaths({c.project.toolpaths[0].id})
    new(win, [a]).accept()
    win.toolpaths_panel.select_ids([c.project.toolpaths[0].id])
    for _ in range(2):
        win.toolpaths_panel.duplicate()
        win.toolpaths_panel.select_ids([c.project.toolpaths[0].id])
    names = [t.name for t in c.project.toolpaths]
    assert len(set(names)) == len(names) == 5
    d = new(win, [a])
    d.name.setText("   ")
    d.accept()
    assert c.project.toolpaths[-1].name.strip()


@pytest.mark.parametrize("seed", range(12))
def test_whatever_is_done_in_the_window_it_cuts_what_it_says(job, monkeypatch, seed):
    """Vectors selected, layers ticked, renamed, sheets changed, vectors deleted ... in any order, with the window open."""
    win, _robot, c = job
    rnd = random.Random(seed)
    two = c.project.add_layer("Iki")
    s1 = c.sheet
    s2 = c.project.add_sheet("S2", 600, 400)
    objs = [box(c, f"V{i}", 20 + 80 * (i % 5), 20 + 90 * (i // 5), layer=rnd.choice([two.id, c.project.layers[0].id]),
                sheet=s1 if i < 7 else s2) for i in range(12)]
    new(win, objs[:2]).accept()

    def do(d):
        for _ in range(rnd.randint(1, 7)):
            k = rnd.randrange(8)
            if k <= 2:
                c.select([o.id for o in rnd.sample(c.sheet.vectors, rnd.randint(0, 3))])
            elif k == 3:
                d.name.setText(rnd.choice([d._first_name, "Baska"]))
            elif k == 4:
                it = d.layer_list.item(rnd.randrange(d.layer_list.count()))
                it.setCheckState(rnd.choice([Qt.Checked, Qt.Unchecked]))
            elif k == 5:
                rnd.choice([d.rb_sel, d.rb_layers]).click()
            elif k == 6:
                c.set_sheet(rnd.choice([s1, s2]).id)
            elif d.isEnabled() and len(c.sheet.vectors) > 3:
                gone = rnd.choice(c.sheet.vectors).id
                with c.edit("Delete"):
                    c.sheet.vectors = [v for v in c.sheet.vectors if v.id != gone]
        said.clear()
        here = c.project.sheet(d._this_sheet())
        if d.rb_layers.isChecked():
            on = {d.layer_list.item(i).data(Qt.UserRole) for i in range(d.layer_list.count())
                  if d.layer_list.item(i).checkState() == Qt.Checked}
            kept = None if d.keep_old.isChecked() else d.tdef.sheet_ids
            sheets = [c.project.sheet(i) for i in kept] if kept else [here]
            said.update(v.name for s in sheets for v in s.vectors if v.layer_id in on)
            said_text.append(d.cuts_label.text().startswith("Cuts EVERY"))
        else:
            said.update(v.name for s in c.project.sheets for v in s.vectors if v.id in d.vector_ids)
            n = len([i for i in d.vector_ids])
            said_text.append(f"({n})" in d.cuts_label.text() or n == 0)
        count.append(len(c.project.toolpaths))
        copied.append(d.keep_old.isChecked())
        other.update({t.id: cut_vectors(c, t) for t in c.project.toolpaths})
    said, said_text, count, copied, other = set(), [], [], [], {}
    for _ in range(6):
        t = rnd.choice(c.project.toolpaths)
        params = dict(t.params)
        edit(win, t, monkeypatch, do)
        assert said_text[-1]
        if not said:                                          # (nothing to cut: not taken, or a layer with nothing on it)
            continue
        if copied[-1]:
            assert len(c.project.toolpaths) == count[-1] + 1
            t = c.project.toolpaths[-1]
        assert cut_vectors(c, t) == said and t.params == params
        assert len({x.name for x in c.project.toolpaths}) == len(c.project.toolpaths)


# -- what cannot be made -------------------------------------------------------------------------------------------------
def overlap(c):
    return box(c, "A", 20), box(c, "B", 50)


def test_vectors_on_one_another_keep_the_toolpath_and_it_is_made_when_they_are_moved(job, monkeypatch):
    win, _robot, c = job
    a, b = overlap(c)
    said = press(monkeypatch, "Keep it and select them")
    d = new(win, [a, b], allowance=0.6, through=False, cut_depth=7.0)
    d.name.setText("Dis kesim")
    d.accept()
    t, = c.project.toolpaths
    assert len(said) == 1                                     # (said once, not again by the calculation)
    assert t.name == "Dis kesim" and not cut_vectors(c, t) and set(c.selection) == {a.id, b.id}
    it = row(win, t)
    assert not it.icon(0).isNull() and "lie on one another" in it.toolTip(0) and "without cuts" in win.toolpaths_panel.status.text()
    assert "lie on one another" in win.toolpaths_panel.problems_of(t.id)[0]
    c.select([])
    win.show_problem(t.id)
    assert set(c.selection) == {a.id, b.id}
    with c.edit("Move"):
        from iyicam.core.geom import Transform
        b.transform(Transform.translate(200, 0))
    win.recalculate()
    assert cut_vectors(c, t) == {"A", "B"} and row(win, t).icon(0).isNull()
    assert t.params["allowance"] == 0.6 and t.params["cut_depth"] == 7.0 and not t.params["through"]


def test_back_to_the_settings_leaves_the_window_open_as_it_was(job, monkeypatch):
    win, _robot, c = job
    a, b = box(c, "A", 20), box(c, "B", 73)                   # (3 mm apart: less than the tool)
    press(monkeypatch, "Back to the settings")
    d = new(win, [a, b], allowance=0.25)
    d.accept()
    assert d.result() == 0 and not c.project.toolpaths and d.form.values()["allowance"] == 0.25
    assert set(d.vector_ids) == {a.id, b.id}
    tool = d.tool_editor.tool()
    tool.diameter = 2.0
    d.tool_editor.set_tool(tool)
    d.accept()
    assert d.result() == 1 and cut_vectors(c, c.project.toolpaths[0]) == {"A", "B"}


def test_an_edit_that_cannot_be_cut_keeps_what_was_set(job, monkeypatch):
    win, _robot, c = job
    a, b = box(c, "A", 20), box(c, "B", 80)                   # (10 mm apart)
    new(win, [a, b]).accept()
    t = c.project.toolpaths[0]
    press(monkeypatch, "Keep it")
    edit(win, t, monkeypatch, lambda d: d.form.set_values({**d.form.values(), "allowance": 8.0}))
    assert t.params["allowance"] == 8.0 and not cut_vectors(c, t) and win.toolpaths_panel.problems_of(t.id)


def open_box(c):
    o = VectorObject([Contour([Line((20, 200), (80, 200)), Line((80, 200), (80, 260)), Line((80, 260), (20, 259))])],
                     c.project.layers[0].id, "Acik")
    c.sheet.vectors.append(o)
    return o


def test_open_vectors_keep_the_toolpath_until_they_are_closed(job, monkeypatch):
    win, _robot, c = job
    o = open_box(c)
    press(monkeypatch, "Select them")
    new(win, [o], "pocket", cut_depth=3.0).accept()
    t, = c.project.toolpaths
    assert c.selection == [o.id] and t.id in c.stale_ids and "Not calculated yet" in win.toolpaths_panel.problems_of(t.id)[0]
    c.run_command(c.registry.commands["edit.close"])
    win.recalculate([t.id])
    assert any(tp.moves for r in c.results_for(t) for tp in r.toolpaths) and t.params["cut_depth"] == 3.0
    press(monkeypatch, "Cancel")
    o2 = open_box(c)
    d = new(win, [o2], "pocket")
    d.accept()
    assert d.result() == 0 and len(c.project.toolpaths) == 1         # (Cancel: back in the window)
    d.close()


def test_the_warning_is_still_there_when_the_file_is_opened_again(job, monkeypatch, tmp_path):
    win, _robot, c = job
    a, b = overlap(c)
    press(monkeypatch, "Keep it")
    new(win, [a, b]).accept()
    tid = c.project.toolpaths[0].id
    c.save_project(tmp_path / "x.icam")
    c.open_project(tmp_path / "x.icam")
    assert "lie on one another" in win.toolpaths_panel.problems_of(tid)[0] and set(c.problem_vectors(tid)) == {a.id, b.id}


def test_a_toolpath_deleted_while_its_window_is_open_is_not_lost(job, monkeypatch):
    win, _robot, c = job
    new(win, [box(c, "A", 20)]).accept()
    t = c.project.toolpaths[0]
    edit(win, t, monkeypatch, lambda d: (d.form.set_values({**d.form.values(), "allowance": 0.9}), c.remove_toolpaths({t.id})))
    assert [x.params["allowance"] for x in c.project.toolpaths] == [0.9] and cut_vectors(c, c.project.toolpaths[0]) == {"A"}


# -- the drawing put right: the toolpath goes on with what its vectors became ----------------------------------------------
@pytest.mark.parametrize("cid,values", [("edit.weld", {}), ("edit.group", {"name": "G"}), ("edit.group_nested", {"inside": "all"})])
def test_a_toolpath_follows_vectors_made_into_one(job, monkeypatch, cid, values):
    win, _robot, c = job
    a, b = (box(c, "A", 20, s=80), box(c, "B", 40, 40, s=25)) if "nested" in cid else \
        (box(c, "A", 20), box(c, "B", 50 if "weld" in cid else 120))
    press(monkeypatch, "Keep it")
    new(win, [a, b]).accept()
    t = c.project.toolpaths[0]
    c.select([a.id, b.id])
    assert c.run_command(c.registry.commands[cid], values)
    made, = c.sheet.vectors
    assert t.selection.vector_ids == [made.id] and t.id in c.stale_ids
    c.recalculate()
    assert cut_vectors(c, t) == {made.name}
    c.select([made.id])
    c.undo()
    assert c.project.toolpaths[0].selection.vector_ids == [a.id, b.id]      # (one step takes back both)


def test_an_ungrouped_vector_and_the_copy_on_top_are_followed(job):
    win, _robot, c = job
    g = VectorObject([shapes.rectangle(20, 20, 50, 50), shapes.rectangle(120, 20, 50, 50)], c.project.layers[0].id, "G")
    top, below = box(c, "T", 300), box(c, "T", 300)
    c.sheet.vectors.append(g)
    new(win, [g]).accept()
    new(win, [below]).accept()
    c.select([g.id])
    c.run_command(c.registry.commands["edit.ungroup"])
    assert len(c.project.toolpaths[0].selection.vector_ids) == 2
    c.run_command(c.registry.commands["edit.dedupe"], {"tolerance": 0.01, "scope": "sheet"})
    assert c.project.toolpaths[1].selection.vector_ids == [top.id]


def test_a_toolpath_never_takes_vectors_it_did_not_cut(job):
    """The outline of one toolpath grouped with the hole of another: neither cuts the other's, and it is said."""
    win, _robot, c = job
    a, h = box(c, "A", 20, s=100), box(c, "H", 50, 50, s=30)
    new(win, [a]).accept()
    new(win, [h], "pocket").accept()
    said = []
    c.message.connect(said.append)
    c.select([])
    c.run_command(c.registry.commands["edit.group_nested"], {})
    made, = c.sheet.vectors
    assert all(made.id not in t.selection.vector_ids for t in c.project.toolpaths)
    assert "Profile 1" in said[-1] and "Pocket 1" in said[-1]
