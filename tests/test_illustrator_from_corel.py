"""An .ai file whose drawing is only in Illustrator's own part (CorelDRAW writes them so, and Illustrator when "Create PDF Compatible
File" is off), files saved more than once, and pictures unpacked right and fast."""
import random
import zlib

import pytest

from iyicam.formats import pdf
from test_pdf_import import PT, bboxes, make_pdf, no_gs, read  # noqa: F401

DRAWING = b"""%!PS-Adobe-3.0
%%Creator:Adobe Illustrator (TM) 14.000000 Exported from CorelDRAW
%%BoundingBox:100 200 460 560
%%EndProlog
%%EndSetup
%AI5_BeginLayer
(Cut) Ln
0 0 0 1 k
*u
100 200 m
460 200 L
460 560 L
100 560 L
100 200 L
f
200 300 m
300 300 L
300 400 L
200 400 L
200 300 L
f
*U
0 0 0 1 K
2 w
110 210 m
150 210 L
S
%%Trailer
"""


def ai_file(drawing: bytes, page: bytes = b"1 0 0 1 0 0 cm\n", head: bytes = b"") -> bytes:
    a, b = drawing[:200], zlib.compress(drawing[200:])
    return make_pdf(page, [
        b"<< /AIPrivateData1 6 0 R /AIPrivateData2 7 0 R /NumBlock 2 >>",
        b"<< /Length %d >>\nstream\n" % len(a) + a + b"\nendstream",
        b"<< /Length %d /Filter [/ASCIIHexDecode /FlateDecode] >>\nstream\n" % (2 * len(b) + 1) + b.hex().encode() + b">\nendstream",
    ], page_extra=b"/PieceInfo << /Illustrator << /Private 5 0 R >> >>").replace(b"%PDF-1.4\n", b"%PDF-1.4\n" + head)


def packed(drawing: bytes, tag=b"%AI12_CompressedData") -> bytes:
    if tag == b"%AI12_CompressedData":
        return b"%%BoundingBox: 0 0 1 1\r\n" + b" " * 200 + tag + zlib.compress(drawing)
    zstd = pytest.importorskip("compression.zstd")
    return b" " * 220 + tag + zstd.compress(drawing)


def right(objs, k=1.0):
    u = PT * k
    assert [len(o.contours) for o in objs] == [2, 1]                     # (the hole belongs to its part)
    assert bboxes(objs)[0] == pytest.approx((0, 0, 360 * u, 360 * u), abs=2e-3)
    assert objs[1].contours[0].closed is False and objs[1].stroke_width == pytest.approx(2 * u)


def test_the_drawing_of_an_ai_file_of_coreldraw_is_read(tmp_path, no_gs):  # noqa: F811
    objs, r, p = read(tmp_path, ai_file(DRAWING), name="x.ai")
    right(objs)
    assert "Illustrator" in r.via and p.layer(objs[0].layer_id).name == "Cut" and not r.summary()


@pytest.mark.parametrize("tag", [b"%AI12_CompressedData", b"%AI24_ZStandard_Data"])
def test_a_file_saved_without_its_pdf_content_is_read_from_its_own_part(tmp_path, no_gs, tag):  # noqa: F811
    notice = b"BT /F1 12 Tf (This is an Adobe Illustrator File that was) Tj ET"
    for head in (b"% saved without PDF Content\n", b""):                 # (said in plain words, or only on the packed page)
        objs, r, _p = read(tmp_path, ai_file(packed(DRAWING, tag), page=notice, head=head), name="x.ai")
        right(objs)
        assert not r.summary()


def test_a_large_canvas_is_ten_times_as_large_and_text_is_said(tmp_path, no_gs):  # noqa: F811
    big = DRAWING.replace(b"%%EndProlog", b"%AI24_LargeCanvasScale: 10\n/AI11Text :\n/AI11Text :\n%%EndProlog")
    objs, r, _p = read(tmp_path, ai_file(packed(big)), name="x.ai")
    right(objs, 10.0)
    assert "Text was left out" in r.summary()


def test_a_real_page_goes_before_the_own_part(tmp_path, no_gs):  # noqa: F811
    objs, r, _p = read(tmp_path, ai_file(DRAWING, page=b"0 0 72 72 re f"), name="x.ai")
    assert len(objs) == 1 and "Illustrator)" not in r.via


