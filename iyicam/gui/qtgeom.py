"""Conversions between iyiCAM geometry and Qt painter paths."""
from __future__ import annotations

import math
from typing import Iterable

from PySide6.QtGui import QFont, QFontMetricsF, QPainterPath

from ..cam.moves import ArcMove, DrillCycle, Feed, Rapid, Toolpath, arc_sweep
from ..core.geom import Arc, Bezier, Contour, Line, Segment, same


def add_contour(path: QPainterPath, c: Contour) -> None:
    if not c.segs:
        return
    path.moveTo(*c.start)
    for s in c.segs:
        if isinstance(s, Line):
            path.lineTo(*s.b)
        elif isinstance(s, Arc):
            for bz in s.to_beziers():
                path.cubicTo(bz.c1[0], bz.c1[1], bz.c2[0], bz.c2[1], bz.b[0], bz.b[1])
        elif isinstance(s, Bezier):
            path.cubicTo(s.c1[0], s.c1[1], s.c2[0], s.c2[1], s.b[0], s.b[1])
    if c.closed:
        path.closeSubpath()


def contours_path(contours: Iterable[Contour]) -> QPainterPath:
    p = QPainterPath()
    for c in contours:
        add_contour(p, c)
    return p


def toolpath_solid(tp: Toolpath) -> list[tuple[float, QPainterPath]]:
    """What the tool cuts, by depth (as ArtCAM draws a toolpath solid): ``[(z, path of the centre of the tool at that
    depth)]``, the cutting moves split where the depth changes (a ramp counts at its deepest end).  Drawn with a pen as
    wide as the tool, shallow first, the drawing shows the shape the tool leaves."""
    levels: dict[float, QPainterPath] = {}
    pos = None
    last_key = None
    for m in tp.moves:
        if isinstance(m, DrillCycle):
            path = levels.setdefault(round(m.z, 3), QPainterPath())
            path.moveTo(m.x, m.y)
            path.lineTo(m.x, m.y)
            pos, last_key = (m.x, m.y, m.r), None
            continue
        if not isinstance(m, (Rapid, Feed, ArcMove)):
            continue
        if pos is None or isinstance(m, Rapid):
            pos, last_key = (m.x, m.y, m.z), None
            continue
        key = round(min(pos[2], m.z), 3)
        path = levels.setdefault(key, QPainterPath())
        if key != last_key or path.elementCount() == 0 or path.currentPosition().x() != pos[0] \
                or path.currentPosition().y() != pos[1]:
            path.moveTo(pos[0], pos[1])
        if isinstance(m, ArcMove):
            sw = arc_sweep(pos[0], pos[1], m)
            r = math.hypot(pos[0] - m.cx, pos[1] - m.cy)
            if r < 1e-9 or abs(sw) < 1e-12:
                path.lineTo(m.x, m.y)
            else:
                a0 = math.atan2(pos[1] - m.cy, pos[0] - m.cx)
                n = max(1, math.ceil(abs(sw) / (math.pi / 2)))
                for i in range(n):
                    for bz in Arc.from_center((m.cx, m.cy), r, a0 + sw * i / n, sw / n).to_beziers():
                        path.cubicTo(bz.c1[0], bz.c1[1], bz.c2[0], bz.c2[1], bz.b[0], bz.b[1])
        else:
            path.lineTo(m.x, m.y)
        pos, last_key = (m.x, m.y, m.z), key
    return sorted(((z, p) for z, p in levels.items() if z < 0), key=lambda zp: -zp[0])


def solid_color(color: str, depth: float, deepest: float):
    """The colour of a cut ``depth`` deep: the toolpath's colour, light near the surface, full at ``deepest``."""
    from PySide6.QtGui import QColor
    c = QColor(color)
    t = 0.0 if deepest <= 0 else max(0.0, min(1.0, depth / deepest))
    k = 0.62 * (1.0 - t)                       # (how much white goes in)
    return QColor(round(c.red() + (255 - c.red()) * k), round(c.green() + (255 - c.green()) * k),
                  round(c.blue() + (255 - c.blue()) * k))


