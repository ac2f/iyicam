"""PDF, Illustrator (.ai) and EPS: read by our own PDF reader, PostScript through Ghostscript (when installed)."""
from __future__ import annotations

import math
import zlib

import pytest

from iyicam.core.document import Project, VectorObject
from iyicam.core.geom import Arc, Contour, Line
from iyicam.core.registry import REGISTRY
from iyicam.formats import pdf
from iyicam.formats.report import ImportReport

PT = 25.4 / 72


@pytest.fixture
def no_gs(monkeypatch):
    monkeypatch.setattr(pdf, "find_ghostscript", lambda: None)


def make_pdf(content: bytes, extra: list[bytes] = (), page_extra: bytes = b"", compress: bool = True,
             resources: bytes = b"<< >>") -> bytes:
    """A PDF of one page; ``extra`` are objects 5, 6, ... ."""
    stream = zlib.compress(content) if compress else content
    filt = b"/Filter /FlateDecode " if compress else b""
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 720 360] /Contents 4 0 R /Resources " + resources
            + b" " + page_extra + b" >>",
            b"<< /Length %d %s>>\nstream\n" % (len(stream), filt) + stream + b"\nendstream"] + list(extra)
    out = b"%PDF-1.4\n"
    for i, o in enumerate(objs, 1):
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    # no cross-reference table at all: the reader finds the objects by itself
    return out + b"trailer\n<< /Root 1 0 R >>\n%%EOF\n"


def bboxes(objs):
    return sorted(tuple(round(v, 3) for v in (o.bbox().xmin, o.bbox().ymin, o.bbox().xmax, o.bbox().ymax))
                  for o in objs)


def flat(boxes):
    return [v for b in boxes for v in b]


def read(tmp_path, data: bytes, name="a.pdf", **kw):
    f = tmp_path / name
    f.write_bytes(data)
    p = Project("t")
    r = ImportReport()
    return pdf.import_pdf(f, p, p.sheets[0], report=r, **kw), r, p


def test_the_formats_are_registered():
    for ext in ("pdf", "ai", "eps"):
        assert REGISTRY.importer_for("." + ext).func is pdf.import_pdf
    assert "pdf" in REGISTRY.exporters and "eps" in REGISTRY.exporters


def test_lines_curves_rectangles_and_the_matrix_of_a_page(tmp_path, no_gs):
    content = (b"q 2 0 0 2 10 10 cm\n"
               b"0 0 m 72 0 l 72 36 l h S\n"              # a triangle, scaled by 2 and moved by 10 pt
               b"Q\n"
               b"200 100 50 25 re f\n"                     # a filled rectangle
               b"400 100 m 400 155.23 444.77 200 500 200 c 500 100 l S\n")
    objs, r, _ = read(tmp_path, make_pdf(content))
    assert len(objs) == 3 and r.via == "PDF"
    k = PT
    assert bboxes(objs)[0] == pytest.approx((10 * k, 10 * k, 154 * k, 82 * k), abs=1e-3)
    rect = next(o for o in objs if len(o.contours[0].segs) == 4)
    assert rect.closed and rect.bbox().width == pytest.approx(50 * k)
    curve = next(o for o in objs if type(o.contours[0].segs[0]).__name__ == "Bezier")
    assert not curve.closed                             # a stroke that does not come back is left open
    assert r.page == pytest.approx((720 * k, 360 * k))


