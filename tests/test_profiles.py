"""Profiles of the screw holes and of the nesting: settings kept under names and chosen from a list."""
import json

import pytest

pytest.importorskip("PySide6.QtWidgets")

from gui_robot import populate, rwin_gen  # noqa: E402
from PySide6.QtWidgets import QInputDialog, QMessageBox  # noqa: E402

from iyicam.core import shapes  # noqa: E402
from iyicam.core.document import VectorObject  # noqa: E402
from iyicam.gui import profiles  # noqa: E402
from iyicam.gui.dialogs import CommandDialog, NestingDialog  # noqa: E402


@pytest.fixture
def win(tmp_path, monkeypatch):
    yield from ((w for w, _ in rwin_gen(tmp_path, monkeypatch)))


def new(bar, monkeypatch, name):
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: (name, True)))
    bar.save_new()


def choose(bar, name):
    i = bar.box.findData(name)
    assert i >= 0
    bar.box.setCurrentIndex(i)
    bar.box.activated.emit(i)


def screws(win):
    return CommandDialog(win.ctrl, win.ctrl.registry.commands["create.screw_holes"], win)


def test_screw_hole_profiles_are_saved_chosen_changed_and_deleted(win, monkeypatch):
    d = screws(win)
    w, bar = d.form.widgets, d.profiles
    assert bar.name() == "" and not bar.save_button.isEnabled() and not bar.delete_button.isEnabled()
    w["diameter"].setValue(3.0)
    w["top_on"].setChecked(False)
    new(bar, monkeypatch, "PVC")
    w["diameter"].setValue(5.0)
    w["top_on"].setChecked(True)
    new(bar, monkeypatch, "MDF")
    choose(bar, "PVC")
    assert w["diameter"].value() == 3.0 and not w["top_on"].isChecked()
    assert bar.changed.isHidden()
    w["diameter"].setValue(3.5)
    assert not bar.changed.isHidden() and bar.save_button.isEnabled()
    choose(bar, "PVC")                                     # (chosen again: what was changed is taken back)
    assert w["diameter"].value() == 3.0
    w["diameter"].setValue(3.5)
    bar.save()
    assert bar.changed.isHidden() and profiles.load(bar.key)["PVC"]["diameter"] == 3.5
    assert profiles.load(bar.key)["MDF"]["diameter"] == 5.0
    d.values()                                             # (OK)
    again = screws(win)
    assert again.profiles.name() == "PVC" and again.form.widgets["diameter"].value() == 3.5
    assert again.profiles.changed.isHidden()
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    again.profiles.delete()
    assert list(profiles.load(bar.key)) == ["MDF"] and again.profiles.name() == ""
    assert again.form.widgets["diameter"].value() == 3.5   # (the window stays as it is)


def test_nesting_profiles_leave_the_sheet_size_alone_and_are_not_the_screw_holes(win, monkeypatch):
    populate(win)
    win.ctrl.add_vectors([VectorObject([shapes.circle((60, 60), r)], win.ctrl.layer_id, n)
                          for r, n in ((15, "Hole in the panel"), (6, "Piece in that hole"))], select=False)
    win.ctrl.select([])
    d = NestingDialog(win.ctrl, win)
    w = d.form.widgets
    w["margin"].setValue(7.0)
    w["group_inner"].setChecked(True)
    new(d.profiles, monkeypatch, "Tight")
    assert "width" not in profiles.load("nesting")["Tight"]
    n = len(d.parts)
    w["margin"].setValue(20.0)
    w["group_inner"].setChecked(False)
    w["width"].setValue(1234.0)
    assert len(d.parts) != n
    choose(d.profiles, "Tight")
    assert w["margin"].value() == 7.0 and w["width"].value() == 1234.0
    assert len(d.parts) == n                               # (the parts are found again, as by hand)
    assert screws(win).profiles.box.findData("Tight") < 0


def test_a_name_that_exists_is_replaced_only_when_said_so(win, monkeypatch):
    d = screws(win)
    new(d.profiles, monkeypatch, "PVC")
    d.form.widgets["diameter"].setValue(9.0)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.No))
    new(d.profiles, monkeypatch, "pvc")
    assert profiles.load(d.profiles.key)["PVC"]["diameter"] == 4.0
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    new(d.profiles, monkeypatch, "pvc")
    assert {k: v["diameter"] for k, v in profiles.load(d.profiles.key).items()} == {"PVC": 9.0}


def test_a_profile_made_in_another_program_stays_and_a_broken_file_is_set_aside(win, monkeypatch):
    d = screws(win)
    profiles.save(d.profiles.key, "Other", {"diameter": 6.0, "keep_from": "gone", "room": "x"})     # (another iyiCAM)
    new(d.profiles, monkeypatch, "Mine")
    assert set(profiles.load(d.profiles.key)) == {"Other", "Mine"}
    choose(d.profiles, "Other")                            # (what cannot be used is as the program comes)
    v = d.form.values()
    assert v["diameter"] == 6.0 and v["keep_from"] == "toolpaths" and v["room"] == 1.0
    profiles.file().write_text("{broken", encoding="utf-8")
    assert profiles.load(d.profiles.key) == {}
    assert profiles.file().with_name("profiles.json.bad").read_text(encoding="utf-8") == "{broken"
    profiles.save("nesting", "N", {"margin": 1.0})
    assert json.loads(profiles.file().read_text(encoding="utf-8"))["profiles"] == {"nesting": {"N": {"margin": 1.0}}}


def test_other_commands_have_no_profiles(win):
    assert CommandDialog(win.ctrl, win.ctrl.registry.commands["create.spiral"], win).profiles is None