def toolpath_paths(tp: Toolpath) -> tuple[QPainterPath, QPainterPath, list[tuple[float, float]]]:
    """(cutting moves, rapid moves, drill points) in world coordinates."""
    feed, rapid = QPainterPath(), QPainterPath()
    drills: list[tuple[float, float]] = []
    pos = None
    for m in tp.moves:
        if isinstance(m, DrillCycle):
            drills.append((m.x, m.y))
            if pos is not None and (pos[0], pos[1]) != (m.x, m.y):
                rapid.moveTo(pos[0], pos[1])
                rapid.lineTo(m.x, m.y)
            pos = (m.x, m.y, m.r)
            continue
        if not isinstance(m, (Rapid, Feed, ArcMove)):
            continue
        if pos is None:
            pos = (m.x, m.y, m.z)
            continue
        if isinstance(m, Rapid):
            if (pos[0], pos[1]) != (m.x, m.y):
                rapid.moveTo(pos[0], pos[1])
                rapid.lineTo(m.x, m.y)
        else:
            if feed.currentPosition().x() != pos[0] or feed.currentPosition().y() != pos[1] or feed.elementCount() == 0:
                feed.moveTo(pos[0], pos[1])
            if isinstance(m, ArcMove):
                sw = arc_sweep(pos[0], pos[1], m)
                r = math.hypot(pos[0] - m.cx, pos[1] - m.cy)
                if r < 1e-9 or abs(sw) < 1e-12:
                    feed.lineTo(m.x, m.y)
                else:
                    a0 = math.atan2(pos[1] - m.cy, pos[0] - m.cx)
                    n = max(1, math.ceil(abs(sw) / (math.pi / 2)))
                    for i in range(n):
                        arc = Arc.from_center((m.cx, m.cy), r, a0 + sw * i / n, sw / n)
                        for bz in arc.to_beziers():
                            feed.cubicTo(bz.c1[0], bz.c1[1], bz.c2[0], bz.c2[1], bz.b[0], bz.b[1])
            else:
                feed.lineTo(m.x, m.y)
        pos = (m.x, m.y, m.z)
    return feed, rapid, drills


def path_to_contours(path: QPainterPath, flip_y: bool = True) -> list[Contour]:
    """Convert a (font) QPainterPath into closed contours; flips Y (Qt is Y-down)."""
    fy = -1.0 if flip_y else 1.0
    out: list[Contour] = []
    segs: list[Segment] = []
    cur = None
    i = 0
    n = path.elementCount()

    def flush():
        nonlocal segs
        if segs:
            if not same(segs[-1].b, segs[0].a, 1e-9):
                segs.append(Line(segs[-1].b, segs[0].a))
            out.append(Contour(segs, True))
        segs = []

    while i < n:
        e = path.elementAt(i)
        pt = (e.x, e.y * fy)
        if e.isMoveTo():
            flush()
            cur = pt
            i += 1
        elif e.isLineTo():
            if not same(cur, pt, 1e-9):
                segs.append(Line(cur, pt))
            cur = pt
            i += 1
        elif e.isCurveTo():
            c1 = pt
            e2, e3 = path.elementAt(i + 1), path.elementAt(i + 2)
            c2 = (e2.x, e2.y * fy)
            p = (e3.x, e3.y * fy)
            segs.append(Bezier(cur, c1, c2, p))
            cur = p
            i += 3
        else:
            i += 1
    flush()
    if flip_y:
        # flipping Y mirrors the winding; make outer contours counter-clockwise again
        out = [c.reversed() for c in out]
    return [c for c in out if len(c.segs) >= 2 and c.area() > 1e-9]


def image_to_gray(path: str):
    """Load an image as a 2D numpy array of grey values (transparent pixels become white)."""
    import numpy as np
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QPainter

    img = QImage(path)
    if img.isNull():
        raise ValueError(f"cannot read image {path}")
    flat = QImage(img.size(), QImage.Format_RGB32)
    flat.fill(Qt.white)
    p = QPainter(flat)
    p.drawImage(0, 0, img)
    p.end()
    g = flat.convertToFormat(QImage.Format_Grayscale8)
    w, h, bpl = g.width(), g.height(), g.bytesPerLine()
    arr = np.frombuffer(g.constBits(), dtype=np.uint8, count=bpl * h).reshape(h, bpl)[:, :w]
    return arr.astype(float)


