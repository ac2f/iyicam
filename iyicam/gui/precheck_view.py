"""The list of checks in the Save G-code window (:mod:`iyicam.cam.precheck`)."""
from __future__ import annotations

import threading
import time
from typing import Callable

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QMenu, QMessageBox, QPushButton, QScrollArea,
                               QSizePolicy, QSpinBox, QVBoxLayout, QWidget)

from ..cam.precheck import Check, own_numbers, worst
from ..i18n import tr
from . import theme

COLOURS = {"ok": ("#2e7d32", "#66bb6a"), "look": ("#b26a00", "#ffca28"), "wrong": ("#c62828", "#ef5350")}
SIGNS = {"ok": "✓", "look": "!", "wrong": "✕"}          # (never the colour alone)
ROWS = 6                                                # shown at once, the others by scrolling
Fix = tuple[str, Callable[[], None]]


def _light(level: str) -> QPixmap:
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
    pm.setDevicePixelRatio(2.0)
    return pm


class Row(QWidget):
    """One check: its sign, what it says and what can be done about it. A click shows where it is."""

    clicked = Signal()

    def __init__(self, check: Check, fixes: list[Fix], has_place: bool, parent=None, tick: bool | None = None):
        super().__init__(parent)
        self.check, self.has_place = check, has_place
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 2, 6, 2)
        self.tick: QCheckBox | None = None
        if tick is None:
            sign = QLabel()
            sign.setPixmap(_light(check.level))
            lay.addWidget(sign)
        else:                                            # (something to choose, not something found)
            self.tick = QCheckBox()
            self.tick.setChecked(tick)
            lay.addWidget(self.tick)
        self.text = QLabel(tr(check.text))
        self.text.setTextFormat(Qt.PlainText)
        self.text.setWordWrap(True)                      # (what to do about it stands at the end of a line: never cut off)
        self.text.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay.addWidget(self.text, 1)
        self.button: QPushButton | None = None
        if fixes:
            b = self.button = QPushButton()
            b.setAutoDefault(False)                      # (Enter saves, it fixes nothing)
            b.setStyleSheet("padding: 2px 10px;")
            b.setText(fixes[0][0] if len(fixes) == 1 else "Fix")
            if len(fixes) == 1:
                b.clicked.connect(lambda _c=False, fn=fixes[0][1]: fn())
            else:
                b.setMenu(QMenu(b))
                for label, fn in fixes:
                    b.menu().addAction(label, fn)
            lay.addWidget(b)
        if has_place:
            self.setCursor(Qt.PointingHandCursor)
            self.setToolTip("Click to see where it is in the drawing")

    def mouseReleaseEvent(self, event) -> None:
        if self.has_place and event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()

    def mark(self, on: bool) -> None:
        f = self.text.font()
        f.setBold(on)
        self.text.setFont(f)


