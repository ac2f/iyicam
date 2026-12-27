"""An open line has no area: a command that joins or cuts areas leaves it where it is and says so (it was deleted with the
vectors it was selected with, and nothing was said)."""
import itertools

import pytest
from conftest import make_project

from iyicam.builtins import ensure_registered
from iyicam.core import shapes
from iyicam.core.commands import CommandContext, CommandError, run_command
from iyicam.core.document import VectorObject
from iyicam.core.registry import REGISTRY

ensure_registered(REGISTRY)
AREAS = ("edit.weld", "shape.trim", "edit.intersect", "edit.subtract", "shape.simplify", "shape.front_minus_back",
         "shape.back_minus_front", "shape.exclude", "shape.divide")


def scene(order):
    """Two rectangles that overlap and a line that crosses both, drawn and selected in this order."""
    three = [shapes.rectangle(0, 0, 100, 100), shapes.rectangle(50, 50, 100, 100), shapes.line((20, 60), (300, 60))]
    p, s, objs = make_project([[three[i]] for i in order], size=(600, 400))
    return p, s, objs, objs[order.index(2)]


def do(p, s, cid, ids, **values):
    ctx = CommandContext(p, s, ids)
    run_command(REGISTRY.commands[cid], ctx, values)
    return ctx


@pytest.mark.parametrize("order", list(itertools.permutations(range(3))))
@pytest.mark.parametrize("cid", AREAS)
def test_an_open_line_among_the_selected_stays(cid, order):
    p, s, objs, line = scene(order)
    before = [v.id for v in s.vectors]
    decides = {"shape.trim": -1, "shape.front_minus_back": -1, "shape.back_minus_front": 0, "edit.subtract": 0}.get(cid)
    if decides is not None and objs[decides] is line:                # (the vector that shapes the others has to have an area)
        with pytest.raises(CommandError, match="closed"):
            do(p, s, cid, [o.id for o in objs])
        assert [v.id for v in s.vectors] == before
        return
    ctx = do(p, s, cid, [o.id for o in objs])
    kept = next(v for v in s.vectors if v.id == line.id)
    assert kept.contours[0].length() == pytest.approx(280)
    assert any("open" in w for w in ctx.warnings)
    # ... and the closed ones are what they are without it
    q, t, others, _ = scene(order)
    do(q, t, cid, [o.id for o, i in zip(others, order) if i != 2])
    size = lambda sh: sorted((round(v.bbox().width, 3), round(v.bbox().height, 3), len(v.contours)) for v in sh.vectors)
    assert size(s) == size(t)


def test_the_open_line_of_a_vector_that_is_cut_stays_in_it():
    for cid in ("shape.trim", "edit.subtract", "shape.simplify"):
        p, s, objs = make_project([[shapes.rectangle(0, 0, 100, 100), shapes.line((5, 5), (20, 5))],
                                   [shapes.rectangle(50, 50, 60, 60)]], size=(600, 400))
        do(p, s, cid, [o.id for o in objs])
        assert sum(not c.closed for v in s.vectors for c in v.contours) == 1, cid


def test_nothing_is_said_when_every_vector_is_closed():
    for cid in AREAS:
        p, s, objs = make_project([[shapes.rectangle(0, 0, 100, 100)], [shapes.rectangle(50, 50, 100, 100)]], size=(600, 400))
        assert not do(p, s, cid, [o.id for o in objs]).warnings
