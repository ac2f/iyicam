"""Cut order and start points: nothing may ever be cut once it is loose.

The support checks here are independent of the sequencer: they rebuild the cut
areas from the toolpath moves and replay the job cut by cut.
"""
import math
import random

import pytest
from conftest import add_tp, end_mill, make_project

from iyicam.cam import profile
from iyicam.cam import sequence as seq
from iyicam.cam.job import compute_toolpath
from iyicam.cam.moves import ArcMove, DrillCycle, Feed, arc_sweep
from iyicam.core import clip, shapes, vectorops
from iyicam.core.geom import point_in_polygon

TOOL_R = 3.0
ALL = [k for k, _ in seq.STRATEGIES]


def cut_points(tp, cut):
    """XY points along the deepest cutting moves of one cut (the other passes follow the same path)."""
    a, b = cut["moves"]
    zmin = min((m.z for m in tp.moves[a:b] if hasattr(m, "z")), default=0.0)
    pos, pts = None, []
    for i, m in enumerate(tp.moves):
        if hasattr(m, "z") and not isinstance(m, DrillCycle):
            if (a <= i < b and isinstance(m, (Feed, ArcMove)) and pos is not None
                    and min(pos[2], m.z) < zmin + 1e-6 and min(pos[2], m.z) < -1e-6):
                if isinstance(m, ArcMove):
                    sw = arc_sweep(pos[0], pos[1], m)
                    r = math.hypot(pos[0] - m.cx, pos[1] - m.cy)
                    a0 = math.atan2(pos[1] - m.cy, pos[0] - m.cx)
                    n = max(2, int(abs(sw) * r / 0.5))
                    pts += [(m.cx + r * math.cos(a0 + sw * k / n), m.cy + r * math.sin(a0 + sw * k / n))
                            for k in range(n + 1)]
                else:
                    pts += [pos[:2], (m.x, m.y)]
            pos = (m.x, m.y, m.z)
    return pts


def plunge_point(tp, cut):
    """Where the tool first goes below the surface in a cut."""
    a, b = cut["moves"]
    pos = None
    for m in tp.moves[a:b]:
        if hasattr(m, "z") and not isinstance(m, DrillCycle):
            if m.z < -1e-6:
                return (m.x, m.y) if pos is None or pos[2] < -1e-6 else pos[:2]
            pos = (m.x, m.y, m.z)
    return None


def replay(tp, sheet, through=True):
    """Indices (in cut order) of cuts made in loose material, from the actual moves."""
    items, order = {}, []
    for c in tp.cuts:
        pts = cut_points(tp, c)
        if not pts:
            continue
        kerf = clip.offset_lines([pts], TOOL_R, closed=False)
        k = c["key"] + ("/f" if c.get("finish") else "")
        if k in items:
            items[k].kerf += kerf
            continue
        it = seq.SeqItem(k, c["loop"] if c.get("loop") is not None else
                         shapes.polyline(pts), frees=through and c["closed"], kerf=kerf)
        items[k] = it
        order.append(k)
    from iyicam.core.geom import BBox
    return seq.verify_support(order, items, BBox(0, 0, sheet.width, sheet.height))


def inside_first_ok(tp, objs):
    """Every vector contour is cut after all contours lying inside it."""
    src = {f"{o.id}:{i}": c for o in objs for i, c in enumerate(o.contours)}
    first = {}
    for c in tp.cuts:
        first.setdefault(c["key"], c["index"])
    for k, c in src.items():
        if not c.closed or k not in first:
            continue
        poly = c.flatten(0.05)
        for k2, c2 in src.items():
            if k2 == k or k2 not in first or not c.bbox().contains_box(c2.bbox()):
                continue
            L = c2.length()
            probes = [c2.point_at_length(L * f) for f in (0.0, 0.33, 0.66)]
            if sum(point_in_polygon(p, poly) for p in probes) >= 2 and first[k2] > first[k]:
                return False
    return True


def random_layout(seed, cols=3, rows=3, cell=95.0):
    """Parts with holes, parts nested in holes and engravings, on a grid."""
    rng = random.Random(seed)
    vecs = []
    for i in range(cols):
        for j in range(rows):
            x, y = 10 + i * cell, 10 + j * cell
            w, h = rng.uniform(70, 85), rng.uniform(70, 85)
            kind = rng.choice(["rect", "round", "circle"])
            if kind == "circle":
                outer = shapes.circle((x + 42, y + 42), min(w, h) / 2)
            else:
                outer = shapes.rectangle(x, y, w, h, corner_radius=8 if kind == "round" else 0)
            part = [outer]
            cx, cy = outer.bbox().center
            roll = rng.random()
            if roll < 0.35:  # a big hole with a small part in it
                part.append(shapes.rectangle(cx - 22, cy - 22, 44, 44))
                vecs.append(part)
                vecs.append([shapes.circle((cx, cy), 7)])
                continue
            if roll < 0.7:
                part.append(shapes.circle((cx - 15, cy), 6))
                part.append(shapes.circle((cx + 15, cy), 6))
            if rng.random() < 0.5:
                vecs.append([shapes.line((cx - 10, cy + 20), (cx + 10, cy + 20))])  # engraving
            vecs.append(part)
    rng.shuffle(vecs)
    return vecs