class CheckList(QWidget):
    """A line that sums up the checks and a row for each of them, what is wrong first."""

    left_out = Signal(str, bool)          # (a layer is left without a toolpath on purpose, or is asked about again)
    asked_where = Signal(object)          # (the check whose place is to be shown)

    def __init__(self, parent=None, title: str = "Check before cutting"):
        super().__init__(parent)
        self.title = title
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.head = QLabel()
        self.not_cut = QPushButton()
        self.not_cut.setAutoDefault(False)
        self.not_cut.setStyleSheet("padding: 2px 10px;")
        self.not_cut.setText("Layers not cut")
        self.not_cut.setToolTip("The layers with vectors that no toolpath takes. Tick those that are not meant to be cut: they are not asked about again in this project")
        self.not_cut.setMenu(QMenu(self.not_cut))
        top = QHBoxLayout()
        top.addWidget(self.head, 1)
        top.addWidget(self.not_cut)
        lay.addLayout(top)
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QFrame.StyledPanel)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        lay.addWidget(self.area)
        self.rows: list[Row] = []
        self.checks: list[Check] = []

    def show_checks(self, checks: list[Check], fixes: Callable[[Check], list[Fix]] = lambda c: [],
                    has_place: Callable[[Check], bool] = lambda c: False,
                    tick: Callable[[Check], bool | None] = lambda c: None) -> None:
        self.checks = list(checks)
        wrong, look = (sum(c.level == lv for c in checks) for lv in ("wrong", "look"))
        self.head.setText(self.title + ": " + (f"{wrong} probably wrong, {look} to look at" if wrong else
                                                      f"{look} to look at" if look else "all right"))
        at = self.area.verticalScrollBar().value()
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(0)
        self.rows = []
        for c in checks:
            r = Row(c, fixes(c), has_place(c), inner, tick(c))
            r.clicked.connect(lambda r=r: self._clicked(r))
            lay.addWidget(r)
            self.rows.append(r)
        lay.addStretch(1)
        old = self.area.takeWidget()
        if old is not None:
            old.hide()
            old.deleteLater()                            # (not at once: it may be one of its own buttons that was pressed)
        self.area.setWidget(inner)
        self._fit()
        self.area.verticalScrollBar().setValue(at)
        self.setVisible(bool(checks))

    def _clicked(self, row: Row) -> None:
        for r in self.rows:
            r.mark(r is row)
        self.asked_where.emit(row.check)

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
        w = max(50, self.width() - 2 * self.area.frameWidth())
        self.area.setFixedHeight(sum(max(r.heightForWidth(w), r.minimumSizeHint().height()) for r in self.rows[:ROWS])
                                 + 2 * self.area.frameWidth() + 4)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def wrong(self) -> list[Check]:
        return [c for c in self.checks if c.level == "wrong"]

    def level(self) -> str:
        return worst(self.checks)


