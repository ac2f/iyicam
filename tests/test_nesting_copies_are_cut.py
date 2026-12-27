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
