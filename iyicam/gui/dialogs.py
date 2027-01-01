"""Dialogs: commands, sheets, material, tools, toolpaths, nesting, export, plugins, posts, text."""
from __future__ import annotations

import html
import copy
import json
import math
import os
import shutil
import threading
import tomllib
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QFontDatabase, QGuiApplication, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QDialog, QDialogButtonBox,
                                QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
                                QListWidget, QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QProgressDialog,
                                QPushButton, QRadioButton, QScrollArea, QSplitter, QStyledItemDelegate, QTableWidget,
                                QTableWidgetItem,
                                QTabWidget, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
from .wheelguard import QComboBox, QDoubleSpinBox, QFontComboBox, QSpinBox

from ..i18n import language, tr
from ..core import clip, paths
from ..core.document import XY_ORIGINS, Selection, ToolpathDef
from ..core.params import Param
from ..core.stock import StockItem, load_stock, save_stock
from ..core.tooling import TOOL_TYPES, Tool
from ..nesting.align import align_params
from ..nesting.nest import DEFAULT_DIRECTION, DIRECTIONS, NestCancelled, NestSettings, direction_of
from ..nesting.parts import (ROTATION_MODES, RULE_USES_VALUE, apply_nesting, parse_angles, prepare_nesting,
                             run_nesting, squeeze_lines, lines_and_waste)
from ..nesting.stock import draw_rest, leftover_of_sheet, stock_from_vectors, use_up
from ..post import editing
from . import collector
from .files import open_file, save_file
from .material_info import material_summary
from .forms import ParamForm
from .posts import BlocksEditor, ExplainedGcode, OptionsForm
from .previews import PreviewDelegate
from .profiles import ProfileBar


def fit(dlg: QDialog, width: int, height: int) -> None:
    """Open a dialog at this size, or as much of it as the screen has (its title bar too)."""
    screen = QGuiApplication.primaryScreen()
    if screen is not None:                          # (a dialog from a bigger screen must still fit this one)
        area = screen.availableGeometry()
        width, height = min(width, area.width()), min(height, area.height() - 32)
    dlg.resize(max(width, 200), max(height, 150))


class RemembersSize:
    """A dialog that opens at the size it had when it was closed the last time."""

    def keep_size(self, ctrl, key: str, width: int, height: int) -> None:
        self._size_ctrl, self._size_key = ctrl, "size:" + key
        saved = ctrl.settings.recall(self._size_key)
        try:
            width, height = int(saved["width"]), int(saved["height"])
        except (KeyError, TypeError, ValueError, OverflowError):
            saved = None
        if not saved:                               # (nothing kept yet: no part of a row hidden)
            width = max(width, self.sizeHint().width())
        fit(self, width, height)

    def done(self, result: int) -> None:
        key = getattr(self, "_size_key", None)
        if key:
            self._size_ctrl.settings.remember(key, {"width": self.width(), "height": self.height()})
        super().done(result)


def buttons(dlg: QDialog, ok_text: str = "OK") -> QDialogButtonBox:
    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    bb.button(QDialogButtonBox.Ok).setText(ok_text)
    bb.accepted.connect(dlg.accept)
    bb.rejected.connect(dlg.reject)
    return bb


class _Worker(threading.Thread):
    def __init__(self, fn):
        super().__init__(daemon=True)
        self.fn, self.result, self.error = fn, None, None

    def run(self) -> None:
        try:
            self.result = self.fn()
        except BaseException as e:  # noqa: BLE001  (handed to the caller)
            self.error = e


def run_in_thread(fn, prog: QProgressDialog, state: dict):
    """Run ``fn()`` in a thread while the interface stays alive.

    ``state`` has ``k`` / ``n`` (progress, written by the thread) and ``cancel`` (a threading.Event set
    here when the progress dialog is cancelled, for the thread to look at)."""
    worker = _Worker(fn)
    collector.start(worker)
    while worker.is_alive():
        QApplication.processEvents()
        if prog.wasCanceled():
            state["cancel"].set()
        else:
            prog.setMaximum(max(1, state["n"]))
            prog.setValue(min(state["k"], max(1, state["n"])))
        worker.join(0.02)
    QApplication.processEvents()
    collector.look()
    if worker.error is not None:
        raise worker.error
    return worker.result


def nest_signature(objs, sheets) -> int:
    """What a nesting depends on, as one number: the vectors (their outlines and layers) and the sheets (their size and
    outline). Compared when a nesting in the background is over: was anything changed meanwhile?"""
    def contour(c):
        return (c.closed, tuple((type(s).__name__, s.a, s.b, getattr(s, "bulge", None), getattr(s, "c1", None),
                                 getattr(s, "c2", None)) for s in c.segs))
    vec = tuple((o.id, o.layer_id, tuple(contour(c) for c in o.contours)) for o in objs)
    sh = tuple((s.id, s.width, s.height, len(s.vectors), repr(s.outline)) for s in sheets)
    return hash((vec, sh))


class NestJob:
    """A nesting in the background (``NestingDialog.start``): a thread does the work (with the helper processes on every
    processor), a timer here looks after it; when it is over the layout is put into its project, in the interface."""

    def __init__(self, dialog, prep, done, show_progress=None):
        self.dialog, self.prep, self.done, self.show_progress = dialog, prep, done, show_progress
        self.state = prep["state"]
        self.ctrl = dialog.ctrl
        self.result = None
        self.worker = _Worker(prep["compute"])
        collector.start(self.worker)
        self.timer = QTimer()
        self.timer.timeout.connect(self._tick)
        self.timer.start(100)

    @property
    def running(self) -> bool:
        return self.timer.isActive()

    def cancel(self) -> None:
        self.state["cancel"].set()

    def enough(self) -> None:
        """No more looking: the best layout so far is put in."""
        self.state["enough"].set()

    def progress(self) -> float:
        return min(1.0, self.state["k"] / max(1, self.state["n"]))

    def wait(self, seconds: float | None = None) -> None:
        """(tests) The job to its end, the interface going on meanwhile."""
        import time
        end = None if seconds is None else time.monotonic() + seconds
        while self.running and (end is None or time.monotonic() < end):
            QApplication.processEvents()
            self.worker.join(0.02)
        QApplication.processEvents()

    def _tick(self) -> None:
        if self.show_progress is not None:
            self.show_progress(self.state["k"], self.state["n"])
        if self.worker.is_alive():
            return
        self.timer.stop()
        out = None
        try:
            err = self.worker.error
            if isinstance(err, NestCancelled) or self.state["cancel"].is_set():
                out = None
            elif isinstance(err, clip.TooComplex):
                QMessageBox.warning(self.dialog.parent(), "Nesting", f"This cannot be nested:\n{err}")
            elif err is not None:
                QMessageBox.critical(self.dialog.parent(), "Nesting", f"{type(err).__name__}: {err}")
            elif not self.dialog.unchanged(self.prep):
                QMessageBox.warning(self.dialog.parent(), "Nesting",
                                    "The vectors (or the sheets) of this nesting were changed while it ran: the layout "
                                    "is not put in, nothing is changed. Nest again.")
            else:
                # (the view stays where you are working now: it goes to the nested sheet only when you are still there)
                win = self.dialog.parent()
                here = getattr(win, "ctrl", None) is self.ctrl and self.ctrl.sheet is self.prep["sheet"]
                self.prep["show"] = here
                out = self.dialog.finish(self.prep, self.worker.result)
                notes = getattr(self.worker.result, "notes", None)
                if notes and hasattr(win, "statusBar"):     # (the graphics card: where it was made, or why not there)
                    win.statusBar().showMessage("Nesting: " + "; ".join(notes), 20000)
        finally:
            self.result = out
            self.done(out)


SPINDLE = {"cw": "Clockwise (M3)", "ccw": "Counter-clockwise (M4)"}
COOLANT = {"off": "Off", "mist": "Mist (M7)", "flood": "Flood (M8)"}


class _Scroll(QScrollArea):
    """A scroll area that goes up and down: never narrower than its rows, which would be cut off on the right."""

    def _wide(self, w: int) -> int:
        return min(w + self.verticalScrollBar().sizeHint().width() + 10, 760)

    def minimumSizeHint(self) -> QSize:
        h = super().minimumSizeHint()
        w = self.widget()
        return QSize(max(h.width(), self._wide(w.minimumSizeHint().width())), h.height()) if w is not None else h

    def sizeHint(self) -> QSize:
        h = super().sizeHint()
        w = self.widget()
        return QSize(max(h.width(), self._wide(w.sizeHint().width())), h.height()) if w is not None else h

    def eventFilter(self, obj, ev) -> bool:
        if ev.type() == QEvent.LayoutRequest and obj is self.widget():      # (rows that come and go with a choice)
            self.updateGeometry()
        return super().eventFilter(obj, ev)


def short_choices(widget: QWidget) -> None:
    """A long choice of a list does not make the window wider: it is whole when the list is opened."""
    for box in widget.findChildren(QComboBox):
        box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        box.setMinimumContentsLength(16)
        box.view().setMinimumWidth(box.view().sizeHintForColumn(0) + 40)


def scroll(widget: QWidget) -> QScrollArea:
    sa = _Scroll()
    sa.setWidgetResizable(True)
    sa.setWidget(widget)
    sa.setFrameShape(QScrollArea.NoFrame)
    return sa


# ---------------------------------------------------------------------------
# generic command dialog
# ---------------------------------------------------------------------------

#: the commands whose window has profiles (settings kept under names)
PROFILED_COMMANDS = {"create.screw_holes"}


class CommandDialog(RemembersSize, QDialog):
    def __init__(self, ctrl, cmd, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.cmd = cmd
        self.setWindowTitle(cmd.label.rstrip("."))
        lay = QVBoxLayout(self)
        if cmd.tooltip:
            lab = QLabel(cmd.tooltip)
            lab.setWordWrap(True)
            lay.addWidget(lab)
        self.form = ParamForm(cmd.params, ctrl.settings.recall(f"command:{cmd.id}", cmd.params), ctrl.units,
                              ctrl.tools)
        self.profiles = None
        if cmd.id in PROFILED_COMMANDS:
            self.profiles = ProfileBar(ctrl, f"command:{cmd.id}", self.form, cmd.params)
            lay.addWidget(self.profiles)
        lay.addWidget(scroll(self.form))
        lay.addWidget(buttons(self))
        self.keep_size(ctrl, f"command:{cmd.id}", 560 if self.profiles else 380,
                       min(640, 120 + 34 * len(cmd.params) + (45 if cmd.tooltip else 0)))

    def values(self) -> dict:
        v = self.form.values()
        self.ctrl.settings.remember(f"command:{self.cmd.id}", v, self.cmd.params)
        return v


class CommandReportDialog(RemembersSize, QDialog):
    """What a command handed back to be read (a measurement, a count, a list): its report as text that can be selected and
    copied, with the messages and warnings it gave over the top."""

    def __init__(self, ctrl, cmd, result: dict, parent=None):
        super().__init__(parent)
        from ..core.commands import report_text
        self.result = result
        self.setWindowTitle(str(result.get("title") or cmd.label).rstrip("."))
        lay = QVBoxLayout(self)
        say = [m for m in result.get("messages") or []]
        if say:
            lab = QLabel("\n".join(say))
            lab.setWordWrap(True)
            lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
            lay.addWidget(lab)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.text.setLineWrapMode(QPlainTextEdit.NoWrap)
        said = [{"title": tr(str(sec.get("title", ""))), "rows": [[tr(str(a)), tr(str(b))] for a, b in sec.get("rows") or []]}
                for sec in result.get("report") or []]
        self.text.setPlainText(report_text({**result, "title": "", "report": said,
                                            "warnings": [tr(str(x)) for x in result.get("warnings") or []]}))
        lay.addWidget(self.text, 1)
        row = QHBoxLayout()
        copy = QPushButton("Copy")
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.text.toPlainText()))
        close = QPushButton("Close")
        close.setDefault(True)
        close.clicked.connect(self.accept)
        row.addWidget(copy)
        row.addStretch(1)
        row.addWidget(close)
        lay.addLayout(row)
        self.keep_size(ctrl, f"report:{cmd.id}", 460, 420)


# ---------------------------------------------------------------------------
# sheets / material
# ---------------------------------------------------------------------------

SHEET_PRESETS = [("2800 x 2100", 2800, 2100), ("3660 x 1830", 3660, 1830), ("2440 x 1220", 2440, 1220),
                 ("2500 x 1250", 2500, 1250), ("3050 x 1220", 3050, 1220), ("1220 x 610", 1220, 610)]   # (the built-in ones: see core/presets.py)


class PresetsDialog(QDialog):
    """The sheet sizes that are offered ready: add, change, remove, back to the built-in ones. They are kept for next time."""

    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        from ..core import presets
        self.ctrl = ctrl
        self.setWindowTitle("Sheet sizes")
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Name, width and height (millimetres). Plugins may add sizes of their own: they are not in this list."))
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Name", "Width", "Height"])
        self.table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(self.table)
        for name, w, h in (presets.clean(ctrl.settings.sheet_presets) or presets.BUILTIN):
            self._row(name, w, h)
        row = QHBoxLayout()
        add = QPushButton("Add")
        add.clicked.connect(lambda: self._row("New size", 1000.0, 1000.0))
        rem = QPushButton("Remove")
        rem.clicked.connect(lambda: self.table.removeRow(self.table.currentRow()) if self.table.currentRow() >= 0 else None)
        back = QPushButton("Built-in sizes")
        back.clicked.connect(self._builtin)
        for b in (add, rem, back):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addWidget(buttons(self))

    def _row(self, name: str, w: float, h: float) -> None:
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setItem(r, 0, QTableWidgetItem(name))
        self.table.setItem(r, 1, QTableWidgetItem(f"{w:g}"))
        self.table.setItem(r, 2, QTableWidgetItem(f"{h:g}"))

    def _builtin(self) -> None:
        from ..core import presets
        self.table.setRowCount(0)
        for name, w, h in presets.BUILTIN:
            self._row(name, w, h)

    def sizes(self) -> list[list]:
        from ..core import calc, presets
        raw = []
        for r in range(self.table.rowCount()):
            cells = [(self.table.item(r, c).text() if self.table.item(r, c) else "") for c in range(3)]
            raw.append([cells[0], calc.evaluate(cells[1]), calc.evaluate(cells[2])])    # (a sum is taken)
        return [list(x) for x in presets.clean(raw)]

    def accept(self) -> None:
        self.ctrl.settings.sheet_presets = self.sizes()
        self.ctrl.settings.save()
        super().accept()


class LayerScopeDialog(QDialog):
    """Where a layer is: on every sheet, on the sheets ticked, and / or on the sheets of a group. Sheets that are not in the list
    do not show the layer (nor its vectors)."""

    def __init__(self, ctrl, layer, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Layer: {layer.name}")
        lay = QVBoxLayout(self)
        self.every = QRadioButton("On every sheet")
        self.some = QRadioButton("Only on the sheets ticked, and the sheets of the group:")
        lay.addWidget(self.every)
        lay.addWidget(self.some)
        self.list = QListWidget()
        want = set(layer.sheet_ids or [])
        for s in ctrl.project.sheets:
            it = QListWidgetItem(s.name + (f"   ▣ {s.group}" if s.group else ""))
            it.setData(Qt.UserRole, s.id)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if s.id in want else Qt.Unchecked)
            self.list.addItem(it)
        lay.addWidget(self.list)
        self.group = QComboBox()
        self.group.addItem("(no group)", "")
        for g in ctrl.sheet_groups():
            self.group.addItem(g, g)
        if layer.sheet_group and self.group.findData(layer.sheet_group) < 0:
            self.group.addItem(layer.sheet_group, layer.sheet_group)
        self.group.setCurrentIndex(max(0, self.group.findData(layer.sheet_group)))
        lay.addWidget(self.group)
        (self.every if layer.sheet_ids is None and not layer.sheet_group else self.some).setChecked(True)
        for w in (self.list, self.group):
            self.some.toggled.connect(w.setEnabled)
        self.list.setEnabled(self.some.isChecked())
        self.group.setEnabled(self.some.isChecked())
        lay.addWidget(buttons(self))

    def chosen(self) -> tuple[list[str] | None, str]:
        if self.every.isChecked():
            return None, ""
        ids = [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())
               if self.list.item(i).checkState() == Qt.Checked]
        return ids, self.group.currentData() or ""


class PresetSaveDialog(QDialog):
    """What a preset keeps: every field of the toolpath with a tick (kept or not) and, for a number, a sum instead of the value
    (``material_thickness + 0.2``): it is worked out when the preset is put on a toolpath, so it follows the job."""

    def __init__(self, fields: list[dict], name: str = "", parent=None):
        super().__init__(parent)
        from ..cam import tp_presets
        self.setWindowTitle("Save as preset")
        self.fields = fields
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit(name)
        form.addRow("Name of the preset", self.name)
        lay.addLayout(form)
        lay.addWidget(QLabel("Tick what the preset keeps. A number can be a sum of the job instead: "
                             + ", ".join(v[0] for v in tp_presets.VARIABLES) + "  (e.g. material_thickness + 0.2). "
                             "The name can have them in braces: Cut {material_thickness} mm."))
        self.table = QTableWidget(len(fields), 3)
        self.table.setHorizontalHeaderLabels(["Keep", "Value", "Or a sum"])
        self.table.setVerticalHeaderLabels([f["label"] for f in fields])
        self.table.horizontalHeader().setStretchLastSection(True)
        default_on = {"name", "tool"}
        for r, f in enumerate(fields):
            it = QTableWidgetItem()
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if f["key"] in default_on or f["key"].startswith("params.") else Qt.Unchecked)
            self.table.setItem(r, 0, it)
            shown = f["value"].get("name", "tool") if f["key"] == "tool" else "" if f["value"] is None else \
                ", ".join(f"{k}: {x}" for k, x in f["value"].items()) if isinstance(f["value"], dict) else str(f["value"])
            v = QTableWidgetItem(shown)
            v.setFlags(v.flags() & ~Qt.ItemIsEditable)
            self.table.setItem(r, 1, v)
            e = QTableWidgetItem("")
            if not f["number"]:
                e.setFlags(e.flags() & ~Qt.ItemIsEditable)
            self.table.setItem(r, 2, e)
        lay.addWidget(self.table, 1)
        lay.addWidget(buttons(self))
        self.resize(560, 560)

    def chosen(self) -> dict:
        out = {}
        for r, f in enumerate(self.fields):
            if self.table.item(r, 0).checkState() != Qt.Checked:
                continue
            expr = self.table.item(r, 2).text().strip()
            out[f["key"]] = {"expr": expr} if expr and f["number"] else {"value": f["value"]}
        return out


class SheetDialog(QDialog):
    def __init__(self, ctrl, sheet, parent=None, first: bool = False):
        super().__init__(parent)
        self.ctrl, self.sheet, self.first = ctrl, sheet, first
        self.setWindowTitle("Sheet")
        u = ctrl.units
        m = ctrl.project.material
        if first:                       # (the first sheet of a blank project: its thickness is the project's, and where Z is 0)
            params = [Param("name", "Name", "str", sheet.name),
                      Param("width", "Width (X)", "length", sheet.width, min=1.0),
                      Param("height", "Height (Y)", "length", sheet.height, min=1.0),
                      Param("thickness", "Thickness", "length", ctrl.project.sheet_thickness(sheet), min=0.01),
                      Param("z_zero", "Z zero", "choice", m.z_zero,
                            choices=[("top", "Top of the material"), ("bottom", "The table (the board under the material)")],
                            help="The table: Z of the G-code is the height over the board the material lies on; the thickness "
                                 "is then only needed for the passes (Save G-code says which thickness it used)")]
            lay = QVBoxLayout(self)
            presets = QComboBox()
            presets.addItem("Preset sizes...")
            for name, w, h in ctrl.sheet_sizes():
                presets.addItem(name, (w, h))
            lay.addWidget(presets)
            self.form = ParamForm(params, None, u)
            lay.addWidget(self.form)
            presets.activated.connect(lambda i: self._preset(presets.itemData(i)))
            self.plain = QCheckBox()
            self.plain.setVisible(False)
            lay.addWidget(buttons(self))
            return
        params = [Param("name", "Name", "str", sheet.name),
                  Param("group", "In group", "str", sheet.group, help="Sheets of one group are nested onto together and can "
                                                                    "have toolpaths of their own"),
                  Param("width", "Width (X)", "length", sheet.width, min=1.0),
                  Param("height", "Height (Y)", "length", sheet.height, min=1.0),
                  Param("thickness", "Thickness", "length", ctrl.project.sheet_thickness(sheet), min=0.01,
                        help="Every sheet has its own thickness: its toolpaths cut through this")]
        lay = QVBoxLayout(self)
        presets = QComboBox()
        presets.addItem("Preset sizes...")
        for name, w, h in ctrl.sheet_sizes():
            presets.addItem(name, (w, h))
        lay.addWidget(presets)
        self.form = ParamForm(params, None, u)
        lay.addWidget(self.form)
        presets.activated.connect(lambda i: self._preset(presets.itemData(i)))
        self.plain = QCheckBox("Plain rectangle (remove the outline of this leftover)")
        self.plain.setVisible(bool(sheet.outline))
        lay.addWidget(self.plain)
        lay.addWidget(buttons(self))

    def _preset(self, wh) -> None:
        if not wh:
            return
        u = self.ctrl.units
        self.form.widgets["width"].setValue(u.to_display(wh[0]))
        self.form.widgets["height"].setValue(u.to_display(wh[1]))

    def accept(self) -> None:
        v = self.form.values()
        if self.first:
            with self.ctrl.edit("Sheet properties"):
                s = self.sheet
                s.name, s.width, s.height = v["name"], v["width"], v["height"]
                s.thickness = v["thickness"]
                self.ctrl.project.material.thickness = v["thickness"]    # (what a sheet of a project kept without one is)
                self.ctrl.project.material.z_zero = v["z_zero"]
            self.ctrl.sheet_changed.emit()
            super().accept()
            return
        with self.ctrl.edit("Sheet properties"):
            s = self.sheet
            s.name, s.width, s.height = v["name"], v["width"], v["height"]
            if (v["group"] or "").strip() != s.group:
                s.group = (v["group"] or "").strip()
                self.ctrl.stale = bool(self.ctrl.project.toolpaths)
            from ..cam.job import set_thickness            # (as Material Setup: a depth of the old thickness follows)
            _, followed = set_thickness(self.ctrl.project, s, v["thickness"], "this")
            if followed:
                self.ctrl.message.emit(f"{len(followed)} toolpath(s) cut as deep as the new thickness: "
                                       + ", ".join(t.name for t in followed[:5]))
            if self.plain.isChecked():
                s.outline = None
        if self.ctrl.project.toolpaths:
            self.ctrl.refresh_stale()
        self.ctrl.sheet_changed.emit()
        super().accept()


class MaterialDialog(RemembersSize, QDialog):
    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        m = ctrl.project.material
        s = ctrl.sheet
        self.setWindowTitle("Material Setup")
        from ..core.scope import sheets_with
        origin_labels = {o: o.replace("_", " ").title() for o in XY_ORIGINS}
        params = [
            Param("width", "Sheet width (X)", "length", s.width, min=1.0, group="Sheet"),
            Param("height", "Sheet height (Y)", "length", s.height, min=1.0, group="Sheet",
                  visible={"rotary": False}),
            Param("thickness", "Thickness of this sheet", "length", ctrl.project.sheet_thickness(s), min=0.01, group="Sheet",
                  visible={"rotary": False}, help="Every sheet has its own thickness (Sheets panel: Properties for the others)"),
        ] + ([Param("thickness_for", "A new thickness is for", "choice", "same", group="Sheet", visible={"rotary": False},
                    choices=[("same", "This sheet and the others of the same thickness"),
                             ("all", "Every sheet"), ("this", "This sheet only")],
                    help="The sheets of a job are mostly of one material: a new thickness goes to the sheets that had the "
                         "old one too, and to a toolpath that was cut exactly as deep as the old thickness")]
             if len(sheets_with(ctrl.project, s)) > 1 else []) + [
            Param("z_zero", "Z zero", "choice", m.z_zero,
                  choices=[("top", "Top of the material"), ("bottom", "Bottom (machine bed / rotary axis)")],
                  group="Material"),
            Param("xy_origin", "XY origin", "choice", m.xy_origin, choices=list(origin_labels.items()),
                  group="Material"),
            Param("safe_z", "Safe Z (above surface)", "length", m.safe_z, min=0.1, group="Heights",
                  help="The height above the material surface the tool retracts to and travels at between cuts. "
                       "A toolpath can have a safe Z of its own (on its Settings tab)."),
            Param("clearance", "Rapid-down clearance", "length", m.clearance, min=0.0, group="Heights",
                  help="The tool rapids down to this height above the material and then plunges"),
            Param("home_x", "Home X", "length", m.home[0], group="Home position"),
            Param("home_y", "Home Y", "length", m.home[1], group="Home position"),
            Param("home_z", "Home Z (above surface)", "length", m.home[2], group="Home position"),
            Param("rapid_rate", "Machine rapid rate", "feed", m.rapid_rate, min=1.0, group="Machine",
                  help="Only used for machining time estimates"),
            Param("corner_mode", "Corners", "choice", m.corner_mode,
                  choices=[("", "As the machine is set (the estimate slows down for corners)"),
                           ("blend", "Straight through without slowing (G64, like ArtCAM)"),
                           ("exact", "A stop at every corner (G61)")], group="Machine",
                  help="Written into the G-code after the start of the file (G64 / G61), and the time estimate follows it"),
            Param("z_rapid_rate", "Rapid rate of Z alone", "feed", m.z_rapid_rate, min=0.0, group="Machine",
                  help="Time estimates: Z is often slower than X and Y (0: the same)"),
            Param("accel", "Acceleration (mm/s²)", "float", m.accel, min=1.0, max=100000.0, decimals=0, group="Machine",
                  help="Time estimates: how fast the machine speeds up and slows down. Calibrate from a real time finds it."),
            Param("corner_dev", "Corner deviation", "length", m.corner_dev, min=0.0001, group="Machine",
                  help="Time estimates: how far the machine may cut off a corner (sets the speed it keeps through corners)"),
            Param("time_scale", "Time estimate correction", "float", m.time_scale, min=0.05, max=20.0, decimals=3, group="Machine",
                  help="What the machine really took over what the estimate says (1: none). Calibrate from a real time sets it when "
                       "the acceleration alone cannot."),
            Param("rotary", "Wrap around a rotary axis", "bool", m.rotary, group="Rotary",
                  help="The sheet is the unrolled cylinder: X along the axis, Y around it (written as A)"),
            Param("rotary_diameter", "Cylinder diameter", "length", m.rotary_diameter, min=1.0, group="Rotary",
                  visible={"rotary": True}, help="Sets the sheet height to the circumference"),
        ]
        lay = QVBoxLayout(self)
        self.form = ParamForm(params, None, ctrl.units)
        lay.addWidget(scroll(self.form))
        cal = QPushButton("Calibrate the time estimate from a real time...")
        cal.setToolTip("Type how long the calculated toolpaths of this sheet really took: the acceleration of the machine is "
                       "found from it, and the estimates after that come out near what the machine does")
        cal.clicked.connect(self.calibrate)
        lay.addWidget(cal)
        lay.addWidget(buttons(self))
        self.keep_size(ctrl, "material", 420, 600)

    def calibrate(self) -> None:
        """Find the acceleration at which the toolpaths of this sheet take the time that was measured."""
        from ..cam import timing
        c = self.ctrl
        tps = [tp for tp in c.sheet_toolpaths() if tp.moves]
        if not tps:
            QMessageBox.information(self, "Calibrate", "Calculate the toolpaths of this sheet first: the calibration is made on them.")
            return
        text, ok = QInputDialog.getText(self, "Calibrate", "How long did the toolpaths of this sheet really take?\n"
                                        "(h:mm:ss or m:ss; a plain number is minutes)")
        if not ok or not text.strip():
            return
        seconds = timing.parse_duration(text)
        if seconds is None or seconds <= 0:
            QMessageBox.warning(self, "Calibrate", f"'{text}' is not a time.")
            return
        v = self.form.values()
        base = timing.Machine(v["rapid_rate"], v["z_rapid_rate"], v["accel"], v["corner_dev"], 1.0,
                              {"blend": "blend", "exact": "stop"}.get(v["corner_mode"] or "", "slow"))
        mc = timing.calibrate_all([tp.moves for tp in tps], seconds, base,
                                  corner_stop=[c.project.machine_for(tp).corner_stop for tp in tps])
        self.form.widgets["accel"].setValue(mc.accel)
        self.form.widgets["time_scale"].setValue(mc.scale)
        QMessageBox.information(self, "Calibrate", f"Acceleration {mc.accel:.0f} mm/s²" + (
            f", correction x{mc.scale:.3f}" if abs(mc.scale - 1) > 1e-3 else "") + ".\nPress OK to keep it.")

    def accept(self) -> None:
        v = self.form.values()
        if v["clearance"] > v["safe_z"] + 1e-9:
            QMessageBox.warning(self, "Material Setup", "The rapid-down clearance cannot be higher than the safe Z: "
                                "the tool would rapid down from a height it never travels at.")
            return
        # (the toolpaths as calculated now: a new safe Z alone goes into their moves, nothing is calculated again)
        fresh = {t.id: self.ctrl._before_retune(t) for t in self.ctrl.project.toolpaths}
        with self.ctrl.edit("Material setup"):
            m = self.ctrl.project.material
            m.z_zero, m.xy_origin = v["z_zero"], v["xy_origin"]
            # (this sheet's, and the sheets of the same old thickness unless asked otherwise; a toolpath cut exactly as deep as
            # the old thickness follows: before, the other sheets and such a depth went on with the old one unseen)
            from ..cam.job import set_thickness
            _, followed = set_thickness(self.ctrl.project, self.ctrl.sheet, v["thickness"], v.get("thickness_for") or "this")
            if followed:
                self.ctrl.message.emit(f"{len(followed)} toolpath(s) cut as deep as the new thickness: "
                                       + ", ".join(t.name for t in followed[:5]))
            m.safe_z, m.clearance, m.rapid_rate = v["safe_z"], v["clearance"], v["rapid_rate"]
            m.z_rapid_rate, m.accel, m.corner_dev, m.time_scale = v["z_rapid_rate"], v["accel"], v["corner_dev"], v["time_scale"]
            m.corner_mode = v["corner_mode"] or ""
            m.home = (v["home_x"], v["home_y"], v["home_z"])
            sh = self.ctrl.sheet
            if abs(sh.width - v["width"]) > 1e-9 or abs(sh.height - v["height"]) > 1e-9:   # (600 is not made 600.0: the
                sh.width, sh.height = v["width"], v["height"]        # toolpaths would look changed, and be calculated again)
            m.rotary, m.rotary_diameter = v["rotary"], v["rotary_diameter"]
            if m.rotary:  # depths are measured from the surface, the axis is one radius below
                m.thickness = m.rotary_diameter / 2
                for s in self.ctrl.project.sheets:
                    s.height, s.thickness = math.pi * m.rotary_diameter, m.thickness
        self.ctrl.settings.remember("material", {k: v[k] for k in self.ctrl.MATERIAL_MEMORY})  # for new projects
        self.ctrl.retune_project_safe_z(fresh)
        self.ctrl.sheet_changed.emit()
        super().accept()


