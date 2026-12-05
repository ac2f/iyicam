"""PLT (HPGL) import and export: the form CorelDRAW writes, pens as layers, user units, encoded polylines, Beziers."""
import math

import pytest

from iyicam.core.document import Project
from iyicam.core.geom import Arc, Bezier, Contour, Line
from iyicam.core.document import VectorObject
from iyicam.formats.hpgl import decode_pe, export_plt, import_hpgl, parse_hpgl, parse_hpgl_pens, tokens
from iyicam.formats.report import ImportReport

COREL = ("IN;\r\nVS32,1;\r\nWU0;\r\nPW0.350,1;\r\nLT;\r\n"
         "SP1;\r\nPU-4000 -4000;\r\nPD-2000 -4000;\r\nPD-2000 -2000;\r\nPD-4000 -2000;\r\nPD-4000 -3997;\r\n"
         "SP3;\r\nPU-3600 -3600;\r\nPD-2400 -3600;\r\nPD-2400 -2400;\r\nPD-3600 -2400;\r\nPD-3600 -3600;\r\nSP0;")


def load(tmp_path, text, **kw):
    f = tmp_path / "x.plt"
    f.write_bytes(text.encode("latin-1"))
    p = Project("t")
    rep = ImportReport()
    objs = import_hpgl(f, p, p.sheets[0], report=rep, **kw)
    return p, objs, rep


def test_a_corel_file_lands_on_the_sheet_with_its_pens_as_layers_and_its_hair_gap_closed(tmp_path):
    p, objs, rep = load(tmp_path, COREL)
    assert len(objs) == 2 and all(o.contours[0].closed for o in objs)
    bb = p.sheets[0].bbox()
    assert bb.xmin == pytest.approx(0) and bb.ymin == pytest.approx(0)          # (moved from -100 mm onto the sheet)
    assert bb.xmax == pytest.approx(50) and bb.ymax == pytest.approx(50)
    names = {p.layer_by_id(o.layer_id).name if hasattr(p, "layer_by_id") else
             next(l.name for l in p.layers if l.id == o.layer_id) for o in objs}
    assert names == {"Pen 1", "Pen 3"}
    assert any("closed" in n for n in rep.notes)
    # one layer for all, and nothing closed
    p2, objs2, _ = load(tmp_path, COREL, keep_layers=False, close=0)
    assert len({o.layer_id for o in objs2}) == 1 and not all(o.contours[0].closed for o in objs2)


def test_a_drawing_on_the_sheet_keeps_its_place(tmp_path):
    p, objs, _ = load(tmp_path, "IN;SP1;PU400,400;PD800,400,800,800,400,800,400,400;SP0;")
    bb = p.sheets[0].bbox()
    assert (bb.xmin, bb.ymin, bb.xmax, bb.ymax) == pytest.approx((10, 10, 20, 20))


def test_numbers_with_spaces_commas_and_no_semicolons():
    a = parse_hpgl("IN;PU0,0;PD400,0,400,400;PU")
    b = parse_hpgl("IN PU0 0 PD400 0 400 400 PU")
    c = parse_hpgl("in;pu0,0;pd400,0,400,400;pu;")
    for cs in (a, b, c):
        assert len(cs) == 1 and len(cs[0].segs) == 2 and cs[0].segs[-1].b == pytest.approx((10, 10))


def test_device_control_and_labels_are_skipped():
    text = "\x1b.(\x1b.I81;;17:\x1b.N;19:IN;SP1;PU0,0;PD40,0;LBHELLO PD9999\x03PU;DT*;LBX*PD0,40;"
    toks = [t for t, _a in tokens(text)]
    assert toks.count("LB") == 2 and "PD" in toks
    cs = parse_hpgl(text)
    assert len(cs) == 2 and cs[0].segs[0].b == pytest.approx((1, 0))         # (the text's "PD9999" is not a move)


def test_user_units_scale_the_drawing():
    # IP: the paper's corners; SC: 0..100 user units across them -> one user unit is 40 plotter units, 1 mm
    cs = parse_hpgl("IN;IP0,0,4000,4000;SC0,100,0,100;PU0,0;PD100,0;PR0,50;")
    assert cs[0].segs[0].b == pytest.approx((100, 0)) and cs[0].segs[1].b == pytest.approx((100, 50))
    # point factor: 2 plotter units per user unit
    cs = parse_hpgl("IN;SC0,2,0,2,2;PU0,0;PD200,0;")
    assert cs[0].segs[0].b == pytest.approx((10, 0))
    # SC without parameters: plotter units again
    cs = parse_hpgl("IN;IP0,0,4000,4000;SC0,100,0,100;SC;PU0,0;PD400,0;")
    assert cs[0].segs[0].b == pytest.approx((10, 0))


def test_rotation():
    cs = parse_hpgl("IN;RO90;PU0,0;PD400,0;")
    assert cs[0].segs[0].b == pytest.approx((0, 10), abs=1e-9)


