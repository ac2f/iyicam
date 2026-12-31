"""Fewer and cheaper plates (``iyicam/nesting/mix.py``): a plate is not opened for one part the others can be laid round,
and with ``best`` the sizes of the stock are combined so that the plates used add up to the least area."""
import random

import pytest
from conftest import make_project
from test_nesting import assert_on_plates, rect_poly

from iyicam.core import shapes
from iyicam.core.stock import StockItem
from iyicam.nesting import mix
from iyicam.nesting import nest as N
from iyicam.nesting.nest import Container, NestSettings, NestShape, nest
from iyicam.nesting.parts import nest_objects

SMALL, BIG = (1000, 2000), (1500, 3000)


def house(w, h):
    """Not a box: the packing by boxes leaves it to the outlines."""
    return [(0, 0), (w, 0), (w, h - 30), (w / 2, h), (0, h - 30)]


def stock(small=0, big=0, order="best", **kw):
    kw.setdefault("iterations", 30)
    kw.setdefault("rotations", [0, 90])
    return NestSettings(margin=2, spacing=4, stock_order=order, containers=[
        Container.rect(*SMALL, quantity=small, name="small"), Container.rect(*BIG, quantity=big, name="big")], **kw)


def square_metres(st, res):
    return sum(st.containers[i].region[0][2][0] * st.containers[i].region[0][2][1] for i in res.stock) / 1e6


@pytest.mark.parametrize("make", [rect_poly, house])
def test_the_sizes_are_mixed_when_that_is_the_least_area(make):
    """Four parts fill the big plate and two the small one: 6.5 m2. On one size only it is 9 m2 (two big) or 10 (five small)."""
    parts = [NestShape([make(740, 1485)], 4), NestShape([make(980, 980)], 2)]
    st = stock()
    res = nest(parts, st)
    assert not res.unplaced
    assert sorted(res.stock) == [0, 1]
    assert_on_plates(parts, res, st)
    lines = mix.report(st.containers, res)
    assert lines[0] == "Plates used: 1 x (1500 x 3000) + 1 x (1000 x 2000) = 6.50 m²"
    assert lines[1] == "All of them would also fit on:" and all(float(x.split("=")[1].split()[0]) > 6.5 for x in lines[2:])


@pytest.mark.parametrize("make", [rect_poly, house])
def test_a_mix_keeps_to_the_quantities(make):
    parts = [NestShape([make(740, 1485)], 8), NestShape([make(980, 980)], 2)]
    st = stock(small=0, big=1)
    res = nest(parts, st)
    assert not res.unplaced
    assert res.stock.count(1) == 1 and res.stock.count(0) == 5
    assert_on_plates(parts, res, st)


def test_the_cheapest_mix_is_never_dearer_than_the_order_listed():
    rng = random.Random(4)
    for _ in range(4):
        parts = [NestShape([house(rng.randint(200, 900), rng.randint(200, 900))], rng.randint(1, 4)) for _ in range(4)]
        listed, best = (nest(parts, stock(order=o, iterations=6)) for o in ("listed", "best"))
        assert not best.unplaced
        assert square_metres(stock(), best) <= square_metres(stock(), listed) + 1e-9


def test_a_part_left_over_goes_first_and_saves_its_plate():
    """The layout that opens a plate for what was left over is given to the search: it comes back with a plate less."""
    parts = [NestShape([house(470, 620)], 6), NestShape([house(1950, 44)], 1)]
    st = NestSettings(margin=2, spacing=4, rotations=[0, 90], iterations=30, containers=[Container.rect(*SMALL)])
    n = N.Nester(parts, st)
    n.precompute(1)
    order = [(0, k) for k in range(6)] + [(1, 0)]
    # (the six parts turned and spread so that the long one has no room: two plates)
    first = n.run_order(order, None, None, gravity="left")
    if first.sheets == 1:                               # (laid out well at once: the long one on a plate of its own by hand)
        a = n.run_order(order[:-1], None, None, gravity="left")
        b = n.run_order(order[-1:], None, None, gravity="left")
        b.placements[0].sheet = 1
        for name in ("placements", "stock", "units", "utilization", "used"):
            getattr(a, name).extend(getattr(b, name))
        a.sheets, first = 2, a
    assert first.sheets == 2
    best, _order, _grav = mix.improve(n, first, order, "left", ["left", "bottom"], random.Random(1), None, 40)
    assert best.sheets == 1 and not best.unplaced
    assert_on_plates(parts, best, st)


