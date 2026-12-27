"""iyiCAM open twice (or the web page beside it): the one that saves last does not take away what the other one kept."""
import json
import random

import pytest

from iyicam.core import paths
from iyicam.core.merge import three_way
from iyicam.core.tooling import Tool, ToolLibrary
from iyicam.core.undo import UndoStack
from iyicam.core.veclib import ROOT, VectorLibrary


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("IYICAM_HOME", str(tmp_path / "home"))


def names(lib):
    return [t.name for t in lib.tools]


def test_what_changed_on_both_sides_is_put_together():
    base = {"a": 1, "b": 2, "c": 3, "d": 4}
    assert three_way(base, {"a": 9, "b": 2, "d": 5, "m": 1}, {"a": 1, "b": 7, "c": 3, "t": 1}) == \
        {"a": 9, "b": 7, "d": 5, "m": 1, "t": 1}
    assert three_way({"x": 1}, {}, {"x": 2}) == {"x": 2}                       # (deleted here, changed there: it stays)
    rnd = random.Random(1)
    for _ in range(300):
        b, m, t = ({k: rnd.randrange(3) for k in "abcdef" if rnd.random() < 0.7} for _ in range(3))
        assert three_way(b, m, b) == m and three_way(b, b, t) == t and list(three_way(b, m, b)) == list(m)


def test_a_tool_added_in_another_program_stays():
    ToolLibrary.load_or_default(paths.tools_file()).save()
    a, b = (ToolLibrary.load_or_default(paths.tools_file()) for _ in range(2))
    b.add(Tool(name="New 4 mm", diameter=4.0))
    b.add_group("Their group")
    b.tools[0].feed_rate = 1234
    b.remove(b.tools[3].id)
    n = len(b.tools)
    b.save()
    a.tools[1].feed_rate = 4321
    a.save()
    for lib in (a, ToolLibrary.load(paths.tools_file())):
        assert len(lib.tools) == n and "New 4 mm" in names(lib) and "Their group" in lib.groups()
        assert lib.tools[0].feed_rate == 1234 and lib.tools[1].feed_rate == 4321


def test_two_programs_that_start_without_a_tool_file_do_not_double_the_tools():
    a, b = (ToolLibrary.load_or_default(paths.tools_file()) for _ in range(2))
    n = len(a.tools)
    b.save()
    a.add(Tool(name="Mine"))
    a.save()
    assert len(ToolLibrary.load(paths.tools_file()).tools) == n + 1


def test_a_tool_deleted_here_is_deleted_and_a_tool_twice_in_the_file_is_not_lost():
    lib = ToolLibrary.load_or_default(paths.tools_file())
    lib.save()
    d = json.loads(paths.tools_file().read_text(encoding="utf-8"))
    d["tools"].append(dict(d["tools"][0]))
    a = ToolLibrary.load(paths.tools_file())
    paths.tools_file().write_text(json.dumps(d), encoding="utf-8")
    gone = a.tools[2].id
    a.remove(gone)
    a.save()
    now = ToolLibrary.load(paths.tools_file())
    assert now.get(gone) is None and len(now.tools) == len(d["tools"]) - 1


def test_settings_of_two_programs_are_put_together():
    from iyicam.gui.settings import Settings
    a, b = Settings.load(), Settings.load()
    b.sheet_presets = [["Mine", 1250.0, 2500.0]]
    b.remember("material", {"safe_z": 33.0})
    b.add_recent("b.icam")
    b.save()
    a.theme = "dark"
    a.add_recent("a.icam")
    a.remember("feeds", {"material": "pvc"})
    a.save()
    s = Settings.load()
    assert s.sheet_presets == [["Mine", 1250.0, 2500.0]] and s.theme == "dark"
    assert s.recall("material") == {"safe_z": 33.0} and s.recall("feeds") == {"material": "pvc"}
    assert s.recent_files == ["a.icam", "b.icam"]
    a.save()                                                # (once more, with nothing new: nothing of the other goes)
    assert Settings.load() == s


