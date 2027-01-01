"""Choosing colours: the button of a form, and the palette at the side of the window (as CorelDRAW's: the left button fills the
selection, the right one colours its outline)."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QColorDialog, QGridLayout, QHBoxLayout, QLineEdit, QMenu, QPushButton, QToolButton, QToolTip,
                               QWidget, QWidgetAction)

from ..core import colour as C
from ..i18n import tr
from . import theme

#: the palette: (name, cyan, magenta, yellow, black), the order of CorelDRAW's CMYK palette
PALETTE = (
    ("Black", 0, 0, 0, 100), ("90% Black", 0, 0, 0, 90), ("80% Black", 0, 0, 0, 80), ("70% Black", 0, 0, 0, 70),
    ("60% Black", 0, 0, 0, 60), ("50% Black", 0, 0, 0, 50), ("40% Black", 0, 0, 0, 40), ("30% Black", 0, 0, 0, 30),
    ("20% Black", 0, 0, 0, 20), ("10% Black", 0, 0, 0, 10), ("White", 0, 0, 0, 0),
    ("Blue", 100, 100, 0, 0), ("Cyan", 100, 0, 0, 0), ("Green", 100, 0, 100, 0), ("Yellow", 0, 0, 100, 0),
    ("Red", 0, 100, 100, 0), ("Magenta", 0, 100, 0, 0), ("Purple", 20, 80, 0, 20), ("Orange", 0, 60, 100, 0),
    ("Pink", 0, 40, 20, 0), ("Dark Brown", 0, 20, 20, 60), ("Powder Blue", 20, 20, 0, 0), ("Sky Blue", 40, 0, 0, 0),
    ("Navy", 60, 60, 0, 40), ("Ocean Green", 20, 0, 0, 40), ("Moss Green", 20, 0, 40, 40), ("Grass Green", 60, 0, 40, 40),
    ("Turquoise", 60, 0, 20, 0), ("Gold", 0, 20, 60, 20), ("Deep Yellow", 0, 20, 100, 0), ("Brown", 0, 60, 80, 40),
    ("Violet", 40, 60, 0, 0))


def colours() -> list[tuple[str, str]]:
    """The palette as ``(name, #rrggbb)`` as it is seen on the screen."""
    return [(n, C.cmyk_hex(c / 100, m / 100, y / 100, k / 100)) for n, c, m, y, k in PALETTE]


def choose(start: str, parent=None, title: str = "Colour") -> str | None:
    c = QColorDialog.getColor(QColor(start if C.is_hex(start) else "#000000"), parent, title)
    return c.name() if c.isValid() else None


class ColourButton(QWidget):
    """A colour in a form: its number to type, its swatch to open the palette."""
    changed = Signal()

    def __init__(self, value: str = "#000000", parent=None):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.button = QPushButton()
        self.button.setMinimumWidth(56)
        self.button.setAutoDefault(False)
        self.button.clicked.connect(self._open)
        self.edit = QLineEdit()
        self.edit.setToolTip("Red, green and blue as six digits (#e31e24)")
        self.edit.editingFinished.connect(self._typed)
        row.addWidget(self.button)
        row.addWidget(self.edit, 1)
        self._value = "#000000"
        self.set_colour(value)

    def colour(self) -> str:
        return self._value

    def set_colour(self, value: str) -> None:
        value = str(value).strip().lower()
        if C.is_hex(value):
            self._value = value
        self.edit.setText(self._value)
        self.button.setStyleSheet(f"QPushButton {{ background: {self._value}; border: 1px solid {theme.get().border_strong}; "
                                  "min-height: 18px; }")

    def _typed(self) -> None:
        old = self._value
        text = self.edit.text().strip()
        self.set_colour(text if text.startswith("#") else "#" + text)
        if self._value != old:
            self.changed.emit()

    def _pick(self, value: str | None) -> None:
        if value and value != self._value:
            self.set_colour(value)
            self.changed.emit()

    def _open(self) -> None:
        m = QMenu(self)
        box = QWidget()
        grid = QGridLayout(box)
        grid.setSpacing(2)
        for i, (name, c) in enumerate(colours()):
            b = QToolButton()
            b.setFixedSize(22, 22)
            b.setToolTip(name)
            b.setStyleSheet(f"QToolButton {{ background: {c}; border: 1px solid #888; }}")
            b.clicked.connect(lambda _c=False, c=c: (m.close(), self._pick(c)))
            grid.addWidget(b, i // 8, i % 8)
        a = QWidgetAction(m)
        a.setDefaultWidget(box)
        m.addAction(a)
        m.addSeparator()
        m.addAction("Other colour...").triggered.connect(lambda: self._pick(choose(self._value, self)))
        m.exec(self.button.mapToGlobal(QPoint(0, self.button.height())))


class PaletteBar(QWidget):
    """The colours down the side of the window. ``fill(colour or None)`` and ``line(colour or "none")`` are called."""
    CELL = 18

    def __init__(self, fill, line, parent=None):
        super().__init__(parent)
        self.fill, self.line = fill, line
        self.cells: list[tuple[str, str]] = [("No colour", C.NONE)] + colours()
        self.setMouseTracking(True)
        self.setFixedWidth(self.CELL + 6)
        self.setMinimumHeight(self.CELL * 6)

    def _columns(self) -> int:
        rows = max(1, (self.height() - 4) // self.CELL)
        return max(1, -(-len(self.cells) // rows))

    def resizeEvent(self, ev) -> None:
        self.setFixedWidth(self._columns() * self.CELL + 6)

    def _rect(self, i: int) -> QRect:
        rows = max(1, (self.height() - 4) // self.CELL)
        return QRect(3 + (i // rows) * self.CELL, 2 + (i % rows) * self.CELL, self.CELL - 1, self.CELL - 1)

    def at(self, pos) -> int | None:
        return next((i for i in range(len(self.cells)) if self._rect(i).contains(pos)), None)

    def sizeHint(self) -> QSize:
        return QSize(self.CELL + 6, self.CELL * len(self.cells) + 4)

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        for i, (_, c) in enumerate(self.cells):
            r = self._rect(i)
            if c == C.NONE:
                p.fillRect(r, QColor("#ffffff"))
                p.setPen(QPen(QColor("#d92d20"), 1.6))
                p.drawLine(r.topLeft(), r.bottomRight())
                p.drawLine(r.topRight(), r.bottomLeft())
            else:
                p.fillRect(r, QColor(c))
            p.setPen(QColor(theme.get().border_strong))
            p.drawRect(r.adjusted(0, 0, -1, -1))
        p.end()

    def mouseMoveEvent(self, ev) -> None:
        i = self.at(ev.position().toPoint())
        if i is None:
            QToolTip.hideText()
            return
        name, c = self.cells[i]
        QToolTip.showText(ev.globalPosition().toPoint(), f"{tr(name)}{'' if c == C.NONE else '  ' + c}\n"
                          + tr("Left button: fill. Right button: outline."), self)

    def contextMenuEvent(self, ev) -> None:
        ev.accept()              # (the right button sets the outline: the window's menu of panels does not open on top of it)

    def mouseReleaseEvent(self, ev) -> None:
        i = self.at(ev.position().toPoint())
        if i is None:
            return
        c = self.cells[i][1]
        if ev.button() == Qt.LeftButton:
            self.fill(None if c == C.NONE else c)
        elif ev.button() == Qt.RightButton:
            self.line(c)