# ---------------------------------------------------------------------------
# tools
# ---------------------------------------------------------------------------

def tool_params(t: Tool, groups: list[str] | None = None) -> list[Param]:
    tapered = ["v_bit", "engraving"]
    if groups is not None:                       # (the groups of the tool database: one of them is chosen)
        names = list(dict.fromkeys([g for g in groups] + [t.group]))
        group = Param("group", "In group", "choice", t.group, choices=[(g, g or "(no group)") for g in names], group="Tool",
                      help="New groups: 'New group...' under the list of tools")
    else:
        group = Param("group", "In group", "str", t.group, group="Tool")
    return [
        Param("name", "Name", "str", t.name, group="Tool",
              help="It may have {variables} of the tool: {type} Ø{diameter} -> End Mill Ø6 (the {…} button puts them in)"),
        Param("type", "Type", "choice", t.type, choices=list(TOOL_TYPES.items()), group="Tool"),
        Param("number", "Tool number", "int", t.number, min=0, max=999, group="Tool"),
        group,
        Param("diameter", "Diameter", "length", t.diameter, min=0.01, group="Geometry"),
        Param("angle", "Included angle", "angle", t.angle, min=1.0, max=179.0, group="Geometry",
              visible={"type": tapered + ["drill"]}),
        Param("tip_diameter", "Tip (flat) diameter", "length", t.tip_diameter, min=0.0, group="Geometry",
              visible={"type": tapered}),
        Param("corner_radius", "Corner radius", "length", t.corner_radius, min=0.0, group="Geometry",
              visible={"type": "bull_nose"}),
        Param("flute_length", "Flute length", "length", t.flute_length, min=0.0, group="Geometry"),
        Param("flutes", "Flutes", "int", t.flutes, min=1, max=12, group="Geometry"),
        Param("stepdown", "Stepdown", "length", t.stepdown, min=0.01, group="Cutting"),
        Param("stepover", "Stepover", "length", t.stepover, min=0.001, group="Cutting"),
        Param("feed_rate", "Feed rate", "feed", t.feed_rate, min=1.0, group="Cutting"),
        Param("plunge_rate", "Plunge rate", "feed", t.plunge_rate, min=1.0, group="Cutting"),
        Param("spindle_speed", "Spindle speed (rpm)", "int", t.spindle_speed, min=0, max=100000, group="Cutting"),
        Param("spindle_dir", "Spindle direction", "choice", t.spindle_dir,
              choices=list(SPINDLE.items()), group="Cutting"),
        Param("coolant", "Coolant", "choice", t.coolant,
              choices=list(COOLANT.items()), group="Cutting"),
        Param("notes", "Notes", "text", t.notes, group="Notes"),
    ]


