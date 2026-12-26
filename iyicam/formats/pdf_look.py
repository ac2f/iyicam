"""Colours, gradients and pictures of a PDF (the outlines are read by ``pdf``)."""
from __future__ import annotations

import math
import re
import struct

import numpy as np

from ..core.colour import Gradient, cmyk, cmyk_pixels, hex_of
from ..core.picture import Picture, file_size, png
from . import pdf as _p

MAX_PIXELS = 200_000_000
#: packed in a way only a full PDF program unpacks (Ghostscript does)
FOREIGN = {"JPXDecode", "CCITTFaxDecode", "CCF", "JBIG2Decode"}


# ---------------------------------------------------------------------------------------------------------------
# functions
# ---------------------------------------------------------------------------------------------------------------

def _numbers(v) -> list[float]:
    return [float(x) for x in v] if isinstance(v, list) and all(isinstance(x, (int, float)) for x in v) else []


class Function:
    """One of the four kinds of function of a PDF: ``f(x)`` with ``x`` an array of points (n x inputs) gives n x outputs."""

    def __init__(self, doc, obj, depth: int = 0):
        obj = doc.get(obj)
        self.many = None
        if isinstance(obj, list):                                   # (one function for each output)
            self.many = [Function(doc, o, depth + 1) for o in obj]
            return
        info = doc.info(obj)
        if depth > 8:
            raise ValueError("functions within functions")
        self.kind = doc.get(info.get("FunctionType"))
        self.domain = _numbers([doc.get(v) for v in doc.get(info.get("Domain")) or []]) or [0.0, 1.0]
        self.range = _numbers([doc.get(v) for v in doc.get(info.get("Range")) or []])
        g = lambda k: [doc.get(v) for v in doc.get(info.get(k)) or []]      # noqa: E731
        if self.kind == 2:
            self.c0, self.c1 = np.array(_numbers(g("C0")) or [0.0]), np.array(_numbers(g("C1")) or [1.0])
            self.n = float(doc.get(info.get("N")) or 1.0)
        elif self.kind == 3:
            self.parts = [Function(doc, o, depth + 1) for o in doc.get(info.get("Functions"))]
            self.bounds, self.encode = _numbers(g("Bounds")), _numbers(g("Encode"))
        elif self.kind == 0:
            size, bits = [int(v) for v in g("Size")], int(doc.get(info.get("BitsPerSample")))
            m, out = len(self.domain) // 2, len(self.range) // 2
            count = int(np.prod(size)) * out
            raw = obj.decoded()
            if bits == 8:
                a = np.frombuffer(raw, np.uint8, count).astype(float)
            elif bits == 16:
                a = np.frombuffer(raw, ">u2", count).astype(float)
            else:
                b = np.unpackbits(np.frombuffer(raw, np.uint8))[:count * bits].reshape(count, bits)
                a = b @ (2.0 ** np.arange(bits - 1, -1, -1))
            dec = np.array(_numbers(g("Decode")) or self.range).reshape(out, 2)
            a = a.reshape(size[::-1] + [out]) / (2.0 ** bits - 1)
            self.table = dec[:, 0] + a * (dec[:, 1] - dec[:, 0])
            self.size = size
            self.encode = _numbers(g("Encode")) or [v for s in size for v in (0, s - 1)]
            if m != len(size) or m > 6:
                raise ValueError("a table with too many inputs")
        elif self.kind == 4:
            self.code = _program(obj.decoded())
        else:
            raise ValueError("an unknown kind of function")

    def __call__(self, x: np.ndarray) -> np.ndarray:
        if self.many is not None:
            return np.hstack([f(x) for f in self.many])
        x = np.asarray(x, float)
        d = np.array(self.domain).reshape(-1, 2)
        x = np.clip(x[:, :len(d)], d[:, 0], d[:, 1])
        if self.kind == 2:
            y = self.c0 + (x[:, :1] ** self.n) * (self.c1 - self.c0)
        elif self.kind == 3:
            t = x[:, 0]
            edges = [d[0, 0], *self.bounds, d[0, 1]]
            k = np.clip(np.searchsorted(self.bounds, t, side="right"), 0, len(self.parts) - 1)
            y = None
            for i, f in enumerate(self.parts):
                m = k == i
                if not m.any():
                    continue
                a, b = edges[i], edges[i + 1]
                e0, e1 = self.encode[2 * i:2 * i + 2]
                r = f((e0 + (t[m] - a) * ((e1 - e0) / (b - a) if b > a else 0.0))[:, None])
                if y is None:
                    y = np.zeros((len(t), r.shape[1]))
                y[m] = r
        elif self.kind == 0:
            e = np.array(self.encode).reshape(-1, 2)
            q = e[:, 0] + (x - d[:, 0]) * (e[:, 1] - e[:, 0]) / np.where(d[:, 1] > d[:, 0], d[:, 1] - d[:, 0], 1.0)
            top = np.array(self.size) - 1
            q = np.clip(q, 0, top)
            lo = np.minimum(np.floor(q).astype(int), np.maximum(top - 1, 0))
            w = q - lo
            y = 0.0
            for corner in range(1 << len(self.size)):
                idx, weight = [], np.ones(len(x))
                for j in range(len(self.size)):
                    up = corner >> j & 1
                    idx.append(np.minimum(lo[:, j] + up, top[j]))
                    weight = weight * (w[:, j] if up else 1 - w[:, j])
                y = y + self.table[tuple(idx[::-1])] * weight[:, None]
        else:
            y = np.array([_run(self.code, list(row)) for row in x], float)
            y = y.reshape(len(x), -1)
        if self.range:
            r = np.array(self.range).reshape(-1, 2)
            y = np.clip(y[:, -len(r):], r[:, 0], r[:, 1])
        return y


