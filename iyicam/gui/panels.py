"""Dockable panels: layers, sheets, toolpaths and selection properties."""
from __future__ import annotations

import sys

from PySide6.QtCore import QItemSelectionModel, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QInputDialog, QColorDialog, QFormLayout, QHBoxLayout,
                                QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
                                QMessageBox, QPushButton, QSizePolicy, QStyle, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                                QWidget)
from .wheelguard import QComboBox, QDoubleSpinBox

from ..cam.moves import PathStats, format_time
from ..core.geom import BBox, Transform, total_length
from ..i18n import tr
from . import menus
from .flow import FlowLayout
from .material_info import material_summary


def swatch(color: str, size: int = 12) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(QColor(color))
    return QIcon(pm)


def small_button(text: str, tip: str, slot) -> QToolButton:
    b = QToolButton()
    b.setText(text)
    b.setToolTip(tip)
    b.setAutoRaise(True)
    b.clicked.connect(slot)
    return b


def kept_scroll(tree):
    """``restore()`` puts the tree back where it was scrolled to: a tree made again from the project (cleared and filled)
    otherwise jumps to its top, and the row one scrolled down to click is gone from under the pointer."""
    bars = (tree.verticalScrollBar(), tree.horizontalScrollBar())
    values = [b.value() for b in bars]

    def restore() -> None:
        tree.doItemsLayout()
        for b, v in zip(bars, values):
            b.setValue(min(v, b.maximum()))
    return restore


class DocPanel(QWidget):
    """A panel that shows one document: ``bind`` moves it to the document of another tab."""
    signals: tuple[str, ...] = ()       # the signals of the controller that make the panel show it again

    def _connect(self, ctrl) -> None:
        for name in self.signals:
            getattr(ctrl, name).connect(self.refresh)

    def bind(self, ctrl) -> None:
        if ctrl is not self.ctrl:
            for name in self.signals:
                try:
                    getattr(self.ctrl, name).disconnect(self.refresh)
                except (RuntimeError, TypeError):    # (a document that is gone)
                    pass
            self.ctrl = ctrl
            self._connect(ctrl)
        self.refresh()


