"""A template of toolpaths put in another project: every toolpath is there, on the sheets of the side that is open."""
import pytest
from conftest import add_tp, end_mill, make_project

from iyicam.cam import tp_template
from iyicam.cam.job import sheets_for
from iyicam.core import shapes
from iyicam.core.document import Selection
from iyicam.core.scope import isolate


def drawing():
    return make_project([[shapes.rectangle(10, 10, 100, 100)], [shapes.rectangle(150, 10, 50, 50)]], size=(300, 300))


@pytest.fixture()
def text():
    p, sheet, objs = drawing()
    sheet.group = "Ali"
    add_tp(p, "profile", end_mill(4), {"through": True}, objs[:1]).name = "chosen"
    on_layers = Selection("layers", [], [objs[0].layer_id])
    t = add_tp(p, "profile", end_mill(4), {"through": True}, [])
    t.name, t.selection, t.sheet_group = "of a group", on_layers, "Ali"
    t = add_tp(p, "profile", end_mill(4), {"through": True}, [])
    t.name, t.selection = "by hand", on_layers
    t.sequence.update({"auto_order": False, "order": ["of the old project"], "strategy": "rows_bl"})
    return tp_template.dump(p)


@pytest.mark.parametrize("isolated", [False, True])
def test_every_toolpath_is_on_the_sheet_that_is_open(text, isolated):
    p, sheet, _ = drawing()
    if isolated:
        isolate(p, [sheet.id])
    layers = len(p.layers)
    made, waiting = tp_template.add(p, tp_template.read(text), sheet)
    assert [t.name for t in p.toolpaths] == ["chosen", "of a group", "by hand"]
    assert all(sheets_for(p, t) == [sheet] for t in made)
    assert [len(p.vectors_for(t, sheet)) for t in made] == [0, 2, 2] and waiting == 1
    assert len(p.layers) == layers                         # (the layer of that name that is there on this sheet)
    assert made[2].sequence == {"strategy": "rows_bl"}


def test_a_group_of_sheets_that_is_there_is_kept_and_a_missing_layer_is_made(text):
    p, sheet, _ = drawing()
    other = p.add_sheet()
    other.group = "Ali"
    p.layers[0].name = "Kesim"
    made, _ = tp_template.add(p, tp_template.read(text), sheet)
    assert sheets_for(p, made[1]) == [other] and len(p.layers) == 2


def test_the_window_loads_it_says_what_waits_and_the_edit_takes_the_selection(text, tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from gui_robot import rwin_gen
    from PySide6.QtWidgets import QMessageBox

    from iyicam.gui import main_window
    from iyicam.gui.dialogs import ToolpathDialog
    f = tmp_path / "t.icamtpl"
    f.write_text(text, encoding="utf-8")
    for win, _robot in rwin_gen(tmp_path / "h", monkeypatch):
        c = win.ctrl
        from iyicam.core.document import VectorObject
        v = VectorObject([shapes.circle((100, 100), 30)], c.layer_id)
        c.sheet.vectors.append(v)
        said = []
        monkeypatch.setattr(main_window, "open_file", lambda *a, **k: str(f))
        monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: said.append(a[2]))
        win.load_toolpath_template()
        assert len(win.toolpaths_panel.selected_ids()) == 3
        assert len(said) == 1 and said[0].startswith("1 ")
        c.select([v.id])
        dlg = ToolpathDialog(c, "profile", c.project.toolpaths[0], win)
        assert dlg.toolpath().selection.vector_ids == [v.id]
        dlg.close()