class DrawingCheck(QDialog):
    """A small window beside the drawing that came in: what to look at before it is cut (:mod:`iyicam.cam.drawcheck`), and the
    toolpaths the jobs of before had in a plate as thick (:mod:`iyicam.cam.jobhistory`; made when they are asked for, never by
    themselves). It never holds the work up: the drawing can be edited while it is open, it follows what is done and goes when
    nothing is left."""

    def __init__(self, ctrl, ids: list[str], parent, places: list[str] | None = None):
        super().__init__(parent)
        self.setWindowFlag(Qt.Tool, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.setWindowTitle("Drawing check")
        self.ctrl, self.ids = ctrl, set(ids)
        self.past: list = []                             # (the jobs of before, once they are read)
        self.suggested: list = []
        self.ticks: dict[str, bool] = {}                 # (what the person ticked or left out, by role)
        self.made = False                                # (the toolpaths are made: nothing is proposed again)
        self._making = False
        self.wanted = False                              # (there is something to show)
        self._seen: tuple = ()                           # (what was looked at last, and what was found)
        lay = QVBoxLayout(self)
        self.list = CheckList(self, "The drawing")
        self.list.not_cut.hide()
        self.list.asked_where.connect(self._show_place)
        lay.addWidget(self.list)
        self.offer = CheckList(self)
        self.offer.not_cut.hide()
        self.offer.asked_where.connect(self._show_place)
        lay.addWidget(self.offer)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.close)
        self.apply_button = bb.addButton("Make these toolpaths", QDialogButtonBox.ActionRole)
        self.apply_button.setAutoDefault(False)
        self.apply_button.clicked.connect(self.make_toolpaths)
        lay.addWidget(bb)
        self.setMinimumWidth(480)
        for w in (self.list, self.offer):
            w.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
            w.hide()
        self.apply_button.hide()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(300)                     # (a row of changes: looked at once)
        self._timer.timeout.connect(lambda: self.refresh())
        ctrl.changed.connect(self._timer.start)
        ctrl.project_replaced.connect(self.close)
        self._reading: list | None = None                # (what the reading of the jobs hands over; None: none is running)
        self._poll = QTimer(self)
        self._poll.setInterval(100)
        self._poll.timeout.connect(self._read)
        if places:
            self._reading = got = []

            def read():                                  # (aside: some thousand folders may be looked through)
                from ..cam import jobhistory
                try:
                    got.append(jobhistory.jobs(places))
                except Exception:                        # (what cannot be read proposes nothing)
                    got.append([])
            threading.Thread(target=read, name="jobs of before", daemon=True).start()
            self._poll.start()

    @property
    def reading(self) -> bool:
        return self._reading is not None

    def _read(self) -> None:
        if self._reading:
            self.past, self._reading = self._reading[0], None
            self._poll.stop()
            self.refresh()

    def look(self) -> list[Check]:
        from ..cam import drawcheck
        from ..core.document import contour_to_dict
        project = self.ctrl.project
        tool = drawcheck.tool_for(project, self.ctrl.tools.tools)
        now = (tool.diameter if tool is not None else 0.0,
               [(la.id, la.name, la.visible, la.locked) for la in project.layers],
               [(s.id, v.id, v.layer_id, [contour_to_dict(c) for c in v.contours])
                for s in project.sheets for v in s.vectors if v.id in self.ids])
        if self._seen and self._seen[0] == now:          # (a toolpath, a name ... changed: the drawing is as it was)
            return self._seen[1]
        start, out = time.monotonic(), []
        for s in project.sheets:                         # (parts may have been moved to another sheet since)
            here = {v.id for v in s.vectors} & self.ids
            if here:
                out += drawcheck.run(project, s, here, tool)
        self._timer.setInterval(300 + min(5000, int(5000 * max(0.0, time.monotonic() - start - 0.1))))     # (a slow one: not at every step)
        self._seen = (now, out)
        return out

    def _suggest(self) -> list:
        from ..cam import jobhistory
        if self.made or not self.past:
            return []
        out = jobhistory.suggest(self.ctrl.project, self.ids, self.past, self.ctrl.tools.tools)
        if self.suggested and not out and self.ctrl.project.toolpaths:
            self.made = True                             # (they were made by hand)
        return out

    def _say(self, s) -> Check:
        u, t = self.ctrl.units, s.tdef
        depth = s.thickness + float(t.params.get("overcut") or 0) if t.params.get("through") else float(t.params.get("cut_depth") or 0)
        off = float(t.params.get("allowance") or 0) if s.role in ("cut", "step") else 0.0
        n, tool = len(t.selection.vector_ids), u.fmt(t.tool.diameter)
        text = {"drill": f"Drill {n} hole(s)", "fold": f"Groove {n} straight line(s)", "step": f"First a step round {n} part(s)",
                "cut": f"Cut out {n} part(s)"}[s.role] + \
            (f" with an allowance of {u.fmt(off)}" if off else "") + f": tool {tool}, depth {u.fmt(depth)}, {u.fmt_feed(t.tool.feed_rate)}"
        text += f" (as in {s.uses} of {s.of} jobs)"
        first = self.ctrl.project.find_vector(t.selection.vector_ids[0])
        return Check(s.role, "ok", text, first[0].id if first else "", vectors=list(t.selection.vector_ids))

    def _ticked(self, role: str) -> bool:
        return self.ticks.get(role, role != "step")      # (some parts have a step, some do not: only when it is asked for)

    def _tick(self, role: str, on: bool) -> None:
        self.ticks[role] = on
        self.apply_button.setEnabled(any(self._ticked(s.role) for s in self.suggested))

    def make_toolpaths(self) -> None:
        self._timer.stop()
        new = [s for s in self._suggest() if self._ticked(s.role)]     # (as the drawing is now)
        self.made = True
        if new:
            self._making = True                          # (the calculation lets the window live on: it is not to go meanwhile)
            try:
                self.ctrl.add_toolpaths([s.tdef for s in new], "Toolpaths as in the last jobs")
            finally:
                self._making = False
        self.refresh()

    def refresh(self, checks: list[Check] | None = None) -> None:
        if self._making:
            return
        checks = self.look() if checks is None else checks
        self.suggested = self._suggest()
        self.wanted = bool(checks or self.suggested)
        if not self.wanted:
            if self.made or not (self.past or self.reading):
                self.close()
            else:                                        # (a plate of another thickness may be chosen yet)
                self.hide()
            return
        self.list.show_checks(checks, self._fixes, lambda c: bool(c.vectors))
        self.offer.show_checks([self._say(s) for s in self.suggested], has_place=lambda c: True,
                               tick=lambda c: self._ticked(c.kind))
        for r in self.offer.rows:
            r.tick.toggled.connect(lambda on, k=r.check.kind: self._tick(k, on))
        self.apply_button.setEnabled(any(self._ticked(s.role) for s in self.suggested))
        if self.suggested:
            self.offer.head.setText(f"As in your last jobs ({self.ctrl.units.fmt(self.suggested[0].thickness)} thick):")
        self.apply_button.setVisible(bool(self.suggested))
        self._as_high_as_needed()
        if self.isHidden() and self.parent().ctrl is self.ctrl:
            self.show()
            self._as_high_as_needed()
            self.place(self.parent().canvas)

    def _as_high_as_needed(self) -> None:
        """The rows know their height only at the width they have: that first, then the window around them."""
        self.resize(max(self.width(), self.minimumWidth()), self.height())
        for _ in range(3):                               # (the lists have their width only once the window is laid out)
            self.layout().activate()
            self.list._fit()
            self.offer._fit()
            for w in (self.list, self.offer):
                w.layout().activate()
                w.updateGeometry()
            self.layout().activate()
            self.resize(self.width(), self.layout().minimumSize().height())

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._as_high_as_needed()

    def _fixes(self, c: Check) -> list[Fix]:
        if c.kind == "copies":
            return [("Delete the copies", lambda: self._delete_copies(c))]
        if c.kind == "gaps":
            return [("Join their ends", lambda: self._close_gaps(c))]
        return []

    def _delete_copies(self, c: Check) -> None:
        from ..cam import drawcheck
        self._timer.stop()
        sheet = self.ctrl.project.sheet(c.sheet_id)
        if sheet is not None:
            now = set(drawcheck.copies([o for o in sheet.vectors if o.id in self.ids])) & set(c.vectors)
            if now:
                with self.ctrl.edit("Delete duplicates"):
                    self.ctrl.project.remove_vectors(list(now))
        self.refresh()

    def _close_gaps(self, c: Check) -> None:
        from ..cam import drawcheck
        from ..core import vectorops
        self._timer.stop()
        sheet, ids = self.ctrl.project.sheet(c.sheet_id), set(c.vectors)
        found = drawcheck.gaps([o for o in sheet.vectors if o.id in ids]) if sheet is not None else []
        if found:
            with self.ctrl.edit("Close vectors"):
                for o, i, _ in found:
                    o.replace_contour(i, [vectorops.close(o.contours[i], drawcheck.GAP)])
        self.refresh()

    def _show_place(self, c: Check) -> None:
        from ..cam import precheck
        from ..core.geom import BBox
        at, canvas = precheck.place_of(self.ctrl.project, c), getattr(self.parent(), "canvas", None)
        if at is None or canvas is None or canvas.ctrl is not self.ctrl:
            return
        sheet, ids, (x0, y0, x1, y1) = at
        self.ctrl.set_sheet(sheet.id)
        self.ctrl.select(ids)
        more = max(20.0, 0.1 * max(x1 - x0, y1 - y0))
        canvas.zoom_beside(BBox(x0 - more, y0 - more, x1 + more, y1 + more),
                           self.frameGeometry().translated(-canvas.mapToGlobal(QPoint(0, 0))))

    def place(self, canvas) -> None:
        """In the lower right corner of the drawing."""
        at = canvas.mapToGlobal(QPoint(canvas.width(), canvas.height()))
        self.move(at.x() - self.width() - 12, at.y() - self.height() - 44)


class ToolNumbersDialog(QDialog):
    """A number for each tool of the files, for a machine that changes its tools by itself: the place the tool is in there."""

    def __init__(self, tools: list, taken: set[int], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Tool numbers")
        lay = QVBoxLayout(self)
        note = QLabel("The number of each tool is its place in the machine's tool changer. The machine changes the tool where the "
                      "number changes.")
        note.setWordWrap(True)
        lay.addWidget(note)
        form = QFormLayout()
        self.spins: list[QSpinBox] = []
        for t, n in zip(tools, own_numbers(tools, taken)):
            s = QSpinBox()
            s.setRange(1, 9999)
            s.setPrefix("T")
            s.setValue(n)
            self.spins.append(s)
            form.addRow(f"{t.label} ({t.diameter:g} mm)", s)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.setMinimumWidth(380)

    def numbers(self) -> list[int]:
        return [s.value() for s in self.spins]

    def accept(self) -> None:
        if len(set(self.numbers())) < len(self.spins):
            QMessageBox.warning(self, "Tool numbers", "Two tools have the same number. Give each of them a number of its own.")
            return
        super().accept()