class ToolEditor(QWidget):
    #: the size of the cutter: once a tool is chosen for a toolpath these cannot be changed there (the toolpath is
    #: calculated for that size; another size is another tool: the tool database)
    SIZE_FIELDS = ("diameter", "tip_diameter", "angle", "corner_radius")
    changed = Signal()

    def __init__(self, ctrl, tool: Tool | None = None, parent=None, lock_size: bool = False,
                 groups: list[str] | None = None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.lock_size = lock_size
        self.groups = groups
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        # the name: {variables} of the tool, and what the name becomes
        row = QHBoxLayout()
        self.name_shown = QLabel()
        self.name_shown.setStyleSheet("color: gray")
        row.addWidget(self.name_shown, 1)
        var_b = QToolButton()
        var_b.setText("{…}")
        var_b.setToolTip("Put a variable of the tool in its name (the diameter, the type, the number ...)")
        var_b.setPopupMode(QToolButton.InstantPopup)
        vmenu = QMenu(var_b)
        from ..core.tooling import TOOL_NAME_VARIABLES
        for name, en, _tr in TOOL_NAME_VARIABLES:
            vmenu.addAction(f"{{{name}}}  {en}", lambda n=name: self._insert_variable(n))
        var_b.setMenu(vmenu)
        row.addWidget(var_b)
        self.lay.addLayout(row)
        self._form = None                                  # (its fields are made when they are first seen or asked for:
        self._tool = None                                  #  a window that only might show them opens quicker)
        self.set_tool(tool or Tool())

    def _insert_variable(self, name: str) -> None:
        w = self.form.widgets.get("name")
        if isinstance(w, QLineEdit):
            w.insert("{" + name + "}")
            w.setFocus()

    def _show_name(self, *_) -> None:
        try:
            t = self.tool()
        except Exception:  # noqa: BLE001  (a form half filled in)
            return
        self.name_shown.setText(f"Name: <b>{t.label}</b>" if t.label != t.name else "")

    def set_groups(self, groups: list[str]) -> None:
        """The groups of the tool database changed: the Group field offers them."""
        self.groups = groups
        self.set_tool(self.tool())

    @property
    def form(self) -> ParamForm:
        if self._form is None:
            self._make_form()
        return self._form

    def showEvent(self, ev) -> None:
        self.form  # noqa: B018  (made now)
        super().showEvent(ev)

    def set_tool(self, t: Tool) -> None:
        self._tool = t
        if self._form is not None:
            self.lay.removeWidget(self._form)
            self._form.deleteLater()
            self._form = None
        if self.isVisible():
            self._make_form()
        else:
            self._show_name()

    def _make_form(self) -> None:
        self._form = ParamForm(tool_params(self._tool, self.groups), None, self.ctrl.units)
        self._form.changed.connect(self._show_name)
        self._form.changed.connect(self.changed)
        if self.lock_size:
            for name in self.SIZE_FIELDS:
                w = self.form.widgets.get(name)
                if w is not None:
                    w.setEnabled(False)
                    w.setToolTip("The size of the tool cannot be changed here: choose another tool (Select from "
                                 "database...) or change it in the tool database")
        self.lay.addWidget(self.form)
        self._show_name()

    def tool(self) -> Tool:
        t = self._tool.copy()
        for k, v in (self._form.values() if self._form is not None else {}).items():
            setattr(t, k, v)
        return t


class FeedsDialog(QDialog):
    """Chip load based feeds and speeds for a tool."""

    def __init__(self, ctrl, tool: Tool, parent=None):
        super().__init__(parent)
        from ..core.feeds import MATERIALS
        self.ctrl = ctrl
        self.setWindowTitle(f"Feeds & Speeds — {tool.name}")
        params = [Param("material", "Material", "choice", "mdf", choices=[(k, v[0]) for k, v in MATERIALS.items()]),
                  Param("diameter", "Diameter", "length", tool.diameter, min=0.1),
                  Param("flutes", "Flutes", "int", tool.flutes, min=1, max=12),
                  Param("rpm", "Spindle speed (rpm)", "int", tool.spindle_speed or 18000, min=1000, max=100000)]
        lay = QVBoxLayout(self)
        self.params = params
        self.form = ParamForm(params, ctrl.settings.recall("feeds", params[:1]), ctrl.units)   # the material
        lay.addWidget(self.form)
        self.result_label = QLabel()
        self.result_label.setTextFormat(Qt.RichText)
        lay.addWidget(self.result_label)
        note = QLabel("<i>Starting values only — check the tool maker's recommendations.</i>")
        lay.addWidget(note)
        lay.addWidget(buttons(self, "Apply to tool"))
        self.form.changed.connect(self.update_result)
        self.update_result()

    def suggestion(self):
        from ..core.feeds import suggest
        v = self.form.values()
        return suggest(v["material"], v["diameter"], v["flutes"], v["rpm"]), v

    def update_result(self) -> None:
        c, v = self.suggestion()
        u = self.ctrl.units
        self.result_label.setText(
            f"Chip load <b>{c.chip_load:.3f} mm</b><br>Feed rate <b>{u.fmt_feed(c.feed_rate)}</b>, "
            f"plunge {u.fmt_feed(c.plunge_rate)}<br>Stepdown {u.fmt(c.stepdown)}, stepover {u.fmt(c.stepover)}"
            f"<br>Surface speed {c.surface_speed:.0f} m/min")

    def apply_to(self, t: Tool) -> Tool:
        c, v = self.suggestion()
        self.ctrl.settings.remember("feeds", v, self.params[:1])
        t = t.copy()
        t.feed_rate, t.plunge_rate = round(c.feed_rate), round(c.plunge_rate)
        t.stepdown, t.stepover = round(c.stepdown, 2), round(c.stepover, 2)
        t.spindle_speed, t.flutes = int(v["rpm"]), int(v["flutes"])
        return t


class ToolDatabaseDialog(RemembersSize, QDialog):
    """Edit the tool library; in pick mode the selected tool is returned."""

    def __init__(self, ctrl, parent=None, pick: bool = False, select_id: str | None = None, title: str = ""):
        super().__init__(parent)
        self.ctrl = ctrl
        self.setWindowTitle(title or ("Select Tool" if pick else "Tool Database"))
        ctrl.tools.sync()                                         # (another iyiCAM may have added some since)
        self.lib_tools = [t.copy() for t in ctrl.tools.tools]
        self.groups: list[str] = list(ctrl.tools.groups())        # (empty groups too, in their order)
        self.current_group: str | None = None
        lay = QVBoxLayout(self)
        split = QSplitter()
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.currentItemChanged.connect(self._changed)
        if pick:
            self.tree.itemDoubleClicked.connect(lambda *_: self.accept())
        ll.addWidget(self.tree)
        row = QHBoxLayout()
        for text, slot in (("Add", self.add), ("Copy", self.copy), ("Delete", self.delete),
                           ("Feeds...", self.feeds), ("Import...", self.import_), ("Export...", self.export)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        ll.addLayout(row)
        grow = QHBoxLayout()
        for text, slot, tip in (("New group...", self.new_group, "Make a group of tools (an empty one: put tools in it with "
                                                                  "their Group field)"),
                                ("Rename group...", self.rename_group, "Rename the group that is selected (its tools move with it)"),
                                ("Delete group", self.delete_group, "Remove the group that is selected; its tools stay, "
                                                                    "out of every group")):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            grow.addWidget(b)
        grow.addStretch(1)
        ll.addLayout(grow)
        split.addWidget(left)
        self.editor = ToolEditor(ctrl, groups=self.groups)
        split.addWidget(scroll(self.editor))
        split.setSizes([260, 380])
        lay.addWidget(split)
        lay.addWidget(buttons(self, "Select" if pick else "Save"))
        self.current: Tool | None = None
        self.refresh(select_id)
        self.keep_size(ctrl, "tools", 720, 620)

    GROUP_ROLE = Qt.UserRole + 1

    def _commit_editor(self) -> None:
        if self.current is not None:
            new = self.editor.tool()
            for i, t in enumerate(self.lib_tools):
                if t.id == self.current.id:
                    self.lib_tools[i] = new
                    self.current = new
            if new.group not in self.groups:
                self.groups.append(new.group)

    def refresh(self, select_id: str | None = None, select_group: str | None = None) -> None:
        self.tree.blockSignals(True)
        self.tree.clear()
        groups: dict[str, QTreeWidgetItem] = {}
        target = None
        order = list(dict.fromkeys(self.groups + [t.group for t in self.lib_tools]))
        for name in order:
            g = QTreeWidgetItem([name or "Ungrouped"])
            g.setData(0, self.GROUP_ROLE, name)
            f = g.font(0)
            f.setBold(True)
            g.setFont(0, f)
            self.tree.addTopLevelItem(g)
            g.setExpanded(True)
            groups[name] = g
            if select_group is not None and name == select_group:
                target = g
        for t in self.lib_tools:
            it = QTreeWidgetItem([f"T{t.number}  {t.label}"])
            it.setData(0, Qt.UserRole, t.id)
            groups[t.group].addChild(it)
            if select_group is None and t.id == (select_id or (self.current.id if self.current else None)):
                target = it
        for name, g in groups.items():
            if not g.childCount():
                g.setText(0, f"{name or 'Ungrouped'}  (empty)")
        self.tree.blockSignals(False)
        if target is None and self.lib_tools:
            target = groups[self.lib_tools[0].group].child(0)
        if target is not None:
            self.tree.setCurrentItem(target)

    def _changed(self, cur, prev) -> None:
        self._commit_editor()
        if cur is not None and cur.data(0, Qt.UserRole) is None:      # (a group: what Rename / Delete group act on)
            self.current_group = cur.data(0, self.GROUP_ROLE)
            return
        tid = cur.data(0, Qt.UserRole) if cur else None
        t = next((t for t in self.lib_tools if t.id == tid), None)
        if t is not None:
            self.current = t
            self.current_group = t.group
            self.editor.set_tool(t)

    # -- groups --------------------------------------------------------------------------------------------------------
    def _group_names(self) -> list[str]:
        return list(dict.fromkeys(self.groups + [t.group for t in self.lib_tools]))

    def new_group(self) -> None:
        name, ok = QInputDialog.getText(self, "New group", "Name of the group:")
        name = (name or "").strip()
        if not ok or not name:
            return
        self._commit_editor()
        if name not in self._group_names():
            self.groups.append(name)
        self.editor.set_groups(self._group_names())
        self.refresh(select_group=name)

    def rename_group(self) -> None:
        old = self.current_group
        if old is None:
            QMessageBox.information(self, "Rename group", "Select a group (or a tool of it) first.")
            return
        name, ok = QInputDialog.getText(self, "Rename group", "New name of the group:", text=old)
        name = (name or "").strip()
        if not ok or not name or name == old:
            return
        self._commit_editor()
        for t in self.lib_tools:
            if t.group == old:
                t.group = name
        self.groups = list(dict.fromkeys(name if g == old else g for g in self._group_names()))
        self.current_group = name
        if self.current is not None:
            self.editor.groups = self._group_names()
            self.editor.set_tool(next(t for t in self.lib_tools if t.id == self.current.id))
        self.refresh(select_group=name)

    def delete_group(self) -> None:
        name = self.current_group
        if name is None:
            QMessageBox.information(self, "Delete group", "Select a group (or a tool of it) first.")
            return
        n = sum(1 for t in self.lib_tools if t.group == name)
        if n and QMessageBox.question(self, "Delete group", f"The group '{name}' has {n} tool(s): they stay, out of every "
                                                           "group. Delete the group?") != QMessageBox.Yes:
            return
        self._commit_editor()
        for t in self.lib_tools:
            if t.group == name:
                t.group = ""
        self.groups = [g for g in self._group_names() if g != name]
        self.current_group = None
        self.editor.groups = self._group_names()
        if self.current is not None:
            self.current = next(t for t in self.lib_tools if t.id == self.current.id)
            self.editor.set_tool(self.current)
        self.refresh()

    def add(self) -> None:
        self._commit_editor()
        t = Tool(name="New tool", number=max((t.number for t in self.lib_tools), default=0) + 1,
                 group=self.current_group if self.current_group is not None else "End Mills")
        self.lib_tools.append(t)
        self.current = t
        self.editor.set_tool(t)          # (before the list moves to it: or the tool shown before is written over the new one)
        self.refresh(t.id)

    def copy(self) -> None:
        self._commit_editor()
        if self.current:
            t = self.current.copy(new_id=True)
            t.name += " copy"
            self.lib_tools.append(t)
            self.refresh(t.id)

    def delete(self) -> None:
        it = self.tree.currentItem()
        if it is not None and it.data(0, Qt.UserRole) is None:    # (a group: the tool shown before it is not what is meant)
            QMessageBox.information(self, "Tool Database", "Select a tool first.")
            return
        if self.current:
            self.lib_tools = [t for t in self.lib_tools if t.id != self.current.id]
            self.current = None
            self.refresh()

    def feeds(self) -> None:
        if self.current is None:
            return
        dlg = FeedsDialog(self.ctrl, self.editor.tool(), self)
        if dlg.exec():
            t = dlg.apply_to(self.editor.tool())
            self.editor.set_tool(t)

    def import_(self) -> None:
        fn = open_file(self, self.ctrl.settings, "tools", "Import tools", "Tool library (*.json)")
        if fn:
            from ..core.tooling import ToolLibrary
            try:
                lib = ToolLibrary.load(Path(fn))
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                QMessageBox.warning(self, "Import tools", f"This is not a tool library: {exc}")
                return
            self._commit_editor()
            self.lib_tools += [t.copy(new_id=True) for t in lib.tools]
            self.refresh()

    def export(self) -> None:
        fn, _ = save_file(self, self.ctrl.settings, "tools", "Export tools", "tools.json", "Tool library (*.json)")
        if fn:
            from ..core.tooling import ToolLibrary
            self._commit_editor()
            ToolLibrary(self.lib_tools).save(Path(fn))

    def selected_tool(self) -> Tool | None:
        self._commit_editor()
        return self.current.copy() if self.current else None

    def accept(self) -> None:
        self._commit_editor()
        self.ctrl.tools.tools = self.lib_tools
        self.ctrl.tools.group_names = [g for g in self._group_names() if g]
        try:
            self.ctrl.save_tools()
        except OSError as exc:
            QMessageBox.warning(self, "Tool database", f"Could not save the tool library:\n{exc}")
        super().accept()


# ---------------------------------------------------------------------------
# toolpaths
# ---------------------------------------------------------------------------

class ToolpathDialog(RemembersSize, QDialog):
    def __init__(self, ctrl, op_id: str, tdef: ToolpathDef | None = None, parent=None, sheet_group: str = "",
                 tool: Tool | None = None):
        super().__init__(parent)
        self.setWindowFlag(Qt.Tool, True)                  # (while it is empty: changed when it is full, all of it is styled again)
        self.ctrl = ctrl
        self.op = ctrl.registry.operations[op_id]
        self.tdef = copy.deepcopy(tdef) if tdef else None
        self.setWindowTitle(f"{self.op.label} Toolpath")
        lay = QVBoxLayout(self)
        if self.op.description:
            d = QLabel(self.op.description)
            d.setWordWrap(True)
            lay.addWidget(d)
        top = QFormLayout()
        self.check = None                                  # (asked at Calculate, while the window is still open: may it close?)
        self.verdict = {"hold": None, "select": [], "told": False}
        n = sum(1 for t in ctrl.project.toolpaths if t.op == op_id) + 1
        taken = {t.name for t in ctrl.project.toolpaths}
        while f"{self.op.label.split(' (')[0]} {n}" in taken:      # (some were deleted: not a name that is there already)
            n += 1
        self._default_name = f"{self.op.label.split(' (')[0]} {n}"
        self.name = QLineEdit(self.tdef.name if self.tdef else self._default_name)
        self.name.setToolTip("The name may have {variables} of the toolpath and sums, as the file name prefixes: "
                             "Profile Ø{tool_diameter} F{feed_rate/60:.1} -> Profile Ø6 F80.0")
        nrow = QHBoxLayout()
        nrow.addWidget(self.name, 1)
        var_b = QToolButton()
        var_b.setText("{…}")
        var_b.setToolTip("Put a variable of the toolpath in the name (the speed, the tool, the depth ...)")
        var_b.setPopupMode(QToolButton.InstantPopup)
        vmenu = QMenu(var_b)
        from ..post.naming import TOOLPATH_VARIABLES
        for v in TOOLPATH_VARIABLES:
            vmenu.addAction(f"{{{v['name']}}}  {tr(v['text'][language()])}",
                            lambda n=v["name"]: (self.name.insert("{" + n + "}"), self.name.setFocus()))
        vmenu.addSeparator()
        vmenu.addAction("{feed_rate/60:.1}  Feed rate in mm/s, one decimal",
                        lambda: (self.name.insert("{feed_rate/60:.1}"), self.name.setFocus()))
        var_b.setMenu(vmenu)
        nrow.addWidget(var_b)
        top.addRow("Name", nrow)
        self.name_shown = QLabel()
        self.name_shown.setStyleSheet("color: gray")
        top.addRow("", self.name_shown)
        prow = QHBoxLayout()
        self.preset_box = QComboBox()
        self.preset_box.setToolTip("Presets of toolpaths: what a toolpath was set to, kept under a name")
        self._fill_presets()
        apply_b = QPushButton("Apply")
        apply_b.setToolTip("Put the preset on this toolpath (its sums are worked out with this material and sheet)")
        apply_b.clicked.connect(self.apply_preset)
        save_b = QPushButton("Save as preset...")
        save_b.setToolTip("Keep what this toolpath is set to under a name: you choose what is kept, and which numbers follow the job")
        save_b.clicked.connect(self.save_preset)
        del_b = QPushButton("Delete")
        del_b.clicked.connect(self.delete_preset)
        prow.addWidget(self.preset_box, 1)
        for b in (apply_b, save_b, del_b):
            prow.addWidget(b)
        top.addRow("Preset", prow)
        self.strategy: QComboBox | None = None             # (the cut order strategy, for a toolpath that cuts vector by vector)
        self._first_strategy = None
        from ..cam.profile import ProfileOp
        if issubclass(self.op, ProfileOp):
            from ..cam import sequence as seq
            from .cutorder_panel import _combo, fill_strategies
            cfg = seq.settings(self.tdef.sequence if self.tdef else {})
            self.strategy = _combo()
            fill_strategies(self.strategy)
            self.strategy.setCurrentIndex(max(1, self.strategy.findData(cfg["strategy"])))
            self._first_strategy = self.strategy.currentData()
            self.strategy.setToolTip("The order the vectors are cut in. Auto: the strategy that suits the vectors. The Cut Order "
                                     "panel has the rest (inner pieces, directions, start points ...)")
            if not cfg["auto_order"]:
                self.strategy.setEnabled(False)
                self.strategy.setToolTip("The order of this toolpath is frozen: switch on the smart order in the Cut Order panel to "
                                         "choose a strategy")
            top.addRow("Cut order strategy", self.strategy)
        self._sequence_extra: dict = {}
        self._group_extra: str | None = None
        self.keep_old = QCheckBox("Keep the original: save this as a new toolpath")
        self.auto_new = QCheckBox("Changing the name does this by itself")
        self.auto_new.setChecked(bool(ctrl.settings.rename_makes_new))
        self._first_name = self.name.text()
        self._kept_by_name = False                         # (the name ticked "keep the original", not the person)
        self.name.textChanged.connect(self._name_edited)
        self.name.textChanged.connect(self._show_name)
        if self.tdef is not None:                          # (a toolpath that is edited: the name can make a new one)
            top.addRow(self.keep_old)
            top.addRow(self.auto_new)
        lay.addLayout(top)
        self.cuts_label = QLabel()                         # (seen on every tab: what is going to be cut)
        self.cuts_label.setWordWrap(True)
        lay.addWidget(self.cuts_label)
        self.take_btn = QPushButton()                      # (a toolpath edited while other vectors are selected: its own stay)
        self.take_btn.clicked.connect(self._take_button)
        self.take_btn.hide()
        lay.addWidget(self.take_btn)
        from .depth_view import DepthView
        self.depth_view = DepthView(self._depth_source, ctrl.units)
        self.depth_on = QCheckBox("Show how it cuts, from the side")
        self.depth_on.setChecked(ctrl.settings.recall("toolpath:depth_view").get("on", True) is not False)
        self.depth_view.setVisible(self.depth_on.isChecked())
        self.depth_on.toggled.connect(self._show_depth)
        lay.addWidget(self.depth_on)
        lay.addWidget(self.depth_view)
        tabs = QTabWidget()
        lay.addWidget(tabs)
        # -- tool tab
        tool_tab = QWidget()
        tl = QVBoxLayout(tool_tab)
        row = QHBoxLayout()
        self.tool_label = QLabel()
        row.addWidget(self.tool_label, 1)
        b = QPushButton("Select from database...")
        b.clicked.connect(self.pick_tool)
        row.addWidget(b)
        tl.addLayout(row)
        self.memory_key = f"toolpath:{op_id}"
        mem = {} if self.tdef else ctrl.settings.recall(self.memory_key)
        # a new toolpath takes the tool as it is in the tool database (the one chosen for it, else the one chosen last time):
        # what was changed on the tool of another toolpath (its feed rate ...) is that toolpath's only
        tool = self.tdef.tool if self.tdef else tool or self.library_tool(ctrl, self.op, mem.get("tool_id")) \
            or self._default_tool()
        self.tool_editor = ToolEditor(ctrl, tool, lock_size=True)
        tl.addWidget(scroll(self.tool_editor))
        # -- vectors tab
        vec_tab = QWidget()
        vl = QVBoxLayout(vec_tab)
        self.rb_sel = QRadioButton()
        self.rb_layers = QRadioButton("Vectors on these layers, on this sheet:")
        grp = QButtonGroup(self)
        grp.addButton(self.rb_sel)
        grp.addButton(self.rb_layers)
        vl.addWidget(self.rb_sel)
        vl.addWidget(self.rb_layers)
        self.layer_list = QListWidget()
        sel = self.tdef.selection if self.tdef else None
        from ..core.scope import layer_in_scope, new_item_scope as _scope
        side = self.tdef.sheet_group if self.tdef is not None else (sheet_group or _scope(ctrl.sheet))
        if side and not any(x.group == side and x.isolated for x in ctrl.project.sheets):
            side = ""                                      # (a group that is not isolated: the layers of the rest)
        for l in ctrl.project.layers:
            if not layer_in_scope(ctrl.project, l, side) and not (sel is not None and l.id in sel.layer_ids):
                continue                                   # (the layers of another isolated group are not offered)
            it = QListWidgetItem(l.name)
            it.setData(Qt.UserRole, l.id)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            checked = (sel is not None and l.id in sel.layer_ids)
            it.setCheckState(Qt.Checked if checked else Qt.Unchecked)
            self.layer_list.addItem(it)
        vl.addWidget(self.layer_list)
        # where it is calculated: on the side of the project it is made on (core.scope): the sheets of the isolated group
        # open, else every sheet that is not isolated; a toolpath kept to some sheets (made before) stays on them
        from ..core.scope import new_item_scope
        self.all_sheets = QCheckBox("Calculate on every sheet")
        self.all_sheets.setChecked(self.tdef is None or self.tdef.sheet_ids is None)
        self.all_sheets.hide()
        scope = self.tdef.sheet_group if self.tdef is not None else (sheet_group or new_item_scope(ctrl.sheet))
        self.group_box = QComboBox()
        self.group_box.addItem("(not by group)", "")
        if scope:
            self.group_box.addItem(f"The isolated group: {scope}", scope)
        self.group_box.setCurrentIndex(max(0, self.group_box.findData(scope)))
        self.group_box.hide()
        if scope:
            where = (f"▣ Isolated group <b>{scope}</b>: this toolpath is the group's, calculated on its sheets only"
                     if self.tdef is None or ctrl.project.sheets and any(x.group == scope and x.isolated for x in ctrl.project.sheets)
                     else f"Calculated on the sheets of the group <b>{scope}</b>")
        elif self.tdef is not None and self.tdef.sheet_ids is not None:
            n = len(self.tdef.sheet_ids)
            where = f"Calculated on {n} sheet{'s' if n != 1 else ''} it was kept to"
        else:
            where = "Calculated on every sheet that is not isolated (isolate a sheet or a group in the Sheets panel to " \
                    "give it toolpaths of its own)"
        self.scope_label = QLabel(where)
        self.scope_label.setWordWrap(True)
        vl.addWidget(self.scope_label)
        self._scope_text = where
        self.rb_layers.toggled.connect(self._show_scope)
        self._show_scope()
        # What is cut is what is selected on the drawing, and nothing else: read when the window opens, at every change of the
        # selection and once more at Calculate. Only a toolpath that is edited in place keeps its own vectors: while nothing is
        # selected, and when something else happened to be selected before its window was opened (opened to change a depth, it
        # was made of those vectors instead, without a word); it takes others when they are selected while the window is open,
        # or by the button. Nothing selected never means "the current layer": layers are cut only when they are chosen here.
        live = {v.id for s in ctrl.project.sheets for v in s.vectors}
        self._own_ids = [i for i in self.tdef.selection.vector_ids if i in live] \
            if self.tdef and self.tdef.selection.mode == "vectors" else []
        if self._own_ids and not ctrl.selection and ctrl.sheet is not None:
            # (its vectors are selected on the drawing while its window is open: Shift+click adds one to them or takes one out;
            # with nothing selected, the first one clicked took the place of them all)
            layers = {l.id: l for l in ctrl.project.layers}
            here = {v.id for v in ctrl.sheet.vectors if v.layer_id not in layers or layers[v.layer_id].visible}
            if set(self._own_ids) <= here:
                ctrl.select(self._own_ids)
        self._picked = False                              # (vectors were chosen for it since the window was opened)
        self._layers_chosen = False                       # (layers were chosen by hand: the selection does not take over)
        self.vector_ids: list[str] = []
        self._open_sheet_id = ctrl.sheet_id               # (the sheet a new toolpath on "this sheet" means: where it was opened)
        self._last_selection = list(ctrl.selection)
        self._first_all_sheets = None
        self.follow = QCheckBox("Follow the selection on the drawing while this window is open")
        self.follow.setChecked(sel is None or sel.mode != "layers")
        self.follow.setToolTip("Select vectors on the drawing with this window open: they are the vectors of the toolpath")
        vl.addWidget(self.follow)
        ctrl.selection_changed.connect(self._follow_selection)
        self.keep_old.toggled.connect(self._copy_toggled)
        ctrl.project_replaced.connect(self._project_gone)
        self.finished.connect(self._let_go)
        (self.rb_layers if sel is not None and sel.mode == "layers" else self.rb_sel).setChecked(True)
        self._take_selection()
        self.follow.toggled.connect(lambda on: self._follow_selection(force=True) if on else None)
        self.rb_sel.clicked.connect(lambda *_: self.follow.setChecked(True))     # ("the selected": as they are now)
        self.rb_sel.toggled.connect(self._show_cuts)
        self.layer_list.itemChanged.connect(self._layer_ticked)
        self.rb_layers.clicked.connect(self._choose_layers)
        ctrl.sheet_changed.connect(self._show_scope)
        self._show_scope()
        self._show_cuts()
        # -- parameters tab
        from ..cam import tp_defaults
        # a new one: the person's own defaults; one made before that lacks a value is shown with the one it is calculated with
        params = self.op.params() if self.tdef else tp_defaults.apply(self.op.id, self.op.params())
        grp = sheet_group or (self.tdef.sheet_group if self.tdef else "")
        self.target = next((x for x in ctrl.project.sheets if grp and x.group == grp), None) or ctrl.sheet   # (the sheet it is made for)
        # a new toolpath starts from the default settings every time (allowance, depths, passes ...: nothing is carried
        # over from the last one, which could cut a part too big or too small unnoticed); the tool chosen last is kept
        self.params = [p for p in params if not (p.name == "cut_depth" and self.op.id == "profile")]
        values = dict(self.tdef.params) if self.tdef else {}
        self.form = ParamForm(params, values, ctrl.units, ctrl.tools, collapse=True)
        settings_tab = QWidget()
        sl = QVBoxLayout(settings_tab)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.addWidget(self._heights_box())
        self.corner_stop = QCheckBox("Full stop at the corners (G61 / G64)")
        self.corner_stop.setToolTip("Written between the moves of this toolpath: G61 before a move that ends in a corner, G64 after it. Everywhere else it cuts "
                                    "at its speed, and the path itself does not change. For grooves whose corners must be cut to the end: a "
                                    "machine running with constant velocity (CV) rounds them at speed. It takes a little longer.")
        self.corner_stop.setChecked(self.tdef is not None and self.tdef.corner_stop)
        sl.addWidget(self.corner_stop)
        sl.addWidget(self.form, 1)
        self.tabs = tabs
        tabs.addTab(scroll(settings_tab), "Settings")
        tabs.addTab(tool_tab, "Tool")
        tabs.addTab(vec_tab, "Vectors")
        lay.addWidget(buttons(self, "Calculate"))
        self._update_tool_label()
        self.tool_editor.changed.connect(self._update_tool_label)
        # (what a name with {variables} becomes follows the settings, the tool and the heights, not only the name: a copy
        # showed the values of the original)
        self.form.changed.connect(self._show_name)
        for sig in (self.own_heights.toggled, self.safe_z.valueChanged, self.clearance.valueChanged):
            sig.connect(self._show_name)
        self._show_name()
        for sig in (self.form.changed, self.tool_editor.changed, self.own_heights.toggled, self.safe_z.valueChanged,
                    self.clearance.valueChanged):
            sig.connect(self.depth_view.changed)
        self.keep_size(ctrl, f"toolpath:{op_id}", 480, 800)

    def _show_depth(self, on: bool) -> None:
        self.depth_view.setVisible(on)
        self.ctrl.settings.remember("toolpath:depth_view", {"on": bool(on)})

    def _depth_source(self) -> tuple:
        """What the moving picture shows: the settings as they are in the window."""
        m = self.ctrl.project.material
        safe_z, clearance = self.heights()
        return (self.op.id, self.form.values(), self.tool_editor.tool(),
                self.ctrl.project.sheet_thickness(self.target or self.ctrl.sheet),
                m.safe_z if safe_z is None else safe_z, m.clearance if clearance is None else clearance)

    def _heights_box(self) -> QGroupBox:
        """Safe Z and the rapid-down clearance: the project's (set in Material Setup) or this toolpath's own."""
        u = self.ctrl.units
        m = self.ctrl.project.material
        t = self.tdef
        own = t is not None and (t.safe_z is not None or t.clearance is not None)
        box = QGroupBox("Heights above the material surface")
        form = QFormLayout(box)
        self.heights_note = QLabel()
        self.heights_note.setWordWrap(True)
        row = QHBoxLayout()
        row.addWidget(self.heights_note, 1)
        setup = QPushButton("Material Setup...")
        setup.setToolTip("Safe Z, rapid-down clearance, Z zero, thickness and the home position of the project")
        setup.clicked.connect(self._material_setup)
        row.addWidget(setup)
        form.addRow(row)
        self.own_heights = QCheckBox("This toolpath has heights of its own")
        self.own_heights.setToolTip("Off: the toolpath travels at the safe Z of the project. On: it travels at the "
                                    "safe Z below (to clear clamps, say) and rapids down to its own clearance.")
        self.own_heights.setChecked(own)
        form.addRow(self.own_heights)
        self.safe_z = QDoubleSpinBox()
        self.clearance = QDoubleSpinBox()
        for w, v, lo in ((self.safe_z, m.safe_z if t is None or t.safe_z is None else t.safe_z, 0.1),
                         (self.clearance, m.clearance if t is None or t.clearance is None else t.clearance, 0.0)):
            w.setRange(u.to_display(lo), u.to_display(1e5))
            w.setDecimals(u.decimals)
            w.setSuffix(u.suffix)
            w.setValue(u.to_display(v))
        self.safe_z.setToolTip("The tool retracts to this height and travels at it between cuts")
        self.clearance.setToolTip("The tool rapids down to this height above the material and then plunges")
        form.addRow("Safe Z", self.safe_z)
        form.addRow("Rapid-down clearance", self.clearance)
        self.own_heights.toggled.connect(self._heights_changed)
        self._heights_changed()
        return box

    def _heights_changed(self, *_) -> None:
        u = self.ctrl.units
        m = self.ctrl.project.material
        own = self.own_heights.isChecked()
        self.safe_z.setEnabled(own)
        self.clearance.setEnabled(own)
        if not own:     # (shows what the toolpath will use)
            self.safe_z.setValue(u.to_display(m.safe_z))
            self.clearance.setValue(u.to_display(m.clearance))
        self.heights_note.setText(f"Project: safe Z <b>{u.fmt(m.safe_z)}</b>, rapid-down clearance "
                                  f"<b>{u.fmt(m.clearance)}</b>")

    def _material_setup(self) -> None:
        MaterialDialog(self.ctrl, self).exec()
        self._heights_changed()
        self.depth_view.changed()

    def heights(self) -> tuple[float | None, float | None]:
        """``(safe Z, clearance)`` of the toolpath in millimetres; ``None`` for the project's."""
        if not self.own_heights.isChecked():
            return None, None
        u = self.ctrl.units
        return u.from_display(self.safe_z.value()), u.from_display(self.clearance.value())

    def _show_name(self, *_) -> None:
        """What a name with {variables} becomes (nothing is shown for a plain name)."""
        if not hasattr(self, "name_shown") or not hasattr(self, "form"):
            return
        text = self.name.text()
        if "{" not in text:
            self.name_shown.setText("")
            return
        from ..post.naming import toolpath_name
        try:
            t = self._preview_toolpath()
            self.name_shown.setText("→ " + toolpath_name(self.ctrl.project, t, self.ctrl.sheet))
        except Exception:  # noqa: BLE001  (a form half filled in: nothing to show yet)
            self.name_shown.setText("")

    @staticmethod
    def library_tool(ctrl, op, tool_id) -> Tool | None:
        """A copy of the tool ``tool_id`` of the tool database, as it is there (when it fits the toolpath)."""
        t = ctrl.tools.get(tool_id) if isinstance(tool_id, str) else None
        if t is None or (op.tool_types is not None and t.type not in op.tool_types):
            return None
        return t.copy()

    def _remember(self) -> None:
        s = self.ctrl.settings
        s.memory.pop(self.memory_key + ":params", None)      # (settings are not carried over to new toolpaths)
        # which tool of the database was used (not the tool as it was changed for this toolpath: that is not carried over)
        s.remember(self.memory_key, {"tool_id": self.tool_editor.tool().id, "all_sheets": self.all_sheets.isChecked()})

    def _default_tool(self) -> Tool:
        lib = self.ctrl.tools.tools
        types = self.op.tool_types
        for t in lib:
            if types is None or t.type in types:
                return t.copy()
        return Tool()

    def _update_tool_label(self) -> None:
        t = self.tool_editor.tool()
        warn = ""
        if self.op.tool_types and t.type not in self.op.tool_types:
            warn = "  ⚠ not recommended for this toolpath"
        self.tool_label.setText(f"<b>{t.describe()}</b>{warn}")
        self._show_name()

    def pick_tool(self) -> None:
        dlg = ToolDatabaseDialog(self.ctrl, self, pick=True)
        if dlg.exec():
            t = dlg.selected_tool()
            if t is not None:
                self.tool_editor.set_tool(t)
                self._update_tool_label()

    def _preview_toolpath(self) -> ToolpathDef:
        """The toolpath as set in the window, for showing (the toolpath being edited is left as it is)."""
        keep = self.tdef
        self.tdef = copy.deepcopy(keep) if keep is not None else None
        try:
            return self.toolpath()
        finally:
            self.tdef = keep

    def toolpath(self) -> ToolpathDef:
        """The toolpath as set in the dialog (a new definition each time it is called for a new toolpath)."""
        layers = [self.layer_list.item(i).data(Qt.UserRole) for i in range(self.layer_list.count())
                  if self.layer_list.item(i).checkState() == Qt.Checked]
        if self.rb_layers.isChecked():
            sel = Selection("layers", [], layers)
        else:
            sel = Selection("vectors", list(self.vector_ids), [])
        group = self.group_box.currentData() or ""
        copy_of = self.tdef is not None and self.keep_old.isChecked()
        if copy_of:
            group = self._side()                           # (made here and now: not kept to the sheets of the original)
        if sel.mode == "layers":
            # (a toolpath of layers is cut on the sheet it is made on, not on every sheet those layers have vectors on;
            # one kept to some sheets stays on them)
            kept = self.tdef.sheet_ids if self.tdef is not None and not copy_of else None
            sheets = list(kept) if kept else [self._this_sheet()]
        elif copy_of:
            sheets = None
        elif group or self.all_sheets.isChecked():
            sheets = None
        elif self.tdef is not None and self.tdef.sheet_ids is not None and self._sheets_box_untouched():
            sheets = list(self.tdef.sheet_ids)            # (a toolpath of some sheets stays on them: not moved to the sheet that is open)
        else:
            sheets = [self._open_sheet_id]
            if sel.mode == "vectors" and sel.vector_ids:       # (the sheet of the vectors chosen, not the one the window opened on)
                ids = set(sel.vector_ids)
                holding = [s.id for s in self.ctrl.project.sheets if any(v.id in ids for v in s.vectors)]
                if holding and self._open_sheet_id not in holding:
                    sheets = holding
        if self.tdef is not None and not copy_of and sel.mode == "vectors" and set(sel.vector_ids) != set(self._own_ids):
            from ..core.tpvectors import place             # (other vectors than it had: it is calculated where those are)
            group, sheets = place(self.ctrl.project, group, sheets, sel.vector_ids)
        params = {k: v for k, v in self.form.values().items()}
        safe_z, clearance = self.heights()
        if self.tdef:
            t = self.tdef
            t.name, t.tool, t.params, t.selection, t.sheet_ids = self._name(), self.tool_editor.tool(), \
                params, sel, sheets
            if copy_of:
                t.enabled = True                           # (a new toolpath is on, also when the original is switched off)
            t.sheet_group = group
            t.safe_z, t.clearance = safe_z, clearance
            t.corner_stop = self.corner_stop.isChecked()
        else:
            t = ToolpathDef(self._name(), self.op.id, self.tool_editor.tool(), params, sel, True, sheets,
                            safe_z=safe_z, clearance=clearance, sheet_group=group,
                            corner_stop=self.corner_stop.isChecked())
        t.sequence.update(self._sequence_extra)             # (what a preset set of the cut order)
        if self.changed_strategy() or "strategy" in self._sequence_extra and self.strategy is not None:
            t.sequence["strategy"] = self.strategy.currentData()
        if self._group_extra is not None:
            t.group = self._group_extra
        return t

    def no_depth(self) -> bool:
        """Whether the settings send the tool no deeper than the surface (nobody typed a depth)."""
        try:
            sheet = self.target or self.ctrl.sheet
            v = self.form.values()
            d = self.op(v).planned_depth(self.ctrl.project.sheet_thickness(sheet), self.tool_editor.tool())
        except Exception:  # noqa: BLE001  (a plugin's operation: its own business)
            return False
        return d is not None and d <= (v.get("start_depth") or 0.0) + 1e-9

    def _name(self) -> str:
        return self.name.text().strip() or (self._first_name.strip() if self.tdef is not None else self._default_name)

    def peek(self) -> ToolpathDef:
        """The toolpath as it is set now, without taking it (the one edited stays as it is)."""
        return self._preview_toolpath()

    def _side(self) -> str:
        """The side of the project (an isolated group of sheets, or "" the rest) a toolpath made now belongs to."""
        from ..core.scope import new_item_scope
        return new_item_scope(self.ctrl.sheet)

    def _this_sheet(self) -> str:
        """"This sheet" of a toolpath of layers: the one open now, unless it is of another side of the project (it has other
        layers): then the one the window was opened on."""
        from ..core.scope import scope_of
        first, now = self.ctrl.project.sheet(self._open_sheet_id), self.ctrl.sheet
        if now is not None and (first is None or scope_of(first) == scope_of(now)):
            return now.id
        return self._open_sheet_id

    def changed_strategy(self) -> str | None:
        """The cut order strategy when it was changed in the window."""
        if self.strategy is None or self.strategy.currentData() == self._first_strategy:
            return None
        return self.strategy.currentData()

    # -- presets -------------------------------------------------------------------------------------------------------
    def from_preset(self) -> tuple[dict, str | None]:
        """What a preset set that the window has no field for: the settings of the cut order, the group (None: not set)."""
        return dict(self._sequence_extra), self._group_extra

    def _fill_presets(self) -> None:
        from ..cam import tp_presets
        self.preset_box.clear()
        self.preset_box.addItem("(no preset)", None)
        for p in tp_presets.load():
            mark = "" if not p.get("op") or p["op"] == self.op.id else f"   [{p['op']}]"
            self.preset_box.addItem(p["name"] + mark, p["id"])

    def apply_preset(self) -> None:
        """Put the chosen preset on the window: the fields it keeps change, the others stay as they are."""
        from ..cam import tp_presets
        pid = self.preset_box.currentData()
        pre = next((p for p in tp_presets.load() if p.get("id") == pid), None)
        if pre is None:
            return
        t = copy.deepcopy(self.toolpath())
        was = copy.deepcopy(t.sequence)
        notes = tp_presets.apply(pre, t, self.ctrl.project, self.ctrl.sheet, self.op.params())
        if pre.get("op") and pre["op"] != self.op.id:
            notes.insert(0, f"the preset is of a {pre['op']} toolpath: only what this one has was put")
        self.name.setText(t.name)
        if "tool" in pre.get("fields", {}):
            self.tool_editor.set_tool(t.tool)
            self._update_tool_label()
        self.form.set_values(t.params)
        flds = pre.get("fields", {})
        if "safe_z" in flds or "clearance" in flds:
            own = t.safe_z is not None or t.clearance is not None
            self.own_heights.setChecked(own)
            u = self.ctrl.units
            if t.safe_z is not None:
                self.safe_z.setValue(u.to_display(t.safe_z))
            if t.clearance is not None:
                self.clearance.setValue(u.to_display(t.clearance))
        if "corner_stop" in flds:
            self.corner_stop.setChecked(t.corner_stop)
        # (the group of sheets of a preset is not taken: a toolpath stays on the side of the project it is made on)
        self._sequence_extra.update({k: v for k, v in t.sequence.items() if f"sequence.{k}" in flds or v != was.get(k)})
        if self.strategy is not None and "strategy" in self._sequence_extra:
            i = self.strategy.findData(self._sequence_extra["strategy"])
            if i >= 0:
                self.strategy.setCurrentIndex(i)
        if "group" in flds:
            self._group_extra = t.group
        if notes:
            QMessageBox.information(self, "Preset", "\n".join(notes))

    def save_preset(self) -> None:
        from ..cam import tp_presets
        t = copy.deepcopy(self.toolpath())
        chosen = next((p for p in tp_presets.load() if p.get("id") == self.preset_box.currentData()), None)
        dlg = PresetSaveDialog(tp_presets.fields(t, self.op.params()), chosen["name"] if chosen else t.name, self)
        if not dlg.exec():
            return
        try:
            kept = tp_presets.save({"name": dlg.name.text(), "op": self.op.id, "fields": dlg.chosen()})
        except tp_presets.PresetError as exc:
            QMessageBox.warning(self, "Preset", str(exc))
            return
        self._fill_presets()
        self.preset_box.setCurrentIndex(max(0, self.preset_box.findData(kept["id"])))

    def delete_preset(self) -> None:
        from ..cam import tp_presets
        pid = self.preset_box.currentData()
        if pid and QMessageBox.question(self, "Preset", f"Delete the preset '{self.preset_box.currentText()}'?",
                                        QMessageBox.Yes | QMessageBox.No) == QMessageBox.Yes:
            tp_presets.delete(pid)
            self._fill_presets()

    def _show_scope(self, *_args) -> None:
        """Where the toolpath is calculated, as the choice of vectors or layers says."""
        if not hasattr(self, "_open_sheet_id"):            # (the window is still being made)
            return
        copy_of = self.tdef is not None and self.keep_old.isChecked()
        kept = self.tdef.sheet_ids if self.tdef is not None and not copy_of else None
        if self.rb_layers.isChecked() and not kept:
            s = self.ctrl.project.sheet(self._this_sheet())
            self.scope_label.setText(f"Calculated on the sheet {s.name if s else '?'} only: vectors of these layers on other "
                                     "sheets are not cut")
        elif copy_of:
            self.scope_label.setText("Calculated on the sheet its vectors are on")
        else:
            self.scope_label.setText(self._scope_text)

    def _sheets_box_untouched(self) -> bool:
        return self.all_sheets.isChecked() == (self.tdef is None or self.tdef.sheet_ids is None)

    def _name_edited(self, text: str) -> None:
        if self.tdef is None or not self.auto_new.isChecked():
            return
        if text != self._first_name and not self.keep_old.isChecked():
            self._kept_by_name = True
            self.keep_old.setChecked(True)
        elif text == self._first_name and self._kept_by_name:      # (typed back to what it was: it is the toolpath again)
            self._kept_by_name = False
            self.keep_old.setChecked(False)

    def _copy_toggled(self, on: bool) -> None:
        """Saved as a new toolpath (a copy, the name changed): it is made of the vectors selected on the drawing now, and of
        those selected while the window stays open. Before, a copy kept the vectors of the original when the new ones were
        selected after the window was opened."""
        if self.tdef is None:
            return
        if on and (self.tdef.selection.mode != "layers" or self.ctrl.selected_to_cut()):
            self.follow.setChecked(True)                   # (also the copy of a toolpath of layers, when vectors are selected)
            self._follow_selection(force=True)
        elif self.follow.isChecked():
            self._take_selection()
        self._show_scope()

    def _take_selection(self) -> None:
        """The vectors of the toolpath are exactly those selected (and seen) on the drawing."""
        ids = [o.id for o in self.ctrl.selected_to_cut()]
        in_place = self.tdef is not None and not self.keep_old.isChecked()
        if in_place and self._own_ids and (not ids or not self._picked):
            ids = list(self._own_ids)                      # (edited in place and no others chosen for it: as it was)
        self.vector_ids = ids
        self.rb_sel.setText(f"Selected vectors ({len(ids)})")
        self._show_cuts()

    def _take_button(self) -> None:
        """"Use the selected vectors": those selected before the window was opened."""
        self._picked = True
        self._layers_chosen = False
        self.rb_sel.setChecked(True)
        self.follow.setChecked(True)
        self._take_selection()

    def _ask_which(self) -> bool:
        """Edited in place with other vectors selected before its window was opened: which ones it cuts is asked, not guessed.
        False: back to the window."""
        if self.tdef is None or self.keep_old.isChecked() or self._picked:
            return True
        from .openwarn import objects_of, sheets_of, which_vectors
        layers = self.rb_layers.isChecked()
        own = [o.id for o in objects_of(self.ctrl, self.tdef.selection, sheets_of(self.ctrl, self.tdef))] if layers else self._own_ids
        chosen = [o.id for o in self.ctrl.selected_to_cut()]
        if not own or not chosen or set(chosen) == set(own) or (layers and set(chosen) <= set(own)):
            return True
        ids = which_vectors(self, self.ctrl, self._name(), own, chosen)
        if ids is None:
            return False
        if layers:
            if set(ids) == set(own):
                return True                                # (it stays on its layers)
            self.follow.setChecked(False)
            self.rb_sel.setChecked(True)
        self.vector_ids = ids
        self.rb_sel.setText(f"Selected vectors ({len(ids)})")
        self._show_cuts()
        return True

    def _choose_layers(self, *_) -> None:
        self._layers_chosen = True
        self.follow.setChecked(False)

    def _show_cuts(self, *_) -> None:
        if self.rb_layers.isChecked():
            names = [self.layer_list.item(i).text() for i in range(self.layer_list.count())
                     if self.layer_list.item(i).checkState() == Qt.Checked]
            text = "Cuts EVERY vector on the layers: " + (", ".join(names) or "-")
        elif not self.vector_ids:
            text = "Nothing is selected: select the vectors on the drawing"
        elif self.tdef is not None and not self.keep_old.isChecked() and set(self.vector_ids) == set(self._own_ids):
            text = f"Cuts the vectors it already has ({len(self.vector_ids)})"
        else:
            text = f"Cuts only the selected vectors ({len(self.vector_ids)})"
        self.cuts_label.setText(text)
        there = {o.id for o in self.ctrl.selected_to_cut()}
        offer = bool(there) and self.tdef is not None and (self.rb_layers.isChecked() or there != set(self.vector_ids))
        self.take_btn.setVisible(offer)
        if offer:
            self.take_btn.setText(f"Cut the {len(there)} vector(s) selected on the drawing instead")

    def _layer_ticked(self, item) -> None:
        """A layer ticked: the toolpath cuts the vectors of the layers ticked, and no longer follows the selection on the
        drawing (which would take it back to the vectors selected)."""
        self._choose_layers()
        if item.checkState() == Qt.Checked and not self.rb_layers.isChecked():
            self.rb_layers.setChecked(True)
        self._show_cuts()

    def _follow_selection(self, force: bool = False) -> None:
        """The selection on the drawing changed while the window is open: the vectors of the toolpath follow it."""
        if not hasattr(self, "rb_sel"):
            return
        changed = list(self.ctrl.selection) != self._last_selection
        if not self.follow.isChecked() and changed and self.keep_old.isChecked() and not self._layers_chosen \
                and self.ctrl.selected_to_cut():
            # (the copy of a toolpath of layers, named first and its vectors selected after: those, not the whole layers)
            self.follow.setChecked(True)
        if not self.follow.isChecked():
            self._last_selection = list(self.ctrl.selection)
            self._show_cuts()
            return
        if changed and self.ctrl.selection:
            self._picked = True
        if not force and list(self.ctrl.selection) == self._last_selection:   # (an edit that changes nothing in the selection: nothing to follow)
            return
        self._last_selection = list(self.ctrl.selection)
        self._take_selection()                             # (also when nothing is selected any more: none is left over)
        if self.ctrl.selected_to_cut():
            self.rb_sel.setChecked(True)

    def _let_go(self, *_) -> None:
        for sig, slot in ((self.ctrl.selection_changed, self._follow_selection), (self.ctrl.project_replaced, self._project_gone),
                          (self.ctrl.sheet_changed, self._show_scope)):
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    def _project_gone(self) -> None:
        """The project of this window was replaced (a file opened in its place, its tab emptied): the window has nothing to work on."""
        self.reject()

    def open_modeless(self, on_accept) -> None:
        """Show the window beside the drawing, not as a pop-up in front of it: the vectors can be selected, the drawing zoomed, ...
        while it is open; ``on_accept()`` is called when the person presses Calculate."""
        self.setWindowModality(Qt.NonModal)
        self.accepted.connect(on_accept)
        win = self.parent()
        if win is not None and hasattr(win, "frameGeometry"):
            g = win.frameGeometry()
            self.resize(min(self.width(), 480), min(self.height(), max(400, g.height() - 80)))
            self.move(max(0, g.right() - self.width() - 8), g.top() + 40)       # (the right edge of the program)
        self.show()
        self.raise_()
        self.activateWindow()

    def accept(self) -> None:
        if self.rb_sel.isChecked() and self.follow.isChecked():
            if list(self.ctrl.selection) != self._last_selection and self.ctrl.selection:
                self._picked = True
            self._take_selection()                         # (the last word is the drawing's, as it is at this moment)
            if not self._ask_which():
                return
        elif self.rb_layers.isChecked() and self.tdef is not None and self.tdef.selection.mode == "layers" \
                and not self._layers_chosen and not self._ask_which():
            return
        live = {v.id for s in self.ctrl.project.sheets for v in s.vectors}
        self.vector_ids = [i for i in self.vector_ids if i in live]        # (deleted since they were chosen)
        if self.rb_layers.isChecked() and not any(self.layer_list.item(i).checkState() == Qt.Checked
                                                  for i in range(self.layer_list.count())):
            self.tabs.setCurrentIndex(2)
            QMessageBox.information(self, "Toolpath", "Tick the layers to cut on the Vectors tab, or choose the selected vectors.")
            return
        if self.rb_sel.isChecked() and not self.vector_ids:
            QMessageBox.information(self, "Toolpath", "Select vectors first, or choose layers on the Vectors tab."
                                    if not self.keep_old.isChecked() else
                                    "This is saved as a new toolpath: select its vectors on the drawing first, or untick "
                                    "\"Keep the original\" to only change this one.")
            return
        if self.check is not None and not self.check():    # (back to the window: nothing that was set is lost)
            return
        if self.no_depth():                                # (it is made all the same: the depth can be set later)
            start = self.form.values().get("start_depth") or 0.0
            QMessageBox.warning(self, "Cut depth", "The cut depth is 0.\n\nThe toolpath is made, but it cuts nothing until its depth "
                                "is set (double-click it in the Toolpaths panel)." if start <= 1e-9 else
                                "The cut goes no deeper than where it starts.\n\nThe toolpath is made, but it cuts nothing until its "
                                "depth is set (double-click it in the Toolpaths panel).")
            self.verdict["told"] = True
        self.ctrl.settings.rename_makes_new = self.auto_new.isChecked()
        self._remember()
        super().accept()


# ---------------------------------------------------------------------------
# nesting
# ---------------------------------------------------------------------------

class StockTable(QTableWidget):
    """The plates of the stock: name, size, quantity (0 = unlimited), leftover, own thickness."""

    COLUMNS = ["Use", "Name", "Size", "Quantity", "Leftover", "Thickness"]

    def __init__(self, ctrl, items: list[StockItem], checkable: bool = False, parent=None):
        super().__init__(len(items), len(self.COLUMNS), parent)
        self.ctrl, self.items = ctrl, items
        u = ctrl.units
        self.setHorizontalHeaderLabels(self.COLUMNS)
        self.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.setColumnHidden(0, not checkable)
        self.use, self.qty, self.left, self.thick = [], [], [], []
        for r, it in enumerate(items):
            use = QCheckBox()
            use.setChecked(True)
            self.setCellWidget(r, 0, use)
            self.setItem(r, 1, QTableWidgetItem(it.name))
            size = QTableWidgetItem(f"{u.fmt(it.width)} x {u.fmt(it.height)}" + ("" if it.is_rect else "  (shape)"))
            size.setFlags(size.flags() & ~Qt.ItemIsEditable)
            self.setItem(r, 2, size)
            qty = QSpinBox()
            qty.setRange(0, 9999)
            qty.setSpecialValueText("unlimited")
            qty.setValue(it.quantity)
            self.setCellWidget(r, 3, qty)
            left = QCheckBox()
            left.setChecked(it.leftover)
            left.setToolTip("Leftovers are used before new sheets")
            self.setCellWidget(r, 4, left)
            thick = QDoubleSpinBox()
            thick.setDecimals(u.decimals)
            thick.setRange(0.0, 1e4)
            thick.setSuffix(u.suffix)
            thick.setSpecialValueText("material")
            thick.setValue(u.to_display(it.thickness) if it.thickness else 0.0)
            self.setCellWidget(r, 5, thick)
            self.use.append(use)
            self.qty.append(qty)
            self.left.append(left)
            self.thick.append(thick)

    def used(self, r: int) -> bool:
        return self.use[r].isChecked()

    def set_used(self, flags: list[bool]) -> None:
        for box, on in zip(self.use, flags):
            box.setChecked(on)

    def item(self, r: int) -> StockItem:  # type: ignore[override]
        """The plate of row ``r`` with the edits (a copy that keeps the id)."""
        it = self.items[r].copy()
        it.id = self.items[r].id
        name = QTableWidget.item(self, r, 1)
        it.name = name.text() if name is not None else it.name
        it.quantity = self.qty[r].value()
        it.leftover = self.left[r].isChecked()
        it.thickness = self.ctrl.units.from_display(self.thick[r].value()) or None
        return it

    def edited_items(self) -> list[StockItem]:
        return [self.item(r) for r in range(len(self.items))]


class PlateDialog(QDialog):
    """A plate for the stock: a rectangle of a size, or a plate of any of the shapes (circle, ellipse, polygon, L...)."""

    SHAPES = [("rect", "Rectangle"), ("rounded", "Rounded rectangle"), ("circle", "Circle (with an optional hole)"),
              ("ellipse", "Ellipse"), ("polygon", "Regular polygon"), ("l", "L shape")]

    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.setWindowTitle("Add Plate")
        s = ctrl.sheet
        params = [Param("shape", "Shape", "choice", "rect", choices=self.SHAPES),
                  Param("name", "Name (empty: from the size)", "str", ""),
                  Param("width", "Width (X)", "length", s.width, min=1.0,
                        visible={"shape": ["rect", "rounded", "ellipse", "l"]}),
                  Param("height", "Height (Y)", "length", s.height, min=1.0,
                        visible={"shape": ["rect", "rounded", "ellipse", "l"]}),
                  Param("radius", "Corner radius", "length", 50.0, min=0.0, visible={"shape": "rounded"}),
                  Param("diameter", "Diameter", "length", min(s.width, s.height), min=1.0,
                        visible={"shape": ["circle", "polygon"]}, help="Across the corners for a polygon"),
                  Param("hole", "Hole in the middle (diameter, 0 = none)", "length", 0.0, min=0.0,
                        visible={"shape": "circle"}),
                  Param("sides", "Sides", "int", 6, min=3, max=64, visible={"shape": "polygon"}),
                  Param("notch_width", "Notch width (top right)", "length", s.width / 3, min=1.0, visible={"shape": "l"}),
                  Param("notch_height", "Notch height (top right)", "length", s.height / 3, min=1.0, visible={"shape": "l"}),
                  Param("quantity", "Quantity (0 = unlimited)", "int", 1, min=0, max=9999),
                  Param("leftover", "Leftover (use before new sheets)", "bool", False)]
        lay = QVBoxLayout(self)
        presets = QComboBox()
        presets.addItem("Preset sheet sizes...")
        for name, w, h in ctrl.sheet_sizes():
            presets.addItem(name, (w, h))
        lay.addWidget(presets)
        self.params = [p for p in params if p.name in ("quantity", "leftover", "shape")]   # the size follows the sheet
        self.form = ParamForm(params, ctrl.settings.recall("plate", self.params), ctrl.units)
        presets.activated.connect(lambda i: self._preset(presets.itemData(i)))
        lay.addWidget(self.form)
        lay.addWidget(buttons(self))

    def _preset(self, wh) -> None:
        if wh:
            u = self.ctrl.units
            self.form.widgets["width"].setValue(u.to_display(wh[0]))
            self.form.widgets["height"].setValue(u.to_display(wh[1]))

    def item(self) -> StockItem:
        from ..core.stock import shaped_plate
        v = self.form.values()
        self.ctrl.settings.remember("plate", v, self.params)
        sizes = {k: v[k] for k in ("width", "height", "radius", "diameter", "hole", "sides", "notch_width", "notch_height")
                 if k in v and v[k]}
        return shaped_plate(v["shape"], v["name"], v["quantity"], v["leftover"], None, **sizes)


class PlateHolesDialog(RemembersSize, QDialog):
    """The screw holes of a plate (or of several at once) in a nesting."""

    def __init__(self, ctrl, names: list[str], values: dict | None = None, parent=None):
        super().__init__(parent)
        from ..nesting.plate_holes import complete, plate_params, screw_params
        self.ctrl = ctrl
        self.setWindowTitle("Screw Holes of the Plate")
        lay = QVBoxLayout(self)
        lab = QLabel(", ".join(names[:6]) + (f" (+{len(names) - 6})" if len(names) > 6 else ""))
        lab.setWordWrap(True)
        lay.addWidget(lab)
        self.params = plate_params()
        # (a plate that has none yet starts from what was used last, here or in Draw > Screw Holes)
        start = complete(values) if values else {**ctrl.settings.recall("command:create.screw_holes", screw_params()),
                                                 **ctrl.settings.recall("plate_holes", self.params)}
        self.form = ParamForm(self.params, start, ctrl.units, ctrl.tools)
        # (the profiles of Draw > Screw Holes: a profile made for a material there is one here)
        self.profiles = ProfileBar(ctrl, "command:create.screw_holes", self.form,
                                   [p for p in self.params if p.name in {q.name for q in screw_params()}])
        lay.addWidget(self.profiles)
        lay.addWidget(scroll(self.form))
        lay.addWidget(buttons(self))
        self.keep_size(ctrl, "plate_holes", max(560, min(900, self.form.sizeHint().width() + 60)), 640)   # (no part of a row hidden)

    def values(self) -> dict:
        from ..nesting.plate_holes import stored
        v = self.form.values()
        self.ctrl.settings.remember("plate_holes", v, self.params)
        return stored(v)


class LeftoverDialog(QDialog):
    """What of a cut sheet is worth keeping."""

    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Leftover of the Sheet")
        tool_d = max((t.tool.diameter for t in ctrl.project.toolpaths if t.op == "profile"), default=6.0)
        params = [Param("clearance", "Cut width round the parts", "length", tool_d / 2 + 1.0, min=0.0,
                        help="How far the cuts reach beyond the parts: the tool radius and a little more"),
                  Param("min_width", "Narrowest strip worth keeping", "length", 30.0, min=0.0),
                  Param("min_area", "Smallest piece worth keeping (cm²)", "float", 25.0, min=0.0)]
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"The material that is left on <b>{ctrl.sheet.name}</b> after its parts are cut out "
                             "becomes plates of the stock."))
        self.ctrl, self.params = ctrl, params[1:]   # the cut width follows the tools; the rest is remembered
        self.form = ParamForm(params, ctrl.settings.recall("leftover", self.params), ctrl.units)
        lay.addWidget(self.form)
        lay.addWidget(buttons(self))

    def values(self) -> tuple[float, float, float]:
        v = self.form.values()
        self.ctrl.settings.remember("leftover", v, self.params)
        return v["clearance"], v["min_width"], v["min_area"] * 100.0


