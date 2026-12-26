"""The looks of a CorelDRAW drawing: fills, outlines and bitmaps (the geometry is read by ``cdr_native``).

The records are those libcdr knows (``fild``, ``outl``, ``bmp ``; Mozilla Public License 2.0, like ``cdr_native``); where they
differ from CorelDRAW X3 on, they were worked out on drawings of X3 to 2024 and compared with the preview CorelDRAW itself
keeps in the file."""
from __future__ import annotations

import struct
from collections import Counter
from dataclasses import dataclass, field

import numpy as np

from ..core.colour import NONE, Gradient, cmyk_hex, cmyk_pixels, hex_of
from ..core.picture import Picture, png

MAX_PIXELS = 200_000_000
_TAG_FILL = 0x514


def _u16(b, o): return struct.unpack_from("<H", b, o)[0]
def _u32(b, o): return struct.unpack_from("<I", b, o)[0]
def _s32(b, o): return struct.unpack_from("<i", b, o)[0]


@dataclass
class Outline:
    colour: str | None                           # None: it is not drawn
    width: float = 0.0                           # mm


@dataclass
class Styles:
    """What the objects of a drawing point to by number."""
    fills: dict[int, str | None] = field(default_factory=dict)
    outlines: dict[int, Outline] = field(default_factory=dict)
    bitmaps: dict[int, tuple[bytes, int]] = field(default_factory=dict)      # (the stream, where the record starts): read when used
    lengths: dict[int, int] = field(default_factory=dict)
    pictures: dict[int, Picture | None] = field(default_factory=dict)
    unknown: Counter = field(default_factory=Counter)      # "SPOT" / "PATTERN" -> how many could only be shown roughly
    rough: dict[int, str] = field(default_factory=dict)    # the fills that are

    def picture(self, number: int) -> Picture | None:
        if number not in self.pictures:
            hit = self.bitmaps.get(number)
            pic = None
            if hit is not None:
                try:
                    pic = bitmap(hit[0][hit[1]:hit[1] + self.lengths[number]])
                except (struct.error, ValueError, IndexError):
                    pic = None
            self.pictures[number] = pic
        return self.pictures[number]


def colour(b: bytes, o: int) -> tuple[str, bool]:
    """The colour of the 12 bytes at ``o``: ``(#rrggbb, whether it is known exactly)``."""
    model = _u16(b, o)
    v = b[o + 8:o + 12]
    if len(v) < 4:
        raise ValueError
    if model == 0x02:                                                   # CMYK in percent
        return cmyk_hex(*(x / 100.0 for x in v)), True
    if model in (0x03, 0x11):                                           # CMYK 0..255
        return cmyk_hex(*(x / 255.0 for x in v)), True
    if model == 0x04:                                                   # CMY 0..255
        return hex_of(255 - v[0], 255 - v[1], 255 - v[2]), True
    if model == 0x05:                                                   # RGB, blue first
        return hex_of(v[2], v[1], v[0]), True
    if model in (0x06, 0x07):                                           # HSB, HLS: hue in degrees, the others 0..255
        import colorsys
        h = (_u16(v, 0) % 360) / 360.0
        if model == 0x06:
            c = colorsys.hsv_to_rgb(h, v[2] / 255.0, v[3] / 255.0)
        else:
            c = colorsys.hls_to_rgb(h, v[2] / 255.0, v[3] / 255.0)
        return hex_of(*(255 * x for x in c)), True
    if model == 0x08:                                                   # black and white
        return ("#ffffff" if v[0] else "#000000"), True
    if model == 0x09:                                                   # grey
        return hex_of(v[0], v[0], v[0]), True
    if model in (0x0C, 0x12):                                           # Lab
        if model == 0x0C:
            L, a, bb = v[0] / 2.55, struct.unpack("b", v[1:2])[0], struct.unpack("b", v[2:3])[0]
        else:
            L, a, bb = v[0] / 2.55, v[1] - 128.0, v[2] - 128.0
        return lab_hex(L, a, bb), True
    if model == 0x14:                                                   # registration: every ink
        return "#000000", True
    if model in (0x19, 0x1E, 0x01):                                     # a spot colour: its ink is in CorelDRAW's palettes
        tint = _u16(v, 2) if _u16(v, 2) <= 100 else 100
        g = 255 - 1.27 * tint
        return hex_of(g, g, g), False
    return "#808080", False


