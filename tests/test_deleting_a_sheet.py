"""A sheet that is deleted takes its toolpaths with it: they neither go on another sheet nor stay in the list."""
import json
import os
from pathlib import Path

import pytest
from conftest import make_project

from iyicam.cam.job import sheets_for
from iyicam.core import shapes
from iyicam.core.document import Selection, ToolpathDef
from iyicam.core.tooling import Tool

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def two_sheets():
    """The same layer on two sheets, a toolpath of that layer kept to each."""
    p, a, made = make_project([[shapes.rectangle(10, 10, 100, 100)]], size=(300, 300))
    b = p.add_sheet("B", 300, 300)
    b.vectors.append(made[0].copy())
    for s in (a, b):
        p.toolpaths.append(ToolpathDef(s.name, "profile", Tool(), {"through": True},
                                       Selection("layers", [], [made[0].layer_id]), sheet_ids=[s.id]))
    return p, a, b


def test_the_toolpath_of_a_deleted_sheet_does_not_cut_the_parts_of_another_again():
    p, a, b = two_sheets()
    p.remove_sheet(b.id)
    assert [t.name for t in p.toolpaths] == [a.name]
    assert sheets_for(p, p.toolpaths[0]) == [a]


def test_the_id_of_a_sheet_that_is_gone_is_no_sheet():
    """(a project saved by a web page that left the id of the deleted sheet in the toolpath)"""
    p, a, b = two_sheets()
    p.sheets.remove(b)
    assert sheets_for(p, p.toolpaths[1]) == []


def test_a_toolpath_whose_parts_were_moved_before_goes_on_cutting_them():
    p, a, b = two_sheets()
    c = p.add_sheet("C", 300, 300)
    a.vectors, c.vectors, b.vectors = [], b.vectors, []
    assert sheets_for(p, p.toolpaths[1]) == [c]
    p.remove_sheet(b.id)
    assert p.toolpaths[1].sheet_ids == [c.id]
    assert sheets_for(p, p.toolpaths[1]) == [c]


def test_a_new_sheet_never_has_the_name_of_another():
    p, _a, b = two_sheets()
    p.add_sheet()
    assert p.sheets[-1].name == "Sheet 3"
    p.remove_sheet(b.id)
    assert p.add_sheet().name == "Sheet 4"


# -- which toolpaths go: the engine and the web page alike ------------------------------------------------------------------
#: sheets {name: (group, isolated, [(vector, layer)])}, toolpath (sheets or None, group, mode, what it cuts), does it go with "B"?
SHEETS = {"A": ("", False, [("a1", "L")]), "B": ("G", True, [("b1", "L"), ("b2", "M")]), "C": ("", False, [("c1", "N")])}
CASES = {
    "layers, kept to it": (["B"], "", "layers", ["L"], True),
    "layers, kept to it and another": (["A", "B"], "", "layers", ["L"], False),
    "layers, kept to another": (["A"], "", "layers", ["L"], False),
    "layers, of the whole project": (None, "", "layers", ["L"], False),
    "layers with nothing anywhere, kept to it": (["B"], "", "layers", ["X"], True),
    "layers, of its group": (None, "G", "layers", ["L"], True),
    "vectors of it, kept to it": (["B"], "G", "vectors", ["b1"], True),
    "vectors of it, of every sheet": (None, "", "vectors", ["b1", "b2"], True),
    "vectors of it, kept to another too": (["A", "B"], "", "vectors", ["b1"], True),
    "vectors moved to another": (["B"], "", "vectors", ["a1"], False),
    "vectors of it and of another": (["A", "B"], "", "vectors", ["a1", "b1"], False),
    "vectors of another": (["A"], "", "vectors", ["a1"], False),
    "nothing chosen, kept to it": (["B"], "", "vectors", [], True),
    "left without a sheet before": ([], "", "layers", ["L"], False),
}


def test_which_toolpaths_go_with_the_sheet():
    p, a, made = make_project([[shapes.rectangle(10, 10, 100, 100)]], size=(300, 300))
    p.sheets.clear()
    for name, (group, isolated, vectors) in SHEETS.items():
        s = p.add_sheet(name, 300, 300)
        s.id, s.group, s.isolated = name, group, isolated
        for vid, layer in vectors:
            v = made[0].copy()
            v.id, v.layer_id = vid, layer
            s.vectors.append(v)
    for name, (sheets, group, mode, what, _goes) in CASES.items():
        sel = Selection("layers", [], list(what)) if mode == "layers" else Selection("vectors", list(what), [])
        p.toolpaths.append(ToolpathDef(name, "profile", Tool(), {}, sel, sheet_ids=sheets and list(sheets), sheet_group=group))
        if sheets == []:
            p.toolpaths[-1].sheet_ids = []
    went = p.remove_sheet("B")
    assert {t.name for t in went} == {n for n, c in CASES.items() if c[-1]}
    assert {t.name for t in p.toolpaths} == {n for n, c in CASES.items() if not c[-1]}
    assert not any("B" in (t.sheet_ids or []) for t in p.toolpaths)


def test_the_web_page_takes_the_same_toolpaths_away(qapp):
    from PySide6.QtQml import QJSEngine
    project = {"sheets": [{"id": n, "group": g, "isolated": i, "vectors": [{"id": v, "layer": l} for v, l in vs]}
                          for n, (g, i, vs) in SHEETS.items()],
               "toolpaths": [{"id": n, "sheets": s, "sheet_group": g, "selection": {"mode": m, ("layers" if m == "layers" else "vectors"): w}}
                             for n, (s, g, m, w, _) in CASES.items()]}
    js = QJSEngine()
    scope = js.importModule(str(Path(__file__).parent.parent / "iyicam/webapp/ui/scope.js"))
    assert not scope.isError(), scope.toString()
    js.globalObject().setProperty("scope", scope)
    r = js.evaluate(f"(() => {{ const p = {json.dumps(project)}, went = scope.removeSheet(p, 'B');"
                    " return JSON.stringify([went, p.toolpaths.map(t => t.id), p.sheets.map(s => s.id)]); })()")
    assert not r.isError(), r.toString()
    went, left, sheets = json.loads(r.toString())
    assert set(went) == {n for n, c in CASES.items() if c[-1]}
    assert set(left) == {n for n, c in CASES.items() if not c[-1]}
    assert sheets == ["A", "C"]


def test_undo_gives_the_sheet_its_toolpaths_and_what_was_calculated_back(qapp):
    from iyicam.builtins import ensure_registered
    from iyicam.core.registry import REGISTRY
    from iyicam.gui.controller import Controller
    ensure_registered(REGISTRY)
    c = Controller(REGISTRY)
    c.project, a, b = two_sheets()
    c.sheet_id = b.id
    keep, gone = (t.id for t in c.project.toolpaths)
    c.recalculate({keep, gone})
    assert {k[0] for k in c.results} == {keep, gone}
    said = []
    c.message.connect(said.append)
    c.remove_sheet(b.id)
    assert [t.id for t in c.project.toolpaths] == [keep] and {k[0] for k in c.results} == {keep}
    assert any("deleted with the sheet: 1" in m for m in said)
    c.undo()
    assert [t.id for t in c.project.toolpaths] == [keep, gone] and {k[0] for k in c.results} == {keep, gone}
    assert not c.stale_ids
    c.redo()
    assert [t.id for t in c.project.toolpaths] == [keep]
