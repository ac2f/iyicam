"""A project file that another program saved after it was opened here is not written over without a word."""
import os

import pytest

from iyicam.core.document import Project

pytest.importorskip("PySide6.QtWidgets")
from gui_robot import rwin_gen  # noqa: E402
from PySide6.QtWidgets import QMessageBox  # noqa: E402

from iyicam.gui import recovery  # noqa: E402


@pytest.fixture()
def win(tmp_path, monkeypatch):
    for w, _robot in rwin_gen(tmp_path, monkeypatch):
        yield w


@pytest.fixture()
def opened(win, tmp_path):
    """``(window, file)``: the project open here, and saved by another program since."""
    f = tmp_path / "job.icam"
    Project("one").save(f)
    win.open_project(str(f))
    other = Project.load(f)
    other.add_layer("Theirs")
    other.save(f)
    win.ctrl.project.add_layer("Mine")
    win.ctrl.dirty = True
    return win, f


def layers(f):
    return [la.name for la in Project.load(f).layers]


def press(monkeypatch, text):
    """The box is answered with this button; what it said is kept."""
    said = []

    def run(box):
        said.append(box.text())
        b = next(b for b in box.buttons() if text in b.text() or box.standardButton(b) == text)
        monkeypatch.setattr(QMessageBox, "clickedButton", lambda self: b)
        return 0
    monkeypatch.setattr(QMessageBox, "exec", run)
    return said


def test_the_stamp_knows_a_change_from_a_touch(tmp_path):
    f = tmp_path / "a.icam"
    p = Project("a")
    assert not p.changed_on_disk()
    p.save(f)
    assert not p.changed_on_disk()
    os.utime(f, (1, 1))                                    # (copied back, touched by a sync: the same file)
    assert not p.changed_on_disk()
    p.load_state(p.to_dict())                              # (undo)
    assert p.disk and not p.changed_on_disk()
    q = Project.load(f)
    q.name = "b"
    q.save(f)
    assert p.changed_on_disk() and not q.changed_on_disk()
    f.unlink()
    assert not p.changed_on_disk()


def test_a_change_within_the_same_step_of_the_clock_is_seen(tmp_path):
    f = tmp_path / "a.icam"
    p = Project("a")
    p.save(f)
    when = f.stat().st_mtime_ns
    q = Project.load(f)
    q.name = "b"                                            # (as long as before)
    q.save(f)
    os.utime(f, ns=(when, when))
    assert p.changed_on_disk() and not q.changed_on_disk()


def test_an_old_file_is_not_read_again_to_know_it_is_the_same(tmp_path, monkeypatch):
    f = tmp_path / "a.icam"
    Project("a").save(f)
    os.utime(f, (1000, 1000))
    p = Project.load(f)
    os.utime(f, (2000, 2000))
    assert not p.changed_on_disk()                         # (touched: read once)
    monkeypatch.setattr(type(f), "read_bytes", lambda self: pytest.fail("read again"))
    assert not p.changed_on_disk()


def test_saving_asks_and_cancel_writes_nothing(opened, monkeypatch):
    win, f = opened
    said = press(monkeypatch, "Cancel")
    assert win.save_project() is False and win.ctrl.dirty
    assert "job.icam" in said[0] and "Theirs" in layers(f) and "Mine" not in layers(f)


def test_saving_over_it_when_told_and_not_asked_again(opened, monkeypatch):
    win, f = opened
    said = press(monkeypatch, "Write over it")
    assert win.save_project() and "Mine" in layers(f)
    assert win.save_project() and len(said) == 1


def test_saving_under_another_name_keeps_both(opened, monkeypatch, tmp_path):
    from iyicam.gui import main_window
    win, f = opened
    press(monkeypatch, "Save under another name")
    monkeypatch.setattr(main_window, "save_file", lambda *a, **k: (str(tmp_path / "job 2.icam"), ""))
    assert win.save_project()
    assert "Theirs" in layers(f) and "Mine" in layers(tmp_path / "job 2.icam")


def test_opening_it_again_offers_the_new_file(opened, monkeypatch):
    win, f = opened
    n = win.tabs.count()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.No)
    win.open_project(str(f))
    assert "Mine" in [la.name for la in win.ctrl.project.layers]
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    win.open_project(str(f))
    assert "Theirs" in [la.name for la in win.ctrl.project.layers] and not win.ctrl.dirty and win.tabs.count() == n
    assert not win.ctrl.project.changed_on_disk()


def test_a_project_opened_again_after_a_crash_still_knows(opened):
    win, f = opened
    c = win.ctrl
    recovery.write(c)
    k = recovery.key_of(c)
    note = dict(recovery._notes())[k]
    recovery.restore(c, k, note)
    assert c.project.path == f and c.project.changed_on_disk()
