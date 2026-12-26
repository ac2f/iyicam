"""The colours and the pictures of a drawing: read from CDR and PDF, kept in the project, written by the exports."""
import json
import struct
import zlib

import numpy as np
import pytest

from conftest import make_project
from test_pdf_import import make_pdf, no_gs, read  # noqa: F401  (a fixture)
from iyicam.core import colour, shapes
from iyicam.core.document import Project, Selection, ToolpathDef, VectorObject, project_from_dict, project_to_dict
from iyicam.core.geom import Transform
from iyicam.core.picture import Picture, file_size, frame, png, rgba
from iyicam.formats import cdr_style, pdf, svg

PIX = np.array([[[255, 0, 0], [0, 255, 0], [0, 0, 255]], [[0, 0, 0], [255, 255, 255], [90, 90, 90]]], np.uint8)


def photo(p, x=10, y=10, w=60, h=40, clip=None, **kw):
    f = [frame((x, y), (x + w, y), (x + w, y + h), (x, y + h))]
    return VectorObject(f + ([clip] if clip else []), p.layers[0].id, "Photo", picture=Picture(png(PIX), 3, 2, **kw))


def near(a, b, tol=6):
    return all(abs(x - y) <= tol for x, y in zip(colour.rgb_of(a), colour.rgb_of(b)))


def test_inks_look_as_corel_draw_shows_them():
    for inks, want in (((0, 1, 1, 0), "#e31e24"), ((1, 1, 0, 0), "#393185"), ((1, 0, 0, 0), "#00a0e3"), ((1, 0, 1, 0), "#009846"),
                       ((0, 0, 1, 0), "#ffed00"), ((0, 0, 0, 1), "#2b2a29"), ((0, 0, 0, 0), "#ffffff")):
        assert near(colour.cmyk_hex(*inks), want, 2)
    px = np.array([[0, 255, 255, 0], [255, 0, 0, 0]], np.uint8)
    assert [colour.hex_of(*q) for q in colour.cmyk_pixels(px)] == [colour.cmyk_hex(0, 1, 1, 0), colour.cmyk_hex(1, 0, 0, 0)]


def test_the_colours_of_a_corel_draw_file():
    def c(model, *v):
        return struct.pack("<H6x", model) + bytes(v)
    assert cdr_style.colour(c(2, 0, 100, 100, 0), 0) == (colour.cmyk_hex(0, 1, 1, 0), True)
    assert cdr_style.colour(c(0x11, 0, 255, 255, 0), 0) == (colour.cmyk_hex(0, 1, 1, 0), True)
    assert cdr_style.colour(c(5, 0x30, 0x20, 0x10, 0), 0) == ("#102030", True)                    # (blue comes first)
    assert cdr_style.colour(c(9, 90, 0, 0, 0), 0) == ("#5a5a5a", True)
    assert cdr_style.colour(c(0x19, 1, 0, 100, 0), 0)[1] is False                                 # (a spot colour: not known)
    rec = struct.pack("<IHH", 7, 1, 0) + c(5, 0, 0, 255, 0)
    assert cdr_style.fill(rec, 1200) == (7, "#ff0000", "")
    assert cdr_style.fill(struct.pack("<IH", 8, 0), 1200) == (8, None, "")


def test_fills_lines_and_grey_of_a_pdf(tmp_path, no_gs):  # noqa: F811
    objs, _, _ = read(tmp_path, make_pdf(
        b"1 0 0 rg 0 0 100 100 re f\n0 1 1 0 k 200 0 100 100 re f\n0.5 g 0 0 1 RG 5 w 400 0 100 100 re B\n0 0 0 1 K 1 w 10 200 m 300 200 l S"))
    a, b, c, d = sorted(objs, key=lambda o: (o.bbox().ymin > 50, o.bbox().xmin))
    assert a.fill == "#ff0000" and a.stroke == colour.NONE
    assert near(b.fill, "#e31e24")
    assert near(c.fill, "#808080", 2) and c.stroke == "#0000ff" and c.stroke_width == pytest.approx(5 * 25.4 / 72, abs=1e-3)
    assert d.fill is None and near(d.stroke, "#2b2a29")