_BUNDLED: list[bool] = []


def bundled_fonts() -> None:
    """The fonts that come with the program (DejaVu: those of the web app) are known to Qt too: a text in one of them
    has the same letters on every computer, also on one that does not have the font."""
    if _BUNDLED:
        return
    _BUNDLED.append(True)
    from pathlib import Path

    from PySide6.QtGui import QFontDatabase
    for f in sorted((Path(__file__).resolve().parent.parent / "core" / "fonts").glob("*.ttf")):
        QFontDatabase.addApplicationFont(str(f))


def _font(family: str, height: float, bold: bool, italic: bool, spacing: float) -> tuple[QFont, QFontMetricsF, float]:
    """Font at 100 pt plus the mm-per-font-unit factor giving capitals ``height`` mm tall."""
    bundled_fonts()
    font = QFont(family)
    font.setPointSizeF(100.0)
    font.setBold(bold)
    font.setItalic(italic)
    fm = QFontMetricsF(font)
    cap = fm.capHeight() or fm.ascent() * 0.7
    k = height / cap
    if spacing:
        font.setLetterSpacing(QFont.AbsoluteSpacing, spacing / k)
        fm = QFontMetricsF(font)
    return font, fm, k


def text_contours(text: str, family: str, height: float, bold: bool = False, italic: bool = False,
                  spacing: float = 0.0, line_spacing: float = 1.4, align: str = "left") -> list[Contour]:
    """Outline contours of ``text`` with capital letters ``height`` mm tall, baseline at y = 0."""
    from ..core.geom import Transform
    font, fm, k = _font(family, height, bold, italic, spacing)
    path = QPainterPath()
    lines = text.split("\n")
    widths = [fm.horizontalAdvance(l) for l in lines]
    wmax = max(widths) if widths else 0.0
    for i, (ln, w) in enumerate(zip(lines, widths)):
        dx = {"left": 0.0, "center": (wmax - w) / 2, "right": wmax - w}.get(align, 0.0)
        path.addText(dx, i * fm.height() * line_spacing / 1.2, font, ln)
    return [c.transformed(Transform.scale(k, k)) for c in path_to_contours(path, True)]


def text_on_curve(text: str, family: str, height: float, curve: Contour, bold: bool = False,
                  italic: bool = False, spacing: float = 0.0, offset: float = 0.0,
                  align: str = "center") -> list[Contour]:
    """Characters placed along ``curve``; ``offset`` moves the baseline to the left of the curve."""
    from ..core.geom import Transform
    font, fm, k = _font(family, height, bold, italic, 0.0)
    advances = [fm.horizontalAdvance(ch) * k + spacing for ch in text]
    total = sum(advances) - (spacing if text else 0.0)
    L = curve.length()
    s = {"start": 0.0, "center": (L - total) / 2, "end": L - total}.get(align, 0.0)
    if not curve.closed:
        s = max(0.0, s)
    out: list[Contour] = []
    for ch, adv in zip(text, advances):
        width = adv - spacing
        mid = s + width / 2
        if curve.closed:
            mid %= L
        if ch.strip():
            path = QPainterPath()
            path.addText(0, 0, font, ch)
            glyph = [c.transformed(Transform.scale(k, k)) for c in path_to_contours(path, True)]
            p = curve.point_at_length(min(max(mid, 0.0), L))
            t = curve.tangent_at_length(min(max(mid, 0.0), L))
            ang = math.atan2(t[1], t[0])
            base = (p[0] - t[1] * offset, p[1] + t[0] * offset)
            T = Transform.translate(*base) @ Transform.rotate(ang) @ Transform.translate(-width / 2, 0.0)
            out += [c.transformed(T) for c in glyph]
        s += adv
    return out
