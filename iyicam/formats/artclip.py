"""Vectors copied in ArtCAM (2018 and the versions like it), read from the Windows clipboard.

ArtCAM puts the vectors it copies on the clipboard three ways: a picture (an enhanced metafile), its own vectors
(``ArtVector``) and Delcam's geometry (``com.delcam.clipboard.dgk``). The picture is only a picture; the other two hold the
vectors in millimetres, where they are on ArtCAM's model (the origin at its lower left corner, as on a sheet of iyiCAM).

``ArtVector`` is a run of MFC objects, one ``CVecContour`` for each vector: a header, a list of named values, the number of
spans of the vector, and then its nodes: a start (``06`` and the point, two doubles) and after it every span (a byte of its
kind, the point it goes to, four bytes): ``02`` a straight line. The vectors ArtCAM copied so far were all made of such
lines.

``com.delcam.clipboard.dgk`` (a "DGK Writer" file) holds the same vectors as ``/wireframe/Curve/artcamN`` curves with the
name of their ArtCAM layer, made of ``dgkPolyline3`` pieces (points of three doubles).

A vector of ``ArtVector`` with a span of a kind not known here is taken from the DGK instead (the same vector, in the same
place in the list); when neither can be read, that is said and nothing is made up.
"""
from __future__ import annotations

import math
import re
import struct

ARTVECTOR = "ArtVector"
DGK = "com.delcam.clipboard.dgk"
MAX_MM = 1_000_000.0                      # (a point farther than a kilometre is damage, not a drawing)

_HEAD = re.compile(rb"\x01\xff\xff\xff\xff\x01\x00\x00\x00\x00\x01\x00\x00\x00\x00\x01\x00\x00\x00.(....)\x00\x00\x00\x00"
                   rb"(....)\x00\x00\x00\x00", re.S)
_CURVE = re.compile(rb"/wireframe/Curve/[^\x00-\x1f]*")
_LEVEL = re.compile(rb"levelname:/levelname/([^\x00-\x1f]*)")
_PIECE = re.compile(rb"\x00{8}(.)\x00\x00\x00\x08\x00\x00\x00", re.S)


class ArtClipError(ValueError):
    pass


def _ok(p) -> bool:
    return all(math.isfinite(v) and abs(v) < MAX_MM for v in p)


def read_artvector(data: bytes) -> list[list[tuple[float, float]] | None]:
    """The points of every vector of an ``ArtVector`` clipboard, in order; None for a vector with a span of a kind not known
    here (or damaged). Raises :class:`ArtClipError` when it is not ArtCAM's vectors."""
    if b"CVecContour" not in data[:64]:
        raise ArtClipError("not vectors of ArtCAM")
    out: list[list[tuple[float, float]] | None] = []
    for m in _HEAD.finditer(data):
        spans = struct.unpack("<i", m.group(1))[0]
        if not 0 < spans < 50_000_000 or struct.unpack("<i", m.group(2))[0] != spans:
            continue
        i = m.end()
        while i < len(data) and data[i] == 0:
            i += 1
        if i + 17 > len(data) or data[i] != 6:
            out.append(None)
            continue
        pts = [struct.unpack_from("<2d", data, i + 1)]
        i += 17
        good = _ok(pts[0])
        for _ in range(spans):
            if i + 21 > len(data) or data[i] != 2:
                good = False
                break
            q = struct.unpack_from("<2d", data, i + 1)
            if not _ok(q):
                good = False
                break
            pts.append(q)
            i += 21
        out.append(pts if good else None)
    if not out:
        raise ArtClipError("no vector of ArtCAM could be found")
    return out


def read_dgk(data: bytes) -> list[tuple[str, list[list[tuple[float, float]]] | None]]:
    """Every curve of a DGK clipboard, in order: ``(its ArtCAM layer, its points as chains)``; the chains are None when the
    curve has pieces of a kind not known here."""
    if not data.startswith(b"Name:") and b"DGK Writer" not in data[:400]:
        raise ArtClipError("not a DGK of Delcam")
    starts = [m.start() for m in _CURVE.finditer(data)]
    out = []
    for k, a in enumerate(starts):
        b = starts[k + 1] if k + 1 < len(starts) else len(data)
        part = data[a:b]
        lm = _LEVEL.search(part)
        layer = lm.group(1).decode("utf-8", "replace").strip() if lm else ""
        kinds = set(re.findall(rb"dgk[A-Za-z0-9]+", part)) - {b"dgkCurve3dgkPrfMap", b"dgkCurve3", b"dgkPrfMap",
                                                              b"dgkCompCurve3", b"dgkPolyline3"}
        chains: list[list[tuple[float, float]]] = []
        good = not kinds
        for m in _PIECE.finditer(part):
            n = m.group(1)[0]
            j = m.end()
            if not 2 <= n <= 1_000_000 or j + 24 * n > len(part):
                continue
            pts = [struct.unpack_from("<2d", part, j + 24 * t) for t in range(n)]
            if not all(_ok(p) for p in pts):
                good = False
                break
            if chains and math.dist(chains[-1][-1], pts[0]) < 1e-9:
                chains[-1].extend(pts[1:])
            else:
                chains.append(pts)
        out.append((layer, chains if good and chains else None))
    return out


def contours_of(art: bytes | None, dgk: bytes | None):
    """``(contours, layer names, lost)``: the vectors on the clipboard (as iyiCAM contours, one per vector), the ArtCAM
    layer of each ("" when not known) and how many could not be read."""
    from ..core.geom import Contour
    vecs: list[list[tuple[float, float]] | None] = []
    if art:
        try:
            vecs = read_artvector(art)
        except ArtClipError:
            vecs = []
    curves = []
    if dgk:
        try:
            curves = read_dgk(dgk)
        except ArtClipError:
            curves = []
    if not vecs:
        vecs = [None] * len(curves)
    out, layers, lost = [], [], 0
    for k, pts in enumerate(vecs):
        layer = curves[k][0] if k < len(curves) and len(curves) == len(vecs) else ""
        chains = [pts] if pts is not None else None
        if chains is None and k < len(curves) and len(curves) == len(vecs):
            chains = curves[k][1]
        if not chains:
            lost += 1
            continue
        for ch in chains:
            pts2 = [p for i, p in enumerate(ch) if i == 0 or math.dist(p, ch[i - 1]) > 1e-9]
            if len(pts2) < 2:
                continue
            closed = len(pts2) > 2 and math.dist(pts2[0], pts2[-1]) < 1e-6
            out.append(Contour.polyline([(float(x), float(y)) for x, y in pts2], closed))
            layers.append(layer)
    return out, layers, lost
