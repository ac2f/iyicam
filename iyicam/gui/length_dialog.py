"""How many metres the toolpaths go: the selected ones, those of the sheet or all of the project. The window stays open beside the
drawing and follows the selection in the Toolpaths panel."""
from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel, QTableWidget, QTableWidgetItem,
                               QVBoxLayout)

from ..cam.lengths import Lengths, toolpath_lengths
from ..cam.moves import format_time
from ..i18n import tr
from .wheelguard import QComboBox


def metres(mm: float, units: str = "mm") -> str:
    """A long length as people say it: metres (feet when the program shows inches)."""
    return f"{mm / 304.8:.2f} ft" if units == "inch" else f"{mm / 1000.0:.2f} m"


class ToolpathLengthDialog(QDialog):
    COLUMNS = ["Sheet", "Toolpath", "Tool", "Cutting", "Rapid", "Time"]

    def __init__(self, window):
        super().__init__(window)
        self.window_ = window
        self.lengths = Lengths()                    # what is shown
        self.setWindowTitle("Toolpath Length")
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        self.which = QComboBox()
        self.which.addItem("Selected toolpaths", "selected")
        self.which.addItem("Toolpaths of this sheet", "sheet")
        self.which.addItem("All toolpaths", "all")
        self.which.currentIndexChanged.connect(self.refresh)
        row.addWidget(self.which, 1)
        self.off = QCheckBox("Count the switched off ones too")
        self.off.toggled.connect(self.refresh)
        row.addWidget(self.off)
        lay.addLayout(row)
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        lay.addWidget(self.table, 1)
        self.total = QLabel()
        self.total.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.total)
        self.note = QLabel()
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.resize(660, 420)
        self._later = QTimer(self)                  # (the panel makes its list anew in many steps: once after them)
        self._later.setSingleShot(True)
        self._later.setInterval(30)
        self._later.timeout.connect(self._follow)
        tree = window.toolpaths_panel.tree          # (made anew with every change of the toolpaths, the sheet and the tab)
        tree.itemSelectionChanged.connect(self._later.start)
        tree.model().rowsInserted.connect(lambda *_: self._later.start())
        tree.model().modelReset.connect(self._later.start)

    def open_for(self, which: str = "") -> None:
        """Show the window. ``which``: ``selected``, ``sheet`` or ``all`` ("": the selected ones, all when there are none)."""
        if not which:
            which = "selected" if self.window_.toolpaths_panel.selected_ids() else "all"
        self.which.setCurrentIndex(self.which.findData(which))
        self.refresh()
        self.show()
        self.raise_()
        self.activateWindow()

    def _follow(self) -> None:
        if self.isVisible():
            self.refresh()

    def _asked(self) -> tuple[list, list]:
        """The toolpaths and the sheets that are counted."""
        from ..cam.job import shown_on
        from ..core.scope import scope_of, sheets_with, toolpath_in_scope
        c = self.window_.ctrl
        which = self.which.currentData()
        sheets = sheets_with(c.project, c.sheet)
        tdefs = [t for t in c.project.toolpaths if toolpath_in_scope(c.project, t, scope_of(c.sheet))]
        if which == "selected":
            ids = set(self.window_.toolpaths_panel.selected_ids())
            return [t for t in tdefs if t.id in ids], sheets
        if which == "sheet":
            return [t for t in tdefs if c.sheet is not None and shown_on(c.project, t, c.sheet)], [c.sheet] if c.sheet else []
        return tdefs, sheets

    def refresh(self, *_args) -> None:
        from ..post.naming import toolpath_name
        c = self.window_.ctrl
        selected = self.which.currentData() == "selected"
        self.off.setEnabled(not selected)           # (what was picked by hand is counted)
        tdefs, sheets = self._asked()
        self.lengths = got = toolpath_lengths(c.project, c.results, tdefs, sheets, selected or self.off.isChecked())
        u = c.settings.units
        self.table.setRowCount(len(got.rows))
        for r, x in enumerate(got.rows):
            texts = (x.sheet.name, toolpath_name(c.project, x.tdef, x.sheet), x.tdef.tool.label, metres(x.stats.feed_length, u),
                     metres(x.stats.rapid_length, u), format_time(x.stats.time_s))
            for k, text in enumerate(texts):
                it = QTableWidgetItem(text)
                if k >= 3:
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(r, k, it)
        t = got.total
        self.total.setText(f"<span style='font-size:large'><b>{escape(tr('Total cutting length'))}: {metres(t.feed_length, u)}</b></span>"
                           f"<br>{escape(tr('Rapid'))}: {metres(t.rapid_length, u)} &nbsp; {escape(tr('Time'))}: {format_time(t.time_s)}")
        notes = []
        if not tdefs:
            notes.append(tr("Select toolpaths in the Toolpaths panel: this window follows the selection.") if selected
                         else tr("There are no toolpaths here."))
        if got.missing:
            names = ", ".join(t.name for t in got.missing[:5]) + (" ..." if len(got.missing) > 5 else "")
            notes.append("<b>" + escape(tr(f"Not in the total, not calculated or cutting nothing: {names}")) + "</b>")
        old = set(getattr(c, "stale_ids", ())) if c.stale else set()
        if any(x.tdef.id in old for x in got.rows):
            notes.append("<b>" + escape(tr("Some of these changed since they were calculated: F5 calculates them again.")) + "</b>")
        if got.off:
            notes.append(escape(tr(f"{len(got.off)} switched off toolpath(s) not counted")))
        if got.rows:
            notes.append(escape(tr("Every pass and the way down into the material are counted in the cutting length.")))
        self.note.setText("<br>".join(notes))