@pytest.mark.parametrize("seed", [1, 2])
@pytest.mark.parametrize("grouping", ["depth", "part"])
def test_every_strategy_keeps_material_supported(seed, grouping):
    vecs = random_layout(seed)
    p, s, objs = make_project(vecs, size=(300, 300))
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    for strategy in ALL:
        t.sequence = {"strategy": strategy, "grouping": grouping}
        res = compute_toolpath(p, t, s)
        tp = res.toolpaths[0]
        assert res.error is None
        assert len({c["key"] for c in tp.cuts}) == sum(len(o.contours) for o in objs)
        assert inside_first_ok(tp, objs), strategy
        assert replay(tp, s) == [], strategy


def ring_with_small_part():
    """Four bars around a gap, so close that their cuts close a ring of scrap around a small part."""
    # 8 mm gaps: wider than the 6 mm tool (no part is touched), narrower than two cut widths
    bars = [shapes.rectangle(50, 50, 100, 30), shapes.rectangle(50, 126, 100, 30),
            shapes.rectangle(50, 88, 30, 30), shapes.rectangle(120, 88, 30, 30)]
    return [[b] for b in bars] + [[shapes.circle((100, 103), 6)]]


@pytest.mark.parametrize("strategy", ALL)
def test_scrap_enclosed_by_several_cuts_is_handled(strategy):
    p, s, objs = make_project(ring_with_small_part(), size=(250, 250))
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    t.sequence = {"strategy": strategy}
    res = compute_toolpath(p, t, s)
    tp = res.toolpaths[0]
    assert replay(tp, s) == []
    first = {c["key"]: c["index"] for c in tp.cuts}
    small = f"{objs[4].id}:0"
    assert first[small] < max(first[f"{o.id}:0"] for o in objs[:4])


def test_island_rule_is_needed_for_the_ring():
    """Without the island analysis 'edges inwards' would cut the small part in loose scrap."""
    p, s, objs = make_project(ring_with_small_part(), size=(200, 206))  # the small part is in the centre
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    t.sequence = {"strategy": "edges_in"}
    res = compute_toolpath(p, t, s)
    assert any("moved forward" in w for w in res.warnings)
    items = {}
    for c in res.toolpaths[0].cuts:
        items[c["key"]] = seq.SeqItem(c["key"], c["loop"], kerf=clip.offset_lines([c["loop"].flatten(0.05)],
                                                                                   TOOL_R, closed=True))
    seq.containment(list(items.values()))
    raw = seq.order_items(list(items.values()), "edges_in", "depth", (0, 0))
    assert seq.verify_support(raw, items) != []


def test_strategies_follow_their_pattern():
    sq = [[shapes.rectangle(10 + i * 60, 10 + j * 60, 40, 40)] for j in range(3) for i in range(3)]
    p, s, objs = make_project(sq, size=(200, 200))
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    pos = {f"{o.id}:0": (round((o.bbox().center[0] - 30) / 60), round((o.bbox().center[1] - 30) / 60)) for o in objs}

    def cells(strategy):
        t.sequence = {"strategy": strategy}
        res = compute_toolpath(p, t, s)
        return [pos[k] for k in res.order]

    assert cells("rows_bl") == [(i, j) for j in range(3) for i in range(3)]
    assert cells("rows_tr") == [(i, j) for j in (2, 1, 0) for i in (2, 1, 0)]
    assert cells("zigzag_up") == [(0, 0), (1, 0), (2, 0), (2, 1), (1, 1), (0, 1), (0, 2), (1, 2), (2, 2)]
    assert cells("cols_bl") == [(i, j) for i in range(3) for j in range(3)]
    assert cells("zigzag_left")[:4] == [(2, 0), (2, 1), (2, 2), (1, 2)]
    diag = cells("diag_bl")
    assert [a + b for a, b in diag] == sorted(a + b for a, b in diag)
    assert cells("centre_out")[0] == (1, 1)
    assert cells("edges_in")[-1] == (1, 1)


def test_small_parts_first():
    vecs = [[shapes.circle((50 + i * 70, 50), 10 + 8 * k)] for i, k in enumerate([3, 0, 2, 1])]
    p, s, objs = make_project(vecs, size=(400, 150))
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    t.sequence = {"strategy": "small_first"}
    order = compute_toolpath(p, t, s).order
    assert order == [f"{objs[i].id}:0" for i in (1, 3, 2, 0)]