class LayersPanel(DocPanel):
    signals = ("changed", "sheet_changed")

    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        self.tree = LayerTree(self)
        self.tree.setHeaderLabels(["Layer", "Show", "Lock"])
        self.tree.setRootIsDecorated(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tree.header().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.tree.itemChanged.connect(self._item_changed)
        self.tree.currentItemChanged.connect(self._current_changed)
        self.tree.itemDoubleClicked.connect(self._double_clicked)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        lay.addWidget(self.tree)
        row = FlowLayout()          # (goes on in a second line in a narrow panel)
        for text, tip, slot in (("+", "New layer", self.add), ("−", "Delete layer", self.delete),
                                ("▲", "Move up", lambda: self.move(-1)), ("▼", "Move down", lambda: self.move(1)),
                                ("■", "Layer colour", self.color),
                                ("↳", "Move selected vectors to this layer", self.move_selection),
                                ("⬚", "Select all vectors on this layer", self.select_layer)):
            row.addWidget(small_button(text, tip, slot))
        lay.addLayout(row)
        self._updating = False
        self._changing = False
        self._folded: set[str] = set()
        self.tree.itemExpanded.connect(lambda it: self._folded.discard(it.data(0, self.GROUP_ROLE)))
        self.tree.itemCollapsed.connect(lambda it: self._folded.add(it.data(0, self.GROUP_ROLE)))
        self._connect(ctrl)
        self.refresh()

    def refresh(self) -> None:
        if self._changing:   # called from inside the change of one of the rows: rebuild when that is over
            QTimer.singleShot(0, self.refresh)
            return
        self._updating = True
        restore = kept_scroll(self.tree)
        self.tree.clear()
        counts: dict[str, int] = {}
        for v in self.ctrl.sheet.vectors:
            counts[v.layer_id] = counts.get(v.layer_id, 0) + 1
        heads: dict[str, QTreeWidgetItem] = {}
        shown = self.ctrl.project.layers_for(self.ctrl.sheet) if self.ctrl.sheet is not None else []
        for l in shown:                                    # (a layer of another sheet or isolated group is not shown)
            it = QTreeWidgetItem([f"{l.name} ({counts.get(l.id, 0)})" + (" ▣" if l.sheet_ids is not None else ""), "", ""])
            it.setData(0, Qt.UserRole, l.id)
            it.setIcon(0, swatch(l.color))
            it.setCheckState(1, Qt.Checked if l.visible else Qt.Unchecked)
            it.setCheckState(2, Qt.Checked if l.locked else Qt.Unchecked)
            it.setFlags(it.flags() | Qt.ItemIsDragEnabled | Qt.ItemIsDropEnabled)   # (a layer dropped on a layer: a group)
            if l.id == self.ctrl.layer_id:
                f = QFont()
                f.setBold(True)
                it.setFont(0, f)
            if l.group:
                head = heads.get(l.group)
                if head is None:
                    head = QTreeWidgetItem([f"▣ {l.group}", "", ""])
                    head.setData(0, self.GROUP_ROLE, l.group)
                    head.setFlags(head.flags() | Qt.ItemIsDropEnabled | Qt.ItemIsDragEnabled | Qt.ItemIsUserCheckable)
                    f = QFont(head.font(0))
                    f.setBold(True)
                    head.setFont(0, f)
                    head.setToolTip(0, f"Group of layers {l.group}: drag a layer onto it to put it in, out to the top to "
                                       "take it out; Show and Lock here are for all of its layers")
                    self.tree.addTopLevelItem(head)
                    heads[l.group] = head
                head.addChild(it)
            else:
                self.tree.addTopLevelItem(it)
            if l.id == self.ctrl.layer_id:
                self.tree.setCurrentItem(it)
        for g, head in heads.items():
            mine = [l for l in shown if l.group == g]
            for col, attr in ((1, "visible"), (2, "locked")):
                on = [getattr(l, attr) for l in mine]
                head.setCheckState(col, Qt.Checked if all(on) else Qt.Unchecked if not any(on) else Qt.PartiallyChecked)
            head.setExpanded(g not in self._folded)
        restore()
        self._updating = False

    GROUP_ROLE = Qt.UserRole + 1

    def _lid(self, it=None) -> str | None:
        it = it or self.tree.currentItem()
        return it.data(0, Qt.UserRole) if it else None

    def _group_of(self, name: str) -> list:
        return [l for l in self.ctrl.project.layers_for(self.ctrl.sheet) if l.group == name]

    def _item_changed(self, it, col) -> None:
        if self._updating:
            return
        g = it.data(0, self.GROUP_ROLE)
        if g and col in (1, 2):                            # (Show / Lock of a group: all of its layers)
            on = it.checkState(col) != Qt.Unchecked
            self._changing = True
            try:
                with self.ctrl.edit("Layer state", geometry=False):
                    for l in self._group_of(g):
                        setattr(l, "visible" if col == 1 else "locked", on)
            finally:
                self._changing = False
            QTimer.singleShot(0, self.refresh)
            return
        layer = self.ctrl.project.layer(self._lid(it))
        if layer is None:
            return
        self._changing = True   # rebuilding the tree now would delete the row that is being changed
        try:
            with self.ctrl.edit("Layer state", geometry=False):
                layer.visible = it.checkState(1) == Qt.Checked
                layer.locked = it.checkState(2) == Qt.Checked
            if not layer.visible or layer.locked:
                self.ctrl.select([o.id for o in self.ctrl.selected_objects() if o.layer_id != layer.id])
        finally:
            self._changing = False
        QTimer.singleShot(0, self.refresh)

    def _current_changed(self, cur, prev) -> None:
        """A layer clicked: it is the current layer (its name bold). The rows stay as they are: making the tree again in
        the middle of the click took the row from under the pointer and threw the list back to its top."""
        if not self._updating and cur is not None and self._lid(cur):
            self.ctrl.layer_id = self._lid(cur)
            for it in self.tree.findItems("", Qt.MatchContains | Qt.MatchRecursive):
                if it.data(0, Qt.UserRole):
                    f = QFont(it.font(0))
                    f.setBold(it is cur)
                    it.setFont(0, f)

    def _double_clicked(self, it, col) -> None:
        if col == 0:
            g = it.data(0, self.GROUP_ROLE)
            self.rename_group(g) if g else self.rename()

    def _dropped(self) -> None:
        """A drag moved layers: the project takes the order and the groups of the tree (a layer dropped onto a layer makes
        a new group of the two)."""
        order, groups, made = [], {}, []

        def under(item, g):
            lid = item.data(0, Qt.UserRole)
            if lid:
                order.append(lid)
                groups[lid] = g
            for k in range(item.childCount()):
                under(item.child(k), g)

        taken = {l.group for l in self.ctrl.project.layers if l.group}
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            g = top.data(0, self.GROUP_ROLE)
            if g:
                for k in range(top.childCount()):
                    under(top.child(k), g)
            elif top.childCount():
                n = 1
                while f"Group {n}" in taken or f"Group {n}" in made:
                    n += 1
                made.append(f"Group {n}")
                under(top, f"Group {n}")
            else:
                under(top, "")
        p = self.ctrl.project
        by_id = {l.id: l for l in p.layers}
        shown = [by_id[i] for i in order if i in by_id]
        slots = [k for k, l in enumerate(p.layers) if l.id in set(order)]   # (the places of the layers shown, in turn)
        new = list(p.layers)
        for k, l in zip(slots, shown):
            new[k] = l
        if [l.id for l in new] == [l.id for l in p.layers] and all(by_id[i].group == g for i, g in groups.items()):
            self.refresh()
            return
        with self.ctrl.edit("Arrange layers", geometry=False):
            p.layers = new
            for i, g in groups.items():
                by_id[i].group = g
        QTimer.singleShot(0, self.refresh)

    def rename_group(self, old: str) -> None:
        name, ok = QInputDialog.getText(self, "Group of layers", "New name:", text=old)
        if ok and name.strip() and name.strip() != old:
            with self.ctrl.edit("Rename group of layers", geometry=False):
                for l in self.ctrl.project.layers:
                    if l.group == old:
                        l.group = name.strip()

    def ungroup(self, name: str) -> None:
        with self.ctrl.edit("Ungroup layers", geometry=False):
            for l in self.ctrl.project.layers:
                if l.group == name:
                    l.group = ""

    def group_selected(self) -> None:
        lid = self._lid()
        if not lid:
            return
        name, ok = QInputDialog.getText(self, "Group of layers", "Name of the group:")
        if ok and name.strip():
            with self.ctrl.edit("Group layers", geometry=False):
                self.ctrl.project.layer(lid).group = name.strip()

    def _menu(self, pos) -> None:
        m = QMenu(self)
        it = self.tree.itemAt(pos)
        g = it.data(0, self.GROUP_ROLE) if it is not None else None
        if g:
            m.addAction(f"Rename the group {g}...", lambda n=g: self.rename_group(n))
            m.addAction("Ungroup (the layers stay)", lambda n=g: self.ungroup(n))
            menus.show_menu(m, self.tree.viewport().mapToGlobal(pos))
            return
        m.addAction("Rename...", self.rename)
        m.addAction("Colour...", self.color)
        m.addAction("Put in a new group...", self.group_selected)
        if self.ctrl.project.layer(self._lid() or "") is not None and self.ctrl.project.layer(self._lid()).group:
            m.addAction("Take out of its group", lambda: self._set_group(""))
        m.addAction("Select vectors", self.select_layer)
        m.addAction("Move selection here", self.move_selection)
        m.addSeparator()
        m.addAction("Delete", self.delete)
        menus.show_menu(m, self.tree.mapToGlobal(pos))

    def _set_group(self, name: str) -> None:
        layer = self.ctrl.project.layer(self._lid() or "")
        if layer is not None:
            with self.ctrl.edit("Group layers", geometry=False):
                layer.group = name

    def add(self) -> None:
        name, ok = QInputDialog.getText(self, "New layer", "Name:", text=f"Layer {len(self.ctrl.project.layers) + 1}")
        if ok and name:
            from ..core.scope import new_item_scope
            with self.ctrl.edit("Add layer", geometry=False):
                l = self.ctrl.project.add_layer(name)
                l.sheet_group = new_item_scope(self.ctrl.sheet)     # (on an isolated group: the group's layer)
            self.ctrl.set_layer(l.id)

    def scope(self) -> None:
        """Which sheets the layer is on: every sheet, some sheets, or the sheets of a group."""
        layer = self.ctrl.project.layer(self._lid())
        if layer is None:
            return
        from .dialogs import LayerScopeDialog
        dlg = LayerScopeDialog(self.ctrl, layer, self)
        if dlg.exec():
            ids, group = dlg.chosen()
            with self.ctrl.edit("Layer sheets", geometry=False):
                layer.sheet_ids, layer.sheet_group = ids, group

    def rename(self) -> None:
        layer = self.ctrl.project.layer(self._lid())
        if layer is None:
            return
        name, ok = QInputDialog.getText(self, "Rename layer", "Name:", text=layer.name)
        if ok and name:
            with self.ctrl.edit("Rename layer", geometry=False):
                layer.name = name

    def delete(self) -> None:
        lid = self._lid()
        p = self.ctrl.project
        layer = p.layer(lid)
        if layer is None:
            return
        n = sum(1 for _, v in p.iter_vectors() if v.layer_id == lid)
        move_to = None
        if n:
            others = [l for l in p.layers if l.id != lid]
            choice = QMessageBox.question(
                self, "Delete layer", f"Layer '{layer.name}' contains {n} vector(s).\n"
                f"Move them to '{others[0].name if others else 'Default'}' instead of deleting them?",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
            if choice == QMessageBox.Cancel:
                return
            if choice == QMessageBox.Yes and others:
                move_to = others[0].id
        with self.ctrl.edit("Delete layer"):
            p.remove_layer(lid, move_to)
        self.ctrl.layer_id = p.layers[0].id

    def move(self, d: int) -> None:
        ls = self.ctrl.project.layers
        lid = self._lid()
        i = next((k for k, l in enumerate(ls) if l.id == lid), None)
        if i is None or not 0 <= i + d < len(ls):
            return
        with self.ctrl.edit("Reorder layers", geometry=False):
            ls[i], ls[i + d] = ls[i + d], ls[i]

    def color(self) -> None:
        layer = self.ctrl.project.layer(self._lid())
        if layer is None:
            return
        c = QColorDialog.getColor(QColor(layer.color), self, "Layer colour")
        if c.isValid():
            with self.ctrl.edit("Layer colour", geometry=False):
                layer.color = c.name()

    def move_selection(self) -> None:
        lid = self._lid()
        objs = self.ctrl.selected_objects()
        if lid and objs:
            with self.ctrl.edit("Move to layer"):
                for o in objs:
                    o.layer_id = lid

    def select_layer(self) -> None:
        lid = self._lid()
        self.ctrl.select([o.id for o in self.ctrl.sheet.vectors if o.layer_id == lid])


class LayerTree(QTreeWidget):
    """The layers, those of a group under it; dragging a layer onto a group puts it in, onto a layer makes a group."""

    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)

    def dropEvent(self, ev) -> None:
        super().dropEvent(ev)
        QTimer.singleShot(0, self.panel._dropped)


class SheetTree(QTreeWidget):
    """The sheets, those of a group stacked under it; dragging a sheet onto a group puts it in, out to the top takes it out."""

    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.setHeaderHidden(True)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)

    def dropEvent(self, ev) -> None:
        """The tree does not move its rows itself: what was dragged and where it was dropped are read, the drop is refused
        to Qt, and the project takes the new order (the tree is then made again from it). Qt moving the rows of a group
        heading together with rows under it (both selected, as after a nesting) took a row out twice and the program
        crashed at once, with the unsaved work."""
        try:
            pos = ev.position().toPoint()
            target = self.itemAt(pos)
            where = self.dropIndicatorPosition()
            moved = self.panel.dragged()
            if target is None:
                tgt = ("", "")
            else:
                tgt = (target.data(0, self.panel.ID_ROLE) or "", target.data(0, self.panel.GROUP_ROLE) or "")
            how = {QAbstractItemView.OnItem: "on", QAbstractItemView.AboveItem: "above",
                   QAbstractItemView.BelowItem: "below"}.get(where, "end")
            if target is None:
                how = "end"
        except Exception:  # noqa: BLE001
            moved, tgt, how = None, ("", ""), "end"
            sys.excepthook(*sys.exc_info())
        ev.setDropAction(Qt.IgnoreAction)
        ev.accept()
        self.stopAutoScroll()
        self.setState(QAbstractItemView.NoState)
        self.viewport().update()
        if moved:                                         # (after the drag is over: the rows are made again then)
            QTimer.singleShot(0, lambda: self.panel.drop_sheets(moved, tgt, how))