class StockDialog(RemembersSize, QDialog):
    """The stock of plates that jobs are nested onto."""

    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.setWindowTitle("Stock of Plates")
        self.items: list[StockItem] = [it.copy() for it in ctrl.project.stock]
        for new, old in zip(self.items, ctrl.project.stock):
            new.id = old.id
        lay = QVBoxLayout(self)
        note = QLabel("Plates that jobs are nested onto: leftovers of any shape and the sheet sizes you buy. "
                      "Leftovers are used first, the smallest first.")
        note.setWordWrap(True)
        lay.addWidget(note)
        self.holder = QVBoxLayout()
        lay.addLayout(self.holder)
        self.table: StockTable | None = None
        self._build()
        row = QHBoxLayout()
        for text, tip, slot in (("Add plate...", "A rectangle of a size", self._add),
                                ("From selected vectors", "Closed vectors drawn as the outline of a plate; closed "
                                 "vectors inside it are holes", self._from_vectors),
                                ("Leftover of sheet...", "The material left on the current sheet", self._leftover),
                                ("Remove", "Remove the selected plates", self._remove)):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            row.addWidget(b)
        lay.addLayout(row)
        row = QHBoxLayout()
        for text, slot in (("Load...", self._load), ("Save...", self._save)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addWidget(buttons(self))
        self.keep_size(ctrl, "stock", 640, 420)

    def _build(self) -> None:
        if self.table is not None:
            self.holder.removeWidget(self.table)
            self.table.deleteLater()
        self.table = StockTable(self.ctrl, self.items)
        self.holder.addWidget(self.table)

    def _commit(self) -> None:
        """Keep the edits in the table before the list changes."""
        if self.table is not None:
            self.items = self.table.edited_items()

    def _add(self) -> None:
        dlg = PlateDialog(self.ctrl, self)
        if dlg.exec():
            self._commit()
            self.items.append(dlg.item())
            self._build()

    def _from_vectors(self) -> None:
        items = stock_from_vectors(self.ctrl.selected_objects())
        if not items:
            QMessageBox.information(self, "Stock", "Select closed vectors that outline the plates first.")
            return
        self._commit()
        self.items += items
        self._build()

    def _leftover(self) -> None:
        dlg = LeftoverDialog(self.ctrl, self)
        if not dlg.exec():
            return
        items = leftover_of_sheet(self.ctrl.sheet, *dlg.values(), skip=lines_and_waste(self.ctrl.project, self.ctrl.sheet))
        if not items:
            QMessageBox.information(self, "Stock", "Nothing worth keeping is left on this sheet.")
            return
        self._commit()
        self.items += items
        self._build()

    def _remove(self) -> None:
        rows = {i.row() for i in self.table.selectedIndexes()}
        if rows:
            self._commit()
            self.items = [it for r, it in enumerate(self.items) if r not in rows]
            self._build()

    def _load(self) -> None:
        fn = open_file(self, self.ctrl.settings, "stock", "Load stock", "Stock (*.json)")
        if not fn:
            return
        try:
            loaded = load_stock(fn)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Stock", f"Could not read the stock file:\n{e}")
            return
        self._commit()
        self.items += loaded
        self._build()

    def _save(self) -> None:
        fn, _ = save_file(self, self.ctrl.settings, "stock", "Save stock", "stock.json", "Stock (*.json)")
        if fn:
            self._commit()
            save_stock(fn, self.items)

    def accept(self) -> None:
        self._commit()
        self.ctrl.set_stock(self.items)
        super().accept()


class RotationRuleEdit(QWidget):
    """How far a part may turn: a rule and, for some rules, an angle."""

    def __init__(self, rule: dict | None = None, inherit: bool = False, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.mode = QComboBox()
        if inherit:
            self.mode.addItem("Like its layer", "inherit")
        for k, label in ROTATION_MODES:
            self.mode.addItem(label, k)
        self.value = QDoubleSpinBox()
        self.value.setRange(0.0, 360.0)
        self.value.setDecimals(1)
        self.value.setSuffix("°")
        self.value.setValue(10.0)
        lay.addWidget(self.mode, 1)
        lay.addWidget(self.value)
        self.mode.currentIndexChanged.connect(self._enable)
        self.set_rule(rule or {"mode": "inherit" if inherit else "default"})

    def _enable(self) -> None:
        self.value.setEnabled(self.mode.currentData() in RULE_USES_VALUE)

    def set_rule(self, rule: dict) -> None:
        i = self.mode.findData(rule.get("mode", "default"))
        self.mode.setCurrentIndex(max(0, i))
        if rule.get("value"):
            self.value.setValue(float(rule["value"]))
        self._enable()

    def rule(self) -> dict:
        return {"mode": self.mode.currentData(), "value": self.value.value()}


class _QtyCell:
    """The quantity of a part in its row of the table (a number in the cell, typed in place): a spin box's ``value``
    and ``setValue``. Hundreds of parts open the window at once; a spin box in every row took seconds."""

    def __init__(self, table: QTableWidget, row: int, col: int):
        self.table, self.row, self.col = table, row, col

    def value(self) -> int:
        it = self.table.item(self.row, self.col)
        try:
            return max(0, int(it.data(Qt.EditRole))) if it is not None else 0
        except (TypeError, ValueError):
            return 0

    def setValue(self, v: int) -> None:
        self.table.item(self.row, self.col).setData(Qt.EditRole, int(v))


class _RuleCell:
    """How far the part of a row may turn, kept in its cell (shown as text, edited in place with a
    ``RotationRuleEdit``): that editor's ``rule`` and ``set_rule``."""

    def __init__(self, table: QTableWidget, row: int, col: int, rule: dict | None, inherit: bool = True):
        self.table, self.row, self.col, self.inherit = table, row, col, inherit
        self._rule = {"mode": "inherit" if inherit else "default", "value": 10.0}
        it = QTableWidgetItem()
        it.setFlags(it.flags() | Qt.ItemIsEditable)
        table.setItem(row, col, it)
        self.set_rule(rule or {})

    def rule(self) -> dict:
        return dict(self._rule)

    def set_rule(self, rule: dict) -> None:
        mode = rule.get("mode") or self._rule["mode"]
        known = {k for k, _ in ROTATION_MODES} | ({"inherit"} if self.inherit else set())
        self._rule = {"mode": mode if mode in known else ("inherit" if self.inherit else "default"),
                      "value": float(rule["value"]) if rule.get("value") else self._rule["value"]}
        label = "Like its layer" if self._rule["mode"] == "inherit" else dict(ROTATION_MODES)[self._rule["mode"]]
        text = tr(label) + (f" {self._rule['value']:g}°" if self._rule["mode"] in RULE_USES_VALUE else "")
        self.table.item(self.row, self.col).setText(text)


class _PartsDelegate(QStyledItemDelegate):
    """Edits the quantity (a spin box) and the rotation (a ``RotationRuleEdit``) of a row of the parts, only while
    that cell is edited."""

    def __init__(self, cells: list, qty_col: int, rule_col: int, parent=None):
        super().__init__(parent)
        self.cells, self.qty_col, self.rule_col = cells, qty_col, rule_col

    def createEditor(self, parent, option, index):
        if index.column() == self.qty_col:
            sp = QSpinBox(parent)
            sp.setRange(0, 10000)
            return sp
        if index.column() == self.rule_col:
            ed = RotationRuleEdit(None, inherit=True, parent=parent)
            ed.setAutoFillBackground(True)
            return ed
        return super().createEditor(parent, option, index)

    def setEditorData(self, editor, index):
        if index.column() == self.qty_col:
            editor.setValue(_QtyCell(self.parent(), index.row(), index.column()).value())
        elif index.column() == self.rule_col:
            editor.set_rule(self.cells[index.row()].rule())
        else:
            super().setEditorData(editor, index)

    def setModelData(self, editor, model, index):
        if index.column() == self.qty_col:
            editor.interpretText()
            model.setData(index, editor.value(), Qt.EditRole)
        elif index.column() == self.rule_col:
            self.cells[index.row()].set_rule(editor.rule())
        else:
            super().setModelData(editor, model, index)


class NewSheetsGroupDialog(QDialog):
    """After a nesting: the group the new sheets go into (the group of the sheet it started on first), a new group, or none."""

    def __init__(self, n: int, current: str, groups: list[str], parent=None, used: int = 0):
        super().__init__(parent)
        self.setWindowTitle("New sheets")
        form = QFormLayout(self)
        also = (f" A group chosen also takes the sheet{'s' if used != 1 else ''} the parts were nested on (the whole "
                "layout is in it)." if used else "")
        form.addRow(QLabel(f"The nesting made {n} new sheet{'s' if n != 1 else ''}. Put {'them' if n != 1 else 'it'} in a "
                           f"group?{also}"))
        self.box = QComboBox()
        if current:
            self.box.addItem(f"The group of this sheet: {current}", ("group", current))
        for g in groups:
            if g != current:
                self.box.addItem(f"The group {g}", ("group", g))
        self.box.addItem("A new group...", ("new", ""))
        self.box.addItem("No group", ("none", ""))
        self.name = QLineEdit()
        self.name.setPlaceholderText("Name of the new group")
        self.box.currentIndexChanged.connect(lambda *_: self.name.setEnabled(self.box.currentData()[0] == "new"))
        self.name.setEnabled(self.box.currentData()[0] == "new")
        form.addRow("In group", self.box)
        form.addRow("New group", self.name)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def choice(self) -> str:
        kind, name = self.box.currentData()
        if kind == "new":
            return self.name.text().strip() or "Nested"
        return name if kind == "group" else ""


class NestingDialog(RemembersSize, QDialog):
    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        from ..core.scope import groups_of_scope, scope_of
        from ..nesting.parts import group_parts
        self.ctrl = ctrl
        self.setWindowTitle("Nesting")
        from ..builtins.shaping import not_parts
        chosen = ctrl.selected_objects()
        # (the screw holes and the waste drawn on the sheet are not parts, unless they are what is selected; nor is a picture)
        aside = set() if chosen else not_parts(ctrl.project, ctrl.sheet)
        objs = [o for o in chosen or ctrl.sheet.vectors if ctrl.editable(o) and o.picture is None and o.id not in aside]
        self.objs = objs
        self.sheet_holes: dict[str, dict] = {k: v for k, v in (ctrl.project.metadata.get("nesting", {}).get("holes") or {}).items()
                                             if isinstance(v, dict)}      # (of the sheets there are, and of the new ones)
        self.parts = group_parts(objs)
        s = ctrl.sheet
        tool_d = max((t.tool.diameter for t in ctrl.project.toolpaths if t.op == "profile"), default=6.0)
        saved = ctrl.project.metadata.get("nesting", {})
        params = [
            Param("width", "Reserve / new sheet width", "length", s.width, min=1.0, group="Sheets",
                  help="The size of the sheets started when the plates of the Plates tab are full (or when there are none)"),
            Param("height", "Reserve / new sheet height", "length", s.height, min=1.0, group="Sheets"),
            Param("reserve_quantity", "Reserve sheets at most (0 = as many as needed)", "int", 0, min=0, max=10000,
                  group="Sheets", help="What does not fit when they are used up is reported"),
            Param("plate_order", "Order of the plates", "choice", "leftovers",
                  choices=[("leftovers", "Leftovers first, then the plates small to large"),
                           ("listed", "As listed in the Plates tab"),
                           ("largest", "The plates large to small"),
                           ("best", "Cheapest mix: the sizes are combined so that the plates used add up to the least m²")],
                  group="Sheets", help="The reserve sheets are always used last"),
            Param("margin", "Border gap", "length", 10.0, min=0.0, group="Sheets",
                  help="The gap kept off the edges of the sheet (every edge, unless each edge has its own)"),
            Param("own_edges", "Each edge its own gap", "bool", False, group="Sheets",
                  help="Left, bottom, right and top of the sheet each with a gap of its own (a clamp on one side, a "
                       "rough edge on another ...)"),
            Param("margin_left", "Gap at the left edge", "length", 10.0, min=0.0, group="Sheets", visible={"own_edges": True}),
            Param("margin_bottom", "Gap at the bottom edge", "length", 10.0, min=0.0, group="Sheets",
                  visible={"own_edges": True}),
            Param("margin_right", "Gap at the right edge", "length", 10.0, min=0.0, group="Sheets",
                  visible={"own_edges": True}),
            Param("margin_top", "Gap at the top edge", "length", 10.0, min=0.0, group="Sheets", visible={"own_edges": True}),
            Param("spacing", "Gap between parts", "length", tool_d + 2.0, min=0.0, group="Sheets",
                  help="Usually the cutter diameter plus a little clearance"),
            Param("fixed_gap", "Gap to the parts already on the sheet", "length", 0.0, min=0.0, group="Sheets",
                  help="When it is to be more than the gap between parts: to keep farther from what was nested (and cut) before. "
                       "0 = the same gap"),
            Param("min_leftover", "Leftover narrower than this is not used", "length", 150.0, min=0.0, group="Sheets",
                  help="On a sheet with parts on it and on leftover plates: the strips between the cuts already made and "
                       "the pockets the parts close in, narrower than this, are left alone (no part is put there). "
                       "0 = every free spot is used"),
            Param("target", "Place on", "choice", "current",
                  choices=[("current", "Current sheet first (around what stays on it), then the stock"),
                           ("all", "All sheets first (around what stays on them), then the stock")]
                  + [(f"group:{g}", f"The sheets of the group '{g}' first (around what stays on them), then the stock")
                     for g in groups_of_scope(ctrl.project, scope_of(ctrl.sheet))] + [("new", "The stock and new sheets only")],
                  group="Sheets"),
            Param("area", "On a sheet with parts on it", "choice", "free",
                  choices=[("free", "Every free spot between the parts"),
                           ("past", "Only past the parts (what lies between them was cut and is gone)"),
                           ("drawn", "Only the places I draw")],
                  group="Sheets", help="The tab 'Place on the sheet' shows what is used and is where places are drawn"),
            Param("rest", "Draw what is left of the sheets", "choice", "",
                  choices=[("", "No"), ("past", "What lies past the parts"), ("all", "Everything round the parts")],
                  group="Sheets", help="After the nesting, as closed vectors on the layer Waste: to keep the piece as a plate or "
                  "to cut it off. They are in nobody's way in the next nesting"),
            Param("lines", "Alignment lines on every sheet", "bool", False, group="Alignment lines",
                  help="Short lines cut at the edges of what is left of a sheet: laid on the machine again later, its X and Y are set "
                       "on them. Their values are shown after the nesting, to be written on the sheet"),
            *align_params("line_", "Alignment lines", {"lines": True}),
            Param("new_sheets", "Use reserve (new) sheets when the plates are full", "bool", True, group="Sheets"),
            Param("use_up", "Take the plates used out of the stock", "bool", True, group="Sheets",
                  help="Leftovers with a quantity are counted down, used up ones are removed"),
            Param("rotation", "Rotation", "choice", "90",
                  choices=[("0", "No rotation"), ("180", "0 / 180°"), ("90", "90° steps"),
                           ("45", "45° steps"), ("15", "15° steps"),
                           ("combined", "Combined steps, as tight as possible"), ("custom", "Steps of my own..."),
                           ("list", "List of angles...")], group="Strategy"),
            Param("rotation_step", "Rotation step", "angle", 30.0, min=0.1, max=360.0, group="Strategy",
                  visible={"rotation": "custom"}, help="Every angle of this step around the circle is tried"),
            Param("steps", "Steps combined (degrees)", "str", "90, 45, 15, 5, 1", group="Strategy",
                  visible={"rotation": "combined"},
                  help="The angles of all these steps together, and edges laid flush against each other. The big steps make "
                       "the first layouts, then the parts are turned and pushed closer by the small ones. At least 20 "
                       "seconds are taken for it; more time gives a tighter layout"),
            Param("angles", "Angles (degrees)", "str", "0, 45, 90, 135", group="Strategy",
                  visible={"rotation": "list"}, help="Any angles, separated by commas, e.g. 0, 22.5, 90"),
            Param("tilt_step", "Step of limited rotation", "angle", 5.0, min=0.1, max=90.0, group="Strategy",
                  help="The step of 'Tilt up to ±X°' set for parts or layers below"),
            Param("arrange", "Arrangement", "choice", "free",
                  choices=[("free", "Free (the parts interlock, least material)"),
                           ("rows", "Rows along X (lined up, a row at a time)"),
                           ("columns", "Columns along Y (lined up, a column at a time)")],
                  group="Strategy", help="Rows and columns put the parts in tidy strips of the sheet, from the corner "
                  "chosen below, each strip as thick as its thickest part; free nesting uses the least material"),
            Param("corner", "Start in the corner", "choice", "bl",
                  choices=[("bl", "Bottom left"), ("br", "Bottom right"), ("tl", "Top left"), ("tr", "Top right")],
                  group="Strategy", visible={"arrange": ["rows", "columns"]},
                  help="The first row (or column) starts here"),
            Param("direction", "Direction", "choice", DEFAULT_DIRECTION,
                  choices=[("along_x", "Along X (fill the width, the leftover is a strip on top)"),
                           ("along_y", "Along Y (fill the height, the leftover is on the right)"),
                           ("auto", "Automatic (try every direction, keep the least area)"),
                           ("compact", "Smallest area"), ("diag", "Lower left corner (diagonal)")],
                  group="Strategy", visible={"arrange": "free"},
                  help="Along X: the parts are put across the sheet first and the layout grows upwards, so what is "
                  "left is one strip across the whole width. A direction chosen is kept; Automatic tries them all"),
            Param("iterations", "Optimisation attempts", "int", 30, min=1, max=100000, group="Strategy",
                  help="1: one quick pass. More: other orders of the parts and other directions are tried, "
                       "the best layout (fewest sheets, least area used on the last) is kept and polished"),
            Param("priority", "Processor use", "choice", "low", group="Strategy",
                  choices=[("low", "Every processor, low priority (the computer stays smooth)"),
                           ("normal", "Every processor, normal priority"),
                           ("high", "Every processor, high priority (the fastest; other programs slow down)")],
                  help="The nesting uses every processor of the computer. Low priority: what you do meanwhile (other "
                       "sheets, other programs) comes first. High: the nesting comes first and ends soonest."),
            Param("time_limit", "Time limit of the search (seconds)", "int", 120, min=0, max=3600, group="Strategy",
                  help="No further layout is tried after this; the best so far is kept (a small job is done long "
                       "before: the search stops when nothing better comes). Hundreds of curved parts use less "
                       "material with more time. 0 = no limit"),
            Param("group_inner", "Inner pieces stay with their part", "bool", False, group="Parts",
                  help="On: whatever lies inside a part (the pieces in its holes too) moves with it. "
                       "Off: pieces in holes are parts of their own and are nested separately"),
            Param("fill_holes", "Place smaller parts in the holes of parts", "bool", False, group="Parts",
                  help="Holes that hold nothing that stays can take other parts. Not for holes that "
                       "are only drawn (engraved), as their material is not cut away"),
            Param("tolerance", "Outline tolerance", "length", 0.5, min=0.01, group="Strategy",
                  help="Outlines are simplified this much; parts may end up this much further apart"),
            Param("max_points", "Outline points per part", "int", 300, min=0, max=5000, group="Strategy",
                  help="A part with more points is simplified further, which makes the nesting much faster "
                       "(complex outlines: seconds instead of minutes) and leaves it a little further from its "
                       "neighbours. 0 = no limit"),
            Param("squeeze", "Squeeze parts in", "choice", "off",
                  choices=[("off", "Off"), ("ask", "Suggest it, I decide"), ("auto", "Squeeze in automatically")],
                  group="Squeezing in",
                  help="Find out whether tilting some parts a little or letting them come closer to the edge than the border "
                       "gap places more of them, saves a sheet or makes the layout shorter"),
            Param("squeeze_angle", "Tilt by up to", "angle", 5.0, min=0.0, max=90.0, group="Squeezing in",
                  visible={"squeeze": ["ask", "auto"]}, help="Off their angles; 0 = never tilt"),
            Param("squeeze_step", "Tilt step", "angle", 1.0, min=0.1, max=45.0, group="Squeezing in",
                  visible={"squeeze": ["ask", "auto"]}),
            Param("squeeze_margin", "Closer to the edge by up to", "length", 3.0, min=0.0, group="Squeezing in",
                  visible={"squeeze": ["ask", "auto"]}, help="What parts may take from the border gap; 0 = never"),
        ]
        lay = QVBoxLayout(self)
        tabs = QTabWidget()
        lay.addWidget(tabs, 1)
        page1, page2, page3 = QWidget(), QWidget(), QWidget()
        l1, l2, l3 = QVBoxLayout(page1), QVBoxLayout(page2), QVBoxLayout(page3)
        self.l3 = l3
        presets = QComboBox()
        presets.addItem("Preset sheet sizes...")
        for name, w, h in ctrl.sheet_sizes():
            presets.addItem(name, (w, h))
        l1.addWidget(presets)
        # everything is remembered but the sheet size, which is the current sheet's unless it is changed here
        self.memo = [p for p in params if p.name not in ("width", "height")]
        mem = ctrl.settings.recall("nesting")
        if "direction" not in mem and ("gravity" in mem or "gravity_only" in mem):   # (stored before Direction)
            mem = dict(mem, direction=direction_of(mem.get("gravity"), mem.get("gravity_only")))
            if mem.get("iterations") == 8:          # (the old default: the new one finds tighter layouts)
                mem["iterations"] = 30
            ctrl.settings.remember("nesting", mem, save=False)
        old = {k: v for k, v in (("max_points", 300), ("time_limit", 120)) if mem.get(k) == {"max_points": 40, "time_limit": 30}[k]}
        if old:                                      # (the old defaults: 40 points made curved parts up to 6 mm fatter on
            ctrl.settings.remember("nesting", dict(mem, **old), save=False)   # every side; 30 s is short for big jobs)
        from ..nesting.plate_holes import _tool
        # (a tool is no value of the memory of a window: the one of the lines is kept apart)
        line_tool = _tool((ctrl.settings.recall("line_tool") or {}).get("tool"))
        self.form = ParamForm(params, {**ctrl.settings.recall("nesting", self.memo), "line_tool": line_tool}, ctrl.units, ctrl.tools)
        self._grouped = False
        self._own_edges = bool(self.form.values().get("own_edges"))
        self._memory: dict = {"qty": {}, "rules": {}, "layer_rules": {}}   # what was set for parts that left the table
        self.form.changed.connect(self._form_changed)
        presets.activated.connect(lambda i: self._preset(presets.itemData(i)))
        # (a profile keeps what is remembered: not the sheet size, which an empty sheet would take)
        self.profiles = ProfileBar(ctrl, "nesting", self.form, self.memo)
        l1.insertWidget(0, self.profiles)
        form_scroll = scroll(self.form)
        form_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        l1.addWidget(form_scroll, 1)
        self.stock_holder = QVBoxLayout()
        l2.addLayout(self.stock_holder)
        self.stock_table: StockTable | None = None
        self._build_stock()
        row = QHBoxLayout()
        for text, tip, slot in (("Add plate...", "A sheet size with its quantity, or a circle, ellipse, polygon, L shape",
                                 self._add_plate),
                                ("Up", "Use the selected plate earlier", lambda: self._move_plate(-1)),
                                ("Down", "Use the selected plate later", lambda: self._move_plate(1)),
                                ("Manage stock...", "Leftovers drawn as vectors, the leftover of a cut sheet, "
                                 "stock files", self._manage_stock)):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            row.addWidget(b)
        l2.addLayout(row)
        head = QLabel("<b>Screw holes that hold the plate down</b>: every plate has settings of its own (select several rows to "
                      "set them together; double-click: change).")
        head.setWordWrap(True)
        l2.addWidget(head)
        self.holes_table = QTableWidget(0, 3)
        self.holes_table.setHorizontalHeaderLabels(["Plate", "Size", "Screw holes"])
        self.holes_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.holes_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.holes_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.holes_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.holes_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.holes_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.holes_table.doubleClicked.connect(lambda _i: self._set_holes())
        l2.addWidget(self.holes_table, 1)
        row = QHBoxLayout()
        for text, tip, slot in (("Screw holes...", "The screw holes of the selected plates: size, distance, spacing, drilling",
                                 self._set_holes),
                                ("No holes", "No screw holes on the selected plates", self._no_holes)):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(lambda _c=False, s=slot: s())
            row.addWidget(b)
        row.addStretch(1)
        l2.addLayout(row)
        self._fill_holes()
        self._build_parts_page(saved)
        from .nest_area import NestAreaPage
        self.area_page = NestAreaPage(ctrl, {o.id for o in objs}, saved.get("drawn"))
        self.area_page.changed.connect(self._area_changed)
        for page, title in ((page1, "Settings"), (self.area_page, "Place on the sheet"), (page2, "Plates"),
                            (page3, "Parts and rotation")):
            tabs.addTab(page, title)
        self.tabs = tabs
        lay.addWidget(buttons(self, "Nest"))
        self.keep_size(ctrl, "nesting", 700, 760)
        self._form_changed()   # remembered: the inner pieces stay with their part

    def _build_parts_page(self, saved: dict, prev: dict | None = None) -> None:
        """The table of the parts (quantities, rotation rules); ``prev`` carries over what was set for the
        parts that are still there when the grouping of the parts changes."""
        l3 = self.l3
        prev = prev or {}
        # how far parts may turn: by layer and by part
        layer_ids = []
        for p in self.parts:
            if p.root.layer_id not in layer_ids:
                layer_ids.append(p.root.layer_id)
        l3.addWidget(QLabel("<b>Rotation by layer</b> (parts follow their layer unless set below):"))
        self.layer_table = QTableWidget(len(layer_ids), 2)
        self.layer_table.setHorizontalHeaderLabels(["Layer", "Rotation"])
        self.layer_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.layer_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.layer_table.setMaximumHeight(130)
        self.layer_ids = layer_ids
        self.layer_rules: list[RotationRuleEdit] = []
        for i, lid in enumerate(layer_ids):
            layer = self.ctrl.project.layer(lid)
            self.layer_table.setItem(i, 0, QTableWidgetItem(layer.name if layer else "?"))
            ed = RotationRuleEdit(prev.get("layer_rules", {}).get(lid) or saved.get("layer_rules", {}).get(lid))
            self.layer_table.setCellWidget(i, 1, ed)
            self.layer_rules.append(ed)
        l3.addWidget(self.layer_table)
        l3.addWidget(QLabel(f"<b>{len(self.parts)}</b> part(s) found. Set the quantities and how far each may "
                            "turn (select several rows to set them together):"))
        self.table = QTableWidget(len(self.parts), 4)
        self.table.setHorizontalHeaderLabels(["Part", "Size", "Quantity", "Rotation"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        u = self.ctrl.units
        # (plain cells, edited in place: a spin box and a rotation editor in each of hundreds of rows took seconds)
        self.qty: list[_QtyCell] = []
        self.rules: list[_RuleCell] = []
        self.table.setUpdatesEnabled(False)
        fixed = Qt.ItemIsSelectable | Qt.ItemIsEnabled
        for i, p in enumerate(self.parts):
            bb = p.root.bbox()
            name = p.root.name or f"Part {i + 1}"
            if p.members:
                name += f" (+{len(p.members)})"
            item = QTableWidgetItem(name)
            item.setFlags(fixed)
            self.table.setItem(i, 0, item)
            size = QTableWidgetItem(f"{u.fmt(bb.width)} x {u.fmt(bb.height)}")
            size.setFlags(fixed)
            self.table.setItem(i, 1, size)
            q = QTableWidgetItem()
            q.setData(Qt.EditRole, int(prev.get("qty", {}).get(p.root.id, saved.get("quantities", {}).get(p.root.id, 1))))
            q.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            q.setToolTip("Double-click (or type) to change the quantity")
            self.table.setItem(i, 2, q)
            self.qty.append(_QtyCell(self.table, i, 2))
            self.rules.append(_RuleCell(self.table, i, 3, prev.get("rules", {}).get(p.root.id)
                                        or saved.get("part_rules", {}).get(p.root.id)))
        self.table.setItemDelegate(_PartsDelegate(self.rules, 2, 3, self.table))
        self.previews = PreviewDelegate(lambda r: self.parts[r].objects, self.ctrl.project, self.table)
        self.table.setItemDelegateForColumn(0, self.previews)       # (drawn as the rows come into view)
        self.table.verticalHeader().setDefaultSectionSize(self.previews.side + 6)
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.SelectedClicked
                                   | QAbstractItemView.EditKeyPressed | QAbstractItemView.AnyKeyPressed)
        self.table.setUpdatesEnabled(True)
        l3.addWidget(self.table, 1)
        bulk = QHBoxLayout()
        bulk.addWidget(QLabel("Selected parts:"))
        self.bulk = RotationRuleEdit(None, inherit=True)
        bulk.addWidget(self.bulk, 1)
        apply = QPushButton("Apply")
        apply.setToolTip("Set the rotation of the selected rows")
        apply.clicked.connect(self._apply_bulk)
        bulk.addWidget(apply)
        l3.addLayout(bulk)

    def _form_changed(self) -> None:
        v = self.form.values()
        own = bool(v.get("own_edges"))
        if own and not getattr(self, "_own_edges", own):     # (switched on: every edge starts from the gap of them all)
            self.form.set_values({k: v["margin"] for k in ("margin_left", "margin_bottom", "margin_right", "margin_top")})
        self._own_edges = own
        self._fill_holes()
        if getattr(self, "area_page", None) is not None:
            self.area_page.set_choice(v["area"], self._target_sheets(v["target"]), v["min_leftover"],
                                      max(0.0, v["fixed_gap"] - v["spacing"]))
        grouped = bool(self.form.values().get("group_inner"))
        if grouped != self._grouped:
            self._grouped = grouped
            self._regroup()

    def _area_changed(self) -> None:
        if self.form.values()["area"] != self.area_page.area:
            self.form.set_values({"area": self.area_page.area})

    def _regroup(self) -> None:
        """The grouping of inner pieces changed: the parts are found again, what was set for them is kept."""
        from ..nesting.parts import group_parts
        mem = self._memory
        mem["qty"].update({p.root.id: sp.value() for p, sp in zip(self.parts, self.qty)})
        mem["rules"].update({p.root.id: ed.rule() for p, ed in zip(self.parts, self.rules)
                             if ed.rule()["mode"] != "inherit"})
        mem["layer_rules"].update({lid: ed.rule() for lid, ed in zip(self.layer_ids, self.layer_rules)})
        prev = mem
        self.parts = group_parts(self.objs, group_inner=bool(self.form.values().get("group_inner")))
        while self.l3.count():
            item = self.l3.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
            elif item.layout() is not None:
                while item.layout().count():
                    sub = item.layout().takeAt(0)
                    if sub.widget() is not None:
                        sub.widget().deleteLater()
        self._build_parts_page(self.ctrl.project.metadata.get("nesting", {}), prev)

    # -- stock ---------------------------------------------------------------------------
    def _build_stock(self, items: list[StockItem] | None = None, used: list[bool] | None = None) -> None:
        if self.stock_table is not None:
            self.stock_holder.removeWidget(self.stock_table)
            self.stock_table.deleteLater()
        stock = list(self.ctrl.project.stock) if items is None else items
        self.stock_table = StockTable(self.ctrl, stock, checkable=True)
        if used:
            self.stock_table.set_used(used)
        label = "Plates (used in this order with 'As listed'; leftovers first by default; the reserve sheets last):" if stock else \
            "No plates yet: add sheet sizes with their quantities, circles or leftovers of any shape below."
        if getattr(self, "stock_label", None) is None:
            self.stock_label = QLabel()
            self.stock_holder.addWidget(self.stock_label)
        self.stock_label.setText(label)
        self.stock_holder.addWidget(self.stock_table)
        self.stock_table.setMaximumHeight(max(90, 40 + 31 * min(6, len(stock))))
        self._fill_holes()

    # -- the screw holes of every plate --------------------------------------------------
    def _hole_rows(self) -> list[tuple]:
        """The plates the parts may go on: ``(kind, key, name, width, height)``."""
        from ..nesting.plate_holes import RESERVE
        v = self.form.values()
        rows = [("sheet", s.id, s.name, s.width, s.height) for s in self._target_sheets(v["target"])]
        t = self.stock_table
        for r in range(len(t.items)):
            it = t.item(r)
            rows.append(("stock", r, it.name, it.width, it.height))
        if v["new_sheets"] or not rows:
            rows.append(("sheet", RESERVE, tr("New (reserve) sheets"), v["width"], v["height"]))
        return rows

    def _holes_of(self, row: tuple) -> dict | None:
        return self.stock_table.items[row[1]].holes if row[0] == "stock" else self.sheet_holes.get(row[1])

    def _fill_holes(self) -> None:
        from ..nesting.plate_holes import summary
        if getattr(self, "holes_table", None) is None:
            return
        u = self.ctrl.units
        rows = self._hole_rows()
        t = self.holes_table
        kept = sorted({i.row() for i in t.selectedIndexes()})
        t.setRowCount(len(rows))
        for i, row in enumerate(rows):
            for c, text in enumerate((row[2], f"{u.fmt(row[3])} x {u.fmt(row[4])}", summary(self._holes_of(row), u.fmt, tr))):
                t.setItem(i, c, QTableWidgetItem(text))
        self.hole_rows = rows
        if t.rowCount() and not kept:
            t.selectRow(0)

    def _put_holes(self, values: dict | None) -> None:
        for i in sorted({i.row() for i in self.holes_table.selectedIndexes()}):
            row = self.hole_rows[i]
            if row[0] == "stock":
                self.stock_table.items[row[1]].holes = dict(values) if values else None
            elif values:
                self.sheet_holes[row[1]] = dict(values)
            else:
                self.sheet_holes.pop(row[1], None)
        self._fill_holes()

    def _set_holes(self) -> None:
        picked = sorted({i.row() for i in self.holes_table.selectedIndexes()})
        if not picked:
            QMessageBox.information(self, "Screw holes", "Select the plates in the list first.")
            return
        names = [self.hole_rows[i][2] for i in picked]
        dlg = PlateHolesDialog(self.ctrl, names, self._holes_of(self.hole_rows[picked[0]]), self)
        if dlg.exec():
            self._put_holes(dlg.values())

    def _no_holes(self) -> None:
        self._put_holes(None)

    def _target_sheets(self, target: str) -> list:
        """The sheets that are there that the parts may be put on."""
        from ..core.scope import sheets_with
        ctrl = self.ctrl
        return ([ctrl.sheet] if target == "current" else sheets_with(ctrl.project, ctrl.sheet) if target == "all"
                else ctrl.sheets_in(target[6:]) if target.startswith("group:") else [])

    def _manage_stock(self) -> None:
        if StockDialog(self.ctrl, self).exec():
            self._build_stock()

    def _add_plate(self) -> None:
        """A plate size (any shape) with its quantity: it goes into the stock of the project, at the end of the list."""
        dlg = PlateDialog(self.ctrl, self)
        if dlg.exec():
            table = self.stock_table
            items = table.edited_items() + [dlg.item()]
            used = [table.used(r) for r in range(len(table.items))] + [True]
            self.ctrl.set_stock(items)
            self._build_stock(items, used)

    def _move_plate(self, delta: int) -> None:
        """Move the selected plate up or down the list: the order they are used in."""
        table = self.stock_table
        rows = sorted({i.row() for i in table.selectedIndexes()})
        if len(rows) != 1:
            return
        r, to = rows[0], rows[0] + delta
        if not 0 <= to < len(table.items):
            return
        items = table.edited_items()
        used = [table.used(k) for k in range(len(items))]
        items[r], items[to] = items[to], items[r]
        used[r], used[to] = used[to], used[r]
        self.ctrl.set_stock(items)
        self._build_stock(items, used)
        self.stock_table.selectRow(to)

    def _preset(self, wh) -> None:
        if wh:
            u = self.ctrl.units
            self.form.widgets["width"].setValue(u.to_display(wh[0]))
            self.form.widgets["height"].setValue(u.to_display(wh[1]))

    def _apply_bulk(self) -> None:
        rule = self.bulk.rule()
        for idx in self.table.selectionModel().selectedRows():
            self.rules[idx.row()].set_rule(rule)

    # -- running -------------------------------------------------------------------------
    def accept(self) -> None:
        v = self.form.values()
        if v["rotation"] in ("list", "combined"):
            try:
                angles = parse_angles(v["angles" if v["rotation"] == "list" else "steps"])
                if v["rotation"] == "combined" and not any(0.1 <= a <= 360 for a in angles):
                    raise ValueError
            except ValueError:
                QMessageBox.warning(self, "Rotation", "The angles must be numbers separated by commas, "
                                    "for example: 0, 22.5, 90")
                return
        super().accept()

    def rotations(self, v: dict) -> list[float]:
        """The angles every part may take unless a rule says otherwise."""
        rot = v["rotation"]
        if rot == "list":
            return parse_angles(v["angles"])
        if rot == "combined":
            from ..nesting.tight import combined_angles
            return combined_angles(a for a in parse_angles(v["steps"]) if a >= 0.1)
        step = v["rotation_step"] if rot == "custom" else float(rot)
        return [0.0] if step <= 0 else [round(k * step, 6) for k in range(max(1, int(round(360 / step))))]

    def _suggestion_text(self, strict, better) -> str:
        gain = []
        placed = len(strict.unplaced) - len(better.unplaced)
        if placed > 0:
            gain.append(f"place {placed} part(s) that do not fit")
        if better.sheets < strict.sheets:
            gain.append(f"save {strict.sheets - better.sheets} plate(s)")
        if not gain and strict.used and better.used:
            less = max(a - b for a, b in zip(strict.used[-1][2:], better.used[-1][2:]))
            if less >= 1.0:
                gain.append(f"make the layout {less:.0f} mm shorter")
        head = "Squeezing parts in would " + " and ".join(gain or ["improve the layout"]) + ":"
        return "\n".join([head] + squeeze_lines(self.parts, better.squeezed)[:14])

    def _ask_squeeze(self, text: str) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle("Squeeze parts in?")
        box.setText(text)
        yes = box.addButton("Squeeze them in", QMessageBox.AcceptRole)
        box.addButton("Keep it as it is", QMessageBox.RejectRole)
        box.exec()
        return box.clickedButton() is yes

    def run(self):
        """Nest and wait (a progress window); the outcome, or ``None`` when cancelled (nothing is changed then)."""
        try:
            prep = self.prepare()
        except clip.TooComplex as exc:    # (copies piled on one spot, on the plate or among the parts)
            QMessageBox.warning(self, "Nesting", f"This cannot be nested:\n{exc}")
            return None
        prog = QProgressDialog("Nesting parts...", "Cancel", 0, 100, self)
        prog.setWindowModality(Qt.WindowModal)
        prog.setMinimumDuration(300)
        prog.setAutoClose(False)
        prog.setAutoReset(False)
        state = prep["state"]
        try:
            # the long part runs in a thread: the program stays alive and Cancel works at once
            res = run_in_thread(prep["compute"], prog, state)
        except NestCancelled:
            return None
        except clip.TooComplex as exc:    # (copies piled on one spot, on the plate or among the parts)
            QMessageBox.warning(self, "Nesting", f"This cannot be nested:\n{exc}")
            return None
        finally:
            prog.close()
        return self.finish(prep, res)

    def start(self, done, show_progress=None):
        """Nest in the background: the program stays usable (other tabs, other sheets) while every processor works.
        ``done(out)`` is called here (in the interface) when it is over: the outcome, or ``None`` (cancelled, failed,
        or the vectors were changed meanwhile: nothing is changed then). ``show_progress(k, n)`` is called as it goes.
        Returns the job: ``job.cancel()`` stops it."""
        prep = self.prepare()
        return NestJob(self, prep, done, show_progress)

    def prepare(self) -> dict:
        """Everything a nesting needs, read from the window and the project now (in the interface)."""
        v = self.form.values()
        squeezing = v["squeeze"] != "off"
        gravity, only = DIRECTIONS.get(v["direction"], DIRECTIONS[DEFAULT_DIRECTION])
        st = NestSettings(v["width"], v["height"], v["margin"], v["spacing"], self.rotations(v), gravity,
                          iterations=v["iterations"], time_limit=float(v["time_limit"]), tolerance=v["tolerance"],
                          max_points=v["max_points"], gravity_only=only, arrange=v["arrange"],
                          corner=v["corner"], stock_order=v["plate_order"], reserve_quantity=int(v["reserve_quantity"]),
                          squeeze_angle=v["squeeze_angle"] if squeezing else 0.0,
                          squeeze_margin=v["squeeze_margin"] if squeezing else 0.0,
                          squeeze_step=v["squeeze_step"], min_leftover=v["min_leftover"],
                          priority=v.get("priority", "low"),
                          gpu=bool(getattr(self.ctrl.settings, "experimental_gpu_nesting", False)),
                          margins=(v["margin_left"], v["margin_bottom"], v["margin_right"], v["margin_top"])
                          if v.get("own_edges") else None, flush=v["rotation"] == "combined")
        quantities = {p.root.id: sp.value() for p, sp in zip(self.parts, self.qty)}
        part_rules = {p.root.id: ed.rule() for p, ed in zip(self.parts, self.rules)
                      if ed.rule()["mode"] != "inherit"}
        layer_rules = {lid: ed.rule() for lid, ed in zip(self.layer_ids, self.layer_rules)
                       if ed.rule()["mode"] != "default"}
        state = {"k": 0, "n": 1, "cancel": threading.Event(), "enough": threading.Event()}

        def progress(k, n):
            state["k"], state["n"] = k, n

        ctrl = self.ctrl
        drawn = self.area_page.drawn_places()
        table = self.stock_table
        stock = [table.item(r) for r in range(len(table.items)) if table.used(r)]
        target = v["target"]
        use_sheets = self._target_sheets(target)
        here = {s.id for s in ctrl.project.sheets} | {"reserve"}
        holes = {k: h for k, h in self.sheet_holes.items() if k in here}
        by_id = {it.id: it for it in ctrl.project.stock}
        for it in table.items:                     # (a plate of the stock keeps its own)
            if it.id in by_id:
                by_id[it.id].holes = it.holes
        # the rules are kept with the project, and stay when the nesting is undone
        ctrl.project.metadata["nesting"] = {"part_rules": part_rules, "layer_rules": layer_rules,
                                            "quantities": {k: n for k, n in quantities.items() if n != 1},
                                            **({"holes": holes} if holes else {}), **({"drawn": drawn} if drawn else {})}
        ctrl.settings.remember("nesting", v, self.memo)
        if v["lines"]:
            ctrl.settings.remember("line_tool", {"tool": v["line_tool"].to_dict() if v["line_tool"] is not None else None})
        moving = {o.id for p in self.parts for o in p.objects}
        sheet = ctrl.sheet
        blank = target == "current" and not sheet.outline and all(o.id in moving for o in sheet.vectors) and \
            not (v["area"] == "drawn" and drawn.get(sheet.id))
        job = prepare_nesting(ctrl.project, self.objs, st, quantities, [], stock, use_sheets, v["new_sheets"],
                              part_rules, layer_rules, v["tilt_step"], v["group_inner"], v["fill_holes"], holes,
                              v["area"], drawn, v["fixed_gap"])
        return {"v": v, "job": job, "state": state, "sheet": sheet, "blank": blank, "squeezing": squeezing,
                "use_sheets": list(use_sheets), "signature": nest_signature(self.objs, use_sheets),
                "compute": lambda: run_nesting(job, progress, state["cancel"].is_set, state["enough"].is_set)}

    def unchanged(self, prep) -> bool:
        """Whether the vectors nested and the sheets nested onto are as they were when the nesting started (they may
        have been changed meanwhile: the nesting ran in the background)."""
        live = {o.id: o for s in self.ctrl.project.sheets for o in s.vectors}
        if any(o.id not in live or live[o.id] is not o for o in self.objs):
            return False
        sheets = {s.id for s in self.ctrl.project.sheets}
        if any(s.id not in sheets for s in prep["use_sheets"]):
            return False
        return nest_signature(self.objs, prep["use_sheets"]) == prep["signature"]

    def finish(self, prep, res):
        """The layout put into the project (one undo step); the outcome."""
        v, job, ctrl, sheet = prep["v"], prep["job"], self.ctrl, prep["sheet"]

        def choose(strict, better) -> bool:
            return v["squeeze"] == "auto" or self._ask_squeeze(self._suggestion_text(strict, better))
        ctrl.checkpoint("Nesting")
        try:
            if prep["blank"]:
                sheet.width, sheet.height = v["width"], v["height"]  # a blank sheet takes the size asked for
                job.settings.sheet_width, job.settings.sheet_height = v["width"], v["height"]
            out = apply_nesting(job, res, choose if prep["squeezing"] else None)
            if v["lines"]:
                from ..nesting import align
                lines = align.complete(v, "line_")
                out.lines = [align.draw(ctrl.project, s, lines) for s in {s.id: s for s in out.sheets}.values()]
            if v["rest"]:
                draw_rest(ctrl.project, out.sheets, v["rest"], v["spacing"], v["min_leftover"])
            if v["use_up"]:
                self._use_up(out)
        except Exception:
            ctrl.undo_stack.rollback(ctrl.project)
            raise
        ctrl.notify()
        if out.sheets and prep.get("show", True):
            ctrl.set_sheet(out.sheets[0].id)
        return out

    def _use_up(self, out) -> None:
        """Count the plates used down in the project's stock; used up ones leave it."""
        self.ctrl.project.stock = use_up(self.ctrl.project.stock, out.plates)


# ---------------------------------------------------------------------------
# G-code export
# ---------------------------------------------------------------------------

def zero_warning(project) -> str:
    """What Save G-code says when Z zero is the table: the Z of the file is measured from the board under the material, and
    the passes (and the heights over the material) come from the thickness that is set, which nobody may have measured."""
    m = project.material
    if m.z_zero != "bottom":
        return ""
    th = sorted({round(project.sheet_thickness(s), 3) for s in project.sheets} or {round(m.thickness, 3)})
    used = ", ".join(f"{t:g}" for t in th)
    return ("⚠ Z zero is the table (the board under the material): Z0 of the G-code is the top of that board, a through cut "
            f"ends just under it. The thickness used for the passes and the heights: {used} mm. Check it is the thickness of "
            "the material on the machine (Material Setup).")


def show_gcode_folder(ctrl, parent=None) -> bool:
    """Open the folder the G-code of the project was last saved in (kept in the project)."""
    folder = ctrl.project.metadata.get("gcode_folder")
    if not isinstance(folder, str) or not folder:
        QMessageBox.information(parent, "G-code folder", "No G-code was saved from this project yet (or it was saved before the "
                                "folder was kept with the project).")
        return False
    if not Path(folder).is_dir():
        QMessageBox.warning(parent, "G-code folder", f"The folder is not there any more:\n{folder}")
        return False
    return QDesktopServices.openUrl(QUrl.fromLocalFile(folder))


class ToolpathValuesDialog(QDialog):
    """Every value of a toolpath, before its G-code is saved: what can change without calculating it again (its name, safe Z,
    feed and plunge rates, spindle speed, tool number) in fields at the top, written into its moves at once; the rest
    (the tool's size, the depths, the settings of its kind, the cut order, the sheets) shown below, changed in the
    toolpath's own window (they need the calculation)."""

    def __init__(self, ctrl, tid: str, parent=None):
        super().__init__(parent)
        self.ctrl, self.tid = ctrl, tid
        t = ctrl.project.toolpath(tid)
        u = ctrl.units
        m = ctrl.project.material
        self.setWindowTitle(f"Values of {t.name}")
        lay = QVBoxLayout(self)
        fresh = tid not in ctrl.refresh_stale() and bool(ctrl.results_for(t))
        self.note = QLabel("Changed here, these go into the calculated moves at once: nothing is calculated again."
                           if fresh else "This toolpath is not as it was calculated: what is changed here waits for "
                                         "Toolpaths > Recalculate (F5), like the rest.")
        self.note.setWordWrap(True)
        if not fresh:
            from . import theme
            self.note.setStyleSheet(theme.note_style("warn"))
        lay.addWidget(self.note)
        params = [Param("name", "Name", "str", t.name),
                  Param("own_safe", "A safe Z of its own", "bool", t.safe_z is not None,
                        help=f"Off: the project's ({u.fmt(m.safe_z)}, Material Setup)"),
                  Param("safe_z", "Safe Z (above surface)", "length", t.safe_z if t.safe_z is not None else m.safe_z,
                        min=0.1, visible={"own_safe": True}),
                  Param("feed_rate", "Feed rate", "feed", t.tool.feed_rate, min=0.1),
                  Param("plunge_rate", "Plunge rate", "feed", t.tool.plunge_rate, min=0.1),
                  Param("spindle_speed", "Spindle speed (rpm)", "int", int(t.tool.spindle_speed), min=0, max=200000),
                  Param("number", "Tool number", "int", int(t.tool.number), min=0, max=9999)]
        self.form = ParamForm(params, {}, u, ctrl.tools)
        lay.addWidget(self.form)
        lay.addWidget(QLabel("The other values (they change the path: the toolpath's window, then it is calculated again):"))
        self.table = QTreeWidget()
        self.table.setHeaderLabels(["Value", "Setting"])
        self.table.setRootIsDecorated(True)
        for title, rows in self.sections(t):
            head = QTreeWidgetItem([title, ""])
            f = head.font(0)
            f.setBold(True)
            head.setFont(0, f)
            for a, b in rows:
                head.addChild(QTreeWidgetItem([str(a), str(b)]))
            self.table.addTopLevelItem(head)
            head.setExpanded(True)
        self.table.resizeColumnToContents(0)
        self.table.setMinimumHeight(260)
        lay.addWidget(self.table, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.resize(560, 640)

    def sections(self, t) -> list[tuple[str, list]]:
        """What is shown below the fields: ``(title, [(label, value), ...])``."""
        from ..cam.job import sheets_for
        from ..cam.moves import format_time
        ctrl, u, m = self.ctrl, self.ctrl.units, self.ctrl.project.material

        def show(p, v) -> str:
            if v is None:
                return "-"
            if p is not None and p.kind == "length" and isinstance(v, (int, float)):
                return u.fmt(v)
            if p is not None and p.kind == "feed" and isinstance(v, (int, float)):
                return u.fmt_feed(v)
            if isinstance(v, bool):
                return "Yes" if v else "No"
            if p is not None and p.choices:
                return next((str(lbl) for k, lbl in p.choices if k == v), str(v))
            if isinstance(v, float):
                return f"{v:g}"
            return str(v)
        op = ctrl.registry.operations.get(t.op)
        tool = t.tool
        out = [("Tool", [("Name", tool.label if hasattr(tool, "label") else tool.name), ("Kind", TOOL_TYPES.get(tool.type, tool.type)),
                         ("Diameter", u.fmt(tool.diameter)), ("Angle", f"{tool.angle:g}°"),
                         ("Stepdown", u.fmt(tool.stepdown)), ("Stepover", u.fmt(tool.stepover)),
                         ("Flutes", tool.flutes), ("Spindle", SPINDLE.get(tool.spindle_dir, tool.spindle_dir)),
                         ("Coolant", COOLANT.get(tool.coolant, tool.coolant))])]
        clear = t.clearance if t.clearance is not None else m.clearance
        out.append(("Heights", [("Rapid-down clearance", u.fmt(clear) + ("" if t.clearance is not None else "  (the project's)")),
                                ("Z zero", m.z_zero), ("Full stop at the corners", "Yes" if t.corner_stop else "No")]))
        rows = []
        if op is not None:
            for p in op.params():
                if p.name in t.params:
                    vis = p.visible or {}
                    if all((t.params.get(k) in w) if isinstance(w, (list, tuple)) else t.params.get(k) == w
                           for k, w in vis.items()):
                        rows.append((p.label, show(p, t.params[p.name])))
        out.append((f"Settings ({op.label if op is not None and hasattr(op, 'label') else t.op})", rows))
        seq = [(k, show(None, v)) for k, v in (t.sequence or {}).items() if k != "order"]
        out.append(("Cut order", seq))
        made = []
        for s in sheets_for(ctrl.project, t):
            r = ctrl.results.get((t.id, s.id))
            if r is None:
                continue
            for tp in r.toolpaths:
                st = tp.stats(ctrl.project.machine_for(tp))
                made.append((s.name, f"{format_time(st.time_s)}, {u.fmt(st.feed_length)} cut, down to {u.fmt(-st.zmin)}"))
        out.append(("Calculated", made or [("-", "not calculated")]))
        return out

    def values(self) -> dict:
        v = self.form.values()
        return {"name": v["name"], "safe_z": v["safe_z"] if v["own_safe"] else None, "feed_rate": v["feed_rate"],
                "plunge_rate": v["plunge_rate"], "spindle_speed": v["spindle_speed"], "number": v["number"]}

    def accept(self) -> None:
        try:
            self.moved = self.ctrl.retune_toolpath(self.tid, self.values())
        except ValueError as exc:
            QMessageBox.warning(self, "Values", str(exc))
            return
        super().accept()


SHEET_COLOURS = ("#2563eb", "#16a34a", "#d97706", "#db2777", "#7c3aed", "#ea580c", "#0d9488", "#4f46e5")   # (seen on both themes)


def sheet_stripes(colours: list[str], h: int = 16) -> QIcon:
    """An icon of a stripe of colour for each sheet (up to four), for a toolpath in a list: which sheets it cuts on."""
    colours = colours[:4] or ["#00000000"]
    pm = QPixmap(4 * len(colours) + 2, h)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    for i, c in enumerate(colours):
        p.fillRect(i * 4, 1, 3, h - 2, QColor(c))
    p.end()
    return QIcon(pm)


class PickList(QListWidget):
    """A list of things to tick where a click anywhere on a row ticks it. (A click beside the box only marked the row: what was
    saved then was what had been ticked before.)"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pressed = self._turned = None

    def _turn(self, it) -> None:
        it.setCheckState(Qt.Unchecked if it.checkState() == Qt.Checked else Qt.Checked)

    def mousePressEvent(self, event) -> None:
        at = event.position().toPoint()
        it = self.itemAt(at) if event.button() == Qt.LeftButton else None
        self._turned = None
        self._pressed = (it, it.checkState(), at) if it is not None else None
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        pressed, self._pressed = self._pressed, None
        if pressed is None or event.button() != Qt.LeftButton:
            return
        it, was, start = pressed
        at = event.position().toPoint()
        if self.itemAt(at) is it and (at - start).manhattanLength() < QApplication.startDragDistance() and it.checkState() == was:
            self._turn(it)                                  # (a click on the box itself has ticked it already)
            self._turned = it

    def mouseDoubleClickEvent(self, event) -> None:
        it, self._turned, self._pressed = self._turned, None, None
        if it is not None and self.itemAt(event.position().toPoint()) is it:
            self._turn(it)                                  # (a double click opens the values: its first click ticks nothing)
        super().mouseDoubleClickEvent(event)


class ExportDialog(RemembersSize, QDialog):
    def __init__(self, ctrl, parent=None, only: set[str] | None = None, group: str = ""):
        """``only``: the toolpaths that are ticked (otherwise the ones that are switched on); ``group``: the name
        that is offered for the file."""
        super().__init__(parent)
        self.ctrl = ctrl
        self.group = group
        self.setWindowTitle("Save G-code")
        # What is looked at on every save is in sight: which toolpaths, how they are put in files, the files that come out of it
        # and the folder. What is set once (the post, the names, how the revision counts, tiling) and the G-code are panes that
        # are opened by a button; every pane is made higher or lower by dragging the bar between them
        outer = QVBoxLayout(self)
        self.split = QSplitter(Qt.Vertical)
        self.split.setChildrenCollapsible(False)
        outer.addWidget(self.split, 1)
        mem = ctrl.settings.recall("export_gcode")   # the options of the last export
        top = QWidget()
        lay = QVBoxLayout(top)
        lay.setContentsMargins(0, 0, 6, 0)
        form = QFormLayout()
        self.post = QComboBox()
        self._fill_posts(ctrl.settings.last_post)
        self.post.currentIndexChanged.connect(self.preview)
        post_row = QHBoxLayout()
        post_row.addWidget(self.post, 1)
        edit_post = QPushButton("Edit post...")
        edit_post.setToolTip("Change this post-processor or make your own from it: a field for every option, the "
                             "blocks of text, and a preview")
        edit_post.clicked.connect(self._edit_post)
        post_row.addWidget(edit_post)
        form.addRow("Post-processor", post_row)
        # What is saved is what is ticked, from the sheets it was calculated on. The sheet that happens to be open is not
        # read anywhere in this window: the same ticks make the same files whatever sheet is on the screen.
        # an isolated group (🔒 in the Sheets panel) has its own G-code: from one of its sheets only its toolpaths and its
        # sheets are offered here, from any other sheet none of them (the sheet open says only which side it is)
        from ..core.scope import scope_of, sheets_of_scope, toolpath_in_scope
        self.side = scope_of(ctrl.sheet)
        self.side_sheets = sheets_of_scope(ctrl.project, self.side)
        self.side_toolpaths = [t for t in ctrl.project.toolpaths if toolpath_in_scope(ctrl.project, t, self.side)]
        self.sheets = QComboBox()
        self.sheets.addItem("Every sheet (one file per sheet)", "all")
        for s in self.side_sheets:
            self.sheets.addItem(s.name, s.id)
        self.sheets.setToolTip("The toolpaths of the sheet chosen here are listed and saved. A ticked toolpath that does not cut on "
                               "that sheet stays in the list and is saved from its own.")
        if len(self.side_sheets) > 1:                       # (the sheet open is what is worked on; toolpaths asked for by name: all of it)
            here = {t.id for t in self.side_toolpaths if [s.id for s in self._sheets_of(t)] == [ctrl.sheet.id]}
            if only is None or set(only) <= here:
                self.sheets.setCurrentIndex(max(0, self.sheets.findData(ctrl.sheet.id)))
        self.sheets.currentIndexChanged.connect(lambda *_: self._show_rows())
        self.sheets.currentIndexChanged.connect(lambda *_: self._name_changed())
        self.sheets.currentIndexChanged.connect(lambda *_: self.preview())
        self.one_file = QRadioButton("One file")
        self.one_file.setToolTip("All ticked toolpaths of a sheet in one G-code file")
        self.per_group = QRadioButton("A file per group")
        self.per_group.setToolTip("The toolpaths of a group together in one file, every group in a file of its own; a toolpath of no "
                                  "group has its own file")
        self.per_toolpath = QRadioButton("A file per toolpath")
        self.per_toolpath.setToolTip("Every ticked toolpath in a G-code file of its own, named after the toolpath (unless the "
                                     "name already has {toolpath_name} or {segments})")
        (self.per_group if mem.get("per_group") is True else self.per_toolpath if mem.get("per_toolpath") is True
         else self.one_file).setChecked(True)
        tiling = QHBoxLayout()
        self.tile = QCheckBox("Tile the job")
        self.tile.setToolTip("Machine a sheet longer than the machine in bands, one file per band")
        self.tile_axis = QComboBox()
        self.tile_axis.addItem("along Y", "y")
        self.tile_axis.addItem("along X", "x")
        self.tile_len = QDoubleSpinBox()
        self.tile_len.setRange(1.0, 1e6)
        self.tile_len.setDecimals(ctrl.units.decimals)
        self.tile_len.setSuffix(ctrl.units.suffix)
        self.tile_len.setValue(ctrl.units.to_display(600.0))
        for w in (self.tile, self.tile_axis, self.tile_len):
            tiling.addWidget(w)
        for sig in (self.tile.toggled, self.tile_axis.currentIndexChanged, self.tile_len.valueChanged):
            sig.connect(self.preview)
        form.addRow("Tiling", tiling)
        self.heights = QLabel()
        self.heights.setWordWrap(True)
        row = QHBoxLayout()
        row.addWidget(self.heights, 1)
        setup = QPushButton("Material Setup...")
        setup.setToolTip("Change the safe Z, the home position and the other heights, then see the G-code again")
        setup.clicked.connect(self._material_setup)
        row.addWidget(setup)
        form.addRow("Material", row)
        self.zero_warning = QLabel()
        self.zero_warning.setWordWrap(True)
        from . import theme as _theme
        self.zero_warning.setStyleSheet(_theme.note_style("warn"))
        lay.addLayout(form)
        for w in (self.tile, self.tile_axis, self.tile_len):
            w.blockSignals(True)   # the preview is made once, below
        i = self.tile_axis.findData(mem.get("tile_axis"))
        if i >= 0:
            self.tile_axis.setCurrentIndex(i)
        if isinstance(mem.get("tile"), bool):
            self.tile.setChecked(mem["tile"])
        if isinstance(mem.get("tile_len"), (int, float)) and not isinstance(mem.get("tile_len"), bool) \
                and mem["tile_len"] >= 1.0:
            self.tile_len.setValue(ctrl.units.to_display(float(mem["tile_len"])))
        for w in (self.tile, self.tile_axis, self.tile_len):
            w.blockSignals(False)
        self.desc = QLabel()
        self.desc.setWordWrap(True)
        lay.addWidget(self.desc)
        lay.addWidget(self._name_box(mem))
        lay.addWidget(self._where_box(mem))
        lay.addStretch(1)
        short_choices(top)
        self.settings_pane = scroll(top)
        middle = QWidget()
        lay = QVBoxLayout(middle)
        lay.setContentsMargins(0, 0, 0, 0)
        pick = QHBoxLayout()
        self.list = PickList()
        self.list.setDragDropMode(QListWidget.InternalMove)          # (drag a toolpath to where it is to be cut)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setToolTip("Click a toolpath to tick it. They are cut in this order: drag one, or ▲ ▼, to change it")
        from . import theme as _th
        _th.tint_rows(self.list)                                     # (the groups' colours show under the theme's style)
        self.list.setDefaultDropAction(Qt.MoveAction)
        from ..post.naming import toolpath_name
        # the toolpath groups told apart: each group its own colour, its name first ("Panel ▸ kesim01"), the toolpaths of no
        # group plain; the sheets each toolpath cuts on are a stripe of colour each at the front (a colour per sheet) and their
        # names first, and the toolpaths that do not cut on the sheet open are in italics, paler. The colours are those of
        # the theme: pale tints with dark text on a light one, deep tints with light text on a dark one
        from . import theme
        dark = theme.get().dark
        tints = (("#1e3a5f", "#1f4d33", "#4d3d12", "#4d1f3a", "#352a5c", "#5c3412", "#134d47", "#2a3463") if dark else
                 ("#dbeafe", "#dcfce7", "#fef3c7", "#fce7f3", "#ede9fe", "#ffedd5", "#ccfbf1", "#e0e7ff"))
        self.sheet_colours = {s.id: SHEET_COLOURS[i % len(SHEET_COLOURS)] for i, s in enumerate(self.side_sheets)}
        groups = list(dict.fromkeys(t.group for t in self.side_toolpaths if t.group))
        many = len(self.side_sheets) > 1
        for t in self.side_toolpaths:
            on = self._sheets_of(t)
            here = any(s.id == ctrl.sheet.id for s in on)
            where = f"[{', '.join(tr(s.name) for s in on[:2])}{' ...' if len(on) > 2 else ''}]  " if on and many else ""
            it = QListWidgetItem(where + (f"▌{t.group} ▸ " if t.group else "")
                                 + f"{toolpath_name(ctrl.project, t, on[0] if on else None)}  —  T{t.tool.number} {t.tool.label}")
            if many:
                it.setIcon(sheet_stripes([self.sheet_colours.get(s.id, "#888888") for s in on]))
            tip = [f"Group: {t.group}"] if t.group else []
            tip.append("Sheets: " + (", ".join(tr(s.name) for s in on) if on else "none (nothing to cut yet)"))
            if t.group:
                it.setBackground(QColor(tints[groups.index(t.group) % len(tints)]))
                it.setForeground(QColor("#e8eaed" if dark else "#111111"))
            if many and not here:
                f = it.font()
                f.setItalic(True)
                it.setFont(f)
                if not t.group:
                    it.setForeground(self.palette().color(QPalette.Disabled, QPalette.Text))
                tip.append("Does not cut on the sheet open")
            it.setToolTip("\n".join(tip))
            it.setData(Qt.UserRole, t.id)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            on = only is not None and t.id in only          # (nothing chosen: tick what is to be saved)
            it.setCheckState(Qt.Checked if on else Qt.Unchecked)
            self.list.addItem(it)
        self._last_preview_s = 0.0                          # (how long the last preview took)
        self._soon = QTimer(self)
        self._soon.setSingleShot(True)
        self._soon.setInterval(250)
        self._soon.timeout.connect(self.preview)
        self.list.itemChanged.connect(self._preview_soon)
        self.list.itemDoubleClicked.connect(lambda it: self.show_values(it.data(Qt.UserRole)))
        self.list.model().rowsMoved.connect(lambda *_: QTimer.singleShot(0, self._order_changed))
        self.list.setMinimumHeight(60)
        if len(self.side_sheets) > 1:
            self.sheets.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            self.sheets.setMinimumContentsLength(18)
            pick.addWidget(self.sheets)
        else:
            self.sheets.setParent(self)
            self.sheets.hide()
        for text, fn, tip in (("All", self.tick_listed, "Tick every toolpath in the list"),
                              ("None", lambda: self._tick(lambda t: False), "Tick none")):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            pick.addWidget(b)
        values = QPushButton("Values...")
        values.setToolTip("Every value of the selected toolpath (or double-click it): the safe Z, the feeds, the spindle "
                          "and the tool number change here without calculating it again")
        values.clicked.connect(lambda: self.show_values(self.list.currentItem().data(Qt.UserRole))
                               if self.list.currentItem() is not None else None)
        pick.addWidget(values)
        for text, delta, tip in (("▲", -1, "Cut the selected toolpath earlier"), ("▼", 1, "Cut the selected toolpath later")):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.setFixedWidth(34)
            b.clicked.connect(lambda _c=False, d=delta: self.move_selected(d))
            pick.addWidget(b)
        self.by_group = QComboBox()
        self.by_group.setToolTip("Tick the toolpaths of one group, and no others")
        self.by_group.addItem("Only the group...", None)
        for g in ctrl.groups():
            self.by_group.addItem(g, g)
        self.by_group.setVisible(self.by_group.count() > 1)
        self.by_group.activated.connect(lambda *_: self._tick(lambda t: t.group == self.by_group.currentData())
                                        if self.by_group.currentData() else None)
        pick.insertWidget(pick.count() - 3, self.by_group)
        pick.insertStretch(pick.count() - 3, 1)
        lay.addLayout(pick)
        lay.addWidget(self.list, 3)
        row = QHBoxLayout()
        row.addWidget(QLabel("Save as:"))
        for b in (self.one_file, self.per_group, self.per_toolpath):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        # the files as they will be written: what is in each, and when these toolpaths were last saved together
        self.made = QTreeWidget()
        self.made.setRootIsDecorated(False)
        self.made.setSelectionMode(QAbstractItemView.NoSelection)
        self.made.setFocusPolicy(Qt.NoFocus)
        self.made.setHeaderLabels(["File to be written", "Toolpaths in it", "Last saved"])
        self.made.header().setStretchLastSection(False)
        self.made.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for i in (1, 2):
            self.made.header().setSectionResizeMode(i, QHeaderView.ResizeToContents)
        self.made.header().setMaximumSectionSize(340)
        self.made.setMinimumHeight(54)
        lay.addWidget(self.made, 2)
        row = QHBoxLayout()
        row.addWidget(QLabel("Folder"))
        row.addWidget(self.folder, 1)
        row.addWidget(self.browse)
        row.addSpacing(10)
        row.addWidget(QLabel("Revision"))
        row.addWidget(self.revision)
        lay.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(self.last_saved, 1)
        row.addWidget(self.open_last, 0, Qt.AlignTop)
        lay.addLayout(row)
        lay.addWidget(self.zero_warning)
        self.split.addWidget(middle)
        self.split.addWidget(self.settings_pane)
        self.view = ExplainedGcode()          # (click a line to read what it says: G2 X20 Y0 I5 J0 ...)
        self.view.setMinimumHeight(80)
        self.text = self.view.text
        self.split.addWidget(self.view)
        for i, f in enumerate((3, 2, 3)):
            self.split.setStretchFactor(i, f)
        from .precheck_view import CheckList
        self.checks = CheckList()             # (beside Save, in sight whatever part of the window is scrolled)
        self.checks.left_out.connect(self._layer_left_out)
        self.checks.asked_where.connect(self._show_place)
        outer.addWidget(self.checks)
        bb = QDialogButtonBox()
        shown = ctrl.settings.recall("export_gcode_shown")
        self.settings_on, self.gcode_on = QPushButton("Settings"), QPushButton("G-code")
        for b, pane, key, tip in ((self.settings_on, self.settings_pane, "settings", "The post-processor, the file name, how the revision "
                                                                                    "counts, tiling and the material"),
                                  (self.gcode_on, self.view, "gcode", "The G-code as it will be written")):
            b.setCheckable(True)
            b.setAutoDefault(False)
            b.setToolTip(tip)
            b.setChecked(shown.get(key) is True)
            pane.setVisible(b.isChecked())
            b.toggled.connect(lambda on, w=pane: self._show_pane(w, on))
            bb.addButton(b, QDialogButtonBox.ResetRole)
        save = bb.addButton("Save", QDialogButtonBox.AcceptRole)       # (nothing is written before this is pressed)
        save.clicked.connect(self.save)
        self.save_button = save
        cp = bb.addButton("Copy", QDialogButtonBox.ActionRole)
        cp.clicked.connect(lambda: QApplication.clipboard().setText(self.text.toPlainText()))
        cp.setToolTip("Copy the G-code shown")
        cp.setVisible(self.gcode_on.isChecked())
        self.gcode_on.toggled.connect(cp.setVisible)
        bb.addButton(QDialogButtonBox.Close).clicked.connect(self.reject)
        outer.addWidget(bb)
        self.keep_size(ctrl, "export_files", 720, 620)
        sizes = ctrl.settings.recall("export_gcode_panes")
        self._panes = [340, 300, 260]                       # (how high each pane was when it was last seen)
        if isinstance(sizes, dict) and isinstance(sizes.get("sizes"), list) and len(sizes["sizes"]) == 3 and sizes.get("order") == 2 \
                and all(isinstance(x, int) and x >= 0 for x in sizes["sizes"]):
            self._panes = [x or old for x, old in zip(sizes["sizes"], self._panes)]
        self.split.setSizes(self._panes)
        self.list.itemChanged.connect(self._name_changed)
        self.post.currentIndexChanged.connect(self._name_changed)
        for sig in (self.per_toolpath.toggled, self.per_group.toggled, self.tile.toggled, self.tile_axis.currentIndexChanged,
                    self.tile_len.valueChanged):
            sig.connect(self._name_changed)
        self.per_toolpath.toggled.connect(self.preview)
        self.per_group.toggled.connect(self.preview)
        self._as_calculated = set(ctrl.refresh_stale())    # (changed since they were calculated: asked before this window opened)
        self._show_rows()
        self._name_changed()
        self.preview()

    def done(self, result: int) -> None:
        self.ctrl.settings.remember("export_gcode_panes", {"sizes": [int(x) for x in self.split.sizes()], "order": 2})
        self.ctrl.settings.remember("export_gcode_shown", {"settings": self.settings_on.isChecked(), "gcode": self.gcode_on.isChecked()})
        super().done(result)

    def _show_pane(self, pane, on: bool) -> None:
        """The settings or the G-code opened or closed: the window grows by the pane (as far as the screen goes) and gives it back,
        so the list of the toolpaths keeps its height."""
        i = self.split.indexOf(pane)
        sizes = self.split.sizes()
        if on:
            pane.show()
            sizes[i] = self._panes[i]
        else:
            self._panes[i] = sizes[i] or self._panes[i]
            sizes[i] = 0
            pane.hide()
        high = self.height() + (self._panes[i] if on else -self._panes[i])
        if self.screen() is not None:
            high = min(high, self.screen().availableGeometry().height() - 60)
        self.resize(self.width(), max(high, self.minimumSizeHint().height()))
        self.split.setSizes(sizes)

    def _show_rows(self, *_) -> None:
        """The rows of the sheet chosen, and whatever is ticked (nothing is saved that is not seen); a ticked one is bold."""
        one = self.sheets.currentData()
        self.list.blockSignals(True)
        for i in range(self.list.count()):
            it = self.list.item(i)
            on = it.checkState() == Qt.Checked
            f = it.font()
            f.setBold(on)
            it.setFont(f)
            t = self.ctrl.project.toolpath(it.data(Qt.UserRole))
            it.setHidden(not on and one not in (None, "all") and t is not None and all(s.id != one for s in self._sheets_of(t)))
        self.list.blockSignals(False)

    # -- the name of the files: prefixes with variables, like the blocks of a post ----------------------------
    def _name_box(self, mem: dict) -> QGroupBox:
        from ..post import naming
        box = QGroupBox("File name")
        lay = QVBoxLayout(box)
        self._name_rows = QVBoxLayout()
        lay.addLayout(self._name_rows)
        self._active = None
        parts = mem.get("name_parts") if isinstance(mem.get("name_parts"), list) else None
        try:
            parts, sep = naming.check(parts, mem.get("name_sep", naming.DEFAULT_SEP))
        except naming.NamingError:
            parts, sep = list(naming.DEFAULT_PARTS), naming.DEFAULT_SEP
        for text in parts:
            self._add_prefix(text)
        row = QHBoxLayout()
        add = QPushButton("＋ Add a prefix")
        add.clicked.connect(lambda: self._add_prefix("", focus=True))
        self.name_var = QComboBox()
        self.name_var.addItem("Insert a variable...", None)
        for v in naming.VARIABLES:
            self.name_var.addItem(f"{{{v['name']}}}  {tr(v['text'][language()])}", v["name"])
        self.name_var.activated.connect(self._insert_var)
        self.name_sep = QLineEdit(sep)
        self.name_sep.setMaxLength(4)
        self.name_sep.setMaximumWidth(48)
        self.name_sep.setToolTip("Put between the prefixes")
        self.name_sep.textChanged.connect(self._name_changed)
        formats = QPushButton("Formats...")
        formats.setToolTip("What can be written in a {variable}: 3 digits with zeros in front ({revision:03}), decimals, sums")
        formats.clicked.connect(self._show_formats)
        for w in (add, self.name_var, formats):
            row.addWidget(w)
        row.addWidget(QLabel("between:"))
        row.addWidget(self.name_sep)
        row.addStretch(1)
        lay.addLayout(row)
        # {segments}: a part of the name for every toolpath of the file, a group stacked into one
        row = QHBoxLayout()
        self.segment = QLineEdit(mem.get("segment") if isinstance(mem.get("segment"), str) and mem.get("segment")
                                 else naming.DEFAULT_SEGMENT)
        self.segment.setToolTip("The part of every toolpath in {segments}. A piece in [brackets] is left out when a variable "
                                "in it has no value: [s{step}] only with more than one pass, [m{count}] only for a stack.")
        self.segment.textChanged.connect(self._name_changed)
        self.segment_var = QComboBox()
        self.segment_var.addItem("Insert...", None)
        for v in naming.SEGMENT_VARIABLES:
            self.segment_var.addItem(f"{{{v['name']}}}  {tr(v['text'][language()])}", v["name"])
        self.segment_var.activated.connect(self._insert_segment_var)
        self.segment_sep = QLineEdit(mem.get("segment_sep") if isinstance(mem.get("segment_sep"), str)
                                     else naming.DEFAULT_SEGMENT_SEP)
        self.segment_sep.setMaxLength(4)
        self.segment_sep.setMaximumWidth(48)
        self.segment_sep.setToolTip("Put between the parts of the toolpaths")
        self.segment_sep.textChanged.connect(self._name_changed)
        row.addWidget(QLabel("Part of a toolpath ({segments}):"))
        row.addWidget(self.segment, 1)
        row.addWidget(self.segment_var)
        row.addWidget(QLabel("between:"))
        row.addWidget(self.segment_sep)
        lay.addLayout(row)
        row = QHBoxLayout()
        self.together = QCheckBox("Cut the toolpaths of a group one after the other")
        self.together.setToolTip("The toolpaths of a group are cut together, where the first of them is (the order of the "
                                 "file); off: in the order of the Toolpaths panel")
        self.together.setChecked(mem.get("together", True) is not False)
        self.stack = QCheckBox("Group names by order (m = how many)")
        self.stack.setToolTip("Toolpaths one after the other with the same settings (name without digits, side, depths, "
                              "allowance, safe Z, tool) are one part of {segments}, with their number: i_oyma2z10m3")
        self.stack.setChecked(mem.get("stack", True) is not False)
        for w in (self.together, self.stack):
            w.toggled.connect(self._name_changed)
            row.addWidget(w)
        row.addStretch(1)
        lay.addLayout(row)
        self.together.toggled.connect(self.preview)
        self.name_preview = QLabel()
        self.name_preview.setWordWrap(True)
        self.name_preview.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.name_preview)
        return box

    # -- where the files go, and the revision --------------------------------------------------------------------
    def _where_box(self, mem: dict) -> QGroupBox:
        box = QGroupBox("Save to")
        lay = QVBoxLayout(box)
        row = QHBoxLayout()
        last = self.ctrl.settings.last_dir("gcode")
        self.folder = QLineEdit(mem.get("folder") if isinstance(mem.get("folder"), str) and mem.get("folder") else last)
        self.folder.setPlaceholderText("Choose the folder first, then press Save")
        browse = self.browse = QPushButton("Folder...")
        browse.setAutoDefault(False)
        browse.setToolTip("Choose the folder, starting in the one written here")
        browse.clicked.connect(lambda: self._pick_folder(self.folder.text().strip()))
        self.folder.textChanged.connect(self._name_changed)     # (the first number free there is the one taken)
        in_project = QPushButton("In the project folder...")
        in_project.setToolTip("Choose the folder, starting in the folder the project is saved in")
        in_project.clicked.connect(lambda: self._pick_folder(self._project_dir()))
        in_project.setEnabled(bool(self._project_dir()))
        in_last = QPushButton("In the last folder...")
        last_folder = self._last_folder(mem)
        in_last.setToolTip(tr("Choose the folder, starting in the one the G-code was last saved to")
                           + (f": {last_folder}" if last_folder else ""))
        in_last.clicked.connect(lambda: self._pick_folder(self._last_folder(mem)))
        in_last.setEnabled(bool(last_folder))
        row.addWidget(QLabel("Choose the folder"))
        for b in (in_project, in_last):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        row = QHBoxLayout()
        self.subfolder = QLineEdit(mem.get("subfolder") if isinstance(mem.get("subfolder"), str) else "")
        self.subfolder.setPlaceholderText("a folder inside it, with {variables}, like Rev{revision} (empty: none)")
        self.subfolder.textChanged.connect(self._name_changed)
        row.addWidget(QLabel("Folder inside:"))
        row.addWidget(self.subfolder, 1)
        lay.addLayout(row)
        row = QHBoxLayout()
        from ..post import revision
        project = self.ctrl.project
        self._rev_typed: dict[str, int] = {}     # (a number typed in the box is saved as it is: by what it counts for)
        self._rev_setting = False
        self.revision = QSpinBox()
        self.revision.setRange(0, 99999)
        self.revision.setToolTip("The revision number of this save: it counts up by itself (Settings), and it can be typed. With several files "
                                 "it is that of the first; a number typed is for all of them when the toolpaths of a file count for themselves")
        self.rev_scope = QComboBox()
        self.rev_scope.addItem("of the toolpaths in the file (each combination counts for itself)", "set")
        self.rev_scope.addItem("of the project", "project")
        self.rev_scope.addItem("of the sheet group (each group counts for itself)", "group")
        self.rev_scope.addItem("of the sheet (each sheet counts for itself)", "sheet")
        i = self.rev_scope.findData(revision.scope_of(project, mem.get("rev_scope") if mem.get("rev_version") == revision.VERSION else None))
        self.rev_scope.setCurrentIndex(max(0, i))
        # when the number counts up: a rule kept in the project (the last one chosen for a project that has none)
        self.rev_rule = QComboBox()
        for r in revision.RULES:
            self.rev_rule.addItem(r["text"]["en"], r["id"])
        self.rev_rule.setToolTip("When the revision counts up: on every save; only when the toolpaths saved (their settings, "
                                 "tools or the vectors they cut) changed since the last save; on the first save of a day; "
                                 "or never (the number is typed)")
        old = mem.get("rev_rule") if mem.get("rev_rule") in revision.RULE_IDS else (
            "never" if mem.get("rev_auto") is False else None)
        self.rev_rule.setCurrentIndex(max(0, self.rev_rule.findData(revision.rule_of(project, old))))
        self._set_revision(self._next_revision())
        self.revision.valueChanged.connect(self._revision_typed)
        self.revision.valueChanged.connect(self._name_changed)
        self.rev_scope.currentIndexChanged.connect(self._rev_rule_changed)
        self.rev_rule.currentIndexChanged.connect(self._rev_rule_changed)
        self.rev_sheets = QPushButton("Sheets...")
        self.rev_sheets.setToolTip("Set the revision number of every sheet")
        self.rev_sheets.clicked.connect(self._sheet_revisions)
        self.rev_sheets.setVisible(self.rev_scope.currentData() == "sheet")
        self.rev_scope.currentIndexChanged.connect(lambda *_: self.rev_sheets.setVisible(self.rev_scope.currentData() == "sheet"))
        for w in (QLabel("Revision"), self.rev_scope, self.rev_sheets, QLabel("counts up:"), self.rev_rule):
            row.addWidget(w)
        row.addStretch(1)
        lay.addLayout(row)
        self.last_saved = QLabel()
        self.last_saved.setWordWrap(True)
        self.last_saved.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._show_last(mem.get("last"))
        self.open_last = QPushButton("Open the last G-code folder")
        self.open_last.setAutoDefault(False)
        self.open_last.setToolTip("The folder the G-code of this project was last saved in")
        self.open_last.setEnabled(bool(self.ctrl.project.metadata.get("gcode_folder")))
        self.open_last.clicked.connect(lambda: show_gcode_folder(self.ctrl, self))
        return box

    def _revisions(self) -> dict:
        from ..post import revision
        return revision.book(self.ctrl.project)

    def _chunks(self, tps: list) -> list[list]:
        """The toolpaths of a sheet by the file they go in."""
        from ..post.export import by_group, by_toolpath
        if self.per_toolpath.isChecked():
            return by_toolpath(tps)
        return by_group(self.ctrl.project, tps) if self.per_group.isChecked() else [tps]

    def _first_chunk(self, sheet) -> list:
        """The toolpaths of the first file of a sheet."""
        tps = self.toolpaths(sheet) if sheet is not None and hasattr(self, "list") else []
        return self._chunks(tps)[0] if tps else []

    def _rev_key(self, sheet, tps=None) -> str:
        """Whose number a file of this sheet takes (``tps``: what is in it; the first file when it is not said)."""
        from ..post import revision
        scope = self.rev_scope.currentData()
        return revision.key_for(scope, sheet, [tp.def_id for tp in (self._first_chunk(sheet) if tps is None else tps)]
                                if scope == "set" else ())

    def _cuts_on(self, tid: str, sheet_id: str) -> bool:
        r = self.ctrl.results.get((tid, sheet_id))
        return r is not None and any(tp.moves for tp in r.toolpaths)

    def _sheets_of(self, t) -> list:
        """The sheets a toolpath cuts on (not calculated: those it would be calculated on)."""
        from ..cam.job import sheets_for
        project = self.ctrl.project
        side = getattr(self, "side_sheets", project.sheets)
        return [s for s in side if self._cuts_on(t.id, s.id)] or \
            [s for s in sheets_for(project, t) if project.vectors_for(t, s) and s in side]

    def _saved_sheets(self) -> list:
        """The sheets files are saved of: those the ticked toolpaths cut on, in the order of the project."""
        if not hasattr(self, "list"):                      # (the window is still being made)
            return []
        return [s for s in self.ctrl.project.sheets if self.toolpaths(s)]

    def _fingerprint(self, key: str, sheet=None, tps=None) -> str | None:
        """What the files of a revision scope hold (rule "only when the toolpaths changed"), else None."""
        if self.rev_rule.currentData() != "changed" or not hasattr(self, "list") or not hasattr(self, "sheets"):
            return None
        from ..post import revision
        if key.startswith("set:"):
            items = [(sheet, self._first_chunk(sheet) if tps is None else tps)]
        else:
            items = [(s, self.toolpaths(s)) for s in self._saved_sheets() if self._rev_key(s) == key]
        return revision.fingerprint(self.ctrl.project, [(s, t) for s, t in items if t])

    def _number_for(self, key: str, sheet=None, tps=None) -> int:
        from ..post import revision
        rule = self.rev_rule.currentData()
        n = revision.to_use(self.ctrl.project, key, rule, self._fingerprint(key, sheet, tps))
        if key.startswith("set:") and rule != "never" and not revision.counted(self.ctrl.project, key):
            return self._free_number(n, sheet, self._first_chunk(sheet) if tps is None else tps)
        return n

    def _free_number(self, n: int, sheet, tps) -> int:
        """The first number from ``n`` on whose file is not in the folder, for toolpaths never saved together from this project
        (saved while the numbers were counted another way, or made again): their next revision, not the first one once more."""
        folder = self.folder.text().strip()
        if not tps or not folder or not hasattr(self, "rev_sheets"):
            return n
        from ..post import naming
        project, ext = self.ctrl.project, self.current_post().extension
        try:
            i = next(k for k, s in enumerate(project.sheets, 1) if s.id == sheet.id)
            tile, before = "_tile1" if self.tile.isChecked() else "", None
            for k in range(n, n + 500):
                sub = self.subfolder_name(self.name_values(i, sheet, self.toolpaths(sheet), k))
                path = Path(folder) / sub / f"{self._stem(i, sheet, tps, tile, k)}.{ext}"
                if path == before:                          # (the number is not in the name: there is no free one)
                    return n
                if not path.exists():
                    return k
                before = path
        except (naming.NamingError, StopIteration, OSError, ValueError):
            pass
        return n

    def _next_revision(self) -> int:
        return self._revision_for(self._first_sheet())

    def _first_sheet(self):
        """The sheet the number in the revision box is of: the first one that is saved (not the one open)."""
        return next(iter(self._saved_sheets()), None) or next(iter(self.ctrl.project.sheets), None)

    def _set_revision(self, n: int) -> None:
        """The number in the box set by the rule (not typed)."""
        self._rev_setting = True
        try:
            self.revision.setValue(int(n))
        finally:
            self._rev_setting = False

    def _revision_typed(self, *_) -> None:
        if self._rev_setting:
            return
        if self.rev_scope.currentData() == "set":            # (for every file of this save)
            for s in self._saved_sheets():
                for tps in self._chunks(self.toolpaths(s)):
                    self._rev_typed[self._rev_key(s, tps)] = self.revision.value()
        else:
            self._rev_typed[self._rev_key(self._first_sheet())] = self.revision.value()

    def _rev_rule_changed(self, *_) -> None:
        """Another rule or scope: kept in the project, and the number follows it."""
        from ..post import revision
        revision.set_rule(self.ctrl.project, self.rev_rule.currentData(), self.rev_scope.currentData())
        self.ctrl.dirty = True
        self._rev_typed.clear()
        self._set_revision(self._next_revision())
        self._name_changed()

    def sheet_revisions(self) -> dict[str, int]:
        """The revision of every sheet."""
        return {sh.id: self._revision_for(sh) for sh in self.ctrl.project.sheets}

    def set_sheet_revisions(self, revs: dict[str, int]) -> None:
        r, was = self._revisions(), self.sheet_revisions()
        for sid, v in revs.items():
            if was.get(sid) != int(v):
                self._rev_typed["sheet:" + sid] = int(v)
            r["sheets"][sid] = int(v)
        self.ctrl.dirty = True
        self._name_changed()

    def _show_formats(self) -> None:
        """The formats a {variable} can have, with examples (a list a person can read and copy from)."""
        from ..post import naming
        rows = "".join(f"<tr><td><code>{html.escape(ex)}</code></td><td>&nbsp;&nbsp;{html.escape(tr(text))}</td></tr>"
                       for ex, text in naming.FORMATS)
        box = QMessageBox(self)
        box.setWindowTitle("Formats of the variables")
        box.setTextFormat(Qt.RichText)
        box.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.setText("Write a format after a colon inside the braces:<br><br><table>" + rows + "</table><br>"
                    "They work in the file name, the folder inside, the toolpath part ({segments}) and toolpath names.")
        box.exec()

    def _sheet_revisions(self) -> None:
        """A number for every sheet (each sheet counts up for itself)."""
        d = QDialog(self)
        d.setWindowTitle("Revision of every sheet")
        form = QFormLayout(d)
        boxes = {}
        for sh in self.ctrl.project.sheets:
            b = QSpinBox()
            b.setRange(0, 99999)
            b.setValue(self.sheet_revisions()[sh.id])
            form.addRow(sh.name, b)
            boxes[sh.id] = b
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        form.addRow(bb)
        if d.exec():
            self.set_sheet_revisions({sid: b.value() for sid, b in boxes.items()})

    def _project_dir(self) -> str:
        """The folder the project is saved in ('' for a project not saved yet)."""
        p = self.ctrl.project.path
        return str(p.parent) if p is not None and p.parent.is_dir() else ""

    def _last_folder(self, mem: dict) -> str:
        """The folder the G-code was last saved to (with the folder inside), else the one last chosen."""
        last = mem.get("last")
        for d in ((last or {}).get("folder") if isinstance(last, dict) else None, mem.get("folder"),
                  self.ctrl.settings.last_dir("gcode")):
            if isinstance(d, str) and d and os.path.isdir(d):
                return d
        return ""

    def _pick_folder(self, start: str = "") -> None:
        """The folder for the files, in Explorer opened in ``start`` (a folder that is there; else the last one)."""
        from .files import open_dir
        d = open_dir(self, self.ctrl.settings, "gcode", "Folder for the G-code",
                     start=start if start and os.path.isdir(start) else "")
        if d:
            self.folder.setText(os.path.normpath(d))

    def _show_last(self, last) -> None:
        if isinstance(last, dict) and last.get("files"):
            self.last_saved.setText(f"Last saved ({last.get('when', '')}, revision {last.get('revision', '')}): "
                                    + ", ".join(last["files"][:4]) + (" ..." if len(last["files"]) > 4 else "")
                                    + (f"\nin {last.get('folder', '')}" if last.get("folder") else ""))
        else:
            self.last_saved.setText("Nothing saved yet.")

    def subfolder_name(self, vals: dict) -> str:
        from ..post import naming
        text = self.subfolder.text().strip()
        if not text:
            return ""
        parts = [naming.render([p], vals, "_") for p in text.replace("\\", "/").split("/") if p.strip()]
        return "/".join(p for p in parts if p and p != "job")

    def _add_prefix(self, text: str = "", focus: bool = False) -> None:
        row = QHBoxLayout()
        edit = QLineEdit(text)
        edit.setPlaceholderText("a prefix, with {variables}")
        edit.textChanged.connect(self._name_changed)
        edit.cursorPositionChanged.connect(lambda *_: setattr(self, "_active", edit))
        from .panels import small_button
        gone = small_button("✕", "Remove this prefix", lambda: self._remove_prefix(row))
        row.addWidget(edit, 1)
        row.addWidget(gone)
        self._name_rows.addLayout(row)
        self._active = edit
        if focus:
            edit.setFocus()
        self._name_changed()

    def _remove_prefix(self, row) -> None:
        if self._name_rows.count() <= 1:
            return
        while row.count():
            w = row.takeAt(0).widget()
            if w is not None:
                if w is self._active:
                    self._active = None
                w.deleteLater()
        self._name_rows.removeItem(row)
        self._name_changed()

    def name_parts(self) -> list[str]:
        out = []
        for i in range(self._name_rows.count()):
            item = self._name_rows.itemAt(i).layout()
            if item is not None and item.count():
                out.append(item.itemAt(0).widget().text())
        return out

    def _insert_segment_var(self, i: int) -> None:
        name = self.segment_var.itemData(i)
        self.segment_var.setCurrentIndex(0)
        if name is not None:
            self.segment.insert("{" + name + "}")
            self.segment.setFocus()

    def _insert_var(self, i: int) -> None:
        name = self.name_var.itemData(i)
        self.name_var.setCurrentIndex(0)
        if name is None:
            return
        edit = self._active
        if edit is None:
            self._add_prefix("")
            edit = self._active
        edit.insert("{" + name + "}")
        edit.setFocus()

    def _revision_for(self, sheet, tps=None) -> int:
        """The revision of a file of this sheet (``tps``: what is in it; the first file when it is not said): the number typed for
        it (or for its sheet, its group, the project), else the rule's."""
        key = self._rev_key(sheet, tps)
        if key in self._rev_typed:
            return self._rev_typed[key]
        return self._number_for(key, sheet, tps)

    def name_values(self, index: int, sheet, tps, revision: int | None = None) -> dict:
        """The value of every variable of the file name (and of the folder inside) for a file holding ``tps`` (every one of
        them counts: names, tools and depths joined with +). ``index``: the number of the sheet in the project."""
        from ..post import naming
        from ..post.export import group_of
        project = self.ctrl.project
        return naming.values_for(project, sheet, index, len(project.sheets), self.current_post().name,
                                 group_of(project, tps) or (self.group if self.one_file.isChecked() else ""), tps,
                                 revision=self._revision_for(sheet, tps) if revision is None else revision,
                                 segment=self.segment.text() or naming.DEFAULT_SEGMENT,
                                 segment_sep=self.segment_sep.text(), stack=self.stack.isChecked())

    def file_stem(self, index: int, sheet, tps, many: bool | None = None, revision: int | None = None) -> str:
        """The name of a file of one sheet holding ``tps`` by the prefixes (``many``: files of several sheets are saved)."""
        from ..post import naming
        parts, sep = naming.check(self.name_parts(), self.name_sep.text() or naming.DEFAULT_SEP)
        name = naming.render(parts, self.name_values(index, sheet, tps, revision), sep)
        if many is None:
            many = len(self._saved_sheets()) > 1
        return f"{name}_{index}" if many and not naming.uses(parts, "sheet_number", "sheet_name") else name

    def _stem(self, index: int, sheet, tps, tile: str, revision: int, many: bool | None = None) -> str:
        """:meth:`file_stem` with what tells the files of a save apart: the tile, the group or the toolpath."""
        from ..post import naming
        from ..post.export import per_group_stem, per_toolpath_stem
        parts, sep = naming.check(self.name_parts(), self.name_sep.text() or naming.DEFAULT_SEP)
        stem = self.file_stem(index, sheet, tps, many, revision) + tile
        if self.per_toolpath.isChecked():
            return per_toolpath_stem(stem, tps, parts, sep)
        return per_group_stem(self.ctrl.project, stem, tps, parts, sep) if self.per_group.isChecked() else stem

    def files(self, texts: bool = True, first_only: bool = False) -> list:
        """The files as they are saved: ``[(sheet, [(path inside the folder, G-code)])]`` (without ``texts`` the G-code is
        ""). The list of names, the G-code shown and Save all use this, so what is shown is what is written."""
        out: dict = {}
        for s, _tps, _rev, made in self.plan(texts, first_only):
            out.setdefault(s.id, (s, []))[1].extend(made)
        return list(out.values())

    def plan(self, texts: bool = True, first_only: bool = False) -> list:
        """What is written: ``[(sheet, toolpaths saved together, their revision, [(path inside the folder, G-code)])]``."""
        from ..post import naming
        from ..post.export import named_files, named_groups
        post, project = self.current_post(), self.ctrl.project
        sheets = self._saved_sheets()
        many, seen, out = len(sheets) > 1, set(), []
        number = {s.id: i for i, s in enumerate(project.sheets, 1)}
        by_file = self.rev_scope.currentData() == "set"
        for s in sheets[:1] if first_only else sheets:
            i, whole = number[s.id], self.toolpaths(s)
            for tile, sheet, tps in self.jobs(s):
                for chunk in self._chunks(tps):
                    rev = self._revision_for(s, chunk if by_file else None)
                    sub = self.subfolder_name(self.name_values(i, s, whole, rev))

                    def stem_of(g, i=i, s=s, tile=tile, rev=rev):
                        return self._stem(i, s, g, tile, rev, many)
                    made = named_files(project, sheet, chunk, post, stem_of) if texts else \
                        [(stem, "") for stem, _g in named_groups(chunk, post, stem_of)]
                    mine = []
                    for stem, text in made:
                        path = (Path(sub) / f"{stem}.{post.extension}").as_posix()
                        mine.append((Path(naming.own_name(path, seen)), text))     # (two of one name, of any sheet: _2)
                    if mine:
                        out.append((s, chunk, rev, mine))
        return out

    def _show_made(self, plan: list) -> None:
        """The files of this save in the window: their name, what is in them, and the last revision of these toolpaths together."""
        from ..post import revision
        from ..post.naming import toolpath_name
        project = self.ctrl.project
        many = len({s.id for s, *_ in plan}) > 1
        self.made.clear()
        for s, tps, _rev, made in plan:
            names = []
            for tid in dict.fromkeys(tp.def_id for tp in tps):
                t = project.toolpath(tid)
                if t is not None:
                    names.append(toolpath_name(project, t, s))
            last = revision.last_save(project, self._rev_key(s, tps))
            for path, _text in made:
                it = QTreeWidgetItem([path.as_posix(), " + ".join(names) + (f"  ({s.name})" if many else ""),
                                      f"{last.get('revision')}  ({last.get('day')})" if last else "-"])
                for k in range(3):
                    it.setToolTip(k, it.text(k))
                self.made.addTopLevelItem(it)

    def _show_checks(self, post) -> None:
        from ..cam import precheck
        project = self.ctrl.project
        self.checks.show_checks(self._checks(post), self._fixes, lambda c: precheck.place_of(project, c) is not None)
        fine = self.checks.level() == "ok"                  # (nothing to do about it: a line says so, not a list)
        self.checks.area.setVisible(not fine)
        self.checks.head.setToolTip("\n".join(f"✓ {tr(c.text)}" for c in self.checks.checks) if fine else "")
        meant = precheck.left_on_purpose(project)
        self.checks.show_layers([(lid, name, lid in meant) for lid, name, *_ in precheck.not_cut(project, self._saved_sheets())])

    def _layer_left_out(self, lid: str, on: bool) -> None:
        """A layer is not meant to be cut (or is, after all): kept in the project, the list is made again."""
        from ..cam import precheck
        with self.ctrl.edit("Layers not cut", geometry=False) as p:
            ids = [i for i in p.metadata.get(precheck.NOT_CUT) or [] if i != lid and p.layer(i) is not None] + ([lid] if on else [])
            p.metadata[precheck.NOT_CUT] = ids
        self._soon.start()

    def _fixes(self, c) -> list:
        """What can be done about a check from its row: ``[(text, what does it)]``."""
        if c.kind == "tools" and c.level == "wrong":
            return [("Save a file for each toolpath (the tool is changed by hand)", lambda: self.per_toolpath.setChecked(True)),
                    ("Give each tool its own number (the machine changes the tool)...", self._number_tools)]
        if c.kind == "stale" and c.def_id:
            return [("Calculate again", self._calculate_again)]
        if c.kind == "layers" and c.layer_id:
            return [("Not meant to be cut", lambda lid=c.layer_id: self._layer_left_out(lid, True))]
        return []

    def _calculate_again(self) -> None:
        old = self.ctrl.refresh_stale() & self.chosen()
        if old:
            self.ctrl.recalculate(old)
            self._name_changed()
            self.preview()

    def _number_tools(self) -> None:
        """Each tool of the ticked toolpaths gets a number of its own; every toolpath cut with that tool takes it."""
        from ..post.export import tool_kind
        from .precheck_view import ToolNumbersDialog
        side = {t.id for t in self.side_toolpaths}
        ids, mine = self.chosen(), [t for t in self.ctrl.project.toolpaths if t.id in side]
        tools = list({tool_kind(t.tool): t.tool for t in reversed(mine) if t.id in ids}.values())[::-1]
        kinds = [tool_kind(t) for t in tools]
        dlg = ToolNumbersDialog(tools, {t.tool.number for t in mine if tool_kind(t.tool) not in kinds}, self)
        if not dlg.exec():
            return
        new, late = dict(zip(kinds, dlg.numbers())), set()
        for t in mine:
            n = new.get(tool_kind(t.tool))
            if n is not None and n != t.tool.number and not self.ctrl.retune_toolpath(t.id, {"number": n}) and t.id in ids:
                late.add(t.id)
        if late and QMessageBox.question(
                self, "Tool numbers", "Some of the toolpaths changed after they were calculated: their new number goes into the G-code "
                "when they are calculated again.\n\nCalculate them now?", QMessageBox.Yes | QMessageBox.No) == QMessageBox.Yes:
            self.ctrl.recalculate(late)
        for t in mine:
            self._retitle(t.id)
        self._name_changed()
        self.preview()

    def _show_place(self, c) -> None:
        """Show in the drawing what a check is about: its sheet is opened, its vectors are selected and the view goes there,
        beside this window (which moves to the edge of the screen when it covers the drawing)."""
        from ..cam import precheck
        from ..core.geom import BBox
        at = precheck.place_of(self.ctrl.project, c)
        canvas = getattr(self.parent(), "canvas", None)
        if at is None or canvas is None or canvas.ctrl is not self.ctrl:
            return
        sheet, ids, (x0, y0, x1, y1) = at
        self.ctrl.set_sheet(sheet.id)
        self.ctrl.select(ids)
        more = max(20.0, 0.1 * max(x1 - x0, y1 - y0))          # (what is round it is seen too)

        def over():
            return self.frameGeometry().translated(-canvas.mapToGlobal(QPoint(0, 0)))
        r = over()
        if max(r.left(), canvas.width() - r.right()) < 0.4 * canvas.width() and self.screen() is not None:
            area = self.screen().availableGeometry()
            self.move(area.right() - self.frameGeometry().width(), self.y())
            r = over()
        canvas.zoom_beside(BBox(x0 - more, y0 - more, x1 + more, y1 + more), r)

    def _checks(self, post) -> list:
        """The last look before saving (cam.precheck) at what is ticked."""
        from ..cam import precheck
        from ..post.naming import toolpath_name
        files, sheets = [], []
        for s in self._saved_sheets():
            sheets.append((s, self.toolpaths(s)))
            for _tile, _sheet, tps in self.jobs(s):
                files += self._chunks(tps)
        ids, project = self.chosen(), self.ctrl.project
        stale = [(toolpath_name(project, t), t.id) for t in project.toolpaths if t.id in ids and t.id in self.ctrl.stale_ids]
        return precheck.run(project, post, files, sheets, stale, self._left_out())

    def left_out(self) -> list[tuple[str, str]]:
        """The ticked toolpaths that are in no file, with why: ``[(name, reason)]``. Never left out without a word."""
        return [(name, why) for name, why, _tid in self._left_out()]

    def _left_out(self) -> list[tuple[str, str, str]]:
        from ..post.naming import toolpath_name
        project, results, ids, out = self.ctrl.project, self.ctrl.results, self.chosen(), []
        for t in project.toolpaths:
            if t.id not in ids or any(self._cuts_on(t.id, s.id) for s in project.sheets):
                continue
            mine = [r for (tid, _sid), r in results.items() if tid == t.id]
            why = next((r.error for r in mine if r.error), None) or \
                next((w for r in mine for w in r.warnings if "Traceback" not in w), None) or \
                ("it cuts nothing" if mine else "it is not calculated yet (F5)")
            out.append((toolpath_name(project, t), tr(why), t.id))
        return out

    def _name_changed(self, *_) -> None:
        from ..post import naming
        if not hasattr(self, "name_preview") or not hasattr(self, "list") or not hasattr(self, "rev_rule"):
            return
        try:
            naming.check(self.name_parts(), self.name_sep.text() or naming.DEFAULT_SEP)
        except naming.NamingError as exc:
            from . import theme
            self.name_preview.setText(f"<span style='color:{theme.text_colour('#b91c1c').name()}'>{exc}</span>")
            return
        self._show_rows()
        n = self._next_revision()                       # (what is ticked decides whose number it is, and whether it is new)
        if n != self.revision.value():
            self._set_revision(n)
        plan = self.plan(texts=False)
        self._show_made(plan)
        names = [p.name for *_x, fs in plan for p, _t in fs]
        if [str(p) for s, _tps, _rev, fs in plan if s is plan[0][0] for p, _t in fs] != getattr(self, "_shown_files", None):
            self._soon.start()                          # (the G-code shown has the name of its file in it: made again)
        self.name_preview.setText("Files: " + (", ".join(names[:4]) + (" ..." if len(names) > 4 else "") if names else "(none)"))

    def tick_listed(self) -> None:
        """Every toolpath in the list (those of the sheet chosen)."""
        there = {self.list.item(i).data(Qt.UserRole) for i in range(self.list.count()) if not self.list.item(i).isHidden()}
        self._tick(lambda t: t.id in there)

    def tick_all(self) -> None:
        """Every toolpath, from every sheet it cuts on."""
        self.sheets.setCurrentIndex(self.sheets.findData("all"))
        self._tick(lambda t: True)

    def tick_sheet(self) -> None:
        """Tick the toolpaths that cut something on the sheet shown, and no others. A toolpath of the whole project
        belongs on every sheet (``cam.job.shown_on``): it is ticked only where it made cuts (or, not calculated yet,
        where it has vectors to cut), not on the sheets where it has nothing."""
        from ..cam.job import shown_on
        sheet = self.ctrl.sheet
        i = self.sheets.findData(sheet.id) if sheet is not None else -1     # (by its name, for everyone to see)
        if i >= 0:
            self.sheets.setCurrentIndex(i)
        project, results = self.ctrl.project, self.ctrl.results

        def here(t) -> bool:
            if sheet is None or not shown_on(project, t, sheet):
                return False
            r = results.get((t.id, sheet.id))
            if r is not None:
                return any(tp.moves for tp in r.toolpaths)
            return bool(project.vectors_for(t, sheet))
        self._tick(here)

    def _tick(self, wanted) -> None:
        """Tick the toolpaths that ``wanted(toolpath)`` says yes to, and no others."""
        self.list.blockSignals(True)
        for i in range(self.list.count()):
            it = self.list.item(i)
            t = self.ctrl.project.toolpath(it.data(Qt.UserRole))
            it.setCheckState(Qt.Checked if t is not None and wanted(t) else Qt.Unchecked)
        self.list.blockSignals(False)
        self._name_changed()                  # (the names of the files follow what is ticked)
        self._preview_soon()

    def _material_setup(self) -> None:
        MaterialDialog(self.ctrl, self).exec()
        self.preview()

    def show_values(self, tid: str | None) -> None:
        """The values of a toolpath; what changes without a calculation is written into it, then the G-code is shown again."""
        if not tid or self.ctrl.project.toolpath(tid) is None:
            return
        if ToolpathValuesDialog(self.ctrl, tid, self).exec():
            self._retitle(tid)
            self._name_changed()
            self.preview()

    def _retitle(self, tid: str) -> None:
        """The row of a toolpath in the list says what it is now."""
        from ..post.naming import toolpath_name
        t = self.ctrl.project.toolpath(tid)
        for i in range(self.list.count()):
            it = self.list.item(i)
            if t is not None and it.data(Qt.UserRole) == tid:
                on = self._sheets_of(t)
                head = it.text().split("▸ ")[0] + "▸ " if t.group and "▸ " in it.text() else \
                    (it.text().split("]  ")[0] + "]  " if it.text().startswith("[") else "")
                it.setText(head + f"{toolpath_name(self.ctrl.project, t, on[0] if on else None)}  —  "
                                  f"T{t.tool.number} {t.tool.label}")

    def _fill_posts(self, select: str | None) -> None:
        self.post.blockSignals(True)
        self.post.clear()
        for p in sorted(self.ctrl.registry.posts.values(), key=lambda p: p.name.lower()):
            self.post.addItem(p.name, p.id)
        self.post.setCurrentIndex(max(0, self.post.findData(select)))
        self.post.blockSignals(False)

    def _edit_post(self) -> None:
        """The post editor on the post chosen; what was made or changed there is in the list when it closes."""
        dlg = PostEditorDialog(self.ctrl, self, select=self.post.currentData())
        dlg.exec()
        self._fill_posts(dlg.selected_id() or self.post.currentData())
        self.preview()

    def current_post(self):
        return self.ctrl.registry.posts[self.post.currentData()]

    # -- the order of the toolpaths ----------------------------------------------------------------------------
    def order(self) -> list[str]:
        return [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())]

    def move_selected(self, delta: int) -> None:
        """▲ / ▼: the selected toolpath one place earlier / later."""
        row = self.list.currentRow()
        to = row + delta
        if row < 0 or not 0 <= to < self.list.count():
            return
        self.list.blockSignals(True)
        it = self.list.takeItem(row)
        self.list.insertItem(to, it)
        self.list.setCurrentRow(to)
        self.list.blockSignals(False)
        self._order_changed()

    def _order_changed(self) -> None:
        """The list was put in another order: the project's toolpaths follow (one undo step), then the G-code and the name."""
        shown = iter(self.order())
        listed = set(self.order())          # (the toolpaths of the other side of the project keep their places)
        self.ctrl.set_toolpath_order([next(shown) if t.id in listed else t.id for t in self.ctrl.project.toolpaths])
        self._name_changed()
        self.preview()

    def chosen(self) -> set[str]:
        return {self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.Checked}

    def toolpaths(self, sheet):
        """The calculated toolpaths of the sheet that are saved, in the order they are cut (a group together, when asked).
        With one sheet chosen, a toolpath that cuts there is saved from there only; any other ticked one from its own."""
        from ..post import naming
        ids, one = self.chosen(), self.sheets.currentData()
        if one not in (None, "all", sheet.id):
            ids = {i for i in ids if not self._cuts_on(i, one)}
        tps = [tp for tp in self.ctrl.sheet_toolpaths(sheet, enabled_only=False) if tp.def_id in ids and tp.moves]
        if getattr(self, "together", None) is not None and self.together.isChecked():
            tps = naming.group_order(self.ctrl.project, tps)
        return tps

    def jobs(self, sheet) -> list[tuple[str, object, list]]:
        """``[(file suffix, sheet, toolpaths)]``: the sheet, or one entry per tile."""
        tps = self.toolpaths(sheet)
        if not tps or not self.tile.isChecked():
            return [("", sheet, tps)] if tps else []
        from ..cam.tiling import tile_toolpaths
        tiles = tile_toolpaths(tps, sheet, self.tile_axis.currentData(),
                               self.ctrl.units.from_display(self.tile_len.value()),
                               self.ctrl.project.material.clearance)
        return [(f"_tile{i + 1}", t.sheet, t.toolpaths) for i, t in enumerate(tiles)]

    def _preview_soon(self, *_args) -> None:
        """A tick changed: the G-code is shown again, at once when that is quick, else a moment after the last click (a big
        job took a second or two for every click, and the window did not answer meanwhile)."""
        if self._last_preview_s < 0.15:
            self.preview()
        else:
            self.view.show_message("Making the G-code ...")
            self._soon.start()

    def _nothing_here(self) -> str:
        """Why no G-code is shown: none of the toolpaths ticked cuts anything (whatever sheet is open)."""
        if not self.ctrl.results:
            return ("The ticked toolpaths are not calculated yet (or cut nothing): Toolpaths > Recalculate All (F5), then "
                    "they are shown here")
        return tr("The ticked toolpaths cut nothing:") + "\n" + "\n".join(f"  {n}: {why}" for n, why in self.left_out())

    def preview(self, *args) -> None:
        import time
        t0 = time.perf_counter()
        try:
            self._preview()
        finally:
            self._last_preview_s = time.perf_counter() - t0

    def _preview(self) -> None:
        from ..post.naming import NamingError
        self._soon.stop()
        post = self.current_post()
        self.desc.setText(f"{post.description}  (*.{post.extension})")
        m = self.ctrl.project.material
        u = self.ctrl.units
        self.heights.setText(f"{material_summary(self.ctrl, self._first_sheet())} \u00b7 {tr('home')} {u.fmt(m.home[0])}, {u.fmt(m.home[1])}, "
                             f"{u.fmt(m.home[2])}")
        warn = zero_warning(self.ctrl.project)
        self.zero_warning.setText(warn)
        self.zero_warning.setVisible(bool(warn))
        none = not self.chosen()
        self.save_button.setEnabled(not none and not getattr(self, "_saving", False))
        self.save_button.setToolTip("Tick the toolpaths to save first" if none else "Write the files")
        if none:
            self._shown_files = []
            self.checks.show_checks([])
            self.view.show_message("Tick the toolpaths to save (the list above, or All)")
            return
        self._show_checks(post)
        try:
            shown = self.files(first_only=True)          # (the files as they are saved, of the first sheet)
        except NamingError as exc:
            self.view.show_message(f"The file name: {exc}")
            return
        except Exception as exc:  # broken user posts must not take the app down
            self.view.show_message(f"Post-processor error:\n{type(exc).__name__}: {exc}")
            return
        self._shown_files = [str(p) for p, _t in (shown[0][1] if shown else [])]
        if not shown:
            self.view.show_message(self._nothing_here())
            return
        (sheet, files), sheets, out = shown[0], self._saved_sheets(), []
        for name, why in self.left_out():
            out.append(f";---------- NOT IN THE FILES: {name}: {why} ----------")
        if len(sheets) > 1:
            out.append(f";---------- the G-code of the sheet {sheet.name} ({len(sheets)} sheets are saved: "
                       f"{', '.join(s.name for s in sheets)}) ----------")
        elif len(self.ctrl.project.sheets) > 1:
            out.append(f";---------- the G-code of the sheet {sheet.name} ----------")
        for path, text in files:
            if len(files) > 1:
                out.append(f";---------- file {path.name} ----------")
            out.append(text.replace("\r\n", "\n"))
        self.view.set_gcode("\n".join(out), post.options["units"] == "inch", post.options["ijk"] == "absolute")

    def save(self) -> None:
        """Save once: the button is off while the files are written and until the notice that they are saved is read, so a
        second press (or a double click) does not write them again under the next revision."""
        if getattr(self, "_saving", False):
            return
        self._saving = True
        self.save_button.setEnabled(False)
        try:
            written = self._save()
        finally:
            self._saving = False
        if not written:
            self.save_button.setEnabled(bool(self.chosen()))
            return
        # what was saved is not ticked any more: the next choice starts with nothing (the toolpath saved before stayed ticked and
        # was written again, under a new revision, with the one chosen after it)
        self._tick(lambda t: False)
        folder = written[0].parent
        names = [p.name for p in written]
        listed = "\n".join(names[:12]) + (f"\n... ({len(names) - 12} more)" if len(names) > 12 else "")
        # the notice keeps the window (and its Save button) until it is closed: nothing is saved twice by a second press
        box = QMessageBox(QMessageBox.Information, tr("Save G-code"),
                          tr("Saved {0} file(s) in {1}:").format(len(written), folder) + "\n\n" + listed,
                          QMessageBox.Ok, self)
        box.setWindowModality(Qt.WindowModal)
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.finished.connect(lambda *_: QTimer.singleShot(300, lambda: self.save_button.setEnabled(bool(self.chosen()))))
        self.saved_notice = box
        box.open()

    def _save(self) -> list:
        """Write the files into the folder that was chosen, named by the prefixes (and in a folder of the revision when that is
        asked for). Nothing is written before this. The files written."""
        import datetime
        from ..post import naming
        from ..post.export import write_text
        post = self.current_post()
        ctrl = self.ctrl
        try:
            naming.check(self.name_parts(), self.name_sep.text() or naming.DEFAULT_SEP)
        except naming.NamingError as exc:
            QMessageBox.warning(self, "Save G-code", f"The file name: {exc}")
            return []
        folder = self.folder.text().strip()
        if not folder:
            QMessageBox.information(self, "Save G-code", "Choose the folder first (Folder...), then press Save.")
            return []
        base = Path(folder)
        # what was changed while the window is open (Material Setup ...) is not saved as it was without a word
        old = (ctrl.refresh_stale() & self.chosen()) - self._as_calculated
        if old:
            r = QMessageBox.question(
                self, "Save G-code", "The drawing or the settings changed after the toolpaths were calculated.\n\n"
                "Yes: calculate them again first.\nNo: save the toolpaths as they were calculated.",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, QMessageBox.Yes)
            if r not in (QMessageBox.Yes, QMessageBox.No):
                return []
            if r == QMessageBox.Yes:
                ctrl.recalculate(old)
                if ctrl.refresh_stale() & old:                # (cancelled: nothing is saved)
                    return []
                self._name_changed()
                self.preview()
            else:
                self._as_calculated |= old
        if not self._saved_sheets():
            QMessageBox.information(self, "Save G-code", self._nothing_here())
            return []
        missing = self.left_out()
        if missing and QMessageBox.question(
                self, "Save G-code", tr("These ticked toolpaths have no cuts and will not be in the files:") + "\n\n"
                + "\n".join(f"{n}: {why}" for n, why in missing) + "\n\n" + tr("Save the other toolpaths without them?"),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return []
        self._show_checks(post)
        wrong = self.checks.wrong()
        if wrong and QMessageBox.question(
                self, "Save G-code", tr("The check found what is probably wrong:") + "\n\n" + "\n".join(tr(c.text) for c in wrong[:10]) + ("\n..." if len(wrong) > 10 else "")
                + "\n\n" + tr("Save the G-code all the same?"),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return []
        try:
            # (sheet, [(path, text)]): every file made before anything is written
            made = self.plan()
            plan = [(s, [(base / p, text) for p, text in fs]) for s, _tps, _rev, fs in made]
            # (the numbers of this save, read before its files are in the folder and before any is counted on)
            used_by: dict[str, tuple] = {}
            for s, tps, rev, _fs in made:
                key = self._rev_key(s, tps)
                used_by.setdefault(key, (rev, self._fingerprint(key, s, tps)))
        except Exception as exc:
            QMessageBox.warning(self, "Save G-code", f"{type(exc).__name__}: {exc}")
            return []
        written = []
        taken = [p for _s, out in plan for p, _t in out if p.exists()]
        if taken and QMessageBox.question(self, "Save G-code", f"{len(taken)} file(s) are there already ({taken[0].name} ...). "
                                          "Replace them?", QMessageBox.Yes | QMessageBox.No) != QMessageBox.Yes:
            return []
        for _s, out in plan:
            for path, text in out:
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    write_text(path, text)                   # (ASCII, read back: never left empty without a word)
                except Exception as exc:
                    QMessageBox.warning(self, "Save G-code", f"{type(exc).__name__}: {exc}")
                    return []
                written.append(path)
        ctrl.settings.last_post = post.id
        ctrl.settings.set_last_dir("gcode", folder)
        used = self.revision.value()
        last = {"files": [p.name for p in written], "folder": str(written[0].parent) if written else folder,
                "revision": used, "when": datetime.datetime.now().strftime("%Y-%m-%d %H:%M")}
        from ..post import revision
        rule = self.rev_rule.currentData()
        revision.set_rule(ctrl.project, rule, self.rev_scope.currentData())
        for key, (rev, fp) in used_by.items():                       # (the rule: what the next save takes)
            revision.saved(ctrl.project, key, rev, rule, fp)
            self._rev_typed.pop(key, None)
        ctrl.project.metadata["gcode_folder"] = last["folder"]
        self.open_last.setEnabled(True)
        ctrl.dirty = True
        ctrl.changed.emit()                                           # (the title and the Undo menu know)
        self._remember(last)
        self._show_last(last)
        self._set_revision(self._next_revision())
        ctrl.message.emit("Saved " + ", ".join(p.name for p in written) if written else "Nothing to save")
        # the window stays open: the next revision can be saved from it
        return written

    def _remember(self, last=None) -> None:
        from ..post import revision
        s, u = self.ctrl.settings, self.ctrl.units
        prev = s.recall("export_gcode").get("last") if last is None else last
        s.remember("export_gcode", {"tile": self.tile.isChecked(),
                                    "per_toolpath": self.per_toolpath.isChecked(), "per_group": self.per_group.isChecked(),
                                    "name_parts": self.name_parts(), "name_sep": self.name_sep.text(),
                                    "segment": self.segment.text(), "segment_sep": self.segment_sep.text(),
                                    "together": self.together.isChecked(), "stack": self.stack.isChecked(),
                                    "folder": self.folder.text().strip(), "subfolder": self.subfolder.text(),
                                    "rev_scope": self.rev_scope.currentData(), "rev_version": revision.VERSION,
                                    "rev_rule": self.rev_rule.currentData(),
                                    "last": prev,
                                    "tile_axis": self.tile_axis.currentData(),
                                    "tile_len": u.from_display(self.tile_len.value())})


# ---------------------------------------------------------------------------
# plugins / posts
# ---------------------------------------------------------------------------

class PluginsDialog(RemembersSize, QDialog):
    def __init__(self, ctrl, manager, parent=None):
        super().__init__(parent)
        self.ctrl, self.pm = ctrl, manager
        self.setWindowTitle("Plugins")
        lay = QVBoxLayout(self)
        lab = QLabel(f"Plugins are Python files or packages in <code>{paths.plugins_dir()}</code> "
                     "or installed packages exposing the <code>iyicam.plugins</code> entry point.")
        lab.setWordWrap(True)
        lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(lab)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Enabled", "Plugin", "Version", "Status"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.itemChanged.connect(self._changed)
        self.table.currentCellChanged.connect(lambda *a: self._details())
        lay.addWidget(self.table)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(140)
        lay.addWidget(self.details)
        row = QHBoxLayout()
        for text, slot in (("Install...", self.install), ("Open folder", self.open_folder),
                           ("Reload", self.reload)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        lay.addLayout(row)
        self._updating = False
        self.refresh()
        self.keep_size(ctrl, "plugins", 640, 460)

    def refresh(self) -> None:
        self._updating = True
        infos = sorted(self.pm.plugins.values(), key=lambda i: i.name.lower())
        self.infos = infos
        self.table.setRowCount(len(infos))
        for r, info in enumerate(infos):
            en = QTableWidgetItem()
            en.setFlags(en.flags() | Qt.ItemIsUserCheckable)
            en.setCheckState(Qt.Checked if info.enabled else Qt.Unchecked)
            self.table.setItem(r, 0, en)
            self.table.setItem(r, 1, QTableWidgetItem(info.name))
            self.table.setItem(r, 2, QTableWidgetItem(info.version))
            status = "loaded" if info.loaded else ("error" if info.error else "disabled")
            self.table.setItem(r, 3, QTableWidgetItem(status))
        self._updating = False

    def _details(self) -> None:
        r = self.table.currentRow()
        if 0 <= r < len(self.infos):
            i = self.infos[r]
            src = i.path or i.entry_point
            self.details.setPlainText(f"{i.description}\nAuthor: {i.author}\nSource: {src}\n\n{i.error}")

    def _changed(self, it) -> None:
        if self._updating or it.column() != 0:
            return
        info = self.infos[it.row()]
        self.pm.set_enabled(info.key, it.checkState() == Qt.Checked)
        self.ctrl.settings.disabled_plugins = sorted(self.pm.disabled)
        self.ctrl.settings.save()
        # the rows are rebuilt when this change is over: replacing the item that is being changed would delete it
        QTimer.singleShot(0, self._rebuilt)

    def _rebuilt(self) -> None:
        self.refresh()
        if hasattr(self.parent(), "rebuild_plugin_ui"):
            self.parent().rebuild_plugin_ui()

    def install(self) -> None:
        fn = open_file(self, self.ctrl.settings, "plugin", "Install plugin", "Python plugin (*.py)")
        if fn:
            dst = paths.ensure(paths.plugins_dir()) / Path(fn).name
            try:
                if not (dst.exists() and dst.samefile(fn)):   # a file picked in the plugins folder is there already
                    shutil.copy(fn, dst)
            except OSError as exc:
                QMessageBox.warning(self, "Install plugin", f"The plugin could not be copied:\n{exc}")
                return
            self.reload()

    def open_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths.ensure(paths.plugins_dir()))))

    def reload(self) -> None:
        for info in list(self.pm.plugins.values()):
            self.pm.unload(info)
        self.pm.load_all()
        self.refresh()
        if hasattr(self.parent(), "rebuild_plugin_ui"):
            self.parent().rebuild_plugin_ui()


class PostEditorDialog(RemembersSize, QDialog):
    """Create and change user post-processors: a form for every option, a text for every block, the file itself and
    a live preview (on a sample part, or on the current sheet) that can be clicked to read what each line says.

    The form and the file (TOML) are one thing seen two ways: a change in either shows in the other.  Only what
    differs from the post a post is based on is written."""

    def __init__(self, ctrl, parent=None, select: str | None = None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.current = None            # the PostProcessor shown (None: nothing, or a file that cannot be loaded)
        self.broken_path: Path | None = None
        self.draft: dict | None = None
        self.orig: dict | None = None
        self._syncing = False
        self._from = "form"            # which of the two was changed last: "form" or "text"
        self.setWindowTitle("Post-processors")
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(300)
        self._timer.timeout.connect(self._settle)
        lay = QHBoxLayout(self)
        left = QVBoxLayout()
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._load)
        left.addWidget(self.list)
        for text, slot, tip in (
                ("New from selected...", self.new, "Make your own post-processor from the one selected, then change it"),
                ("Delete", self.delete, "Delete the selected post-processor (only the ones you made)"),
                ("Open folder", self.open_folder, "The folder of your post-processor files"),
                ("Reload posts", self.reload, "Read the files again")):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            left.addWidget(b)
            if text == "Delete":
                self.delete_btn = b
        lay.addLayout(left, 1)
        right = QVBoxLayout()
        self.path_label = QLabel()
        self.path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        right.addWidget(self.path_label)
        self.tabs = QTabWidget()
        settings = QWidget()
        sl = QVBoxLayout(settings)
        sl.setContentsMargins(0, 6, 0, 0)
        top = QFormLayout()
        self.name_edit, self.desc_edit, self.ext_edit = QLineEdit(), QLineEdit(), QLineEdit()
        self.ext_edit.setMaxLength(8)
        self.ext_edit.setToolTip("The ending of the files, like nc or tap")
        top.addRow("Name", self.name_edit)
        top.addRow("Description", self.desc_edit)
        top.addRow("File extension", self.ext_edit)
        sl.addLayout(top)
        self.options = OptionsForm()
        sl.addWidget(self.options, 1)
        self.tabs.addTab(settings, "Settings")
        self.blocks = BlocksEditor()
        self.tabs.addTab(self.blocks, "Blocks of text")
        self.edit = QPlainTextEdit()
        self.edit.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.edit.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.tabs.addTab(self.edit, "File (TOML)")
        right.addWidget(self.tabs, 3)
        self.status = QLabel()
        self.status.setWordWrap(True)
        right.addWidget(self.status)
        row = QHBoxLayout()
        self.save_btn = QPushButton("Save")
        self.save_btn.clicked.connect(self.save)
        row.addWidget(self.save_btn)
        row.addStretch(1)
        row.addWidget(QLabel("Preview on"))
        self.source = QComboBox()
        self.source.addItem("a sample part", "sample")
        self.source.addItem("the current sheet", "sheet")
        self.source.setToolTip("The sample part has a rounded plate, a hole to drill and a round pocket: arcs, "
                               "drilling and two tools. The sheet needs calculated toolpaths.")
        self.source.currentIndexChanged.connect(lambda _i: self._settle())
        row.addWidget(self.source)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        right.addLayout(row)
        self.view = ExplainedGcode(note_height=100)
        self.out = self.view.text
        right.addWidget(self.view, 2)
        lay.addLayout(right, 3)
        for w in (self.name_edit, self.desc_edit, self.ext_edit):
            w.textEdited.connect(self._form_changed)
        self.options.changed.connect(self._form_changed)
        self.blocks.changed.connect(self._form_changed)
        self.edit.textChanged.connect(self._text_changed)
        self.refresh(select)
        self.keep_size(ctrl, "posts", 1100, 780)

    # -- the list ------------------------------------------------------------------------------
    def refresh(self, select: str | None = None) -> None:
        from ..builtins import USER_POST_ERRORS
        self.list.blockSignals(True)
        self.list.clear()
        self.posts = sorted(self.ctrl.registry.posts.values(), key=lambda p: p.name.lower())
        self.broken = sorted(USER_POST_ERRORS.items())   # files that could not be loaded, still to be mended here
        row = 0
        for i, p in enumerate(self.posts):
            it = QListWidgetItem(("✎ " if editing.is_user_post(p) else "") + p.name)
            self.list.addItem(it)
            if p.id == select:
                row = i
        for i, (path, _) in enumerate(self.broken):
            self.list.addItem(QListWidgetItem(f"⚠ {Path(path).name} (cannot be loaded)"))
            if select is not None and Path(path).stem == select:
                row = len(self.posts) + i
        self.list.blockSignals(False)
        self.list.setCurrentRow(row)

    def selected_id(self) -> str | None:
        """The id of the post that is shown (``None`` for a file that cannot be loaded)."""
        return self.current.id if self.current is not None else None

    # -- showing a post --------------------------------------------------------------------------
    def _say(self, text: str, kind: str = "") -> None:
        color = {"bad": "#b91c1c", "warn": "#b45309"}.get(kind)
        self.status.setStyleSheet(f"color:{color}" if color else "")
        self.status.setText(text)

    def _set_text(self, text: str) -> None:
        self._syncing = True
        try:
            self.edit.setPlainText(text)
        finally:
            self._syncing = False

    def _fill(self, draft: dict, original: dict, editable: bool) -> None:
        """The form shows a draft (the marks show what differs from ``original``)."""
        self._syncing = True
        try:
            self.name_edit.setText(draft.get("name", ""))
            self.desc_edit.setText(draft.get("description", ""))
            self.ext_edit.setText(draft.get("extension", ""))
            for w in (self.name_edit, self.desc_edit, self.ext_edit):
                w.setEnabled(editable)
            self.options.load(draft["options"], original["options"], editable)
            self.blocks.load(draft["blocks"], original["blocks"], editable)
        finally:
            self._syncing = False

    def _load_broken(self, path: str, error: str) -> None:
        """A post file that could not be loaded: its text can be edited, and the mistake is shown."""
        self._timer.stop()
        self.current = None
        self.draft = self.orig = None
        self.broken_path = Path(path)
        self.path_label.setText(f"{path}   [cannot be loaded]")
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError as exc:
            text = f"# {exc}"
        self._set_text(text)
        self.edit.setReadOnly(False)
        self.tabs.setCurrentWidget(self.edit)
        self.tabs.setTabEnabled(0, False)
        self.tabs.setTabEnabled(1, False)
        self.save_btn.setEnabled(True)
        self.delete_btn.setEnabled(True)
        self._say("")
        self.view.show_message(f"This post-processor cannot be loaded:\n{error}\n\nCorrect it and save.")

    def _load(self, row: int) -> None:
        if len(self.posts) <= row < len(self.posts) + len(self.broken):
            self._load_broken(*self.broken[row - len(self.posts)])
            return
        if not 0 <= row < len(self.posts):
            return
        self._timer.stop()
        self.broken_path = None
        p = self.posts[row]
        self.current = p
        self.draft = editing.draft_of(p)
        self.orig = copy.deepcopy(self.draft)
        user = editing.is_user_post(p)
        self.path_label.setText(str(p.path or "(defined by a plugin)") + ("" if user else "   [read only]"))
        text = Path(p.path).read_text(encoding="utf-8") if p.path and Path(p.path).exists() else \
            json.dumps(p.definition, indent=2)
        self._set_text(text)
        self.edit.setReadOnly(not user)
        self.tabs.setTabEnabled(0, True)
        self.tabs.setTabEnabled(1, True)
        self.save_btn.setEnabled(user)
        self.delete_btn.setEnabled(user)
        self._fill(self.draft, self.orig, user)
        self._say("" if user else "This post-processor comes with the program and cannot be changed. "
                                  "Use \u201cNew from selected...\u201d to make your own from it.")
        self._test(p)

    # -- the form and the file are one thing --------------------------------------------------------
    def _form_changed(self, *_args) -> None:
        """A field of the form was changed by a person: the file is written again from the form."""
        if self._syncing or self.draft is None or self.current is None:
            return
        self.draft["name"], self.draft["description"] = self.name_edit.text(), self.desc_edit.text()
        self.draft["extension"] = self.ext_edit.text().strip().lstrip(".").lower() or "nc"
        self.draft["options"] = dict(self.options.options)
        self.draft["blocks"] = dict(self.blocks.blocks)
        self._from = "form"
        if self._write_toml():
            self._timer.start()

    def _write_toml(self) -> bool:
        try:
            clean, warnings = editing.clean_draft(self.draft)
        except editing.PostEditError as exc:
            self._say(str(exc), "bad")
            return False
        clean["id"] = self.current.id
        parent = editing.parent_of(clean["extends"], self.ctrl.registry.posts, self.current.id)
        if parent is None:
            clean["extends"] = ""
        self._set_text(editing.dump_toml(editing.own_definition(clean, parent)))
        self._say("\n".join(warnings), "warn" if warnings else "")
        return True

    def _text_changed(self) -> None:
        """The file was typed in: the form follows it (after a short pause, when what was typed makes sense)."""
        if self._syncing:
            return
        self._from = "text"
        self._timer.start()

    def _post_of_text(self, text: str):
        """``(PostProcessor, parsed TOML)`` of the text of the file; raises what is wrong with it."""
        from ..post.engine import PostProcessor
        from ..post.loader import merge
        d = tomllib.loads(text)
        pid = str(d.get("id") or (self.current.id if self.current is not None else "draft"))
        known = {p.id: p.definition for p in self.ctrl.registry.posts.values() if p.id != pid}
        parent = known.get(d.get("extends")) if d.get("extends") else None
        full = merge(parent, d) if parent else dict(d)
        full["id"] = pid
        return PostProcessor(full, self.current.path if self.current is not None else None), d

    def _settle(self) -> None:
        """Whatever was changed, the file is the truth: it is read, the form follows (when the file was typed in) and
        the preview is made again."""
        if self.current is not None and not editing.is_user_post(self.current):
            self._test(self.current)               # (a post that is read only: there is no file text to read again)
            return
        text = self.edit.toPlainText()
        try:
            post, parsed = self._post_of_text(text)
        except Exception as exc:  # noqa: BLE001  (a file that is wrong while it is being typed is not an error)
            self._say(f"{type(exc).__name__}: {exc}", "bad")
            self.view.show_message(f"This file cannot be used yet:\n{type(exc).__name__}: {exc}")
            return
        if self.current is not None and self.draft is not None:
            if self._from == "text":
                self.draft = editing.draft_of(post, str(parsed.get("extends") or ""))
                self._fill(self.draft, self.orig, editing.is_user_post(self.current))
            try:
                warnings = editing.clean_draft(self.draft)[1]
            except editing.PostEditError as exc:
                self._say(str(exc), "bad")
            else:
                self._say("\n".join(warnings), "warn" if warnings else "")
        self._test(post)

    def _test(self, post) -> None:
        """The preview: the G-code of a sample part (or of the current sheet) written with ``post``."""
        from ..post.export import post_toolpaths
        try:
            tps = self.ctrl.sheet_toolpaths() if self.source.currentData() == "sheet" else []
            if self.source.currentData() == "sheet" and not tps:
                self.view.show_message("(calculate a toolpath to see a preview of the sheet)")
                return
            files = post_toolpaths(self.ctrl.project, self.ctrl.sheet, tps, post, "preview") if tps \
                else editing.sample_files(post)
        except Exception as exc:  # noqa: BLE001  (a post that fails while it is being made is told, not raised)
            self.view.show_message(f"Error: {type(exc).__name__}: {exc}")
            return
        self.view.set_gcode("\n".join(t for _, t in files)[:300000], post.options["units"] == "inch",
                            post.options["ijk"] == "absolute")

    # -- making, saving, deleting ----------------------------------------------------------------------
    def new(self) -> None:
        base = self.current
        if base is None:
            return
        name, ok = QInputDialog.getText(self, "New post-processor", "Name:", text=base.name + " (custom)")
        if not ok or not name:
            return
        d = editing.draft_of(base, extends=base.id)
        d.update(id="", name=name.strip(), description=f"Based on {base.name}")
        try:
            target, _warnings = editing.save_user_post(d, self.ctrl.registry.posts)
        except (editing.PostEditError, OSError) as exc:
            QMessageBox.warning(self, "Post-processors", str(exc))
            return
        from ..post.loader import read_definition
        self.reload(select=str(read_definition(target).get("id") or target.stem))

    def save(self) -> None:
        self._timer.stop()
        broken = self.broken_path
        if broken is not None:
            broken.write_text(self.edit.toPlainText(), encoding="utf-8")
            self.reload(select=broken.stem)
            return
        p = self.current
        if p is None or not editing.is_user_post(p):
            return
        Path(p.path).write_text(self.edit.toPlainText(), encoding="utf-8")
        self.reload(select=p.id)

    def delete(self) -> None:
        p, broken = self.current, self.broken_path
        target = Path(p.path) if p is not None and editing.is_user_post(p) else broken
        if target is None:
            return
        name = p.name if p is not None else target.name
        if QMessageBox.question(self, "Post-processors", f"Delete \u201c{name}\u201d?") != QMessageBox.Yes:
            return
        try:
            target.unlink(missing_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, "Post-processors", str(exc))
            return
        self.reload()

    def reload(self, select: str | None = None) -> None:
        from ..builtins import load_user_posts
        self._timer.stop()
        reg = self.ctrl.registry
        reg.remove_source("user-posts")
        try:
            load_user_posts(reg)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Post-processors", f"{type(exc).__name__}: {exc}")
        self.refresh(select if isinstance(select, str) else None)

    def open_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths.ensure(paths.posts_dir()))))

    def done(self, result: int) -> None:
        self._timer.stop()
        super().done(result)


