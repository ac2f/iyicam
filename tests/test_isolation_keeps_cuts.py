"""Sheets isolated, dragged into an isolated group or out of it, groups taken apart: a toolpath cuts what it cut before."""
import collections
import random

import pytest

from iyicam.cam.job import sheets_for
from iyicam.core import scope, shapes
from iyicam.core.document import Layer, Project, Selection, ToolpathDef, VectorObject
from iyicam.core.tooling import Tool


def project(n=3, per_sheet=1, layers=1) -> Project:
    p = Project()
    while len(p.sheets) < n:
        p.add_sheet(None, 600, 400)
    p.layers += [Layer(f"L{k}", "#ff0000") for k in range(layers - 1)]
    for s in p.sheets:
        for k in range(per_sheet):
            s.vectors.append(VectorObject([shapes.circle((60 + 80 * k, 100), 30)], p.layers[k % layers].id))
    return p


def tp(p, name, mode, ids, **kw) -> ToolpathDef:
    t = ToolpathDef(name, "profile", Tool(), {}, Selection("layers", [], ids) if mode == "layers" else
                    Selection("vectors", ids), **kw)
    p.toolpaths.append(t)
    return t


def cuts(p) -> dict[str, collections.Counter]:
    """name -> the vectors cut, how many times each"""
    out: dict[str, collections.Counter] = {}
    for t in p.toolpaths:
        for s in sheets_for(p, t):
            out.setdefault(t.name, collections.Counter()).update(v.id for v in p.vectors_for(t, s))
    return {k: v for k, v in out.items() if v}


def test_a_toolpath_kept_to_a_sheet_does_not_spread_over_the_isolated_group():
    p = project()
    a, b, _c = p.sheets
    a.group = b.group = "G"
    tp(p, "A", "layers", [p.layers[0].id], sheet_ids=[a.id])
    tp(p, "G", "layers", [p.layers[0].id], sheet_group="G")
    before = cuts(p)
    scope.isolate(p, [a.id])
    assert cuts(p) == before
    scope.unisolate(p, "G")
    assert cuts(p) == before


@pytest.mark.parametrize("kept", [False, True])
def test_a_sheet_put_into_an_isolated_group_and_taken_out_keeps_its_cuts(kept):
    p = project()
    a, b, _c = p.sheets
    tp(p, "vectors", "vectors", [b.vectors[0].id], sheet_ids=[b.id] if kept else None)
    tp(p, "layer", "layers", [p.layers[0].id], sheet_ids=[b.id])
    before = cuts(p)
    name = scope.isolate(p, [a.id])
    scope.set_group(p, [b.id], name)
    assert cuts(p) == before
    scope.set_group(p, [b.id], "")
    assert cuts(p) == before


def test_taking_an_isolated_group_apart_cuts_every_part_once():
    p = project()
    a, b, _c = p.sheets
    a.group = b.group = "G"
    tp(p, "all", "layers", [p.layers[0].id])
    tp(p, "both", "vectors", [a.vectors[0].id, b.vectors[0].id])
    before = cuts(p)
    scope.isolate(p, [a.id])
    scope.set_group(p, [a.id, b.id], "")
    assert cuts(p) == before


@pytest.mark.parametrize("seed", range(40))
def test_chosen_vectors_are_cut_once_whatever_is_done_with_the_groups(seed):
    r = random.Random(seed)
    p = project(5, 3, 2)
    every = [v.id for s in p.sheets for v in s.vectors]
    for k in range(4):
        tp(p, f"T{k}", "vectors", r.sample(every, r.randint(1, 6)))
    before = cuts(p)
    for step in range(12):
        ids = [s.id for s in r.sample(p.sheets, r.randint(1, 3))]
        what = r.choice(["isolate", "unisolate", "into", "out"])
        groups = [s.group for s in p.sheets if s.group]
        if what == "isolate":
            scope.isolate(p, ids)
        elif what == "unisolate" and groups:
            scope.unisolate(p, r.choice(groups))
        elif what == "into":
            scope.set_group(p, ids, r.choice(groups + ["New"]))
        else:
            scope.set_group(p, ids, "")
        assert cuts(p) == before, (seed, step, what)
        for s in p.sheets:
            assert all(p.layer(v.layer_id).applies(s) for v in s.vectors), (seed, step, what)
