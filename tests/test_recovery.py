"""Unsaved work kept aside while the program runs and offered back after it did not close (gui.recovery)."""
import json
import subprocess
import sys

import pytest

pytest.importorskip("PySide6.QtWidgets")

from gui_robot import populate, process, rwin_gen  # noqa: E402
from PySide6.QtWidgets import QMessageBox  # noqa: E402

from iyicam.gui import recovery  # noqa: E402


@pytest.fixture
def rwin(tmp_path, monkeypatch):
    yield from rwin_gen(tmp_path, monkeypatch)


def _dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def _as_if_it_crashed():
    for f in recovery.folder().glob("*.json"):
        note = json.loads(f.read_text(encoding="utf-8"))
        note["pid"] = _dead_pid()
        f.write_text(json.dumps(note), encoding="utf-8")


def test_an_unsaved_project_is_kept_aside_and_opened_again_after_a_crash(rwin, tmp_path, monkeypatch):
    win, _robot = rwin
    c = win.ctrl
    objs = populate(win, select=False)
    path = tmp_path / "job.icam"
    c.save_project(path)
    assert not c.dirty
    win.write_recovery()
    assert not list(recovery.folder().glob("*.icam"))         # (saved: nothing to keep)
    with c.edit("Delete"):
        c.project.remove_vectors([objs[0].id])
    assert c.dirty
    win.write_recovery()
    assert len(list(recovery.folder().glob("*.icam"))) == 1
    assert recovery.left_over() == []                        # (this program still runs: its copies are its own)
    assert path.stat().st_size > 0 and c.project.path == path and c.dirty     # (the project and its file untouched)
    n_left = len(c.sheet.vectors)
    # the program is gone without closing: the next one offers the project back, as it was, on its own file
    _as_if_it_crashed()
    assert len(recovery.left_over()) == 1
    c.dirty = False                                          # (opened in a tab of its own beside this one)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    assert win.offer_recovery() == 1
    process()
    r = win.ctrl
    assert r is not c and r.dirty and r.project.path == path and len(r.sheet.vectors) == n_left
    assert recovery.left_over() == []
    # saved: nothing kept aside any more
    r.save_project()
    win.write_recovery()
    assert not list(recovery.folder().glob("*.icam"))


def test_closing_on_purpose_or_saying_no_leaves_nothing_to_recover(rwin, monkeypatch):
    win, _robot = rwin
    c = win.ctrl
    populate(win, select=False)
    assert c.dirty
    win.write_recovery()
    _as_if_it_crashed()
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.No))
    assert win.offer_recovery() == 0 and recovery.left_over() == []      # (no: thrown away)
    c._recovery_due = True
    win.write_recovery()
    assert list(recovery.folder().glob("*.icam"))
    recovery.drop_all_of_this_program()                      # (what closing the window does)
    assert not list(recovery.folder().glob("*.icam"))


def test_a_copy_is_offered_though_its_program_number_is_in_use_again(rwin):
    win, _robot = rwin
    populate(win, select=False)
    win.write_recovery()
    note_file = next(recovery.folder().glob("*.json"))
    note = json.loads(note_file.read_text(encoding="utf-8"))
    assert isinstance(note["started"], int) and recovery.left_over() == []
    note["started"] -= 10_000_000                            # (the program before the restart had this number too)
    note_file.write_text(json.dumps(note), encoding="utf-8")
    assert len(recovery.left_over()) == 1
    recovery.drop_all_of_this_program()                      # (closing this one leaves the copy of that one)
    assert len(recovery.left_over()) == 1
    win.ctrl.dirty = False


def test_only_no_throws_the_unsaved_work_away(rwin, monkeypatch):
    win, _robot = rwin
    populate(win, select=False)
    win.write_recovery()
    _as_if_it_crashed()
    win.ctrl.dirty = False
    for answer, left in ((QMessageBox.Cancel, 1), (QMessageBox.No, 0)):
        monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, answer=answer, **k: answer))
        assert win.offer_recovery() == 0 and len(recovery.left_over()) == left