# ---------------------------------------------------------------------------
# text / import / preferences
# ---------------------------------------------------------------------------

class TextDialog(QDialog):
    DEFAULTS = {"text": "iyiCAM", "font": "", "height": 30.0, "bold": False, "italic": False, "align": "left",
                "spacing": 0.0}

    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.setWindowTitle("Text")
        lay = QVBoxLayout(self)
        form = QFormLayout()
        L = dict(self.DEFAULTS)   # what the last text was set to, if it still fits
        for k, v in ctrl.settings.recall("text").items():
            if k in L and type(v) is type(L[k]) or (k in ("height", "spacing") and isinstance(v, (int, float))
                                                    and not isinstance(v, bool)):
                L[k] = v
        if L["align"] not in ("left", "center", "right"):
            L["align"] = "left"
        L["height"] = max(0.1, float(L["height"]))
        self.edit = QPlainTextEdit(L["text"])
        self.edit.setMaximumHeight(90)
        form.addRow("Text", self.edit)
        self.font = QFontComboBox()
        if L["font"]:
            self.font.setCurrentFont(QFont(L["font"]))
        form.addRow("Font", self.font)
        u = ctrl.units
        self.height = QDoubleSpinBox()
        self.height.setRange(0.1, 10000)
        self.height.setSuffix(u.suffix)
        self.height.setValue(u.to_display(L["height"]))
        form.addRow("Capital height", self.height)
        self.spacing = QDoubleSpinBox()
        self.spacing.setRange(-1000, 1000)
        self.spacing.setSuffix(u.suffix)
        self.spacing.setValue(u.to_display(L["spacing"]))
        form.addRow("Extra letter spacing", self.spacing)
        self.bold, self.italic = QCheckBox("Bold"), QCheckBox("Italic")
        self.bold.setChecked(L["bold"])
        self.italic.setChecked(L["italic"])
        row = QHBoxLayout()
        row.addWidget(self.bold)
        row.addWidget(self.italic)
        form.addRow("Style", row)
        self.align = QComboBox()
        for a in ("left", "center", "right"):
            self.align.addItem(a.title(), a)
        self.align.setCurrentIndex(max(0, self.align.findData(L["align"])))
        form.addRow("Alignment", self.align)
        lay.addLayout(form)
        lay.addWidget(buttons(self))

    def text(self) -> str:
        return self.edit.toPlainText()

    def contours(self):
        from .qtgeom import text_contours
        u = self.ctrl.units
        v = {"text": self.text(), "font": self.font.currentFont().family(),
             "height": u.from_display(self.height.value()), "bold": self.bold.isChecked(),
             "italic": self.italic.isChecked(), "align": self.align.currentData(),
             "spacing": u.from_display(self.spacing.value())}
        self.ctrl.settings.remember("text", v)
        return text_contours(v["text"], v["font"], v["height"], v["bold"], v["italic"], v["spacing"],
                             align=v["align"])