def tight_grid(n=4, m=3, gap=8.0, corner_radius=0.0):
    return [[shapes.rectangle(10 + i * (50 + gap), 10 + j * (50 + gap), 50, 50, corner_radius=corner_radius)]
            for i in range(n) for j in range(m)]


@pytest.mark.parametrize("lead", ["none", "arc"])
def test_smart_starts_plunge_in_solid_material(lead):
    """Kerfs of neighbours overlap (gap 8 < 2 x 6 mm): plunging next to a cut neighbour would be in its
    slot. Every plunge keeps the margin from everything cut before it."""
    p, s, objs = make_project(tight_grid(), size=(260, 200))
    t = add_tp(p, "profile", end_mill(6), {"through": True, "lead": lead, "lead_length": 4}, objs)
    t.sequence = {"strategy": "zigzag_up", "smart_starts": True, "start_margin": 1.0}
    tp = compute_toolpath(p, t, s).toolpaths[0]
    done = []
    for c in tp.cuts:
        e = plunge_point(tp, c)
        for pts in done:
            d = min(math.dist(e, q) for q in pts)
            assert d - 2 * TOOL_R >= 1.0 - 0.05, (c["key"], d)
        assert c["ok"]
        done.append(cut_points(tp, c))


def test_vector_start_points_get_new_nodes_away_from_corners():
    p, s, objs = make_project(tight_grid(2, 1), size=(150, 80))
    before = [len(o.contours[0].segs) for o in objs]
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    t.sequence = {"smart_starts": True}
    res = compute_toolpath(p, t, s)
    assert len(res.start_updates) == 2
    for o in objs:
        k = f"{o.id}:0"
        o.contours[0] = vectorops.set_start_point(o.contours[0], res.start_updates[k])
    for o, n in zip(objs, before):
        c = o.contours[0]
        assert len(c.segs) == n + 1  # a new node, not one of the corners
        assert min(math.dist(c.start, q) for q in o.bbox().corners()) >= 3.0
    again = compute_toolpath(p, t, s)
    assert again.start_updates == {} and again.order == res.order  # stable: nothing moves twice


def test_hand_set_start_points_are_kept():
    p, s, objs = make_project(tight_grid(2, 1), size=(150, 80))
    o = objs[0]
    o.contours[0] = vectorops.set_start_point(o.contours[0], (10.0, 30.0))  # middle of the left edge
    o.locked_starts = [0]
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    t.sequence = {"smart_starts": True}
    res = compute_toolpath(p, t, s)
    assert f"{o.id}:0" not in res.start_updates
    cut = next(c for c in res.toolpaths[0].cuts if c["key"] == f"{o.id}:0")
    assert cut["start"] == pytest.approx((10.0 - TOOL_R, 30.0), abs=1e-6)


@pytest.mark.parametrize("smart", [False, True])
def test_moving_one_start_point_recalculates_only_from_that_cut(smart):
    p, s, objs = make_project(tight_grid(4, 2), size=(260, 140))
    t = add_tp(p, "profile", end_mill(6), {"through": True, "cut_depth": 18}, objs)
    t.sequence = {"strategy": "rows_bl", "smart_starts": smart}
    res = compute_toolpath(p, t, s)
    for k, q in res.start_updates.items():  # what the controller does with smart start points
        o = next(o for o in objs if o.id == k.split(":")[0])
        o.contours[0] = vectorops.set_start_point(o.contours[0], q)
    t.sequence["order"] = res.order
    base = compute_toolpath(p, t, s).toolpaths[0]
    k = 4
    key = res.order[k]
    o = next(o for o in objs if o.id == key.split(":")[0])
    x0, y0 = o.bbox().xmin, o.bbox().center[1]
    o.contours[0] = vectorops.set_start_point(o.contours[0], (x0, y0 + 7))
    o.locked_starts = [0]
    profile.CACHE_STATS.update(hits=0, misses=0)
    res2 = compute_toolpath(p, t, s)
    tp = res2.toolpaths[0]
    assert res2.order == res.order  # the order stays
    assert profile.CACHE_STATS["misses"] <= (len(res.order) - k if smart else 1)
    assert profile.CACHE_STATS["misses"] >= 1
    for c_old, c_new in zip(base.cuts[:k], tp.cuts[:k]):  # cuts before it are untouched
        a, b = c_old["moves"]
        assert tp.moves[slice(*c_new["moves"])] == base.moves[a:b]
    assert tp.cuts[k]["start"] == pytest.approx((x0 - TOOL_R, y0 + 7), abs=1e-6)


