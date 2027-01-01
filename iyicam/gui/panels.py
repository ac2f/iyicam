"""Dockable panels: layers, sheets, toolpaths and selection properties."""
from __future__ import annotations

import sys

from PySide6.QtCore import QItemSelectionModel, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QInputDialog, QColorDialog, QFormLayout, QHBoxLayout,
                                QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
                                QMessageBox, QPushButton, QSizePolicy, QStyle, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                                QWidget)
from .wheelguard import QComboBox, QDoubleSpinBox

from ..cam.moves import PathStats, format_time
from ..core.geom import BBox, Transform, total_length
from ..i18n import tr
from . import menus, theme
from .columns import Columns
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
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.columns = Columns(self.tree, ctrl.settings, "layers_columns", [150, 56, 56])
        self.tree.itemChanged.connect(self._item_changed)
        self.tree.currentItemChanged.connect(self._current_changed)
        self.tree.itemDoubleClicked.connect(self._double_clicked)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        lay.addWidget(self.tree)
        row = FlowLayout()          # (goes on in a second line in a narrow panel)
        for text, tip, slot in (("+", "New layer", self.add), ("−", "Delete the selected layers", self.delete),
                                ("▲", "Move up", lambda: self.move(-1)), ("▼", "Move down", lambda: self.move(1)),
                                ("■", "Layer colour", self.color),
                                ("↳", "Move selected vectors to this layer", self.move_selection),
                                ("⬚", "Select all vectors on this layer", self.select_layer)):
            row.addWidget(small_button(text, tip, slot))
        lay.addLayout(row)
        self._updating = False
        self._changing = False
        self._at = None                  # (the current layer as the rows were last made)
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
        chosen = {self._lid(it) for it in self.tree.selectedItems()} - {None}
        if self.ctrl.layer_id != self._at:                 # (the current layer was chosen elsewhere: only it is selected)
            chosen = set()
        self._at = self.ctrl.layer_id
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
                self.tree.setCurrentItem(it, 0, QItemSelectionModel.NoUpdate)
            if l.id in chosen or (not chosen and l.id == self.ctrl.layer_id):
                it.setSelected(True)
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

    def selected_ids(self) -> list[str]:
        """The selected layers in their order (a selected group: all of its layers); none selected: the current one."""
        out = set()
        for it in self.tree.selectedItems():
            g = it.data(0, self.GROUP_ROLE)
            if g:
                out |= {l.id for l in self._group_of(g)}
            elif self._lid(it):
                out.add(self._lid(it))
        if not out and self._lid():
            out = {self._lid()}
        return [l.id for l in self.ctrl.project.layers if l.id in out]

    def selected_layers(self) -> list:
        return [self.ctrl.project.layer(i) for i in self.selected_ids()]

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
                mine = self._group_of(g)
                with self.ctrl.edit("Layer state", geometry=False):
                    for l in mine:
                        setattr(l, "visible" if col == 1 else "locked", on)
                off = {l.id for l in mine if not l.visible or l.locked}
                if off:
                    self.ctrl.select([o.id for o in self.ctrl.selected_objects() if o.layer_id not in off])
            finally:
                self._changing = False
            QTimer.singleShot(0, self.refresh)
            return
        layer = self.ctrl.project.layer(self._lid(it))
        if layer is None:
            return
        self._changing = True   # rebuilding the tree now would delete the row that is being changed
        try:
            # (the box of a selected row is that of all the selected ones)
            same = [l for l in self.selected_layers() if l is not layer] if it.isSelected() and col in (1, 2) else []
            with self.ctrl.edit("Layer state", geometry=False):
                layer.visible = it.checkState(1) == Qt.Checked
                layer.locked = it.checkState(2) == Qt.Checked
                for l in same:
                    if col == 1:
                        l.visible = layer.visible
                    else:
                        l.locked = layer.locked
            off = {l.id for l in [layer, *same] if not l.visible or l.locked}
            if off:
                self.ctrl.select([o.id for o in self.ctrl.selected_objects() if o.layer_id not in off])
        finally:
            self._changing = False
        QTimer.singleShot(0, self.refresh)

    def _current_changed(self, cur, prev) -> None:
        """A layer clicked: it is the current layer (its name bold). The rows stay as they are: making the tree again in
        the middle of the click took the row from under the pointer and threw the list back to its top."""
        if not self._updating and cur is not None and self._lid(cur):
            self.ctrl.layer_id = self._at = self._lid(cur)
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
        self._arrange(order, groups)

    def dragged(self) -> tuple[list[str], set[str]]:
        """What is dragged: ``(layer ids in their order, groups whose heading is dragged)``."""
        heads = {it.data(0, self.GROUP_ROLE) for it in self.tree.selectedItems()} - {None}
        return self.selected_ids(), heads

    def drop_layers(self, moved: tuple[list[str], set[str]], target: tuple[str, str], how: str) -> None:
        """Layers dragged in the panel, dropped ``how`` the row ``target`` (see :func:`several.dropped`)."""
        from .several import dropped
        shown = self.ctrl.project.layers_for(self.ctrl.sheet)
        group = {l.id: l.group or "" for l in shown}
        ids = [i for i in moved[0] if i in group]
        sid, head = target
        if not ids or sid in ids or (head and head in moved[1]) or (sid and sid not in group):
            self.refresh()
            return

        def name() -> str:
            n, taken = 1, {l.group for l in self.ctrl.project.layers}
            while f"Group {n}" in taken:
                n += 1
            return f"Group {n}"
        self._arrange(*dropped([l.id for l in shown], group, ids, moved[1], target, how, name))

    def _arrange(self, order: list[str], groups: dict[str, str]) -> None:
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
        layers = self.selected_layers()
        if not layers:
            return
        name, ok = QInputDialog.getText(self, "Group of layers", "Name of the group:")
        if ok and name.strip():
            self._set_group(name.strip(), layers)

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
        if any(l.group for l in self.selected_layers()):
            m.addAction("Take out of its group", lambda: self._set_group(""))
        m.addAction("Select vectors", self.select_layer)
        m.addAction("Move selection here", self.move_selection)
        m.addSeparator()
        for text, attr, on in (("Show", "visible", True), ("Hide", "visible", False), ("Lock", "locked", True),
                               ("Unlock", "locked", False)):
            m.addAction(text, lambda a=attr, o=on: self._set_state(a, o))
        m.addSeparator()
        m.addAction("Delete", self.delete)
        m.addAction("Delete the empty layers...", self.delete_empty)
        menus.show_menu(m, self.tree.mapToGlobal(pos))

    def _set_state(self, attr: str, on: bool) -> None:
        """Show, hide, lock or unlock the selected layers."""
        layers = self.selected_layers()
        with self.ctrl.edit("Layer state", geometry=False):
            for l in layers:
                setattr(l, attr, on)
        off = {l.id for l in layers if not l.visible or l.locked}
        if off:
            self.ctrl.select([o.id for o in self.ctrl.selected_objects() if o.layer_id not in off])

    def delete_empty(self) -> None:
        from .several import offer_empty_layers
        offer_empty_layers(self.ctrl, self)

    def _set_group(self, name: str, layers: list | None = None) -> None:
        with self.ctrl.edit("Group layers", geometry=False):
            for layer in self.selected_layers() if layers is None else layers:
                layer.group = name

    def add(self) -> None:
        name, ok = QInputDialog.getText(self, "New layer", "Name:", text=self.ctrl.project.next_layer_name())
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
        p = self.ctrl.project
        layers = self.selected_layers()
        if not layers:
            return
        ids = {l.id for l in layers}
        n = sum(1 for _, v in p.iter_vectors() if v.layer_id in ids)
        what = f"Layer '{layers[0].name}' contains {n} vector(s)." if len(layers) == 1 else \
            f"The {len(layers)} selected layers contain {n} vector(s)."
        move_to = None
        # (moved to a layer that is there on every sheet they are on: on another they would not be seen any more)
        holding = [s for s in p.sheets if any(v.layer_id in ids for v in s.vectors)]
        others = [l for l in p.layers if l.id not in ids and all(l.applies(s) for s in holding)]
        if n and not others:
            if QMessageBox.question(self, "Delete layer", f"{what}\nThey are deleted with it. Go on?",
                                    QMessageBox.Yes | QMessageBox.Cancel) != QMessageBox.Yes:
                return
        elif n:
            choice = QMessageBox.question(
                self, "Delete layer", f"{what}\n"
                f"Move them to '{others[0].name}' instead of deleting them?",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
            if choice == QMessageBox.Cancel:
                return
            if choice == QMessageBox.Yes:
                move_to = others[0].id
        self.ctrl.remove_layers([l.id for l in layers], move_to)
        if move_to:
            self.ctrl.layer_id = move_to
            self.ctrl._layer_of_side()
        self.refresh()

    def move(self, d: int) -> None:
        """One place up or down among the layers shown (one of another sheet is not seen, so it is not counted)."""
        from .several import shifted
        ls, sh = self.ctrl.project.layers, self.ctrl.sheet
        ids = set(self.selected_ids())
        seen = [l for l in ls if l.id in ids or sh is None or l.applies(sh)]
        order = shifted([l.id for l in seen], ids, d)
        if order is None:
            return
        by_id, at = {l.id: l for l in seen}, [k for k, l in enumerate(ls) if any(l is x for x in seen)]
        with self.ctrl.edit("Reorder layers", geometry=False):
            for k, i in zip(at, order):
                ls[k] = by_id[i]

    def color(self) -> None:
        layers = self.selected_layers()
        if not layers:
            return
        c = QColorDialog.getColor(QColor(layers[0].color), self, "Layer colour")
        if c.isValid():
            with self.ctrl.edit("Layer colour", geometry=False):
                for layer in layers:
                    layer.color = c.name()

    def move_selection(self) -> None:
        lid = self._lid()
        objs = self.ctrl.selected_objects()
        if lid and objs:
            with self.ctrl.edit("Move to layer"):
                for o in objs:
                    o.layer_id = lid

    def select_layer(self) -> None:
        ids = set(self.selected_ids())
        self.ctrl.select([o.id for o in self.ctrl.sheet.vectors if o.layer_id in ids])


class LayerTree(QTreeWidget):
    """The layers, those of a group under it; dragging a layer onto a group puts it in, onto a layer makes a group."""

    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)

    def dropEvent(self, ev) -> None:
        """What was dragged and where it was dropped are read and the project takes them, as in :class:`SheetTree`: Qt moving a
        heading together with rows under it ends the program."""
        where = _drop(self, ev)
        if where:
            QTimer.singleShot(0, lambda: self.panel.drop_layers(*where))


