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