def test_manual_order_from_an_index_and_frozen_orders():
    assert seq.manual_from(list("abcdef"), 2, ["e", "a"]) == list("bceadf")
    assert seq.manual_from(list("abc"), 0, ["c"]) == list("cab")
    assert seq.manual_from(list("abc"), 9, ["a"]) == list("bca")
    sq = [[shapes.rectangle(10 + i * 60, 10, 40, 40)] for i in range(4)]
    p, s, objs = make_project(sq, size=(260, 80))
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    keys = [f"{o.id}:0" for o in objs]
    t.sequence = {"auto_order": False, "order": [keys[2], keys[0], keys[3], keys[1]]}
    assert compute_toolpath(p, t, s).order == [keys[2], keys[0], keys[3], keys[1]]
    # a new vector joins at the end, a deleted one leaves
    new = __import__("iyicam.core.document", fromlist=["VectorObject"]).VectorObject(
        [shapes.rectangle(10, 60, 30, 10)], p.layers[0].id)
    s.vectors.append(new)
    t.selection.vector_ids.append(new.id)
    s.vectors.remove(objs[0])
    order = compute_toolpath(p, t, s).order
    assert order == [keys[2], keys[3], keys[1], f"{new.id}:0"]


def test_manual_order_cannot_cut_a_hole_after_its_outline():
    p, s, objs = make_project([[shapes.rectangle(10, 10, 80, 80), shapes.circle((50, 50), 10)]], size=(120, 120))
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    outline, hole = f"{objs[0].id}:0", f"{objs[0].id}:1"
    t.sequence = {"auto_order": False, "order": [outline, hole]}
    res = compute_toolpath(p, t, s)
    assert res.order == [hole, outline]
    assert any("inside others are cut first" in w for w in res.warnings)


def test_parts_closer_than_the_tool_are_not_cut():
    """(once a warning: the cut went into the part beside it; now the toolpath is not made)"""
    p, s, objs = make_project(tight_grid(2, 1, gap=3.0), size=(150, 80))
    res = compute_toolpath(p, add_tp(p, "profile", end_mill(6), {"through": True}, objs), s)
    assert res.error and "closer together than the tool needs" in res.error and not res.toolpaths


def test_later_toolpath_inside_freed_parts_is_reported():
    from iyicam.cam.job import compute_all
    part = shapes.rectangle(10, 10, 80, 80)
    hole = shapes.circle((50, 50), 4)
    p, s, objs = make_project([part, hole], size=(120, 120))
    add_tp(p, "profile", end_mill(6), {"through": True}, objs[:1])
    add_tp(p, "drill", end_mill(5, type="drill"), {"cut_depth": 10}, objs[1:])
    res = compute_all(p)
    drill = res[(p.toolpaths[1].id, s.id)]
    assert any("already cut free" in w for w in drill.warnings)
    p.toolpaths.reverse()  # drilling first is fine
    res = compute_all(p)
    assert not any("already cut free" in w for r in res.values() for w in r.warnings)


def test_sequence_settings_and_locked_starts_are_saved(tmp_path):
    from iyicam.core.document import Project
    p, s, objs = make_project(tight_grid(2, 1), size=(150, 80))
    objs[0].locked_starts = [0]
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    t.sequence = {"strategy": "diag_tr", "auto_order": False, "order": ["x:0"], "smart_starts": True}
    p.save(tmp_path / "a.icam")
    q = Project.load(tmp_path / "a.icam")
    assert q.toolpaths[0].sequence == t.sequence
    assert q.sheets[0].vectors[0].locked_starts == [0]


def test_finish_pass_on_loose_parts_is_reported():
    p, s, objs = make_project([shapes.rectangle(10, 10, 50, 50)], size=(80, 80))
    res = compute_toolpath(p, add_tp(p, "profile", end_mill(6), {"through": True, "finish_pass": 0.5}, objs), s)
    assert any("already cut free: add tabs" in w for w in res.warnings)
    res = compute_toolpath(p, add_tp(p, "profile", end_mill(6), {"through": True, "finish_pass": 0.5,
                                                                   "tabs": True}, objs), s)
    assert not any("already cut free" in w for w in res.warnings)


def test_small_round_holes_are_not_corners():
    """A hole whose tool path is one small circle has no corner: any start on it is fine."""
    part = [shapes.rectangle(10, 10, 80, 60), shapes.circle((30, 40), 7), shapes.circle((70, 40), 9)]
    p, s, objs = make_project([part], size=(100, 80))
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    t.sequence = {"smart_starts": True}
    cuts = compute_toolpath(p, t, s).toolpaths[0].cuts
    assert len(cuts) == 3 and all(c["ok"] for c in cuts)


# ---------------------------------------------------------------------------
# where a cut closes: on the side the sheet is held, just off the corner
# ---------------------------------------------------------------------------

def edge_of(pt, bb, r=TOOL_R):
    """Side of a rectangle's tool path a point is on and its distance from the two corners of that side."""
    x, y = pt
    d = {"right": abs(x - (bb.xmax + r)), "left": abs(x - (bb.xmin - r)), "top": abs(y - (bb.ymax + r)),
         "bottom": abs(y - (bb.ymin - r))}
    side = min(d, key=d.get)
    if d[side] > 0.05:
        return None, None
    if side in ("left", "right"):
        return side, {"bottom": y - bb.ymin, "top": bb.ymax - y}
    return side, {"left": x - bb.xmin, "right": bb.xmax - x}