def test_forms_rotation_inline_images_and_a_file_without_a_cross_reference_table(tmp_path, no_gs):
    form = b"0 0 m 10 0 l 10 10 l 0 10 l h f"
    content = (b"BI /W 2 /H 1 /BPC 8 /CS /G ID \x00\xff EI\n"
               b"q 1 0 0 1 100 50 cm /Fm0 Do Q")
    xo = b"<< /Type /XObject /Subtype /Form /BBox [0 0 10 10] /Matrix [2 0 0 2 0 0] /Length %d >>\nstream\n%s\nendstream" \
         % (len(form), form)
    data = make_pdf(content, [xo], page_extra=b"/Rotate 90", resources=b"<< /XObject << /Fm0 5 0 R >> >>")
    objs, r, _ = read(tmp_path, data)
    assert len(objs) == 2 and not r.skipped
    pic, *objs = objs
    assert pic.picture is not None and (pic.picture.width, pic.picture.height) == (2, 1)      # (written into the drawing itself)
    # turned a quarter clockwise: the page is 360 wide and 720 high; x' = y, y' = 720 - x
    k = PT
    assert bboxes(objs)[0] == pytest.approx((50 * k, 600 * k, 70 * k, 620 * k), abs=1e-3)
    assert r.page == pytest.approx((360 * k, 720 * k))


def test_layers_of_illustrator_become_layers(tmp_path, no_gs):
    content = (b"/OC /MC0 BDC 0 0 m 100 0 l S EMC\n"
               b"/OC /MC1 BDC 0 50 m 100 50 l S EMC\n"
               b"0 90 m 100 90 l S")
    extra = [b"<< /Type /OCG /Name (Kesim) >>", b"<< /Type /OCG /Name <FEFF004B0061007a0131006b> >>"]
    data = make_pdf(content, extra, resources=b"<< /Properties << /MC0 5 0 R /MC1 6 0 R >> >>")
    objs, r, p = read(tmp_path, data)
    names = {p.layer_by_id(o.layer_id).name if hasattr(p, "layer_by_id") else
             next(l.name for l in p.layers if l.id == o.layer_id) for o in objs}
    assert {"Kesim", "Kazık"} <= names
    objs2, _, p2 = read(tmp_path, data, keep_layers=False)
    assert {o.layer_id for o in objs2} == {p2.layers[0].id}


def test_an_outline_drawn_twice_is_imported_once_and_text_is_reported(tmp_path, no_gs):
    content = (b"0 0 m 50 0 l 50 50 l h f\n0 0 m 50 0 l 50 50 l h S\n"
               b"BT /F1 12 Tf 10 10 Td (Hello) Tj ET")
    objs, r, _ = read(tmp_path, make_pdf(content))
    assert len(objs) == 1
    assert r.skipped["TEXT"] == 1
    assert any("twice" in n for n in r.notes) and any("Ghostscript" in n for n in r.notes)


def test_clipping_paths_are_not_drawn(tmp_path, no_gs):
    objs, _, _ = read(tmp_path, make_pdf(b"0 0 720 360 re W n 10 10 m 20 20 l S"))
    assert len(objs) == 1 and objs[0].bbox().width == pytest.approx(10 * PT)


def test_objects_inside_an_object_stream(tmp_path, no_gs):
    content = zlib.compress(b"0 0 m 72 72 l S")
    head_objs = [b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                 b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] /Contents 4 0 R >>"]
    offs, body = [], b""
    for o in head_objs:
        offs.append(len(body))
        body += o + b" "
    header = b"2 %d 3 %d " % (offs[0], offs[1])
    packed = zlib.compress(header + body)
    data = (b"%PDF-1.5\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
            + b"4 0 obj\n<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(content) + content + b"\nendstream\nendobj\n"
            + b"5 0 obj\n<< /Type /ObjStm /N 2 /First %d /Length %d /Filter /FlateDecode >>\nstream\n"
            % (len(header), len(packed)) + packed + b"\nendstream\nendobj\n"
            + b"6 0 obj\n<< /Type /XRef /Root 1 0 R /Size 7 /W [1 1 1] /Length 0 >>\nstream\n\nendstream\nendobj\n%%EOF")
    objs, _, _ = read(tmp_path, data)
    assert len(objs) == 1 and objs[0].bbox().width == pytest.approx(25.4)


