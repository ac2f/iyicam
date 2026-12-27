"""The settings of the person at this computer are never written by a test, and a settings file that cannot be read is kept."""
import json
from pathlib import Path

import pytest

from iyicam.core import paths


def test_outside_a_test_the_settings_folder_is_not_the_persons(monkeypatch):
    # (a window of a failed test is closed after the test, when the folder of the test is taken back: it saves its settings then)
    monkeypatch.undo()
    assert paths.user_dir() != Path.home() / ".iyicam" and Path.home() not in (paths.user_dir(), paths.user_dir().parent)


def test_a_window_left_open_by_a_test_does_not_write_into_the_persons_settings(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from gui_robot import rwin_gen
    real = Path.home() / ".iyicam" / "settings.json"
    before = real.read_bytes() if real.is_file() else None
    gen = rwin_gen(tmp_path, monkeypatch)
    next(gen)
    monkeypatch.undo()                                   # (what happens before the window goes, when a test fails)
    gen.close()
    assert (paths.user_dir() / "settings.json").is_file()
    assert (real.read_bytes() if real.is_file() else None) == before


@pytest.mark.parametrize("text", ['{"units": "inch", "recent_f', "[1, 2]", "\x00\x00\x00"])
def test_a_damaged_settings_file_is_kept_before_it_is_written_over(text):
    from iyicam.gui.settings import Settings
    f = paths.settings_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8")
    Settings.load().save()
    assert json.loads(f.read_text(encoding="utf-8"))["units"] == "mm"
    assert f.with_name("settings.damaged-1.json").read_text(encoding="utf-8") == text


def test_a_settings_file_that_is_not_there_leaves_nothing_behind():
    from iyicam.gui.settings import Settings
    assert Settings.load().units == "mm" and not list(paths.user_dir().glob("*damaged*"))