def roomy_grid():
    """Rectangles 8 mm apart (their cuts overlap) with plenty of sheet around them."""
    return [[shapes.rectangle(40 + i * 58, 40 + j * 58, 50, 50)] for i in range(4) for j in range(3)]


@pytest.mark.parametrize("strategy,direction,side,corner,clockwise", [
    ("rows_bl", "toolpath", "right", "bottom", True),   # climb: clockwise, ends coming down the right side
    ("rows_br", "mirror", "left", "bottom", False),     # the mirror image
    ("rows_tl", "mirror", "right", "top", False),
    ("rows_tr", "mirror", "left", "top", True),
    ("rows_br", "toolpath", "top", "right", True),      # clockwise kept: the held left and top sides go last
    ("zigzag_right", "toolpath", "right", "bottom", True),
    ("nearest", "toolpath", "right", "bottom", True),   # no sweep: held like bottom left -> top right
])
def test_cuts_close_on_the_held_side_just_off_the_corner(strategy, direction, side, corner, clockwise):
    p, s, objs = make_project(roomy_grid(), size=(320, 250))
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    t.sequence = {"strategy": strategy, "direction": direction, "smart_starts": True}
    tp = compute_toolpath(p, t, s).toolpaths[0]
    bbs = {f"{o.id}:0": o.bbox() for o in objs}
    for c in tp.cuts:
        assert (not c["loop"].is_ccw()) == clockwise
        got, dist_ = edge_of(c["close"], bbs[c["key"]])
        assert got == side, (c["key"], c["close"])
        # "a little above the corner", not on it: at least the corner distance, and not further than a
        # fifth of the side (the 8 mm rows are tight: the plunge moves up a little for room round it)
        assert TOOL_R - 0.3 <= dist_[corner] <= 0.2 * 50, (c["key"], dist_)


def l_shape(x, y):
    return shapes.polyline([(x, y), (x + 60, y), (x + 60, y + 15), (x + 15, y + 15), (x + 15, y + 70),
                            (x, y + 70)], True)


def t_shape(x, y):
    return shapes.polyline([(x + 20, y), (x + 35, y), (x + 35, y + 55), (x + 55, y + 55), (x + 55, y + 70),
                            (x, y + 70), (x, y + 55), (x + 20, y + 55)], True)


def test_strips_and_letters_close_just_above_the_bottom_right_corner():
    vecs = [[shapes.rectangle(20 + i * 30, 20, 16, 130)] for i in range(3)]       # tall narrow strips
    vecs += [[l_shape(130, 20)], [t_shape(130, 110)], [shapes.rectangle(210, 20, 120, 14)]]
    p, s, objs = make_project(vecs, size=(360, 200))
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    t.sequence = {"strategy": "rows_bl", "smart_starts": True}
    tp = compute_toolpath(p, t, s).toolpaths[0]
    for c in tp.cuts:
        o = next(o for o in objs if c["key"].startswith(o.id))
        # the part's bottom right corner: furthest towards bottom right
        corner = max(o.contours[0].flatten(0.1), key=lambda q: q[0] - q[1])
        x, y = c["close"]
        assert x == pytest.approx(corner[0] + TOOL_R, abs=0.05), o.name
        # on the right side, 5 % of the side above the corner (at least the corner distance)
        h = o.bbox().height
        assert y - corner[1] == pytest.approx(max(TOOL_R, 0.05 * (h + 2 * TOOL_R)), abs=0.6), o.name


def test_the_stretch_cut_last_faces_material_still_in_place():
    """Independent of the algorithm: probe the material beyond each cut; what is cut last must be
    where the sheet is still there, not where neighbours have already been cut away."""
    p, s, objs = make_project(tight_grid(4, 3), size=(260, 200))
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    t.sequence = {"strategy": "rows_bl", "smart_starts": True}
    tp = compute_toolpath(p, t, s).toolpaths[0]
    done = []
    for c in tp.cuts:
        loop = c["loop"]
        L = loop.length()
        pts = [loop.point_at_length(L * k / 200) for k in range(200)]  # in cutting order from the start
        ccw = loop.is_ccw()

        def material(i):
            a, b = pts[i], pts[(i + 1) % 200]
            tx, ty = b[0] - a[0], b[1] - a[1]
            n = math.hypot(tx, ty) or 1.0
            nx, ny = (ty / n, -tx / n) if ccw else (-ty / n, tx / n)  # away from the part
            q = (a[0] + nx * (TOOL_R + 2.5), a[1] + ny * (TOOL_R + 2.5))
            inside = 0 <= q[0] <= s.width and 0 <= q[1] <= s.height
            return inside and all(min(math.dist(q, z) for z in d) > TOOL_R for d in done)

        first = sum(material(i) for i in range(30)) / 30
        last = sum(material(i) for i in range(170, 200)) / 30
        if done:  # the very first part has nothing cut around it
            assert last >= 0.9 and last >= first, (c["index"], first, last)
        done.append(cut_points(tp, c))