class ImportDialog(QDialog):
    UNITS = [("auto", "Automatic (from file)"), ("1", "Millimetres"), ("25.4", "Inches"), ("10", "Centimetres"),
             ("1000", "Metres")]

    def __init__(self, ctrl, path: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Import {Path(path).name}")
        dxf = path.lower().endswith(".dxf")
        params = [Param("keep_layers", "Use the file's layers", "bool", True)]
        if path.lower().endswith(".cdr"):
            params = [Param("scale", "Scale", "percent", 100.0, min=0.001)]
        elif Path(path).suffix.lower() in (".pdf", ".ai", ".eps", ".ps"):
            params += [Param("scale", "Scale", "percent", 100.0, min=0.001),
                       Param("text_to_curves", "Turn text into outlines (Ghostscript)", "bool", True,
                             help="Letters in a PDF are a font, not outlines: Ghostscript, when installed, "
                                  "turns them into outlines.")]
            if Path(path).suffix.lower() in (".pdf", ".ai"):
                params.append(Param("page", "Page", "int", 1, min=1, max=9999))
        elif dxf:
            from ..formats.dxf import detect_units
            code, name = detect_units(path)
            params = [Param("units", f"Units (file says: {name})", "choice", "auto", choices=self.UNITS),
                      Param("join", "Join gaps up to", "length", 0.05, min=0.0)] + params
        else:
            if Path(path).suffix.lower() in (".plt", ".hpgl", ".hpg"):
                params = [Param("keep_layers", "A layer for each pen (Pen 1, Pen 2 ...)", "bool", True),
                          Param("join", "Join gaps up to", "length", 0.05, min=0.0),
                          Param("close", "Close outlines whose ends are this close", "length", 0.5, min=0.0,
                                help="Many programs leave the two ends of an outline a hair apart: such an outline "
                                     "is closed (0: none is)")]
            params.append(Param("scale", "Scale", "percent", 100.0, min=0.001))
        params.append(Param("center", "Centre on the sheet", "bool", False))
        self.ctrl = ctrl
        self.params = params
        self.key = f"import:{Path(path).suffix.lower().lstrip('.')}"
        lay = QVBoxLayout(self)
        self.form = ParamForm(params, ctrl.settings.recall(self.key, params), ctrl.units)
        lay.addWidget(self.form)
        lay.addWidget(buttons(self, "Import"))

    def values(self) -> dict:
        v = self.form.values()
        self.ctrl.settings.remember(self.key, v, self.params)
        return v


class ExportOptionsDialog(QDialog):
    """The options of a file format (``Exporter.params``), remembered for the next export."""

    def __init__(self, ctrl, exporter, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Export {exporter.label}")
        self.ctrl, self.params = ctrl, exporter.params
        self.key = f"export:{exporter.extension}"
        lay = QVBoxLayout(self)
        self.form = ParamForm(self.params, ctrl.settings.recall(self.key, self.params), ctrl.units)
        lay.addWidget(self.form)
        lay.addWidget(buttons(self, "Export"))

    def values(self) -> dict:
        v = self.form.values()
        self.ctrl.settings.remember(self.key, v, self.params)
        return v


def _gpu_missing() -> bool:
    """Whether CuPy is not there at all (looked for, not loaded: loading it takes a second)."""
    import importlib.util
    from ..core import paths
    paths.use_gpu_libs()
    try:
        return importlib.util.find_spec("cupy") is None
    except (ImportError, ValueError):
        return True


def _gpu_state() -> str:
    if _gpu_missing():
        return "CuPy is not installed yet: switching this on offers to install it (a download of about 1 GB)."
    return "CuPy is installed; whether the card can be used is found out at the first nesting (else the usual way)."


def _install_command() -> tuple[list[str], str]:
    """How CuPy is installed here, and where: into the Python iyiCAM runs in; the packaged program (it has no Python
    to install into) with the pip it carries, into a folder of the user folder that it then reads."""
    import sys
    pkg = "cupy-cuda12x[ctk]>=13"
    if not getattr(sys, "frozen", False):
        return [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", pkg], sys.executable
    from ..core import paths
    cli = Path(sys.executable).with_name("iyicam-cli.exe" if sys.platform == "win32" else "iyicam-cli")
    target = paths.gpu_libs_dir()
    return ([str(cli), "pip", "install", "--disable-pip-version-check", "--no-input", "--only-binary", ":all:",
             "--upgrade", "--target", str(target), pkg], str(target))


def _drop_own_numpy(target: Path) -> None:
    """The packaged program has its own NumPy: the one pip put beside CuPy would be a second one."""
    import shutil
    for d in list(target.glob("numpy")) + list(target.glob("numpy-*.dist-info")) + list(target.glob("numpy.libs")):
        shutil.rmtree(d, ignore_errors=True)
    shutil.rmtree(target / "bin", ignore_errors=True)


def _install_cupy(parent) -> bool:
    """Installs CuPy (with its CUDA libraries) after asking; whether it is there then."""
    import subprocess
    import sys
    cmd, where = _install_command()
    if QMessageBox.question(parent, "Nesting on the graphics card",
                            "This needs CuPy (an NVIDIA card and its driver too). Install it now?\n\n"
                            "pip install cupy-cuda12x[ctk] into\n" + where + "\n\n"
                            "It is a download of about 1 GB (2 to 3 GB on disk) and takes a few minutes.") != QMessageBox.StandardButton.Yes:
        return False
    from PySide6.QtCore import QEventLoop
    from PySide6.QtWidgets import QProgressDialog
    box = QProgressDialog("Installing CuPy (a few minutes)...", None, 0, 0, parent)
    box.setWindowTitle("Nesting on the graphics card")
    box.setWindowModality(Qt.WindowModality.WindowModal)
    box.setMinimumDuration(0)
    box.show()
    out: dict = {}
    loop = QEventLoop()

    def work():
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", creationflags=flags)
            out["ok"], out["log"] = r.returncode == 0, (r.stdout + r.stderr)[-1500:]
        except OSError as e:
            out["ok"], out["log"] = False, str(e)

    job = threading.Thread(target=work, daemon=True)
    collector.start(job)
    tick = QTimer()
    tick.timeout.connect(lambda: None if job.is_alive() else loop.quit())   # (the window stays drawn meanwhile)
    tick.start(200)
    loop.exec()
    tick.stop()
    box.close()
    if getattr(sys, "frozen", False) and out.get("ok"):
        _drop_own_numpy(Path(where))
    import importlib
    importlib.invalidate_caches()
    if not out.get("ok") or _gpu_missing():
        QMessageBox.warning(parent, "Nesting on the graphics card",
                            "CuPy could not be installed; the nesting stays on the processors.\n\n" + out.get("log", ""))
        return False
    return True


class PreferencesDialog(QDialog):
    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        s = ctrl.settings
        self.setWindowTitle("Preferences")
        from .. import i18n
        params = [
            Param("language", "Language", "choice", s.language if s.language in i18n.LANGS else "auto",
                  choices=[("auto", "Automatic (the language of the computer)")] + list(i18n.LANGS.items()),
                  help="The language of the window; it changes when iyiCAM starts again"),
            Param("units", "Display units", "choice", s.units, choices=[("mm", "Millimetres"), ("cm", "Centimetres"), ("m", "Metres"),
                                                                      ("inch", "Inches")]),
            Param("feed_units", "Feed rates", "choice", s.feed_units,
                  choices=[("min", "Per minute (mm/min)"), ("s", "Per second (mm/s)")],
                  help="How feed and plunge rates are shown and typed; the G-code is always per minute (F)"),
            Param("theme", "Appearance", "choice", s.theme,
                  choices=[("system", "Follow the system"), ("light", "Light"), ("dark", "Dark")]),
            Param("grid", "Grid spacing (mm)", "float", s.grid, min=0.0),
            Param("snap_grid", "Snap to grid", "bool", s.snap_grid),
            Param("snap_objects", "Snap to vectors (nodes, middles, centres, crossings, sheet)", "bool",
                  s.snap_objects),
            Param("snap_align", "Snap level with a node (same X or Y)", "bool", s.snap_align),
            Param("snap_edges", "Snap to any point on a vector", "bool", s.snap_edges),
            Param("snap_radius", "Snap reach (pixels)", "float", s.snap_radius, min=2.0, max=60.0,
                  help="How near the pointer has to be for something to catch it; the same at every zoom"),
            Param("empty_in_selection", "A click on an empty spot inside the selection", "choice",
                  getattr(s, "empty_in_selection", "clear"),
                  choices=[("clear", "Unselects (a drag from there moves the selection)"),
                           ("keep", "Keeps the selection (a drag from there moves it)"),
                           ("outside", "As outside it (a drag from there draws a selection box)")],
                  help="The empty room between the selected vectors, inside the dotted box round them"),
            Param("resize_handles", "Resize handles round a selection (mouse)", "bool", s.resize_handles,
                  help="Off: a selection is only dragged, from anywhere inside it (also Vectors > Edit)"),
            Param("nudge_mode", "Arrow key step", "choice", s.nudge_mode,
                  choices=[("auto", "Automatic (follows the zoom: far moves more, close finer)"), ("fixed", "Fixed")]),
            Param("nudge_step", "Fixed arrow key step", "length", s.nudge_step, min=0.001, visible={"nudge_mode": "fixed"},
                  help="Shift: 10 times, Ctrl: a tenth"),
            Param("inner_grouping", "Cut order of new toolpaths", "choice", getattr(s, "inner_grouping", "part"),
                  choices=[("part", "Part by part (its inner pieces, then its outline)"),
                           ("depth", "Inner pieces of all parts first, then the outlines")],
                  help="Inner pieces: the holes of a part, the hub of a ring, parts nested in its holes. A toolpath "
                       "keeps its own (Cut Order panel; Toolpaths menu for all of them)"),
            Param("auto_recalculate", "Recalculate toolpaths automatically after every edit", "bool", s.auto_recalculate),
            Param("calculate_on_open", "Calculate the toolpaths when a file that keeps none is opened", "bool", s.calculate_on_open,
                  help="Toolpaths kept in the file are shown as they were calculated and never calculated again by opening it"),
            Param("ask_tool", "A new toolpath asks for its tool from the tool database first", "bool", s.ask_tool),
            Param("show_directions", "Show direction arrows", "bool", s.show_directions),
            Param("sim_resolution", "Simulation resolution (mm, 0 = auto)", "float", s.sim_resolution, min=0.0),
            Param("experimental_gpu_nesting", "Nesting on the graphics card (NVIDIA)", "bool",
                  s.experimental_gpu_nesting, group="Experimental",
                  help="Experimental. The nesting makes its layouts on an NVIDIA graphics card, many at once (it needs "
                       "CuPy). Plates that are not rectangles, parts fixed on a plate, rows / columns and squeezing "
                       "in are nested the usual way.\n" + _gpu_state()),
        ]
        from ..cam import tp_defaults
        mine = tp_defaults.load()             # (kept in the user folder: the web app has the same)
        params += [Param(k, label, "length", mine[k], min=0.0, max=100.0,
                         help="For new toolpaths; 0: the cut stops at the bottom of the material") for k, label, _ in tp_defaults.KEYS]
        lay = QVBoxLayout(self)
        self.form = ParamForm(params, None, ctrl.units)
        short_choices(self.form)
        lay.addWidget(scroll(self.form))                    # (all of it to be seen, on a small screen by scrolling)
        lay.addWidget(buttons(self))
        fit(self, max(900, self.sizeHint().width()), 760)       # (wide: the long choices are read without opening them)

    def accept(self) -> None:
        v = self.form.values()
        s = self.ctrl.settings
        window = self.parent()
        lang_changed = v.get("language", s.language) != s.language
        if v.get("experimental_gpu_nesting") and not s.experimental_gpu_nesting and _gpu_missing():
            v["experimental_gpu_nesting"] = _install_cupy(self)   # (no CuPy here yet: offered, else it stays off)
        from ..cam import tp_defaults
        tp_defaults.save({k: v.pop(k) for k, _, _ in tp_defaults.KEYS if k in v})
        for k, val in v.items():
            if k in ("show_directions", "show_cut_order", "show_route", "show_starts") and hasattr(window, "set_view"):
                window.set_view(k, bool(val))              # (the View menu and the drawing follow)
            elif k not in ("units", "theme"):
                setattr(s, k, val)
        self.ctrl.set_units(v["units"])
        if hasattr(window, "sync_snap"):
            window.sync_snap()
        if hasattr(window, "sync_edit_options"):
            window.sync_edit_options()
        if hasattr(window, "set_theme"):
            window.set_theme(v["theme"])
        else:
            s.theme = v["theme"]
        s.save()
        super().accept()
        if lang_changed:
            _offer_restart(window)


def _offer_restart(window) -> None:
    """The language is set when the program starts: it can start again now (the open projects are asked about and
    opened again, as at every start)."""
    import sys
    from PySide6.QtCore import QProcess
    if QMessageBox.question(window, "Language", "The new language is used when iyiCAM starts again. Start again now?"
                            ) != QMessageBox.StandardButton.Yes:
        return
    if window is None or not window.close():
        return
    if getattr(sys, "frozen", False):
        QProcess.startDetached(sys.executable, [])
    else:
        QProcess.startDetached(sys.executable, ["-m", "iyicam"])
