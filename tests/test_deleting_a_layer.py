"""The Layers panel of a sheet that has layers of its own (an isolated group): what is done there stays on its layers."""
import pytest

pytest.importorskip("PySide6.QtWidgets")
from gui_robot import rwin_gen  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QInputDialog, QMessageBox  # noqa: E402

from iyicam.core import shapes  # noqa: E402
from iyicam.core.document import Layer, Project, VectorObject  # noqa: E402


@pytest.fixture()
def win(tmp_path, monkeypatch):
    for w, _robot in rwin_gen(tmp_path, monkeypatch):
        w.ctrl.settings.auto_recalculate = False
        yield w


def isolated_sheet(c, *names):
    """A second sheet, isolated, with the layers ``names``; a part on the first of them. The layers of the project come first."""
    p = c.project
    s = p.add_sheet()
    s.group, s.isolated = "Ali", True
    made = [p.add_layer(n) for n in names]
    for l in made:
        l.sheet_group = "Ali"
    s.vectors.append(VectorObject([shapes.circle((100, 100), 30)], made[0].id))
    c.set_sheet(s.id)
    c.set_layer(made[0].id)
    c.sheet_changed.emit()
    return p, s, made


def row(panel, lid):
    return next(it for it in panel.tree.findItems("", Qt.MatchContains | Qt.MatchRecursive) if it.data(0, Qt.UserRole) == lid)


def test_the_vectors_of_a_deleted_layer_go_to_a_layer_of_their_sheet(win, monkeypatch):
    c, lp = win.ctrl, win.layers_panel
    p, s, (cut, drill) = isolated_sheet(c, "Kesim", "Delik")
    lp.tree.setCurrentItem(row(lp, cut.id))
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or QMessageBox.Yes)
    lp.delete()
    assert "Delik" in asked[0]
    assert s.vectors[0].layer_id == drill.id and c.editable(s.vectors[0])
    assert c.layer.id == drill.id                                      # (and the current layer is one of this sheet)


def test_the_last_layer_of_a_sheet_offers_no_move_to_a_layer_that_is_not_there(win, monkeypatch):
    c, lp = win.ctrl, win.layers_panel
    p, s, (cut,) = isolated_sheet(c, "Kesim")
    lp.tree.setCurrentItem(row(lp, cut.id))
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or QMessageBox.Cancel)
    lp.delete()
    assert len(s.vectors) == 1 and p.layer(cut.id) is cut
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or QMessageBox.Yes)
    lp.delete()
    assert not any("instead of deleting" in x for x in asked)
    assert not s.vectors
    assert [l.name for l in p.layers_for(s)] == ["Default"]            # (a sheet has a layer to draw on, always)
    assert c.layer.applies(s)
    c.undo()
    assert len(c.project.sheets[-1].vectors) == 1


def test_a_layer_moves_past_the_next_one_shown(win):
    c, lp = win.ctrl, win.layers_panel
    p, s, (a, b) = isolated_sheet(c, "A", "B")
    p.layers.insert(p.layers.index(b), Layer("of the project"))
    c.changed.emit()
    lp.tree.setCurrentItem(row(lp, b.id))
    lp.move(-1)
    assert [l.name for l in p.layers_for(s)] == ["B", "A"]


def test_vectors_of_a_group_that_is_hidden_are_not_selected_any_more(win):
    c, lp = win.ctrl, win.layers_panel
    p, s, (a, _b) = isolated_sheet(c, "A", "B")
    a.group = "G"
    c.changed.emit()
    c.select([s.vectors[0].id])
    row(lp, a.id).parent().setCheckState(1, Qt.Unchecked)
    assert not a.visible and not c.selection


def test_a_new_layer_is_offered_a_name_no_layer_has(win, monkeypatch):
    c, lp = win.ctrl, win.layers_panel
    for n in ("Layer 2", "Layer 3"):
        c.project.add_layer(n)
    c.project.remove_layer(c.project.layer_by_name("Layer 2").id)
    offered = []
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: (offered.append(k["text"]), (k["text"], True))[1])
    lp.add()
    assert offered == ["Layer 4"]


def test_every_sheet_keeps_a_layer():
    p = Project()
    s = p.add_sheet()
    s.group, s.isolated = "Ali", True
    own = p.add_layer("Kesim")
    own.sheet_group = "Ali"
    p.remove_layer(own.id)
    assert len(p.layers_for(s)) == 1 and len(p.layers_for(p.sheets[0])) == 1
