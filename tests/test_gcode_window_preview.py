"""The Save G-code window: ticking toolpaths that are calculated on another sheet shows their G-code (or says where they are),
never "not calculated"; a big job's G-code is made a moment after the last click, not on every click."""
import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import Qt  # noqa: E402

from gui_robot import process, rwin_gen  # noqa: E402
from iyicam.core import shapes  # noqa: E402
from iyicam.core.document import VectorObject  # noqa: E402


@pytest.fixture
def rw(tmp_path, monkeypatch):
    yield from rwin_gen(tmp_path, monkeypatch)


def two_sheets(win):
    c = win.ctrl
    first = c.sheet
    second = c.project.add_sheet("Second", 600, 400)
    c.set_sheet(second.id)
    o = VectorObject([shapes.rectangle(50, 50, 100, 80)], c.layer_id, "")
    c.add_vectors([o])
    c.settings.ask_tool = False
    win.new_toolpath("profile")
    tid = c.project.toolpaths[-1].id
    c.set_sheet(first.id)
    return c, first, second, tid


def test_toolpaths_of_another_sheet_are_not_called_not_calculated(rw):
    from iyicam.gui.dialogs import ExportDialog
    win, _ = rw
    c, first, second, tid = two_sheets(win)
    d = ExportDialog(c, win, only={tid})
    d.sheets.setCurrentIndex(d.sheets.findData("current"))
    d.preview()
    text = d.text.toPlainText()
    assert "not calculated" not in text and "Second" in text
    d.sheets.setCurrentIndex(d.sheets.findData("all"))
    d.preview()
    text = d.text.toPlainText()
    assert "Second" in text.split("\n")[0] and "G" in text
    # really not calculated: said so
    c.results.clear()
    d.preview()
    assert "not calculated" in d.text.toPlainText()
    d.reject()


def test_a_slow_preview_waits_for_the_last_click(rw, monkeypatch):
    from iyicam.gui.dialogs import ExportDialog
    win, _ = rw
    c, first, second, tid = two_sheets(win)
    c.set_sheet(second.id)
    d = ExportDialog(c, win)
    made = []
    real = d._preview
    monkeypatch.setattr(d, "_preview", lambda: (made.append(1), real()))
    d._last_preview_s = 1.0                                   # (as a big job takes)
    it = d.list.item(0)
    it.setCheckState(Qt.Checked)
    it.setCheckState(Qt.Unchecked)
    it.setCheckState(Qt.Checked)
    assert not made and d._soon.isActive()
    d._soon.stop()
    d._soon.timeout.emit()
    process()
    assert made == [1] and "G" in d.text.toPlainText()
    d.reject()


def test_the_post_writes_the_same_g_code_quicker():
    from iyicam.post.engine import _render
    assert _render("G1 X{x} Y{y:>6} ({name})", {"x": "1.5", "y": "2", "name": "a"}) == "G1 X1.5 Y     2 (a)"
    assert _render("{a[0]}", {"a": ["z"]}) == "z"                 # (what only str.format does: str.format)
    with pytest.raises(KeyError, match="unknown post variable"):
        _render("{nope}", {})


def test_toolpaths_of_another_sheet_are_saved_from_their_sheet_with_current_sheet_chosen(rw, tmp_path):
    """Saving with "Current sheet" while another sheet is open: saved from the sheet they are calculated on (it was refused,
    "the ticked toolpaths cut nothing on this sheet")."""
    from iyicam.gui.dialogs import ExportDialog
    win, _ = rw
    c, first, second, tid = two_sheets(win)
    d = ExportDialog(c, win, only={tid})
    d.sheets.setCurrentIndex(d.sheets.findData("current"))
    d.preview()
    text = d.text.toPlainText()
    assert "cut nothing" not in text and "G" in text and "Second" in text.split("\n")[0]
    assert d._saved_sheets() == [second]
    d.folder.setText(str(tmp_path / "out"))
    written = d._save()
    assert len(written) == 1 and written[0].exists() and "G" in written[0].read_text()
    d.reject()
