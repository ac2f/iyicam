"""The Toolpaths panel lists the toolpaths of the sheet shown: what is done in it leaves those it does not list alone."""
import pytest

pytest.importorskip("PySide6.QtWidgets")
from gui_robot import rwin_gen  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402

from iyicam.core import shapes  # noqa: E402
from iyicam.core.document import Selection, ToolpathDef, VectorObject  # noqa: E402
from iyicam.core.tooling import Tool  # noqa: E402


@pytest.fixture()
def win(tmp_path, monkeypatch):
    for w, _robot in rwin_gen(tmp_path, monkeypatch):
        w.ctrl.settings.auto_recalculate = False
        yield w


def two_sheets(c, group=""):
    """Toolpaths a1, b1, a2, b2: a on the first sheet (shown), b on the second."""
    p, first = c.project, c.sheet
    second = p.add_sheet()
    for s in (first, second):
        s.vectors.append(VectorObject([shapes.circle((100, 100), 30)], c.layer_id))
    for n in "12":
        for k, s in (("a", first), ("b", second)):
            p.toolpaths.append(ToolpathDef(k + n, "profile", Tool(), {"through": True},
                                           Selection("vectors", [s.vectors[0].id]), sheet_ids=[s.id], group=group))
    c.set_sheet(first.id)
    c.toolpaths_changed.emit()
    return p


def order(p):
    return [t.name for t in p.toolpaths]


def select(panel, name):
    panel.select_ids([next(t.id for t in panel.ctrl.project.toolpaths if t.name == name)])


def test_one_press_moves_a_toolpath_past_the_next_one_listed(win):
    c, tp = win.ctrl, win.toolpaths_panel
    p = two_sheets(c)
    assert [it.text(0) for it in tp._rows()] == ["a1", "a2"]
    select(tp, "a2")
    tp.move(-1)
    assert order(p) == ["a2", "a1", "b1", "b2"]
    assert [it.text(0) for it in tp._rows()] == ["a2", "a1"]
    tp.move(1)
    assert [n for n in order(p) if n[0] == "a"] == ["a1", "a2"] and [n for n in order(p) if n[0] == "b"] == ["b1", "b2"]
    now = order(p)
    tp.move(1)                                             # (the last one listed: nothing to step past)
    assert order(p) == now


def test_the_tick_of_a_group_switches_the_toolpaths_listed_under_it(win):
    c, tp = win.ctrl, win.toolpaths_panel
    p = two_sheets(c, "Kesim")
    head = tp.tree.topLevelItem(0)
    assert head.childCount() == 2
    head.setCheckState(0, Qt.Unchecked)
    assert {t.name: t.enabled for t in p.toolpaths} == {"a1": False, "a2": False, "b1": True, "b2": True}
