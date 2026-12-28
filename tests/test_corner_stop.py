"""A toolpath that stops at its corners: G61 / G64 between the moves, and nothing else of the file is another."""
import copy
import math
import os
import re

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from gui_robot import rwin_gen  # noqa: E402

from iyicam.builtins import ensure_registered
from iyicam.cam import store, timing
from iyicam.cam.corners import corner_stops
from iyicam.cam.job import compute_all, sheet_toolpaths
from iyicam.core import shapes
from iyicam.core.document import Project, Selection, ToolpathDef, VectorObject, project_from_dict
from iyicam.core.registry import REGISTRY
from iyicam.core.tooling import Tool
from iyicam.post.export import post_toolpaths


@pytest.fixture(autouse=True)
def _ready():
    ensure_registered()


@pytest.fixture
def rwin(tmp_path, monkeypatch):
    yield from rwin_gen(tmp_path, monkeypatch)


def job(contours, n=1, **kw):
    p = Project("x")
    s = p.sheets[0]
    s.thickness = 3.0
    s.vectors = [VectorObject([c], p.layers[0].id, "") for c in contours]
    for i in range(n):
        p.toolpaths.append(ToolpathDef(f"T{i}", "profile", Tool("e", "end_mill", 4.0, feed_rate=5280.0),
                                       {"side": "on", "cut_depth": 1.3, "through": False},
                                       Selection("vectors", [v.id for v in s.vectors]), **kw))
    return p


def written(p, post="mach3", **options):
    res = compute_all(p)
    q = copy.copy(REGISTRY.posts[post])
    q.options = {**q.options, **options}
    return post_toolpaths(p, p.sheets[0], sheet_toolpaths(p, res, p.sheets[0]), q)[0][1].split("\n")


def body(lines):
    """The lines without the mode words and the times."""
    return [re.sub(r"\d+:\d\d(:\d\d)?", "T", ln) for ln in lines if not re.fullmatch(r"(N\d+ )?G6[14]( P[\d.]+)?\s*", ln)]


def modes(lines):
    """``(line, whether the controller stops at its end)`` of every move."""
    on, out = False, []
    for ln in lines:
        if ln.strip() == "G61":
            on = True
        elif ln.strip().startswith("G64"):
            on = False
        elif re.match(r"(G[0123]\b ?)?[XYZ]", ln):
            out.append((ln.strip(), on))
    return out, on


@pytest.mark.parametrize("options", [{}, {"safe_arcs": False}, {"arcs": "none"}, {"modal_coords": False, "modal_motion": False}])
def test_only_the_mode_lines_are_added(options):
    shape = [shapes.rectangle(20, 20, 100, 60, 8.0), shapes.circle((200, 100), 30), shapes.rectangle(300, 50, 80, 80)]
    was = written(job(shape, 2), **options)
    p = job(shape, 2, corner_stop=True)
    now = written(p, **options)
    assert "G61" in [x.strip() for x in now] and not any("G61" in x for x in was)
    assert body(now) == body(was)
    assert not modes(now)[1]                                         # (the file goes on as before when it is done)
    assert not any(on for ln, on in modes(now)[0] if ln.startswith("G0"))


def test_a_rectangle_stops_at_its_corners_and_a_circle_only_at_its_end():
    m, _ = modes(written(job([shapes.rectangle(20, 20, 100, 60)], corner_stop=True)))
    cut = [on for ln, on in m if not ln.startswith("G0") and ("X" in ln or "Y" in ln)]
    assert sum(cut[-4:]) == 4
    m, _ = modes(written(job([shapes.circle((100, 100), 40)], corner_stop=True)))
    i = [k for k, (ln, on) in enumerate(m) if on]
    down = next(k for k, (ln, on) in enumerate(m) if ln.startswith("G1"))
    assert len(m) > 60 and len(i) == 2 and i[0] == down                # (at the end of the plunge and of the cut)


def seg(deg, L=10.0):
    u = (math.cos(math.radians(deg)), math.sin(math.radians(deg)), 0.0)
    return (L, u, u)


def test_what_a_corner_is():
    assert corner_stops([]) == []
    assert corner_stops([seg(0), seg(10), seg(20), seg(30)]) == [False, False, False, True]     # (a curve in short steps)
    assert corner_stops([seg(0), seg(25), seg(30)]) == [True, False, True]
    assert corner_stops([seg(0), seg(180)]) == [True, True]
    assert corner_stops([seg(0), seg(15, 0.1), seg(30, 0.1), seg(45, 0.1), seg(60)])[1:4].count(True) >= 1   # (a tiny rounding)
    assert corner_stops([seg(0), seg(77, 0.001), seg(90)]) == [True, True, True]                 # (a speck in a corner)
    assert corner_stops([seg(0), seg(77, 0.001), seg(3)]) == [False, False, True]                # (a speck on a straight line)


def test_only_the_toolpaths_that_are_set_to():
    p = job([shapes.rectangle(20, 20, 100, 60)], 3)
    p.toolpaths[1].corner_stop = True
    lines = [x.strip() for x in written(p)]
    a, b, c = (next(i for i, x in enumerate(lines) if x.startswith(f"( T{k} ")) for k in range(3))
    at = [i for i, x in enumerate(lines) if x in ("G61", "G64")]
    assert at and all(b < i < c for i in at) and lines[at[-1]] == "G64"