def test_the_filters_of_old_files():
    assert pdf.decode(b"<~87cURD]i,\"Ebo80~>", "ASCII85Decode", None) == b"Hello World!"
    assert pdf.decode(b"48656c6c6f>", "ASCIIHexDecode", None) == b"Hello"
    # "-----A---B" packed by LZW (the example of the PDF reference)
    assert pdf._lzw(bytes([0x80, 0x0B, 0x60, 0x50, 0x22, 0x0C, 0x0C, 0x85, 0x01])) == b"-----A---B"
    assert pdf.decode(bytes([2, 65, 66, 67, 253, 68, 128]), "RunLengthDecode", None) == b"ABCDDDD"


def test_page_choice_and_wrong_files(tmp_path, no_gs):
    with pytest.raises(pdf.PdfError) as e:
        read(tmp_path, make_pdf(b"0 0 m 1 1 l S"), page=2)
    assert e.value.code == "pdf_no_such_page"
    with pytest.raises(pdf.PdfError) as e:
        read(tmp_path, make_pdf(b"BT (x) Tj ET"))
    assert e.value.code == "pdf_empty" and "only text" in str(e.value)
    with pytest.raises(pdf.PdfError) as e:
        read(tmp_path, b"%PDF-1.5\n% Adobe Illustrator ... saved without PDF Content ...", name="x.ai")
    assert e.value.code == "ai_no_pdf"
    with pytest.raises(pdf.PdfError) as e:
        read(tmp_path, b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\nnewpath 0 0 moveto stroke\n", name="x.eps")
    assert e.value.code == "eps_needs_gs"


AI_EPS = b"""%!PS-Adobe-3.0 EPSF-3.0
%%Creator: Adobe Illustrator(R) 8.0
%%BoundingBox: 100 100 300 200
%%EndComments
%%BeginProlog
/m {moveto} def
%%EndProlog
%%BeginSetup
%%EndSetup
%AI5_BeginLayer
1 1 1 1 0 0 0 79 128 255 0 50 Lb
(Kesim) Ln
0 A
100 100 m
300 100 L
300 200 L
100 200 L
100 100 L
f
150 150 m
150 177.6 172.4 200 200 200 c
250 150 l
S
0 To
1 0 0 1 120 120 0 Tp
(Hi) Tx
TO
LB
%AI5_EndLayer--
%%Trailer
%%EOF
"""


def test_an_illustrator_eps_is_read_without_ghostscript(tmp_path, no_gs):
    objs, r, p = read(tmp_path, AI_EPS, name="logo.eps")
    assert len(objs) == 2 and "Illustrator" in r.via
    k = PT
    assert bboxes(objs)[0] == pytest.approx((0, 0, 200 * k, 100 * k), abs=1e-3)
    assert objs[0].closed and not objs[1].closed
    assert r.skipped["TEXT"] == 1
    assert {l.name for l in p.layers} >= {"Kesim"}


def sample_project():
    p = Project("t")
    s = p.sheets[0]
    cut = p.ensure_layer("Kesim")
    sq = Contour([Line((10, 10), (60, 10)), Line((60, 10), (60, 40)), Line((60, 40), (10, 40)),
                  Line((10, 40), (10, 10))], True)
    circ = Contour([Arc((100, 50), (80, 50), 1.0), Arc((80, 50), (100, 50), 1.0)], True)
    s.vectors += [VectorObject([sq], p.layers[0].id), VectorObject([circ], cut.id)]
    return p, s


def test_export_pdf_reads_back_the_same_drawing_and_layers(tmp_path, no_gs):
    p, s = sample_project()
    pdf.export_pdf(tmp_path / "out.pdf", p, s)
    objs, r, q = read(tmp_path, (tmp_path / "out.pdf").read_bytes())
    assert flat(bboxes(objs)) == pytest.approx([10, 10, 60, 40, 80, 40, 100, 60], abs=1e-3)
    assert "Kesim" in {l.name for l in q.layers}
    circle = next(o for o in objs if o.bbox().xmin > 70)
    pts = [circle.contours[0].segs[0].a]
    assert all(abs(math.dist(pt, (90, 50)) - 10) < 1e-3 for pt in pts)


@pytest.mark.skipif(pdf.find_ghostscript() is None, reason="Ghostscript is not installed")
def test_export_eps_reads_back_through_ghostscript(tmp_path):
    p, s = sample_project()
    pdf.export_eps(tmp_path / "out.eps", p, s)
    objs, r, _ = read(tmp_path, (tmp_path / "out.eps").read_bytes(), name="out.eps")
    assert "Ghostscript" in r.via
    assert flat(bboxes(objs)) == pytest.approx([10, 10, 60, 40, 80, 40, 100, 60], abs=1e-2)


def test_the_box_of_an_eps_holds_what_lies_beside_the_sheet(tmp_path):
    """(a part over the edge of the sheet or beside it was left out by the program that opened the file)"""
    from iyicam.core import shapes
    p = Project()
    s = p.sheets[0]
    s.width, s.height = 300, 200
    s.vectors.append(VectorObject([shapes.rectangle(20, 20, 50, 50)], p.layers[0].id))
    f = tmp_path / "out.eps"
    pdf.export_eps(f, p, s)
    assert "%%BoundingBox: 0 0 851 567" in f.read_text("latin-1")             # (nothing beside it: the sheet, as ever)
    s.vectors += [VectorObject([shapes.rectangle(x, 20, 50, 50)], p.layers[0].id) for x in (-100, 270, 400)]
    pdf.export_eps(f, p, s)
    box = pdf._bbox_of_ps(f.read_text("latin-1"))
    assert box == pytest.approx([-100 / PT, 0, 450 / PT, 200 / PT], abs=1e-3)
    if pdf.find_ghostscript() is not None:
        assert len(read(tmp_path, f.read_bytes(), name="out.eps")[0]) == 4


@pytest.mark.skipif(pdf.find_ghostscript() is None, reason="Ghostscript is not installed")
def test_ghostscript_turns_the_text_of_a_pdf_into_outlines(tmp_path):
    font = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    data = make_pdf(b"0 0 m 10 0 l S BT /F1 48 Tf 100 100 Td (iyi) Tj ET", [font],
                    resources=b"<< /Font << /F1 5 0 R >> >>")
    objs, r, _ = read(tmp_path, data)
    assert len(objs) > 2 and "Ghostscript" in r.via and not r.skipped.get("TEXT")
    objs2, r2, _ = read(tmp_path, data, text_to_curves=False)
    assert len(objs2) == 1 and r2.skipped["TEXT"] == 1


def test_the_window_imports_a_pdf_with_its_layers(tmp_path, no_gs, monkeypatch):
    from PySide6.QtWidgets import QApplication, QMessageBox

    from iyicam.gui.app import create_window
    from iyicam.gui.dialogs import ImportDialog
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)
    p, s = sample_project()
    f = tmp_path / "out.pdf"
    pdf.export_pdf(f, p, s)
    app, w = create_window(["test"], load_plugins=False)
    try:
        w.ctrl.settings.auto_recalculate = False
        names = {prm.name for prm in ImportDialog(w.ctrl, str(f), w).params}
        assert {"keep_layers", "scale", "text_to_curves", "page", "center"} <= names
        objs = w.import_vectors(str(f), {"scale": 50.0, "keep_layers": True, "page": 1, "center": False})
        assert len(objs) == 2
        layer = {lay.id: lay.name for lay in w.ctrl.project.layers}
        assert "Kesim" in {layer[o.layer_id] for o in objs}
        assert min(o.bbox().xmin for o in objs) == pytest.approx(5.0, abs=1e-3)
        assert w.import_vectors(str(f), {"page": 3}) == []          # no such page: said, nothing imported
    finally:
        w.ctrl.dirty = False
        w.close()
        QApplication.processEvents()
