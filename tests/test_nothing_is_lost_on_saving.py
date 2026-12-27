"""Saving never costs work: not that of another project, not the work of a window that is closed, not the list of tools."""
import json

import pytest

from iyicam.core import shapes
from iyicam.core.document import Project, VectorObject
from iyicam.core.tooling import Tool, ToolLibrary


@pytest.fixture
def desk(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QMessageBox
    from gui_robot import rwin_gen
    from iyicam.gui import main_window as mw
    gen = rwin_gen(tmp_path, monkeypatch)
    win, _ = next(gen)
    said, answer = [], {"is": QMessageBox.Yes}
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: said.append(a[2]) or answer["is"]))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: said.append(a[2]) or QMessageBox.Ok))
    typed = {}
    monkeypatch.setattr(mw, "save_file", lambda *a, **k: (str(tmp_path / typed["name"]), ""))
    yield win, said, answer, typed, tmp_path
    next(gen, None)


def draw(c, x=10):
    c.add_vectors([VectorObject([shapes.rectangle(x, 20, 50, 40)], c.layer_id)], "x")


def vectors(path):
    return len(Project.load(path).sheets[0].vectors)


@pytest.mark.parametrize("name,file", [("Plaka 1.5", "Plaka 1.5.icam"), ("Ahmet 3.2mm tabela", "Ahmet 3.2mm tabela.icam"),
                                       ("iş.ICAM", "iş.ICAM"), ("düz", "düz.icam"), ("model.dxf", "model.icam")])
def test_a_name_with_a_point_is_kept_whole(desk, name, file):
    win, _said, _answer, typed, tmp = desk
    draw(win.ctrl)
    typed["name"] = name
    assert win.save_project_as() and (tmp / file).is_file() and win.ctrl.project.path.name == file


def test_another_project_is_not_replaced_without_a_question(desk):
    from PySide6.QtWidgets import QMessageBox
    win, said, answer, typed, tmp = desk
    c = win.ctrl
    draw(c)
    c.save_project(tmp / "Plaka 1.icam")
    draw(c, 80)
    typed["name"] = "Plaka 1.5"
    assert win.save_project_as() and vectors(tmp / "Plaka 1.icam") == 1 and not said
    # the file window asked about "Eski", the file that is written is "Eski.icam": asked about here
    draw(c, 150)
    (tmp / "Eski.icam").write_bytes((tmp / "Plaka 1.icam").read_bytes())
    typed["name"], answer["is"] = "Eski", QMessageBox.No
    assert not win.save_project_as() and len(said) == 1 and vectors(tmp / "Eski.icam") == 1 and c.dirty


def test_a_window_does_not_close_when_its_project_could_not_be_saved(desk, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    win, said, answer, _typed, tmp = desk
    c = win.ctrl
    draw(c)
    c.save_project(tmp / "a.icam")
    draw(c, 80)

    def full(self, *a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(Project, "save", full)
    answer["is"] = QMessageBox.Save
    assert not win.close() and win.isVisible() and c.dirty
    assert any("No space left" in s for s in said)
    assert not win.save_project() and not win.close_tab() and win.ctrl is c and len(c.sheet.vectors) == 2
    answer["is"] = QMessageBox.Discard


def test_a_save_that_fails_leaves_the_file_as_it_was(tmp_path, monkeypatch):
    import os
    p = Project("a")
    f = tmp_path / "a.icam"
    p.save(f)
    before = f.read_bytes()
    monkeypatch.setattr(os, "fsync", lambda *_: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    p.name = "b"
    with pytest.raises(OSError):
        p.save(f)
    assert f.read_bytes() == before and [x.name for x in tmp_path.iterdir()] == ["a.icam"]


def test_a_damaged_list_of_tools_is_kept_aside(tmp_path):
    f = tmp_path / "tools.json"
    ToolLibrary([Tool("Benim 4 mm", diameter=4.0)], f).save()
    whole = f.read_text(encoding="utf-8")
    f.write_text(whole[:-40], encoding="utf-8")                    # (cut short: the power went)
    lib = ToolLibrary.load_or_default(f)
    assert lib.tools
    lib.save(f)                                                    # (the program goes on with the ready tools and saves them)
    kept = [x for x in tmp_path.iterdir() if x.name != "tools.json"]
    assert len(kept) == 1 and "Benim 4 mm" in kept[0].read_text(encoding="utf-8")
    ToolLibrary.load_or_default(f)
    assert len(list(tmp_path.iterdir())) == 2 and json.loads(f.read_text(encoding="utf-8"))["tools"]


def test_damaged_packages_presets_and_drawings_are_kept_aside_once(tmp_path, monkeypatch):
    monkeypatch.setenv("IYICAM_HOME", str(tmp_path))
    from iyicam.cam import tp_packages, tp_presets
    from iyicam.core.veclib import VectorLibrary
    for f, load in ((tp_packages.file(), tp_packages.load), (tp_presets.file(), tp_presets.load),
                    (VectorLibrary.default_path(), VectorLibrary.load)):
        load()
        assert not list(tmp_path.glob("*damaged*"))                # (no file yet: nothing to keep)
        f.write_text('{"mine": [1, 2', encoding="utf-8")
        load(), load()
        kept = list(tmp_path.glob("*damaged*"))
        assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == '{"mine": [1, 2', f
        kept[0].unlink()
        f.unlink()
