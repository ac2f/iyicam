"""Small programmatically drawn toolbar icons (no external image files needed)."""
from __future__ import annotations

import math
import re

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF

from . import glyphs, theme

S = 24


def _ink() -> QColor:
    return QColor(theme.get().icon)


def _icon(draw) -> QIcon:
    """An icon in the colour of the theme, drawn twice as large for sharp lines on high resolution screens."""
    pm = QPixmap(S * 2, S * 2)
    pm.setDevicePixelRatio(2.0)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(_ink(), 1.7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    draw(p)
    p.end()
    return QIcon(pm)


def _select(p):
    p.setBrush(_ink())
    p.drawPolygon(QPolygonF([QPointF(6, 3), QPointF(6, 19), QPointF(10, 15), QPointF(13, 21), QPointF(15, 20),
                             QPointF(12, 14), QPointF(18, 14)]))


def _nodes(p):
    path = QPainterPath(QPointF(3, 19))
    path.cubicTo(6, 4, 16, 22, 21, 5)
    p.drawPath(path)
    p.setBrush(QColor(theme.get().field))
    for x, y in ((3, 19), (12, 13), (21, 5)):
        p.drawRect(QRectF(x - 2.5, y - 2.5, 5, 5))


def _polyline(p):
    p.drawPolyline(QPolygonF([QPointF(3, 20), QPointF(8, 6), QPointF(14, 16), QPointF(21, 4)]))


def _line(p):
    p.drawLine(QPointF(4, 20), QPointF(20, 4))


def _rect(p):
    p.drawRect(QRectF(4, 6, 16, 12))


def _circle(p):
    p.drawEllipse(QPointF(12, 12), 8, 8)


def _ellipse(p):
    p.drawEllipse(QPointF(12, 12), 9, 5.5)


def _polygon(p):
    p.drawPolygon(QPolygonF([QPointF(12 + 8 * math.cos(a), 12 + 8 * math.sin(a))
                             for a in [math.pi / 2 + k * math.pi / 3 for k in range(6)]]))


def _star(p):
    pts = []
    for k in range(10):
        r = 9 if k % 2 == 0 else 4
        a = -math.pi / 2 + k * math.pi / 5
        pts.append(QPointF(12 + r * math.cos(a), 12 + r * math.sin(a)))
    p.drawPolygon(QPolygonF(pts))


def _arc(p):
    p.drawArc(QRectF(4, 6, 16, 16), 20 * 16, 140 * 16)


def _text(p):
    f = p.font()
    f.setPixelSize(17)
    f.setBold(True)
    p.setFont(f)
    p.drawText(QRectF(0, 0, S, S), Qt.AlignCenter, "A")


def _measure(p):
    p.drawLine(QPointF(3, 17), QPointF(21, 7))
    for t in (0.0, 0.33, 0.66, 1.0):
        x, y = 3 + 18 * t, 17 - 10 * t
        p.drawLine(QPointF(x, y), QPointF(x + 2, y + 3.5))


def _trim(p):
    p.drawLine(QPointF(4, 18), QPointF(20, 18))
    p.drawLine(QPointF(9, 4), QPointF(15, 21))
    p.setPen(QPen(QColor(theme.get().danger), 1.7, Qt.DashLine))
    p.drawLine(QPointF(15, 18), QPointF(20, 18))


def _start(p):
    p.drawRoundedRect(QRectF(4, 6, 16, 12), 3, 3)
    p.setBrush(QColor(theme.get().danger))
    p.setPen(QPen(QColor(theme.get().danger), 1.2))
    p.drawEllipse(QPointF(12, 6), 2.6, 2.6)
    p.drawPolygon(QPolygonF([QPointF(15, 3.5), QPointF(19, 6), QPointF(15, 8.5)]))


def _zoom(p):
    p.drawEllipse(QPointF(10, 10), 6, 6)
    p.drawLine(QPointF(14.5, 14.5), QPointF(20, 20))


def _new(p):
    p.drawPolyline(QPolygonF([QPointF(13, 3.5), QPointF(6, 3.5), QPointF(6, 20.5), QPointF(18, 20.5),
                              QPointF(18, 8.5), QPointF(13, 3.5), QPointF(13, 8.5), QPointF(18, 8.5)]))
    p.drawLine(QPointF(12, 12), QPointF(12, 17))
    p.drawLine(QPointF(9.5, 14.5), QPointF(14.5, 14.5))


def _open(p):
    p.drawPolyline(QPolygonF([QPointF(3.5, 18.5), QPointF(3.5, 6), QPointF(9, 6), QPointF(11, 8.5), QPointF(18, 8.5),
                              QPointF(18, 11)]))
    p.drawPolyline(QPolygonF([QPointF(3.5, 18.5), QPointF(7, 11), QPointF(21, 11), QPointF(17.5, 18.5),
                              QPointF(3.5, 18.5)]))


def _save(p):
    p.drawRoundedRect(QRectF(4, 4, 16, 16), 2.5, 2.5)
    p.drawRect(QRectF(8, 4, 8, 5))
    p.drawRect(QRectF(7.5, 13, 9, 7))


def _undo(p):
    path = QPainterPath(QPointF(19, 18.5))
    path.cubicTo(19, 11.5, 13.5, 9.5, 6.5, 10.5)
    p.drawPath(path)
    p.drawPolyline(QPolygonF([QPointF(10.5, 5.5), QPointF(5.5, 10.6), QPointF(10.5, 15.2)]))


def _redo(p):
    path = QPainterPath(QPointF(5, 18.5))
    path.cubicTo(5, 11.5, 10.5, 9.5, 17.5, 10.5)
    p.drawPath(path)
    p.drawPolyline(QPolygonF([QPointF(13.5, 5.5), QPointF(18.5, 10.6), QPointF(13.5, 15.2)]))


def _fit(p):
    for sx, sy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
        x, y = 12 - sx * 8, 12 - sy * 8
        p.drawPolyline(QPolygonF([QPointF(x + sx * 4.5, y), QPointF(x, y), QPointF(x, y + sy * 4.5)]))
    p.drawRect(QRectF(9, 9, 6, 6))


def _nest(p):
    for r in (QRectF(4, 4, 9, 7), QRectF(15, 4, 5, 7), QRectF(4, 13, 5, 7), QRectF(11, 13, 9, 7)):
        p.drawRoundedRect(r, 1.5, 1.5)


def _toolpath(p):
    p.drawRoundedRect(QRectF(3.5, 5.5, 17, 13), 3, 3)
    p.setPen(QPen(QColor(theme.get().accent), 1.7, Qt.DashLine, Qt.RoundCap, Qt.RoundJoin))
    p.drawRoundedRect(QRectF(7, 9, 10, 6), 1.5, 1.5)


def _material(p):
    """A slab seen from the side with the safe Z line and the tool above it."""
    p.drawRect(QRectF(3.5, 14, 17, 6))
    p.setPen(QPen(QColor(theme.get().accent), 1.6, Qt.DashLine, Qt.RoundCap, Qt.RoundJoin))
    p.drawLine(QPointF(3.5, 6), QPointF(20.5, 6))
    p.setPen(QPen(_ink(), 1.7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.drawLine(QPointF(12, 6), QPointF(12, 12))
    p.drawPolyline(QPolygonF([QPointF(9.5, 9.5), QPointF(12, 12.5), QPointF(14.5, 9.5)]))


def _cutorder(p):
    """Three cuts in a row with the route between them and the arrow of the direction."""
    for x in (3.5, 10.5, 17.5):
        p.drawRoundedRect(QRectF(x, 13, 4, 7), 1, 1)
    p.setPen(QPen(QColor(theme.get().accent), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.drawPolyline(QPolygonF([QPointF(5.5, 10), QPointF(5.5, 5), QPointF(12.5, 5), QPointF(12.5, 10)]))
    p.drawPolyline(QPolygonF([QPointF(12.5, 5), QPointF(19.5, 5), QPointF(19.5, 10)]))
    p.setBrush(QColor(theme.get().accent))
    p.drawPolygon(QPolygonF([QPointF(19.5, 11.5), QPointF(17.8, 8.5), QPointF(21.2, 8.5)]))


def _recalc(p):
    p.drawArc(QRectF(4.5, 4.5, 15, 15), 40 * 16, 270 * 16)
    p.setBrush(_ink())
    p.drawPolygon(QPolygonF([QPointF(18.5, 3.5), QPointF(20.5, 9.5), QPointF(14.5, 8.5)]))


def _simulate(p):
    p.drawEllipse(QPointF(12, 12), 9, 9)
    p.setBrush(_ink())
    p.drawPolygon(QPolygonF([QPointF(10, 8), QPointF(16, 12), QPointF(10, 16)]))


def _gcode(p):
    p.drawPolyline(QPolygonF([QPointF(13, 3.5), QPointF(6, 3.5), QPointF(6, 20.5), QPointF(18, 20.5),
                              QPointF(18, 8.5), QPointF(13, 3.5), QPointF(13, 8.5), QPointF(18, 8.5)]))
    f = p.font()
    f.setPixelSize(8)
    f.setBold(True)
    p.setFont(f)
    p.drawText(QRectF(6, 10, 12, 10), Qt.AlignCenter, "G")


TOOL_ICONS = {"select": _select, "nodes": _nodes, "polyline": _polyline, "line": _line, "rectangle": _rect,
              "circle": _circle, "ellipse": _ellipse, "polygon": _polygon, "star": _star, "arc": _arc,
              "text": _text, "measure": _measure, "trim": _trim, "start": _start, "zoom": _zoom,
              "new": _new, "open": _open, "save": _save, "undo": _undo, "redo": _redo, "fit": _fit, "nest": _nest,
              "toolpath": _toolpath, "material": _material, "cutorder": _cutorder, "recalculate": _recalc, "simulate": _simulate, "gcode": _gcode}


def icon(name: str) -> QIcon:
    fn = TOOL_ICONS.get(name)
    return _icon(fn) if fn else QIcon()


# -- the icons of the menus and commands (drawn from the texts of ``glyphs``) ----------------------------------------------

_PATHS: dict[str, QPainterPath] = {}
_MADE: dict[tuple[str, str], QIcon] = {}
_TOKEN = re.compile(r"[A-Za-z]|-?\d+(?:\.\d+)?")


def glyph_path(text: str) -> QPainterPath:
    """The path of one layer of a glyph."""
    path = _PATHS.get(text)
    if path is not None:
        return path
    path = QPainterPath()
    path.setFillRule(Qt.OddEvenFill)
    t = _TOKEN.findall(text)
    i, cmd = 0, ""
    size = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "Q": 4, "O": 3, "E": 4, "R": 4, "Z": 0}
    while i < len(t):
        if t[i].isalpha():
            cmd = t[i]
            i += 1
        n = size[cmd]
        v = [float(x) for x in t[i:i + n]]
        i += n
        at = path.currentPosition()
        if cmd == "M":
            path.moveTo(*v)
            cmd = "L"
        elif cmd == "L":
            path.lineTo(*v)
        elif cmd == "H":
            path.lineTo(v[0], at.y())
        elif cmd == "V":
            path.lineTo(at.x(), v[0])
        elif cmd == "C":
            path.cubicTo(*v)
        elif cmd == "Q":
            path.quadTo(*v)
        elif cmd == "O":
            path.addEllipse(QPointF(v[0], v[1]), v[2], v[2])
        elif cmd == "E":
            path.addEllipse(QPointF(v[0], v[1]), v[2], v[3])
        elif cmd == "R":
            path.addRect(QRectF(*v))
        else:
            path.closeSubpath()
    _PATHS[text] = path
    return path


def _paint_glyph(p: QPainter, text: str) -> None:
    th = theme.get()
    colours = {"i": th.icon, "a": th.accent, "d": th.danger}
    for layer in text.split(";"):
        how, _, what = layer.partition(":")
        path = glyph_path(what)
        kind = how[0]
        line = QPen(QColor(colours.get(kind.lower(), th.icon)), 1.6, Qt.DashLine if how.endswith("-") else Qt.SolidLine,
                    Qt.RoundCap, Qt.RoundJoin)
        if how.endswith("-"):
            line.setDashPattern([2.0, 2.0])
        if kind in "sS":
            p.fillPath(path, QColor(th.panel if how == "S2" else th.accent_soft))
            if kind == "s":
                p.strokePath(path, line)
        elif kind.isupper():
            p.fillPath(path, QColor(colours[kind.lower()]))
        else:
            p.strokePath(path, line)


def glyph(name: str) -> QIcon:
    """An icon of ``glyphs.G`` in the colours of the theme (made once for each theme)."""
    text = glyphs.G.get(name)
    if text is None:
        return QIcon()
    key = (name, theme.get().name)
    made = _MADE.get(key)
    if made is None:
        made = _MADE[key] = _icon(lambda p: _paint_glyph(p, text))
    return made


def command_icon(cid: str) -> QIcon:
    """The icon of a command (one of a plugin that has none: a piece of a puzzle)."""
    return glyph(glyphs.COMMANDS.get(cid, "plugin"))


def text_glyph(text: str) -> str:
    """The glyph for the text of a menu item ("" when there is none)."""
    t = text.split("\t")[0].replace("&&", "\0").replace("&", "").replace("\0", "&").strip()
    t = t.rstrip(".").strip() if not t.endswith("...)") else t
    name = glyphs.TEXTS.get(t)
    if name is None:
        # (texts that go on with a name: "Undo Move", "Rename the group Letters")
        best = max((k for k in glyphs.TEXTS if t.startswith(k + " ")), key=len, default="")
        name = glyphs.TEXTS.get(best, "")
    return name


def decorate(menu) -> None:
    """Give every item of a menu (and of its sub menus) its icon. One that is switched on and off keeps its tick, one that
    has an icon already keeps it, unless it was put there by this."""
    for a in menu.actions():
        if a.isSeparator():
            continue
        if a.isCheckable() and a.menu() is None:
            continue
        name = a.property("iyicam_icon")
        if name is None:
            if not a.icon().isNull():
                if a.menu() is not None:
                    decorate(a.menu())
                continue
            cid = a.property("iyicam_command")
            name = glyphs.COMMANDS.get(cid, "plugin") if cid else text_glyph(a.text())
            if not name:
                name = ""
            a.setProperty("iyicam_icon", name)
        if name:
            a.setIcon(glyph(name))
        if a.menu() is not None:
            decorate(a.menu())
