"""PDF, Adobe Illustrator (.ai) and EPS import and export.

The outlines of a PDF page are read by a small PDF reader of our own (no library is needed): the objects of the
file, its compressed streams and object streams, the page's drawing operators, forms within forms, and the layers
(optional content) Illustrator and CorelDRAW write. An Illustrator file saved with "Create PDF Compatible File"
(the default) is a PDF and is read the same way.

PostScript (EPS, and Illustrator files of version 8 and older) is a programming language: it is run by Ghostscript,
when it is installed, which writes it as a PDF. Ghostscript also turns the letters of a PDF into outlines (a
text in a PDF is letters of a font, not outlines). Without Ghostscript an EPS that Illustrator wrote is still read:
its drawing is in Illustrator's own plain words, which are read here.
"""
from __future__ import annotations

import dataclasses
import glob
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from ..core.document import Project, Sheet, VectorObject
from ..core.geom import Arc, Bezier, Contour, Line, Segment, contours_bbox, dist
from ..core.colour import NONE, Gradient, cmyk_hex, gradient, hex_of, rgb_of
from ..core.picture import Picture, file_size, frame, rgba, whole_frame
from ..core.vectorops import sticks_out
from .report import ImportReport

PT = 25.4 / 72.0                         # millimetres in a PostScript point
GS_TIMEOUT = 180.0
GS_HINT = ("Install Ghostscript (free, ghostscript.com) to read it; iyiCAM finds it by itself "
           "(or set IYICAM_GHOSTSCRIPT to its gswin64c.exe).")