class SheetsPanel(DocPanel):
    """The sheets of the project; a group of sheets is a heading with its sheets stacked under it (folded and unfolded),
    dragged into and out of."""
    signals = ("changed", "sheet_changed")
    ID_ROLE = Qt.UserRole
    GROUP_ROLE = Qt.UserRole + 1

    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        self.tree = SheetTree(self)
        self.tree.currentItemChanged.connect(self._current_changed)
        self.tree.itemDoubleClicked.connect(self._double_clicked)
        self.tree.itemExpanded.connect(lambda it: self._folded.discard(it.data(0, self.GROUP_ROLE)))
        self.tree.itemCollapsed.connect(lambda it: self._folded.add(it.data(0, self.GROUP_ROLE)))
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        lay.addWidget(self.tree)
        row = FlowLayout()          # (goes on in a second line in a narrow panel)
        for text, tip, slot in (("+", "Add sheet", self.add), ("⧉", "Duplicate sheet", self.duplicate),
                                ("−", "Delete sheet", self.delete), ("▲", "Move the sheet up", lambda: self.move(-1)),
                                ("▼", "Move the sheet down", lambda: self.move(1)), ("⚙", "Sheet properties", self.properties),
                                ("▣", "New group of the selected sheets (they are stacked under it; drag sheets in and out, "
                                      "or drop a sheet on another)", self.new_group),
                                ("🔒", "Isolate the selected sheets / their group, or end the isolation: an isolated group has "
                                      "its own layers, toolpaths, nesting and G-code, and nothing of the rest is on it",
                                 self.toggle_isolation)):
            row.addWidget(small_button(text, tip, slot))
        lay.addLayout(row)
        self._updating = False
        self._folded: set[str] = set()
        self._connect(ctrl)
        self.refresh()

    # -- the tree -------------------------------------------------------------------------------------------------------
    def refresh(self) -> None:
        self._updating = True
        restore = kept_scroll(self.tree)
        self.tree.clear()
        u = self.ctrl.units
        heads: dict[str, QTreeWidgetItem] = {}
        current = None
        for s in self.ctrl.project.sheets:
            t = self.ctrl.project.sheet_thickness(s)
            shape = "  (shape)" if s.outline else ""
            it = QTreeWidgetItem([f"{s.name}  —  {u.fmt(s.width)} x {u.fmt(s.height)} x {u.fmt(t)}{shape}  [{len(s.vectors)}]"])
            it.setData(0, self.ID_ROLE, s.id)
            it.setFlags(it.flags() | Qt.ItemIsDragEnabled | Qt.ItemIsDropEnabled)   # (a sheet dropped on a sheet: a group of them)
            if s.group:
                head = heads.get(s.group)
                if head is None:                         # (the group stands where its first sheet comes)
                    head = QTreeWidgetItem([s.group])
                    head.setData(0, self.GROUP_ROLE, s.group)
                    head.setFlags(head.flags() | Qt.ItemIsDropEnabled | Qt.ItemIsDragEnabled)
                    f = QFont(head.font(0))
                    f.setBold(True)
                    head.setFont(0, f)
                    self.tree.addTopLevelItem(head)
                    heads[s.group] = head
                head.addChild(it)
            else:
                self.tree.addTopLevelItem(it)
            if s.id == self.ctrl.sheet_id:
                current = it
        from ..core.scope import is_isolated
        for g, head in heads.items():
            sheets = self.ctrl.sheets_in(g)
            n = sum(len(s.vectors) for s in sheets)
            iso = is_isolated(self.ctrl.project, g)
            head.setText(0, f"{'🔒' if iso else '▣'} {g}  ({len(sheets)} sheet{'s' if len(sheets) != 1 else ''}, {n} vectors)"
                         + ("  — isolated" if iso else ""))
            head.setToolTip(0, f"Group {g}: its sheets are stacked under it. Drag a sheet onto it to put it in, out to the "
                               "top to take it out; right click for the group."
                            + (" It is isolated: its layers, toolpaths, nesting and G-code are its own, and nothing of the "
                               "rest of the project is on it." if iso else ""))
            head.setExpanded(g not in self._folded or (current is not None and current.parent() is head))
        if current is not None:
            self.tree.setCurrentItem(current)
        restore()
        if current is not None:
            self.tree.scrollToItem(current)               # (the sheet chosen elsewhere is shown, scrolled to if not)
        self._updating = False

    def sheet_items(self) -> list[QTreeWidgetItem]:
        """Every row of a sheet, in the order of the tree."""
        out = []
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            if top.data(0, self.GROUP_ROLE):
                out += [top.child(k) for k in range(top.childCount())]
            else:
                out.append(top)
        return out

    def _current_changed(self, cur, prev) -> None:
        if self._updating or cur is None:
            return
        sid = cur.data(0, self.ID_ROLE)
        if sid:
            self.ctrl.set_sheet(sid)

    def _double_clicked(self, it, col) -> None:
        if it.data(0, self.ID_ROLE):
            self.properties()

    def dragged(self) -> tuple[list[str], set[str]]:
        """What is dragged: ``(sheet ids in the order of the project, groups whose heading is dragged)``."""
        ids, heads = set(), set()
        for it in self.tree.selectedItems():
            g = it.data(0, self.GROUP_ROLE)
            if g:
                heads.add(g)
                ids |= {s.id for s in self.ctrl.sheets_in(g)}
            elif it.data(0, self.ID_ROLE):
                ids.add(it.data(0, self.ID_ROLE))
        return [s.id for s in self.ctrl.project.sheets if s.id in ids], heads

    def drop_sheets(self, moved: tuple[list[str], set[str]], target: tuple[str, str], how: str) -> bool:
        """Sheets dragged in the panel: ``moved`` (see :meth:`dragged`) dropped ``how`` ("on", "above", "below" or "end")
        the row ``target`` = ``(sheet id, group heading)``. On a heading: into that group; on a sheet of a group: into its
        group, after it; on a sheet of none: a new group of the two; above or below a row: there, in the group the row is
        in (a heading's row: out of any group). A dragged heading takes its group along. Whether anything changed."""
        from ..core.scope import unique_group_name
        ids, heads = moved
        sheets = self.ctrl.project.sheets
        group = {s.id: s.group or "" for s in sheets}
        ids = [i for i in ids if i in group]
        sid, head = target
        if not ids or (sid and sid in ids) or (head and head in heads) or (sid and sid not in group):
            self.refresh()
            return False
        rest = [s.id for s in sheets if s.id not in set(ids)]
        new_group = ""
        if how == "end" or not (sid or head):
            at = len(rest)
        elif head:
            members = [k for k, i in enumerate(rest) if group[i] == head]
            if how == "above":
                at = members[0] if members else len(rest)
            else:
                at = members[-1] + 1 if members else len(rest)
                new_group = head if how == "on" else ""
        else:
            k = rest.index(sid)
            at = k if how == "above" else k + 1
            new_group = group[sid]
            if how == "on" and not new_group:              # (a sheet dropped on a sheet of no group: a new group of the two)
                new_group = unique_group_name(self.ctrl.project, "Group")
                group[sid] = new_group
        order = rest[:at] + ids + rest[at:]
        for i in ids:
            g = next((h for h in heads if self.ctrl.project.sheet(i) and self.ctrl.project.sheet(i).group == h), None)
            group[i] = g if g is not None else new_group    # (a heading dragged: its sheets stay in their group)
        if not self.ctrl.arrange_sheets(order, group):
            self.refresh()
            return False
        return True

    def _dropped(self) -> None:
        """A drag moved sheets: the project takes the order and the groups of the tree."""
        from ..core.scope import unique_group_name
        order, groups = [], {}

        def under(item, g):                              # (a sheet and what was dropped on it, in the group g)
            sid = item.data(0, self.ID_ROLE)
            if sid:
                order.append(sid)
                groups[sid] = g
            for k in range(item.childCount()):
                under(item.child(k), g)

        made = []
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            g = top.data(0, self.GROUP_ROLE)
            if g:
                for k in range(top.childCount()):
                    under(top.child(k), g)
            elif top.data(0, self.ID_ROLE):
                if top.childCount():                     # (a sheet dropped onto a sheet: a new group of the two)
                    g = unique_group_name(self.ctrl.project, "Group")
                    while g in made:
                        g = f"{g}+"
                    made.append(g)
                    under(top, g)
                else:
                    under(top, "")
        if not self.ctrl.arrange_sheets(order, groups):
            self.refresh()

    def selected_ids(self) -> list[str]:
        """The selected sheets (a selected group: all of its sheets); none selected: the sheet that is open."""
        out = []
        for it in self.tree.selectedItems():
            g = it.data(0, self.GROUP_ROLE)
            if g:
                out += [s.id for s in self.ctrl.sheets_in(g)]
            elif it.data(0, self.ID_ROLE):
                out.append(it.data(0, self.ID_ROLE))
        return list(dict.fromkeys(out)) or [self.ctrl.sheet_id]

    def move(self, delta: int) -> None:
        self.ctrl.move_sheet(self.ctrl.sheet_id, delta)

    def _menu(self, pos) -> None:
        m = QMenu(self)
        it = self.tree.itemAt(pos)
        head = it.data(0, self.GROUP_ROLE) if it is not None else None
        from ..core.scope import is_isolated
        if head:
            m.addAction(f"Rename the group {head}...", lambda n=head: self.rename_group(n))
            m.addAction("Select its sheets", lambda n=head: self._select_group(n))
            m.addAction("Nest onto this group...", lambda n=head: self.nest_on(n))
            if is_isolated(self.ctrl.project, head):
                m.addAction("End the isolation", lambda n=head: self.ctrl.unisolate(n))
            else:
                m.addAction("Isolate the group", lambda n=head: self.isolate([s.id for s in self.ctrl.sheets_in(n)]))
            m.addAction("Ungroup (the sheets stay)", lambda n=head: self.ctrl.set_sheet_group(
                [s.id for s in self.ctrl.sheets_in(n)], ""))
            m.addSeparator()
        else:
            cur = self.ctrl.project.sheet(self.selected_ids()[0]) if self.selected_ids() else None
            if cur is not None and cur.isolated and cur.group:
                m.addAction(f"End the isolation of {cur.group}", lambda n=cur.group: self.ctrl.unisolate(n))
            else:
                m.addAction("Isolate" + (" the selected sheets" if len(self.selected_ids()) > 1 else " this sheet"),
                            lambda: self.isolate(self.selected_ids()))
            m.addSeparator()
        g = m.addMenu("Group")
        g.addAction("New group from the selected...", self.new_group)
        for name in self.ctrl.sheet_groups():
            sub = g.addMenu(name)
            sub.addAction("Put the selected in it", lambda n=name: self.ctrl.set_sheet_group(self.selected_ids(), n))
            sub.addAction("Select its sheets", lambda n=name: self._select_group(n))
            sub.addAction("Rename...", lambda n=name: self.rename_group(n))
            sub.addAction("Nest onto this group...", lambda n=name: self.nest_on(n))
        g.addSeparator()
        g.addAction("Take the selected out of their group", lambda: self.ctrl.set_sheet_group(self.selected_ids(), ""))
        m.addAction("Properties...", self.properties)
        menus.show_menu(m, self.tree.viewport().mapToGlobal(pos))

    def toggle_isolation(self) -> None:
        cur = self.ctrl.sheet
        if cur is not None and cur.isolated and cur.group:
            self.ctrl.unisolate(cur.group)
            self.ctrl.message.emit(f"{cur.group} is part of the project again")
        else:
            self.isolate(self.selected_ids())

    def isolate(self, ids) -> None:
        """Isolate the sheets (their group, or a new group of them): a part of the project of its own (core.scope)."""
        name = self.ctrl.isolate(ids)
        if name:
            self.ctrl.message.emit(f"{name} is isolated: its layers, toolpaths, nesting and G-code are its own")

    def new_group(self) -> None:
        name, ok = QInputDialog.getText(self, "Group of sheets", "Name of the group:")
        if ok and name.strip():
            self.ctrl.set_sheet_group(self.selected_ids(), name)

    def rename_group(self, old: str) -> None:
        name, ok = QInputDialog.getText(self, "Group of sheets", "New name:", text=old)
        if ok and name.strip():
            self.ctrl.rename_sheet_group(old, name)        # (its layers and toolpaths follow its name)
            if old in self._folded:
                self._folded.discard(old)
                self._folded.add(name.strip())

    def _select_group(self, name: str) -> None:
        ids = {s.id for s in self.ctrl.sheets_in(name)}
        for it in self.sheet_items():
            it.setSelected(it.data(0, self.ID_ROLE) in ids)
            if it.parent() is not None and it.data(0, self.ID_ROLE) in ids:
                it.parent().setExpanded(True)

    def nest_on(self, name: str) -> None:
        win = self.window()
        if hasattr(win, "nest"):
            win.nest(group=name)

    def toolpath_for(self, name: str) -> None:
        win = self.window()
        if hasattr(win, "new_toolpath"):
            win.new_toolpath("profile", sheet_group=name)

    def add(self) -> bool:
        """A new sheet. The first one of a blank project: its size and thickness are asked for (cancelled: no sheet)."""
        if not self.ctrl.has_sheet:
            return self.add_first()
        cur = self.ctrl.sheet
        with self.ctrl.edit("Add sheet", geometry=False):         # (on an isolated group: a sheet of the group)
            s = self.ctrl.project.add_sheet(like=cur if cur is not None and cur.isolated and cur.group else None)
        self.ctrl.set_sheet(s.id)
        return True

    def add_first(self) -> bool:
        from .dialogs import SheetDialog
        c = self.ctrl
        mem = c.settings.recall("new_project")
        w = mem.get("width") if isinstance(mem.get("width"), (int, float)) else 600.0
        h = mem.get("height") if isinstance(mem.get("height"), (int, float)) else 400.0
        s = c.add_first_sheet(w, h, None, "Sheet 1")
        dlg = SheetDialog(c, s, self, first=True)
        dlg.setWindowTitle("The first sheet")
        if not dlg.exec():
            with c.edit("No sheet", geometry=False):
                c.project.sheets = [x for x in c.project.sheets if x.id != s.id]
            c.sheet_id = None
            c.sheet_changed.emit()
            c.changed.emit()
            return False
        return True

    def duplicate(self) -> None:
        src = self.ctrl.sheet
        with self.ctrl.edit("Duplicate sheet", geometry=False):
            s = self.ctrl.project.add_sheet(src.name + " copy", src.width, src.height)
            s.thickness = src.thickness
            s.outline = [list(poly) for poly in src.outline] if src.outline else None
            s.vectors = [v.copy() for v in src.vectors]
        self.ctrl.set_sheet(s.id)

    def delete(self) -> None:
        if len(self.ctrl.project.sheets) <= 1:                   # (the last sheet stays: a project is drawn on a sheet)
            return
        sid = self.ctrl.sheet_id
        with self.ctrl.edit("Delete sheet"):
            self.ctrl.project.remove_sheet(sid)
        self.ctrl.set_sheet(self.ctrl.project.sheets[0].id)

    def properties(self) -> None:
        from .dialogs import SheetDialog
        SheetDialog(self.ctrl, self.ctrl.sheet, self).exec()