@pytest.mark.parametrize("ramp,overlap", [("linear", 0.0), ("none", 5.0), ("linear", 4.0)])
def test_creeping_passes_still_close_where_planned(ramp, overlap):
    """With ramps or overlap each pass goes on from where the last one ended; the tool goes down
    earlier so the last pass still closes (and frees the part) at the chosen point."""
    p, s, objs = make_project([[shapes.rectangle(40, 40, 80, 60)]], size=(160, 140))
    t = add_tp(p, "profile", end_mill(6), {"through": True, "ramp": ramp, "ramp_length": 15,
                                           "overlap": overlap}, objs)
    t.sequence = {"strategy": "rows_bl", "smart_starts": True}
    tp = compute_toolpath(p, t, s).toolpaths[0]
    c = tp.cuts[0]
    loop = c["loop"]
    L = loop.length()
    zf = min(m.z for m in tp.moves if hasattr(m, "z"))
    covered = [False] * 400
    pos, closing = None, None
    for m in tp.moves:
        if not hasattr(m, "z") or isinstance(m, DrillCycle):
            continue
        if pos is not None and isinstance(m, (Feed, ArcMove)) and abs(m.z - zf) < 1e-6 and abs(pos[2] - zf) < 1e-6:
            if isinstance(m, ArcMove):
                sw = arc_sweep(pos[0], pos[1], m)
                rr = math.hypot(pos[0] - m.cx, pos[1] - m.cy)
                a0 = math.atan2(pos[1] - m.cy, pos[0] - m.cx)
                k = max(2, int(abs(sw) * rr / 0.3))
                seg = [(m.cx + rr * math.cos(a0 + sw * j / k), m.cy + rr * math.sin(a0 + sw * j / k))
                       for j in range(k + 1)]
            else:
                k = max(2, int(math.dist(pos[:2], (m.x, m.y)) / 0.3))
                seg = [(pos[0] + (m.x - pos[0]) * j / k, pos[1] + (m.y - pos[1]) * j / k) for j in range(k + 1)]
            for q in seg:
                i, tt, _, _ = loop.nearest(q)
                sl = sum(sg.length() for sg in loop.segs[:i]) + tt * loop.segs[i].length()
                k = int(sl / L * 400) % 400
                if not covered[k]:
                    covered[k] = True
                    if all(covered) and closing is None:
                        closing = q
        pos = (m.x, m.y, m.z)
    assert closing is not None
    assert math.dist(closing, c["close"]) < 1.5
    side, d = edge_of(c["close"], objs[0].bbox())
    assert side == "right" and d["bottom"] == pytest.approx(TOOL_R, abs=0.3)


def _cut_directions(tp):
    """{key: clockwise} of the closed cuts."""
    return {c["key"]: not c["loop"].is_ccw() for c in tp.cuts if c["closed"]}


def test_every_strategy_has_its_own_cutting_direction():
    part = [shapes.rectangle(20, 20, 60, 40), shapes.circle((50, 40), 8)]
    p, s, objs = make_project([part], size=(120, 100))
    t = add_tp(p, "profile", end_mill(6), {"through": True, "direction": "climb"}, objs)
    outline, hole = f"{objs[0].id}:0", f"{objs[0].id}:1"
    dirs = {"rows_bl": "climb", "rows_br": "conventional", "rows_tl": "cw", "rows_tr": "ccw"}
    expect = {"rows_bl": True, "rows_br": False, "rows_tl": True, "rows_tr": False,
              "diag_bl": False, "zigzag_up": False}  # the last two fall back to "direction": conventional
    for strategy, cw in expect.items():
        t.sequence = {"strategy": strategy, "directions": dirs, "direction": "conventional"}
        d = _cut_directions(compute_toolpath(p, t, s).toolpaths[0])
        assert d[outline] == cw, strategy
        assert d[hole] == (not cw), strategy  # holes mill like their outline: the other way round


def test_direction_choices_for_inside_and_on_the_line_cuts():
    p, s, objs = make_project([shapes.rectangle(20, 20, 60, 40)], size=(120, 100))
    key = f"{objs[0].id}:0"
    t = add_tp(p, "profile", end_mill(6), {"through": True, "side": "inside"}, objs)
    for choice, cw in (("cw", True), ("ccw", False), ("climb", False), ("conventional", True)):
        t.sequence = {"direction": choice}
        assert _cut_directions(compute_toolpath(p, t, s).toolpaths[0])[key] == cw, choice
    e = add_tp(p, "engrave", end_mill(3), {"cut_depth": 1}, objs)
    for choice, cw in (("cw", True), ("ccw", False)):
        e.sequence = {"direction": choice}
        assert _cut_directions(compute_toolpath(p, e, s).toolpaths[0])[key] == cw, choice


