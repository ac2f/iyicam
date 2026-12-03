"""A project is opened with the toolpaths it was saved with: nothing is calculated again, also when vectors were moved after the
calculation. And the folder its G-code was last saved in can be opened."""
import json

import pytest

pytest.importorskip("PySide6.QtWidgets")

from gui_robot import process, rwin_gen  # noqa: E402
from PySide6.QtGui import QDesktopServices  # noqa: E402
from PySide6.QtWidgets import QMessageBox  # noqa: E402
from test_cutedit import parts  # noqa: E402

from iyicam.core.geom import Transform  # noqa: E402
from iyicam.gui import recovery  # noqa: E402
from iyicam.gui.controller import Controller  # noqa: E402
from iyicam.gui.settings import Settings  # noqa: E402


@pytest.fixture
def win(tmp_path, monkeypatch):
    yield from ((w for w, _ in rwin_gen(tmp_path / "h", monkeypatch)))


@pytest.fixture
def calls(monkeypatch):
    out = []
    real = Controller.recalculate
    monkeypatch.setattr(Controller, "recalculate", lambda self, *a, **k: (out.append(1), real(self, *a, **k))[1])
    return out


def moves(c):
    return {k: [[(type(m).__name__, round(getattr(m, "x", 0), 6), round(getattr(m, "y", 0), 6), round(getattr(m, "z", 0), 6))
                 for m in tp.moves] for tp in r.toolpaths] for k, r in c.results.items()}


def two_toolpaths(win):
    """Two toolpaths, of different vectors, calculated."""
    import copy
    c, t, objs = parts(win, auto=False)
    t2 = copy.deepcopy(t)
    t2.id, t2.name = "second", "Second"
    t.selection.vector_ids, t2.selection.vector_ids = [objs[0].id], [objs[1].id]
    c.add_toolpath(t2)
    c.recalculate()
    process()
    assert not c.stale and len(c.results) == 2
    return c, t, t2, objs


def move(c, o, dx=300.0, dy=150.0):
    with c.edit("Move"):
        c.project.sheets[0].vector(o.id).transform(Transform.translate(dx, dy))


@pytest.mark.parametrize("setting", [False, True])
def test_vectors_moved_and_saved_open_with_the_toolpaths_as_they_were(win, calls, tmp_path, setting):
    c, t, t2, objs = two_toolpaths(win)
    c.settings.calculate_on_open = setting
    before = moves(c)
    move(c, objs[0])
    assert c.stale_ids == {t.id}
    path = tmp_path / "a.icam"
    for _ in range(2):                                    # (saved, opened and saved again: nothing is lost on the way)
        c.save_project(path)
        calls.clear()
        c.open_project(path)
        process()
        assert not calls and moves(c) == before
        assert c.stale and c.stale_ids == {t.id}          # (the one that is old is marked, the other is not)
    c.recalculate()                                       # (asked for: now it follows the vector)
    assert not c.stale and moves(c) != before


def test_calculated_again_the_toolpath_is_round_the_moved_vector(win, tmp_path):
    c, t, t2, objs = two_toolpaths(win)
    move(c, objs[0])
    c.recalculate()
    bb = c.project.sheets[0].vector(objs[0].id).bbox()
    cut = [m for r in c.results_for(t) for tp in r.toolpaths for m in tp.moves if type(m).__name__ in ("Feed", "ArcMove")]
    assert min(m.x for m in cut) >= bb.xmin - 10 and max(m.x for m in cut) <= bb.xmax + 10
    assert min(m.y for m in cut) >= bb.ymin - 10 and max(m.y for m in cut) <= bb.ymax + 10


def test_a_file_without_kept_toolpaths_is_not_calculated_by_opening_it(win, calls, tmp_path):
    c, t, t2, objs = two_toolpaths(win)
    path = tmp_path / "old.icam"
    c.save_project(path)
    d = json.loads(path.read_text(encoding="utf-8"))
    kept = d.pop("calc")
    path.write_text(json.dumps(d), encoding="utf-8")
    calls.clear()
    c.open_project(path)
    assert not calls and not c.results and c.stale
    kept.pop("sigs")                                      # (as the version before wrote them, of a project that differs)
    kept["sig"] = "other"
    path.write_text(json.dumps({**d, "calc": kept}), encoding="utf-8")
    c.open_project(path)
    assert not calls and len(c.results) == 2 and c.stale_ids == {t.id, t2.id}


def test_the_setting_of_an_older_settings_file_is_not_carried_over(win):
    s = Settings()
    s.calculate_on_open, s.auto_recalculate, s.calc_mode = True, True, 2
    s.save()
    got = Settings.load()
    assert got.calculate_on_open is False and got.auto_recalculate is True
    got.calculate_on_open = True
    got.save()
    assert Settings.load().calculate_on_open is True


def test_a_duplicated_tab_and_a_recovered_project_keep_their_toolpaths(win, calls, monkeypatch):
    c, t, t2, objs = two_toolpaths(win)
    before = moves(c)
    move(c, objs[0])
    calls.clear()
    win.duplicate_tab(win.tabs.currentIndex())
    assert win.ctrl is not c and moves(win.ctrl) == before and win.ctrl.stale_ids == {t.id}
    assert recovery.write(c) is not None
    calc = recovery.folder() / f"{recovery.key_of(c)}.calc"
    stamp = calc.stat().st_mtime_ns
    recovery.write(c)
    assert calc.stat().st_mtime_ns == stamp               # (not calculated again: not written again)
    new = win._new_tab()
    recovery.restore(new, recovery.key_of(c), {"title": "x"})
    assert not calls and moves(new) == before and new.stale_ids == {t.id}
    assert not calc.exists()


def test_the_last_gcode_folder_of_the_project_can_be_opened(win, tmp_path, monkeypatch):
    from iyicam.gui.dialogs import ExportDialog
    c, t, t2, objs = two_toolpaths(win)
    opened, said = [], []
    monkeypatch.setattr(QDesktopServices, "openUrl", staticmethod(lambda u: (opened.append(u.toLocalFile()), True)[1]))
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: said.append(a[2])))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: said.append(a[2])))
    win.open_gcode_folder()
    assert not opened and len(said) == 1                  # (nothing was saved yet)
    out = tmp_path / "gcode"
    out.mkdir()
    d = ExportDialog(c, win, only={t.id, t2.id})
    assert not d.open_last.isEnabled()
    d.folder.setText(str(out))
    d.save()
    folder = c.project.metadata["gcode_folder"]
    assert d.open_last.isEnabled() and list(out.rglob("*.*")) and folder.startswith(str(out))
    c.undo()                                              # (undo does not forget it)
    assert c.project.metadata["gcode_folder"] == folder
    path = tmp_path / "g.icam"
    c.save_project(path)
    win.new_project()
    win.open_gcode_folder()
    assert not opened                                     # (another project: not this one's folder)
    c.open_project(path)
    win.open_gcode_folder(c)
    assert [o.replace("\\", "/") for o in opened] == [folder.replace("\\", "/")]