def test_settings_put_back_from_a_backup_while_the_program_is_open_stay():
    from iyicam.gui.settings import Settings
    s = Settings.load()
    s.last_post = "mine"
    s.save()
    kept = paths.settings_file().read_text(encoding="utf-8")
    s.last_post = "mach3"
    s.save()
    running = Settings.load()
    paths.settings_file().write_text(kept, encoding="utf-8")
    running.save()
    assert Settings.load().last_post == "mine"


def _item(lib, name, parent=ROOT):
    from iyicam.core.document import VectorObject
    from iyicam.core.shapes import rectangle
    r = rectangle(0, 0, 10, 10)
    return lib.add_item(name, [VectorObject(r if isinstance(r, list) else [r], "0")], None, parent)


def test_the_vector_library_of_two_programs_is_put_together():
    a, b = VectorLibrary.load(), VectorLibrary.load()       # (no file yet)
    g = a.add_group("Logos")
    _item(a, "one", g["id"])
    a.save()
    _item(b, "two")
    b.save()
    assert {i["name"] for i in b.items()} == {"one", "two"}
    a.sync()
    a.remove(g["id"])                                       # (deleted here, a drawing put in it there: the drawing stays)
    _item(b, "three", b.root["groups"][0]["id"])
    b.save()
    a.save()
    now = VectorLibrary.load()
    assert {i["name"] for i in now.items()} == {"two", "three"} and not now.root["groups"]
    assert now.root == a.root


def test_groups_moved_into_each_other_in_two_programs_are_not_lost():
    a = VectorLibrary.load()
    x, y = a.add_group("x"), a.add_group("y")
    a.save()
    b = VectorLibrary.load()
    a.move(x["id"], y["id"])
    a.save()
    b.move(y["id"], x["id"])
    b.save()
    now = VectorLibrary.load()

    def every(g):
        return [n for s in g["groups"] for n in [s["name"], *every(s)]]
    assert sorted(every(now.root)) == ["x", "y"]


def test_the_order_of_the_library_is_kept():
    a = VectorLibrary.load()
    ids = [a.add_group(n)["id"] for n in "abc"]
    a.save()
    a.shift(ids[2], -1)
    a.save()
    assert [g["name"] for g in VectorLibrary.load().root["groups"]] == ["a", "c", "b"]


def test_the_web_page_keeps_the_tools_and_groups_added_meanwhile():
    from iyicam.service import ops
    lib = ToolLibrary.load_or_default(paths.tools_file())
    lib.add_group("Empty")
    lib.save()
    given = ops.op_schema({})["tools"]
    lib.add(Tool(name="Desktop's"))
    lib.save()
    mine = [dict(t) for t in given[1:]]
    mine[0]["feed_rate"] = 777.0
    out = ops.op_tools_save({"tools": mine, "base": given})
    got = {t["name"]: t for t in out["tools"]}
    assert "Desktop's" in got and given[0]["name"] not in got and got[mine[0]["name"]]["feed_rate"] == 777.0
    assert "Empty" in out["groups"]
    assert len(ops.op_tools_save({"tools": mine[:2]})["tools"]) == 2                  # (without base: replaced, as before)


def test_a_failed_action_does_not_take_redo_away():
    from iyicam.core.document import Project
    p, u = Project(), UndoStack()
    u.checkpoint(p, "Name")
    p.name = "x" if hasattr(p, "name") else None
    u.undo(p)
    assert u.can_redo
    u.checkpoint(p, "Failing")
    u.rollback(p)
    assert u.can_redo and not u.can_undo


def test_delete_with_a_group_selected_deletes_no_tool(monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication, QMessageBox

    from iyicam.gui import dialogs
    from iyicam.gui.controller import Controller
    from iyicam.gui.settings import Settings
    QApplication.instance() or QApplication([])
    from iyicam.core.registry import REGISTRY
    said = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: said.append(a[-1]))
    d = dialogs.ToolDatabaseDialog(Controller(REGISTRY, Settings.load()))
    n = len(d.lib_tools)
    d.tree.setCurrentItem(d.tree.topLevelItem(2))
    d.delete()
    assert len(d.lib_tools) == n and said
    d.tree.setCurrentItem(d.tree.topLevelItem(2).child(0))
    d.delete()
    assert len(d.lib_tools) == n - 1
    d.deleteLater()
