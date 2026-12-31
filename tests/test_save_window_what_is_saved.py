"""The Save G-code window: what is ticked is what is saved, a file per group, and the revision counted for the toolpaths that are
in a file together."""
import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QMessageBox  # noqa: E402

from conftest import end_mill  # noqa: E402
from gui_robot import process, rwin_gen  # noqa: E402
from iyicam.core import shapes  # noqa: E402
from iyicam.core.document import Selection, ToolpathDef, VectorObject  # noqa: E402
from iyicam.service import ops  # noqa: E402


@pytest.fixture
def job(tmp_path, monkeypatch):
    """K1 and C1 in the group G, B1 in the group H, D1 in none; S1 on a second sheet."""
    gen = rwin_gen(tmp_path / "h", monkeypatch)
    win, _robot = next(gen)
    c, p = win.ctrl, win.ctrl.project
    second, layer, t = p.add_sheet("Iki", 600, 400), p.layers[0].id, {}
    for k, (name, group) in enumerate((("K1", "G"), ("D1", ""), ("C1", "G"), ("B1", "H"), ("S1", ""))):
        sheet = second if name == "S1" else p.sheets[0]
        v = VectorObject([shapes.rectangle(10 + 60 * k, 20, 40, 30)], layer, name)
        sheet.vectors.append(v)
        t[name] = ToolpathDef(name, "profile", end_mill(6), {"through": True}, Selection("vectors", [v.id]), sheet_ids=[sheet.id], group=group)
        p.toolpaths.append(t[name])
    c.recalculate()
    yield win, c, t, tmp_path / "nc"
    gen.close()


def window(win, out, only=None, name="{revision:03}_{toolpath_name}"):
    from iyicam.gui.dialogs import ExportDialog
    d = ExportDialog(win.ctrl, win, only=only)
    while d._name_rows.count() > 1:
        d._remove_prefix(d._name_rows.itemAt(0).layout())
    d._name_rows.itemAt(0).layout().itemAt(0).widget().setText(name)
    d.folder.setText(str(out))
    return d


def save(d, *names):
    """These toolpaths ticked and saved: the names of the files."""
    d._tick(lambda t: t.name in names)
    before = {f: f.read_bytes() for f in d_files(d)}
    d.save()
    d.saved_notice.done(QMessageBox.Ok)
    return sorted(f.stem for f in d_files(d) if before.get(f) != f.read_bytes())


def d_files(d):
    from pathlib import Path
    return [f for f in Path(d.folder.text()).rglob("*.*") if f.is_file()]


def row(d, name):
    return next(d.list.item(i) for i in range(d.list.count()) if d.ctrl.project.toolpath(d.list.item(i).data(Qt.UserRole)).name == name)


def test_every_combination_of_toolpaths_has_its_own_revision(job):
    win, c, _t, out = job
    d = window(win, out)
    assert d.rev_scope.currentData() == "set"
    assert save(d, "K1") == ["001_K1"] and save(d, "K1") == ["002_K1"]
    assert save(d, "K1", "C1") == ["001_K1+C1"] and save(d, "K1", "B1") == ["001_K1+B1"]
    assert save(d, "K1", "C1") == ["002_K1+C1"] and save(d, "K1") == ["003_K1"]
    d.close()
    d = window(win, out)                                    # (kept in the project)
    assert save(d, "K1", "B1") == ["002_K1+B1"]
    # files saved apart count apart, each for what is in it
    d.per_toolpath.setChecked(True)
    assert save(d, "K1", "C1") == ["001_C1", "004_K1"]
    d.close()


def test_a_number_typed_is_for_every_file_of_the_save(job):
    win, _c, _t, out = job
    d = window(win, out)
    d.per_toolpath.setChecked(True)
    d._tick(lambda t: t.name in ("K1", "C1"))
    d.revision.setValue(7)
    d.save()
    d.saved_notice.done(QMessageBox.Ok)
    assert sorted(f.stem for f in d_files(d)) == ["007_C1", "007_K1"]
    assert save(d, "C1") == ["008_C1"]
    d.close()


def test_toolpaths_never_saved_together_do_not_take_the_name_of_a_file_that_is_there(job):
    """Saved while the revision was counted for the sheet, or made again since: the next number, not the first once more."""
    win, _c, _t, out = job
    out.mkdir()
    for n in ("001_K1", "002_K1"):
        (out / f"{n}.tap").write_text("old")
    d = window(win, out)
    d.post.setCurrentIndex(next(i for i in range(d.post.count()) if d.ctrl.registry.posts[d.post.itemData(i)].extension == "tap"))
    assert save(d, "K1") == ["003_K1"] and save(d, "C1") == ["001_C1"]
    assert (out / "001_K1.tap").read_text() == "old"
    d.close()


def test_a_scope_kept_from_before_is_not_taken_for_a_choice(job):
    win, c, _t, out = job
    c.project.metadata["revisions"] = {"project": 1, "groups": {}, "scope": "sheet", "rule": "every"}
    c.settings.remember("export_gcode", {"rev_scope": "sheet"})
    d = window(win, out)
    assert d.rev_scope.currentData() == "set"
    d.rev_scope.setCurrentIndex(d.rev_scope.findData("sheet"))              # (chosen now: it stays)
    d.close()
    d = window(win, out)
    assert d.rev_scope.currentData() == "sheet"
    d.close()


