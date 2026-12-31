"""A toolpath that is there, other vectors selected on the drawing, calculated again: it cuts what the person says it cuts (it
kept its own vectors, and only a line in its window said so)."""
import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QMessageBox  # noqa: E402

from iyicam.core.document import Project, Selection  # noqa: E402
from iyicam.core.scope import fix_layers  # noqa: E402
from iyicam.core.tpvectors import place  # noqa: E402
from test_making_toolpaths import box, cut_vectors, edit, job, new  # noqa: E402,F401


def answer(monkeypatch, start):
    """The question is answered with the button whose text starts with ``start``; the buttons it had, one list each time."""
    asked = []

    def exec_(b):
        asked.append([x.text() for x in b.buttons()])
        b._hit = b.button(QMessageBox.Cancel) if start == "Cancel" else next(x for x in b.buttons() if x.text().startswith(start))
        return 0
    monkeypatch.setattr(QMessageBox, "exec", exec_)
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda b: getattr(b, "_hit", None))
    return asked


def made(win, c):
    a, b = box(c, "A", 20), box(c, "B", 120)
    new(win, [a]).accept()
    return a, b, c.project.toolpaths[0]


HOW = {"window": lambda win, t, mp: edit(win, t, mp, lambda d: None),
       "calculate again": lambda win, t, mp: win.recalculate([t.id]),
       "F5": lambda win, t, mp: (win.toolpaths_panel.select_ids([t.id]), win.recalculate())}


@pytest.mark.parametrize("how", HOW)
@pytest.mark.parametrize("said, cut", [("The selected", {"B"}), ("Its own and", {"A", "B"}), ("Its own, as", {"A"}), ("Cancel", {"A"})])
def test_the_vectors_selected_before_it_is_calculated_again(job, monkeypatch, how, said, cut):  # noqa: F811
    win, _robot, c = job
    a, b, t = made(win, c)
    c.select([b.id])
    asked = answer(monkeypatch, said)
    HOW[how](win, t, monkeypatch)
    assert len(asked) == 1 and cut_vectors(c, t) == cut and len(c.project.toolpaths) == 1
    assert set(t.selection.vector_ids) == {v.id for v in (a, b) if v.name in cut} and t.id not in c.stale_ids


@pytest.mark.parametrize("how", HOW)
def test_its_own_and_one_more_selected(job, monkeypatch, how):  # noqa: F811
    win, _robot, c = job
    a, b, t = made(win, c)
    c.select([a.id, b.id])
    asked = answer(monkeypatch, "The selected")
    HOW[how](win, t, monkeypatch)
    assert cut_vectors(c, t) == {"A", "B"} and not any(x.startswith("Its own and") for x in asked[0])
    c.undo()
    assert c.project.toolpath(t.id).selection.vector_ids == [a.id]


def test_nothing_is_asked_when_there_is_nothing_to_ask(job, monkeypatch):  # noqa: F811
    win, _robot, c = job
    a, b, t = made(win, c)
    asked = answer(monkeypatch, "Cancel")
    for ids in ([], [a.id]):
        c.select(ids)
        for how in HOW.values():
            how(win, t, monkeypatch)
    c.select([])
    edit(win, t, monkeypatch, lambda d: c.select([b.id]))                  # (selected for it, with its window open)
    assert cut_vectors(c, t) == {"B"}
    c.select([a.id])
    with c.edit("Move"):                                                   # (F5 because its settings changed)
        a_moved, b_moved = c.find_vector(a.id), c.find_vector(b.id)
        b_moved.contours = [k.translated(5, 0) for k in b_moved.contours] if hasattr(b_moved.contours[0], "translated") else b_moved.contours[::-1]
        a_moved.name = "A"
        t2 = c.project.toolpath(t.id)
        t2.params["allowance"] = 0.3
    c.refresh_stale()
    assert t.id in c.stale_ids
    c.select([b.id])
    HOW["F5"](win, t, monkeypatch)
    assert not asked and cut_vectors(c, c.project.toolpath(t.id)) == {"B"}


