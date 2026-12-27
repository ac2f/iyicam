"""The job report: in the language of the window, never calculating by itself, and saying what is old or missing."""
import json

import pytest

pytest.importorskip("PySide6.QtWidgets")
from gui_robot import rwin_gen  # noqa: E402
from PySide6.QtWidgets import QMessageBox  # noqa: E402

from iyicam import i18n  # noqa: E402
from iyicam.core import shapes  # noqa: E402
from iyicam.core.document import Selection, ToolpathDef, VectorObject  # noqa: E402
from iyicam.core.tooling import Tool  # noqa: E402
from iyicam.gui import main_window  # noqa: E402


@pytest.fixture()
def win(tmp_path, monkeypatch):
    for w, _robot in rwin_gen(tmp_path, monkeypatch):
        c = w.ctrl
        c.settings.auto_recalculate = False
        v = VectorObject([shapes.circle((100, 100), 30)], c.layer_id)
        c.sheet.vectors.append(v)
        for name in ("Cut <1>", "Other"):
            c.project.toolpaths.append(ToolpathDef(name=name, op="profile", tool=Tool(), params={"through": False, "cut_depth": 5.0},
                                                   selection=Selection(mode="vectors", vector_ids=[v.id])))
        c.recalculate()
        monkeypatch.setattr(main_window.QDesktopServices, "openUrl", lambda *a: True)
        yield w


def change(win):
    win.ctrl.project.toolpaths[0].params["cut_depth"] = 7.0
    win.ctrl.refresh_stale()
    assert win.ctrl.stale


def test_the_report_asks_before_it_calculates(win, tmp_path, monkeypatch):
    c = win.ctrl
    calls = []
    real = c.recalculate
    monkeypatch.setattr(c, "recalculate", lambda *a: (calls.append(a), real(*a)))
    monkeypatch.setattr(main_window, "save_file", lambda *a, **k: (str(tmp_path / "r.html"), ""))
    change(win)
    for answer, n, written in ((QMessageBox.Cancel, 0, False), (QMessageBox.No, 0, True), (QMessageBox.Yes, 1, True)):
        (tmp_path / "r.html").unlink(missing_ok=True)
        monkeypatch.setattr(QMessageBox, "question", lambda *a, r=answer, **k: r)
        win.job_report()
        assert len(calls) == n and (tmp_path / "r.html").is_file() is written
        if written:
            t = (tmp_path / "r.html").read_text(encoding="utf-8")
            assert ("Changed since it was calculated" in t) is (answer == QMessageBox.No)
            assert (">5 mm<" in t) and (">7 mm<" in t) is (answer == QMessageBox.Yes) and "Cut &lt;1&gt;" in t


def test_a_toolpath_that_is_not_calculated_is_named(win):
    c = win.ctrl
    c.results.pop((c.project.toolpaths[1].id, c.sheet.id))
    t = main_window.job_report_html(c)
    assert "Other" in t and "Not calculated" in t and "Total" in t
    c.project.toolpaths[1].selection = Selection(mode="layers", layer_ids=[c.project.add_layer("Empty").id])
    assert "Not calculated" not in main_window.job_report_html(c)        # (nothing of it is on the sheet)


def test_the_report_is_in_the_language_of_the_window(win):
    i18n.set_language("tr")
    try:
        t = main_window.job_report_html(win.ctrl)
    finally:
        i18n.set_language("en")
    assert "Takım yolu" in t and "Toplam" in t and "Kesim boyu" in t and "Total" not in t and "Cut length" not in t


def test_a_report_that_cannot_be_written_is_said(win, tmp_path, monkeypatch):
    said = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: said.append(a[-1]))
    monkeypatch.setattr(main_window, "save_file", lambda *a, **k: (str(tmp_path / "nowhere" / "r.html"), ""))
    win.job_report()
    win.save_toolpath_template()
    assert len(said) == 2


def test_a_template_calculates_only_its_own_toolpaths(win, tmp_path, monkeypatch):
    c = win.ctrl
    f = tmp_path / "t.icamtpl"
    monkeypatch.setattr(main_window, "save_file", lambda *a, **k: (str(f), ""))
    monkeypatch.setattr(main_window, "open_file", lambda *a, **k: str(f))
    c.project.toolpaths[1].selection = Selection(mode="layers", layer_ids=[c.layer_id])
    win.save_toolpath_template()
    change(win)
    old = c.project.toolpaths[0].id
    win.load_toolpath_template()
    assert len(c.project.toolpaths) == 4 and old in c.stale_ids
    assert c.project.toolpaths[3].id not in c.stale_ids and (c.project.toolpaths[3].id, c.sheet.id) in c.results
    said = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: said.append(a[-1]))
    for bad in ("{", "[]", json.dumps({"toolpaths": [{"x": 1}]})):
        f.write_text(bad, encoding="utf-8")
        win.load_toolpath_template()
    assert len(said) == 3 and len(c.project.toolpaths) == 4
