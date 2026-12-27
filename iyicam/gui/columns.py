"""Columns of the lists in the panels as the person wants them: any width, any order, the ones not needed switched off (right
click on the headings), kept for the next time.  Until a width is changed one column fills what is left of the panel."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import QHeaderView, QMenu

from . import menus

NARROW = 24


class Columns(QObject):
    def __init__(self, tree, settings, key: str, widths: list[int], fill: int | None = 0,
                 least: int = 60):
        super().__init__(tree)
        self.tree, self.settings, self.key, self.widths, self.fill = tree, settings, key, widths, fill
        self.least = least                                 # (the narrowest the filling column gets in a narrow panel)
        self._own = False                                  # (the widths are being set here, not by the person)
        h = self.header = tree.header()
        h.setVisible(True)
        h.setStretchLastSection(False)
        h.setMinimumSectionSize(NARROW)
        h.setSectionsMovable(True)
        h.setCascadingSectionResizes(False)
        for i in range(len(widths)):
            h.setSectionResizeMode(i, QHeaderView.Interactive)
        h.setContextMenuPolicy(Qt.CustomContextMenu)
        h.customContextMenuRequested.connect(self._menu)
        self._put()
        h.sectionResized.connect(self._changed)
        h.sectionMoved.connect(self._changed)
        tree.viewport().installEventFilter(self)

    # -- what is kept
    def _kept(self) -> dict:
        m = self.settings.recall(self.key)
        return m if isinstance(m, dict) else {}

    def _put(self) -> None:
        m, n = self._kept(), len(self.widths)
        w = m.get("widths")
        self.mine = isinstance(w, list) and len(w) == n and all(isinstance(x, int) and 0 <= x <= 3000 for x in w)
        order, hidden = m.get("order"), m.get("hidden")
        self._own = True
        try:
            for i in range(n):
                self.tree.setColumnHidden(i, isinstance(hidden, list) and i in hidden and i != 0)
                self.tree.setColumnWidth(i, max(NARROW, w[i]) if self.mine and w[i] else self.widths[i])
            order = order if isinstance(order, list) and all(isinstance(x, int) for x in order) and sorted(order) == list(range(n)) \
                else range(n)
            for at, col in enumerate(order):
                self.header.moveSection(self.header.visualIndex(col), at)
        finally:
            self._own = False
        self._fit()

    def _keep(self) -> None:
        m, n = self._kept(), range(len(self.widths))
        old = m.get("widths") if self.mine and isinstance(m.get("widths"), list) else self.widths
        hidden = [i for i in n if self.tree.isColumnHidden(i)]
        if self.mine:
            m["widths"] = [old[i] if i in hidden else self.tree.columnWidth(i) for i in n]
        else:
            m.pop("widths", None)
        m["order"] = [self.header.logicalIndex(i) for i in n]
        m["hidden"] = hidden
        self.settings.remember(self.key, m, save=False)

    def _changed(self, *what) -> None:
        if self._own or self.header.count() != len(self.widths):
            return
        if self.sender_is_resize(what):
            self.mine = True
        self._keep()

    def sender_is_resize(self, what) -> bool:
        """(both signals bring three numbers: a resize brings the two widths of a column, a move its two places)"""
        return len(what) == 3 and self.tree.columnWidth(what[0]) == what[2] and what[2] >= NARROW

    # -- the column that fills the rest
    def _fit(self) -> None:
        if self.mine or self.fill is None:
            return
        rest = self.tree.viewport().width() - sum(self.tree.columnWidth(i) for i in range(len(self.widths))
                                                  if i != self.fill and not self.tree.isColumnHidden(i))
        self._own = True
        try:
            self.tree.setColumnWidth(self.fill, max(self.least, rest))
        finally:
            self._own = False

    def eventFilter(self, obj, ev) -> bool:
        if ev.type() == QEvent.Resize and not self.mine:
            QTimer.singleShot(0, self, self._fit)
        return False

    # -- the menu of the headings
    def show(self, col: int, on: bool) -> None:
        self._own = True
        try:
            self.tree.setColumnHidden(col, not on)
            if on and self.tree.columnWidth(col) < NARROW:
                self.tree.setColumnWidth(col, self.widths[col])
        finally:
            self._own = False
        self._fit()
        self._keep()

    def fit_contents(self) -> None:
        for i in range(len(self.widths)):
            if not self.tree.isColumnHidden(i):
                self.tree.resizeColumnToContents(i)
        self.mine = True
        self._keep()

    def reset(self) -> None:
        m = self._kept()
        for k in ("widths", "order", "hidden"):
            m.pop(k, None)
        self.settings.remember(self.key, m, save=False)
        self._put()

    def menu(self) -> QMenu:
        m = QMenu(self.tree)
        head = self.tree.headerItem()
        for i in range(1, len(self.widths)):               # (the name is always shown)
            a = m.addAction(head.text(i) or f"{i + 1}")
            a.setCheckable(True)
            a.setChecked(not self.tree.isColumnHidden(i))
            a.toggled.connect(lambda on, c=i: self.show(c, on))
        m.addSeparator()
        m.addAction("Fit the Columns to What They Hold", self.fit_contents)
        m.addAction("Reset the Columns", self.reset)
        return m

    def _menu(self, pos) -> None:
        menus.show_menu(self.menu(), self.header.mapToGlobal(pos))
