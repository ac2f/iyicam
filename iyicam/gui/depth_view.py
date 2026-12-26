"""The toolpath being set, seen from the side and moving: the material as thick as it is, the safe Z and the clearance, the
passes, how the tool goes in.  It is the real calculation on a small shape (cam/sample.py), made again when a setting changes."""
from __future__ import annotations

import math

import numpy as np
from PySide6.QtCore import QElapsedTimer, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

from ..cam.sample import CUT, MOST_PASSES, PLUNGE, RAPID, WAIT, Sample, sample
from ..i18n import tr

COLUMNS = 320
SPEED = 170.0            # pixels a second the tool cuts at (a rapid move: RAPID_X times that)
RAPID_X, BEHIND_X = 2.4, 4.0
LONGEST, HOLD = 16.0, 1.3        # seconds: a round is never longer; the finished cut is shown this long


class DepthView(QWidget):
    """``source()`` -> ``(op id, params, tool, thickness, safe Z, clearance)`` in millimetres."""

    def __init__(self, source, units, parent=None):
        super().__init__(parent)
        self.source, self.units = source, units
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(190)
        self.setToolTip("How the tool goes down and cuts, from the side: calculated with these settings on a small shape "
                        "(heights and lengths are not in proportion). Click: stop and go on")
        self.data: Sample | None = None
        self.thickness = self.safe_z = 1.0
        self.clearance = 0.0
        self.paused = False
        self.at = 0.0                          # seconds since the round began
        self._times = np.zeros(1)
        self._floor = np.zeros(COLUMNS)
        self._done = 0                         # the points whose cut is in ``_floor``
        self._late = QTimer(self, singleShot=True, interval=150)
        self._late.timeout.connect(self.calculate)
        self._tick = QTimer(self, interval=33)
        self._tick.timeout.connect(self._step)
        self._clock = QElapsedTimer()

    # -- calculating ---------------------------------------------------------------------------------
    def changed(self, *_) -> None:
        """A setting changed: shown shortly after the last change."""
        if self.isVisible():
            self._late.start()

    def showEvent(self, ev) -> None:
        super().showEvent(ev)
        self._late.start(0)

    def hideEvent(self, ev) -> None:
        super().hideEvent(ev)
        self._tick.stop()
        self._late.stop()

    def calculate(self) -> None:
        try:
            op, params, tool, self.thickness, self.safe_z, self.clearance = self.source()
            self.data = sample(op, params, tool, self.thickness, self.safe_z, self.clearance)
        except Exception as exc:  # noqa: BLE001  (a form half filled in, a plugin's operation: nothing to show)
            self.data = Sample(error=str(exc))
        self._prepare()
        self.at = 0.0
        self._restart()
        if self.data.points and not self.paused and self.isVisible():
            self._clock.start()
            self._tick.start()
        else:
            self._tick.stop()
        self.update()

    # -- where things are ------------------------------------------------------------------------------
    def _area(self) -> QRectF:
        return QRectF(8, 8, max(40, self.width() - 16 - 118), self.height() - 16)

    def _prepare(self) -> None:
        d = self.data
        if d is None or not d.points:
            return
        r = d.tool.radius
        xs = [p[0] for p in d.points]
        self.x0, self.x1 = min(xs) - 1.6 * r, max(xs) + 1.6 * r
        a = self._area()
        self.kx = a.width() / max(self.x1 - self.x0, 1e-6)
        up, down = max(self.safe_z, max(p[1] for p in d.points)) * 1.12, max(self.thickness, -d.zmin) * 1.14
        # (the surface has its place in the picture whatever the heights are: a high safe Z does not make a thin sheet vanish)
        self.y0 = a.top() + a.height() * 0.42
        self.up, self.down = (self.y0 - a.top()) / max(up, 1e-6), (a.bottom() - self.y0) / max(down, 1e-6)
        # how long every move takes on the screen
        t = [0.0]
        for (xa, za, _k, _f), (xb, zb, kind, front) in zip(d.points, d.points[1:]):
            n = math.hypot((xb - xa) * self.kx, self._y(zb) - self._y(za))
            v = SPEED * (RAPID_X if kind == RAPID else 0.55 if kind == PLUNGE and n > 0 and abs(xb - xa) * self.kx < 0.1 * n else 1.0)
            t.append(t[-1] + (0.35 if kind == WAIT else n / (v if front else v * BEHIND_X)))
        self._times = np.array(t)
        if self._times[-1] > LONGEST:
            self._times *= LONGEST / self._times[-1]
        # the shape of the cutter over the columns of the section
        self.col = (self.x1 - self.x0) / COLUMNS
        n = int(math.ceil(r / self.col))
        off = np.arange(-n, n + 1) * self.col
        tip = max(self.thickness, -d.zmin, r) * 1.5 + 1e-6
        depths = np.linspace(0.0, tip, 200)
        radii = np.array([d.tool.radius_at_depth(z) for z in depths])
        self._cutter = [(int(i - n), float(depths[int(np.argmax(radii >= abs(o) - 1e-9))])) for i, o in enumerate(off)
                        if abs(o) <= r + 1e-9 and (radii >= abs(o) - 1e-9).any()]
        self._tip = [(float(rr), float(z)) for z, rr in zip(depths, radii)]

    def _x(self, x: float) -> float:
        return self._area().left() + (x - self.x0) * self.kx

    def _y(self, z: float) -> float:
        return self.y0 - z * (self.up if z > 0 else self.down)

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        self._prepare()
        self._restart()

    # -- moving ------------------------------------------------------------------------------------------
    def _restart(self) -> None:
        self._floor = np.zeros(COLUMNS)
        self._done = 0
        self._sweep(self.at)

    def _step(self) -> None:
        self.at += min(0.2, self._clock.restart() / 1000.0)
        if self.at > self._times[-1] + HOLD:
            self.at = 0.0
            self._restart()
        self._sweep(self.at)
        self.update()

    def _place(self, t: float) -> tuple[float, float, int, bool, int]:
        """Where the tool is at ``t``: ``(x, z, kind, in front, index of the point it goes to)``."""
        pts = self.data.points
        i = int(np.searchsorted(self._times, t, side="left"))
        if i <= 0:
            return (*pts[0], 0)
        if i >= len(pts):
            return (*pts[-1], len(pts) - 1)
        a, b = pts[i - 1], pts[i]
        span = self._times[i] - self._times[i - 1]
        f = (t - self._times[i - 1]) / span if span > 1e-9 else 1.0
        return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, b[2], b[3], i)

    def _cut(self, a, b) -> None:
        """Take out what the tool takes from ``a`` to ``b`` (points of the section)."""
        n = max(1, int(abs(b[0] - a[0]) / self.col) + 1)
        x = a[0] + (b[0] - a[0]) * np.arange(n + 1) / n
        z = a[1] + (b[1] - a[1]) * np.arange(n + 1) / n
        c = np.floor((x - self.x0) / self.col).astype(int)
        for k, up in self._cutter:
            i = c + k
            ok = (i >= 0) & (i < COLUMNS)
            np.minimum.at(self._floor, i[ok], z[ok] + up)

    def _sweep(self, t: float) -> None:
        d = self.data
        if d is None or not d.points:
            return
        x, z, _kind, front, i = self._place(t)
        while self._done < i - 1:
            a, b = d.points[self._done], d.points[self._done + 1]
            if b[3]:
                self._cut(a, b)
            self._done += 1
        if front and i:
            self._cut(d.points[i - 1], (x, z))

    def mousePressEvent(self, ev) -> None:
        if ev.button() != Qt.LeftButton or not (self.data and self.data.points):
            return
        self.paused = not self.paused
        if self.paused:
            self._tick.stop()
        else:
            self._clock.start()
            self._tick.start()
        self.update()

    # -- drawing -----------------------------------------------------------------------------------------
    def _says(self, kind: int, z: float, over: bool) -> str:
        d = self.data
        if self.paused:
            return tr("Stopped (click to go on)")
        if over:
            return tr("Done")
        if kind == RAPID:
            return tr("Rapid move")
        if kind == WAIT:
            return tr("Waits at the bottom")
        if kind == PLUNGE:
            return tr("Goes down")
        if d.passes and z < 0:
            n = min(range(len(d.passes)), key=lambda i: abs(d.passes[i] - z)) + 1
            if d.count == len(d.passes):
                return tr("Cuts: pass {0} of {1}").format(n, len(d.passes))
        return tr("Cuts")

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pal = self.palette()
        dark = pal.base().color().lightness() < 128
        p.fillRect(self.rect(), pal.base())
        p.setPen(QPen(pal.mid().color(), 1))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        text = pal.text().color()
        d = self.data
        if d is None or not d.points:
            p.setPen(text)
            p.drawText(QRectF(self.rect()).adjusted(12, 8, -12, -8), Qt.AlignCenter | Qt.TextWordWrap,
                       "" if d is None else tr("Nothing to show with these settings") + (f"\n{d.error}" if d.error else ""))
            return
        a = self._area()
        p.save()
        p.setClipRect(a.adjusted(0, -7, 0, 7))
        # the material with what is cut out of it, the bed under it
        wood, bed = QColor("#8a6a43" if dark else "#e3c598"), QColor("#4b4f55" if dark else "#c9ced6")
        edge = QColor("#d8b483" if dark else "#8c6239")
        xs = [a.left() + a.width() * i / COLUMNS for i in range(COLUMNS + 1)]
        bottom = self._y(-self.thickness)

        def body(top, low: float, col: QColor) -> None:
            path = QPainterPath(QPointF(xs[0], low))
            for i, y in enumerate(top):
                path.lineTo(xs[i], y)
                path.lineTo(xs[i + 1], y)
            path.lineTo(xs[-1], low)
            path.closeSubpath()
            p.fillPath(path, col)
        floor = self._floor
        under = [max(bottom, self._y(min(z, 0.0))) for z in floor]
        body(under, a.bottom() + 7, bed)
        body([min(bottom, self._y(min(z, 0.0))) for z in floor], bottom, wood)
        p.setPen(QPen(edge, 1))
        line = QPolygonF()
        for i, z in enumerate(floor):
            y = self._y(min(z, 0.0))
            line.append(QPointF(xs[i], y))
            line.append(QPointF(xs[i + 1], y))
        p.drawPolyline(line)
        p.drawLine(QPointF(a.left(), bottom), QPointF(a.right(), bottom))
        # the heights
        blue, red = QColor("#6baed6" if dark else "#2171b5"), QColor("#fb6a4a" if dark else "#cb181d")
        dash = QPen(blue, 1, Qt.DashLine)
        p.setPen(dash)
        p.drawLine(QPointF(a.left(), self._y(self.safe_z)), QPointF(a.right(), self._y(self.safe_z)))
        if self.clearance > 0:
            p.setPen(QPen(blue, 1, Qt.DotLine))
            p.drawLine(QPointF(a.left(), self._y(self.clearance)), QPointF(a.right(), self._y(self.clearance)))
        # where the tool goes
        for want, pen in ((RAPID, QPen(red, 1, Qt.DotLine)), (CUT, QPen(blue, 1.2))):
            path = QPainterPath()
            last = None
            for i in range(1, len(d.points)):
                q, r = d.points[i - 1], d.points[i]
                if not r[3] or (r[2] == RAPID) != (want == RAPID):
                    continue
                if last != i - 1:
                    path.moveTo(self._x(q[0]), self._y(q[1]))
                path.lineTo(self._x(r[0]), self._y(r[1]))
                last = i
            c = QColor(pen.color())
            c.setAlpha(120)
            pen.setColor(c)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
        x, z, kind, front, _i = self._place(self.at)
        self._draw_tool(p, x, z, front, dark)
        p.restore()
        self._labels(p, a, text, blue, edge, red)
        f = QFont(self.font())
        f.setBold(True)
        p.setFont(f)
        words = self._says(kind, z, self.at >= self._times[-1])
        fm = QFontMetricsF(f)
        r = QRectF(a.left() + 3, a.bottom() + 4 - fm.height() - 2, fm.horizontalAdvance(words) + 10, fm.height() + 2)
        back = QColor(pal.base().color())
        back.setAlpha(215)
        p.setPen(Qt.NoPen)
        p.setBrush(back)
        p.drawRoundedRect(r, 3, 3)
        p.setPen(text)
        p.drawText(r, Qt.AlignCenter, words)

    def _draw_tool(self, p, x: float, z: float, front: bool, dark: bool) -> None:
        r = self.data.tool.radius
        cx, tip = self._x(x), self._y(z)
        side = []
        for rr, dz in self._tip:
            side.append((rr * self.kx, self._y(z + dz) if dz else tip))
            if rr >= r - 1e-9:
                break
        top = min(side[-1][1] - 26, tip - 34)
        side.append((side[-1][0], top))
        shank = max(2.0, side[-1][0] * 0.62)
        side += [(shank, top - 5), (shank, -20.0)]
        poly = QPolygonF([QPointF(cx - w, y) for w, y in reversed(side)] + [QPointF(cx + w, y) for w, y in side])
        body = QColor("#cfd6de" if dark else "#7b8794")
        body.setAlpha(215 if front else 60)                    # (on the far side of the shape: behind the section)
        p.setPen(QPen(QColor("#f0f3f6" if dark else "#323f4b"), 1) if front else QPen(QColor(128, 128, 128, 90), 1))
        p.setBrush(body)
        p.drawPolygon(poly)

    def _labels(self, p, a: QRectF, text: QColor, blue: QColor, edge: QColor, red: QColor) -> None:
        """The heights in words beside the picture, each at its line (moved apart where they are close)."""
        d, u = self.data, self.units
        rows = [(self._y(self.safe_z), tr("Safe Z {0}").format(u.fmt(self.safe_z)), blue)]
        if self.clearance > 0:
            rows.append((self._y(self.clearance), tr("Clearance {0}").format(u.fmt(self.clearance)), blue))
        if d.start_depth > 0:
            rows.append((self._y(-d.start_depth), tr("Starts at {0}").format(u.fmt(d.start_depth)), text))
        deep = -d.zmin if d.zmin < -1e-6 else 0.0
        rows.append((self._y(-deep), (tr("Depth {0}").format(u.fmt(deep)) if deep else tr("Depth 0: no cut"))
                     + (f" ({d.count}×)" if d.count > 1 and deep and d.count in (len(d.passes), d.pecks) or d.count > MOST_PASSES else ""), text if deep else red))
        rows.append((self._y(-self.thickness), tr("Material {0}").format(u.fmt(self.thickness)), edge))
        rows.sort(key=lambda r: r[0])
        f = QFont(self.font())
        f.setPointSizeF(max(7.0, f.pointSizeF() * 0.9 if f.pointSizeF() > 0 else 8.0))
        p.setFont(f)
        fm = QFontMetricsF(f)
        h = fm.height()
        ys = [r[0] for r in rows]
        for i in range(1, len(ys)):
            ys[i] = max(ys[i], ys[i - 1] + h)
        over = ys[-1] - (self.height() - 4 - h / 2)
        if over > 0:
            ys[-1] -= over
            for i in range(len(ys) - 2, -1, -1):
                ys[i] = min(ys[i], ys[i + 1] - h)
        x = a.right() + 10
        room = self.width() - x - 4
        for (y, words, col), at in zip(rows, ys):
            p.setPen(QPen(col, 1))
            p.drawLine(QPointF(a.right(), y), QPointF(x - 2, at))
            p.drawText(QRectF(x, at - h / 2, room, h), Qt.AlignVCenter | Qt.AlignLeft, fm.elidedText(words, Qt.ElideRight, room))