def lab_rgb(v: np.ndarray) -> np.ndarray:
    """Lab colours (n x 3, D50) as a screen shows them (n x 3, 0..255)."""
    fy = (v[:, 0] + 16) / 116
    f = np.stack([fy + v[:, 1] / 500, fy, fy - v[:, 2] / 200], axis=1)
    xyz = np.where(f > 6 / 29, f ** 3, 3 * (6 / 29) ** 2 * (f - 4 / 29)) * (0.9642, 1.0, 0.8249)
    c = np.clip(xyz @ np.array([[3.1338561, -1.6168667, -0.4906146], [-0.9787684, 1.9161415, 0.0334540],
                                [0.0719453, -0.2289914, 1.4052427]]).T, 0.0, 1.0)
    return 255 * np.where(c <= 0.0031308, 12.92 * c, 1.055 * c ** (1 / 2.4) - 0.055)


def lab_hex(L: float, a: float, b: float) -> str:
    return hex_of(*lab_rgb(np.array([[L, a, b]], float))[0])


def _find_tag(b: bytes, o: int, tag: int) -> tuple[int, int] | None:
    """From CorelDRAW X3 on a record is a list of (tag, length, content): where the content of ``tag`` is."""
    while o + 8 <= len(b):
        t, n = _u32(b, o), _u32(b, o + 4)
        if t == tag:
            return o + 8, n
        o += 8 + n
    return None


def _gradient(b: bytes, kind: int, angle: float, cx: float, cy: float, stops: list[tuple[float, str]]) -> str | None:
    if len(stops) < 2:
        return stops[0][1] if stops else None
    stops = sorted(((min(1.0, max(0.0, p)), c) for p, c in stops), key=lambda s: s[0])
    if kind in (0, 1):
        return Gradient("linear", (round(angle % 360.0, 3),), stops).text()
    # radial, conical, square: from the outside in, as CorelDRAW counts
    inner = [(1.0 - p, c) for p, c in reversed(stops)]
    return Gradient("radial", (min(1.0, max(0.0, 0.5 + cx / 100.0)), min(1.0, max(0.0, 0.5 + cy / 100.0))), inner).text()


def fill(b: bytes, version: int) -> tuple[int, str | None, str]:
    """``(number, fill, "" or what it could not be shown as)`` of a ``fild`` record."""
    number = _u32(b, 0)
    if version >= 1300:
        at = _find_tag(b, 4, _TAG_FILL)
        if at is None:
            return number, None, "PATTERN"
        o, _n = at
        kind = _u16(b, o)
        if kind == 0:
            return number, None, ""
        inner = _find_tag(b, o + 2, _TAG_FILL)
        if kind == 1 and inner:
            c, known = colour(b, inner[0] + 5)
            return number, c, "" if known else "SPOT"
        if kind == 2 and inner:
            i, n = inner
            body = b[i:i + n]
            marks = []
            k = body.find(b"\x01\x0c\x00\x00\x00")
            while k >= 0:
                marks.append(k)
                k = body.find(b"\x01\x0c\x00\x00\x00", k + 17)
            if len(marks) < 2:
                return number, None, "PATTERN"
            size = marks[1] - marks[0]
            stops, rough = [], ""
            for m in marks:
                c, known = colour(body, m + 5)
                rough = rough if known else "SPOT"
                stops.append((_u16(body, m + size - 2) / 100.0, c))
            h = body.find(struct.pack("<I", 45000000))            # (the screen of the print: the numbers of the gradient follow)
            angle, cx, cy = 0.0, 0.0, 0.0
            if 0 <= h < marks[0] - 22:
                angle, cx, cy = _s32(body, h + 10) / 1e6, _s32(body, h + 14), _s32(body, h + 18)
            return number, _gradient(body, body[0], angle, cx, cy, stops), rough
        return number, None, "PATTERN"
    kind = _u16(b, 4)
    if kind == 0:
        return number, None, ""
    skip = 8 if version >= 600 else 6
    if kind == 1:
        c, known = colour(b, skip)
        return number, c, "" if known else "SPOT"
    if kind == 2 and version >= 900:
        h = b.find(struct.pack("<I", 45000000))
        if h < 0:
            return number, None, "PATTERN"
        o = h + 12                                                 # (after the screen and the padding of the edge)
        angle, cx, cy = _s32(b, o) / 1e6, _s32(b, o + 4), _s32(b, o + 8)
        for q in range(o + 12, min(len(b) - 18, o + 40), 2):       # (the number of the colours stands right before them)
            n = _u16(b, q)
            if 2 <= n <= 99 and q + 4 + 16 * n <= len(b) + 4 and _u16(b, q + 6) == 5:
                q += 4
                stops, rough = [], ""
                for k in range(n):
                    c, known = colour(b, q + 16 * k)
                    rough = rough if known else "SPOT"
                    stops.append((_u32(b, q + 16 * k + 12) / 100.0 if q + 16 * k + 16 <= len(b) else 1.0, c))
                return number, _gradient(b, b[8], angle, cx, cy, stops), rough
        return number, None, "PATTERN"
    return number, None, "PATTERN"


