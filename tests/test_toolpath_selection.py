"""A toolpath is made of exactly the vectors selected on the drawing, as they are when Calculate is pressed."""
import pytest

pytest.importorskip("PySide6.QtWidgets")

from gui_robot import rwin_gen  # noqa: E402
from test_cutedit import parts  # noqa: E402

from iyicam.core.document import Selection  # noqa: E402
from iyicam.gui.dialogs import ToolpathDialog  # noqa: E402


@pytest.fixture
def made(tmp_path, monkeypatch):
    gen = rwin_gen(tmp_path, monkeypatch)
    win, robot = next(gen)
    c, t, objs = parts(win)
    t.selection = Selection("vectors", [objs[0].id], [])
    c.select([])
    yield win, c, t, [o.id for o in objs]
    gen.close()


def test_nothing_selected_is_nothing_not_the_current_layer(made):
    win, c, t, ids = made
    dlg = ToolpathDialog(c, "profile", None, win)
    assert dlg.rb_sel.isChecked() and dlg.vector_ids == []
    dlg.accept()
    assert dlg.result() == 0                               # (refused: there is nothing to cut)
    c.select(ids[:2])
    c.select([])
    assert dlg.vector_ids == []                            # (what was selected before is not left over)
    c.select([ids[2]])
    dlg.accept()
    assert dlg.result() == 1 and dlg.toolpath().selection == Selection("vectors", [ids[2]], [])


def test_calculate_reads_the_drawing_once_more(made):
    win, c, t, ids = made
    c.select([ids[0]])
    dlg = ToolpathDialog(c, "profile", None, win)
    c.selection = [ids[1]]                                 # (changed without a word)
    dlg.accept()
    assert dlg.toolpath().selection.vector_ids == [ids[1]]


def test_an_edited_toolpath_takes_the_new_selection_and_keeps_its_own_without_one(made):
    win, c, t, ids = made
    dlg = ToolpathDialog(c, t.op, t, win)
    assert dlg.vector_ids == [ids[0]]
    c.select([ids[1], ids[2]])
    assert dlg.vector_ids == [ids[1], ids[2]]
    c.select([])
    assert dlg.vector_ids == [ids[0]]
    dlg.keep_old.setChecked(True)                          # (a new toolpath never takes the vectors of the original)
    assert dlg.vector_ids == []
    dlg.accept()
    assert dlg.result() == 0
    dlg.close()


def test_a_copy_of_a_toolpath_of_layers_is_made_of_the_selected_vectors(made):
    win, c, t, ids = made
    t.selection = Selection("layers", [], [c.layer_id])
    c.select([ids[1]])
    dlg = ToolpathDialog(c, t.op, t, win)
    assert dlg.rb_layers.isChecked()                       # (edited in place: still of its layers)
    dlg.keep_old.setChecked(True)
    dlg.accept()
    assert dlg.toolpath().selection == Selection("vectors", [ids[1]], [])


def test_a_selected_vector_on_a_hidden_layer_is_not_cut(made):
    win, c, t, ids = made
    with c.edit("Hidden"):
        hidden = c.project.add_layer("Hidden")
        c.find_vector(ids[1]).layer_id = hidden.id
    c.select(ids[:2])
    hidden.visible = False
    dlg = ToolpathDialog(c, "profile", None, win)
    assert dlg.vector_ids == [ids[0]]
    dlg.close()


def test_a_toolpath_of_layers_is_cut_on_the_sheet_it_is_made_on_only(made):
    """The vectors of the same layers on another sheet are not cut by it (they were, on every sheet)."""
    import copy
    from PySide6.QtCore import Qt
    from iyicam.cam.job import sheets_for
    win, c, t, ids = made
    here = c.sheet
    other = c.project.add_sheet("Other")
    other.vectors.append(copy.deepcopy(here.vectors[0]))
    other.vectors[-1].id = "on-the-other-sheet"
    dlg = ToolpathDialog(c, "profile", None, win)
    dlg.rb_layers.setChecked(True)
    for i in range(dlg.layer_list.count()):
        it = dlg.layer_list.item(i)
        if it.data(Qt.UserRole) == here.vectors[0].layer_id:
            it.setCheckState(Qt.Checked)
    assert dlg.scope_label.text() != dlg._scope_text
    made_tp = dlg.toolpath()
    assert made_tp.selection.mode == "layers" and made_tp.sheet_ids == [here.id]
    assert [s.id for s in sheets_for(c.project, made_tp)] == [here.id]
    old = copy.deepcopy(made_tp)
    old.sheet_ids = None                                   # (one saved before: edited, it is kept to the sheet open)
    dlg2 = ToolpathDialog(c, old.op, old, win)
    assert dlg2.toolpath().sheet_ids == [here.id]
    dlg.close()
    dlg2.close()