class ToolpathsPanel(DocPanel):
    signals = ("toolpaths_changed", "sheet_changed")

    def __init__(self, ctrl, window, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.window = window
        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Toolpath", "Group", "Tool", "Time"])
        self.tree.setRootIsDecorated(True)                 # (the toolpaths of a group are stacked under it)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        h = self.tree.header()
        h.setStretchLastSection(False)
        for i in range(4):
            h.setSectionResizeMode(i, QHeaderView.Interactive)   # (every column can be made wider or narrower)
        mem = ctrl.settings.recall("toolpaths_panel")
        widths = mem.get("widths")
        for i, w in enumerate(widths if isinstance(widths, list) else [190, 80, 90, 60]):
            if isinstance(w, int) and 20 <= w <= 2000 and i < 4:
                self.tree.setColumnWidth(i, w)
        h.sectionResized.connect(self._widths_changed)
        self._folded: set[str] = {g for g in (mem.get("folded") or []) if isinstance(g, str)}
        self.tree.itemCollapsed.connect(lambda it: self._fold(it, True))
        self.tree.itemExpanded.connect(lambda it: self._fold(it, False))
        self.tree.itemChanged.connect(self._item_changed)
        self.tree.itemDoubleClicked.connect(lambda *_: self.edit())
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        lay.addWidget(self.tree)
        self.status = QLabel()
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        row = QHBoxLayout()
        self.material = QLabel()
        self.material.setWordWrap(True)
        self.material.setToolTip("The material and the heights of the project: the tool travels at the safe Z and "
                                 "rapids down to the clearance before it plunges")
        row.addWidget(self.material, 1)
        b = QPushButton("Material Setup...")
        b.setToolTip("Thickness, Z zero, safe Z, rapid-down clearance, home position (Ctrl+Shift+M)")
        b.clicked.connect(window.material_setup)
        row.addWidget(b)
        lay.addLayout(row)
        row = FlowLayout()          # (goes on in a second line in a narrow panel)
        self.new_btn = QPushButton("New ▾")
        self.new_btn.setToolTip("Create a toolpath")
        self.new_btn.clicked.connect(self._new_menu)
        row.addWidget(self.new_btn)
        for text, tip, slot in (("✎", "Edit toolpath", self.edit), ("⧉", "Duplicate", self.duplicate),
                                ("−", "Delete", self.delete), ("▲", "Move up", lambda: self.move(-1)),
                                ("▼", "Move down", lambda: self.move(1)),
                                ("⟳", "Recalculate all", self.recalculate),
                                ("▣", "Select the toolpaths of this sheet", self.select_sheet_toolpaths)):
            row.addWidget(small_button(text, tip, slot))
        lay.addLayout(row)
        row2 = QHBoxLayout()
        b = QPushButton("Save G-code...")
        b.clicked.connect(window.export_gcode)
        row2.addWidget(b)
        b = QPushButton("Simulate")
        b.clicked.connect(window.simulate)
        row2.addWidget(b)
        lay.addLayout(row2)
        self._updating = False
        self._changing = False
        self._connect(ctrl)
        self.refresh()

    def _connect(self, ctrl) -> None:
        super()._connect(ctrl)
        ctrl.changed.connect(self._update_material)

    def bind(self, ctrl) -> None:
        if ctrl is not self.ctrl:
            try:
                self.ctrl.changed.disconnect(self._update_material)
            except (RuntimeError, TypeError):
                pass
        super().bind(ctrl)

    def _update_material(self) -> None:
        self.material.setText(material_summary(self.ctrl))

    def select_sheet_toolpaths(self) -> list[str]:
        """Select every toolpath that belongs on the sheet shown (calculated there: ``cam.job.shown_on``); the selection is
        then saved, deleted, switched on or off ... together. Returns their ids."""
        from ..cam.job import shown_on
        sheet = self.ctrl.sheet
        ids = {t.id for t in self.ctrl.project.toolpaths if sheet is not None and shown_on(self.ctrl.project, t, sheet)}
        self.tree.clearSelection()
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for it in [top] + [top.child(k) for k in range(top.childCount())]:
                if it.data(0, Qt.UserRole) in ids:
                    it.setSelected(True)
        return [t.id for t in self.ctrl.project.toolpaths if t.id in ids]

    GROUP_ROLE = Qt.UserRole + 1

    def select_ids(self, ids) -> None:
        """Select these toolpaths (and no others), the first of them made the current row and scrolled to."""
        ids = list(ids)
        self._select_next = set(ids)
        try:
            self.refresh()                     # (the list has the new toolpaths, then they are selected)
        finally:
            self._select_next = None
        first = next((it for it in self._rows() if it.data(0, Qt.UserRole) == ids[0]), None) if ids else None
        if first is not None:
            self.tree.setCurrentItem(first, 0, QItemSelectionModel.NoUpdate)
            self.tree.scrollToItem(first)

    def selected_ids(self) -> list[str]:
        """The selected toolpaths (a selected group heading stands for every toolpath in it)."""
        out = []
        for it in self.tree.selectedItems():
            if it.data(0, self.GROUP_ROLE):
                out += [it.child(k).data(0, Qt.UserRole) for k in range(it.childCount())]
            elif it.data(0, Qt.UserRole):
                out.append(it.data(0, Qt.UserRole))
        return list(dict.fromkeys(out))

    def _rows(self):
        """Every toolpath row, in groups or not."""
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            if it.data(0, self.GROUP_ROLE):
                for k in range(it.childCount()):
                    yield it.child(k)
            else:
                yield it

    def _widths_changed(self, *_) -> None:
        if getattr(self, "_updating", False):
            return
        mem = dict(self.ctrl.settings.recall("toolpaths_panel"))
        mem["widths"] = [self.tree.columnWidth(i) for i in range(4)]
        self.ctrl.settings.remember("toolpaths_panel", mem, save=False)

    def _fold(self, it, folded: bool) -> None:
        g = it.data(0, self.GROUP_ROLE)
        if not g or getattr(self, "_updating", False):
            return
        (self._folded.add if folded else self._folded.discard)(g)
        mem = dict(self.ctrl.settings.recall("toolpaths_panel"))
        mem["folded"] = sorted(self._folded)
        self.ctrl.settings.remember("toolpaths_panel", mem, save=False)

    def refresh(self) -> None:
        if self._changing:   # called from inside the change of one of the rows: rebuild when that is over
            QTimer.singleShot(0, self.refresh)
            return
        self._updating = True
        sel = set(self.selected_ids())
        if getattr(self, "_select_next", None):          # (new toolpaths: they are the selection)
            sel = set(self._select_next)
        self.tree.clear()
        total = PathStats()
        problems = failures = 0
        rate = self.ctrl.project.material.machine()
        old_ids = set(getattr(self.ctrl, "stale_ids", set())) if self.ctrl.stale else set()
        heads: dict[str, QTreeWidgetItem] = {}
        times: dict[str, float] = {}
        from ..cam.job import shown_on
        from ..core.scope import scope_of, toolpath_in_scope
        only_here = getattr(self.ctrl.settings, "toolpaths_of_sheet_only", True) and self.ctrl.sheet is not None
        side = scope_of(self.ctrl.sheet)
        for t in self.ctrl.project.toolpaths:
            if not toolpath_in_scope(self.ctrl.project, t, side):
                continue                      # (another side of the project: an isolated group, or the rest of it)
            if only_here and not shown_on(self.ctrl.project, t, self.ctrl.sheet):
                continue                      # (kept to another group of sheets, or to other sheets: View ▸ Toolpaths of Every Sheet lists it)
            res = [r for r in self.ctrl.results_for(t) if r.toolpaths or r.error or r.warnings]
            here = self.ctrl.results.get((t.id, self.ctrl.sheet_id))
            st = PathStats()
            if here:
                for tp in here.toolpaths:
                    st = st.merge(tp.stats(rate))
            if t.enabled:
                total = total.merge(st)
            from ..post.naming import toolpath_name
            shown = toolpath_name(self.ctrl.project, t, self.ctrl.sheet)
            it = QTreeWidgetItem([shown, t.group, t.tool.label, format_time(st.time_s) if here and here.toolpaths else ""])
            it.setData(0, Qt.UserRole, t.id)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(0, Qt.Checked if t.enabled else Qt.Unchecked)
            op = self.ctrl.registry.operations.get(t.op)
            msgs = [r.error for r in res if r.error] + [w for r in res for w in r.warnings]
            failed = any(r.error for r in res)
            if not msgs and t.id not in old_ids and self.ctrl.results_for(t) and \
                    not any(tp.moves for r in res for tp in r.toolpaths):
                msgs = ["It cuts nothing: there are no vectors for it on its sheets"]
                failed = True
            tip = f"{op.label if op else t.op}\n{t.tool.describe()}" + (f"\nName: {t.name}" if shown != t.name else "")
            if t.id in old_ids:
                tip += "\n\nIts vectors or settings changed since it was calculated: F5 calculates it again."
                it.setForeground(0, QColor("#c00000"))
            if msgs:
                tip += "\n\n" + "\n".join(dict.fromkeys(msgs))
                if t.id not in old_ids:
                    it.setForeground(0, QColor("#b35806" if not failed else "#c00000"))
                problems += 1
                failures += failed
                it.setIcon(0, self.style().standardIcon(QStyle.SP_MessageBoxCritical if failed else QStyle.SP_MessageBoxWarning))
            it.setToolTip(0, tip)
            if t.group:
                head = heads.get(t.group)
                if head is None:                      # (a heading for the group: its toolpaths are stacked under it)
                    head = QTreeWidgetItem([t.group, "", "", ""])
                    head.setData(0, self.GROUP_ROLE, t.group)
                    f = QFont(head.font(0))
                    f.setBold(True)
                    head.setFont(0, f)
                    head.setFlags(head.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsAutoTristate)
                    self.tree.addTopLevelItem(head)
                    heads[t.group] = head
                head.addChild(it)
                if t.enabled and here and here.toolpaths:
                    times[t.group] = times.get(t.group, 0.0) + st.time_s
            else:
                self.tree.addTopLevelItem(it)
            if t.id in sel:
                it.setSelected(True)
        for g, head in heads.items():
            n = head.childCount()
            head.setText(0, f"{g}  ({n})")
            head.setText(3, format_time(times[g]) if times.get(g) else "")
            head.setToolTip(0, f"Group {g}: {n} toolpath(s). Tick to switch them all on or off; right click for the group.")
            head.setExpanded(g not in self._folded)
            if any(head.child(k).data(0, Qt.UserRole) in old_ids for k in range(n)):
                head.setForeground(0, QColor("#c00000"))
        txt = [f"Sheet total: {format_time(total.time_s)}"]
        if self.ctrl.stale:
            txt.append(f"<b>{len(old_ids)} toolpath(s) need recalculating</b> (red)" if old_ids
                       else "<b>toolpaths need recalculating</b>")
        if failures:
            txt.append(f"<b>{failures} without cuts</b> (right click: what is wrong)")
        if problems:
            txt.append(f"{problems} with warnings (hover for details)")
        self.status.setText("  —  ".join(tr(x) for x in txt))      # (each part on its own: together no translation fits)
        self._update_material()
        self._updating = False

    def _item_changed(self, it, col) -> None:
        if self._updating:
            return
        g = it.data(0, self.GROUP_ROLE)
        if g:                                   # (the tick of a group heading: every toolpath of the group on or off)
            state = it.checkState(0)
            if state != Qt.PartiallyChecked:
                self._changing = True
                try:
                    self._switch_group(g, state == Qt.Checked)
                finally:
                    self._changing = False
                QTimer.singleShot(0, self.refresh)
            return
        t = self.ctrl.project.toolpath(it.data(0, Qt.UserRole))
        if t is not None:
            self._changing = True   # rebuilding the tree now would delete the row that is being changed
            try:
                with self.ctrl.edit("Toggle toolpath", geometry=False):
                    t.enabled = it.checkState(0) == Qt.Checked
                self.ctrl.toolpaths_changed.emit()
            finally:
                self._changing = False
            QTimer.singleShot(0, self.refresh)

    def _new_menu(self) -> None:
        m = QMenu(self)
        for op in self.ctrl.registry.operations.values():
            m.addAction(op.label, lambda o=op: self.window.new_toolpath(o.id))
        menus.show_menu(m, self.new_btn.mapToGlobal(self.new_btn.rect().bottomLeft()))

    def _menu(self, pos) -> None:
        m = QMenu(self)
        self._problem_items(m)
        m.addAction("Edit...", self.edit)
        m.addAction("Duplicate", self.duplicate)
        m.addAction("Delete", self.delete)
        m.addSeparator()
        m.addAction("Select its vectors", self.select_vectors)
        self._group_menu(m.addMenu("Group"))
        m.addAction("Save G-code of the selected...", self.save_selected)
        ids = self.selected_ids()
        t = self.ctrl.project.toolpath(ids[0]) if ids else None
        op = self.ctrl.registry.operations.get(t.op) if t else None
        if op is not None and any(p.name == "tab_mode" for p in op.params()):
            m.addAction("Edit tabs on the drawing", lambda: self.window.edit_tabs(t.id))
        if op is not None and any(p.name == "start_mode" for p in op.params()):
            m.addAction("Cut order...", lambda: self.window.cut_order(t.id))
            m.addAction("Start points...", lambda: self.window.start_points(t.id))
        m.addAction("Save as template...", self.window.save_toolpath_template)
        m.addAction("Load template...", self.window.load_toolpath_template)
        menus.show_menu(m, self.tree.mapToGlobal(pos))

    def problems_of(self, tid: str) -> list[str]:
        """What is wrong with a toolpath, as it says on it (errors first)."""
        t = self.ctrl.project.toolpath(tid)
        res = self.ctrl.results_for(t) if t is not None else []
        return list(dict.fromkeys([r.error for r in res if r.error] + [w for r in res for w in r.warnings if "Traceback" not in w]))

    def _problem_items(self, m: QMenu) -> None:
        """The items of a toolpath that has something wrong with it: what it is, its vectors, once more."""
        ids = self.selected_ids()
        if not ids:
            return
        said = self.problems_of(ids[0])
        if said:
            m.addAction("What is wrong...", lambda: QMessageBox.information(self, "Toolpath", "\n\n".join(said)))
        if self.ctrl.problem_vectors(ids[0]):
            m.addAction("Select the vectors to put right", lambda: self.window.show_problem(ids[0]))
        m.addAction("Calculate again", lambda: self.window.recalculate(ids))
        m.addSeparator()

    def _group_menu(self, menu: QMenu) -> None:
        ids = self.selected_ids()
        menu.setEnabled(bool(ids))
        menu.addAction("New group from the selected...", self.new_group)
        for g in self.ctrl.groups():
            sub = menu.addMenu(g)
            sub.addAction("Put the selected in it", lambda g=g: self.ctrl.set_group(self.selected_ids(), g))
            sub.addAction("Select its toolpaths", lambda g=g: self._select_group(g))
            sub.addAction("Switch only this group on", lambda g=g: self.ctrl.enable_only(self.ctrl.group_ids(g)))
            sub.addAction("Switch it off", lambda g=g: self._switch_group(g, False))
            sub.addAction("Switch it on", lambda g=g: self._switch_group(g, True))
            sub.addAction("Rename...", lambda g=g: self.rename_group(g))
            sub.addAction("Nest the vectors of this group...", lambda g=g: self.nest_group(g))
            sub.addAction("Save G-code of this group...", lambda g=g: self.window.export_gcode(self.ctrl.group_ids(g), g))
        menu.addSeparator()
        menu.addAction("Take the selected out of their group", lambda: self.ctrl.set_group(self.selected_ids(), ""))

    def nest_group(self, g: str) -> None:
        """Nest the vectors that the toolpaths of a group machine: they are selected, then the nesting window opens."""
        ctrl = self.ctrl
        ids: list[str] = []
        for tid in ctrl.group_ids(g):
            t = ctrl.project.toolpath(tid)
            for sheet in ctrl.project.sheets:
                ids += [o.id for o in ctrl.project.vectors_for(t, sheet)]
        ids = list(dict.fromkeys(ids))
        if not ids:
            return
        ctrl.select(ids)
        self.window.nest()

    def new_group(self) -> None:
        ids = self.selected_ids()
        if not ids:
            return
        name, ok = QInputDialog.getText(self, "Group", "Name of the group:")
        if ok and name.strip():
            self.ctrl.set_group(ids, name)

    def rename_group(self, old: str) -> None:
        name, ok = QInputDialog.getText(self, "Group", "New name:", text=old)
        if ok and name.strip():
            self.ctrl.rename_group(old, name)

    def _select_group(self, g: str) -> None:
        ids = set(self.ctrl.group_ids(g))
        self.tree.clearSelection()
        for it in self._rows():
            it.setSelected(it.data(0, Qt.UserRole) in ids)

    def _switch_group(self, g: str, on: bool) -> None:
        ids = set(self.ctrl.group_ids(g))
        with self.ctrl.edit("Switch toolpaths", geometry=False):
            for t in self.ctrl.project.toolpaths:
                if t.id in ids:
                    t.enabled = on
        self.ctrl.toolpaths_changed.emit()

    def save_selected(self) -> None:
        ids = self.selected_ids()
        if ids:
            self.window.export_gcode(ids)

    def edit(self) -> None:
        ids = self.selected_ids()
        if ids:
            self.window.edit_toolpath(ids[0])

    def duplicate(self) -> None:
        import copy
        from ..core.document import new_id
        made = []
        for tid in self.selected_ids():
            t = self.ctrl.project.toolpath(tid)
            if t is not None:
                n = copy.deepcopy(t)
                n.id = new_id()
                n.name = self.ctrl.unique_toolpath_name(t.name + " copy")
                while any(m.name == n.name for m in made):     # (two of one name copied at once)
                    n.name += " 2"
                made.append(n)
        self.ctrl.add_toolpaths(made, "Duplicate toolpaths")    # (one undo step, calculated once)

    def delete(self) -> None:
        ids = set(self.selected_ids())
        if ids:
            self.ctrl.remove_toolpaths(ids)

    def move(self, d: int) -> None:
        ids = self.selected_ids()
        if ids:
            self.ctrl.move_toolpath(ids[0], d)

    def recalculate(self) -> None:
        self.window.recalculate()

    def select_vectors(self) -> None:
        ids = self.selected_ids()
        if not ids:
            return
        t = self.ctrl.project.toolpath(ids[0])
        self.ctrl.select([o.id for o in self.ctrl.project.vectors_for(t, self.ctrl.sheet)])


class PropertiesPanel(DocPanel):
    """Numeric position / size of the selection, its layer and geometry info."""
    signals = ("selection_changed", "changed")
    SHAPING = (("edit.weld", "Weld"), ("shape.trim", "Trim"), ("edit.intersect", "Intersect"),
               ("shape.simplify", "Simplify"), ("shape.front_minus_back", "Front − back"),
               ("shape.back_minus_front", "Back − front"), ("shape.boundary", "Boundary"),
               ("shape.contour", "Contour"), ("shape.outline", "Line to shape"), ("edit.group", "Combine"),
               ("edit.ungroup", "Break apart"), ("edit.group_nested", "Group in / out"), ("edit.offset", "Offset"))

    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        self.info = QLabel("Nothing selected")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        form = QFormLayout()
        self.spins = {}
        for key, label in (("x", "X (left)"), ("y", "Y (bottom)"), ("w", "Width"), ("h", "Height")):
            s = QDoubleSpinBox()
            s.setRange(-1e6, 1e6)
            s.setKeyboardTracking(False)
            s.editingFinished.connect(self.apply)
            form.addRow(label, s)
            self.spins[key] = s
        self.keep = QPushButton("Keep proportions")
        self.keep.setCheckable(True)
        self.keep.setChecked(True)
        form.addRow("", self.keep)
        self.name = QLineEdit()
        self.name.editingFinished.connect(self.rename)
        self.name.setToolTip("The name of all selected vectors. {n} numbers them: Part {n} gives Part 1, Part 2 ... "
                             "(Vectors > Edit > Rename Vectors has more)")
        form.addRow("Name", self.name)
        self.layer = QComboBox()
        self.layer.activated.connect(self.set_layer)
        form.addRow("Layer", self.layer)
        lay.addLayout(form)
        # shaping, as on CorelDRAW's property bar: what the selection can be made into (run by the window, set_runner)
        self.shape_title = QLabel("<b>Shaping</b>")
        lay.addWidget(self.shape_title)
        from PySide6.QtWidgets import QGridLayout
        grid = QGridLayout()
        grid.setSpacing(2)
        self.shape_buttons: dict[str, QToolButton] = {}
        for k, (cid, text) in enumerate(self.SHAPING):
            b = QToolButton()
            b.setText(text)
            b.setToolButtonStyle(Qt.ToolButtonTextOnly)
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            b.clicked.connect(lambda _c=False, cid=cid: self._shape(cid))
            grid.addWidget(b, k // 3, k % 3)
            self.shape_buttons[cid] = b
        lay.addLayout(grid)
        self._runner = None
        lay.addStretch(1)
        self._bb: BBox | None = None
        self._connect(ctrl)
        self.refresh()

    def set_runner(self, run) -> None:
        """``run(command)``: how the window runs a command (its settings asked for in a window first)."""
        self._runner = run
        self.refresh()

    def _shape(self, cid: str) -> None:
        cmd = self.ctrl.registry.commands.get(cid)
        if cmd is not None and self._runner is not None:
            self._runner(cmd)

    def _shape_state(self, n: int) -> None:
        cmds = self.ctrl.registry.commands
        shown = self._runner is not None
        self.shape_title.setVisible(shown)
        for cid, b in self.shape_buttons.items():
            cmd = cmds.get(cid)
            b.setVisible(shown and cmd is not None)
            if cmd is not None:
                b.setEnabled(n >= max(1, cmd.min_selection))
                b.setToolTip(cmd.tooltip or cmd.label.rstrip("."))

    def refresh(self) -> None:
        objs = self.ctrl.selected_objects()
        u = self.ctrl.units
        enabled = bool(objs)
        self._shape_state(len(objs))
        for s in self.spins.values():
            s.setEnabled(enabled)
            s.setDecimals(u.decimals)
            s.setSuffix(u.suffix)
        self.name.setEnabled(enabled)
        self.name.setPlaceholderText("")
        self.layer.setEnabled(enabled)
        self.layer.blockSignals(True)
        self.layer.clear()
        sh = self.ctrl.sheet
        for l in self.ctrl.project.layers_for(sh) if sh is not None else self.ctrl.project.layers:
            self.layer.addItem(swatch(l.color), l.name, l.id)
        self.layer.blockSignals(False)
        if not objs:
            self.info.setText("Nothing selected")
            self._bb = None
            self.name.clear()
            return
        bb = BBox()
        for o in objs:
            bb = bb.union(o.bbox())
        self._bb = bb
        for key, v in (("x", bb.xmin), ("y", bb.ymin), ("w", bb.width), ("h", bb.height)):
            self.spins[key].blockSignals(True)
            self.spins[key].setValue(u.to_display(v))
            self.spins[key].blockSignals(False)
        ncont = sum(len(o.contours) for o in objs)
        closed = sum(1 for o in objs for c in o.contours if c.closed)
        length = total_length(c for o in objs for c in o.contours)
        lines = [f"<b>{len(objs)}</b> vector(s), {ncont} contour(s), {closed} closed",
                 f"Length: {u.fmt(length)}"]
        if len(objs) == 1:
            o = objs[0]
            area = sum(c.signed_area() for c in o.contours if c.closed)
            if closed:
                lines.append(f"Area: {u.to_display(u.to_display(abs(area))):.3f} {u.suffix.strip()}²")
            self.name.setText(o.name)
        else:
            names = {o.name for o in objs}
            self.name.setText(names.pop() if len(names) == 1 else "")
            self.name.setPlaceholderText("(several names)" if names else "")
        groups = sum(1 for o in objs if len(o.contours) > 1)
        if groups:
            lines.append(f"<b>{groups}</b> of them a group" if len(objs) > 1 else f"<b>Group</b> of {ncont} contours")
        lids = {o.layer_id for o in objs}
        if len(lids) == 1:
            self.layer.setCurrentIndex(max(0, self.layer.findData(next(iter(lids)))))
        self.info.setText("<br>".join(lines))

    def apply(self) -> None:
        if self._bb is None:
            return
        u = self.ctrl.units
        x, y = u.from_display(self.spins["x"].value()), u.from_display(self.spins["y"].value())
        w, h = u.from_display(self.spins["w"].value()), u.from_display(self.spins["h"].value())
        bb = self._bb
        if (bb.width > 1e-9 and w < 1e-3) or (bb.height > 1e-9 and h < 1e-3):
            self.refresh()   # a size of nothing (or less) would destroy the vectors: back to what they are
            return
        sx = w / bb.width if bb.width > 1e-9 else 1.0
        sy = h / bb.height if bb.height > 1e-9 else 1.0
        if self.keep.isChecked():
            if abs(sx - 1) > 1e-9:
                sy = sx
            else:
                sx = sy
        T = Transform.translate(x - bb.xmin, y - bb.ymin) @ Transform.scale(sx, sy, (bb.xmin, bb.ymin))
        if all(abs(v) < 1e-9 for v in (x - bb.xmin, y - bb.ymin, sx - 1, sy - 1)):
            return
        with self.ctrl.edit("Position / size"):
            for o in self.ctrl.selected_objects():
                if self.ctrl.editable(o):
                    o.transform(T)

    def rename(self) -> None:
        objs = self.ctrl.selected_objects()
        if not objs or not self.name.isModified():            # (left without typing: several names stay as they are)
            return
        self.name.setModified(False)
        if len(objs) == 1:
            names = [self.name.text()]
        else:
            from ..core.vecgroups import in_rows, new_names
            objs = in_rows(objs)
            names = new_names(objs, self.name.text(), layers={l.id: l.name for l in self.ctrl.project.layers})
        if names != [o.name for o in objs]:
            with self.ctrl.edit("Rename vector" if len(objs) == 1 else "Rename vectors", geometry=False):
                for o, n in zip(objs, names):
                    o.name = n

    def set_layer(self, idx: int) -> None:
        lid = self.layer.itemData(idx)
        objs = self.ctrl.selected_objects()
        if lid and objs:
            with self.ctrl.edit("Move to layer"):
                for o in objs:
                    o.layer_id = lid
