"""Pictures on the drawing (photos, logos of a CorelDRAW or PDF file, a drawing to work after).

A picture is carried by a vector: the first contour of the vector is the frame, four straight lines from the lower left corner
of the picture over the lower right and the upper right one to the upper left one; further contours are a shape it is cut to.
So a picture is moved, turned, mirrored, scaled, copied and deleted by whatever does that with vectors. It is not a vector to
cut, though: toolpaths and nesting leave it alone (``VectorObject.picture``)."""
from __future__ import annotations

import base64
import hashlib
import struct
import weakref
import zlib
from dataclasses import dataclass, field

import numpy as np


#: pictures made from the dict their pixels are kept in (as long as somebody has them)
_DECODED: "weakref.WeakValueDictionary[int, Picture]" = weakref.WeakValueDictionary()


@dataclass(frozen=True)
class Picture:
    data: bytes                                  # the file: PNG or JPEG (or another kind the window can read)
    width: int                                   # pixels
    height: int
    crop: tuple[float, float, float, float] | None = None   # the part shown: left, top, right, bottom (0..1)
    mask: bytes = b""                            # a grey PNG: how solid each spot is (a JPEG has nothing for it)
    inks: str = ""                               # how the numbers of a JPEG count: "plain" (CMYK, 0 is no ink: as in a PDF; without
                                                 # a word 255 is no ink, as Adobe's programs write it) | "turned" (light is dark)
    memo: dict = field(default_factory=dict, compare=False, repr=False)

    @property
    def key(self) -> str:
        """The name the pixels are kept under in a project: the same picture used often is kept once."""
        k = self.memo.get("key")
        if k is None:
            k = self.memo["key"] = hashlib.sha1(self.data + b"|" + self.mask + self.inks.encode()).hexdigest()[:20]
        return k

    @property
    def mime(self) -> str:
        return "image/jpeg" if self.data[:2] == b"\xff\xd8" else "image/png"

    def stored(self) -> dict:
        """The pixels as they are saved (the same dict every time: an undo step does not copy them)."""
        d = self.memo.get("stored")
        if d is None:
            d = {"data": base64.b64encode(self.data).decode("ascii"), "width": self.width, "height": self.height}
            if self.mask:
                d["mask"] = base64.b64encode(self.mask).decode("ascii")
            if self.inks:
                d["inks"] = self.inks
            self.memo["stored"] = d
        return d

    @classmethod
    def from_stored(cls, d: dict, crop=None) -> "Picture | None":
        try:
            crop = tuple(float(v) for v in crop) if crop else None
            hit = _DECODED.get(id(d))                 # (undo and redo give the very same dict: its bytes are not read again)
            if hit is not None and hit.memo.get("stored") is d and hit.crop == crop:
                return hit
            p = cls(base64.b64decode(d["data"]), int(d["width"]), int(d["height"]), crop,
                    base64.b64decode(d.get("mask") or ""), str(d.get("inks") or ""))
            p.memo["stored"] = d
            _DECODED[id(d)] = p
        except (KeyError, TypeError, ValueError):
            return None
        return p if p.width > 0 and p.height > 0 and p.data and (p.crop is None or len(p.crop) == 4) else None


def png(pixels: np.ndarray) -> bytes:
    """A PNG of ``pixels`` (rows from the top): grey (h, w), RGB (h, w, 3) or RGBA (h, w, 4), 8 bits each."""
    a = np.ascontiguousarray(pixels, dtype=np.uint8)
    h, w = a.shape[:2]
    kind = {1: 0, 3: 2, 4: 6}[1 if a.ndim == 2 else a.shape[2]]
    rows = np.zeros((h, a.size // h + 1), dtype=np.uint8)
    rows[:, 1:] = a.reshape(h, -1)

    def chunk(name: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, kind, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows.tobytes(), 4)) + chunk(b"IEND", b""))


#: what turns any picture into its pixels (the window sets it: ``gui.looks``); without it only pictures made here are taken apart
DECODER = None


def rgba(pic: Picture) -> np.ndarray | None:
    """The pixels of a picture as they are shown (h x w x 4, rows from the top; the whole picture, not only what the crop
    shows), or nothing when there is no program at hand that can unpack it."""
    if DECODER is not None:
        return DECODER(pic)
    d = pic.data
    if pic.inks or d[:8] != b"\x89PNG\r\n\x1a\n" or len(d) < 33 or d[24] != 8 or d[25] not in (0, 2, 6) or d[28]:
        return None
    n = {0: 1, 2: 3, 6: 4}[d[25]]
    i, body = 8, b""
    while i + 8 <= len(d):
        size = struct.unpack(">I", d[i:i + 4])[0]
        if d[i + 4:i + 8] == b"IDAT":
            body += d[i + 8:i + 8 + size]
        i += 12 + size
    try:
        rows = np.frombuffer(zlib.decompress(body), np.uint8).reshape(pic.height, 1 + n * pic.width)
    except (zlib.error, ValueError):
        return None
    if rows[:, 0].any():
        return None
    a = rows[:, 1:].reshape(pic.height, pic.width, n)
    out = np.full((pic.height, pic.width, 4), 255, np.uint8)
    out[:, :, :3] = a[:, :, :3] if n > 1 else a
    if n == 4:
        out[:, :, 3] = a[:, :, 3]
    if pic.mask:
        m = rgba(Picture(pic.mask, *(file_size(pic.mask) or (0, 0))))
        if m is None:
            return None
        y = np.arange(pic.height) * m.shape[0] // pic.height
        x = np.arange(pic.width) * m.shape[1] // pic.width
        out[:, :, 3] = m[y][:, x, 0]
    return out


def whole_frame(pic: Picture, contours) -> list | None:
    """The corners (as ``corners``) the picture would have without its crop."""
    q = corners(contours)
    if q is None or pic.crop is None:
        return q
    x0, y0, x1, y1 = pic.crop
    ll, lr, _ur, ul = q
    ux, uy = (lr[0] - ll[0]) / (x1 - x0), (lr[1] - ll[1]) / (x1 - x0)
    vx, vy = (ul[0] - ll[0]) / (y1 - y0), (ul[1] - ll[1]) / (y1 - y0)
    o = (ll[0] - ux * x0 - vx * (1 - y1), ll[1] - uy * x0 - vy * (1 - y1))
    return [o, (o[0] + ux, o[1] + uy), (o[0] + ux + vx, o[1] + uy + vy), (o[0] + vx, o[1] + vy)]


def file_size(data: bytes) -> tuple[int, int] | None:
    """Width and height of a PNG or JPEG file (pixels), read from its header."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            m = data[i + 1]
            if m == 0xFF:
                i += 1
            elif 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return w, h
            elif m in (0x01,) or 0xD0 <= m <= 0xD9:
                i += 2
            else:
                i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def frame(p0, p1, p2, p3):
    """The frame of a picture: lower left, lower right, upper right, upper left corner."""
    from .geom import Contour
    return Contour.polyline([p0, p1, p2, p3], closed=True)


def corners(contours) -> list | None:
    """The four corners of a picture's frame, lower left first (None: its first contour is not a frame any more)."""
    if not contours or len(contours[0].segs) != 4:
        return None
    return [s.a for s in contours[0].segs]
