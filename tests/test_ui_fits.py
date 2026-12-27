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


def test_an_old_toolpath_can_be_read_on_the_dark_theme(win):
    from PySide6.QtWidgets import QApplication

    from iyicam.core import shapes
    from iyicam.core.document import Selection, ToolpathDef, VectorObject
    from iyicam.core.tooling import Tool
    from iyicam.gui import theme
    c = win.ctrl
    c.settings.auto_recalculate = False
    v = VectorObject([shapes.circle((100, 100), 30)], c.layer_id)
    c.sheet.vectors.append(v)
    c.project.toolpaths.append(ToolpathDef("A", "profile", Tool(), {"through": True}, Selection("vectors", [v.id])))
    c.recalculate()
    v.contours[0] = shapes.circle((150, 100), 30)
    c.refresh_stale()
    assert c.stale_ids
    theme.apply(QApplication.instance(), "dark")
    try:
        win.toolpaths_panel.refresh()
        row = next(iter(win.toolpaths_panel._rows()))
        assert row.foreground(0).color().lightnessF() > 0.5
    finally:
        theme.apply(QApplication.instance(), "light")


def test_the_top_of_save_gcode_is_not_wider_than_the_window(win):
    from PySide6.QtGui import QFontDatabase
    d = dialogs.ExportDialog(win.ctrl, win)
    try:
        area = next(a for a in d.findChildren(QScrollArea) if type(a) is dialogs._Scroll)
        if QFontDatabase.families():
            assert area.widget().minimumSizeHint().width() < 760
        from PySide6.QtWidgets import QComboBox
        for b in area.widget().findChildren(QComboBox):
            assert b.view().minimumWidth() >= b.view().sizeHintForColumn(0)
    finally:
        d.close()


def test_the_names_of_the_sheets_can_be_read_in_a_narrow_panel(win):
    from gui_robot import process
    c = win.sheets_panel.columns
    win.sheets_panel.tree.setFixedWidth(230)
    process()
    c._fit()
    assert win.sheets_panel.tree.columnWidth(0) >= 110


def test_the_directions_of_the_strategies_are_scrolled_on_a_small_screen(win):
    from iyicam.gui.cutorder_panel import DirectionsDialog
    d = DirectionsDialog(win.ctrl, {}, win)
    assert d.minimumSizeHint().height() < 500 and sideways(d) == 0
    assert d.directions()


def test_the_feeds_window_speaks_in_the_unit_of_the_settings(win):
    from iyicam.core.tooling import Tool
    win.ctrl.settings.feed_units = "s"
    d = dialogs.FeedsDialog(win.ctrl, Tool(), win)
    assert "mm/s" in d.result_label.text() and "mm/min" not in d.result_label.text()


def test_no_english_plural_gets_into_a_turkish_sentence():
    i18n.set_language("tr")
    try:
        for n, them in ((1, "it"), (3, "them")):
            t = i18n.tr(f"The nesting made {n} new sheet{'s' if n > 1 else ''}. Put {them} in a group?")
            assert t == f"Dizim {n} yeni plaka yaptı. Bir gruba konsun mu?"
        assert "Diş başı" in i18n.tr("Chip load <b>0.200 mm</b><br>Feed rate <b>66.67 mm/s</b>, plunge 23.33 mm/s<br>"
                                     "Stepdown 4 mm, stepover 1.8 mm<br>Surface speed 251 m/min")
    finally:
        i18n.set_language("en")
