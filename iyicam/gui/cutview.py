"""The cut order on the drawing: numbers where the tool goes down, the route between the cuts, arrows along the
cuts in the direction they are cut, the start points, the cut the cut order panel points at and the preview of
a cut order that is not applied yet."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPicture, QPolygonF

from ..cam import cutinfo
from ..core.geom import Pt

CW_COLOR = "#e6550d"          # cut clockwise
CCW_COLOR = "#1b9e77"         # cut counter-clockwise
PREVIEW_COLOR = "#d6249f"
FOCUS_COLOR = "#ffcc00"
ARROW_SPACING_PX = 90.0
MAX_ARROWS_PER_CUT = 12
MANY_CUTS = 600               # beyond this the arrows are fewer (a big nest would be nothing but arrows)
MIN_ARROWS_PX = 28.0          # a cut smaller than this on the screen gets no arrows ...
MIN_NUMBER_PX = 16.0          # ... and no number (only the dot where the tool goes down)


class _Parts:
    """A painter that keeps what is drawn as many small pictures, each with its box (:meth:`part` begins the next): a tile
    of the drawing plays only those that reach it."""

    def __init__(self, hints, font):
        self._hints, self._font = hints, font
        self.parts: list[tuple[QPicture, QRectF]] = []
        self._begin()

    def _begin(self) -> None:
        self._pic = QPicture()
        self._p = QPainter(self._pic)
        self._p.setRenderHints(self._hints)
        self._p.setFont(self._font)

    def end(self) -> None:
        self._p.end()
        if not self._pic.isNull() and not self._pic.boundingRect().isNull():
            self.parts.append((self._pic, QRectF(self._pic.boundingRect()).adjusted(-10, -10, 10, 10)))

    def part(self) -> None:
        self._font = self._p.font()
        self.end()
        self._begin()

    def __getattr__(self, name):
        return getattr(self._p, name)


def _part(p) -> None:
    """The next thing drawn is one of its own (it sets its pen and brush itself)."""
    if isinstance(p, _Parts):
        p.part()


def order_color(i: int, n: int) -> QColor:
    """Blue for the first cut, going through green and yellow to red for the last."""
    t = i / max(1, n - 1)
    return QColor.fromHsvF(0.62 * (1.0 - t), 0.75, 0.9)


def _arrow(p, tip: QPointF, ang: float, size: float, color: QColor) -> None:
    """A filled arrow head at ``tip`` pointing in the screen direction ``ang`` (radians, y down)."""
    left = tip + QPointF(-size * math.cos(ang - 0.45), -size * math.sin(ang - 0.45))
    right = tip + QPointF(-size * math.cos(ang + 0.45), -size * math.sin(ang + 0.45))
    p.setPen(Qt.NoPen)
    p.setBrush(color)
    p.drawPolygon(QPolygonF([tip, left, right]))


def _screen(canvas, pt: Pt) -> QPointF:
    return canvas.world_to_screen(*pt)


def paint_route(p, canvas, cuts: list[dict], home: Pt, color: QColor | None = None) -> None:
    """The rapid moves between the cuts as arrows (the colour goes from blue to red with the order)."""
    links = cutinfo.route(cuts, home)
    for i, (a, b) in enumerate(links):
        _part(p)
        qa, qb = _screen(canvas, a), _screen(canvas, b)
        c = QColor(color) if color is not None else order_color(i, len(links))
        c.setAlpha(190)
        pen = QPen(c, 1.4, Qt.DashLine)
        p.setPen(pen)
        p.drawLine(qa, qb)
        dx, dy = qb.x() - qa.x(), qb.y() - qa.y()
        if math.hypot(dx, dy) > 14:
            mid = QPointF((qa.x() + qb.x()) / 2, (qa.y() + qb.y()) / 2)
            _arrow(p, mid + QPointF(dx, dy) / math.hypot(dx, dy) * 5, math.atan2(dy, dx), 8, c)


def paint_directions(p, canvas, cuts: list[dict], color: QColor | None = None) -> None:
    """Arrow heads along every cut, pointing the way the tool goes (orange: clockwise, green: counter-clockwise,
    open cuts: along the line)."""
    many = len(cuts) > MANY_CUTS
    for cut in cuts:
        path = cut.get("path")
        if path is None or not path.segs or cutinfo.cut_size(cut) * canvas.scale < MIN_ARROWS_PX:
            continue
        d = cutinfo.cut_direction(cut)
        c = QColor(color) if color is not None else QColor(CW_COLOR if d == "cw" else CCW_COLOR if d == "ccw" else "#3182bd")
        _part(p)
        L = path.length()
        n = int(max(1, min(MAX_ARROWS_PER_CUT if not many else 2, round(L * canvas.scale / ARROW_SPACING_PX))))
        for k in range(n):
            s = L * (k + 0.5) / n
            q = _screen(canvas, path.point_at_length(s))
            t = path.tangent_at_length(s)
            _arrow(p, q, math.atan2(-t[1], t[0]), 9.0, c)


def paint_starts(p, canvas, cuts: list[dict], color: QColor | None = None) -> None:
    """Where every cut closes: green when the start point is a good one, orange when it is too close to a corner or
    to a cut area, violet (a square) when it was set by hand, grey when it is simply where it was drawn."""
    for cut in cuts:
        pt = cut.get("close") or cut.get("start")
        if pt is None or not cut.get("closed"):
            continue
        _part(p)
        q = _screen(canvas, pt)
        quality = cutinfo.explain(cut)["quality"]
        fill, edge = {"hand": ("#9e9ac8", "#4a1486"), "good": ("#41ab5d", "#00441b"), "warn": ("#fd8d3c", "#7f2704"),
                      "plain": ("#bdbdbd", "#525252")}[quality]
        if color is not None:
            fill = color.name()
        p.setPen(QPen(QColor(edge), 1.3))
        p.setBrush(QColor(fill))
        if quality == "hand":
            p.drawRect(QRectF(q.x() - 4.5, q.y() - 4.5, 9, 9))
        elif quality == "warn":
            p.drawPolygon(QPolygonF([q + QPointF(0, -6), q + QPointF(6, 4), q + QPointF(-6, 4)]))
        else:
            p.drawEllipse(q, 4.0, 4.0)


def paint_numbers(p, canvas, cuts: list[dict], focus: str | None = None, color: QColor | None = None,
                  faded: bool = False, only: str | None = None) -> None:
    """The place in the order at the point where the tool goes down: the number the cut order panel gives it
    (:func:`cutinfo.first_per_key`: one number per vector contour, counted without gaps). ``only``: that cut's alone."""
    font = QFont(p.font())
    font.setPixelSize(10)
    font.setBold(True)
    p.setFont(font)
    cuts = cutinfo.first_per_key(cuts)
    n = len(cuts)
    for i, cut in enumerate(cuts):
        if only is not None and cut["key"] != only:
            continue
        _part(p)
        q = _screen(canvas, cut.get("entry") or cut["start"])
        text = str(i + 1)
        w = 8 + 6 * len(text)
        big = cut["key"] == focus
        if not big and cutinfo.cut_size(cut) * canvas.scale < MIN_NUMBER_PX:
            p.setPen(QPen(QColor("#08306b"), 1))
            p.setBrush(order_color(i, n))
            p.drawEllipse(q, 2.5, 2.5)
            continue
        bad = cut.get("ok") is False
        fill = color if color is not None else order_color(i, n)
        fill = QColor(fill)
        if bad and color is None:
            fill = QColor("#fcbba1")
        if faded:
            fill.setAlpha(110)
        h = 17.0 if big else 13.0
        box = QRectF(q.x() + 4, q.y() - h - 2, w + (6 if big else 0), h)
        p.setPen(QPen(QColor("#000000" if big else "#08306b" if not bad else "#a50f15"), 2.0 if big else 1.0))
        p.setBrush(fill)
        p.drawRoundedRect(box, 3, 3)
        lum = 0.299 * fill.red() + 0.587 * fill.green() + 0.114 * fill.blue()
        p.setPen(QColor("#ffffff" if lum < 120 else "#111111"))
        p.drawText(box, Qt.AlignCenter, text)
        p.setPen(QPen(QColor("#08306b"), 1))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(q, 3, 3)


