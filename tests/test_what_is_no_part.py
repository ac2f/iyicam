"""What lies on a sheet and is no part of the job (its waste drawn as vectors, its screw holes, a locked layer) is not nested,
not counted as used material, and does not use up the leftover."""
import pytest
from conftest import make_project

from iyicam import cli
from iyicam.builtins import ensure_registered
from iyicam.builtins.shaping import not_parts
from iyicam.core import shapes
from iyicam.core.commands import CommandContext, run_command
from iyicam.core.document import Project
from iyicam.core.registry import REGISTRY
from iyicam.service import ops, ops_job

ensure_registered(REGISTRY)


def do(p, s, key, **values):
    run_command(REGISTRY.commands[key], CommandContext(p, s, []), values)


@pytest.fixture
def sheet():
    """Two parts at the bottom left of a sheet, its screw holes round the edge, the rest of it drawn as waste."""
    p, s, objs = make_project([[shapes.rectangle(40, 40, 100, 80)], [shapes.rectangle(180, 40, 100, 80)]], size=(600, 1000))
    do(p, s, "create.screw_holes", keep_from="vectors")
    do(p, s, "create.waste")
    aside = {v.id: v.bbox() for v in s.vectors if v.id in not_parts(p, s)}
    assert len(aside) > 5
    return p, s, objs, aside


def same(p, aside):
    now = {v.id: v.bbox() for s in p.sheets for v in s.vectors if v.id in aside}
    assert now.keys() == aside.keys()
    for i, b in aside.items():
        assert (now[i].xmin, now[i].ymin) == pytest.approx((b.xmin, b.ymin)), "it was moved like a part"


def test_the_leftover_of_a_sheet_with_its_waste_drawn(sheet):
    p, s, *_ = sheet
    for op in (ops.op_leftover, ops_job.op_stock_leftover):
        plates = op({"project": p.to_dict(), "sheet": s.id})["plates"]
        assert plates and max(q["height"] for q in plates) > 800, op.__name__


def test_the_nesting_of_the_page_leaves_them_where_they_are(sheet):
    p, s, objs, aside = sheet
    r = ops.op_nest({"project": p.to_dict(), "sheet": s.id, "settings": {"width": 600, "height": 1000, "iterations": 1}})
    out = ops.load_project(r["project"])
    assert r["placed"] == 2
    same(out, aside)
    u = r["sheets"][0]["usage"]
    assert u["covered"] == pytest.approx(2 * 8000 / 600000, abs=1e-3) and u["taken"] < 0.5 and not u["strip_end"]
    # what is asked for by name is nested, whatever it is
    hole = next(i for i in aside if p.layer(next(v for v in s.vectors if v.id == i).layer_id).name == "Screw holes")
    r = ops.op_nest({"project": p.to_dict(), "objects": [hole], "settings": {"width": 600, "height": 1000, "iterations": 1}})
    assert r["placed"] == 1


def test_a_locked_layer_stays_put_in_the_nesting_of_the_page(sheet):
    p, s, objs, aside = sheet
    from iyicam.core.document import Layer
    p.layers.append(Layer("Fixed"))
    p.layers[-1].locked = True
    objs[1].layer_id = p.layers[-1].id
    r = ops.op_nest({"project": p.to_dict(), "sheet": s.id, "settings": {"width": 600, "height": 1000, "iterations": 1}})
    assert r["placed"] == 1
    same(ops.load_project(r["project"]), {**aside, objs[1].id: objs[1].bbox()})


def test_the_nesting_of_the_command_line_too(sheet, tmp_path, capsys):
    p, s, objs, aside = sheet
    p.save(tmp_path / "a.icam")
    assert cli.main(["nest", str(tmp_path / "a.icam"), "-o", str(tmp_path / "b.icam"), "--width", "600", "--height", "1000"]) == 0
    out = capsys.readouterr().out
    assert "placed 2," in out and "parts cover 2.7%" in out and "strip" not in out
    same(Project.load(tmp_path / "b.icam"), aside)


def test_parts_are_not_nested_over_the_ones_that_stay():
    """Some of the parts of a sheet are nested: the others stay where they are, and nothing is put on top of them."""
    from iyicam.core import clip, vectorops
    p, s, objs = make_project([[shapes.rectangle(10, 10, 280, 280)], [shapes.rectangle(310, 10, 100, 80)],
                               [shapes.rectangle(310, 110, 100, 80)]], size=(600, 400))
    r = ops.op_nest({"project": p.to_dict(), "sheet": s.id, "objects": [o.id for o in objs[1:]],
                     "settings": {"width": 600, "height": 400, "iterations": 1}})
    out = ops.load_project(r["project"])
    assert r["placed"] == 2
    for sh in out.sheets:
        regions = [vectorops.region(v.contours) for v in sh.vectors]
        for i, a in enumerate(regions):
            for b in regions[:i]:
                assert abs(clip.area(clip.boolean(a, b, "intersection"))) < 1e-3


def test_the_waste_is_not_told_as_not_cut(sheet):
    from iyicam.cam import precheck
    p, s, objs, aside = sheet
    assert [[v.id for v in vs] for _lid, _name, vs, _where in precheck.not_cut(p, [s])] == [[o.id for o in objs]]