# ---------------------------------------------------------------------------
# leftovers: the material ends at the outline of the plate
# ---------------------------------------------------------------------------

L_PLATE = [(0, 0), (400, 0), (400, 150), (200, 150), (200, 300), (0, 300)]  # the corner at top right is missing


class LeftoverSheet:
    width, height, outline = 400.0, 300.0, [L_PLATE]


def ring(x0, y0, x1, y1, w=6.0):
    """A closed cut round a rectangle: the cut area as an outer polygon and a hole."""
    return [[(x0 - w, y0 - w), (x1 + w, y0 - w), (x1 + w, y1 + w), (x0 - w, y1 + w)],
            [(x0, y0), (x0, y1), (x1, y1), (x1, y0)]]


def test_plate_outline_is_the_frame_of_a_leftover():
    from iyicam.core.plate import Plate
    plate = Plate.of(LeftoverSheet)
    assert plate.contains([[100, 100], [300, 250], [300, 100]]).tolist() == [True, False, True]
    assert Plate.of(type("S", (), {"width": 10.0, "height": 5.0, "outline": None})).region is None
    frame = seq._Frame([], plate)
    # a piece cut free in the middle of the plate is detached; one that reaches the edge of the plate
    # is not, whether that edge is a side of the bounding box or the edge of the missing corner

    def box(x0, y0, x1, y1):
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]

    assert seq._detached(ring(50, 50, 120, 120), frame)
    at_left = [box(0, 114, 66, 126), box(0, 44, 66, 56), box(60, 44, 66, 126)]  # no cut along x = 0
    assert not seq._detached(at_left, frame)
    at_notch = [box(140, 280, 206, 292), box(140, 190, 206, 202), box(134, 190, 146, 292)]  # none along x = 200
    assert not seq._detached(at_notch, frame)
    # in a full rectangle the same cuts in the missing corner would cut a piece free
    rect = seq._Frame([], seq.BBox(0, 0, 400, 300))
    assert seq._detached(ring(260, 200, 340, 280), rect)
    assert not seq._detached(ring(260, 200, 340, 280), frame)  # nothing there to cut


def test_leftover_sheet_gets_orders_and_cutting_in_the_air_is_reported():
    parts = [shapes.rectangle(20, 20, 160, 100), shapes.rectangle(210, 20, 160, 100),
             shapes.rectangle(30, 160, 120, 100)]
    p, s, objs = make_project(parts, size=(400, 300))
    s.outline = [L_PLATE]
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    t.sequence = {"strategy": "rows_bl", "smart_starts": True}
    res = compute_toolpath(p, t, s)
    assert res.error is None and len(res.order) == 3
    assert not [w for w in res.warnings if "outline" in w]
    # a part drawn in the missing corner is cut where there is no material
    p, s, objs = make_project(parts + [shapes.rectangle(250, 190, 100, 80)], size=(400, 300))
    s.outline = [L_PLATE]
    res = compute_toolpath(p, add_tp(p, "profile", end_mill(6), {"through": True}, objs), s)
    assert [w for w in res.warnings if "outside the outline" in w]
    s.outline = None  # on a plain sheet it is fine
    res = compute_toolpath(p, add_tp(p, "profile", end_mill(6), {"through": True}, objs), s)
    assert not [w for w in res.warnings if "outline" in w]


def test_simulation_has_no_material_outside_the_outline():
    from iyicam.cam.simulate import simulate
    hm = simulate([], 400, 300, 18.0, 5.0, outline=[L_PLATE])
    assert hm.at(100, 100) == 0.0 and hm.at(300, 250) == -18.0


# ---------------------------------------------------------------------------------------------------------
def ringed_parts(n=3, gap=100):
    """A grid of plates with a hole each (the hole holds a small inner piece: a hub), far enough apart that
    no scrap is enclosed, so only the grouping decides the order."""
    parts = []
    for i in range(n):
        for j in range(n):
            x, y = 20 + i * gap, 20 + j * gap
            parts.append([shapes.rectangle(x, y, 70, 70), shapes.circle((x + 35, y + 35), 22)])  # plate + hole
            parts.append([shapes.circle((x + 35, y + 35), 10)])                                # the hub in the hole
    return parts


def kinds_in_order(res, objs):
    """'h' for the hub and the hole, 'o' for a plate outline, in cutting order."""
    plates = {f"{o.id}:0" for o in objs if o.contours[0].bbox().width > 60}
    return ["o" if c["key"] in plates else "h" for c in sorted(res.toolpaths[0].cuts, key=lambda c: c["index"])]