@pytest.mark.parametrize("isolated", [False, True])
@pytest.mark.parametrize("kept", [False, True])
def test_vectors_selected_on_another_sheet_are_cut_there(job, monkeypatch, isolated, kept):  # noqa: F811
    """On a sheet that is isolated the toolpath went on with its old vectors, whatever its window said."""
    win, _robot, c = job
    a, _b, t = made(win, c)
    first = c.sheet_id
    s2 = c.project.add_sheet("Iki", 600, 400)
    z = box(c, "Z", 40, sheet=s2)
    if isolated:
        s2.group, s2.isolated = "G", True
        fix_layers(c.project)                              # (its vectors go on a layer of its own)
    t.sheet_ids = [first] if kept else None
    c.set_sheet(s2.id)
    c.select([z.id])
    asked = answer(monkeypatch, "The selected" if isolated else "Its own and")
    edit(win, t, monkeypatch, lambda d: None)
    assert any(x.startswith("Its own and") for x in asked[0]) == (not isolated)
    assert cut_vectors(c, t) == ({"Z"} if isolated else {"A", "Z"})


def test_where_other_vectors_are_calculated():
    p = Project()
    from iyicam.core import shapes
    from iyicam.core.document import VectorObject
    ids = []
    for i in range(3):
        s = p.sheets[0] if i == 0 and p.sheets else p.add_sheet(f"S{i}", 500, 500)
        s.vectors.append(VectorObject([shapes.rectangle(10, 10, 50, 50)], p.layers[0].id, str(i)))
        ids.append((s, s.vectors[-1].id))
    (s0, v0), (s1, v1), (s2, v2) = ids
    s2.group, s2.isolated = "G", True
    assert place(p, "", [s0.id], [v0]) == ("", [s0.id]) and place(p, "", None, [v0, v1]) == ("", None)
    assert place(p, "", [s0.id], [v0, v1]) == ("", None)                   # (kept to one sheet, one more on another)
    assert place(p, "", [s0.id], [v2]) == ("G", None) and place(p, "G", None, [v0]) == ("", None)
    assert place(p, "G", None, [v2]) == ("G", None) and place(p, "", [s0.id], ["gone"]) == ("", [s0.id])
    assert Selection("vectors", [v0], []).mode == "vectors"


def test_f5_asks_also_when_the_toolpath_waited_to_be_calculated(job, monkeypatch):  # noqa: F811
    """It was calculated of its own vectors without a word: what was selected for it was left out."""
    win, _robot, c = job
    a, b, t = made(win, c)
    with c.edit("Settings", geometry=False):
        c.project.toolpath(t.id).params["allowance"] = 0.3
    c.refresh_stale()
    assert t.id in c.stale_ids
    c.select([a.id, b.id])
    asked = answer(monkeypatch, "The selected")
    HOW["F5"](win, t, monkeypatch)
    assert len(asked) == 1 and cut_vectors(c, c.project.toolpath(t.id)) == {"A", "B"} and t.id not in c.stale_ids


@pytest.mark.parametrize("how", HOW)
@pytest.mark.parametrize("said, cut, mode", [("Its own and", {"A", "B"}, "vectors"), ("Its own, as", {"A"}, "layers")])
def test_a_toolpath_of_a_layer_asks_about_a_vector_of_another_layer(job, monkeypatch, how, said, cut, mode):  # noqa: F811
    win, _robot, c = job
    a, b, t = made(win, c)
    with c.edit("Layers"):
        other = c.project.add_layer("Other") if hasattr(c.project, "add_layer") else None
        assert other is not None
        c.find_vector(b.id).layer_id = other.id
        c.project.toolpath(t.id).selection = Selection("layers", [], [c.find_vector(a.id).layer_id])
    c.recalculate()
    c.select([b.id])
    asked = answer(monkeypatch, said)
    HOW[how](win, c.project.toolpath(t.id), monkeypatch)
    t = c.project.toolpath(t.id)
    assert len(asked) == 1 and cut_vectors(c, t) == cut and t.selection.mode == mode


def test_the_window_opens_with_its_vectors_selected_so_that_others_are_added(job, monkeypatch):  # noqa: F811
    win, _robot, c = job
    a, b, t = made(win, c)
    c.select([])
    seen = []

    def add(d):
        seen.append(list(c.selection))
        c.select(list(c.selection) + [b.id])               # (as Shift+click does)
    edit(win, t, monkeypatch, add)
    assert seen == [[a.id]] and cut_vectors(c, t) == {"A", "B"}