def test_the_reserve_waits_for_the_plates_listed():
    st = NestSettings(margin=2, spacing=4, rotations=[0, 90], iterations=30, stock_order="best", containers=[
        Container.rect(*BIG, quantity=1), Container.rect(500, 500, quantity=0, reserve=True)])
    res = nest([NestShape([house(480, 480)], 2)], st)
    assert res.stock == [0] and not res.unplaced        # (two small reserve sheets would be less: they are for what is left)


def test_a_leftover_is_free_and_used_first():
    st = stock()
    st.containers.append(Container.rect(1000, 1000, quantity=1, leftover=True))
    res = nest([NestShape([house(980, 980)], 3)], st)
    assert not res.unplaced and sorted(res.stock) == [0, 2]
    assert mix.report(st.containers, res)[0] == "Plates used: 1 x (1000 x 2000) = 2.00 m²"


def test_one_size_has_nothing_to_report():
    st = NestSettings(margin=2, spacing=4, iterations=4, containers=[Container.rect(*SMALL)])
    assert mix.report(st.containers, nest([NestShape([house(400, 400)], 2)], st)) == []


def test_the_sheet_the_parts_are_drawn_on_costs_its_area_too():
    """The parts are drawn on a big sheet: with the cheapest mix it is not taken for a free plate."""
    p, s, vecs = make_project([shapes.rectangle(0, 0, 900, 900)], size=BIG)
    out = nest_objects(p, vecs, NestSettings(*BIG, 2, 4, [0.0, 90.0], iterations=10, stock_order="best"), {vecs[0].id: 2}, [],
                       stock=[StockItem("A", *SMALL, None, 0, False)], use_sheets=[s], new_sheets=False)
    assert out.unplaced == 0
    assert [(sh.width, sh.height) for sh in out.sheets] == [SMALL]
    assert out.plate_lines()[0] == "Plates used: 1 x (1000 x 2000) = 2.00 m²"


def test_the_original_is_not_left_out_while_a_copy_of_it_is_placed():
    """Too little stock, the parts left over are tried first: whichever copies find a place, the vector that is drawn (the copy
    0) is one of them. It used to disappear from the project when a copy was placed instead."""
    res = N.NestResult(placements=[N.Placement(0, 2, 0, 0.0, 1.0, 2.0), N.Placement(1, 0, 0, 0.0, 0.0, 0.0)], sheets=1,
                       unplaced=[(0, 0), (0, 1)], squeezed=[N.Squeeze(0, 2, 0, 1.0, 0.0)])
    N._originals_first(res)
    assert [(p.shape, p.copy, p.x) for p in res.placements] == [(0, 0, 1.0), (1, 0, 0.0)]
    assert res.unplaced == [(0, 1), (0, 2)] and res.squeezed[0].copy == 0
    p, s, vecs = make_project([shapes.rectangle(0, 0, 480, 480), shapes.rectangle(600, 0, 700, 450)], size=(3000, 1500))
    ids = {v.id for v in vecs}
    for seed in range(4):
        out = nest_objects(p, list(vecs), NestSettings(margin=2, spacing=4, rotations=[0.0, 90.0], iterations=12, seed=seed),
                           {vecs[0].id: 5, vecs[1].id: 3}, [], stock=[StockItem("A", 1000, 1000, None, 1, False)],
                           use_sheets=[], new_sheets=False)
        assert out.unplaced
        assert ids <= {v.id for sh in p.sheets for v in sh.vectors}


def test_the_same_plates_on_one_processor_and_on_the_helpers(monkeypatch):
    parts = [NestShape([house(740, 1400)], 4), NestShape([house(980, 980)], 2), NestShape([house(120, 90)], 3)]
    monkeypatch.setattr(N.P, "worth_it", lambda *a: a[-1] > 1)
    got = []
    for workers in (1, 2):
        monkeypatch.setattr(N, "nest_processes", lambda w=workers: w)
        got.append(nest(parts, stock(iterations=8)))
    a, b = got
    assert sorted(a.stock) == sorted(b.stock) == [0, 1]
    assert not a.unplaced and not b.unplaced
