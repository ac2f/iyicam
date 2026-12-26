"""Colours of the drawing: what a vector is filled and outlined with, CMYK to the screen, fills that run from one colour to
another.

A fill is a text: ``#rrggbb``, or ``linear(angle; #rrggbb 0, #rrggbb 1)`` / ``radial(x, y; #rrggbb 0, #rrggbb 1)``: the angle
in degrees counter-clockwise (0: the first colour on the left), ``x, y`` the centre in the box of the vector (0.5, 0.5 the
middle), then the colours with where they are (0..1). Text, so that it is kept in the project, copied and compared like any
other value."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

NONE = "none"                                   # a stroke that is not drawn (no stroke of its own: the colour of the layer)

_HEX = re.compile(r"#[0-9a-fA-F]{6}$")
_GRADIENT = re.compile(r"(linear|radial)\(([^;]*);(.*)\)$")


def hex_of(r: float, g: float, b: float) -> str:
    """0..255 each."""
    return "#%02x%02x%02x" % tuple(int(min(255, max(0, round(v)))) for v in (r, g, b))


def rgb_of(colour: str) -> tuple[int, int, int]:
    c = (colour or "").lstrip("#")
    try:
        return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    except ValueError:
        return 0, 0, 0


def is_hex(v) -> bool:
    return isinstance(v, str) and bool(_HEX.match(v))


# What a screen shows for the inks printed over each other on coated paper: (cyan, magenta, yellow, black), each on or off.
# The full inks and their pairs are what CorelDRAW X5 to 2024 shows (measured in the previews it keeps in its files); the
# rest, and how fast each ink covers the paper, follow the European coated-paper standard within a few steps of 255.
_INKS = {
    (0, 0, 0, 0): (255, 255, 255), (0, 0, 0, 1): (43, 42, 41), (0, 0, 1, 0): (255, 237, 0), (0, 0, 1, 1): (37, 24, 0),
    (0, 1, 0, 0): (229, 9, 127), (0, 1, 0, 1): (39, 0, 0), (0, 1, 1, 0): (227, 30, 36), (0, 1, 1, 1): (35, 0, 0),
    (1, 0, 0, 0): (0, 160, 227), (1, 0, 0, 1): (0, 0, 20), (1, 0, 1, 0): (0, 152, 70), (1, 0, 1, 1): (0, 19, 0),
    (1, 1, 0, 0): (57, 49, 133), (1, 1, 0, 1): (3, 0, 26), (1, 1, 1, 0): (51, 40, 39), (1, 1, 1, 1): (25, 20, 2)}
_COVER = ((1.432, 1.019, 1.449), (1.357, 1.076, 1.054), (0.286, 0.835, 1.091), (1.28, 1.02, 1.03))   # of c, m, y, k in r, g, b
_SPREAD = (1.434, 0.81, 0.839)                  # (the light that spreads in the paper between the dots)


def cmyk(c, m, y, k):
    """CMYK (0..1 each; numbers or numpy arrays) as a screen shows print colours: ``(r, g, b)`` 0..255.

    The plain formula (1 - c)(1 - k) makes colours far more glaring than CorelDRAW, Illustrator and Acrobat show them."""
    out = []
    for i in range(3):
        n = _SPREAD[i]
        # from all sixteen overprints: first with or without black, then yellow, magenta, cyan
        level = [(_INKS[a, b, d, 0][i] ** (1 / n), _INKS[a, b, d, 1][i] ** (1 / n))
                 for a in (0, 1) for b in (0, 1) for d in (0, 1)]
        for ink, cover in ((k, _COVER[3][i]), (y, _COVER[2][i]), (m, _COVER[1][i]), (c, _COVER[0][i])):
            q = ink ** cover
            level = [a + (b - a) * q for a, b in level]
            level = list(zip(level[::2], level[1::2])) if len(level) > 1 else level
        out.append(level[0] ** n)
    return tuple(out)


def cmyk_pixels(px):
    """The pixels of a CMYK photo (``... x 4``, 0..255) as RGB (``... x 3``, uint8)."""
    import numpy as np
    flat = px.reshape(-1, 4)
    res = np.empty((len(flat), 3), np.uint8)
    ink = np.arange(256) / 255.0
    for i in range(3):
        n = _SPREAD[i]
        cover = [(ink ** _COVER[j][i]).astype(np.float32) for j in range(4)]
        solid = [(_INKS[a, b, d, 0][i] ** (1 / n), _INKS[a, b, d, 1][i] ** (1 / n))
                 for a in (0, 1) for b in (0, 1) for d in (0, 1)]
        black = [(a + (b - a) * cover[3]).astype(np.float32) for a, b in solid]
        top = 255.0 ** (1 / n)
        back = np.clip(np.round((np.arange(4097) / 4096.0 * top) ** n), 0, 255).astype(np.uint8)
        for s in range(0, len(flat), 1 << 18):                 # (in pieces that stay in the cache of the processor)
            f = flat[s:s + (1 << 18)]
            level = [t[f[:, 3]] for t in black]
            for j in (2, 1, 0):
                q = cover[j][f[:, j]]
                level = [a + (b - a) * q for a, b in zip(level[::2], level[1::2])]
            res[s:s + len(f), i] = back[np.clip(level[0] * (4096 / top), 0, 4096).astype(np.int32)]
    return res.reshape(px.shape[:-1] + (3,))


def cmyk_hex(c: float, m: float, y: float, k: float) -> str:
    return hex_of(*cmyk(*(min(1.0, max(0.0, v)) for v in (c, m, y, k))))


@dataclass
class Gradient:
    kind: str                                   # linear | radial
    at: tuple[float, ...]                       # (angle,) or (x, y)
    stops: list[tuple[float, str]]              # (0..1, #rrggbb), in order

    def text(self) -> str:
        return (f"{self.kind}({', '.join(f'{v:g}' for v in self.at)}; "
                + ", ".join(f"{c} {p:g}" for p, c in self.stops) + ")")

    def middle(self) -> str:
        """The colour of the whole, for what can show only one."""
        tot = [0.0, 0.0, 0.0]
        w = 0.0
        for (p, a), (q, b) in zip(self.stops, self.stops[1:]):
            d = max(q - p, 0.0)
            for i, (u, v) in enumerate(zip(rgb_of(a), rgb_of(b))):
                tot[i] += d * (u + v) / 2
            w += d
        return hex_of(*(t / w for t in tot)) if w > 0 else self.stops[0][1]


def gradient(fill: str | None) -> Gradient | None:
    """The gradient a fill describes (None: it is one colour, or nothing)."""
    m = _GRADIENT.match(fill or "")
    if not m:
        return None
    try:
        at = tuple(float(v) for v in m.group(2).split(","))
        stops = []
        for s in m.group(3).split(","):
            c, p = s.split()
            if not is_hex(c):
                return None
            stops.append((min(1.0, max(0.0, float(p))), c))
    except ValueError:
        return None
    if len(stops) < 2 or len(at) != (1 if m.group(1) == "linear" else 2) or not all(map(math.isfinite, at)):
        return None
    return Gradient(m.group(1), at, sorted(stops, key=lambda s: s[0]))


def valid_fill(v) -> str | None:
    """A fill from a file: as it is when it is one, else None."""
    return v if is_hex(v) or (isinstance(v, str) and gradient(v)) else None


def one_colour(fill: str | None) -> str | None:
    g = gradient(fill)
    return g.middle() if g else fill


def turned(fill: str | None, T) -> str | None:
    """The fill of a vector that is transformed by ``T``: a linear gradient turns (or is mirrored) with it."""
    g = gradient(fill)
    if g is None or g.kind != "linear":
        return fill
    a = math.radians(g.at[0])
    o, p = T.apply((0.0, 0.0)), T.apply((math.cos(a), math.sin(a)))
    ang = math.degrees(math.atan2(p[1] - o[1], p[0] - o[0]))
    if abs((ang - g.at[0] + 180.0) % 360.0 - 180.0) < 1e-6:
        return fill
    g.at = (round(ang % 360.0, 4),)
    return g.text()
