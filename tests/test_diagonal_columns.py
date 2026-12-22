"""Diagonal columns for round parts nested in staggered rows (circles in a hexagonal layout, a customer's sheet of 199
circles of 75 and 90 mm): each column from its bottom right end up to its top left one, the next column starting next to
where the last one started (along the bottom, then up the right side). Columns from the bottom left zig-zagged from one
staggered row to the next; Auto takes the diagonal columns for such a layout."""
import math

import pytest

from iyicam.cam import sequence as seq
from iyicam.core import clip, shapes
from iyicam.core.geom import BBox

R = 3.0
D = 80.0


def circle(key, x, y, d=D):
    c = shapes.circle((x, y), d / 2)
    loop = clip.offset([c.flatten(0.1)], R)[0]
    return seq.SeqItem(f"{key}:0", c, kerf=clip.offset_lines([loop], R, closed=True), solid=[c.flatten(0.1)],
                       loop=shapes.polyline(loop, closed=True), radius=R)


def hexagonal(cols=6, rows=7, gap=2 * R + 1.0):
    """Rows of circles, every other row half a circle to the right, the rows as close as the circles allow."""
    step = D + gap
    out = {}
    for j in range(rows):
        for i in range(cols - (j % 2)):
            out[(i, j)] = circle(f"c{i}_{j}", 50 + step * i + (step / 2 if j % 2 else 0), 50 + step * math.sqrt(3) / 2 * j)
    return out


def square(cols=5, rows=5):
    step = D + 2 * R + 1.0
    return {(i, j): circle(f"c{i}_{j}", 50 + step * i, 50 + step * j) for j in range(rows) for i in range(cols)}


def sheet_of(items):
    xs = [it.bbox.xmax for it in items] + [it.bbox.ymax for it in items]
    return BBox(0, 0, max(xs) + 50, max(xs) + 50)


def test_a_column_runs_from_its_bottom_right_end_up_to_the_left_and_the_next_starts_beside_it():
    grid = hexagonal()
    items = list(grid.values())
    order = [it.key for it in seq.rank(items, "diag_bl", (0.0, 0.0))]
    at = {it.key: it.center for it in items}
    # within a column every cut is up and to the left of the one before; a new column begins further along the sweep
    columns, cur = [], [order[0]]
    for a, b in zip(order, order[1:]):
        (xa, ya), (xb, yb) = at[a], at[b]
        if yb > ya and xb < xa and math.hypot(xb - xa, yb - ya) < 1.3 * D:
            cur.append(b)
        else:
            columns.append(cur)
            cur = [b]
    columns.append(cur)
    starts = [at[c[0]] for c in columns]
    assert all(s2[0] + s2[1] > s1[0] + s1[1] for s1, s2 in zip(starts, starts[1:]))      # (along the bottom, then up)
    assert sum(len(c) for c in columns) == len(items) and max(len(c) for c in columns) >= 4
    bottom = sorted((it for (i, j), it in grid.items() if j == 0), key=lambda it: it.center[0])
    assert [at[c[0]] for c in columns[:len(bottom)]] == [it.center for it in bottom]     # (a column from every one of the bottom row)


def test_the_layout_is_told_apart_from_others():
    assert seq.staggered(list(hexagonal().values()))
    assert not seq.staggered(list(square().values()))                                   # (a square grid: columns stay upright)
    bars = [seq.SeqItem(f"b{k}:0", shapes.rectangle(10 + 30 * k, 10 + (k % 2) * 300, 20, 280)) for k in range(12)]
    assert not seq.staggered(bars)


@pytest.mark.parametrize("layout,want", [(hexagonal, "diag_bl"), (square, "cols_bl")])
def test_auto_takes_the_diagonal_for_staggered_rows_and_keeps_every_part_held(layout, want):
    items = list(layout().values())
    by = {it.key: it for it in items}
    sheet = sheet_of(items)
    info: dict = {}
    order, _ = seq.sequence(items, {"strategy": "auto", "grouping": "part"}, (0.0, 0.0), sheet, info=info)
    assert info["strategy"] == want
    assert seq.order_faults(order, by, False, info["big_last"]) == []
    assert seq.first_loose(order, by, sheet) is None


def test_the_check_sees_round_neighbours_on_the_hold_side_where_their_boxes_overlap():
    grid = hexagonal(3, 2)
    low, high = grid[(0, 0)], grid[(0, 1)]                    # (the one above stands half a circle to the right)
    by = {low.key: low, high.key: high}
    seq.containment([low, high])
    assert low.bbox.xmax > high.bbox.xmin                     # (their boxes overlap across: the boxes alone say nothing)
    assert [r for *_, r in seq.order_faults([high.key, low.key], by)] == ["support"]
    assert seq.order_faults([low.key, high.key], by) == []
