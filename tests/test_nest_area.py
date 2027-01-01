"""Which part of a sheet with parts on it is nested onto, the rest of a sheet as vectors, and steps of every size together."""
import time

import pytest

from iyicam.core import clip, shapes
from iyicam.core.document import Project, VectorObject
from iyicam.nesting.nest import NestSettings
from iyicam.nesting.parts import WASTE_LAYER, nest_objects, not_parts
from iyicam.nesting.stock import draw_rest, free_area


def rect(x, y, w, h, lid):
    return VectorObject([shapes.rectangle(x, y, w, h)], lid)


def half_cut():
    """A sheet of 1000 x 1000: two parts in its left half with a wide gap between them, a part 200 x 200 to be nested."""
    p = Project()
    s = p.sheets[0]
    s.width = s.height = 1000.0
    lid = p.layers[0].id
    s.vectors = [rect(10, 10, 400, 300, lid), rect(10, 690, 400, 300, lid)]
    new = [rect(2000 + 300 * k, 0, 200, 200, lid) for k in range(3)]
    s.vectors += new
    return p, s, new


def area(polys):
    return abs(clip.area(polys))


def test_past_the_parts_leaves_out_what_lies_between_them():
    p, s, new = half_cut()
    moving = {o.id for o in new}
    free, _ = free_area(s, moving, "free", min_width=150)
    assert clip.point_in_region((200, 500), free)
    past, _ = free_area(s, moving, "past", min_width=150)
    assert not clip.point_in_region((200, 500), past) and clip.point_in_region((700, 500), past)
    assert area(past) == pytest.approx(590 * 1000, rel=1e-3)
    here, _ = free_area(s, moving, "drawn", [(0, 400, 300, 600)], 150)
    assert area(here) == pytest.approx(300 * 200, rel=1e-3)
    nothing, _ = free_area(s, moving, "drawn", [], 150)
    assert area(nothing) == pytest.approx(area(free), rel=1e-6)


@pytest.mark.parametrize("how, drawn, allowed", [("past", None, (410, 0, 1000, 1000)), ("drawn", (400, 0, 700, 1000), (400, 0, 700, 1000))])
def test_parts_are_put_only_there(how, drawn, allowed):
    p, s, new = half_cut()
    out = nest_objects(p, new, NestSettings(1000, 1000, 0, 5, min_leftover=150), use_sheets=[s], new_sheets=False, area=how,
                       drawn={s.id: [drawn]} if drawn else None)
    assert out.placed == 3
    for o in new:
        b = o.bbox()
        assert b.xmin >= allowed[0] and b.xmax <= allowed[2] + 1e-6 and b.ymin >= -1e-6 and b.ymax <= 1000 + 1e-6


def test_the_rest_of_the_sheet_is_drawn_and_is_in_nobodys_way():
    p, s, new = half_cut()
    s.vectors = [v for v in s.vectors if v not in new]
    made = draw_rest(p, [s], "past", room=5, min_width=100)
    assert len(made) == 1 and p.layer(made[0].layer_id).name == WASTE_LAYER
    b = made[0].bbox()
    assert (b.xmin, b.ymin, b.xmax, b.ymax) == pytest.approx((415, 0, 1000, 1000), abs=0.01)
    again = draw_rest(p, [s], "all", room=5, min_width=100)
    rest = [v for v in s.vectors if p.layer(v.layer_id).name == WASTE_LAYER]
    assert {v.id for v in rest} == {v.id for v in again}              # (the one drawn before went)
    assert not_parts(p, s) == {v.id for v in again}


def test_combined_steps_end_and_are_no_worse_than_plain_ones():
    from iyicam.nesting.tight import combined_angles

    def job(**kw):
        p = Project()
        s = p.sheets[0]
        s.width, s.height = 600.0, 2000.0
        lid = p.layers[0].id
        tri = [VectorObject([shapes.polyline([(0, 0), (300 + 10 * k, 0), (60, 200 - 5 * k)], True)], lid) for k in range(8)]
        s.vectors = list(tri)
        t = time.perf_counter()
        out = nest_objects(p, tri, NestSettings(600, 2000, 5, 4, iterations=200, time_limit=1, gravity="bottom", gravity_only=True, **kw))
        assert out.placed == 8 and out.result.sheets == 1
        polys = [clip.normalize([c.flatten(0.05) for c in o.contours]) for o in tri]
        for i, a in enumerate(polys):
            for b in polys[i + 1:]:
                assert area(clip.boolean(a, b, "intersection") or [[(0, 0), (0, 0), (0, 0)]]) < 1e-3
        return out.result.used[-1][3], time.perf_counter() - t
    plain, _ = job()
    tight, took = job(rotations=combined_angles((90, 45, 15, 5, 1)), flush=True)
    assert tight <= plain + 0.5 and took < 60