def outline(b: bytes, version: int) -> tuple[int, Outline]:
    """``(number, outline)`` of an ``outl`` record."""
    number = _u32(b, 0)
    if version >= 1300:
        at = _find_tag(b, 4, 1)
        if at is None:
            return number, Outline(None)
        o = at[0]
        skip = 0
    else:
        o = 4
        skip = 2 if version >= 600 else 0
    kind = _u16(b, o)
    if version >= 600:
        width = _s32(b, o + 6 + skip) / 10000.0                    # (tenths of a micrometre)
    else:
        width = struct.unpack_from("<h", b, o + 6)[0] * 0.0254
    if kind & 1 or kind == 0:
        return number, Outline(None)
    if version >= 1300:
        col = None
        tag = _find_tag(b, 4, 2)                                   # (from X4 on the colour has a place of its own)
        if tag is not None and b[tag[0]:tag[0] + 5] == b"\x01\x0c\x00\x00\x00":
            col = tag[0] + 5
        if col is None:
            col = _colour_at(b, o + 14)
    elif version >= 600:
        col = _colour_at(b, o + 14)
    else:
        col = o + 6 + 2 + 2 + 2
    if col is None:
        return number, Outline("#000000", max(0.0, width))
    return number, Outline(colour(b, col)[0], max(0.0, width))


def _colour_at(b: bytes, o: int) -> int | None:
    """Where the first colour from ``o`` on is: a model CorelDRAW has, the palette 5 or a spot palette, four empty bytes."""
    o += (len(b) - o) % 1
    for q in range(o, min(len(b) - 12, o + 80)):
        if b[q + 1] == 0 and 1 <= b[q] <= 0x1E and _u16(b, q + 2) == 5 and b[q + 4:q + 8] == b"\0\0\0\0":
            return q
    return None


def _pixels(b: bytes, r: int):
    """The image whose header (``RI``) is at ``r``: ``(array rows from the top, colour model, bits)``."""
    if b[r:r + 2] != b"RI":
        raise ValueError("no image header")
    first = _u32(b, r + 10)
    model, _q, w, h, _p, bits, stride, _size = struct.unpack_from("<8I", b, r + 14)
    if not (0 < w < 200000 and 0 < h < 200000) or w * h > MAX_PIXELS or stride * h > len(b) - r - first or \
            stride * 8 < w * bits:
        raise ValueError("an image that is not whole")
    raw = np.frombuffer(b, np.uint8, stride * h, r + first).reshape(h, stride)[::-1]
    if bits == 1:
        px = np.unpackbits(raw, axis=1)[:, :w]
    else:
        px = raw[:, :w * bits // 8]
    pal = None
    if bits <= 8:
        # (the palette is between the header and the pixels: its size, then blue green red for each)
        q = r + 14 + 64
        if first - 78 >= 2 + 6:
            n = _u16(b, q + 2)
            if 0 < n <= 256 and q + 4 + 3 * n <= r + first + 3:
                pal = np.zeros((256, 3), np.uint8)
                pal[:n] = np.frombuffer(b, np.uint8, 3 * n, q + 4).reshape(n, 3)[:, ::-1]
    return px, model, bits, w, h, pal


def bitmap(b: bytes) -> Picture | None:
    """The picture of a ``bmp `` record."""
    r = b.find(b"RI", 20, 160)
    if r < 0:
        return None
    px, model, bits, w, h, pal = _pixels(b, r)
    if bits == 24:
        rgb = px.reshape(h, w, 3)[:, :, ::-1]
    elif bits == 32 and model == 3:
        rgb = cmyk_pixels(px.reshape(h, w, 4))
    elif bits == 32:
        rgb = px.reshape(h, w, 4)[:, :, 2::-1]
    elif pal is not None and (bits == 8 or bits == 1):
        rgb = pal[px]
    elif bits == 8:
        rgb = px
    elif bits == 1:
        rgb = px * 255
    else:
        return None
    # a second image, as large, is how solid each spot is
    u = b.find(b"UI", 4, 40)
    at = _u32(b, u + 14) if u >= 0 else 0
    if at and u + at + 78 < len(b) and b[u + at:u + at + 2] == b"RI":
        try:
            m, _model, mbits, mw, mh, _pal = _pixels(b, u + at)
            if (mw, mh) == (w, h) and mbits in (1, 8):
                a = m if mbits == 8 else m * 255
                if a.min() < 255:
                    c = rgb if rgb.ndim == 3 else np.repeat(rgb[:, :, None], 3, axis=2)
                    return Picture(png(np.dstack([c, a])), w, h)
        except (ValueError, struct.error):
            pass
    return Picture(png(rgb), w, h)
