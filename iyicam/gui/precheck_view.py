"""The list of checks in the Save G-code window (:mod:`iyicam.cam.precheck`)."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMenu, QToolButton, QVBoxLayout, QWidget

from ..cam.precheck import Check, worst
from ..i18n import tr
from . import theme

COLOURS = {"ok": ("#2e7d32", "#66bb6a"), "look": ("#b26a00", "#ffca28"), "wrong": ("#c62828", "#ef5350")}
SIGNS = {"ok": "✓", "look": "!", "wrong": "✕"}          # (never the colour alone)
ROWS = 6                                                # shown at once, the others by scrolling


def _light(level: str) -> QIcon:
    pm = QPixmap(32, 32)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    dark = theme.get().dark
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(COLOURS[level][dark]))
    p.drawEllipse(2, 2, 28, 28)
    p.setPen(QColor("#111111" if dark else "#ffffff"))
    f = p.font()
    f.setPixelSize(20)
    f.setBold(True)
    p.setFont(f)
    p.drawText(pm.rect(), Qt.AlignCenter, SIGNS[level])
    p.end()
    return QIcon(pm)


class CheckList(QWidget):
    """A line that sums up the checks and a row for each of them, what is wrong first."""

    left_out = Signal(str, bool)          # (a layer is left without a toolpath on purpose, or is asked about again)

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.head = QLabel()
        self.rows = QListWidget()
        self.rows.setSelectionMode(QListWidget.NoSelection)
        self.rows.setFocusPolicy(Qt.NoFocus)
        self.rows.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.rows.setIconSize(QSize(16, 16))
        self.rows.setWordWrap(True)                      # (what to do about it stands at the end of a line: never cut off)
        self.rows.setResizeMode(QListWidget.Adjust)
        self.not_cut = QToolButton()
        self.not_cut.setText("Layers not cut")
        self.not_cut.setToolTip("The layers with vectors that no toolpath takes. Tick those that are not meant to be cut: they are not asked about again in this project")
        self.not_cut.setPopupMode(QToolButton.InstantPopup)
        self.not_cut.setMenu(QMenu(self.not_cut))
        top = QHBoxLayout()
        top.addWidget(self.head, 1)
        top.addWidget(self.not_cut)
        lay.addLayout(top)
        lay.addWidget(self.rows)
        self.checks: list[Check] = []

    def show_checks(self, checks: list[Check]) -> None:
        self.checks = list(checks)
        wrong, look = (sum(c.level == lv for c in checks) for lv in ("wrong", "look"))
        self.head.setText("Check before cutting: " + (f"{wrong} probably wrong, {look} to look at" if wrong else
                                                      f"{look} to look at" if look else "all right"))
        icons = {lv: _light(lv) for lv in COLOURS}
        self.rows.clear()
        for c in checks:
            it = QListWidgetItem(icons[c.level], tr(c.text))
            it.setToolTip(tr(c.text))
            it.setFlags(Qt.ItemIsEnabled)
            self.rows.addItem(it)
        self._fit()
        self.setVisible(bool(checks))

    def show_layers(self, layers: list[tuple[str, str, bool]]) -> None:
        """The layers that no toolpath takes: ``[(id, name, left out on purpose)]``."""
        m = self.not_cut.menu()
        m.clear()
        for lid, name, meant in layers:
            a = m.addAction(name.replace("&", "&&"))
            a.setCheckable(True)
            a.setChecked(meant)
            a.toggled.connect(lambda on, lid=lid: self.left_out.emit(lid, on))
        self.not_cut.setVisible(bool(layers))

    def _fit(self) -> None:
        """As high as its first rows (a long line takes two)."""
        self.rows.doItemsLayout()
        n = min(ROWS, self.rows.count())
        self.rows.setFixedHeight(sum(max(self.rows.visualItemRect(self.rows.item(i)).height(), 18) for i in range(n)) + 2 * self.rows.frameWidth() + 6)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def wrong(self) -> list[Check]:
        return [c for c in self.checks if c.level == "wrong"]

    def level(self) -> str:
        return worst(self.checks)
