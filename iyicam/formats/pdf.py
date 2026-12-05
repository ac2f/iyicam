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

from ..core.document import Project, Sheet, VectorObject
from ..core.geom import Arc, Bezier, Contour, Line, Segment, dist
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

    @property
    def raw(self) -> bytes:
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
    if pred < 10:
        return data
    cols = parms.get("Columns", 1) * parms.get("Colors", 1) * parms.get("BitsPerComponent", 8) // 8
    bpp = max(1, parms.get("Colors", 1) * parms.get("BitsPerComponent", 8) // 8)
    out, prev = bytearray(), bytearray(cols)
    for i in range(0, len(data), cols + 1):
        ft, row = data[i], bytearray(data[i + 1:i + 1 + cols])
        for j in range(len(row)):
            left = row[j - bpp] if j >= bpp else 0
            up = prev[j] if j < len(prev) else 0
            if ft == 1:
                row[j] = (row[j] + left) & 0xFF
            elif ft == 2:
                row[j] = (row[j] + up) & 0xFF
            elif ft == 3:
                row[j] = (row[j] + (left + up) // 2) & 0xFF
            elif ft == 4:
                ul = prev[j - bpp] if j >= bpp else 0
                p = left + up - ul
                pa, pb, pc = abs(p - left), abs(p - up), abs(p - ul)
                row[j] = (row[j] + (left if pa <= pb and pa <= pc else up if pb <= pc else ul)) & 0xFF
        out += row
        prev = row
    return bytes(out)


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
            for onum, off in pairs:
                try:
                    self.objects.setdefault(onum, Lexer(data, first + off).value())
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


class Painter:
    """Runs the drawing operators of a page and keeps the outlines that are painted (filled or stroked)."""

    MAX_DEPTH = 24

    def __init__(self, doc: Document, report: ImportReport):
        self.doc, self.report = doc, report
        self.shapes: list[tuple[list[Contour], str | None]] = []    # (contours, layer name)
        self.texts = 0
        self.images = 0
        self.failed: set[str] = set()

    def run(self, content: bytes, resources: dict, ctm, depth: int = 0) -> None:
        doc = self.doc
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

        def paint(fill: bool, close: bool):
            nonlocal path, sub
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
            if contours:
                layer = next((n for n in reversed(layers) if n), None)
                self.shapes.append((contours, layer))
            path, sub = [], None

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
                    paint(True, True)
                elif op == b"n":
                    path, sub = [], None                 # a clipping path, or nothing: it is not drawn
                elif op == b"q":
                    stack.append(ctm)
                elif op == b"Q":
                    if stack:
                        ctm = stack.pop()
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
                    self._xobject(ops[-1], resources, ctm, depth)
                elif op == b"BI":
                    pass
                elif op == b"ID":
                    data = lx.data
                    m2 = re.compile(rb"[\x00\t\n\x0c\r ]EI(?=[\x00\t\n\x0c\r ]|$)").search(data, lx.pos + 1)
                    lx.pos = m2.end() if m2 else len(data)
                    self.images += 1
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

    def _xobject(self, name: Name, resources: dict, ctm, depth: int) -> None:
        doc = self.doc
        xo = doc.get(doc.info(resources.get("XObject")).get(name))
        if not isinstance(xo, Stream):
            return
        sub = xo.info.get("Subtype")
        if sub == "Image":
            self.images += 1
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
        self.run(content, xo.info.get("Resources") or resources, inner, depth + 1)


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
    ``shapes`` are ``(contours, layer name or None)`` in millimetres, the lower left corner of the page at 0, 0."""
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
    T = lambda x, y: ((x - x0) * PT, (y - y0) * PT)      # noqa: E731
    shapes: list = []
    path: list = []
    sub: list | None = None
    cur = (0.0, 0.0)
    texts = 0
    layer = None
    in_text = False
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
        try:
            nums = [float(x) for x in parts[:-1]]
        except ValueError:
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
            fill = op in ("f", "F", "b", "B")
            close = op in ("f", "s", "b") or fill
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
                shapes.append((contours, layer))
            path, sub = [], None
    page = ((box[2] - box[0]) * PT, (box[3] - box[1]) * PT) if box else None
    return shapes, page, texts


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
                     cancel: Callable[[], bool] | None) -> None:
    args = [gs, "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER", "-sDEVICE=pdfwrite", "-dNoOutputFonts",
            "-dCompressPages=true", f"-sOutputFile={out}"]
    if eps:
        args.append("-dEPSCrop")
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
    seen: set = set()
    twice = 0
    objs = []
    lid0 = layer_id or project.layers[0].id
    for contours, layer in shapes:
        sig = _signature(contours)
        if sig in seen:
            twice += 1
            continue
        seen.add(sig)
        lid = project.ensure_layer(layer).id if (keep_layers and layer) else lid0
        o = VectorObject(contours, lid)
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

    def through_gs(src_bytes: bytes, eps: bool) -> bytes:
        with tempfile.TemporaryDirectory(prefix="iyicam-pdf-") as tmp:
            src = Path(tmp) / ("in.eps" if eps else "in.pdf")
            src.write_bytes(src_bytes)
            out = Path(tmp) / "out.pdf"
            _ghostscript_pdf(gs, src, out, eps, GS_TIMEOUT, cancel)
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
        if b"saved without PDF Content" in data[:400000] or b"without PDF Content" in data[:400000]:
            raise PdfError("ai_no_pdf", "This Illustrator file was saved without its PDF content, which is what "
                                        "other programs read. In Illustrator save it again with \"Create PDF "
                                        "Compatible File\" ticked, or export it as PDF, EPS, SVG or DXF.")
        try:
            shapes, page_size, npages, texts = read_pdf_bytes(data, page, report)
            report.via = label
        except PdfError as exc:
            if exc.code in ("pdf_no_such_page", "pdf_cancelled") or not gs:
                if exc.code == "pdf_encrypted":
                    raise PdfError(exc.code, str(exc) + " " + GS_HINT) from None
                raise
            shapes, page_size, npages, texts = read_pdf_bytes(through_gs(data, False), page, report)
            report.via = f"{label} (Ghostscript)"
        if texts and text_to_curves and gs and "Ghostscript" not in report.via:
            r2 = ImportReport()
            try:
                shapes, page_size, npages, t2 = read_pdf_bytes(through_gs(data, False), page, r2)
                report.skipped, report.errors = r2.skipped, r2.errors
                report.via = f"{label} (Ghostscript)"
                report.notes.append(f"{texts} text(s) were turned into outlines by Ghostscript: check the letters.")
                texts = t2
            except PdfError as exc:
                if exc.code == "pdf_cancelled":
                    raise
                report.notes.append(f"The text could not be turned into outlines ({exc}).")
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


def _by_layer(project: Project, sheet: Sheet, objects):
    objs = objects if objects is not None else sheet.vectors
    for layer in project.layers:
        mine = [o for o in objs if o.layer_id == layer.id]
        if mine:
            yield layer, mine


def export_pdf(path: str | Path, project: Project, sheet: Sheet, objects: list[VectorObject] | None = None) -> None:
    """One page the size of the sheet; each layer is a layer of the PDF (Illustrator and CorelDRAW show them)."""
    W, H = sheet.width / PT, sheet.height / PT
    layers = list(_by_layer(project, sheet, objects))
    objs: list[bytes] = []                     # object n is objs[n - 1]

    def add(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    catalog = add(b"")
    pages = add(b"")
    ocg_ids = [add(b"<< /Type /OCG /Name (" + _pdf_text(layer.name) + b") >>") for layer, _ in layers]
    lines = ["0.25 w 1 J 1 j"]
    for i, (layer, mine) in enumerate(layers):
        r, g, b = _rgb(layer.color)
        lines.append(f"/OC /L{i} BDC {r:.3f} {g:.3f} {b:.3f} RG")
        for o in mine:
            for c in o.contours:
                ops = _path_ops(c)
                if ops:
                    lines.extend(ops)
                    lines.append("S")
        lines.append("EMC")
    content = zlib.compress("\n".join(lines).encode("latin-1"))
    cs = add(b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(content) + content + b"\nendstream")
    props = b" ".join(b"/L%d %d 0 R" % (i, n) for i, n in enumerate(ocg_ids))
    page = add(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %.4f %.4f] /Contents %d 0 R "
               b"/Resources << /Properties << %s >> >> >>" % (pages, W, H, cs, props))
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


def export_eps(path: str | Path, project: Project, sheet: Sheet, objects: list[VectorObject] | None = None) -> None:
    """Encapsulated PostScript in points, the lower left corner of the sheet at 0, 0."""
    W, H = sheet.width / PT, sheet.height / PT
    lines = ["%!PS-Adobe-3.0 EPSF-3.0", "%%Creator: iyiCAM", f"%%BoundingBox: 0 0 {math.ceil(W)} {math.ceil(H)}",
             f"%%HiResBoundingBox: 0 0 {W:.4f} {H:.4f}", "%%LanguageLevel: 2", "%%Pages: 1", "%%EndComments",
             "%%BeginProlog", "/m {moveto} bind def /l {lineto} bind def /c {curveto} bind def",
             "/h {closepath} bind def", "%%EndProlog", "%%Page: 1 1", "gsave 0.25 setlinewidth 1 setlinecap 1 setlinejoin"]
    for layer, mine in _by_layer(project, sheet, objects):
        r, g, b = _rgb(layer.color)
        lines.append(f"% layer: {layer.name}")
        lines.append(f"{r:.3f} {g:.3f} {b:.3f} setrgbcolor")
        for o in mine:
            for cnt in o.contours:
                ops = _path_ops(cnt)
                if ops:
                    lines.append("newpath")
                    lines.extend(ops)
                    lines.append("stroke")
    lines += ["grestore", "showpage", "%%EOF", ""]
    Path(path).write_text("\n".join(lines), encoding="latin-1", errors="replace")