def _program(data: bytes) -> list:
    """The words of a PostScript function: numbers, names, and lists for what stands in braces."""
    words = re.findall(rb"[{}]|[^\s{}]+", re.sub(rb"%[^\r\n]*", b"", data))
    out: list = []
    stack = [out]
    for w in words:
        if w == b"{":
            stack.append([])
        elif w == b"}":
            if len(stack) < 2:
                raise ValueError("a function with braces that do not match")
            done = stack.pop()
            stack[-1].append(done)
        else:
            try:
                stack[-1].append(float(w))
            except ValueError:
                stack[-1].append(w.decode("latin-1"))
    return out[0] if len(out) == 1 and isinstance(out[0], list) else out


def _run(code: list, st: list) -> list:
    two = {"add": lambda a, b: a + b, "sub": lambda a, b: a - b, "mul": lambda a, b: a * b,
           "div": lambda a, b: a / b if b else 0.0, "idiv": lambda a, b: int(a / b) if b else 0,
           "mod": lambda a, b: math.fmod(a, b) if b else 0, "exp": lambda a, b: a ** b,
           "atan": lambda a, b: math.degrees(math.atan2(a, b)) % 360, "eq": lambda a, b: a == b, "ne": lambda a, b: a != b,
           "gt": lambda a, b: a > b, "ge": lambda a, b: a >= b, "lt": lambda a, b: a < b, "le": lambda a, b: a <= b,
           "and": lambda a, b: int(a) & int(b), "or": lambda a, b: int(a) | int(b), "xor": lambda a, b: int(a) ^ int(b),
           "bitshift": lambda a, b: int(a) << int(b) if b >= 0 else int(a) >> int(-b)}
    one = {"abs": abs, "neg": lambda a: -a, "ceiling": math.ceil, "floor": math.floor, "round": lambda a: math.floor(a + 0.5),
           "truncate": int, "cvi": int, "cvr": float, "sqrt": lambda a: math.sqrt(max(a, 0.0)),
           "sin": lambda a: math.sin(math.radians(a)), "cos": lambda a: math.cos(math.radians(a)),
           "ln": lambda a: math.log(a) if a > 0 else 0.0, "log": lambda a: math.log10(a) if a > 0 else 0.0,
           "not": lambda a: (not a) if isinstance(a, bool) else ~int(a)}
    i = 0
    while i < len(code):
        w = code[i]
        i += 1
        if isinstance(w, float):
            st.append(w)
        elif isinstance(w, list):
            nxt = code[i] if i < len(code) else None
            if nxt == "if":
                i += 1
                if st.pop():
                    _run(w, st)
            elif isinstance(nxt, list) and i + 1 < len(code) and code[i + 1] == "ifelse":
                i += 2
                _run(w if st.pop() else nxt, st)
            else:
                raise ValueError("a function that cannot be followed")
        elif w in two:
            b, a = st.pop(), st.pop()
            st.append(two[w](a, b))
        elif w in one:
            st.append(one[w](st.pop()))
        elif w in ("true", "false"):
            st.append(w == "true")
        elif w == "pop":
            st.pop()
        elif w == "dup":
            st.append(st[-1])
        elif w == "exch":
            st[-1], st[-2] = st[-2], st[-1]
        elif w == "copy":
            n = int(st.pop())
            st.extend(st[-n:] if n else [])
        elif w == "index":
            st.append(st[-1 - int(st.pop())])
        elif w == "roll":
            j, n = int(st.pop()), int(st.pop())
            if n > 0:
                part = st[-n:]
                j %= n
                st[-n:] = part[-j:] + part[:-j] if j else part
        else:
            raise ValueError(f"a function with the word {w}")
    return st


