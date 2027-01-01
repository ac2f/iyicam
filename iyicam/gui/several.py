"""What is done to several rows of a list at once: their order, and the windows that set the same thing on all of them."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QLabel, QListWidget, QListWidgetItem, QMessageBox,
                               QVBoxLayout)

from ..core.params import Param
from ..i18n import tr
from .forms import ParamForm

MEMORY = "empty_layers"          # (the settings: whether an emptied layer is asked about)


def shifted(order: list, chosen: set, by: int) -> list | None:
    """``order`` with the ``chosen`` ones moved ``by`` places up (-) or down (+), side by side as they are; None when the first
    (last) of them cannot go that far."""
    out, step = list(order), -1 if by < 0 else 1
    for _ in range(abs(by)):
        at = [i for i, x in enumerate(out) if x in chosen]
        if not at or at[0] + step < 0 or at[-1] + step >= len(out):
            return None
        for i in at if step < 0 else reversed(at):
            out[i], out[i + step] = out[i + step], out[i]
    return out


def dropped(rest_of: list[str], group: dict[str, str], ids: list[str], heads: set[str], target: tuple[str, str], how: str,
            new_name) -> tuple[list[str], dict[str, str]]:
    """Rows dragged in a list with groups: the new ``(order, groups)``. ``rest_of``: every id in its order; ``group``: id ->
    group; ``ids``: the rows dragged, ``heads``: the groups whose heading is among them; dropped ``how`` ("on", "above",
    "below", "end") the row ``target`` = (id, group heading). ``new_name()``: a name for a group of two rows of none."""
    group, was = dict(group), dict(group)
    sid, head = target
    rest = [i for i in rest_of if i not in set(ids)]
    into = ""
    if how == "end" or not (sid or head):
        at = len(rest)
    elif head:
        members = [k for k, i in enumerate(rest) if group[i] == head]
        if how == "above":
            at = members[0] if members else len(rest)
        else:
            at = members[-1] + 1 if members else len(rest)
            into = head if how == "on" else ""
    else:
        k = rest.index(sid)
        at = k if how == "above" else k + 1
        into = group[sid]
        if how == "on" and not into:                       # (a row dropped on a row of no group: a new group of the two)
            into = group[sid] = new_name()
    for i in ids:                                          # (a heading dragged: its rows stay in their group)
        group[i] = was[i] if was[i] and was[i] in heads else into
    return rest[:at] + list(ids) + rest[at:], group


def _buttons(dlg, ok: str) -> QDialogButtonBox:
    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    bb.button(QDialogButtonBox.Ok).setText(tr(ok))
    bb.accepted.connect(dlg.accept)
    bb.rejected.connect(dlg.reject)
    return bb


# -- layers with nothing on them ---------------------------------------------------------------------------------------

def empty_layers(project) -> list:
    """The layers that hold no vector on any sheet."""
    used = {v.layer_id for _, v in project.iter_vectors()}
    return [l for l in project.layers if l.id not in used]


class EmptyLayersDialog(QDialog):
    """Layers with nothing on them: which of them are deleted."""

    def __init__(self, ctrl, layers: list, parent=None, asked: bool = True):
        super().__init__(parent)
        self.ctrl = ctrl
        self.setWindowTitle("Empty layers")
        lay = QVBoxLayout(self)
        label = QLabel("Nothing is left on these layers. Delete the ticked ones?")
        label.setWordWrap(True)
        lay.addWidget(label)
        self.list = QListWidget()
        from ..post.naming import toolpath_name
        for l in layers:
            on = [toolpath_name(ctrl.project, t, ctrl.sheet) for t in ctrl.project.toolpaths if t.selection.mode == "layers" and l.id in t.selection.layer_ids]
            it = QListWidgetItem(l.name + (f"  ▣ {l.sheet_group}" if l.sheet_group else "") + (f"   ({tr('toolpath')}: {', '.join(on[:3])}{' ...' if len(on) > 3 else ''})" if on else ""))
            it.setData(Qt.UserRole, l.id)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Unchecked if on else Qt.Checked)    # (one a toolpath cuts may be filled again)
            self.list.addItem(it)
        self.list.setMinimumWidth(360)
        lay.addWidget(self.list)
        self.ask = QCheckBox("Ask when a layer gets empty")
        self.ask.setChecked(not ctrl.settings.recall(MEMORY).get("off"))
        self.ask.setVisible(asked)
        lay.addWidget(self.ask)
        lay.addWidget(_buttons(self, "Delete the layers"))
        self.finished.connect(lambda _r: self._keep())

    def _keep(self) -> None:
        off = not self.ask.isChecked()
        if off != bool(self.ctrl.settings.recall(MEMORY).get("off")):
            self.ctrl.settings.remember(MEMORY, {"off": off})

    def chosen(self) -> list[str]:
        return [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.Checked]


def offer_empty_layers(ctrl, parent, before: set[str] | None = None) -> int:
    """Something was deleted: the layers that held vectors (``before``: their ids) and hold none now are offered to be deleted.
    Without ``before`` every empty layer is (asked for in the menu). How many layers went."""
    if before is not None and ctrl.settings.recall(MEMORY).get("off"):
        return 0
    layers = [l for l in empty_layers(ctrl.project) if before is None or l.id in before]
    if not layers or (before is not None and len(ctrl.project.layers) < 2):
        if before is None:
            QMessageBox.information(parent, "Empty layers", "There is no empty layer.")
        return 0
    dlg = EmptyLayersDialog(ctrl, layers, parent, asked=before is not None)
    if not dlg.exec():
        return 0
    return ctrl.remove_layers(dlg.chosen())


# -- the same values on several sheets / toolpaths ---------------------------------------------------------------------

class SeveralSheetsDialog(QDialog):
    """The size, the thickness and the group of several sheets at once: only what is ticked is changed."""

    def __init__(self, ctrl, sheets: list, parent=None):
        super().__init__(parent)
        self.ctrl, self.sheets = ctrl, sheets
        self.setWindowTitle("Selected sheets")
        s = sheets[0]
        lay = QVBoxLayout(self)
        label = QLabel(f"{len(sheets)} sheets are selected. What is ticked is set on all of them.")
        label.setWordWrap(True)
        lay.addWidget(label)
        self.form = ParamForm([
            Param("set_size", "Change the size", "bool", False),
            Param("width", "Width (X)", "length", s.width, min=1.0, visible={"set_size": True}),
            Param("height", "Height (Y)", "length", s.height, min=1.0, visible={"set_size": True},
                  help="A sheet with a shape of its own keeps its size"),
            Param("set_thickness", "Change the thickness", "bool", False),
            Param("thickness", "Thickness", "length", ctrl.project.sheet_thickness(s), min=0.01, visible={"set_thickness": True}),
            Param("set_group", "Change the group", "bool", False),
            Param("group", "In group", "str", s.group, visible={"set_group": True}, help="Empty: in no group")], None, ctrl.units)
        lay.addWidget(self.form)
        lay.addWidget(_buttons(self, "OK"))

    def accept(self) -> None:
        from ..cam.job import set_thickness
        v, c = self.form.values(), self.ctrl
        if v["set_size"] or v["set_thickness"]:
            with c.edit("Properties of several sheets"):
                for s in self.sheets:
                    if v["set_size"] and not s.outline:
                        s.width, s.height = v["width"], v["height"]
                    if v["set_thickness"]:
                        set_thickness(c.project, s, v["thickness"], "this")
            if c.project.toolpaths:
                c.refresh_stale()
            c.sheet_changed.emit()
        if v["set_group"]:
            c.set_sheet_group([s.id for s in self.sheets], v["group"] or "")
        super().accept()


class SeveralToolpathsDialog(QDialog):
    """Feeds, spindle speed and safe Z of several toolpaths at once: only what is ticked is changed."""
    FIELDS = ("feed_rate", "plunge_rate", "spindle_speed", "safe_z")

    def __init__(self, ctrl, toolpaths: list, parent=None):
        super().__init__(parent)
        self.ctrl, self.ids = ctrl, [t.id for t in toolpaths]
        self.setWindowTitle("Selected toolpaths")
        t, m = toolpaths[0], ctrl.project.material
        lay = QVBoxLayout(self)
        label = QLabel(f"{len(toolpaths)} toolpaths are selected. What is ticked is set on all of them; the calculated moves take "
                       "it at once.")
        label.setWordWrap(True)
        lay.addWidget(label)
        self.form = ParamForm([
            Param("set_feed_rate", "Change the feed rate", "bool", False),
            Param("feed_rate", "Feed rate", "feed", t.tool.feed_rate, min=0.1, visible={"set_feed_rate": True}),
            Param("set_plunge_rate", "Change the plunge rate", "bool", False),
            Param("plunge_rate", "Plunge rate", "feed", t.tool.plunge_rate, min=0.1, visible={"set_plunge_rate": True}),
            Param("set_spindle_speed", "Change the spindle speed", "bool", False),
            Param("spindle_speed", "Spindle speed (rpm)", "int", int(t.tool.spindle_speed), min=0, max=200000,
                  visible={"set_spindle_speed": True}),
            Param("set_safe_z", "Change the safe Z", "bool", False),
            Param("safe_z", "Safe Z (above surface)", "length", t.safe_z if t.safe_z is not None else m.safe_z, min=0.1,
                  visible={"set_safe_z": True})], None, ctrl.units, ctrl.tools)
        lay.addWidget(self.form)
        lay.addWidget(_buttons(self, "OK"))

    def accept(self) -> None:
        v = self.form.values()
        values = {k: v[k] for k in self.FIELDS if v["set_" + k]}
        if values:
            try:
                self.ctrl.retune_toolpaths(self.ids, values)
            except ValueError as exc:
                QMessageBox.warning(self, "Values", str(exc))
                return
        super().accept()
