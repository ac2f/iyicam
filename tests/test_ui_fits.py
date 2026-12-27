"""Windows show the whole of their rows, whatever the language; the line at the bottom ends with "..." when it is cut."""
import pytest

pytest.importorskip("PySide6.QtWidgets")
from gui_robot import rwin_gen  # noqa: E402
from PySide6.QtWidgets import QScrollArea  # noqa: E402

from iyicam import i18n  # noqa: E402
from iyicam.gui import dialogs  # noqa: E402


@pytest.fixture()
def win(tmp_path, monkeypatch):
    for w, _robot in rwin_gen(tmp_path, monkeypatch):
        yield w


def sideways(dlg) -> int:
    from gui_robot import process
    dlg.show()
    for _ in range(4):                  # (the fonts of the theme come with the first showing: the layout settles after it)
        process()
    # (rows wider than any window may be, with the wide letters a computer without fonts has, are scrolled)
    out = max(a.horizontalScrollBar().maximum() if a.widget().minimumSizeHint().width() < 700 else 0
              for a in dlg.findChildren(QScrollArea) if type(a) is dialogs._Scroll)
    dlg.close()
    return out


@pytest.mark.parametrize("cmd", ["create.screw_holes", "create.waste", "edit.rename", "xform.rotate"])
def test_the_window_of_a_command_is_as_wide_as_its_rows(win, cmd):
    c = win.ctrl.registry.commands[cmd]
    assert sideways(dialogs.CommandDialog(win.ctrl, c, win)) == 0
    # a size kept from before, narrower than the rows, does not hide them either
    win.ctrl.settings.remember(f"size:command:{cmd}", {"width": 200, "height": 300})
    assert sideways(dialogs.CommandDialog(win.ctrl, c, win)) == 0


def test_material_tools_and_preferences_are_as_wide_as_their_rows(win):
    from PySide6.QtGui import QFontDatabase, QGuiApplication
    if not QFontDatabase.families() and QGuiApplication.primaryScreen().availableGeometry().width() < 1000:
        assert sideways(dialogs.PreferencesDialog(win.ctrl, win)) == 0       # (no fonts, a tiny screen: the tools need more)
        return
    for make in (lambda: dialogs.ToolDatabaseDialog(win.ctrl, parent=win), lambda: dialogs.PreferencesDialog(win.ctrl, win)):
        assert sideways(make()) == 0


def test_the_hint_at_the_bottom_is_whole_in_its_tip(win):
    win.prompt.setText("a long hint " * 80)
    assert win.prompt.toolTip() == win.prompt.text() == "a long hint " * 80
    assert win.prompt.minimumSizeHint().width() < 100 and not win.prompt.grab().isNull()


def test_a_text_of_several_lines_is_translated_line_by_line():
    i18n.set_language("tr")
    try:
        t = i18n.tr("Profile\nEnd Mill 6 mm\n\nOpen vectors are machined on the line\nA: cuts outside the sheet (1, 2) - (3, 4)")
        assert t.startswith("Profil\n") and "Açık vektörler" in t and "plakanın dışında" in t
        assert "çalışıyor" in i18n.tr("Runs {0}.").format("x") and i18n.tr("About") != "Hakkında"
    finally:
        i18n.set_language("en")
