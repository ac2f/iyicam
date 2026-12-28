"""A sheet that is deleted takes its cuts with it: a toolpath kept to it does not go on another sheet."""
from conftest import make_project

from iyicam.cam.job import sheets_for
from iyicam.core import shapes
from iyicam.core.document import Selection, ToolpathDef
from iyicam.core.tooling import Tool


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
    assert sheets_for(p, p.toolpaths[0]) == [a]
    assert sheets_for(p, p.toolpaths[1]) == []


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