# ---------------------------------------------------------------------------------------------------------------
# colour spaces
# ---------------------------------------------------------------------------------------------------------------

class Space:
    """A colour space: ``rgb(v)`` turns an array of colours (n x self.n, in the ranges of the space) into n x 3 (0..255)."""

    def __init__(self, kind: str, n: int, rgb, first=None, ranges=None):
        self.kind, self.n, self.rgb = kind, n, rgb
        self.first = first if first is not None else [0.0] * n                    # the colour it starts with
        self.ranges = ranges if ranges is not None else [(0.0, 1.0)] * n          # of the samples of a picture

    def hex(self, values) -> str:
        v = [float(x) for x in values][-self.n:]
        if len(v) != self.n:
            raise ValueError("a colour with the wrong number of values")
        return hex_of(*self.rgb(np.array([v]))[0])


def _cmyk_rgb(v):
    v = np.clip(v, 0.0, 1.0)
    return np.stack(cmyk(v[:, 0], v[:, 1], v[:, 2], v[:, 3]), axis=1)


GREY = Space("grey", 1, lambda v: np.repeat(np.clip(v, 0, 1) * 255.0, 3, axis=1))
RGB = Space("rgb", 3, lambda v: np.clip(v, 0, 1) * 255.0)
CMYK = Space("cmyk", 4, _cmyk_rgb, [0.0, 0.0, 0.0, 1.0])
_DEVICE = {"DeviceGray": GREY, "G": GREY, "CalGray": GREY, "DeviceRGB": RGB, "RGB": RGB, "CalRGB": RGB, "DeviceCMYK": CMYK,
           "CMYK": CMYK, "CalCMYK": CMYK}