def test_the_last_save_of_an_object_counts_also_in_an_object_stream(tmp_path, no_gs):  # noqa: F811
    first = make_pdf(b"0 0 72 72 re f", page_extra=b"/Rotate 0")
    new = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] /Contents 9 0 R >>"
    inner = b"3 0 " + new

    def saved(n, body):
        z = zlib.compress(body)
        return b"%d 0 obj\n<< /Type /ObjStm /N 1 /First 4 /Length %d /Filter /FlateDecode >>\nstream\n" % (n, len(z)) + z \
            + b"\nendstream\nendobj\n"
    drawn = b"9 0 obj\n<< /Length 14 >>\nstream\n0 0 36 36 re f\nendstream\nendobj\n"
    objs, _r, _p = read(tmp_path, first + drawn + saved(8, inner))
    assert bboxes(objs)[0] == pytest.approx((0, 0, 36 * PT, 36 * PT), abs=2e-3)
    again = b"10 0 obj\n<< /Length 14 >>\nstream\n0 0 18 18 re f\nendstream\nendobj\n"
    objs, _r, _p = read(tmp_path, first + drawn + again + saved(8, inner) + saved(11, inner.replace(b"9 0 R", b"10 0 R")))
    assert bboxes(objs)[0] == pytest.approx((0, 0, 18 * PT, 18 * PT), abs=2e-3)


def test_only_the_page_wanted_goes_through_ghostscript(tmp_path, monkeypatch):
    asked = []

    def gs(_gs, _src, out, eps, _timeout, _cancel, page=None):
        asked.append(page)
        out.write_bytes(make_pdf(b"0 0 72 72 re f"))
    monkeypatch.setattr(pdf, "find_ghostscript", lambda: "gs")
    monkeypatch.setattr(pdf, "_ghostscript_pdf", gs)
    two = make_pdf(b"BT (a) Tj ET 0 0 9 9 re f", [b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 99 99] /Contents 4 0 R >>"])
    objs, r, _p = read(tmp_path, two.replace(b"/Kids [3 0 R] /Count 1", b"/Kids [3 0 R 5 0 R] /Count 2"), page=2)
    assert asked == [2] and bboxes(objs)[0] == pytest.approx((0, 0, 25.4, 25.4), abs=2e-3)
    assert "The file has 2 pages: page 2 was read." in r.summary()


def _filtered(rows, bpp, rnd):
    """PNG rows, each with a filter of its own (the plain definition of the standard)."""
    out, prev = bytearray(), bytes(len(rows[0]))
    for row in rows:
        ft = rnd.randrange(5)
        out.append(ft)
        for j, v in enumerate(row):
            a, b, c = (row[j - bpp] if j >= bpp else 0), prev[j], (prev[j - bpp] if j >= bpp else 0)
            p = a + b - c
            paeth = min((abs(p - a), 0, a), (abs(p - b), 1, b), (abs(p - c), 2, c))[2]
            out.append((v - (0, a, b, (a + b) // 2, paeth)[ft]) & 0xFF)
        prev = row
    return bytes(out)


@pytest.mark.parametrize("cols,colors,depth", [(7, 1, 8), (9, 3, 8), (5, 4, 8), (13, 1, 1), (11, 3, 4), (6, 3, 16)])
def test_the_rows_of_a_picture_are_unpacked_as_the_standard_says(cols, colors, depth):
    rnd = random.Random(cols)
    n = (cols * colors * depth + 7) // 8
    rows = [bytes(rnd.randrange(256) for _ in range(n)) for _ in range(30)]
    parms = {"Predictor": 15, "Columns": cols, "Colors": colors, "BitsPerComponent": depth}
    data = _filtered(rows, max(1, colors * depth // 8), rnd)
    assert pdf._predict(data, parms) == b"".join(rows)
    assert pdf._predict(data[:-1], parms) == b"".join(rows)[:-1]         # (cut short)
    assert pdf._predict(b"", parms) == b""


def test_the_steps_of_a_tiff_row_are_added_up():
    assert pdf._predict(bytes([1, 2, 3, 1, 1, 1, 250, 0, 0, 10, 5, 5]), {"Predictor": 2, "Columns": 2, "Colors": 3}) == \
        bytes([1, 2, 3, 2, 3, 4, 250, 0, 0, 4, 5, 5])


def test_a_protected_file_goes_through_ghostscript_one_page_at_a_time(tmp_path, monkeypatch):
    asked = []

    def gs(_gs, _src, out, eps, _timeout, _cancel, page=None):
        asked.append(page)
        out.write_bytes(make_pdf(b"0 0 72 72 re f"))
    monkeypatch.setattr(pdf, "find_ghostscript", lambda: "gs")
    monkeypatch.setattr(pdf, "_ghostscript_pdf", gs)
    two = make_pdf(b"0 0 9 9 re f", [b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 99 99] /Contents 4 0 R >>", b"<< /V 1 >>"])
    two = two.replace(b"/Kids [3 0 R] /Count 1", b"/Kids [3 0 R 5 0 R] /Count 2").replace(b"/Root 1 0 R", b"/Root 1 0 R /Encrypt 6 0 R")
    objs, r, _p = read(tmp_path, two, page=2)
    assert asked == [2] and len(objs) == 1 and "The file has 2 pages: page 2 was read." in r.summary()