def test_enough_gives_the_best_layout_so_far():
    from iyicam.nesting.parts import prepare_nesting, run_nesting
    from iyicam.nesting.tight import combined_angles
    p = Project()
    lid = p.layers[0].id
    tri = [VectorObject([shapes.polyline([(0, 0), (300 + 7 * k, 0), (60, 200 - 3 * k)], True)], lid) for k in range(12)]
    p.sheets[0].vectors = list(tri)
    job = prepare_nesting(p, tri, NestSettings(1000, 2000, 5, 4, combined_angles((90, 5)), iterations=5000, time_limit=300, flush=True))
    t = time.perf_counter()
    res = run_nesting(job, enough=lambda: time.perf_counter() - t > 6)
    assert not res.unplaced and time.perf_counter() - t < 40


def test_the_window_shows_the_place_and_draws_it(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from gui_robot import rwin_gen
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtTest import QTest

    from iyicam.gui.dialogs import NestingDialog
    for win, _ in rwin_gen(tmp_path, monkeypatch):
        c = win.ctrl
        p, s, new = half_cut()
        c.project.sheets[0].width = c.project.sheets[0].height = 1000.0
        c.sheet.vectors[:] = s.vectors
        for v in c.sheet.vectors:
            v.layer_id = c.project.layers[0].id
        c.changed.emit()
        c.select([o.id for o in new])
        d = NestingDialog(c, win)
        d.show()
        page = d.area_page
        d.tabs.setCurrentWidget(page)
        whole = page.view.usable_area()
        page._chosen("past")
        assert d.form.values()["area"] == "past" and page.view.usable_area() < whole
        v = page.view
        a, b = v.to_view(700, 200), v.to_view(950, 900)
        QTest.mousePress(v, Qt.LeftButton, Qt.NoModifier, a.toPoint())
        QTest.mouseRelease(v, Qt.LeftButton, Qt.NoModifier, b.toPoint())
        assert d.form.values()["area"] == "drawn" and len(page.places[c.sheet_id]) == 1
        assert v.usable_area() == pytest.approx(250 * 700, rel=0.05)
        d.form.set_values({"new_sheets": False, "iterations": 1, "squeeze": "off", "rest": "past", "margin": 0.0, "spacing": 5.0, "min_leftover": 20.0})
        prep = d.prepare()
        out = d.finish(prep, prep["compute"]())
        assert out.placed == 3 and all(o.bbox().xmin >= 690 for o in new)
        assert any(c.project.layer(x.layer_id).name == WASTE_LAYER for x in c.sheet.vectors)
        assert c.project.metadata["nesting"]["drawn"]
        QTest.mouseClick(v, Qt.RightButton, Qt.NoModifier, v.to_view(800, 500).toPoint())
        assert not page.places[c.sheet_id]
        d.close()
        assert QPointF is not None


def test_the_service_and_the_command_line_take_the_same_options(tmp_path):
    from iyicam.cli import main
    from iyicam.service import ops
    from iyicam.service.errors import ServiceError
    p, s, new = half_cut()
    s.vectors[2:] = [rect(2000, 0, 200, 200, p.layers[0].id)]
    settings = {"width": 1000, "height": 1000, "margin": 0, "spacing": 5, "min_leftover": 150, "place_on": "current", "area": "past",
                "rest": "past", "no_new_sheets": True, "iterations": 1}
    r = ops.op_nest({"project": p.to_dict(), "sheet": s.id, "objects": [s.vectors[2].id], "settings": settings})
    from iyicam.core.document import Project as P, project_from_dict
    q = project_from_dict(r["project"])
    part = next(v for v in q.sheets[0].vectors if v.id == s.vectors[2].id)
    assert r["placed"] == 1 and part.bbox().xmin >= 410
    assert any(q.layer(v.layer_id).name == WASTE_LAYER for v in q.sheets[0].vectors)
    with pytest.raises(ServiceError):
        ops.op_nest({"project": p.to_dict(), "settings": {**settings, "area": "nowhere"}})
    p.save(tmp_path / "a.icam")
    assert main(["nest", str(tmp_path / "a.icam"), "-o", str(tmp_path / "b.icam"), "--width", "1200", "--height", "1200", "--combined", "90,15",
                 "--iterations", "1", "--time-limit", "1", "--draw-rest", "all"]) == 0
    assert any(v.name.startswith("Rest") for v in P.load(tmp_path / "b.icam").sheets[0].vectors)


def test_a_small_job_with_fine_angles_does_not_wait_for_its_time_limit():
    p = Project()
    bars = [rect(0, 500 * k, 300, 60, p.layers[0].id) for k in range(5)]
    p.sheets[0].vectors = list(bars)
    t = time.perf_counter()
    out = nest_objects(p, bars, NestSettings(1000, 1000, 5, 4, [30.0 * k for k in range(12)], iterations=30, time_limit=300))
    assert out.placed == 5 and time.perf_counter() - t < 60
