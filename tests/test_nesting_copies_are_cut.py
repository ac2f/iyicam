"""The copies a nesting makes are cut as the vector they are copies of, by a toolpath of chosen vectors too."""
import pytest
from conftest import add_tp, end_mill, make_project

from iyicam.builtins import ensure_registered
from iyicam.cam.job import compute_all, sheets_for
from iyicam.core import shapes
from iyicam.core.document import Selection
from iyicam.core.registry import REGISTRY
from iyicam.nesting.nest import NestSettings
from iyicam.nesting.parts import nest_objects


@pytest.mark.parametrize("listed", [False, True])
def test_copies_join_the_toolpaths_of_their_vector_on_every_sheet(listed):
    ensure_registered(REGISTRY)
    p, s, objs = make_project([[shapes.rectangle(10, 10, 100, 100)], [shapes.rectangle(150, 10, 100, 100)]], size=(300, 300))
    a = add_tp(p, "profile", end_mill(4), {"through": True}, objs[:1])
    other = add_tp(p, "profile", end_mill(4), {"through": True}, objs[1:])
    layers = add_tp(p, "profile", end_mill(4), {"through": True}, [])
    layers.selection = Selection(mode="layers", layer_ids=[objs[0].layer_id])
    if listed:
        a.sheet_ids = [s.id]
    out = nest_objects(p, objs, NestSettings(300, 300, 5, 5, [0.0], iterations=1), {objs[0].id: 7})
    assert out.placed == 8 and len(p.sheets) > 1
    ids = a.selection.vector_ids
    every = [v.id for sh in p.sheets for v in sh.vectors]
    assert len(ids) == len(set(ids)) == 7 and set(ids) == set(every) - {objs[1].id}
    assert other.selection.vector_ids == [objs[1].id] and layers.selection.vector_ids == []
    assert {x.id for x in sheets_for(p, a)} >= {x.id for x in p.sheets if any(v.id in ids for v in x.vectors)}
    res = compute_all(p, REGISTRY)
    assert all(res[(a.id, x.id)].toolpaths for x in p.sheets if any(v.id in ids for v in x.vectors))


def _on_layers(p, objs, sheet, **params):
    t = add_tp(p, "profile", end_mill(4), {"through": True, **params}, [])
    t.selection = Selection(mode="layers", layer_ids=[objs[0].layer_id])
    t.sheet_ids = [sheet.id]
    return t


def test_a_toolpath_of_layers_kept_to_one_sheet_follows_its_parts_to_the_new_sheets():
    """(they lay on the new sheet without a toolpath, and nothing was said)"""
    ensure_registered(REGISTRY)
    p, s, objs = make_project([[shapes.rectangle(10, 10, 100, 100)]], size=(300, 300))
    a = _on_layers(p, objs, s)
    nest_objects(p, objs, NestSettings(300, 300, 5, 5, [0.0], iterations=1), {objs[0].id: 7}, target_sheets=[s])
    assert len(p.sheets) == 2 and a.sheet_ids == [x.id for x in p.sheets]
    res = compute_all(p, REGISTRY)
    assert all(res[(a.id, x.id)].toolpaths for x in p.sheets)


def test_parts_of_two_sheets_are_not_cut_twice_and_nothing_else_is_cut():
    ensure_registered(REGISTRY)
    p, s, objs = make_project([[shapes.rectangle(10, 10, 100, 100)]], size=(300, 300))
    other = p.add_sheet("B", 300, 300)
    more = [objs[0].copy() for _ in range(2)]
    other.vectors += more
    a, b = _on_layers(p, objs, s), _on_layers(p, objs, other)
    nest_objects(p, [objs[0], more[0], more[1]], NestSettings(130, 130, 5, 5, [0.0], iterations=1))
    where = [x for x in p.sheets if x.vectors]
    assert len(where) == 3
    for x in where:
        assert sum(x in sheets_for(p, t) for t in (a, b)) == 1, x.name
    # a sheet with parts of its own that the toolpath never cut: it does not start to cut them
    p, s, objs = make_project([[shapes.rectangle(10, 10, 100, 100)], [shapes.rectangle(120, 10, 100, 100)]], size=(300, 300))
    full = p.add_sheet("full", 300, 300)
    full.vectors.append(objs[0].copy())
    a = _on_layers(p, objs, s)
    nest_objects(p, objs[:1], NestSettings(300, 300, 5, 5, [0.0], iterations=1), use_sheets=[full], new_sheets=False)
    assert objs[0] in full.vectors and a.sheet_ids == [s.id]
