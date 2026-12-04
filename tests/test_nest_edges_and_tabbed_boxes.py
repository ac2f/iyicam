"""Every edge of the plate can have a gap of its own, and parts that are nearly rectangles (boxes with finger joints: tabs and
notches on every side) are also packed by the boxes round them, which takes fewer plates than fitting them one by one."""
import math

import pytest

from iyicam.nesting import rects
from iyicam.nesting.nest import Container, Nester, NestSettings, NestShape, _Box, nest


def tabbed(w, h, tab=10.0, depth=5.0, n=2):
    """A box side with ``n`` tabs on each edge, as a laser-cut box has (they stick out by ``depth``)."""
    pts = []

    def edge(a, b, out):
        (ax, ay), (bx, by) = a, b
        L = math.hypot(bx - ax, by - ay)
        ux, uy = (bx - ax) / L, (by - ay) / L
        ox, oy = out
        pts.append(a)
        for k in range(n):
            c = L * (k + 1) / (n + 1)
            for t, d in ((c - tab / 2, 0), (c - tab / 2, depth), (c + tab / 2, depth), (c + tab / 2, 0)):
                pts.append((ax + ux * t + ox * d, ay + uy * t + oy * d))
    edge((0, 0), (w, 0), (0, -1))
    edge((w, 0), (w, h), (1, 0))
    edge((w, h), (0, h), (0, 1))
    edge((0, h), (0, 0), (-1, 0))
    return pts


def boxes_of(shapes, res):
    out = {}
    for p in res.placements:
        a = math.radians(p.angle)
        c, s = math.cos(a), math.sin(a)
        q = [(x * c - y * s + p.x, x * s + y * c + p.y) for x, y in shapes[p.shape].polys[0]]
        out.setdefault(p.sheet, []).append((min(x for x, _ in q), min(y for _, y in q), max(x for x, _ in q),
                                            max(y for _, y in q)))
    return out


def test_every_edge_of_the_plate_has_its_own_gap():
    shapes = [NestShape([[(0, 0), (40, 0), (40, 30), (0, 30)]], 30)]
    st = NestSettings(sheet_width=300, sheet_height=300, margin=10, margins=(5, 40, 15, 60), spacing=4,
                      rotations=[0, 90], iterations=2)
    res = nest(shapes, st)
    assert not res.unplaced
    for boxes in boxes_of(shapes, res).values():
        for x0, y0, x1, y1 in boxes:
            assert x0 >= 5 - 1e-6 and y0 >= 40 - 1e-6 and x1 <= 285 + 1e-6 and y1 <= 240 + 1e-6
    # (one gap for every edge is what it was)
    assert Nester(shapes, NestSettings(margin=7)).edge_gaps() == (7.0,) * 4


def test_a_plate_of_any_shape_keeps_off_the_sides_of_its_box():
    circle = [(150 + 150 * math.cos(t / 40 * 2 * math.pi), 150 + 150 * math.sin(t / 40 * 2 * math.pi)) for t in range(40)]
    b = _Box(0, Container([circle]), (0, 0, 0, 100), 0.0, 0.1)
    from iyicam.core import clip
    ys = [y / clip.SCALE for p in b.paths for _, y in p] if b.paths else [b.rect[3] / clip.SCALE]
    assert max(ys) <= 200 + 0.5


def test_tabbed_box_sides_are_packed_by_their_boxes_on_fewer_plates():
    sides = [(225, 195), (170, 185), (200, 185), (200, 170)]
    shapes = [NestShape([tabbed(w, h)], 12) for w, h in sides]
    st = NestSettings(sheet_width=1000, sheet_height=1000, margin=25, spacing=4.1, rotations=[0, 90, 180, 270],
                      iterations=1, time_limit=0)
    n = Nester(shapes, st)
    assert not rects.eligible(n) and rects.boxable(n)
    res = nest(shapes, st)
    assert not res.unplaced
    for boxes in boxes_of(shapes, res).values():
        for i, b in enumerate(boxes):
            assert b[0] >= 25 - 1e-6 and b[1] >= 25 - 1e-6 and b[2] <= 975 + 1e-6 and b[3] <= 975 + 1e-6
            for c in boxes[:i]:
                assert max(b[0] - c[2], c[0] - b[2], b[1] - c[3], c[1] - b[3]) >= 4.1 - 1e-6
    alt = rects.pack_rects(n, n.default_order(), 1, 2.0)
    assert alt is not None and alt.sheets <= res.sheets


def test_parts_that_may_not_lie_at_a_right_angle_are_not_packed_by_boxes():
    shapes = [NestShape([tabbed(100, 80)], 3, rotations=[30.0])]
    assert not rects.boxable(Nester(shapes, NestSettings()))
    holed = [NestShape([tabbed(100, 80)], 3, holes=[[(20, 20), (60, 20), (60, 50), (20, 50)]])]
    assert rects.boxable(Nester(holed, NestSettings()))           # (its holes are left empty then)
    assert rects.time_for(Nester(holed, NestSettings()), 60) == 15.0


def test_the_service_takes_the_gap_of_every_edge():
    from iyicam.service.ops import ServiceError, _edge_gaps
    assert _edge_gaps({}) is None
    assert _edge_gaps({"margins": [1, 2, 3, 4]}) == (1.0, 2.0, 3.0, 4.0)
    for bad in ([1, 2, 3], [1, -2, 3, 4], ["a", 1, 1, 1]):
        with pytest.raises(ServiceError):
            _edge_gaps({"margins": bad})


def test_the_nesting_window_gives_every_edge_its_gap(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from gui_robot import rwin_gen
    from iyicam.core import shapes as S
    from iyicam.core.document import VectorObject
    from iyicam.gui.dialogs import NestingDialog
    gen = rwin_gen(tmp_path, monkeypatch)
    win, _ = next(gen)
    try:
        win.ctrl.add_vectors([VectorObject([S.rectangle(10, 10, 40, 30)], win.ctrl.layer_id, "")], select=False)
        d = NestingDialog(win.ctrl, win)
        w = d.form.widgets
        w["margin"].setValue(12.0)
        assert _settings_of(d).margins is None
        w["own_edges"].setChecked(True)                     # (every edge starts from the gap of them all)
        assert d.form.values()["margin_top"] == 12.0
        w["margin_top"].setValue(50.0)
        st = _settings_of(d)
        assert st.margins == (12.0, 12.0, 12.0, 50.0)
        d.reject()
    finally:
        gen.close()


def _settings_of(dlg):
    prep = dlg.prepare()
    for v in prep.values():
        st = getattr(v, "settings", None)
        if isinstance(st, NestSettings):
            return st
        if isinstance(v, NestSettings):
            return v
    raise AssertionError(sorted(prep))
