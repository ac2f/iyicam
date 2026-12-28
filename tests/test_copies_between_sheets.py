"""A copy of a sheet stays in its group (its layers and toolpaths are there); vectors pasted into another project go to the
layer of the same name."""
import pytest

pytest.importorskip("PySide6.QtWidgets")
from gui_robot import rwin_gen  # noqa: E402

from iyicam.core import shapes  # noqa: E402
from iyicam.core.document import Layer, Project, Selection, ToolpathDef, VectorObject  # noqa: E402
from iyicam.core.tooling import Tool  # noqa: E402


@pytest.fixture()
def win(tmp_path, monkeypatch):
    for w, _robot in rwin_gen(tmp_path, monkeypatch):
        w.ctrl.settings.auto_recalculate = False
        yield w


def part(c, layer_id):
    v = VectorObject([shapes.circle((100, 100), 30)], layer_id)
    c.sheet.vectors.append(v)
    return v


def test_the_copy_of_an_isolated_sheet_is_in_its_group_and_cut_there(win):
    from iyicam.cam.job import sheets_for
    c = win.ctrl
    p, src = c.project, c.sheet
    part(c, c.layer_id)
    p.toolpaths.append(ToolpathDef("A", "profile", Tool(), {"through": True}, Selection("layers", [], [c.layer_id])))
    group = c.isolate([src.id])
    c.set_sheet(src.id)
    win.sheets_panel.duplicate()
    s = c.sheet
    assert s is not src and (s.group, s.isolated) == (group, True)
    assert all(p.layer(v.layer_id).applies(s) for v in s.vectors)
    assert [len(p.vectors_for(p.toolpaths[0], x)) for x in sheets_for(p, p.toolpaths[0])] == [1, 1]
    c.undo()
    assert len(c.project.sheets) == 1


def test_the_copy_of_a_sheet_of_no_group_is_in_none(win):
    part(win.ctrl, win.ctrl.layer_id)
    win.sheets_panel.duplicate()
    assert (win.ctrl.sheet.group, win.ctrl.sheet.isolated) == ("", False)


def test_vectors_pasted_into_another_project_go_to_the_layer_of_the_same_name(win):
    c = win.ctrl
    cut = Layer("Kesim", "#ff0000")
    only_here = Layer("Baska", "#00ff00")
    c.project.layers += [cut, only_here]
    c.select([part(c, cut.id).id, part(c, only_here.id).id])
    win.copy()
    q = Project()
    if not q.sheets:
        q.add_sheet()
    q.layers.append(Layer("Kesim", "#0000ff"))
    c._replace(q, False)
    win.paste()
    assert [q.layer(v.layer_id).name for v in c.sheet.vectors] == ["Kesim", c.layer.name]
    # in the project it came from the layer itself, whatever its name is now
    q.layers[1].name = "Dis kesim"
    c.select([c.sheet.vectors[0].id])
    win.copy()
    q.layers[1].name = "Yeni ad"
    win.paste()
    assert c.sheet.vectors[-1].layer_id == q.layers[1].id


def test_a_part_cut_out_and_pasted_on_another_sheet_keeps_its_toolpath(win):
    """(it was another vector there: its toolpath was left without it, and it was not cut)"""
    from iyicam.cam.job import sheets_for
    c = win.ctrl
    p, a = c.project, c.sheet
    one, stays = part(c, c.layer_id), part(c, c.layer_id)
    kept = ToolpathDef("kept", "profile", Tool(), {"through": True}, Selection("vectors", [one.id, stays.id]), sheet_ids=[a.id])
    every = ToolpathDef("every", "profile", Tool(), {"through": True}, Selection("vectors", [one.id]))
    p.toolpaths += [kept, every]
    b = p.add_sheet("B", 500, 500)
    c.select([one.id])
    win.cut()
    c.set_sheet(b.id)
    win.paste()
    p, b = c.project, c.sheet
    assert [v.id for v in b.vectors] == [one.id]
    for t in p.toolpaths:
        assert b in sheets_for(p, t) and [v.id for v in p.vectors_for(t, b)] == [one.id], t.name
    win.paste()                                                      # (once more: a copy, a vector of its own)
    assert len({v.id for v in c.sheet.vectors}) == 2
    c.undo(), c.undo()
    assert not c.sheet.vectors and c.project.toolpaths[0].sheet_ids == [a.id]
    c.undo()
    win.paste()                                                      # (the part is back where it was: a copy again)
    assert len({v.id for s in c.project.sheets for v in s.vectors}) == 3
