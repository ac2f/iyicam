"""The window in Turkish: the texts shown are translated, the program reads back its English words."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCALE = ROOT / "iyicam" / "locale"


def test_every_translation_keeps_the_values_it_is_given():
    for f in LOCALE.glob("*.json"):
        d = json.loads(f.read_text(encoding="utf-8"))
        for en, out in d.items():
            assert isinstance(out, str) and out, (f.name, en)
            have = set(re.findall(r"\{\d+\}", out))
            assert have <= set(re.findall(r"\{\d+\}", en)), (f.name, en, out)


def test_words_patterns_shortcuts_and_lines():
    from iyicam import i18n
    try:
        i18n.set_language("tr")
        assert i18n.tr("Copy") == "Kopyala"
        assert i18n.tr("Cut (Ctrl+X)") == "Kes (Ctrl+X)"                       # (a tip with its keys)
        assert i18n.tr("3 vectors joined into 1") == "3 vektör 1 vektörde birleştirildi"
        assert i18n.tr("Copy\tCtrl+C") == "Kopyala\tCtrl+C"                     # (the menu of the right button)
        assert i18n.tr("Profile...") == "Profil..."                            # (a name that opens a window)
        assert i18n.tr("Cut kesim01") == "Cut kesim01"    # (a pattern of one word does not take any text after it)
        assert i18n.tr("Save As") == "Farklı Kaydet"                           # (a menu text without its & and ...)
        assert i18n.tr("Something the program never says") == "Something the program never says"
        assert i18n.tr("Copy\nPaste") == "Kopyala\nYapıştır"                   # (lines put together)
    finally:
        i18n.set_language("en")
    assert i18n.tr("Copy") == "Copy"


SCRIPT = r'''
import sys
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QTreeWidgetItem, QMenu
from PySide6.QtGui import QAction
app = QApplication([])
from iyicam.gui import i18n_qt
i18n_qt.install("tr")
shown = lambda cls, name: getattr(getattr(cls, name), "__wrapped__", getattr(cls, name))
out = {}
a = QAction("&Copy")
out["action"] = [a.text(), shown(QAction, "text")(a)]
m = QMenu()
sub = m.addMenu("&File")
out["menu"] = [sub.menuAction().text(), sub.title(), shown(QAction, "text")(sub.menuAction())]
c = QComboBox()
c.addItem("Climb", "climb")
c.addItems(["Conventional"])
out["combo"] = [c.currentText(), c.itemText(1), shown(QComboBox, "currentText")(c), c.findText("Conventional"),
                c.currentData()]
c.setCurrentText("Conventional")
out["combo_set"] = c.currentIndex()
l = QLabel("Thickness")
out["label"] = [l.text(), shown(QLabel, "text")(l)]
t = QTreeWidgetItem(["Layer", "my own name"])
out["item"] = [t.text(0), shown(QTreeWidgetItem, "text")(t, 0), t.text(1)]
from iyicam.builtins import ensure_registered
from iyicam.core.registry import REGISTRY
from iyicam.gui.controller import Controller
from iyicam.gui.main_window import MainWindow
from iyicam.gui.settings import Settings
from iyicam.gui import shortcuts
ensure_registered(REGISTRY)
st = Settings()
st.save = lambda *a, **k: None
win = MainWindow(Controller(REGISTRY, st))
bar = win.menuBar().actions()
out["bar"] = [[x.text(), shown(QAction, "text")(x)] for x in bar]
out["ids"] = sorted(shortcuts.collect(win.menuBar()))[:400]
import json
print(json.dumps(out))
'''


def _run(lang_env=None):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, "-c", SCRIPT], cwd=ROOT, env=env, capture_output=True, text=True,
                       encoding="utf-8", timeout=180)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_the_window_shows_turkish_and_reads_back_english():
    out = _run()
    assert out["action"] == ["&Copy", "&Kopyala"]
    assert out["menu"] == ["&File", "&File", "&Dosya"]                 # (the menu paths stay English)
    assert out["combo"][:3] == ["Climb", "Conventional", "Tırmanma (climb)"]
    assert out["combo"][3] == 1 and out["combo"][4] == "climb" and out["combo_set"] == 1
    assert out["label"] == ["Thickness", "Kalınlık"]
    assert out["item"] == ["Layer", "Katman", "my own name"]
    shown = {en: tr for en, tr in out["bar"]}
    assert shown["&File"] == "&Dosya" and shown["&Toolpaths"] == "&Takım Yolları"
    assert all(en != tr for en, tr in out["bar"] if en != "Model"), out["bar"]   # (every menu; "Model" is Turkish too)
    # the ids of the keyboard shortcuts (kept in the settings) are the English menu paths
    assert "Edit/Undo" in out["ids"] and not any("Düzen" in i for i in out["ids"])


def test_a_status_of_several_messages_is_translated_message_by_message():
    from iyicam import i18n
    try:
        i18n.set_language("tr")
        assert i18n.tr("2 pieces · ⚠ Weld: 1 open vector(s) have no area and stay as they are") == \
            "2 parça · ⚠ Kaynat: 1 açık vektörün alanı yok, olduğu gibi kaldı"
        assert i18n.tr("Nothing selected · 4 vector(s) on the sheet") == "Seçili yok · plakada 4 vektör"    # (one text)
        assert i18n.tr("Vector check: 1 open, 2 crossing.") == "Vektör denetimi: 1 açık, 2 kendini kesen."
        assert i18n.tr("Vector check: 3 gaps.") == "Vektör denetimi: 3 aralıklı."
        assert i18n.tr("My part · another") == "My part · another"
        assert i18n.tr("5 screw hole(s), kept clear of the vectors; 1 moved off their even place") == \
            "5 vida deliği, vektörlerden uzak tutuldu; 1 tanesi düz yerinden kaydırıldı"
    finally:
        i18n.set_language("en")


def test_every_warning_of_the_commands_and_toolpaths_is_in_turkish():
    """The texts of ``warn``, ``message`` and ``CommandError`` in the source, with a number or a name in the places of values."""
    import ast
    from iyicam import i18n

    def texts(n):
        """(one text, or both of ``a if x else b``)"""
        return [text(x) for x in ((n.body, n.orelse) if isinstance(n, ast.IfExp) else (n,))]

    def text(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            return n.value
        if isinstance(n, ast.JoinedStr):
            return "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in n.values)
        return None

    TOLD = ("warn", "message", "CommandError", "showMessage", "addAction", "_act", "setToolTip", "setStatusTip", "QLabel",
            "QCheckBox", "QRadioButton", "QPushButton", "QGroupBox", "setWindowTitle", "PostEditError")
    ENGLISH = re.compile(r"\b(the|does|were|some|this|which)\b")          # (words no Turkish text has)
    missing, half = [], []
    try:
        i18n.set_language("tr")
        for folder in ("builtins", "cam", "nesting", "gui", "post"):
            for f in sorted((ROOT / "iyicam" / folder).rglob("*.py")):
                for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
                    if not isinstance(n, ast.Call) or not n.args:
                        continue
                    name = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
                    for t in texts(n.args[0]) if name in TOLD else ():
                        if not t or len(re.findall("[a-z]{2,}", t)) < 3:
                            continue
                        said = {i18n.tr(x) for x in (t.replace("{}", v) for v in ("7", "Abc")) if i18n.tr(x) != x}
                        if not said:
                            missing.append((f.name, n.lineno, t))
                        elif all(ENGLISH.search(re.sub(r"<[^>]*>|\{[^}]*\}", "", x)) for x in said):
                            half.append((f.name, n.lineno, t, said))      # ("... some of the selected vektör")
    finally:
        i18n.set_language("en")
    assert not missing
    assert not half


def test_the_sheets_of_a_message_are_called_as_in_the_list_of_sheets():
    """("... (Plaka 1)" beside "... (Sheet 2)")"""
    from iyicam import i18n
    try:
        i18n.set_language("tr")
        for n in (1, 2, 13):
            assert i18n.tr(f"Sheet {n}") == f"Plaka {n}"
            assert i18n.tr(f"a: cuts 2.0 mm outside the sheet (Sheet {n})").endswith(f"(Plaka {n})")
        assert i18n.tr("a: cuts 2.0 mm outside the sheet (Sheet metal)").endswith("(Sheet metal)")
    finally:
        i18n.set_language("en")


def test_only_a_count_stands_before_the_word_that_is_counted():
    from iyicam import i18n
    try:
        i18n.set_language("tr")
        assert i18n.tr("3 vectors") == "3 vektör"
        assert "serbest" in i18n.tr("Delik cuts inside parts that 'Kesim' has already cut free: move it before 'Kesim'")
        assert i18n.tr("Something unheard of about the vectors") == "Something unheard of about the vectors"
        assert i18n.tr("Name of the group in Logos ▸ Signs:") == "Logos ▸ Signs içindeki grubun adı:"
    finally:
        i18n.set_language("en")