def test_a_file_for_each_group(job):
    win, _c, _t, out = job
    d = window(win, out)
    d.per_group.setChecked(True)
    assert save(d, "K1", "C1", "B1", "D1") == ["001_B1", "001_D1", "001_K1+C1"]
    text = next(f for f in d_files(d) if f.stem == "001_K1+C1").read_text()
    assert "( K1 -" in text and "( C1 -" in text and "( D1 -" not in text and "( B1 -" not in text
    d.close()
    d = window(win, out, name="is_{group}")                 # (the way of saving is remembered; {group} is that of the file)
    assert d.per_group.isChecked()
    assert save(d, "K1", "C1", "B1", "D1") == ["is_D1", "is_G", "is_H"]
    d.close()
    d = window(win, out, name="job")
    assert save(d, "K1", "C1", "B1", "D1") == ["job_D1", "job_G", "job_H"]
    d.close()


def test_the_files_are_listed_with_what_is_in_them(job):
    win, _c, _t, out = job
    d = window(win, out)
    d.per_group.setChecked(True)
    save(d, "K1", "C1")
    d._tick(lambda t: t.name in ("K1", "C1", "B1"))
    rows = [[d.made.topLevelItem(i).text(k) for k in range(3)] for i in range(d.made.topLevelItemCount())]
    assert [r[0].rsplit(".", 1)[0] for r in rows] == ["002_K1+C1", "001_B1"] and [r[1] for r in rows] == ["K1 + C1", "B1"]
    assert rows[0][2].startswith("1 ") and rows[1][2] == "-"
    d.close()


def test_what_was_saved_is_not_saved_again_with_the_next_choice(job):
    win, _c, _t, out = job
    d = window(win, out)
    d.show()
    process()

    def click(name, what=QTest.mouseClick):
        r = d.list.visualItemRect(row(d, name))
        what(d.list.viewport(), Qt.LeftButton, Qt.NoModifier, r.center())       # (beside the box, on the name)
    click("K1")
    assert row(d, "K1").checkState() == Qt.Checked
    d.save()
    d.saved_notice.done(QMessageBox.Ok)
    assert not d.chosen()
    click("C1")
    d.save()
    d.saved_notice.done(QMessageBox.Ok)
    assert sorted(f.stem for f in d_files(d)) == ["001_C1", "001_K1"]
    click("B1")
    click("B1")
    assert not d.chosen()                                   # (a second click takes the tick away)
    d.close()


def test_the_rows_of_the_sheet_and_what_is_ticked(job):
    win, c, t, out = job
    d = window(win, out)
    assert d.sheets.currentData() == c.sheet.id and row(d, "S1").isHidden() and not row(d, "K1").isHidden()
    d.tick_listed()
    assert {c.project.toolpath(i).name for i in d.chosen()} == {"K1", "C1", "B1", "D1"}
    d.sheets.setCurrentIndex(d.sheets.findData(t["S1"].sheet_ids[0]))
    assert not row(d, "K1").isHidden() and not row(d, "S1").isHidden()       # (ticked: never saved unseen)
    d._tick(lambda x: False)
    assert row(d, "K1").isHidden()
    d.sheets.setCurrentIndex(0)
    assert not any(d.list.item(i).isHidden() for i in range(d.list.count()))
    d.close()
    d = window(win, out, only={t["K1"].id, t["S1"].id})     # (asked for by name, on two sheets: both)
    assert d.sheets.currentData() == "all" and len(d.files(texts=False)) == 2
    d.close()


def test_the_toolpaths_selected_in_the_panel_are_ticked(job, monkeypatch):
    from iyicam.gui import main_window
    win, c, t, _out = job
    opened = []

    class Shown(main_window.ExportDialog):
        def exec(self):
            opened.append(self.chosen())
            self.close()
    monkeypatch.setattr(main_window, "ExportDialog", Shown)
    win.toolpaths_panel.select_ids([t["C1"].id])
    win.export_gcode()
    win.toolpaths_panel.tree.clearSelection()
    win.export_gcode()
    assert opened == [{t["C1"].id}, set()]


def test_the_settings_and_the_gcode_are_opened_when_they_are_wanted(job):
    win, _c, t, out = job
    d = window(win, out, only={t["K1"].id})
    d.show()
    process()
    assert not d.settings_pane.isVisible() and not d.view.isVisible() and d.made.isVisible() and d.folder.isVisible()
    high = d.list.height()
    d.gcode_on.setChecked(True)
    process()
    assert d.view.isVisible() and d.view.height() > 60 and "K1" in d.text.toPlainText() and d.list.height() > high * 0.5
    d.close()
    d = window(win, out)
    assert d.gcode_on.isChecked() and not d.settings_on.isChecked() and not d.view.isHidden()
    d.close()


def test_the_service_makes_a_file_for_each_group(job):
    _win, c, _t, _out = job
    p = {"project": c.project.to_dict(), "post": "mach3", "file_name": "is", "per_group": True, "sheets": [c.project.sheets[0].id]}
    assert sorted(f["name"].rsplit(".", 1)[0] for f in ops.op_gcode(p)["files"]) == ["is_D1", "is_G", "is_H"]
    r = ops.op_gcode({**p, "name_parts": ["{sheet_number}{group}"]})
    assert sorted(f["name"].rsplit(".", 1)[0] for f in r["files"]) == ["1G", "1H", "1_D1"]
