"""The nesting window's picture of the sheets with parts on them: what of them is nested onto, and drawing that place."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from ..core import clip
from ..i18n import tr
from ..nesting.parts import group_parts, part_outline
from ..nesting.stock import free_area
from . import theme
from .wheelguard import QComboBox

CATCH = 9          # pixels: how near an edge catches the corner of a place that is drawn
LEAST = 5.0        # mm: a smaller rectangle is a click, not a place


def _path(polys) -> QPainterPath:
    path = QPainterPath()
    path.setFillRule(Qt.OddEvenFill)
    for poly in polys:
        if len(poly) > 2:
            path.moveTo(*poly[0])
            for pt in poly[1:]:
                path.lineTo(*pt)
            path.closeSubpath()
    return path


class NestAreaView(QWidget):
    """One sheet: the parts that stay on it (grey), what may be nested onto (green). Dragging draws a rectangle, a right
    click takes one away. ``drawn``: the rectangles of the sheet changed."""
    drawn = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.sheet = None
        self.groups: list = []
        self.aside: set[str] = set()
        self.area, self.rects, self.min_width = "free", [], 0.0
        self.usable: list = []
        self._material = self._parts = self._green = QPainterPath()
        self._from = self._to = None
        self.setMinimumSize(260, 220)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)
        self.setCursor(Qt.CrossCursor)

    def sizeHint(self) -> QSize:
        return QSize(520, 420)

    def show_sheet(self, sheet, leaving: set[str], aside: set[str]) -> None:
        """``leaving``: the vectors that are nested (they do not stay); ``aside``: what stays but is no part."""
        self.sheet, self.aside = sheet, aside
        self.groups = [] if sheet is None else \
            [(p, part_outline(p)) for p in group_parts([o for o in sheet.vectors if o.id not in leaving])]
        self._material = _path(sheet.region()) if sheet is not None else QPainterPath()
        self._parts = _path([])
        self._parts.setFillRule(Qt.WindingFill)
        for _, outline in self.groups:
            self._parts.addPath(_path(outline))

    def set_area(self, area: str, rects, min_width: float, farther: float = 0.0) -> None:
        self.area, self.rects, self.min_width = area, [tuple(r) for r in rects], min_width
        self.usable = [] if self.sheet is None else \
            free_area(self.sheet, None, area, self.rects, min_width, self.aside, groups=self.groups, farther=farther)[0]
        self._green = _path(self.usable)
        self.update()

    def usable_area(self) -> float:
        """mm² that may be nested onto."""
        return abs(sum(clip.area([p]) for p in self.usable))

    # -- where things are ------------------------------------------------------------------------------------------------
    def _scale(self) -> tuple[float, float, float]:
        s = self.sheet
        k = min((self.width() - 20) / max(s.width, 1e-6), (self.height() - 20) / max(s.height, 1e-6))
        k = max(k, 1e-6)
        return k, (self.width() - k * s.width) / 2, (self.height() + k * s.height) / 2

    def to_sheet(self, pos) -> tuple[float, float]:
        k, x0, y0 = self._scale()
        return (pos.x() - x0) / k, (y0 - pos.y()) / k

    def to_view(self, x: float, y: float) -> QPointF:
        k, x0, y0 = self._scale()
        return QPointF(x0 + k * x, y0 - k * y)

    def _caught(self, pos) -> tuple[float, float]:
        """A point of the sheet near ``pos``: on the edge of the sheet or of a part when that is close."""
        x, y = self.to_sheet(pos)
        s = self.sheet
        x, y = min(max(x, 0.0), s.width), min(max(y, 0.0), s.height)
        reach = CATCH / self._scale()[0]
        xs, ys = [0.0, s.width], [0.0, s.height]
        for _, outline in self.groups:
            for poly in outline:
                px, py = [p[0] for p in poly], [p[1] for p in poly]
                xs += [min(px), max(px)]
                ys += [min(py), max(py)]
        nx, ny = min(xs, key=lambda v: abs(v - x)), min(ys, key=lambda v: abs(v - y))
        x, y = nx if abs(nx - x) <= reach else x, ny if abs(ny - y) <= reach else y
        return min(max(x, 0.0), s.width), min(max(y, 0.0), s.height)

    # -- drawing a place -------------------------------------------------------------------------------------------------
    def mousePressEvent(self, ev) -> None:
        if self.sheet is not None and ev.button() == Qt.LeftButton:
            self._from = self._to = self._caught(ev.position())
            self.update()

    def mouseMoveEvent(self, ev) -> None:
        if self._from is not None:
            self._to = self._caught(ev.position())
            self.update()

    def mouseReleaseEvent(self, ev) -> None:
        if self.sheet is None:
            return
        if ev.button() == Qt.RightButton:
            x, y = self.to_sheet(ev.position())
            for i in range(len(self.rects) - 1, -1, -1):
                x0, y0, x1, y1 = self.rects[i]
                if x0 <= x <= x1 and y0 <= y <= y1:
                    self.drawn.emit([r for k, r in enumerate(self.rects) if k != i])
                    return
        elif ev.button() == Qt.LeftButton and self._from is not None:
            (ax, ay), (bx, by) = self._from, self._caught(ev.position())
            self._from = self._to = None
            if abs(ax - bx) >= LEAST and abs(ay - by) >= LEAST:
                self.drawn.emit([*self.rects, (min(ax, bx), min(ay, by), max(ax, bx), max(ay, by))])
            self.update()

    def contextMenuEvent(self, ev) -> None:
        ev.accept()                                   # (the right button takes a place away)

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pal = self.palette()
        p.fillRect(self.rect(), pal.base())
        if self.sheet is None:
            p.setPen(pal.text().color())
            p.drawText(self.rect().adjusted(20, 20, -20, -20), Qt.AlignCenter | Qt.TextWordWrap,
                       tr("The parts go onto new sheets and plates only: there is no sheet with parts on it to choose a place on."))
            p.end()
            return
        k, x0, y0 = self._scale()
        p.save()
        p.translate(x0, y0)
        p.scale(k, -k)
        line = QPen(QColor(theme.get().border_strong), 1)
        line.setCosmetic(True)
        p.fillPath(self._material, QBrush(pal.alternateBase().color()))
        hatch = QColor("#c0392b")
        hatch.setAlpha(70)
        brush = QBrush(hatch, Qt.BDiagPattern)
        brush.setTransform(p.transform().inverted()[0])
        p.fillPath(self._material, brush)
        p.fillPath(self._green, pal.base())
        green = QColor("#2e9e5b")
        green.setAlpha(95)
        p.fillPath(self._green, green)
        grey = QColor("#7f8c9b")
        grey.setAlpha(200)
        p.fillPath(self._parts, grey)
        p.strokePath(self._material, line)
        p.restore()
        pen = QPen(QColor("#1f7a45"), 1.6, Qt.DashLine)
        p.setPen(pen)
        if self.area == "drawn":
            for r in self.rects:
                p.drawRect(QRectF(self.to_view(r[0], r[1]), self.to_view(r[2], r[3])).normalized())
        if self._from is not None:
            p.setPen(QPen(pal.highlight().color(), 1.6))
            p.drawRect(QRectF(self.to_view(*self._from), self.to_view(*self._to)).normalized())
            w, h = abs(self._from[0] - self._to[0]), abs(self._from[1] - self._to[1])
            p.setPen(pal.text().color())
            p.drawText(self.to_view(*self._to) + QPointF(8, -6), f"{w:.0f} x {h:.0f}")
        p.end()


class NestAreaPage(QWidget):
    """The tab of the nesting window: which sheet, which part of it, and the picture. ``changed``: the choice or the places."""
    changed = Signal()
    CHOICES = [("free", "Every free spot between the parts"),
               ("past", "Only past the parts (what lies between them was cut and is gone)"),
               ("drawn", "Only the places I draw")]

    def __init__(self, ctrl, leaving, drawn: dict | None = None, parent=None):
        super().__init__(parent)
        from ..nesting.parts import not_parts, waste_ids
        self.ctrl = ctrl
        self._ids = lambda s: (set(leaving) | waste_ids(ctrl.project, s), not_parts(ctrl.project, s))
        self.places: dict[str, list] = {}
        for sid, rects in (drawn or {}).items():
            good = [tuple(float(x) for x in r) for r in rects if isinstance(r, (list, tuple)) and len(r) == 4]
            if good and ctrl.project.sheet(sid) is not None:
                self.places[sid] = good
        self.area, self.min_width, self.farther = "free", 0.0, 0.0
        self.sheets: list = []
        self._dirty = True
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(QLabel("Sheet"))
        self.pick = QComboBox()
        self.pick.currentIndexChanged.connect(lambda _i: self._show())
        row.addWidget(self.pick)
        row.addWidget(QLabel("Place"))
        self.how = QComboBox()
        for key, text in self.CHOICES:
            self.how.addItem(text, key)
        self.how.activated.connect(lambda _i: self._chosen(self.how.currentData()))
        row.addWidget(self.how, 1)
        lay.addLayout(row)
        self.view = NestAreaView(self)
        self.view.drawn.connect(self._drawn)
        lay.addWidget(self.view, 1)
        row = QHBoxLayout()
        self.note = QLabel()
        self.note.setWordWrap(True)
        row.addWidget(self.note, 1)
        self.clear = QPushButton("Clear the places")
        self.clear.setToolTip("Take away every rectangle drawn on this sheet")
        self.clear.clicked.connect(lambda: self._drawn([]))
        row.addWidget(self.clear)
        lay.addLayout(row)
        hint = QLabel("Green: parts are put there. Red lines: left alone. Grey: what is on the sheet and stays. Drag with the "
                      "left button to draw a place (several are possible), click one with the right button to take it away.")
        hint.setWordWrap(True)
        lay.addWidget(hint)

    def set_choice(self, area: str, sheets: list, min_width: float, farther: float = 0.0) -> None:
        """The form of the window changed: the sheets nested onto, which part of them, the least width, how much
        farther from the parts that stay."""
        if [s.id for s in sheets] != [s.id for s in self.sheets]:
            keep = self.pick.currentData()
            self.sheets = list(sheets)
            self.pick.blockSignals(True)
            self.pick.clear()
            for s in sheets:
                self.pick.addItem(s.name, s.id)
            here = next((i for i, s in enumerate(sheets) if s.id in (keep, self.ctrl.sheet_id)), 0)
            self.pick.setCurrentIndex(here if sheets else -1)
            self.pick.blockSignals(False)
            self._dirty = True
        elif (area, min_width, farther) == (self.area, self.min_width, self.farther):
            return
        self.area, self.min_width, self.farther = area, min_width, farther
        self.how.setCurrentIndex(max(0, self.how.findData(area)))
        self._show()

    def drawn_places(self) -> dict[str, list]:
        return {k: [list(r) for r in v] for k, v in self.places.items() if v}

    def showEvent(self, ev) -> None:
        super().showEvent(ev)
        self._show()

    def _chosen(self, area: str) -> None:
        self.area = area
        self._show()
        self.changed.emit()

    def _drawn(self, rects: list) -> None:
        sid = self.pick.currentData()
        if sid is None:
            return
        self.places[sid] = list(rects)
        if rects:
            self.area = "drawn"                       # (drawing one is choosing it)
            self.how.setCurrentIndex(self.how.findData("drawn"))
        self._show()
        self.changed.emit()

    def _show(self) -> None:
        if not self.isVisible():                      # (worked out when it is looked at: many parts take a moment)
            return
        sheet = self.ctrl.project.sheet(self.pick.currentData() or "")
        if self._dirty or self.view.sheet is not sheet:
            leaving, aside = self._ids(sheet) if sheet is not None else (set(), set())
            self.view.show_sheet(sheet, leaving, aside)
            self._dirty = False
        self.view.set_area(self.area, self.places.get(sheet.id, ()) if sheet is not None else (), self.min_width, self.farther)
        self.clear.setEnabled(bool(sheet is not None and self.places.get(sheet.id)))
        self.how.setEnabled(sheet is not None)
        if sheet is None:
            self.note.setText("")
            return
        whole = abs(sum(clip.area([p]) for p in clip.normalize(sheet.region())))
        text = tr("Nested onto: {0} m² of {1} m²").format(f"{self.view.usable_area() / 1e6:.3f}", f"{whole / 1e6:.3f}")
        if self.area == "drawn" and not self.places.get(sheet.id):
            text += ". " + tr("No place is drawn on this sheet yet: every free spot is used.")
        self.note.setText(text)