def paint_focus(p, canvas, cut: dict) -> None:
    """The cut the cut order panel points at: its whole path in a thick light line."""
    path = cut.get("path")
    if path is None or not path.segs:
        return
    _part(p)
    pts = path.flatten(0.2 / max(canvas.scale, 1e-6) * 4)
    poly = QPolygonF([_screen(canvas, path.start)] + [_screen(canvas, q) for q in pts])
    c = QColor(FOCUS_COLOR)
    c.setAlpha(150)
    pen = QPen(c, 7)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawPolyline(poly)


def paint_ghosts(p, canvas, starts: dict) -> None:
    """From where a start point is now to where the preview would put it."""
    pen = QPen(QColor(PREVIEW_COLOR), 1.4, Qt.DotLine)
    for old, new in starts.values():
        _part(p)
        a, b = _screen(canvas, old), _screen(canvas, new)
        p.setPen(pen)
        p.drawLine(a, b)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor("#525252"), 1.2))
        p.drawEllipse(a, 4.5, 4.5)


def _draw(p, canvas, tps: list) -> None:
    ctrl = canvas.ctrl
    s = ctrl.settings
    preview = ctrl.cut_preview
    home = ctrl.route_home()
    groups: dict = {}                                            # (a toolpath made of several parts is one order, as in the panel)
    for tp in tps:
        groups.setdefault(tp.def_id, []).extend(tp.cuts)
    only = getattr(ctrl, "focus_tid", None)
    for def_id, all_cuts in groups.items():
        cuts = cutinfo.real_cuts(all_cuts)
        if not cuts:
            continue
        if preview is not None and preview.tid == def_id:
            continue                                             # (the preview takes its place)
        if only is not None and def_id != only and any(t == only for t in groups):
            continue                                             # (the cut order panel looks at one toolpath: only its order)
        if s.show_route:
            paint_route(p, canvas, cuts, home)
        if s.show_directions:
            paint_directions(p, canvas, cuts)
        if s.show_starts:
            paint_starts(p, canvas, cuts)
        if s.show_cut_order or any(c["key"] == ctrl.focus_cut for c in cuts):
            paint_numbers(p, canvas, cuts)
    if preview is not None:
        cuts = preview.cuts
        paint_route(p, canvas, cuts, home, QColor(PREVIEW_COLOR))
        paint_directions(p, canvas, cuts, QColor(PREVIEW_COLOR))
        paint_ghosts(p, canvas, preview.starts)
        paint_starts(p, canvas, cuts)
        paint_numbers(p, canvas, cuts, color=QColor(PREVIEW_COLOR))


