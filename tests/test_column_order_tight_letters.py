"""Columns from the bottom left on a plate of big letters packed as close as the tool is wide (a sign of a customer).

A bar was cut after the letters all round it, in scrap nothing held any more: the wishes of three parts hooked into each
other made a ring, and it was broken at the one the eye sees at once (the bar stands clear on the left of the next part).
And the replay, which works with simplified cut areas, took slivers along the edge of a part cut before for loose scrap."""
import pytest

from iyicam.cam import sequence as seq
from iyicam.core import clip, shapes
from iyicam.core.geom import BBox

R = 2.0
SHEET = BBox(0, 0, 1300, 1300)


def item(key, pts):
    c = shapes.polyline(pts, closed=True)
    loop = clip.offset([c.flatten(0.05)], R)[0]
    return seq.SeqItem(f"{key}:0", c, kerf=clip.offset_lines([loop], R, closed=True), solid=[c.flatten(0.05)],
                       loop=shapes.polyline(loop, closed=True), radius=R)


def box(key, x0, y0, x1, y1):
    return item(key, [(x0, y0), (x1, y0), (x1, y1), (x0, y1)])


def hooked():
    """A bar; a T on its side above it, whose foot reaches down on the bar's left; a comb right of the bar, under the T."""
    return [box("low", 5, 5, 700, 290),
            box("bar", 250, 294.2, 365, 990),
            item("tee", [(130, 870), (245.8, 870), (245.8, 1030), (825, 1030), (825, 1145), (245.8, 1145), (245.8, 1290),
                         (130, 1290)]),
            item("comb", [(390, 906), (640, 906), (640, 700), (755, 700), (755, 906), (970, 906), (970, 656), (1085, 656),
                          (1085, 1025.8), (390, 1025.8)]),
            box("top", 250, 1149.2, 945, 1264)]


def n_letter(key, x, y, w=462.0, h=695.0, t=115.0):
    return item(key, [(x, y), (x + t, y), (x + t, y + 415), (x + w - 62, y), (x + w, y), (x + w, y + h), (x + w - t, y + h),
                      (x + w - t, y + 280), (x + 64, y + h), (x, y + h)])


@pytest.mark.parametrize("strategy", ["cols_bl", "auto"])
@pytest.mark.parametrize("grouping", ["part", "depth"])
def test_a_ring_of_wishes_gives_way_where_the_parts_are_hooked_not_where_one_stands_clear(strategy, grouping):
    items = hooked()
    by = {i.key: i for i in items}
    info: dict = {}
    order, _ = seq.sequence(items, {"strategy": strategy, "grouping": grouping}, (0.0, 0.0), SHEET, info=info)
    assert info["strategy"] == "cols_bl"
    assert order.index("bar:0") < order.index("comb:0") < order.index("tee:0") < order.index("top:0"), order
    assert seq.order_faults(order, by, True, info["big_last"]) == []
    assert seq.verify_support(order, by, SHEET) == []


def test_wishes_read_off_the_boxes_come_before_those_of_hooked_outlines():
    items = hooked()
    seq.containment(items)
    cfg = {"strategy": "cols_bl"}
    _, strength = seq.hold_blockers(items, cfg)
    clear = set(seq.box_holds(items, cfg))
    assert clear and min(strength[p] for p in clear) > max([0.0] + [w for p, w in strength.items() if p not in clear])


def test_slivers_along_a_part_cut_before_are_not_loose_scrap():
    """Letters with long slanted edges 4 mm apart: the fast replay says what the exact one says, for every order."""
    import itertools
    a, b, c = n_letter("a", 5, 5), n_letter("b", 122.3, 424.0), box("c", 600, 5, 700, 400)
    items = {i.key: i for i in (a, b, c)}
    seq.containment(list(items.values()))
    for order in itertools.permutations(items):
        assert (seq.first_loose(list(order), items, SHEET) is not None) == bool(seq.verify_support(list(order), items, SHEET)), order


def test_nothing_comes_between_a_part_and_its_holes():
    parts = [box("p", 0, 0, 300, 300), box("hole", 100, 100, 200, 200), box("q", 400, 0, 500, 300)]
    seq.containment(parts)
    by = {i.key: i for i in parts}
    assert seq.together(["hole:0", "q:0", "p:0"], by) == ["q:0", "hole:0", "p:0"]
    assert seq.together(["hole:0", "p:0", "q:0"], by) == ["hole:0", "p:0", "q:0"]


def test_the_check_leaves_out_what_is_not_cut_free_and_what_lies_in_another_part():
    a, b = box("a", 0, 0, 100, 100), box("b", 110, 0, 210, 100)
    seq.containment([a, b])
    by = {i.key: i for i in (a, b)}
    assert [v[2] for v in seq.order_faults(["b:0", "a:0"], by)] == ["support"]
    assert seq.order_faults(["b:0", "a:0"], by, True, [("b:0", "a:0")]) == []      # (a big part last, on purpose)
    a.frees = b.frees = False                                                        # grooves
    assert seq.order_faults(["b:0", "a:0"], by) == []