def test_a_gradient_and_a_picture_of_a_pdf(tmp_path, no_gs):  # noqa: F811
    body = zlib.compress(PIX.tobytes())
    img = (b"<< /Type /XObject /Subtype /Image /Width 3 /Height 2 /BitsPerComponent 8 /ColorSpace /DeviceRGB /Filter /FlateDecode "
           b"/Length %d >>\nstream\n" % len(body)) + body + b"\nendstream"
    sh = (b"<< /ShadingType 2 /ColorSpace /DeviceRGB /Coords [0 0 100 0] /Extend [true true] "
          b"/Function << /FunctionType 2 /Domain [0 1] /C0 [1 0 0] /C1 [0 0 1] /N 1 >> >>")
    objs, r, _ = read(tmp_path, make_pdf(b"q 300 0 0 200 50 40 cm /I0 Do Q\nq 400 40 100 100 re W n 1 0 0 1 400 0 cm /S0 sh Q", [img, sh],
                                         resources=b"<< /XObject << /I0 5 0 R >> /Shading << /S0 6 0 R >> >>"))
    pic = next(o for o in objs if o.picture)
    k = 25.4 / 72
    assert (pic.bbox().xmin, pic.bbox().width, pic.bbox().height) == pytest.approx((50 * k, 300 * k, 200 * k), abs=1e-3)
    assert (rgba(pic.picture)[:, :, :3] == PIX).all()                         # (every pixel, the right way up)
    g = colour.gradient(next(o for o in objs if not o.picture).fill)
    assert g.kind == "linear" and near(g.stops[0][1], "#ff0000") and near(g.stops[-1][1], "#0000ff")
    assert not r.skipped


def drawing():
    p, s, (a, b) = make_project([shapes.rectangle(100, 100, 80, 50), shapes.circle((300, 200), 40)])
    a.fill, a.stroke, a.stroke_width = "#e31e24", "#393185", 2.0
    b.fill, b.stroke = "linear(30; #ffed00 0, #009846 1)", colour.NONE
    s.vectors += [photo(p), photo(p, 400, 50, 90, 60, clip=shapes.circle((445, 80), 25))]
    return p, s


def test_the_project_keeps_them_and_every_picture_once():
    p, s = drawing()
    d = json.loads(json.dumps(project_to_dict(p)))
    assert len(d["images"]) == 1                                              # (the same photo twice: kept once)
    q = project_from_dict(d)
    for o, n in zip(s.vectors, q.sheets[0].vectors):
        assert (o.fill, o.stroke, o.stroke_width) == (n.fill, n.stroke, n.stroke_width) and len(o.contours) == len(n.contours)
        assert (o.picture is None) == (n.picture is None) and (o.picture is None or o.picture.data == n.picture.data)
    d["sheets"][0]["vectors"][0].update(fill="nonsense(", stroke=5, stroke_width="x")          # (a damaged file is still read)
    n = project_from_dict(d).sheets[0].vectors[0]
    assert (n.fill, n.stroke, n.stroke_width) == (None, None, 0.0)


@pytest.mark.parametrize("kind", ["svg", "pdf"])
def test_what_is_exported_is_read_back_with_its_looks(tmp_path, no_gs, kind):  # noqa: F811
    p, s = drawing()
    f = tmp_path / f"a.{kind}"
    (svg.export_svg if kind == "svg" else pdf.export_pdf)(f, p, s)
    q = Project("t")
    q.sheets[0].width, q.sheets[0].height = s.width, s.height
    objs = (svg.import_svg if kind == "svg" else pdf.import_pdf)(f, q, q.sheets[0])
    pics = [o for o in objs if o.picture]
    rest = [o for o in objs if not o.picture]
    assert len(pics) == 2 and len(rest) == 2
    assert all((rgba(o.picture)[:, :, :3] == PIX).all() for o in pics) and sorted(len(o.contours) for o in pics) == [1, 2]
    box, round_ = sorted(rest, key=lambda o: o.bbox().xmin)
    assert (box.fill, box.stroke, round(box.stroke_width, 3)) == ("#e31e24", "#393185", 2.0)
    g = colour.gradient(round_.fill)
    assert g and near(g.stops[0][1], "#ffed00") and abs(g.at[0] - 30) < 1
    assert box.bbox().xmin == pytest.approx(100, abs=0.01) and box.bbox().width == pytest.approx(80, abs=0.01)


def test_a_picture_is_moved_like_a_vector_and_never_cut():
    from conftest import end_mill
    p, s = drawing()
    o = s.vectors[2]
    o.transform(Transform.rotate(np.pi / 2, (0, 0)))
    ll, lr, _, _ = [seg.a for seg in o.contours[0].segs]
    assert ll == pytest.approx((-10, 10)) and lr == pytest.approx((-10, 70))
    g = s.vectors[1]
    g.transform(Transform.rotate(np.pi / 2, (300, 200)))
    assert colour.gradient(g.fill).at[0] == pytest.approx(120)                # (the gradient turns with it)
    t = ToolpathDef("t", "profile", end_mill(6.0), {}, Selection("layers", [], [p.layers[0].id]))
    assert not any(v.picture for v in p.vectors_for(t, s)) and len(p.vectors_for(t, s)) == 2


def test_the_size_of_a_picture_is_read_from_its_header():
    assert file_size(png(PIX)) == (3, 2) and file_size(b"not a picture") is None
    jpg = b"\xff\xd8\xff\xe0\x00\x04ab\xff\xc0\x00\x0b\x08\x00\x07\x00\x09\x01\x01\x11\x00"
    assert file_size(jpg) == (9, 7)