def space(doc, v, resources: dict, depth: int = 0) -> Space:
    """The colour space ``v`` (a name, or a list with its values)."""
    if depth > 8:
        raise ValueError("colour spaces within colour spaces")
    v = doc.get(v)
    if isinstance(v, _p.Name):
        named = doc.info(resources.get("ColorSpace")).get(v)
        if v in _DEVICE:
            return _DEVICE[v]
        if v == "Pattern":
            return Space("pattern", 0, None)
        if named is None:
            raise ValueError(f"the colour space {v} is not there")
        return space(doc, named, resources, depth + 1)
    if not isinstance(v, list) or not v:
        raise ValueError("a colour space of an unknown kind")
    kind = doc.get(v[0])
    if len(v) == 1 or kind in ("CalGray", "CalRGB"):
        return space(doc, kind, resources, depth + 1)
    if kind == "ICCBased":
        st = doc.get(v[1])
        n = doc.get(st.info.get("N")) if isinstance(st, _p.Stream) else None
        if n == 3 and b"Lab " in st.decoded()[12:24]:
            return _lab([-128, 127, -128, 127])
        if n in (1, 3, 4):
            return {1: GREY, 3: RGB, 4: CMYK}[n]
        raise ValueError("a colour profile of an unknown kind")
    if kind == "Lab":
        return _lab(_numbers([doc.get(x) for x in doc.get(doc.info(v[1]).get("Range")) or []]) or [-100, 100, -100, 100])
    if kind == "Pattern":
        return Space("pattern", 0, space(doc, v[1], resources, depth + 1))
    if kind in ("Indexed", "I"):
        base = space(doc, v[1], resources, depth + 1)
        top = int(doc.get(v[2]))
        t = doc.get(v[3])
        t = t.decoded() if isinstance(t, _p.Stream) else bytes(t)
        n = min(top + 1, len(t) // base.n)
        a = np.frombuffer(t, np.uint8, n * base.n).reshape(n, base.n) / 255.0
        lo = np.array([r[0] for r in base.ranges])
        hi = np.array([r[1] for r in base.ranges])
        table = base.rgb(lo + a * (hi - lo))
        s = Space("indexed", 1, lambda q: table[np.clip(np.rint(q[:, 0]).astype(int), 0, n - 1)])
        s.table = np.clip(np.rint(table), 0, 255).astype(np.uint8)
        return s
    if kind in ("Separation", "DeviceN"):
        names = doc.get(v[1])
        names = [doc.get(x) for x in names] if isinstance(names, list) else [names]
        n = len(names)
        if names == ["All"]:
            return Space("ink", 1, lambda q: np.repeat((1 - np.clip(q, 0, 1)) * 255.0, 3, axis=1), [1.0])
        alt, f = space(doc, v[2], resources, depth + 1), Function(doc, v[3])
        s = Space("ink", n, lambda q: alt.rgb(f(q)), [1.0] * n)
        s.nothing = all(x == "None" for x in names)
        return s
    raise ValueError(f"the colour space {kind} is not known")


def _lab(r) -> Space:
    def rgb(v):
        from .cdr_style import lab_rgb
        return lab_rgb(v)
    return Space("lab", 3, rgb, ranges=[(0.0, 100.0), (r[0], r[1]), (r[2], r[3])])


# ---------------------------------------------------------------------------------------------------------------
# gradients
# ---------------------------------------------------------------------------------------------------------------

def shading(doc, v, resources: dict, m, box) -> tuple[str | None, bool]:
    """The fill that a shading makes in the box ``x0, y0, x1, y1`` (mm): ``(fill, whether it is exact)``; ``m``: from the
    shading to mm."""
    v = doc.get(v)
    info = v.info if isinstance(v, _p.Stream) else doc.info(v)
    cs = space(doc, info.get("ColorSpace") or info.get("CS"), resources)
    kind = doc.get(info.get("ShadingType"))
    if kind not in (2, 3):
        if isinstance(v, _p.Stream) and kind in (4, 5, 6, 7):          # a mesh: the colour of its middle is what is known
            return "#808080", False
        return None, False
    f = Function(doc, info.get("Function"))
    c = _numbers([doc.get(x) for x in doc.get(info.get("Coords"))])
    t0, t1 = (_numbers([doc.get(x) for x in doc.get(info.get("Domain")) or []]) or [0.0, 1.0])[:2]
    a, b, cc, d, e, g = m
    T = lambda x, y: (a * x + cc * y + e, b * x + d * y + g)          # noqa: E731
    x0, y0, x1, y1 = box
    w, h = max(x1 - x0, 1e-9), max(y1 - y0, 1e-9)
    at = np.linspace(0.0, 1.0, 33)
    if kind == 2:
        p, q = T(c[0], c[1]), T(c[2], c[3])
        # the colour lines stand square on the axis in the space of the shading; after a skew they do not, quite
        nx, ny = q[0] - p[0], q[1] - p[1]
        L = math.hypot(nx, ny)
        if L < 1e-9:
            return None, False
        ux, uy = nx / L, ny / L
        mid, r = ((x0 + x1) / 2, (y0 + y1) / 2), abs(ux) * w / 2 + abs(uy) * h / 2
        s0 = (mid[0] - p[0]) * ux + (mid[1] - p[1]) * uy
        t = (s0 - r + 2 * r * at) / L
        kind_, place = "linear", (round(math.degrees(math.atan2(uy, ux)) % 360, 3),)
    else:
        k = math.sqrt(abs(a * d - b * cc))
        big = c[5] >= c[2]
        p = T(c[3], c[4]) if big else T(c[0], c[1])
        r0, r1 = c[2] * k, c[5] * k
        if abs(r1 - r0) < 1e-9:
            return None, False
        t = (at * math.hypot(w, h) / 2 - r0) / (r1 - r0)
        kind_, place = "radial", (round((p[0] - x0) / w, 5), round((p[1] - y0) / h, 5))
    t = np.clip(t, 0.0, 1.0)
    rgb = cs.rgb(f((t0 + t * (t1 - t0))[:, None]))
    # as few stops as show the same: those a straight line between their neighbours already gives are left out
    keep = [0]
    i = 0
    while i < len(at) - 1:
        j = len(at) - 1
        while j > i + 1:
            z = (at[i + 1:j] - at[i]) / (at[j] - at[i])
            if np.abs(rgb[i] + z[:, None] * (rgb[j] - rgb[i]) - rgb[i + 1:j]).max() <= 2.0:
                break
            j -= 1
        keep.append(j)
        i = j
    stops = [(round(float(at[i]), 5), hex_of(*rgb[i])) for i in keep]
    if len({s[1] for s in stops}) == 1:
        return stops[0][1], True
    return Gradient(kind_, place, stops).text(), True


# ---------------------------------------------------------------------------------------------------------------
# pictures
# ---------------------------------------------------------------------------------------------------------------

class Foreign(Exception):
    """A picture packed in a way that is not read here."""


_SHORT = {"W": "Width", "H": "Height", "BPC": "BitsPerComponent", "CS": "ColorSpace", "D": "Decode", "F": "Filter",
          "DP": "DecodeParms", "IM": "ImageMask", "I": "Interpolate"}


def _samples(raw: bytes, w: int, h: int, n: int, bits: int) -> np.ndarray:
    """The samples of a picture: h x w x n, as they are (0 .. 2^bits - 1)."""
    stride = (w * n * bits + 7) // 8
    need = stride * h
    if len(raw) < need:
        raw = raw + b"\0" * (need - len(raw))
    a = np.frombuffer(raw, np.uint8, need).reshape(h, stride)
    if bits == 8:
        return a[:, :w * n].reshape(h, w, n)
    if bits == 16:
        return a[:, ::2][:, :w * n].reshape(h, w, n)             # (the upper half is all a screen shows)
    if bits == 1:
        return np.unpackbits(a, axis=1)[:, :w * n].reshape(h, w, n)
    b = np.unpackbits(a, axis=1)[:, :w * n * bits].reshape(h, w * n, bits)
    return (b @ (1 << np.arange(bits - 1, -1, -1))).astype(np.uint8).reshape(h, w, n)


def picture(doc, v, resources: dict, paint: str, alpha: float = 1.0) -> Picture | None:
    """The picture of an image object. ``paint``: the colour a stencil is painted with."""
    info = {_SHORT.get(k, k): x for k, x in v.info.items()}
    w, h = int(doc.get(info.get("Width"))), int(doc.get(info.get("Height")))
    if w <= 0 or h <= 0 or w * h > MAX_PIXELS:
        raise ValueError("a picture without a size")
    filters = doc.get(info.get("Filter"))
    filters = [doc.get(f) for f in filters] if isinstance(filters, list) else [filters] if filters is not None else []
    parms = doc.get(info.get("DecodeParms"))
    parms = [doc.info(p) for p in parms] if isinstance(parms, list) else [doc.info(parms)] * len(filters)
    if set(filters) & FOREIGN:
        raise Foreign(str(filters[-1]))
    dec = _numbers([doc.get(x) for x in doc.get(info.get("Decode")) or []])
    stencil = bool(doc.get(info.get("ImageMask")))
    solid = _solid(doc, info, w, h)
    if filters and filters[-1] in ("DCTDecode", "DCT"):
        data = _p.decode(v.raw, filters[:-1], parms[:-1])
        size = file_size(data)
        if size is None:
            raise ValueError("a photo that is not whole")
        n = _jpeg_channels(data)
        turned = bool(dec) and dec[0] > dec[1]
        if solid is None and alpha < 1.0:
            solid = np.full((1, 1), 255, np.uint8)
        if solid is not None and alpha < 1.0:
            solid = (solid * alpha).astype(np.uint8)
        return Picture(data, size[0], size[1], None, png(solid) if solid is not None else b"",
                       ("" if turned else "plain") if n == 4 else ("turned" if turned else ""))
    raw = _p.decode(v.raw, filters, parms)
    if stencil:
        a = _samples(raw, w, h, 1, 1)[:, :, 0]
        on = (a if dec and dec[0] > dec[1] else 1 - a).astype(np.uint8)
        c = np.empty((h, w, 4), np.uint8)
        from ..core.colour import rgb_of
        c[:, :, :3] = rgb_of(paint)
        c[:, :, 3] = on * int(round(255 * alpha))
        return Picture(png(c), w, h)
    bits = int(doc.get(info.get("BitsPerComponent")) or 8)
    cs = space(doc, info.get("ColorSpace"), resources)
    a = _samples(raw, w, h, cs.n, bits)
    top = (1 << min(bits, 8)) - 1
    mask = doc.get(info.get("Mask"))
    if isinstance(mask, list) and len(mask) >= 2 * cs.n:            # (the samples in these ranges are left open)
        lim = [int(doc.get(x)) >> (8 if bits == 16 else 0) for x in mask]
        hit = np.ones((h, w), bool)
        for i in range(cs.n):
            hit &= (a[:, :, i] >= lim[2 * i]) & (a[:, :, i] <= lim[2 * i + 1])
        solid = np.where(hit, 0, 255).astype(np.uint8)
    plain = not dec or dec == [x for r in cs.ranges for x in r]
    if cs.kind == "indexed":
        idx = a[:, :, 0].astype(int)
        if dec and dec[0] > dec[1]:
            idx = top - idx
        rgb = cs.table[np.minimum(idx, len(cs.table) - 1)]
    elif cs.kind in ("grey", "rgb", "cmyk"):
        b = a if top == 255 else (a * (255 // top)).astype(np.uint8)
        if not plain and dec[0] > dec[1]:
            b = 255 - b
        rgb = b[:, :, 0] if cs.kind == "grey" else b if cs.kind == "rgb" else cmyk_pixels(b)
    else:
        lo = np.array([r[0] for r in cs.ranges] if plain else dec[::2])
        hi = np.array([r[1] for r in cs.ranges] if plain else dec[1::2])
        flat = a.reshape(-1, cs.n)
        if cs.n == 1:
            table = cs.rgb(lo + np.arange(top + 1)[:, None] / top * (hi - lo))
            rgb = np.clip(np.rint(table), 0, 255).astype(np.uint8)[flat[:, 0]].reshape(h, w, 3)
        else:
            some, back = np.unique(flat, axis=0, return_inverse=True)
            table = np.vstack([cs.rgb(lo + some[i:i + 65536] / top * (hi - lo)) for i in range(0, len(some), 65536)])
            rgb = np.clip(np.rint(table), 0, 255).astype(np.uint8)[np.ravel(back)].reshape(h, w, 3)
    if solid is None and alpha < 1.0:
        solid = np.full((h, w), 255, np.uint8)
    if solid is not None:
        solid = (solid * alpha).astype(np.uint8) if alpha < 1.0 else solid
        if solid.shape != (h, w):
            return Picture(png(rgb), w, h, None, png(solid))
        rgb = rgb if rgb.ndim == 3 else np.repeat(rgb[:, :, None], 3, axis=2)
        return Picture(png(np.dstack([rgb, solid])), w, h)
    return Picture(png(rgb), w, h)


def _solid(doc, info: dict, w: int, h: int) -> np.ndarray | None:
    """How solid the spots of a picture are (its soft mask, or its stencil): rows of 0..255, or nothing."""
    for key in ("SMask", "Mask"):
        m = doc.get(info.get(key))
        if not isinstance(m, _p.Stream):
            continue
        mi = {_SHORT.get(k, k): x for k, x in m.info.items()}
        mw, mh = int(doc.get(mi.get("Width"))), int(doc.get(mi.get("Height")))
        if mw <= 0 or mh <= 0 or mw * mh > MAX_PIXELS:
            continue
        try:
            raw = m.decoded()
        except _p.UnsupportedFilter:
            raise Foreign("a mask") from None
        bits = 1 if key == "Mask" else int(doc.get(mi.get("BitsPerComponent")) or 8)
        a = _samples(raw, mw, mh, 1, bits)[:, :, 0]
        top = (1 << min(bits, 8)) - 1
        a = (a * (255 // top)).astype(np.uint8) if top != 255 else a
        dec = _numbers([doc.get(x) for x in doc.get(mi.get("Decode")) or []])
        if bool(dec and dec[0] > dec[1]) != (key == "Mask"):
            a = 255 - a
        return a if a.min() < 255 else None
    return None


def _jpeg_channels(data: bytes) -> int:
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        m = data[i + 1]
        if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
            return data[i + 9]
        i += 1 if m == 0xFF else 2 if m == 1 or 0xD0 <= m <= 0xD9 else 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return 3