class PdfError(ValueError):
    """A PDF / AI / EPS file that could not be read, with a stable ``code`` and the words for the person."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------------------------------------------
# the PDF syntax
# ---------------------------------------------------------------------------------------------------------------

class Name(str):
    """A /Name (a plain string is a PDF string, as bytes)."""


class Ref(tuple):
    """An indirect reference ``n g R``."""
    __slots__ = ()

    def __new__(cls, num: int, gen: int):
        return super().__new__(cls, (num, gen))


_WS = b"\x00\t\n\x0c\r "
_TOKEN = re.compile(rb"""
    (?P<ws>[\x00\t\n\x0c\r ]+|%[^\r\n]*)
  | (?P<num>[+-]?(?:\d+\.?\d*|\.\d+))(?=[\x00\t\n\x0c\r ()<>\[\]{}/%]|$)
  | (?P<name>/[^\x00\t\n\x0c\r ()<>\[\]{}/%]*)
  | (?P<dopen><<) | (?P<dclose>>>)
  | (?P<hex><[0-9A-Fa-f\x00\t\n\x0c\r ]*>)
  | (?P<lp>\()
  | (?P<aopen>\[) | (?P<aclose>\])
  | (?P<bopen>\{) | (?P<bclose>\})
  | (?P<kw>[^\x00\t\n\x0c\r ()<>\[\]{}/%]+)
  | (?P<bad>.)
""", re.X | re.S)
_ESC = {ord("n"): b"\n", ord("r"): b"\r", ord("t"): b"\t", ord("b"): b"\b", ord("f"): b"\f"}


def _name(raw: bytes) -> Name:
    if b"#" in raw:
        raw = re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m.group(1), 16)]), raw)
    return Name(raw.decode("latin-1"))


def _literal(data: bytes, pos: int) -> tuple[bytes, int]:
    """The string that starts after the ``(`` at ``pos``; returns it and the position after its ``)``."""
    out = bytearray()
    depth, i, n = 1, pos, len(data)
    while i < n:
        ch = data[i]
        if ch == 0x5C:                              # backslash
            i += 1
            if i >= n:
                break
            e = data[i]
            if e in _ESC:
                out += _ESC[e]
            elif 0x30 <= e <= 0x37:
                j = i
                while j < n and j < i + 3 and 0x30 <= data[j] <= 0x37:
                    j += 1
                out.append(int(data[i:j], 8) & 0xFF)
                i = j
                continue
            elif e in (0x0D, 0x0A):
                if e == 0x0D and i + 1 < n and data[i + 1] == 0x0A:
                    i += 1
            else:
                out.append(e)
        elif ch == 0x28:
            depth += 1
            out.append(ch)
        elif ch == 0x29:
            depth -= 1
            if depth == 0:
                return bytes(out), i + 1
            out.append(ch)
        else:
            out.append(ch)
        i += 1
    return bytes(out), n


class Lexer:
    def __init__(self, data: bytes, pos: int = 0):
        self.data, self.pos = data, pos

    def next(self):
        """The next token as ``(kind, value)``; None at the end."""
        data = self.data
        while True:
            m = _TOKEN.match(data, self.pos)
            if m is None:
                return None
            self.pos = m.end()
            kind = m.lastgroup
            if kind == "ws":
                continue
            v = m.group(kind)
            if kind == "num":
                return "num", (float(v) if b"." in v else int(v))
            if kind == "name":
                return "name", _name(v[1:])
            if kind == "lp":
                s, self.pos = _literal(data, self.pos)
                return "str", s
            if kind == "hex":
                h = re.sub(rb"[^0-9A-Fa-f]", b"", v)
                if len(h) % 2:
                    h += b"0"
                return "str", bytes.fromhex(h.decode())
            return kind, v

    def value(self, refs: bool = True, first=None):
        """One whole value (an array or a dictionary with all that is in it); ``n g R`` is a :class:`Ref`."""
        tok = first or self.next()
        if tok is None:
            return None
        kind, v = tok
        if kind == "num":
            if refs and isinstance(v, int):
                save = self.pos
                t2 = self.next()
                if t2 and t2[0] == "num" and isinstance(t2[1], int):
                    t3 = self.next()
                    if t3 == ("kw", b"R"):
                        return Ref(v, t2[1])
                self.pos = save
            return v
        if kind == "aopen":
            out = []
            while True:
                t = self.next()
                if t is None or t[0] == "aclose":
                    return out
                out.append(self.value(refs, t))
        if kind == "dopen":
            d: dict = {}
            while True:
                t = self.next()
                if t is None or t[0] == "dclose":
                    return d
                if t[0] != "name":
                    continue
                d[t[1]] = self.value(refs)
        if kind == "kw":
            if v == b"true":
                return True
            if v == b"false":
                return False
            if v == b"null":
                return None
            return Op(v)
        return v


class Op(bytes):
    """A keyword (an operator of a drawing)."""


class Stream:
    def __init__(self, doc: "Document", info: dict, start: int, end: int | None):
        self.doc, self.info, self.start, self.end = doc, info, start, end
        self._data: bytes | None = None
        self.raw_bytes: bytes | None = None        # (a picture written into the drawing itself)

    @property
    def raw(self) -> bytes:
        if self.raw_bytes is not None:
            return self.raw_bytes
        data = self.doc.data
        if self.end is None:
            n = self.doc.get(self.info.get("Length"))
            if isinstance(n, int) and 0 <= n and data[self.start + n:self.start + n + 20].lstrip().startswith(b"endstream"):
                self.end = self.start + n
            else:
                e = data.find(b"endstream", self.start)
                e = len(data) if e < 0 else e
                if data[e - 2:e] == b"\r\n":
                    e -= 2
                elif data[e - 1:e] in (b"\n", b"\r"):
                    e -= 1
                self.end = e
        return data[self.start:self.end]

    def decoded(self) -> bytes:
        if self._data is None:
            self._data = decode(self.raw, self.doc.get(self.info.get("Filter")),
                                self.doc.get(self.info.get("DecodeParms")) or self.doc.get(self.info.get("DP")))
        return self._data


# -- filters ------------------------------------------------------------------------------------------------------

class UnsupportedFilter(Exception):
    pass


def _flate(data: bytes) -> bytes:
    d = zlib.decompressobj()
    try:
        return d.decompress(data) + d.flush()
    except zlib.error:
        # a stream cut short or with a broken end: what came out before is kept
        d = zlib.decompressobj()
        out = bytearray()
        for i in range(0, len(data), 1024):
            try:
                out += d.decompress(data[i:i + 1024])
            except zlib.error:
                break
        if not out:
            try:
                return zlib.decompress(data, -15)
            except zlib.error as exc:
                raise UnsupportedFilter(f"a compressed stream is damaged ({exc})") from None
        return bytes(out)


def _predict(data: bytes, parms: dict) -> bytes:
    pred = parms.get("Predictor", 1) if isinstance(parms, dict) else 1
    if pred < 2 or not data:
        return data
    import numpy as np
    colors, depth = parms.get("Colors", 1), parms.get("BitsPerComponent", 8)
    cols = (parms.get("Columns", 1) * colors * depth + 7) // 8
    bpp = max(1, colors * depth // 8)
    if pred < 10:                                    # (TIFF: each value is the step from the one at its left)
        if depth != 8:
            return data
        whole = len(data) // cols
        px = np.frombuffer(data, np.uint8, whole * cols).reshape(whole, -1, colors)
        return np.cumsum(px, axis=1, dtype=np.uint8).tobytes() + data[whole * cols:]
    out, prev = [], np.zeros(cols, np.uint8)
    for i in range(0, len(data), cols + 1):
        ft, row = data[i], np.frombuffer(data, np.uint8, min(cols, len(data) - i - 1), i + 1)
        short = len(row)
        if short < cols:                             # (a stream cut short)
            row = np.concatenate([row, np.zeros(cols - short, np.uint8)])
        if ft == 1:
            if cols % bpp:
                row = np.concatenate([row, np.zeros(bpp - cols % bpp, np.uint8)])
            row = np.cumsum(row.reshape(-1, bpp), axis=0, dtype=np.uint8).ravel()[:cols]
        elif ft == 2:
            row = row + prev
        elif ft in (3, 4):                           # (each value needs the one before it)
            r, up = row.tolist(), prev.tolist()
            if ft == 3:
                for j in range(cols):
                    r[j] = (r[j] + ((r[j - bpp] if j >= bpp else 0) + up[j]) // 2) & 0xFF
            else:
                for j in range(min(bpp, cols)):
                    r[j] = (r[j] + up[j]) & 0xFF
                for j in range(bpp, cols):
                    left, u, ul = r[j - bpp], up[j], up[j - bpp]
                    pa, pb, pc = abs(u - ul), abs(left - ul), abs(left + u - ul - ul)
                    r[j] = (r[j] + (left if pa <= pb and pa <= pc else u if pb <= pc else ul)) & 0xFF
            row = np.array(r, np.uint8)
        out.append(row[:short].tobytes())
        prev = row
    return b"".join(out)


def _lzw(data: bytes, early: int = 1) -> bytes:
    out = bytearray()
    table = [bytes([i]) for i in range(256)] + [b"", b""]
    bits, buf, nbits, prev = 9, 0, 0, None
    for byte in data:
        buf = (buf << 8) | byte
        nbits += 8
        while nbits >= bits:
            nbits -= bits
            code = (buf >> nbits) & ((1 << bits) - 1)
            buf &= (1 << nbits) - 1
            if code == 256:
                table, bits, prev = table[:258], 9, None
                continue
            if code == 257:
                return bytes(out)
            if prev is None:
                entry = table[code]
            elif code < len(table):
                entry = table[code]
                table.append(prev + entry[:1])
            else:
                entry = prev + prev[:1]
                table.append(entry)
            out += entry
            prev = entry
            if len(table) + early >= (1 << bits) and bits < 12:
                bits += 1
    return bytes(out)


def _a85(data: bytes) -> bytes:
    data = re.sub(rb"\s", b"", data)
    if data.startswith(b"<~"):
        data = data[2:]
    end = data.find(b"~>")
    if end >= 0:
        data = data[:end]
    out, group = bytearray(), []
    for ch in data:
        if ch == ord("z") and not group:
            out += b"\0\0\0\0"
            continue
        group.append(ch - 33)
        if len(group) == 5:
            n = 0
            for g in group:
                n = n * 85 + g
            out += (n & 0xFFFFFFFF).to_bytes(4, "big")
            group = []
    if group:
        k = len(group)
        group += [84] * (5 - k)
        n = 0
        for g in group:
            n = n * 85 + g
        out += (n & 0xFFFFFFFF).to_bytes(4, "big")[:k - 1]
    return bytes(out)


def _rle(data: bytes) -> bytes:
    out, i = bytearray(), 0
    while i < len(data):
        n = data[i]
        if n == 128:
            break
        if n < 128:
            out += data[i + 1:i + 2 + n]
            i += n + 2
        else:
            out += data[i + 1:i + 2] * (257 - n)
            i += 2
    return bytes(out)


def decode(data: bytes, filters, parms) -> bytes:
    if filters is None:
        return data
    if not isinstance(filters, list):
        filters, parms = [filters], [parms]
    if not isinstance(parms, list):
        parms = [parms] * len(filters)
    for f, p in zip(filters, parms + [None] * len(filters)):
        p = p if isinstance(p, dict) else {}
        if f in ("FlateDecode", "Fl"):
            data = _predict(_flate(data), p)
        elif f in ("LZWDecode", "LZW"):
            data = _predict(_lzw(data, p.get("EarlyChange", 1)), p)
        elif f in ("ASCII85Decode", "A85"):
            data = _a85(data)
        elif f in ("ASCIIHexDecode", "AHx"):
            h = re.sub(rb"[^0-9A-Fa-f]", b"", data.split(b">")[0])
            data = bytes.fromhex((h + b"0" * (len(h) % 2)).decode())
        elif f in ("RunLengthDecode", "RL"):
            data = _rle(data)
        else:
            raise UnsupportedFilter(f"streams packed as {f} are not read")
    return data


# -- the objects of a file ----------------------------------------------------------------------------------------

_OBJ = re.compile(rb"(?<![0-9])(\d+)[\x00\t\n\x0c\r ]+(\d+)[\x00\t\n\x0c\r ]+obj(?![^\x00\t\n\x0c\r ()<>\[\]{}/%])")


class Document:
    """The objects of a PDF file, found by looking through the file (a damaged cross-reference table, or
    incremental saves, do not matter: the last definition of an object wins)."""

    def __init__(self, data: bytes):
        self.data = data
        self.objects: dict[int, object] = {}
        self._where: dict[int, int] = {}         # (where in the file each one was found)
        self._scan()
        self._object_streams()
        self.trailer = self._trailer()

    def _scan(self) -> None:
        data, pos = self.data, 0
        while True:
            m = _OBJ.search(data, pos)
            if m is None:
                break
            num = int(m.group(1))
            self._where[num] = m.start()
            lx = Lexer(data, m.end())
            try:
                val = lx.value()
            except (ValueError, RecursionError):
                pos = m.end()
                continue
            t = lx.next()
            if t == ("kw", b"stream") and isinstance(val, dict):
                start = lx.pos
                if data[start:start + 2] == b"\r\n":
                    start += 2
                elif data[start:start + 1] in (b"\n", b"\r"):
                    start += 1
                n = val.get("Length")
                end = None
                if isinstance(n, int) and data[start + n:start + n + 20].lstrip().startswith(b"endstream"):
                    end = start + n
                s = Stream(self, val, start, end)
                self.objects[num] = s
                if end is None:
                    e = data.find(b"endstream", start)
                    pos = (e + 9) if e >= 0 else len(data)
                else:
                    pos = end + 9
            else:
                self.objects[num] = val
                pos = lx.pos if lx.pos > m.end() else m.end()

    def _object_streams(self) -> None:
        for num, s in list(self.objects.items()):
            if not (isinstance(s, Stream) and s.info.get("Type") == "ObjStm"):
                continue
            try:
                data = s.decoded()
            except UnsupportedFilter:
                continue
            n, first = s.info.get("N", 0), s.info.get("First", 0)
            lx = Lexer(data)
            pairs = []
            for _ in range(int(n)):
                a, b = lx.next(), lx.next()
                if not a or not b:
                    break
                pairs.append((a[1], b[1]))
            at = self._where.get(num, 0)
            for onum, off in pairs:
                if self._where.get(onum, -1) > at:       # (saved again further on: that one counts)
                    continue
                try:
                    self.objects[onum] = Lexer(data, first + off).value()
                    self._where[onum] = at
                except (ValueError, RecursionError, TypeError):
                    continue

    def _trailer(self) -> dict:
        tr: dict = {}
        for m in re.finditer(rb"trailer[\x00\t\n\x0c\r ]*<<", self.data):
            try:
                d = Lexer(self.data, m.end() - 2).value()
            except (ValueError, RecursionError):
                continue
            if isinstance(d, dict):
                tr.update(d)
        for s in self.objects.values():                # a cross-reference stream is the trailer of newer files
            if isinstance(s, Stream) and s.info.get("Type") == "XRef":
                tr.update({k: v for k, v in s.info.items() if k in ("Root", "Encrypt", "Info")})
        return tr

    def get(self, v, depth: int = 0):
        while isinstance(v, Ref) and depth < 32:
            v = self.objects.get(v[0])
            depth += 1
        return v

    def info(self, v) -> dict:
        v = self.get(v)
        if isinstance(v, Stream):
            return v.info
        return v if isinstance(v, dict) else {}

    def pages(self) -> list[dict]:
        root = self.info(self.trailer.get("Root"))
        if not root:
            root = next((o for o in self.objects.values() if isinstance(o, dict) and o.get("Type") == "Catalog"), {})
        out: list[dict] = []
        seen: set[int] = set()

        def walk(node, inherited: dict):
            node_d = self.info(node)
            if not node_d or id(node_d) in seen or len(out) > 10000:
                return
            seen.add(id(node_d))
            here = dict(inherited)
            for k in ("Resources", "MediaBox", "CropBox", "Rotate"):
                if k in node_d:
                    here[k] = node_d[k]
            kids = self.get(node_d.get("Kids"))
            if node_d.get("Type") == "Pages" or isinstance(kids, list):
                for k in kids or []:
                    walk(k, here)
            else:
                page = dict(node_d)
                page.update({k: v for k, v in here.items() if k not in node_d})
                out.append(page)
        walk(root.get("Pages"), {})
        if not out:                                      # no page tree that can be followed: the pages in the file
            out = [o for o in self.objects.values() if isinstance(o, dict) and o.get("Type") == "Page"]
        return out


# ---------------------------------------------------------------------------------------------------------------
# drawing a page
# ---------------------------------------------------------------------------------------------------------------

def _mul(m1, m2):
    """``m1`` then ``m2``."""
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (a1 * a2 + b1 * c2, a1 * b2 + b1 * d2, c1 * a2 + d1 * c2, c1 * b2 + d1 * d2,
            e1 * a2 + f1 * c2 + e2, e1 * b2 + f1 * d2 + f2)


def _num_list(v, n: int):
    if isinstance(v, list) and len(v) >= n and all(isinstance(x, (int, float)) for x in v[:n]):
        return [float(x) for x in v[:n]]
    return None


class Drawn(NamedTuple):
    """Something painted on a page."""
    contours: list
    layer: str | None = None
    fill: str | None = None                      # core.colour
    stroke: str | None = None                    # "#rrggbb", "none": only filled
    width: float = 0.0                           # mm
    picture: Picture | None = None


class _Ink:
    """The colours, the line and the clipping at one moment of the drawing (``q`` and ``Q`` put them by and take them back)."""
    __slots__ = ("fill_space", "line_space", "fill", "line", "pattern", "width", "fill_alpha", "line_alpha", "clips")

    def __init__(self):
        from . import pdf_look
        self.fill_space = self.line_space = pdf_look.GREY
        self.fill = self.line = "#000000"
        self.pattern = None                      # what fills in place of a colour: the object of a pattern
        self.width = 1.0
        self.fill_alpha = self.line_alpha = 1.0
        self.clips = ()                          # the outlines everything is cut to (lists of contours), the last the innermost

    def copy(self) -> "_Ink":
        o = _Ink.__new__(_Ink)
        for k in self.__slots__:
            setattr(o, k, getattr(self, k))
        return o


def _is_box(c: Contour) -> bool:
    bb = c.bbox()
    return len(c.segs) == 4 and all(isinstance(s, Line) and (abs(s.a[0] - s.b[0]) < 1e-4 or abs(s.a[1] - s.b[1]) < 1e-4)
                                    for s in c.segs) and bb.xmax > bb.xmin


def _through(contours: list[Contour], clips) -> list[Contour]:
    """A plain box painted through a clipping outline is that outline in this colour (so transparency and fountain fills are
    often written): the outline is what is drawn, and what there is to cut."""
    if len(contours) != 1 or not _is_box(contours[0]):
        return contours
    bb = contours[0].bbox()
    for clip in reversed(clips):
        if not clip or len(clip) == 1 and _is_box(clip[0]):
            continue
        k = contours_bbox(clip)
        tol = 0.02 * max(k.width, k.height, 1e-6)
        if bb.xmin <= k.xmin + tol and bb.ymin <= k.ymin + tol and bb.xmax >= k.xmax - tol and bb.ymax >= k.ymax - tol:
            return [c.copy() for c in clip]
        if bb.xmin < k.xmax and k.xmin < bb.xmax and bb.ymin < k.ymax and k.ymin < bb.ymax:
            from ..core.vectorops import boolean
            return boolean(contours, clip, "intersection") or contours
        break
    return contours


def _pale(colour: str, alpha: float) -> str:
    """A colour that lets the paper show through."""
    if alpha >= 0.999:
        return colour
    return hex_of(*(255 - (255 - v) * alpha for v in rgb_of(colour)))


class Painter:
    """Runs the drawing operators of a page and keeps what is painted: outlines with their colours, and pictures."""

    MAX_DEPTH = 24

    def __init__(self, doc: Document, report: ImportReport):
        self.doc, self.report = doc, report
        self.shapes: list[Drawn] = []
        self.texts = 0
        self.images = 0                          # pictures that could not be read
        self.foreign = 0                         # those of them that Ghostscript could unpack
        self.whole = 0                           # shapes cut to an outline in the drawing that are kept whole
        self.rough = 0                           # fills shown only nearly (patterns, meshes)
        self._made: dict = {}                    # pictures read already
        self.failed: set[str] = set()

    def run(self, content: bytes, resources: dict, ctm, depth: int = 0, ink: _Ink | None = None) -> None:
        from . import pdf_look as look
        doc = self.doc
        ink = ink.copy() if ink is not None else _Ink()
        base = ctm                           # (what the patterns are placed by)
        clip_next = False
        resources = doc.info(resources)
        lx = Lexer(content)
        ops: list = []
        stack: list = []
        path: list[list] = []                # subpaths: [[(x, y)], segments..., closed]
        sub: list | None = None
        cur = start = (0.0, 0.0)
        layers: list[str | None] = []        # the marked content met so far (a layer name, or None)
        in_text = False
        shown = False

        def T(x, y):
            a, b, c, d, e, f = ctm
            return (a * x + c * y + e, b * x + d * y + f)

        def new_sub(p):
            nonlocal sub
            sub = [p, [], False]
            path.append(sub)

        def seg(s):
            if sub is None:
                new_sub(s.a)
            sub[1].append(s)

        def outlines(fill: bool, close: bool) -> list[Contour]:
            contours = []
            for st, segs, closed in path:
                segs = [s for s in segs if s is not None]
                if not segs:
                    continue
                closed = closed or close or fill or dist(segs[-1].b, st) < 1e-6
                if closed:
                    if dist(segs[-1].b, segs[0].a) > 1e-6:
                        segs.append(Line(segs[-1].b, segs[0].a))
                    else:
                        segs[-1] = segs[-1].with_ends(segs[-1].a, segs[0].a)
                if len(segs) == 1 and closed and isinstance(segs[0], Line):
                    continue
                contours.append(Contour(segs, closed))
            return contours

        def layer():
            return next((n for n in reversed(layers) if n), None)

        def end_path():
            nonlocal path, sub, clip_next
            if clip_next:
                ink.clips += (outlines(True, True),)
                clip_next = False
            path, sub = [], None

        def paint(fill: bool, close: bool, line: bool = False):
            contours = outlines(fill, close)
            if ink.fill_alpha < 0.004 and fill or ink.line_alpha < 0.004 and (line or not fill):
                # painted, but with nothing: a line round it may still be seen
                if not line or ink.line_alpha < 0.004:
                    contours = []
            if fill and not line and contours and ink.clips:
                contours = _through(contours, ink.clips)
            if contours and any(c and not (len(c) == 1 and _is_box(c[0])) and sticks_out(contours, c) for c in ink.clips):
                self.whole += 1                      # (cut to a plain box, mostly the page, is not said)
            if contours:
                colour, known = None, True
                if fill:
                    colour = _pale(ink.fill, ink.fill_alpha)
                    if ink.pattern is not None:
                        colour, known = self._pattern(ink.pattern, resources, base, contours)
                    if not known:
                        self.rough += 1
                a, b, c, d = ctm[:4]
                self.shapes.append(Drawn(contours, layer(), colour,
                                         _pale(ink.line, ink.line_alpha) if line or not fill else NONE,
                                         ink.width * math.sqrt(abs(a * d - b * c)) if line or not fill else 0.0))
            end_path()

        def set_colour(line: bool, sp, values):
            if line:
                ink.line_space, ink.line = sp, sp.hex(values) if sp.rgb else ink.line
            else:
                ink.fill_space, ink.pattern = sp, None
                if sp.rgb:
                    ink.fill = sp.hex(values)

        while True:
            tok = lx.next()
            if tok is None:
                break
            kind, v = tok
            if kind in ("aopen", "dopen"):
                ops.append(lx.value(False, tok))
                continue
            if kind != "kw":
                ops.append(v)
                continue
            op = v
            try:
                if op in (b"m", b"l", b"c", b"v", b"y", b"re") and not all(isinstance(x, (int, float)) for x in ops):
                    raise ValueError
                if op == b"m":
                    cur = start = T(ops[-2], ops[-1])
                    new_sub(cur)
                elif op == b"l":
                    p = T(ops[-2], ops[-1])
                    if dist(cur, p) > 1e-9:
                        seg(Line(cur, p))
                    elif sub is None:
                        new_sub(cur)
                    cur = p
                elif op == b"c":
                    x1, y1, x2, y2, x3, y3 = ops[-6:]
                    p = T(x3, y3)
                    seg(Bezier(cur, T(x1, y1), T(x2, y2), p))
                    cur = p
                elif op == b"v":
                    x2, y2, x3, y3 = ops[-4:]
                    p = T(x3, y3)
                    seg(Bezier(cur, cur, T(x2, y2), p))
                    cur = p
                elif op == b"y":
                    x1, y1, x3, y3 = ops[-4:]
                    p = T(x3, y3)
                    seg(Bezier(cur, T(x1, y1), p, p))
                    cur = p
                elif op == b"h":
                    if sub is not None:
                        sub[2] = True
                        cur = start
                        sub = None
                elif op == b"re":
                    x, y, w, h = ops[-4:]
                    pts = [T(x, y), T(x + w, y), T(x + w, y + h), T(x, y + h)]
                    new_sub(pts[0])
                    for a, b in zip(pts, pts[1:] + pts[:1]):
                        if dist(a, b) > 1e-9:
                            sub[1].append(Line(a, b))
                    sub[2] = True
                    cur = start = pts[0]
                    sub = None
                elif op in (b"f", b"F", b"f*"):
                    paint(True, True)
                elif op in (b"S",):
                    paint(False, False)
                elif op in (b"s",):
                    paint(False, True)
                elif op in (b"B", b"B*", b"b", b"b*"):
                    paint(True, True, True)
                elif op == b"n":
                    end_path()                           # a clipping path, or nothing: it is not drawn
                elif op in (b"W", b"W*"):
                    clip_next = True
                elif op == b"q":
                    stack.append((ctm, ink.copy()))
                elif op == b"Q":
                    if stack:
                        ctm, ink = stack.pop()
                elif op in (b"g", b"G"):
                    set_colour(op == b"G", look.GREY, ops[-1:])
                elif op in (b"rg", b"RG"):
                    set_colour(op == b"RG", look.RGB, ops[-3:])
                elif op in (b"k", b"K"):
                    set_colour(op == b"K", look.CMYK, ops[-4:])
                elif op in (b"cs", b"CS"):
                    sp = look.space(doc, ops[-1], resources)
                    set_colour(op == b"CS", sp, sp.first)
                elif op in (b"sc", b"scn", b"SC", b"SCN"):
                    sp = ink.line_space if op in (b"SC", b"SCN") else ink.fill_space
                    if ops and isinstance(ops[-1], Name):
                        if op == b"scn":
                            ink.pattern = doc.get(doc.info(resources.get("Pattern")).get(ops[-1]))
                    else:
                        set_colour(op in (b"SC", b"SCN"), sp, ops)
                elif op == b"w":
                    ink.width = max(0.0, float(ops[-1]))
                elif op == b"gs":
                    gs = doc.info(doc.info(resources.get("ExtGState")).get(ops[-1]))
                    for key, name in (("ca", "fill_alpha"), ("CA", "line_alpha"), ("LW", "width")):
                        v = doc.get(gs.get(key))
                        if isinstance(v, (int, float)):
                            setattr(ink, name, max(0.0, float(v)))
                elif op == b"sh":
                    self._shade(doc.info(resources.get("Shading")).get(ops[-1]), resources, ctm, ink, layer())
                elif op == b"cm":
                    m = _num_list(ops[-6:], 6)
                    if m:
                        ctm = _mul(tuple(m), ctm)
                elif op == b"BT":
                    in_text, shown = True, False
                elif op == b"ET":
                    if shown:
                        self.texts += 1
                    in_text = False
                elif op in (b"Tj", b"TJ", b"'", b'"'):
                    shown = True
                    if not in_text:
                        self.texts += 1
                elif op == b"Do" and ops and isinstance(ops[-1], Name):
                    self._xobject(ops[-1], resources, ctm, depth, ink, layer())
                elif op == b"BI":
                    pass
                elif op == b"ID":
                    data = lx.data
                    m2 = re.compile(rb"[\x00\t\n\x0c\r ]EI(?=[\x00\t\n\x0c\r ]|$)").search(data, lx.pos + 1)
                    begin = lx.pos + 1
                    lx.pos = m2.end() if m2 else len(data)
                    info = {k: v for k, v in zip(ops[::2], ops[1::2])}
                    st = Stream(doc, info, 0, 0)
                    st.raw_bytes = data[begin:m2.start() if m2 else len(data)]
                    self._image(st, None, resources, ctm, ink, layer())
                elif op in (b"BDC", b"BMC"):
                    name = None
                    if op == b"BDC" and len(ops) >= 2 and ops[-2] == "OC":
                        props = ops[-1]
                        if isinstance(props, Name):
                            props = doc.info(doc.info(resources.get("Properties")).get(props))
                        props = doc.info(props)
                        name = self._ocg_name(props)
                    layers.append(name)
                elif op == b"EMC":
                    if layers:
                        layers.pop()
            except (ValueError, IndexError, TypeError, ZeroDivisionError):
                self.failed.add(op.decode("latin-1", "replace"))
            ops = []

    def _ocg_name(self, props: dict) -> str | None:
        doc = self.doc
        if props.get("Type") == "OCMD":
            ocgs = doc.get(props.get("OCGs"))
            props = doc.info(ocgs[0] if isinstance(ocgs, list) and ocgs else ocgs)
        n = doc.get(props.get("Name"))
        if isinstance(n, bytes):
            if n.startswith(b"\xfe\xff"):
                return n[2:].decode("utf-16-be", "replace").strip() or None
            return n.decode("latin-1").strip() or None
        return None

    def _pattern(self, pat, resources: dict, base, contours) -> tuple[str | None, bool]:
        """The fill a pattern stands for: a gradient, or nothing for one of tiles."""
        from . import pdf_look as look
        info = pat.info if isinstance(pat, Stream) else self.doc.info(pat)
        if self.doc.get(info.get("PatternType")) != 2:
            return None, False
        m = _num_list(self.doc.get(info.get("Matrix")), 6)
        bb = contours_bbox(contours)
        try:
            return look.shading(self.doc, info.get("Shading"), resources, _mul(tuple(m), base) if m else base,
                                (bb.xmin, bb.ymin, bb.xmax, bb.ymax))
        except (ValueError, IndexError, TypeError, KeyError, ArithmeticError):
            return None, False

    def _shade(self, sh, resources: dict, ctm, ink: _Ink, layer) -> None:
        """``sh``: the clipping outline is filled with a gradient (how CorelDRAW and Illustrator write a fountain fill)."""
        from . import pdf_look as look
        if not ink.clips or not ink.clips[-1]:
            self.rough += 1
            return
        contours = [c.copy() for c in ink.clips[-1]]
        bb = contours_bbox(contours)
        fill, known = look.shading(self.doc, sh, resources, ctm, (bb.xmin, bb.ymin, bb.xmax, bb.ymax))
        if not known:
            self.rough += 1
        if fill:
            self.shapes.append(Drawn(contours, layer, fill, NONE))

    def _image(self, st: "Stream", key, resources: dict, ctm, ink: _Ink, layer) -> None:
        """A picture: its frame where the unit square of the drawing is, cut to the clipping outline."""
        from . import pdf_look as look
        key = (key, ink.fill, ink.fill_alpha) if key is not None else None
        if key in self._made and key is not None:
            pic = self._made[key]
        else:
            try:
                pic = look.picture(self.doc, st, resources, ink.fill, ink.fill_alpha)
            except look.Foreign:
                self.foreign += 1
                pic = None
            except (ValueError, IndexError, TypeError, KeyError, ArithmeticError, UnsupportedFilter):
                pic = None
            if key is not None:
                self._made[key] = pic
        if pic is None:
            self.images += 1
            return
        a, b, c, d, e, f = ctm
        if abs(a * d - b * c) < 1e-12:
            return
        p = [(e, f), (a + e, b + f), (a + c + e, b + d + f), (c + e, d + f)]
        cut = None
        x0, y0, x1, y1 = 0.0, 0.0, 1.0, 1.0            # (what shows of the unit square)
        det = a * d - b * c
        for clip in ink.clips:
            # in the unit square of the picture: a box cuts it straight, another outline is kept with it
            q = [((d * (x - e) - c * (y - f)) / det, (a * (y - f) - b * (x - e)) / det)
                 for k in clip for s in k.segs for x, y in (s.a, *((s.c1, s.c2) if isinstance(s, Bezier) else ()))]
            if not q:
                return                                  # (everything is cut away)
            u0, u1 = min(v[0] for v in q), max(v[0] for v in q)
            v0, v1 = min(v[1] for v in q), max(v[1] for v in q)
            box = len(clip) == 1 and all(min(abs(u - u0), abs(u - u1)) < 1e-3 and min(abs(v - v0), abs(v - v1)) < 1e-3
                                         for u, v in q)
            if not box:
                cut = clip
            x0, y0, x1, y1 = max(x0, u0), max(y0, v0), min(x1, u1), min(y1, v1)
            if x1 - x0 < 1e-6 or y1 - y0 < 1e-6:
                return
        crop = None
        if cut is None and (x0, y0, x1, y1) != (0.0, 0.0, 1.0, 1.0) and max(x0, y0, 1 - x1, 1 - y1) > 1e-3:
            crop = (x0, 1.0 - y1, x1, 1.0 - y0)
            p = [(a * u + c * v + e, b * u + d * v + f) for u, v in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
        contours = [frame(*p)] + ([k.copy() for k in cut] if cut is not None else [])
        self.shapes.append(Drawn(contours, layer, None, NONE, 0.0,
                                 dataclasses.replace(pic, crop=crop) if crop else pic))

    def _xobject(self, name: Name, resources: dict, ctm, depth: int, ink: _Ink, layer) -> None:
        doc = self.doc
        xo = doc.get(doc.info(resources.get("XObject")).get(name))
        if not isinstance(xo, Stream):
            return
        sub = xo.info.get("Subtype")
        if sub == "Image":
            self._image(xo, id(xo), resources, ctm, ink, layer)
            return
        if sub != "Form" or depth >= self.MAX_DEPTH:
            return
        m = _num_list(doc.get(xo.info.get("Matrix")), 6)
        inner = _mul(tuple(m), ctm) if m else ctm
        try:
            content = xo.decoded()
        except UnsupportedFilter as exc:
            self.report.error(str(exc))
            return
        self.run(content, xo.info.get("Resources") or resources, inner, depth + 1, ink)


def _page_box(doc: Document, page: dict):
    box = _num_list(doc.get(page.get("CropBox")), 4) or _num_list(doc.get(page.get("MediaBox")), 4) \
        or [0.0, 0.0, 612.0, 792.0]
    x0, y0, x1, y1 = min(box[0], box[2]), min(box[1], box[3]), max(box[0], box[2]), max(box[1], box[3])
    return x0, y0, x1, y1


def _contents(doc: Document, page: dict) -> bytes:
    c = doc.get(page.get("Contents"))
    parts = c if isinstance(c, list) else [c]
    out = []
    for p in parts:
        s = doc.get(p)
        if isinstance(s, Stream):
            out.append(s.decoded())
    return b"\n".join(out)


def read_pdf_bytes(data: bytes, page_no: int = 1, report: ImportReport | None = None):
    """The outlines of page ``page_no`` (counted from 1) of a PDF: ``(shapes, (width, height) mm, page count, texts)``;
    ``shapes`` are ``Drawn`` in millimetres, the lower left corner of the page at 0, 0."""
    report = report if report is not None else ImportReport()
    if b"%PDF" not in data[:1024] and not _OBJ.search(data[:65536]):
        raise PdfError("pdf_not_pdf", "This is not a PDF file.")
    doc = Document(data)
    if doc.trailer.get("Encrypt") is not None:
        raise PdfError("pdf_encrypted", "The PDF is protected (encrypted).")
    pages = doc.pages()
    if not pages:
        raise PdfError("pdf_no_pages", "No page was found in the PDF (the file may be damaged).")
    if not 1 <= page_no <= len(pages):
        raise PdfError("pdf_no_such_page", f"The PDF has {len(pages)} page(s); there is no page {page_no}.")
    page = pages[page_no - 1]
    x0, y0, x1, y1 = _page_box(doc, page)
    w, h = x1 - x0, y1 - y0
    rot = int(doc.get(page.get("Rotate")) or 0) % 360
    unit = doc.get(page.get("UserUnit"))
    k = PT * (float(unit) if isinstance(unit, (int, float)) and unit > 0 else 1.0)
    base = (1.0, 0.0, 0.0, 1.0, -x0, -y0)
    if rot == 90:
        base, (w, h) = _mul(base, (0.0, -1.0, 1.0, 0.0, 0.0, w)), (h, w)
    elif rot == 180:
        base = _mul(base, (-1.0, 0.0, 0.0, -1.0, w, h))
    elif rot == 270:
        base, (w, h) = _mul(base, (0.0, 1.0, -1.0, 0.0, h, 0.0)), (h, w)
    base = _mul(base, (k, 0.0, 0.0, k, 0.0, 0.0))
    try:
        content = _contents(doc, page)
    except UnsupportedFilter as exc:
        raise PdfError("pdf_filter", f"The page could not be unpacked: {exc}.") from None
    painter = Painter(doc, report)
    painter.run(content, page.get("Resources") or {}, base)
    if painter.images:
        report.skip("IMAGE", painter.images)
    report.foreign_images = painter.foreign
    if painter.rough:
        report.notes.append(f"{painter.rough} fill(s) are patterns or colour meshes: only their outline, or a middle colour, is shown.")
    if painter.whole:
        report.came_whole(painter.whole)
    if painter.failed:
        report.error("drawing operator(s) with wrong values left out: " + ", ".join(sorted(painter.failed)))
    return painter.shapes, (w * k, h * k), len(pages), painter.texts


# ---------------------------------------------------------------------------------------------------------------
# Illustrator's own words (EPS / AI of Illustrator 8 and older, read without Ghostscript)
# ---------------------------------------------------------------------------------------------------------------

def _bbox_of_ps(text: str):
    for key in ("%%HiResBoundingBox:", "%%BoundingBox:"):
        m = re.search(re.escape(key) + r"\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)", text)
        if m:
            return tuple(float(g) for g in m.groups())
    return None


def is_illustrator_ps(data: bytes) -> bool:
    head = data[:20000]
    return b"%%Creator: Adobe Illustrator" in head or b"%AI5_" in data[:200000] or b"%AI3_" in head


def read_illustrator_ps(data: bytes, report: ImportReport):
    """The outlines of an Illustrator PostScript drawing (its own one-letter operators, after the set-up)."""
    text = data.decode("latin-1")
    box = _bbox_of_ps(text)
    i = max(text.find("%%EndSetup"), text.find("%AI5_BeginLayer"))
    if i < 0:
        i = text.find("%%EndProlog")
    if i < 0:
        raise PdfError("eps_not_ai", "The drawing of this EPS could not be found. " + GS_HINT)
    x0, y0 = (box[0], box[1]) if box else (0.0, 0.0)
    m = re.search(r"%AI24_LargeCanvasScale:\s*(\d+)", text)  # (a drawing larger than 5.8 m is kept at a tenth)
    k = PT * max(1, int(m.group(1)) if m else 1)
    T = lambda x, y: ((x - x0) * k, (y - y0) * k)        # noqa: E731
    shapes: list = []
    path: list = []
    sub: list | None = None
    cur = (0.0, 0.0)
    texts = 0
    layer = None
    in_text = False
    fill, line_colour, width = "#000000", "#000000", 1.0
    joined: list | None = None                          # (the paths of a compound path: one shape with its holes)
    for line in text[i:].splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("%AI5_BeginLayer"):
            continue
        if s.startswith("%"):
            continue
        parts = s.split()
        op = parts[-1]
        if op == "Lb" and len(parts) >= 2:
            continue
        if op == "Ln" and s.startswith("("):
            layer = s[1:s.rfind(")")] or layer
            continue
        if op == "To":
            in_text = True
            texts += 1
            continue
        if op == "TO":
            in_text = False
            continue
        if in_text:
            continue
        if s in ("*u", "*U"):
            if joined:
                shapes.append(joined[0]._replace(contours=[c for d in joined for c in d.contours]))
            joined = [] if s == "*u" else None
            continue
        try:
            nums = [float(x) for x in parts[:-1]]
        except ValueError:
            continue
        if op in ("g", "G", "k", "K", "Xa", "XA", "x", "X") and nums:
            n = 1 if op in "gG" else 3 if op in ("Xa", "XA") else 4        # (x, X: a spot colour, its inks before its name)
            if len(nums) >= n:
                v = nums[:n]
                c = cmyk_hex(*v) if n == 4 else hex_of(*(255 * q for q in (v * 3 if n == 1 else v)))
                if op in ("g", "k", "Xa", "x"):
                    fill = c
                else:
                    line_colour = c
            continue
        if op == "w" and nums:
            width = nums[-1]
            continue
        o = op.lower() if op in "LCVY" else op
        if o == "m" and len(nums) >= 2:
            cur = T(*nums[-2:])
            sub = [cur, [], False]
            path.append(sub)
        elif o in ("l",) and len(nums) >= 2 and sub is not None:
            p = T(*nums[-2:])
            if dist(cur, p) > 1e-9:
                sub[1].append(Line(cur, p))
            cur = p
        elif o == "c" and len(nums) >= 6 and sub is not None:
            p = T(*nums[4:6])
            sub[1].append(Bezier(cur, T(*nums[0:2]), T(*nums[2:4]), p))
            cur = p
        elif o == "v" and len(nums) >= 4 and sub is not None:
            p = T(*nums[2:4])
            sub[1].append(Bezier(cur, cur, T(*nums[0:2]), p))
            cur = p
        elif o == "y" and len(nums) >= 4 and sub is not None:
            p = T(*nums[2:4])
            sub[1].append(Bezier(cur, T(*nums[0:2]), p, p))
            cur = p
        elif op in ("f", "F", "s", "S", "b", "B", "n", "N", "H", "h") and not nums:
            if op in ("n", "N", "H", "h"):          # clipping and guides are not drawn
                path, sub = [], None
                continue
            fill_it = op in ("f", "F", "b", "B")
            close = op in ("f", "s", "b") or fill_it
            contours = []
            for st, segs, closed in path:
                if not segs:
                    continue
                if close or dist(segs[-1].b, st) < 1e-6:
                    if dist(segs[-1].b, segs[0].a) > 1e-6:
                        segs.append(Line(segs[-1].b, segs[0].a))
                    contours.append(Contour(segs, True))
                else:
                    contours.append(Contour(segs, False))
            if contours:
                line_too = op in ("s", "S", "b", "B")
                (shapes if joined is None else joined).append(Drawn(contours, layer, fill if fill_it else None, line_colour if line_too else NONE,
                                    width * k if line_too else 0.0))
            path, sub = [], None
    shapes += joined or []                              # (a compound path that is never ended)
    page = ((box[2] - box[0]) * k, (box[3] - box[1]) * k) if box else None
    return shapes, page, texts + max(0, text.count("/AI11Text") - 1)      # (newer files: the first is the defaults)


def _zstd(data: bytes) -> bytes:
    from compression import zstd                        # (Python 3.14 and newer)
    return zstd.ZstdDecompressor().decompress(data)


def illustrator_part(data: bytes) -> bytes | None:
    """The drawing in Illustrator's own words an .ai file carries beside its PDF page. CorelDRAW writes it only there: the PDF
    page of its .ai files is empty."""
    doc = Document(data)
    own = next((o for o in doc.objects.values() if isinstance(o, dict) and "AIPrivateData1" in o), None)
    if own is None:
        return None
    parts = []
    while isinstance(s := doc.get(own.get(f"AIPrivateData{len(parts) + 1}")), Stream):
        try:
            parts.append(s.decoded())
        except UnsupportedFilter:
            return None
    out = b"".join(parts)
    for tag, unpack in ((b"%AI12_CompressedData", _flate), (b"%AI24_ZStandard_Data", _zstd)):
        i = out.find(tag)
        if i >= 0:                                      # (Illustrator itself packs it)
            try:
                out = unpack(out[i + len(tag):])
            except Exception:  # noqa: BLE001  (damaged, or no reader for it here)
                return None
            break
    return out if b"%%EndSetup" in out or b"%AI5_BeginLayer" in out else None


# ---------------------------------------------------------------------------------------------------------------
# Ghostscript
# ---------------------------------------------------------------------------------------------------------------

def find_ghostscript() -> str | None:
    env = os.environ.get("IYICAM_GHOSTSCRIPT")
    if env:
        return env if Path(env).is_file() or shutil.which(env) else None
    for name in ("gswin64c", "gswin32c", "gs"):
        p = shutil.which(name)
        if p:
            return p
    if os.name == "nt":
        found = []
        for root in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                     os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
            found += glob.glob(os.path.join(root, "gs", "gs*", "bin", "gswin*c.exe"))

        def version(p: str):
            m = re.search(r"gs(\d+)\.(\d+)", p)
            return (int(m.group(1)), int(m.group(2))) if m else (0, 0)
        if found:
            return max(found, key=version)
    return None


def _ghostscript_pdf(gs: str, src: Path, out: Path, eps: bool, timeout: float,
                     cancel: Callable[[], bool] | None, page: int | None = None) -> None:
    """``page``: only this one is written (a manual of 150 pages takes a minute, one page of it a second)."""
    args = [gs, "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER", "-sDEVICE=pdfwrite", "-dNoOutputFonts",
            "-dCompressPages=true", f"-sOutputFile={out}"]
    if eps:
        args.append("-dEPSCrop")
    if page is not None:
        args += [f"-dFirstPage={page}", f"-dLastPage={page}"]
    args.append(str(src))
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=str(out.parent),
                            creationflags=flags)
    t0 = time.monotonic()
    while proc.poll() is None:
        if cancel is not None and cancel():
            proc.kill()
            raise PdfError("pdf_cancelled", "Cancelled.")
        if time.monotonic() - t0 > timeout:
            proc.kill()
            raise PdfError("gs_timeout", f"Ghostscript did not finish in {timeout:.0f} s.")
        time.sleep(0.05)
    tail = (proc.stdout.read() if proc.stdout else b"").decode("latin-1", "replace").strip()[-400:]
    if proc.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
        raise PdfError("gs_failed", "Ghostscript could not read the file." + (f"\n{tail}" if tail else ""))


def _eps_postscript(data: bytes) -> bytes:
    """The PostScript of an EPS (a DOS EPS has a preview picture and the PostScript after a binary header)."""
    if data[:4] == b"\xc5\xd0\xd3\xc6":
        start = int.from_bytes(data[4:8], "little")
        n = int.from_bytes(data[8:12], "little")
        return data[start:start + n]
    return data


# ---------------------------------------------------------------------------------------------------------------
# the importer
# ---------------------------------------------------------------------------------------------------------------

def _signature(contours: list[Contour]):
    out = []
    for c in contours:
        for s in c.segs:
            out.append((round(s.a[0], 3), round(s.a[1], 3), round(s.b[0], 3), round(s.b[1], 3), type(s).__name__))
    return tuple(sorted(out))


def _objects(shapes, project: Project, sheet: Sheet, layer_id: str | None, keep_layers: bool, scale: float,
             report: ImportReport) -> list[VectorObject]:
    from ..core.geom import Transform
    T = Transform.scale(scale, scale) if abs(scale - 1.0) > 1e-12 else None
    seen: dict = {}
    twice = 0
    objs = []
    lid0 = layer_id or project.layers[0].id
    for d in shapes:
        contours, layer = d.contours, d.layer
        sig = _signature(contours) + ((d.picture.key,) if d.picture is not None else ())
        if sig in seen:
            twice += 1
            o = seen[sig]                       # (a fill and its line apart: one vector with both; a later colour covers)
            if d.fill:
                o.fill = d.fill
            if d.stroke and d.stroke != NONE:
                o.stroke, o.stroke_width = d.stroke, d.width * scale
            continue
        lid = project.ensure_layer(layer).id if (keep_layers and layer) else lid0
        o = VectorObject(contours, lid, "Picture" if d.picture is not None else "", fill=d.fill, stroke=d.stroke,
                         stroke_width=d.width * scale, picture=d.picture)
        seen[sig] = o
        if T is not None:
            o.transform(T)
        sheet.vectors.append(o)
        objs.append(o)
    report.read["PATH"] += len(objs)
    if twice:
        report.notes.append(f"{twice} outline(s) drawn twice in the file (a fill and a stroke apart) were imported once.")
    return objs


def kind_of(path: str | Path) -> str:
    """``pdf`` (a PDF, or an Illustrator file with PDF content), ``ps`` (PostScript / EPS)."""
    with open(path, "rb") as fh:
        head = fh.read(1024)
    if b"%PDF" in head:
        return "pdf"
    if head[:4] == b"\xc5\xd0\xd3\xc6" or head.lstrip()[:2] == b"%!":
        return "ps"
    return "pdf"


def import_pdf(path: str | Path, project: Project, sheet: Sheet, layer_id: str | None = None,
               keep_layers: bool = True, scale: float = 1.0, page: int = 1, text_to_curves: bool = True,
               cancel: Callable[[], bool] | None = None, report: ImportReport | None = None,
               **_) -> list[VectorObject]:
    """Read the outlines of a PDF, Illustrator (.ai) or EPS file into ``sheet``; returns the vectors made.

    ``page``: the page of a PDF (from 1). ``text_to_curves``: a PDF with text is read again through Ghostscript,
    which turns the letters into outlines (when Ghostscript is installed)."""
    from .cdr import _onto_sheet
    report = report if report is not None else ImportReport()
    path = Path(path)
    data = path.read_bytes()
    ext = path.suffix.lower().lstrip(".")
    label = {"ai": "Adobe Illustrator", "eps": "EPS", "ps": "PostScript"}.get(ext, "PDF")
    gs = find_ghostscript()

    def through_gs(src_bytes: bytes, eps: bool, only: int | None = None) -> bytes:
        with tempfile.TemporaryDirectory(prefix="iyicam-pdf-") as tmp:
            src = Path(tmp) / ("in.eps" if eps else "in.pdf")
            src.write_bytes(src_bytes)
            out = Path(tmp) / "out.pdf"
            _ghostscript_pdf(gs, src, out, eps, GS_TIMEOUT, cancel, only)
            return out.read_bytes()

    texts = 0
    if kind_of(path) == "ps":
        ps = _eps_postscript(data)
        if gs:
            shapes, page_size, npages, texts = read_pdf_bytes(through_gs(ps, True), 1, report)
            report.via = f"{label} (Ghostscript)"
            npages = 1
        elif is_illustrator_ps(ps):
            shapes, page_size, texts = read_illustrator_ps(ps, report)
            npages = 1
            if not shapes:            # (Illustrator 9 and newer keep the drawing packed: only PostScript shows it)
                raise PdfError("eps_needs_gs", f"The drawing of this {label} file can only be read by running it. "
                                               + GS_HINT)
            report.via = f"{label} (Illustrator)"
            if texts:
                report.skip("TEXT", texts)
                report.notes.append("Text was left out: convert it to outlines in the drawing program "
                                    "(Illustrator: Type > Create Outlines), or " + GS_HINT[0].lower() + GS_HINT[1:])
        else:
            raise PdfError("eps_needs_gs", f"This {label} file is PostScript, a program that has to be run to "
                                           f"get the drawing. " + GS_HINT)
    else:
        own = None
        if b"saved without PDF Content" in data[:400000] or b"without PDF Content" in data[:400000]:
            own = illustrator_part(data)
            if own is None:
                raise PdfError("ai_no_pdf", "This Illustrator file was saved without its PDF content, which is what "
                                        "other programs read. In Illustrator save it again with \"Create PDF "
                                        "Compatible File\" ticked, or export it as PDF, EPS, SVG or DXF.")
        try:
            if own is not None:                         # (its page only says that nothing is on it)
                shapes, page_size, npages, texts = [], None, 1, 0
            else:
                shapes, page_size, npages, texts = read_pdf_bytes(data, page, report)
            report.via = label
        except PdfError as exc:
            if exc.code in ("pdf_no_such_page", "pdf_cancelled") or not gs:
                if exc.code == "pdf_encrypted":
                    raise PdfError(exc.code, str(exc) + " " + GS_HINT) from None
                raise
            known = len(Document(data).pages())          # (a protected file tells how many pages it has)
            if known >= page:
                shapes, page_size, _n, texts = read_pdf_bytes(through_gs(data, False, page), 1, report)
                npages = known
            else:
                shapes, page_size, npages, texts = read_pdf_bytes(through_gs(data, False), page, report)
            report.via = f"{label} (Ghostscript)"
        foreign = report.foreign_images            # (JPEG 2000, fax: Ghostscript writes them in a way that is read here)
        if not shapes and (own := own or illustrator_part(data)) is not None and (found := read_illustrator_ps(own, report))[0]:
            shapes, page_size, texts = found            # (the words on the page only say that nothing is on it)
            report.via = f"{label} (Illustrator)"
            if texts:
                report.skip("TEXT", texts)
                report.notes.append("Text was left out: convert it to outlines in the drawing program and save the file again.")
                texts = 0
        if (texts and text_to_curves or foreign) and gs and "Ghostscript" not in report.via:
            r2 = ImportReport()
            try:
                shapes, page_size, _n, t2 = read_pdf_bytes(through_gs(data, False, page), 1, r2)
                report.skipped, report.errors = r2.skipped, r2.errors
                report.via = f"{label} (Ghostscript)"
                if texts:
                    report.notes.append(f"{texts} text(s) were turned into outlines by Ghostscript: check the letters.")
                texts = t2
            except PdfError as exc:
                if exc.code == "pdf_cancelled":
                    raise
                report.notes.append(f"The text could not be turned into outlines ({exc}).")
        if report.skipped.get("IMAGE"):
            report.notes.append("Bitmaps that could not be unpacked were left out" + ("." if gs else ": " + GS_HINT))
        if texts:
            report.skip("TEXT", texts)
            report.notes.append("Text was left out (a text in a PDF is letters of a font, not outlines): convert "
                                "it to curves in the drawing program, or " + GS_HINT[0].lower() + GS_HINT[1:])
        if npages > 1:
            report.notes.append(f"The file has {npages} pages: page {page} was read.")
    if not shapes:
        raise PdfError("pdf_empty", "No outlines were found in the file"
                       + (" (it has only text)." if texts else "."))
    objs = _objects(shapes, project, sheet, layer_id, keep_layers, scale, report)
    report.page = (page_size[0] * scale, page_size[1] * scale) if page_size else None
    _onto_sheet(objs, report.page)
    return objs


# ---------------------------------------------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------------------------------------------

def _rgb(color: str) -> tuple[float, float, float]:
    c = (color or "#000000").lstrip("#")
    try:
        return tuple(int(c[i:i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]
    except ValueError:
        return (0.0, 0.0, 0.0)


def _path_ops(c: Contour, f=lambda v: f"{v / PT:.4f}") -> list[str]:
    if not c.segs:
        return []
    out = [f"{f(c.start[0])} {f(c.start[1])} m"]
    for s in c.segs:
        pieces: list[Segment] = s.to_beziers() if isinstance(s, Arc) else [s]
        for p in pieces:
            if isinstance(p, Bezier):
                out.append(f"{f(p.c1[0])} {f(p.c1[1])} {f(p.c2[0])} {f(p.c2[1])} {f(p.b[0])} {f(p.b[1])} c")
            else:
                out.append(f"{f(p.b[0])} {f(p.b[1])} l")
    if c.closed:
        out.append("h")
    return out


def _pdf_picture(o: VectorObject, add) -> tuple[int, list[str]] | None:
    """The image object of a picture and the words that place it."""
    pic = o.picture
    q = whole_frame(pic, o.contours)
    if q is None:
        return None
    if pic.data[:2] == b"\xff\xd8" and not pic.inks and not pic.mask and file_size(pic.data) == (pic.width, pic.height):
        from .pdf_look import _jpeg_channels
        n = _jpeg_channels(pic.data)
        cs = {1: b"/DeviceGray", 3: b"/DeviceRGB", 4: b"/DeviceCMYK /Decode [1 0 1 0 1 0 1 0]"}.get(n, b"/DeviceRGB")
        num = add(b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /BitsPerComponent 8 /ColorSpace %s "
                  b"/Filter /DCTDecode /Length %d >>\nstream\n" % (pic.width, pic.height, cs, len(pic.data)) + pic.data + b"\nendstream")
    else:
        px = rgba(pic)
        if px is None:
            return None
        h, w = px.shape[:2]
        mask = b""
        if px[:, :, 3].min() < 255:
            m = zlib.compress(px[:, :, 3].tobytes())
            k = add(b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /BitsPerComponent 8 /ColorSpace /DeviceGray "
                    b"/Filter /FlateDecode /Length %d >>\nstream\n" % (w, h, len(m)) + m + b"\nendstream")
            mask = b" /SMask %d 0 R" % k
        d = zlib.compress(px[:, :, :3].tobytes())
        num = add(b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /BitsPerComponent 8 /ColorSpace /DeviceRGB%s "
                  b"/Filter /FlateDecode /Length %d >>\nstream\n" % (w, h, mask, len(d)) + d + b"\nendstream")
    lines = ["q"]
    cut = o.contours[1:] or (o.contours[:1] if pic.crop else [])
    for c in cut:
        lines += _path_ops(c)
    if cut:
        lines.append("W* n")
    ll, lr, _ur, ul = q
    lines.append(" ".join(f"{v / PT:.4f}" for v in (lr[0] - ll[0], lr[1] - ll[1], ul[0] - ll[0], ul[1] - ll[1], ll[0], ll[1])) + " cm")
    lines += [f"/Im{num} Do", "Q"]
    return num, lines


def _pdf_gradient(o: VectorObject, g: Gradient) -> bytes:
    """The pattern of a gradient in the box of a vector."""
    bb = o.bbox()
    f = lambda v: f"{v / PT:.4f}"                                       # noqa: E731
    if g.kind == "linear":
        a = math.radians(g.at[0])
        dx, dy = math.cos(a), math.sin(a)
        r = abs(dx) * bb.width / 2 + abs(dy) * bb.height / 2
        cx, cy = (bb.xmin + bb.xmax) / 2, (bb.ymin + bb.ymax) / 2
        kind, coords = 2, [cx - dx * r, cy - dy * r, cx + dx * r, cy + dy * r]
    else:
        cx, cy = bb.xmin + g.at[0] * bb.width, bb.ymin + g.at[1] * bb.height
        kind, coords = 3, [cx, cy, 0.0, cx, cy, math.hypot(bb.width, bb.height) / 2]
    st = list(g.stops)
    if st[0][0] > 0:
        st.insert(0, (0.0, st[0][1]))
    if st[-1][0] < 1:
        st.append((1.0, st[-1][1]))
    st = [s for i, s in enumerate(st) if i == 0 or s[0] > st[i - 1][0] + 1e-6 or i == len(st) - 1]
    one = lambda a, b: ("<< /FunctionType 2 /Domain [0 1] /N 1 /C0 [%.4f %.4f %.4f] /C1 [%.4f %.4f %.4f] >>"       # noqa: E731
                        % (*_rgb(a), *_rgb(b)))
    parts = " ".join(one(a[1], b[1]) for a, b in zip(st, st[1:]))
    fn = (f"<< /FunctionType 3 /Domain [0 1] /Functions [{parts}] /Bounds [{' '.join(f'{s[0]:.5f}' for s in st[1:-1])}] "
          f"/Encode [{' '.join('0 1' for _ in st[1:])}] >>")
    return (f"<< /Type /Pattern /PatternType 2 /Shading << /ShadingType {kind} /ColorSpace /DeviceRGB "
            f"/Coords [{' '.join(f(v) for v in coords)}] /Extend [true true] /Function {fn} >> >>").encode("latin-1")


def export_pdf(path: str | Path, project: Project, sheet: Sheet, objects: list[VectorObject] | None = None) -> None:
    """One page the size of the sheet, with the colours and the pictures; each layer is a layer of the PDF (Illustrator and
    CorelDRAW show them)."""
    from .svg import layer_runs, line_of
    W, H = sheet.width / PT, sheet.height / PT
    runs = list(layer_runs(project, objects if objects is not None else sheet.vectors))
    layers = list({layer.id: layer for layer, _ in runs}.values())
    objs: list[bytes] = []                     # object n is objs[n - 1]

    def add(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    catalog = add(b"")
    pages = add(b"")
    ocg_ids = [add(b"<< /Type /OCG /Name (" + _pdf_text(layer.name) + b") >>") for layer in layers]
    number = {layer.id: i for i, layer in enumerate(layers)}
    images: list[int] = []
    patterns: list[int] = []
    lines = ["0.25 w 1 J 1 j"]
    for layer, mine in runs:
        lines.append(f"/OC /L{number[layer.id]} BDC")
        for o in mine:
            if o.picture is not None:
                made = _pdf_picture(o, add)
                if made is not None:
                    images.append(made[0])
                    lines += made[1]
                continue
            ops = [_path_ops(c) for c in o.contours]
            if o.fill:
                g = gradient(o.fill)
                if g is not None:
                    n = add(_pdf_gradient(o, g))
                    patterns.append(n)
                    lines.append(f"/Pattern cs /P{n} scn")
                else:
                    lines.append("%.4f %.4f %.4f rg" % _rgb(o.fill))
                shape = [x for c, k in zip(o.contours, ops) if c.closed for x in k]
                if shape:
                    lines += shape + ["f*"]
            line, width = line_of(o, layer)
            if line:
                lines.append("%.4f %.4f %.4f RG" % _rgb(line) + f" {width / PT if o.stroke else 0.25:.4f} w")
                if any(ops):
                    lines += [x for k in ops for x in k] + ["S"]
        lines.append("EMC")
    content = zlib.compress("\n".join(lines).encode("latin-1"))
    cs = add(b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(content) + content + b"\nendstream")
    props = b" ".join(b"/L%d %d 0 R" % (i, n) for i, n in enumerate(ocg_ids))
    more = b"".join(b" /%s << %s >>" % (kind, b" ".join(b"/%s%d %d 0 R" % (short, n, n) for n in nums))
                    for kind, short, nums in ((b"XObject", b"Im", images), (b"Pattern", b"P", patterns)) if nums)
    page = add(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %.4f %.4f] /Contents %d 0 R "
               b"/Resources << /Properties << %s >>%s >> >>" % (pages, W, H, cs, props, more))
    objs[pages - 1] = b"<< /Type /Pages /Kids [%d 0 R] /Count 1 >>" % page
    refs = b" ".join(b"%d 0 R" % n for n in ocg_ids)
    objs[catalog - 1] = (b"<< /Type /Catalog /Pages %d 0 R /OCProperties << /OCGs [%s] /D << /Order [%s] /ON [%s] >> >> >>"
                         % (pages, refs, refs, refs))
    out = bytearray(b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for n, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, catalog, xref)
    Path(path).write_bytes(bytes(out))


def _pdf_text(s: str) -> bytes:
    try:
        raw = s.encode("latin-1")
    except UnicodeEncodeError:
        raw = b"\xfe\xff" + s.encode("utf-16-be")
    return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def _eps_picture(o: VectorObject) -> list[str]:
    """A picture in PostScript (what lets the paper through is mixed with white)."""
    q, px = whole_frame(o.picture, o.contours), rgba(o.picture)
    if q is None or px is None:
        return []
    import base64
    a = px[:, :, 3:].astype("u2")
    rgb = ((px[:, :, :3] * a + 255 * (255 - a)) // 255).astype("u1")
    h, w = rgb.shape[:2]
    ll, lr, _ur, ul = q
    lines = ["gsave"]
    cut = o.contours[1:] or (o.contours[:1] if o.picture.crop else [])
    if cut:
        lines += ["newpath"] + [x for c in cut for x in _path_ops(c)] + ["eoclip newpath"]
    lines.append("[" + " ".join(f"{v / PT:.4f}" for v in (lr[0] - ll[0], lr[1] - ll[1], ul[0] - ll[0], ul[1] - ll[1], ll[0], ll[1]))
                 + "] concat /DeviceRGB setcolorspace")
    text = base64.a85encode(zlib.compress(rgb.tobytes()), wrapcol=240).decode("ascii")
    # (a line that starts with a percent sign would be taken for a comment of the file by some programs)
    text = "\n".join(" " + t if t.startswith("%") else t for t in text.split("\n"))
    lines += [f"<< /ImageType 1 /Width {w} /Height {h} /BitsPerComponent 8 /Decode [0 1 0 1 0 1] /ImageMatrix [{w} 0 0 {-h} 0 {h}] "
              "/DataSource currentfile /ASCII85Decode filter /FlateDecode filter >> image", text + "~>", "grestore"]
    return lines


def _eps_num(v: float) -> str:
    return f"{v:.4f}" if v else "0"


def export_eps(path: str | Path, project: Project, sheet: Sheet, objects: list[VectorObject] | None = None) -> None:
    """Encapsulated PostScript in points, the lower left corner of the sheet at 0, 0. The box in its head holds the sheet and
    whatever lies beside it: a program that opens the file leaves out what is outside the box."""
    x0, y0, x1, y1 = 0.0, 0.0, sheet.width, sheet.height
    for o in objects if objects is not None else sheet.vectors:
        if o.contours:
            b = o.bbox()
            x0, y0, x1, y1 = min(x0, b.xmin), min(y0, b.ymin), max(x1, b.xmax), max(y1, b.ymax)
    x0, y0, x1, y1 = x0 / PT, y0 / PT, x1 / PT, y1 / PT
    lines = ["%!PS-Adobe-3.0 EPSF-3.0", "%%Creator: iyiCAM", f"%%BoundingBox: {math.floor(x0)} {math.floor(y0)} {math.ceil(x1)} {math.ceil(y1)}",
             f"%%HiResBoundingBox: {_eps_num(x0)} {_eps_num(y0)} {x1:.4f} {y1:.4f}", f"%%LanguageLevel: {3 if any(o.picture for o in (objects if objects is not None else sheet.vectors)) else 2}", "%%Pages: 1", "%%EndComments",
             "%%BeginProlog", "/m {moveto} bind def /l {lineto} bind def /c {curveto} bind def",
             "/h {closepath} bind def", "%%EndProlog", "%%Page: 1 1", "gsave 0.25 setlinewidth 1 setlinecap 1 setlinejoin"]
    from .svg import layer_runs, line_of
    for layer, mine in layer_runs(project, objects if objects is not None else sheet.vectors):
        lines.append(f"% layer: {layer.name}")
        for o in mine:
            if o.picture is not None:
                lines += _eps_picture(o)
                continue
            if o.fill and any(c.closed for c in o.contours):
                g = gradient(o.fill)            # (one colour for a gradient: PostScript of this level has none)
                lines += ["%.3f %.3f %.3f setrgbcolor" % _rgb(g.middle() if g else o.fill), "newpath"]
                lines += [x for c in o.contours if c.closed for x in _path_ops(c)] + ["eofill"]
            line, width = line_of(o, layer)
            if not line:
                continue
            lines.append("%.3f %.3f %.3f setrgbcolor" % _rgb(line) + f" {width / PT if o.stroke else 0.25:.4f} setlinewidth")
            lines += ["newpath", *(x for c in o.contours for x in _path_ops(c)), "stroke"]
    lines += ["grestore", "showpage", "%%EOF", ""]
    Path(path).write_text("\n".join(lines), encoding="latin-1", errors="replace")