def _pe_number(v: int, seven: bool = False) -> str:
    """The PE encoding of an integer (what a cutter writes)."""
    n = (-v * 2 + 1) if v < 0 else v * 2
    base = 32 if seven else 64
    out = ""
    while n >= base:
        out += chr(63 + n % base)
        n //= base
    return out + chr((95 if seven else 191) + n)


def test_encoded_polylines_are_read():
    data = "=" + _pe_number(0) + _pe_number(0) + _pe_number(400) + _pe_number(0) + _pe_number(0) + _pe_number(400)
    moves = decode_pe(data)
    assert [m[1][:3] for m in moves] == [(0, 0, True), (400, 0, True), (0, 400, True)] and moves[0][1][3] is True
    pen = ":" + _pe_number(2)
    up = "<" + _pe_number(1000) + _pe_number(1000)
    seven = "7" + _pe_number(-40, True) + _pe_number(0, True)
    text = "IN;PE" + pen + up + _pe_number(400) + _pe_number(0) + ";PE" + seven + ";"
    strokes = parse_hpgl_pens(text)
    assert strokes[0][0] == 2
    seg = strokes[0][1].segs[0]
    assert seg.a == pytest.approx((25, 25)) and seg.b == pytest.approx((35, 25))
    # (the pen stays down: the second PE goes on with the same stroke; 7-bit mode, a negative number)
    assert len(strokes) == 1 and strokes[0][1].segs[1].b == pytest.approx((34, 25))
    frac = decode_pe(">" + _pe_number(1) + _pe_number(3) + _pe_number(-3))
    assert frac[0][1][:2] == (1.5, -1.5)


def test_beziers_and_arcs():
    cs = parse_hpgl("IN;PU0,0;PD;BZ0,400,400,400,400,0;PU;PU0,0;PD;AA200,0,180;PU;PU0,0;PD;BR0,400,400,400,400,0;")
    assert isinstance(cs[0].segs[0], Bezier) and cs[0].segs[0].b == pytest.approx((10, 0))
    assert isinstance(cs[1].segs[0], Arc) and cs[1].length() == pytest.approx(math.pi * 5, rel=1e-6)
    assert cs[2].segs[0].b == pytest.approx((10, 0))


def test_export_is_the_form_corel_writes_and_reads_back(tmp_path):
    p = Project("t")
    s = p.sheets[0]
    other = p.add_layer("Second")
    sq = Contour.polyline([(10, 10), (60, 10), (60, 60), (10, 60)], closed=True)
    circle = Contour([Arc((100, 50), (140, 50), 1.0), Arc((140, 50), (100, 50), 1.0)], True)
    s.vectors += [VectorObject([sq], p.layers[0].id), VectorObject([circle], other.id)]
    out = tmp_path / "o.plt"
    export_plt(out, p, s)
    raw = out.read_bytes()
    lines = raw.decode("ascii").split("\r\n")
    assert lines[0] == "IN;" and "LT;" in lines and lines[-1] == "SP0;" and not raw.endswith(b"\r\n")
    assert "SP1;" in lines and "SP2;" in lines and "PU400 400;" in lines
    assert all(l.startswith(("IN", "VS", "WU", "PW", "LT", "SP", "PU", "PD")) for l in lines)
    q = Project("u")
    back = import_hpgl(out, q, q.sheets[0], close=0)
    assert len(back) == 2 and all(o.contours[0].closed for o in back)
    areas = sorted(o.contours[0].area() for o in back)
    # (the circle in straight pieces at most 0.025 mm from it, on the 0.025 mm grid of the plotter)
    assert areas[0] == pytest.approx(math.pi * 400, rel=3e-3) and areas[1] == pytest.approx(2500, rel=1e-6)
    assert q.sheets[0].bbox().xmin == pytest.approx(10)                       # (the zero point is the sheet's)
    # the options
    export_plt(out, p, s, pens="one", curves="arcs", origin="drawing", separator="comma")
    text = out.read_text()
    assert "SP2;" not in text and "AA" in text and "PU0,0;" in text
    q = Project("v")
    back = import_hpgl(out, q, q.sheets[0], close=0)
    assert sorted(o.contours[0].area() for o in back)[0] == pytest.approx(math.pi * 400, rel=1e-6)


def test_export_of_the_selection_only(tmp_path):
    p = Project("t")
    s = p.sheets[0]
    a = VectorObject([Contour([Line((0, 0), (10, 0))])], p.layers[0].id)
    b = VectorObject([Contour([Line((0, 5), (10, 5))])], p.layers[0].id)
    s.vectors += [a, b]
    out = tmp_path / "o.plt"
    export_plt(out, p, s, [b])
    assert out.read_text().count("PU") == 1


def test_the_exporter_is_registered_with_its_options():
    from iyicam.builtins import ensure_registered
    from iyicam.core.registry import REGISTRY
    ensure_registered(REGISTRY)
    e = REGISTRY.exporters["plt"]
    assert {x.name for x in e.params} == {"pens", "curves", "tolerance", "origin", "separator"}
    assert REGISTRY.importer_for(".plt") is not None