def test_the_mode_of_the_file_is_put_back():
    p = job([shapes.rectangle(20, 20, 100, 60)], corner_stop=True)
    lines = written(p, "linuxcnc")
    assert "G64 P0.01" in lines and "G64" not in lines and "G61" in lines
    p.material.corner_mode = "exact"                                    # (every line stops already)
    assert [x.strip() for x in written(p)].count("G61") == 1


def test_a_post_without_the_code_says_so():
    p = job([shapes.rectangle(20, 20, 100, 60)], corner_stop=True)
    q = copy.copy(REGISTRY.posts["mach3"])
    q.blocks = {**q.blocks, "corner_stop": ""}
    tps = sheet_toolpaths(p, compute_all(p), p.sheets[0])
    with pytest.raises(ValueError, match="stop at its corners"):
        post_toolpaths(p, p.sheets[0], tps, q)
    p.toolpaths[0].corner_stop = False
    assert post_toolpaths(p, p.sheets[0], tps, q)


def test_it_is_kept_and_nothing_has_to_be_calculated_for_it():
    p = job([shapes.rectangle(20, 20, 100, 60)])
    d = p.to_dict()
    assert "corner_stop" not in str(d)
    sig, all_ = store.toolpath_signature(p, p.toolpaths[0]), store.toolpath_signature(p, p.toolpaths[0], True)
    p.toolpaths[0].corner_stop = True
    assert store.toolpath_signature(p, p.toolpaths[0]) == sig
    assert store.toolpath_signature(p, p.toolpaths[0], True) != all_     # (a file saved before is another one)
    assert project_from_dict(p.to_dict()).toolpaths[0].corner_stop is True


def test_the_time_counts_the_stops():
    p = job([shapes.rectangle(20, 20, 100, 60), shapes.circle((200, 100), 40)])
    tp = sheet_toolpaths(p, compute_all(p), p.sheets[0])[0]
    t0 = tp.stats(p.machine_for(tp)).time_s
    p.toolpaths[0].corner_stop = True
    mc = p.machine_for(tp)
    t1 = tp.stats(mc).time_s
    every = tp.stats(timing.Machine(mc.rapid_rate, mc.z_rapid_rate, mc.accel, mc.corner_dev, 1.0, "stop")).time_s
    assert t0 < t1 <= every + 1e-9
    found = timing.calibrate_all([tp.moves], t1, timing.Machine(accel=900.0), corner_stop=[True])
    assert found.accel == pytest.approx(mc.accel, rel=0.02)


def test_the_window_sets_it_without_a_calculation(rwin, monkeypatch):
    from iyicam.gui.dialogs import ToolpathDialog
    win, _ = rwin
    c = win.ctrl
    c.add_vectors([VectorObject([shapes.rectangle(20, 20, 100, 60)], c.layer_id, "")])
    c.add_toolpath(ToolpathDef("A", "profile", Tool("e", "end_mill", 4.0), {"cut_depth": 1.0, "through": False},
                               Selection("vectors", [c.sheet.vectors[0].id])))
    c.apply_toolpath_edit(ToolpathDialog(c, "profile", copy.deepcopy(c.project.toolpaths[0]), win).toolpath())
    c.recalculate()                                                     # (with every setting of the window)
    t = c.project.toolpaths[0]
    moves = c.results_for(t)[0].toolpaths[0].moves
    d = ToolpathDialog(c, "profile", copy.deepcopy(t), win)
    assert not d.corner_stop.isChecked()
    d.corner_stop.setChecked(True)
    monkeypatch.setattr(c, "recalculate", lambda *a, **k: pytest.fail("calculated"))
    assert c.apply_toolpath_edit(d.toolpath())
    t = c.project.toolpaths[0]
    assert t.corner_stop and c.results_for(t)[0].toolpaths[0].moves == moves and t.id not in c.refresh_stale()
    c.undo()
    assert not c.project.toolpaths[0].corner_stop


def test_presets_and_packages_keep_it():
    from iyicam.cam import tp_packages, tp_presets
    p = job([shapes.rectangle(20, 20, 100, 60)], corner_stop=True)
    t = p.toolpaths[0]
    f = {x["key"]: {"value": x["value"]} for x in tp_presets.fields(t, [])}
    new = copy.deepcopy(t)
    new.corner_stop = False
    tp_presets.apply(tp_presets.check({"name": "a", "op": "profile", "fields": f}), new, p)
    assert new.corner_stop
    pkg = tp_packages.from_toolpaths("k", [t])
    assert tp_packages.check(pkg)["items"][0]["corner_stop"] is True


@pytest.mark.parametrize("lang", ["en", "tr"])
def test_every_word_the_posts_write_is_explained(lang):
    from iyicam.post import guide
    p = job([shapes.rectangle(20, 20, 100, 60, 6.0)], corner_stop=True)
    p.toolpaths[0].tool.coolant = "flood"
    tps = sheet_toolpaths(p, compute_all(p), p.sheets[0])
    for post in list(REGISTRY.posts.values()):
        lines = post_toolpaths(p, p.sheets[0], tps, post)[0][1].splitlines()
        assert any("G61" in x for x in lines), post.id
        for i, ln in enumerate(lines[:60] + lines[-40:]):
            for w in guide.explain([ln], 0, lang)["words"]:
                assert w["text"] != guide._t("unknown", lang), (post.id, ln, w["word"])
    w = guide.explain(["G64 P0.01"], 0, lang)["words"][1]
    assert w["text"] == guide._t("tolerance", lang) != guide.WORDS["P"][lang]