def _drop(tree, ev) -> tuple | None:
    """A drop in a tree with groups: ``(what was dragged, (id, heading) of the row, how)``; refused to Qt itself."""
    try:
        target = tree.itemAt(ev.position().toPoint())
        moved = tree.panel.dragged()
        tgt = ("", "") if target is None else (target.data(0, Qt.UserRole) or "", target.data(0, tree.panel.GROUP_ROLE) or "")
        how = "end" if target is None else {QAbstractItemView.OnItem: "on", QAbstractItemView.AboveItem: "above",
                                            QAbstractItemView.BelowItem: "below"}.get(tree.dropIndicatorPosition(), "end")
        out = (moved, tgt, how)
    except Exception:  # noqa: BLE001
        out = None
        sys.excepthook(*sys.exc_info())
    ev.setDropAction(Qt.IgnoreAction)
    ev.accept()
    tree.stopAutoScroll()
    tree.setState(QAbstractItemView.NoState)
    tree.viewport().update()
    return out


class SheetTree(QTreeWidget):
    """The sheets, those of a group stacked under it; dragging a sheet onto a group puts it in, out to the top takes it out."""

    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.setHeaderLabels(["Sheet", "Size", "Thickness", "Vectors"])
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)

    def dropEvent(self, ev) -> None:
        """The tree does not move its rows itself: what was dragged and where it was dropped are read, the drop is refused
        to Qt, and the project takes the new order (the tree is then made again from it). Qt moving the rows of a group
        heading together with rows under it (both selected, as after a nesting) took a row out twice and the program
        crashed at once, with the unsaved work."""
        where = _drop(self, ev)
        if where:                                         # (after the drag is over: the rows are made again then)
            QTimer.singleShot(0, lambda: self.panel.drop_sheets(*where))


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
        self.columns = Columns(self.tree, ctrl.settings, "sheets_columns", [110, 82, 68, 74], least=110)
        self.tree.currentItemChanged.connect(self._current_changed)
        self.tree.itemDoubleClicked.connect(self._double_clicked)
        self.tree.itemExpanded.connect(lambda it: self._folded.discard(it.data(0, self.GROUP_ROLE)))
        self.tree.itemCollapsed.connect(lambda it: self._folded.add(it.data(0, self.GROUP_ROLE)))
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        lay.addWidget(self.tree)
        row = FlowLayout()          # (goes on in a second line in a narrow panel)
        for text, tip, slot in (("+", "Add sheet", self.add), ("⧉", "Duplicate the selected sheets", self.duplicate),
                                ("−", "Delete the selected sheets", self.delete), ("▲", "Move the sheet up", lambda: self.move(-1)),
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
        self._clicking = False
        self._at = None                  # (the sheet open as the rows were last made)
        self._connect(ctrl)
        self.refresh()

    # -- the tree -------------------------------------------------------------------------------------------------------
    def refresh(self) -> None:
        if self._clicking:                                 # (the rows stay: a click with Ctrl or Shift goes on after this)
            return
        self._updating = True
        restore = kept_scroll(self.tree)
        chosen = {it.data(0, self.ID_ROLE) for it in self.tree.selectedItems()} - {None}
        groups = {it.data(0, self.GROUP_ROLE) for it in self.tree.selectedItems()} - {None}
        if self.ctrl.sheet_id != self._at:                 # (another sheet was opened elsewhere: only it is selected)
            chosen, groups = set(), set()
        self._at = self.ctrl.sheet_id
        self.tree.clear()
        u = self.ctrl.units
        heads: dict[str, QTreeWidgetItem] = {}
        current = None
        for s in self.ctrl.project.sheets:
            t = self.ctrl.project.sheet_thickness(s)
            it = QTreeWidgetItem([s.name + (" ◩" if s.outline else ""),
                                  f"{u.to_display(s.width):.6g} x {u.to_display(s.height):.6g}", f"{u.to_display(t):.6g}", str(len(s.vectors))])
            for col in range(4):                         # (a narrow column still tells all of it)
                it.setToolTip(col, f"{s.name}: {u.fmt(s.width)} x {u.fmt(s.height)} x {u.fmt(t)}"
                              + (tr(", a shape of its own") if s.outline else "") + ", " + tr("{0} vectors").format(len(s.vectors)))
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
            head.setFirstColumnSpanned(True)
            head.setToolTip(0, f"Group {g}: its sheets are stacked under it. Drag a sheet onto it to put it in, out to the "
                               "top to take it out; right click for the group."
                            + (" It is isolated: its layers, toolpaths, nesting and G-code are its own, and nothing of the "
                               "rest of the project is on it." if iso else ""))
            head.setExpanded(g not in self._folded or (current is not None and current.parent() is head))
        if current is not None:
            self.tree.setCurrentItem(current, 0, QItemSelectionModel.NoUpdate)
            current.setSelected(not chosen and not groups)
        for it in self.sheet_items():
            if it.data(0, self.ID_ROLE) in chosen:
                it.setSelected(True)
        for g, head in heads.items():
            if g in groups:
                head.setSelected(True)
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
            self._at, self._clicking = sid, True          # (opening a sheet changes no row; rows made again in the middle of a click lost it)
            try:
                self.ctrl.set_sheet(sid)
            finally:
                self._clicking = False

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
        from .several import dropped
        ids, heads = moved
        sheets = self.ctrl.project.sheets
        group = {s.id: s.group or "" for s in sheets}
        ids = [i for i in ids if i in group]
        sid, head = target
        if not ids or (sid and sid in ids) or (head and head in heads) or (sid and sid not in group):
            self.refresh()
            return False
        order, group = dropped([s.id for s in sheets], group, ids, heads, target, how,
                               lambda: unique_group_name(self.ctrl.project, "Group"))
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
        from .several import shifted
        ids = self.selected_ids()
        if len(ids) < 2:
            self.ctrl.move_sheet(ids[0] if ids else self.ctrl.sheet_id, delta)
            return
        order = shifted([s.id for s in self.ctrl.project.sheets], set(ids), delta)
        if order is not None:
            self.ctrl.arrange_sheets(order, {})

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
                m.addAction("Isolate the selected sheets" if len(self.selected_ids()) > 1 else "Isolate this sheet",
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
        m.addSeparator()
        m.addAction("Duplicate", self.duplicate)
        m.addAction("Delete", self.delete)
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
        chosen = [self.ctrl.project.sheet(i) for i in self.selected_ids()]
        made = []
        with self.ctrl.edit("Duplicate sheet"):            # (toolpaths of layers cut the copy too: they are to be calculated)
            for src in [s for s in chosen if s is not None]:
                s = self.ctrl.project.add_sheet(src.name + " copy", src.width, src.height)
                s.group, s.isolated = src.group, src.isolated     # (its layers and toolpaths are those of the group)
                s.thickness = src.thickness
                s.outline = [list(poly) for poly in src.outline] if src.outline else None
                s.vectors = [v.copy() for v in src.vectors]
                made.append(s)
        if made:
            self.ctrl.set_sheet(made[0].id)

    def delete(self) -> None:
        sheets = self.ctrl.project.sheets
        if len(sheets) <= 1:                                     # (the last sheet stays: a project is drawn on a sheet)
            return
        ids = self.selected_ids()
        gone = [s for s in sheets if s.id in set(ids)]
        if len(gone) > 1:
            text = f"Delete the {len(gone)} selected sheets with their {sum(len(s.vectors) for s in gone)} vector(s)?"
            if len(gone) == len(sheets):
                text += "\nThey are all the sheets of the project: an empty one stays."
            if QMessageBox.question(self, "Delete sheets", text, QMessageBox.Yes | QMessageBox.Cancel) != QMessageBox.Yes:
                return
        on = {v.layer_id for s in gone for v in s.vectors}
        self.ctrl.remove_sheets(ids)
        if self.ctrl.project.sheet(self.ctrl.sheet_id) is None or self.ctrl.sheet_id in set(ids):
            self.ctrl.set_sheet(self.ctrl.project.sheets[0].id)
        from .several import offer_empty_layers
        offer_empty_layers(self.ctrl, self, on)

    def properties(self) -> None:
        from .dialogs import SheetDialog
        chosen = [s for s in self.ctrl.project.sheets if s.id in set(self.selected_ids())]
        if len(chosen) > 1:
            from .several import SeveralSheetsDialog
            SeveralSheetsDialog(self.ctrl, chosen, self).exec()
            return
        SheetDialog(self.ctrl, chosen[0] if chosen else self.ctrl.sheet, self).exec()


class ToolpathsPanel(DocPanel):
    signals = ("toolpaths_changed", "sheet_changed")

    def __init__(self, ctrl, window, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.window = window
        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Toolpath", "In group", "Tool", "Time"])
        self.tree.setRootIsDecorated(True)                 # (the toolpaths of a group are stacked under it)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.columns = Columns(self.tree, ctrl.settings, "toolpaths_panel", [190, 80, 90, 60], fill=None)
        mem = ctrl.settings.recall("toolpaths_panel")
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
                    st = st.merge(tp.stats(self.ctrl.project.machine_for(tp)))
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
                it.setForeground(0, theme.text_colour("#c00000"))
            if msgs:
                tip += "\n\n" + "\n".join(dict.fromkeys(msgs))
                if t.id not in old_ids:
                    it.setForeground(0, theme.text_colour("#b35806" if not failed else "#c00000"))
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
                head.setForeground(0, theme.text_colour("#c00000"))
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
        if g:                                   # (the tick of a group heading: every toolpath listed under it on or off)
            state = it.checkState(0)
            if state != Qt.PartiallyChecked:
                self._changing = True
                try:
                    self._switch({it.child(k).data(0, Qt.UserRole) for k in range(it.childCount())}, state == Qt.Checked)
                finally:
                    self._changing = False
                QTimer.singleShot(0, self.refresh)
            return
        t = self.ctrl.project.toolpath(it.data(0, Qt.UserRole))
        chosen = set(self.selected_ids()) if it.isSelected() else set()
        if t is not None and len(chosen) > 1:              # (the box of a selected row is that of all the selected ones)
            self._changing = True
            try:
                self._switch(chosen, it.checkState(0) == Qt.Checked)
            finally:
                self._changing = False
            QTimer.singleShot(0, self.refresh)
            return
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
        many = len(self.selected_ids()) > 1
        if many:
            m.addAction("Feeds and heights of the selected...", self.edit_several)
        m.addAction("Duplicate", self.duplicate)
        m.addAction("Delete", self.delete)
        m.addSeparator()
        if many:
            m.addAction("Switch the selected on", lambda: self._switch(set(self.selected_ids()), True))
            m.addAction("Switch the selected off", lambda: self._switch(set(self.selected_ids()), False))
            m.addSeparator()
        m.addAction("Select its vectors", self.select_vectors)
        self._group_menu(m.addMenu("Group"))
        m.addAction("Save G-code of the selected...", self.save_selected)
        m.addAction("Length of the selected...", lambda: self.window.toolpath_length("selected"))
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
        self._switch(set(self.ctrl.group_ids(g)), on)

    def _switch(self, ids: set[str], on: bool) -> None:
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

    def edit_several(self) -> None:
        """Feeds, spindle speed and safe Z of the selected toolpaths at once."""
        from .several import SeveralToolpathsDialog
        ids = set(self.selected_ids())
        chosen = [t for t in self.ctrl.project.toolpaths if t.id in ids]
        if chosen:
            SeveralToolpathsDialog(self.ctrl, chosen, self).exec()

    def move(self, d: int) -> None:
        from .several import shifted
        ids = self.selected_ids()
        listed = {it.data(0, Qt.UserRole) for it in self._rows()}
        if len(ids) == 1:
            self.ctrl.move_toolpath(ids[0], d, listed)
        elif ids:
            every = [t.id for t in self.ctrl.project.toolpaths]
            order = shifted([i for i in every if i in listed], set(ids), d)
            if order is not None:                          # (those of other sheets keep their places)
                go = iter(order)
                self.ctrl.set_toolpath_order([next(go) if i in listed else i for i in every])

    def recalculate(self) -> None:
        self.window.recalculate()

    def select_vectors(self) -> None:
        ids = self.selected_ids()
        if not ids:
            return
        chosen = [t for t in map(self.ctrl.project.toolpath, ids) if t is not None]
        self.ctrl.select(list(dict.fromkeys(o.id for t in chosen for o in self.ctrl.project.vectors_for(t, self.ctrl.sheet))))


class PropertiesPanel(DocPanel):
    """Numeric position / size of the selection, its layer and geometry info."""
    signals = ("selection_changed", "changed")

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
        lay.addStretch(1)
        self._bb: BBox | None = None
        self._connect(ctrl)
        self.refresh()

    def refresh(self) -> None:
        objs = self.ctrl.selected_objects()
        u = self.ctrl.units
        enabled = bool(objs)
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
        self.info.setText("<br>".join(tr(x) for x in lines))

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
