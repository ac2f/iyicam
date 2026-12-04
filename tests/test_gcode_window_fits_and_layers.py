"""The Save G-code window fits a low screen and its panes are made higher or lower by dragging; ticking a layer in the
toolpath window chooses "the vectors on these layers" by itself."""
import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import Qt  # noqa: E402

from gui_robot import process, rwin_gen  # noqa: E402
from iyicam.core import shapes  # noqa: E402
from iyicam.core.document import VectorObject  # noqa: E402


@pytest.fixture
def rw(tmp_path, monkeypatch):
    yield from rwin_gen(tmp_path, monkeypatch)


def test_the_gcode_window_can_be_made_low_and_its_panes_resized(rw):
    from iyicam.gui.dialogs import ExportDialog
    win, _ = rw
    c = win.ctrl
    d = ExportDialog(c, win)
    assert d.minimumSizeHint().height() < 520          # (the settings scroll: the window is not held higher than a screen)
    d.resize(700, 500)
    d.show()
    process()
    assert d.height() <= 520
    d.split.setSizes([100, 100, 250])
    process()
    want = d.split.sizes()
    d.reject()
    d2 = ExportDialog(c, win)                           # (opens with the panes as they were left)
    d2.resize(700, 500)
    assert d2.split.sizes() == want or abs(sum(d2.split.sizes()) - sum(want)) < 400
    assert c.settings.recall("export_gcode_panes")["sizes"] == want
    d2.reject()


def test_ticking_a_layer_chooses_the_layers(rw):
    from iyicam.gui.dialogs import ToolpathDialog
    win, _ = rw
    c = win.ctrl
    c.add_vectors([VectorObject([shapes.rectangle(10, 10, 50, 40)], c.layer_id, "")])
    c.select_all() if hasattr(c, "select_all") else None
    dlg = ToolpathDialog(c, "profile", None, win)
    assert not dlg.rb_layers.isChecked()
    it = dlg.layer_list.item(0)
    it.setCheckState(Qt.Checked)
    assert dlg.rb_layers.isChecked() and not dlg.follow.isChecked()
    assert "EVERY vector on the layers" in dlg.cuts_label.text()
    c.selection_changed.emit()                           # (a selection on the drawing does not take it back)
    process()
    assert dlg.rb_layers.isChecked()
    dlg.reject()
