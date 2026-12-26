"""Widgets generated from :class:`~iyicam.core.params.Param` schemas."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import QRegularExpression, Signal
from PySide6.QtGui import QFont, QRegularExpressionValidator
from PySide6.QtWidgets import (QCheckBox, QPushButton, QFormLayout, QGroupBox, QHBoxLayout, QLineEdit, QPlainTextEdit,
                                QVBoxLayout, QWidget)
from .wheelguard import QComboBox, QDoubleSpinBox, QFontComboBox, QSpinBox

from ..core.params import Param, is_advanced, is_visible
from ..core.tooling import Tool, ToolLibrary
from .colours import ColourButton
from .settings import Units

LENGTH_KINDS = ("length",)


class OptionalNumber(QLineEdit):
    """Number entry that may be left empty (``None``)."""

    def __init__(self, value: float | None, suffix: str = "", parent=None):
        super().__init__(parent)
        self.setValidator(QRegularExpressionValidator(QRegularExpression(r"[0-9+\-*/^().,eE× ÷:x−·]*")))   # (sums are taken)
        self.setPlaceholderText("auto")
        self.suffix = suffix
        self.set_value(value)

    def set_value(self, v: float | None) -> None:
        self.setText("" if v is None else f"{v:g}")

    def value(self) -> float | None:
        from ..core import calc
        return calc.evaluate(self.text())


def _show(u, kind: str, v):
    """A value as the form shows it: lengths in the display unit, feed rates per minute or per second."""
    if kind == "feed":
        return u.feed_to_display(float(v))
    return u.to_display(float(v)) if kind == "length" else float(v)


def _keep(u, kind: str, v):
    """What the form shows, back in millimetres (and mm/min)."""
    if kind == "feed":
        return u.feed_from_display(v)
    return u.from_display(v) if kind == "length" else v


class ParamForm(QWidget):
    """Edits a dict of values described by a list of params.  Emits ``changed``."""

    changed = Signal()

    def __init__(self, params: list[Param], values: dict | None = None, units: Units | None = None,
                 tools: ToolLibrary | None = None, parent=None, collapse: bool = False):
        """``collapse``: the settings that are rarely changed (:func:`is_advanced`) are behind a "More options" button."""
        super().__init__(parent)
        self.show_advanced = not collapse
        self.params = list(params)
        self.units = units or Units()
        self.tools = tools
        self._values = dict(values or {})
        self.widgets: dict[str, QWidget] = {}
        self._rows: dict[str, tuple[QFormLayout, QWidget]] = {}
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        groups: dict[str, QFormLayout] = {}
        for p in self.params:
            g = p.group or "Settings"
            if g not in groups:
                box = QGroupBox(g)
                lay = QFormLayout(box)
                lay.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
                outer.addWidget(box)
                groups[g] = lay
            w = self._make(p, self._values.get(p.name, p.default))
            w.setToolTip(p.help)
            groups[g].addRow(p.label, w)
            self.widgets[p.name] = w
            self._rows[p.name] = (groups[g], w)
        self._groups = groups
        self._advanced = {p.name for p in self.params if is_advanced(p)} if collapse else set()
        self.more = QPushButton()
        self.more.setCheckable(True)
        self.more.setFlat(True)
        self.more.toggled.connect(self._toggle_more)
        if self._advanced:
            outer.addWidget(self.more)
        self._toggle_more(False)
        outer.addStretch(1)
        self._update_visibility()

    # -- widget factory --------------------------------------------------------------------
    def _make(self, p: Param, v: Any) -> QWidget:
        k = p.kind
        u = self.units
        if k in ("float", "length", "angle", "feed", "percent"):
            conv = k in ("length", "feed")
            suffix = {"angle": " °", "percent": " %", "feed": u.feed_suffix}.get(k, u.suffix if conv else "")
            if v is None:
                w = OptionalNumber(None, suffix.strip())
                w.textChanged.connect(self._emit)
                return w
            w = QDoubleSpinBox()
            w.setDecimals(u.feed_decimals if k == "feed" else u.decimals if conv else max(0, min(4, p.decimals)))
            lo = -1e6 if p.min is None else p.min
            hi = 1e6 if p.max is None else p.max
            if k == "feed":
                lo, hi = u.feed_to_display(lo), u.feed_to_display(hi)
            elif conv:
                lo, hi = lo / u.factor, hi / u.factor
            w.setRange(lo, hi)
            w.setSuffix(suffix)
            w.setSingleStep(p.step or (1.0 if k != "length" else u.step))
            w.setValue(_show(u, k, v))
            w.setKeyboardTracking(False)
            w.valueChanged.connect(self._emit)
            return w
        if k == "int":
            w = QSpinBox()
            w.setRange(int(p.min if p.min is not None else -10 ** 9), int(p.max if p.max is not None else 10 ** 9))
            w.setValue(int(v or 0))
            w.valueChanged.connect(self._emit)
            return w
        if k == "bool":
            w = QCheckBox()
            w.setChecked(bool(v))
            w.toggled.connect(self._emit)
            return w
        if k == "choice":
            w = QComboBox()
            for val, label in p.choices:
                w.addItem(label, val)
            i = w.findData(v)
            w.setCurrentIndex(max(0, i))
            w.currentIndexChanged.connect(self._emit)
            return w
        if k == "text":
            w = QPlainTextEdit(str(v or ""))
            w.setMaximumHeight(90)
            w.textChanged.connect(self._emit)
            return w
        if k == "font":
            w = QFontComboBox()
            if v:
                w.setCurrentFont(QFont(str(v)))
            w.currentFontChanged.connect(self._emit)
            return w
        if k == "colour":
            w = ColourButton(str(v or "#000000"))
            w.changed.connect(self._emit)
            return w
        if k == "tool":
            w = QComboBox()
            w.addItem("(none)", None)
            for t in (self.tools.tools if self.tools else []):
                w.addItem(t.describe(), t.id)
            if isinstance(v, Tool):
                i = w.findData(v.id)
                if i < 0:
                    w.addItem(v.describe() + " (project)", v.id)
                    self._project_tool = v
                    i = w.count() - 1
                w.setCurrentIndex(i)
            w.currentIndexChanged.connect(self._emit)
            return w
        if k == "point":
            box = QWidget()
            lay = QHBoxLayout(box)
            lay.setContentsMargins(0, 0, 0, 0)
            xs, ys = QDoubleSpinBox(), QDoubleSpinBox()
            for s, val in zip((xs, ys), v or (0.0, 0.0)):
                s.setRange(-1e6, 1e6)
                s.setDecimals(u.decimals)
                s.setValue(u.to_display(val))
                s.valueChanged.connect(self._emit)
                lay.addWidget(s)
            box._spins = (xs, ys)
            return box
        w = QLineEdit(str(v or ""))
        w.textChanged.connect(self._emit)
        return w

    # -- values ---------------------------------------------------------------------------------
    def _read(self, p: Param) -> Any:
        w = self.widgets[p.name]
        u = self.units
        if isinstance(w, OptionalNumber):
            v = w.value()
            return None if v is None else _keep(u, p.kind, v)
        if isinstance(w, QDoubleSpinBox):
            return _keep(u, p.kind, w.value())
        if isinstance(w, ColourButton):
            return w.colour()
        if isinstance(w, QSpinBox):
            return w.value()
        if isinstance(w, QCheckBox):
            return w.isChecked()
        if isinstance(w, QFontComboBox):
            return w.currentFont().family()
        if isinstance(w, QComboBox):
            if p.kind == "tool":
                tid = w.currentData()
                if tid is None:
                    return None
                t = self.tools.get(tid) if self.tools else None
                if t is None:
                    t = getattr(self, "_project_tool", None)
                return t.copy() if t is not None else None
            return w.currentData()
        if isinstance(w, QPlainTextEdit):
            return w.toPlainText()
        if hasattr(w, "_spins"):
            return tuple(u.from_display(s.value()) for s in w._spins)
        return w.text()

    def set_values(self, values: dict) -> None:
        """Show these values (a preset put on the form); names that are not in the form are kept for ``values()``."""
        u = self.units
        for name, v in values.items():
            w = self.widgets.get(name)
            p = next((q for q in self.params if q.name == name), None)
            if w is None or p is None:
                self._values[name] = v
                continue
            w.blockSignals(True)
            try:
                if isinstance(w, OptionalNumber):
                    w.set_value(None if v is None else _show(u, p.kind, v))
                elif isinstance(w, QDoubleSpinBox) and v is not None:
                    w.setValue(_show(u, p.kind, float(v)))
                elif isinstance(w, ColourButton):
                    w.set_colour(str(v or "#000000"))
                elif isinstance(w, QSpinBox) and v is not None:
                    w.setValue(int(v))
                elif isinstance(w, QCheckBox):
                    w.setChecked(bool(v))
                elif isinstance(w, QFontComboBox):
                    w.setCurrentFont(QFont(str(v)))
                elif isinstance(w, QComboBox):
                    if p.kind == "tool":
                        tid = getattr(v, "id", None)
                        i = w.findData(tid)
                        if i < 0 and v is not None:
                            w.addItem(v.describe() + " (preset)", v.id)
                            self._project_tool = v
                            i = w.count() - 1
                        w.setCurrentIndex(max(0, i))
                    else:
                        w.setCurrentIndex(max(0, w.findData(v)))
                elif isinstance(w, QPlainTextEdit):
                    w.setPlainText(str(v or ""))
                elif hasattr(w, "_spins") and v is not None:
                    for sp, val in zip(w._spins, v):
                        sp.setValue(u.to_display(val))
                elif isinstance(w, QLineEdit):
                    w.setText(str(v or ""))
            finally:
                w.blockSignals(False)
        self._emit()

    def values(self) -> dict:
        out = dict(self._values)
        for p in self.params:
            out[p.name] = self._read(p)
        return out

    def _emit(self, *args) -> None:
        self._update_visibility()
        self.changed.emit()

    def _toggle_more(self, on: bool) -> None:
        self.show_advanced = on or not self._advanced
        self.more.setText("▾ Fewer options" if on else f"▸ More options ({len(self._advanced)})")
        if getattr(self, "_rows", None) and getattr(self, "_groups", None):
            self._update_visibility()

    def _shown(self, p: Param, vals: dict) -> bool:
        return is_visible(p, vals) and (self.show_advanced or p.name not in self._advanced)

    def _update_visibility(self) -> None:
        vals = self.values()
        for p in self.params:
            lay, w = self._rows[p.name]
            lay.setRowVisible(w, self._shown(p, vals))
        for name, lay in self._groups.items():
            box = lay.parentWidget()
            box.setVisible(any(self._shown(p, vals) for p in self.params if (p.group or "Settings") == name))