def _draw_focus(p, canvas, tps: list) -> None:
    """The cut that is looked at, with its number bigger than the others."""
    ctrl = canvas.ctrl
    key, preview = ctrl.focus_cut, ctrl.cut_preview
    groups: dict = {}
    for tp in tps:
        groups.setdefault(tp.def_id, []).extend(tp.cuts)
    only = getattr(ctrl, "focus_tid", None)
    for def_id, all_cuts in groups.items():
        if (preview is not None and preview.tid == def_id) or (only is not None and def_id != only and only in groups):
            continue
        cuts = cutinfo.real_cuts(all_cuts)
        focus = next((c for c in cuts if c["key"] == key), None)
        if focus is not None:
            paint_focus(p, canvas, focus)
            paint_numbers(p, canvas, cuts, key, only=key)
    if preview is not None:
        paint_numbers(p, canvas, preview.cuts, key, QColor(PREVIEW_COLOR), only=key)


def in_tiles(ctrl) -> tuple:
    """What of the cut order view is in the drawing itself: the cut that is looked at lies over it (:func:`paint_focus_over`),
    unless its toolpath has numbers only because of it."""
    return (getattr(ctrl, "focus_tid", None), ctrl.cut_preview, None if ctrl.settings.show_cut_order else ctrl.focus_cut)


def paint_focus_over(p, canvas) -> None:
    """The cut that is looked at, over the drawing (another one is looked at with every click: the drawing stays)."""
    ctrl = canvas.ctrl
    if ctrl.focus_cut is None:
        return
    tps = [tp for tp in ctrl.sheet_toolpaths() if tp.cuts]
    key = (canvas.scale, ctrl.focus_cut, id(ctrl.cut_preview), getattr(ctrl, "focus_tid", None), tuple(id(tp) for tp in tps))
    kept = getattr(canvas, "_focus_kept", None)
    if kept is None or kept[0] != key:
        kept = canvas._focus_kept = (key, _record(p, canvas, _draw_focus, tps), tps, ctrl.cut_preview)
    _play(p, canvas, kept[1])


def _record(p, canvas, draw, tps: list) -> list:
    """What ``draw`` draws, in parts, with the world's (0, 0) at their own."""
    pp = _Parts(p.renderHints(), p.font())
    with canvas.at_origin():
        draw(pp, canvas, tps)
    pp.end()
    return pp.parts


def _play(p, canvas, parts: list) -> None:
    T = canvas.view_transform()
    view = QRectF(-T.dx(), -T.dy(), canvas.width(), canvas.height())
    p.save()
    p.resetTransform()
    p.translate(T.dx(), T.dy())
    for pic, box in parts:
        if box.intersects(view):
            p.drawPicture(0, 0, pic)
    p.restore()


def paint_cut_view(p, canvas) -> None:
    """Everything of the cut order that the settings ask to show, in screen coordinates. It is drawn once per zoom
    and calculation (a picture is kept, with the world's (0, 0) at its own) and put where the view has it: worked out anew for
    every tile of the drawing, a job of some hundred cuts took seconds to come up."""
    ctrl = canvas.ctrl
    s = ctrl.settings
    preview = ctrl.cut_preview
    show = (s.show_cut_order, s.show_route, s.show_directions, s.show_starts)
    if not any(show) and preview is None and ctrl.focus_cut is None:
        return
    tps = [tp for tp in ctrl.sheet_toolpaths() if tp.cuts]
    key = (canvas.scale, show, None if s.show_cut_order else ctrl.focus_cut, id(preview), getattr(ctrl, "focus_tid", None),
           tuple(id(tp) for tp in tps), tuple(ctrl.route_home()))
    cache = canvas.__dict__.setdefault("_cut_cache", {})
    kept = cache.get(key)
    if kept is None:
        parts = _record(p, canvas, _draw, tps)
        while len(cache) >= 2:                                 # (this zoom and the one of the small picture of the sheet)
            del cache[next(iter(cache))]
        kept = cache[key] = (parts, tps, preview)                # (the objects are kept: their ids stay theirs)
    _play(p, canvas, kept[0])
