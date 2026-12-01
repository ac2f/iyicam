"""Vectors copied in ArtCAM, read from the clipboard (formats.artclip): its own vectors (ArtVector) and Delcam's DGK."""
import struct

import pytest

from iyicam.formats import artclip

SQUARE = [(10.0, 10.0), (110.0, 10.0), (110.0, 60.0), (10.0, 60.0), (10.0, 10.0)]
LINE = [(200.0, 20.0), (250.5, 75.25), (300.0, 20.0)]


def _vector(pts, kind=2) -> bytes:
    n = len(pts) - 1
    head = (b"\x01\xff\xff\xff\xff\x01\x00\x00\x00\x00\x01\x00\x00\x00\x00\x01\x00\x00\x00\x04"
            + struct.pack("<i", n) + b"\x00" * 4 + struct.pack("<i", n) + b"\x00" * 4)
    body = b"\x06" + struct.pack("<2d", *pts[0])
    for p in pts[1:]:
        body += bytes([kind]) + struct.pack("<2d", *p) + b"\x00" * 4
    return head + b"\x00" * max(0, n - 6) + body + b"\x00" * 12


def artvector(*vecs) -> bytes:
    """An ArtVector clipboard as ArtCAM 2018 writes it (what iyiCAM reads of it)."""
    out = b"#\x00\xff\xff\x00\x00\x0b\x00CVecContour\x08\xff\xff\xff\x00" + b"\x00" * 64
    for k, v in enumerate(vecs):
        out += (b"\x01\x80\x08\xff\xff\xff\x00" + b"\x00" * 60 if k else b"") + _vector(*v if isinstance(v, tuple) else (v,))
    return out


def dgk(*curves) -> bytes:
    out = b"Name:           DGK Writer\nVersion:        v1\n\x1a\x1a\x1a\x1al\n\x00DGK Writer\x02\x00v1\x00"
    for k, (layer, pts) in enumerate(curves):
        out += f"/wireframe/Curve/artcam{k}".encode() + b"\x05\x00" + f"levelname:/levelname/{layer}".encode() + b"\x00\x00"
        out += b"dgkCompCurve3" + b"\x00" * 4
        for a, b in zip(pts, pts[1:]):
            out += b"\x00" * 8 + b"\x02\x00\x00\x00\x08\x00\x00\x00" + struct.pack("<6d", a[0], a[1], 0.0, b[0], b[1], 0.0)
            out += b"\x00" * 4 + b"\x02\x00\x05\x80"
    return out


def test_the_vectors_of_artcam_are_read_where_they_were():
    vecs = artclip.read_artvector(artvector(SQUARE, LINE))
    assert vecs == [SQUARE, LINE]
    cs, layers, lost = artclip.contours_of(artvector(SQUARE, LINE), None)
    assert lost == 0 and [c.closed for c in cs] == [True, False] and layers == ["", ""]
    assert len(cs[0].segs) == 4 and cs[0].segs[0].a == (10.0, 10.0) and cs[1].segs[-1].b == (300.0, 20.0)


def test_the_dgk_gives_the_layers_and_what_artvector_does_not_know():
    clip_dgk = dgk(("Kesim", SQUARE), ("Kanal", LINE))
    assert [(l, ch) for l, ch in artclip.read_dgk(clip_dgk)] == [("Kesim", [SQUARE]), ("Kanal", [LINE])]
    # the second vector of ArtVector has a span of a kind not known here: it is taken from the DGK
    cs, layers, lost = artclip.contours_of(artvector(SQUARE, (LINE, 9)), clip_dgk)
    assert lost == 0 and len(cs) == 2 and layers == ["Kesim", "Kanal"] and cs[1].segs[0].b == (250.5, 75.25)
    # neither knows it: said, not made up
    cs, _l, lost = artclip.contours_of(artvector(SQUARE, (LINE, 9)), None)
    assert len(cs) == 1 and lost == 1
    with pytest.raises(artclip.ArtClipError):
        artclip.read_artvector(b"something else")


def test_ctrl_v_pastes_what_artcam_copied(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from gui_robot import rwin_gen
    from PySide6.QtCore import QMimeData
    gen = rwin_gen(tmp_path, monkeypatch)
    win, _robot = next(gen)
    try:
        c = win.ctrl
        kesim = c.project.add_layer("Kesim")
        md = QMimeData()                                  # (what Qt shows of ArtCAM's clipboard on Windows)
        md.setData('application/x-qt-windows-mime;value="ArtVector"', artvector(SQUARE, LINE))
        md.setData('application/x-qt-windows-mime;value="com.delcam.clipboard.dgk"', dgk(("Kesim", SQUARE), ("Kanal", LINE)))
        n = len(c.sheet.vectors)
        assert win.paste_artcam(md) == 2
        new = c.sheet.vectors[n:]
        assert [o.layer_id for o in new] == [kesim.id, c.layer_id]           # (its ArtCAM layer when there is one here)
        assert new[0].contours[0].closed and new[0].bbox().xmin == pytest.approx(10.0)
        assert sorted(c.selection) == sorted(o.id for o in new)
        c.undo()
        assert len(c.sheet.vectors) == n                                     # (one step)
    finally:
        gen.close()
