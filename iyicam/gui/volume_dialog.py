"""The material the toolpaths cut away (the volume of the chips), toolpath by toolpath and sheet by sheet."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout)

from .wheelguard import QComboBox


def volume_text(mm3: float) -> str:
    """A volume as people read it: cm³, and litres (dm³) when it is that much."""
    cm3 = mm3 / 1000.0
    return f"{cm3:,.1f} cm³" + (f"  ({cm3 / 1000.0:,.2f} L)" if cm3 >= 100 else "")


class RemovedMaterialDialog(QDialog):
    COLUMNS = ["Sheet", "Toolpath", "Tool", "Removed material"]

    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.setWindowTitle("Removed Material")
        lay = QVBoxLayout(self)
        note = QLabel("The volume of the material every calculated toolpath cuts away (the chips), worked out on a fine grid "
                      "of the sheet as the simulation does: the shape of the tool counts, and only the material of the "
                      "sheet (down to its bottom). Where toolpaths cut the same place, the total of the sheet counts it "
                      "once.")
        note.setWordWrap(True)
        lay.addWidget(note)
        row = QHBoxLayout()
        self.which = QComboBox()
        self.which.addItem("Current sheet", "current")
        self.which.addItem("All sheets", "all")
        row.addWidget(self.which, 1)
        go = QPushButton("Calculate")
        go.clicked.connect(self.calculate)
        row.addWidget(go)
        lay.addLayout(row)
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        lay.addWidget(self.table, 1)
        self.total = QLabel()
        self.total.setWordWrap(True)
        lay.addWidget(self.total)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.resize(640, 420)
        self.rows: list[tuple] = []           # (sheet, toolpath name, mm³), what was calculated last
        self.sheet_totals: dict[str, float] = {}

    def _sheets(self):
        if self.which.currentData() == "current" or not self.ctrl.has_sheet:
            return [self.ctrl.sheet] if self.ctrl.has_sheet else []
        from ..core.scope import sheets_with
        return sheets_with(self.ctrl.project, self.ctrl.sheet)

    def calculate(self) -> None:
        from ..cam.volume import removed_volume
        from .busy import run_busy
        ctrl = self.ctrl
        project = ctrl.project
        work = []
        for sh in self._sheets():
            tps = [tp for tp in ctrl.sheet_toolpaths(sh) if tp.moves]
            if tps:
                work.append((sh, tps))
        state: dict = {"label": "Working out the removed material ...", "k": 0, "n": sum(len(t) + 1 for _s, t in work)}

        def job():
            out, totals = [], {}
            for sh, tps in work:
                th = project.sheet_thickness(sh)
                size = (sh.width, sh.height)
                for tp in tps:
                    if state["cancel"].is_set():
                        return None
                    out.append((sh, tp, removed_volume([tp], th, size, sh.outline, cancel=state["cancel"].is_set)))
                    state["k"] += 1
                totals[sh.id] = removed_volume(tps, th, size, sh.outline, cancel=state["cancel"].is_set) if len(tps) > 1 \
                    else out[-1][2]
                state["k"] += 1
            return out, totals
        got = run_busy(job, self, state=state)
        if got is None:
            return
        out, totals = got
        self.rows = [(sh, tp.name, v) for sh, tp, v in out]
        self.sheet_totals = totals
        self.table.setRowCount(len(out))
        for r, (sh, tp, v) in enumerate(out):
            for c, text in enumerate((sh.name, tp.name, f"T{tp.tool.number} {tp.tool.label}", volume_text(v))):
                it = QTableWidgetItem(text)
                if c == 3:
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(r, c, it)
        self.table.resizeColumnToContents(3)
        if not out:
            self.total.setText("No calculated toolpaths on these sheets: Toolpaths > Recalculate All (F5) first.")
            return
        lines = [f"<b>{sh.name}</b>: {volume_text(totals[sh.id])}" for sh, _t in work]
        if len(work) > 1:
            from ..i18n import tr
            lines.append(f"<b>{tr('All sheets')}</b>: {volume_text(sum(totals.values()))}")
        from ..i18n import tr
        self.total.setText(tr("Total (a place cut by several toolpaths counted once):") + "<br>" + "<br>".join(lines))