@pytest.mark.parametrize("strategy", ALL)
def test_inner_pieces_of_all_parts_are_cut_before_any_outline(strategy):
    p, s, objs = make_project(ringed_parts(), size=(340, 340))
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    t.sequence = {"strategy": strategy, "grouping": "depth"}
    res = compute_toolpath(p, t, s)
    assert res.error is None
    k = kinds_in_order(res, objs)
    assert k == ["h"] * k.count("h") + ["o"] * k.count("o"), (strategy, "".join(k))
    assert k.count("o") == 9 and k.count("h") == 18   # nothing lost, nothing twice
    assert replay(res.toolpaths[0], s) == []


def test_part_by_part_keeps_each_hole_with_its_outline():
    p, s, objs = make_project(ringed_parts(), size=(340, 340))
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    t.sequence = {"strategy": "rows_bl", "grouping": "part"}
    res = compute_toolpath(p, t, s)
    k = "".join(kinds_in_order(res, objs))
    assert "oh" in k          # an outline is cut before the inner pieces of a later part
    assert k != "h" * 18 + "o" * 9


def test_a_sheet_that_is_not_a_rectangle_is_replayed_as_quickly_and_judged_alike():
    """A leftover or sheets welded into one (``region``): its outside counts as cut already, and material that still
    reaches the rim round the outline is held.  It used to be judged by replaying the whole sheet for every cut
    (about 16 s a replay for 111 parts: minutes for a toolpath)."""
    from iyicam.core.geom import BBox

    class LSheet(BBox):                                   # (an L: 300 x 100 with 100 x 200 standing on its left)
        region = [[(0, 0), (300, 0), (300, 100), (100, 100), (100, 300), (0, 300)]]

    sheet = LSheet(0, 0, 300, 300)
    items = {}

    def part(key, x, y, w, h):
        loop = shapes.rectangle(x, y, w, h)
        items[key] = seq.SeqItem(key, loop, loop=loop, kerf=clip.offset_lines([loop.flatten(0.05)], TOOL_R, closed=True))

    for i, (x, y) in enumerate([(10, 10), (60, 10), (210, 20), (255, 20), (20, 150), (20, 220)]):
        part(f"p{i}", x, y, 30, 30)
    part("big", 120, 10, 80, 80)                          # (a part with one inside it: the inside first, or it is loose)
    part("in", 145, 35, 20, 20)
    part("edge", 250, 60, 70, 60)                          # (over the edge of the sheet: what it closes stays held)
    rp = seq.Replayer(items, sheet)
    assert not rp.slow and rp.start
    keys = list(items)
    good = [k for k in keys if k != "big"] + ["big"]
    assert rp.first_loose(good) is None and seq.verify_support(good, items, sheet) == []
    bad = ["big"] + [k for k in keys if k != "big"]
    found = rp.first_loose(bad)
    assert found is not None and bad[found[0]] == "in" and found[1]              # (with the loose material's paths)
    assert seq.verify_support(bad, items, sheet)[0] == found[0]
    rng = random.Random(3)
    for _ in range(8):
        o = rng.sample(keys, len(keys))
        f, s = rp.first_loose(o), seq.verify_support(o, items, sheet)
        assert (f[0] if f else None) == (s[0] if s else None)


def test_the_cut_areas_of_a_set_of_cuts_are_worked_out_once_whatever_their_order():
    """Mending an order tries order after order, and they come back to the same sets of cuts done: the union of the cut
    areas was worked out again for each (40 000 unions, more than 4 minutes for 254 parts). Now once per set, with the
    same answers."""
    from iyicam.core.geom import BBox
    items = {}
    for i in range(5):
        for j in range(4):
            loop = shapes.rectangle(10 + 40 * i, 10 + 40 * j, 30, 30)
            k = f"p{i}{j}"
            items[k] = seq.SeqItem(k, loop, loop=loop, kerf=clip.offset_lines([loop.flatten(0.05)], TOOL_R, closed=True))
    big = shapes.rectangle(5, 5, 200, 160)
    items["big"] = seq.SeqItem("big", big, loop=big, kerf=clip.offset_lines([big.flatten(0.05)], TOOL_R, closed=True))
    sheet = BBox(0, 0, 250, 200)
    rp = seq.Replayer(items, sheet)
    calls = []
    add = rp.add
    rp.add = lambda state, key: calls.append(key) or add(state, key)
    keys = [k for k in items if k != "big"]
    rng = random.Random(5)
    for _ in range(6):
        o = rng.sample(keys, len(keys))
        swapped = o[:10] + o[10:][::-1] + ["big"]           # (the same set of cuts after the first ten, in another order)
        for order in (o + ["big"], swapped, ["big"] + o):
            got = rp.first_loose(order)
            want = seq.verify_support(order, items, sheet)
            assert (got[0] if got else None) == (want[0] if want else None)
    first = len(calls)
    calls.clear()
    for order in (o + ["big"], swapped):
        rp.first_loose(order)
    assert first and not calls                                # (asked again: nothing to work out)
