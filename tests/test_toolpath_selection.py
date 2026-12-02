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
