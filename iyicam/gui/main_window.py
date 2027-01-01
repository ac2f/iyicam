"""Main application window."""
from __future__ import annotations

import json
import math
import traceback
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QActionGroup, QDesktopServices, QGuiApplication, QImage, QKeySequence, QPainter
from PySide6.QtWidgets import (QApplication, QDialog, QDockWidget, QFrame, QHBoxLayout, QLabel, QMainWindow, QMenu,
                               QMessageBox, QProgressDialog, QPushButton, QScrollArea, QTabWidget, QToolBar, QToolButton,
                               QVBoxLayout)
from .wheelguard import QComboBox

from .. import __version__
from ..builtins.commands import SHAPE_ORDER
from ..cam.moves import PathStats, format_time
from ..core import clip
from ..core import vectorops
from ..core.document import Project, VectorObject, new_id
from ..core.geom import BBox, Transform
from ..i18n import tr
from ..core.params import Param
from ..core.picture import frame
from ..formats.cdr import CdrError, import_cdr
from ..formats.pdf import PdfError, import_pdf
from ..formats.report import ImportReport, run_importer
from . import menus, theme
from .busy import run_busy
from .canvas import Canvas
from .console import Console
from .cutorder_panel import CutOrderPanel, sequenced_toolpaths
from .colours import PaletteBar
from .controller import Controller
from .dialogs import (CommandDialog, CommandReportDialog, ExportDialog, ExportOptionsDialog, ImportDialog, LeftoverDialog,
                      MaterialDialog, NestingDialog, NewSheetsGroupDialog, PluginsDialog, PostEditorDialog, PreferencesDialog, StockDialog,
                      ToolDatabaseDialog, ToolpathDialog, buttons)
from ..nesting.parts import find_duplicates, squeeze_lines
from .files import open_file, save_file
from .forms import ParamForm
from .glyphs import OPERATIONS
from .icons import decorate, icon
from .looks import PICTURE_FILES, is_picture, picture_file
from .panels import LayersPanel, PropertiesPanel, SheetsPanel, ToolpathsPanel
from .posts import GlossaryDialog
from .shaping_panel import ShapingPanel
from .tabs import DocumentTabs
from .transform_panel import PAGES as TRANSFORM_PAGES, TransformPanel
from .tools import TOOLS

TOOL_KEYS = {"select": "S", "nodes": "N", "polyline": "P", "line": "L", "rectangle": "R", "circle": "C",
             "ellipse": "E", "polygon": "G", "star": "", "arc": "A", "text": "T", "measure": "M", "trim": "X",
             "start": "B"}
TOOL_LABELS = {"select": "Select / Transform", "nodes": "Edit Nodes", "polyline": "Polyline / Bezier",
               "line": "Line", "rectangle": "Rectangle", "circle": "Circle", "ellipse": "Ellipse",
               "polygon": "Polygon", "star": "Star", "arc": "Arc (3 points)", "text": "Text", "measure": "Measure",
               "trim": "Trim Vectors", "start": "Set Start Point"}


#: the commands with a line over them in their menu (between two groups of it)
SEPARATED = {SHAPE_ORDER[i + 1] for i, c in enumerate(SHAPE_ORDER) if c is None} | {
    "create.waste", "colour.copy", "order.forward", "edit.group", "edit.explode", "edit.doctor"}

#: menu items that went to another menu: old id -> new id (keys a person gave them go with them)
MOVED_ITEMS = {f"Vectors/Edit/{t}": f"Vectors/Shaping/{t}" for t in ("Offset", "Weld (Union)", "Subtract", "Intersect")}


class ElidedLabel(QLabel):
    """A line that ends with "..." where there is no more room for it; the whole of it in its tip."""

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setToolTip(text)

    def minimumSizeHint(self):
        h = super().minimumSizeHint()
        h.setWidth(40)
        return h

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        r = self.contentsRect().adjusted(2, 0, -8, 0)
        p.drawText(r, Qt.AlignVCenter | Qt.AlignLeft, self.fontMetrics().elidedText(self.text(), Qt.ElideRight, r.width()))


class MainWindow(QMainWindow):
    last_import_report: ImportReport | None = None

    def __init__(self, ctrl: Controller, plugin_manager=None):
        """``ctrl`` is the document of the first tab; every tab has a controller and a drawing of its own, and the
        panels show the one of the tab that is open. ``self.ctrl`` and ``self.canvas`` are those."""
        super().__init__()
        self.pm = plugin_manager
        self.setWindowTitle("iyiCAM")
        self.resize(1400, 900)
        self.setAcceptDrops(True)
        self.drawing_check = None              # (the window about the drawing that came in last, while it is open)
        self.closed_tabs: list[str] = []       # paths of the projects closed (the last one first): Ctrl+Shift+T
        self._themed: list[tuple[QAction, str]] = []     # tool bar actions and the icon each wears (follows the theme)
        self.tabs = DocumentTabs()
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.new_requested.connect(self.new_project)
        self.tabs.menu_requested.connect(self._tab_menu)
        self.setCentralWidget(self.tabs)
        self._attach(ctrl)
        self._build_docks(ctrl)
        self._build_toolbar()
        self._build_status()
        self.build_menus()
        self.tabs.currentChanged.connect(self._show_document)
        self._show_document()
        try:        # (a theme that follows the system changes with it)
            QGuiApplication.styleHints().colorSchemeChanged.connect(self._system_scheme_changed)
        except AttributeError:
            pass
        if ctrl.settings.window_state:
            try:
                self.restoreState(QByteArray.fromBase64(ctrl.settings.window_state.encode()))
            except Exception:
                pass
        if ctrl.settings.window_geometry:
            try:  # the size and place of the window, as it was closed (after the docks, which would change it)
                self.restoreGeometry(QByteArray.fromBase64(ctrl.settings.window_geometry.encode()))
            except Exception:
                pass
        for _, ext in list(ctrl.registry.gui_extensions):
            self._safe(ext, self)
        ctrl.registry.emit("gui_ready", self)

    # -- documents (tabs) ------------------------------------------------------------------------
    @property
    def canvas(self) -> Canvas:
        """The drawing of the tab that is open."""
        return self.tabs.currentWidget()

    @property
    def ctrl(self) -> Controller:
        """The document of the tab that is open."""
        return self.tabs.currentWidget().ctrl

    def documents(self) -> list[Controller]:
        return [cv.ctrl for cv in self.tabs.documents()]

    def _attach(self, ctrl: Controller) -> Canvas:
        """Put a document in a new tab (and make it the one that is open)."""
        canvas = Canvas(ctrl)
        canvas.context_menu_hook = self._canvas_menu
        ctrl.busy_parent = self
        ctrl.message.connect(lambda m: self.statusBar().showMessage(m, min(20000, 4000 + 80 * len(m))))   # (longer text, longer to read it)
        ctrl.command_result.connect(lambda payload, c=ctrl: QTimer.singleShot(0, lambda: self._show_report(c, *payload)))
        ctrl.repeatable.connect(lambda label, again: self._remember_repeat(("do", again), label))
        ctrl.changed.connect(lambda c=ctrl: self._doc_changed(c))
        for sig in (ctrl.selection_changed, ctrl.changed, ctrl.sheet_changed, ctrl.project_replaced):
            sig.connect(lambda *_, c=ctrl: c is self.ctrl and hasattr(self, "_sel_timer") and self._sel_timer.start())
        for sig in (ctrl.changed, ctrl.toolpaths_changed, ctrl.sheet_changed, ctrl.project_replaced):
            sig.connect(lambda *_, c=ctrl: setattr(c, "_recovery_due", True))     # (written aside at the next round)
        ctrl.toolpaths_changed.connect(lambda c=ctrl: c is self.ctrl and self._update_actions())
        ctrl.toolpaths_added.connect(lambda ids, c=ctrl: c is self.ctrl and self.show_new_toolpaths(ids))
        ctrl.project_replaced.connect(lambda c=ctrl: self._doc_changed(c))
        ctrl.units_changed.connect(lambda c=ctrl: self._units_changed(c))
        # (only the drawing that is shown tells the window about its tool, prompt and mouse)
        canvas.tool_changed.connect(lambda name, cv=canvas: cv is self.canvas and self._tool_changed(name))
        canvas.prompt.connect(lambda text, cv=canvas: cv is self.canvas and self.prompt.setText(text))
        canvas.cursor_moved.connect(lambda x, y, cv=canvas: cv is self.canvas and self._coords(x, y))
        canvas.snap_info.connect(lambda text, cv=canvas: cv is self.canvas and self.snap_label.setText(text))
        i = self.tabs.addTab(canvas, "")
        self._label(i)
        self.tabs.setCurrentIndex(i)
        return canvas

    def _index_of(self, ctrl: Controller) -> int:
        return next((i for i, cv in enumerate(self.tabs.documents()) if cv.ctrl is ctrl), -1)

    def _label(self, i: int) -> None:
        ctrl = self.tabs.widget(i).ctrl
        name = ctrl.title.replace("&", "&&")
        self.tabs.setTabText(i, f"{name} \u2022" if ctrl.dirty else name)
        self.tabs.setTabToolTip(i, str(ctrl.project.path) if ctrl.project.path else "Not saved yet")

    def _doc_changed(self, ctrl: Controller) -> None:
        i = self._index_of(ctrl)
        if i >= 0:
            self._label(i)
        if ctrl is self.ctrl:
            self._update_title()
            self._update_actions()

    def _update_actions(self) -> None:
        u = self.ctrl.undo_stack
        if hasattr(self, "quick"):
            self.quick["undo"].setEnabled(u.can_undo)
            self.quick["redo"].setEnabled(u.can_redo)
        if hasattr(self, "undo_action"):          # (the menu items too, at every change: not only when the Edit menu opens,
            self._update_undo()                   # or an item greyed out then stays dead for Ctrl+Z / Ctrl+Y afterwards)

    # -- look ---------------------------------------------------------------------------------------
    def set_theme(self, name: str) -> None:
        """Light, dark or the system's look for the whole program (kept in the settings)."""
        s = self.ctrl.settings
        s.theme = name if name in theme.THEMES else "system"
        theme.apply(QApplication.instance(), s.theme)
        self.apply_theme()
        try:
            s.save()
        except OSError:
            pass

    def apply_theme(self) -> None:
        """The icons and the drawings take the colours of the theme that is applied."""
        for action, name in self._themed:
            action.setIcon(icon(name))
        for a in self.menuBar().actions():
            if a.menu() is not None:
                decorate(a.menu())
        self.shaping_panel.themed()
        for cv in self.tabs.documents():
            cv._tp_cache = None
            cv.update()
        for name, a in getattr(self, "theme_actions", {}).items():
            a.setChecked(name == self.ctrl.settings.theme)

    def _system_scheme_changed(self, *_) -> None:
        if self.ctrl.settings.theme == "system":
            self.set_theme("system")

    def _units_changed(self, source: Controller) -> None:
        for c in self.documents():
            if c is not source:
                c.changed.emit()

    def _show_document(self, *_) -> None:
        """The tab that is open changed: the panels, the tool and the title follow it."""
        c, cv = self.ctrl, self.canvas
        for panel in (self.layers_panel, self.sheets_panel, self.props_panel, self.transform_panel, self.shaping_panel,
                      self.toolpaths_panel,
                      self.cutorder_panel, self.console):
            panel.bind(c)
        cv._tp_cache = None                    # (settings may have changed while another tab was open)
        cv.update()
        self._tool_changed(cv.tool.name)
        self.prompt.setText(cv.tool.prompt)
        self.sim_action.setChecked(cv.show_sim)
        if getattr(getattr(self, "sim_panel", None), "view", None) is not None:
            self.sim_panel.stop()                # (the simulation was of the project of the other tab)
        self._update_title()
        self._update_actions()
        self._show_selection_info()
        cv.setFocus()
        if self.drawing_check is not None:       # (it is about the drawing of its own tab)
            if self.drawing_check.ctrl in self.documents():
                self.drawing_check.setVisible(self.drawing_check.wanted and self.drawing_check.ctrl is c)
            else:
                self.drawing_check.close()

    def _new_tab(self) -> Controller:
        """A new tab with an empty project (the settings and the tools are shared with the others)."""
        first = self.ctrl
        c = Controller(first.registry, first.settings, first.tools)
        self._attach(c)
        return c

    def _blank_values(self) -> tuple[float, float, float]:
        p = [Param("width", "Width (X)", "length", 600.0, min=1.0), Param("height", "Height (Y)", "length", 400.0, min=1.0),
             Param("thickness", "Thickness", "length", 18.0, min=0.01)]
        v = {**{q.name: q.default for q in p}, **self.ctrl.settings.recall("new_project", p)}
        return v["width"], v["height"], v["thickness"]

    def _name_new(self, ctrl: Controller, base: str = "Untitled") -> None:
        """A project that was never saved is told from the others by a number: Untitled, Untitled 2, ..."""
        taken = {c.title for c in self.documents() if c is not ctrl}
        name, n = base, 1
        while name in taken:
            n += 1
            name = f"{base} {n}"
        ctrl.project.name = name
        self._doc_changed(ctrl)

    def activate(self, ctrl: Controller) -> None:
        i = self._index_of(ctrl)
        if i >= 0:
            self.tabs.setCurrentIndex(i)

    def tab_of_path(self, path) -> Controller | None:
        """The open document of this file, if there is one."""
        try:
            want = Path(path).resolve()
        except OSError:
            return None
        for c in self.documents():
            if c.project.path is not None:
                try:
                    if c.project.path.resolve() == want:
                        return c
                except OSError:
                    continue
        return None

    def close_tab(self, index: int | None = None) -> bool:
        """Close a tab (the open one without ``index``), asking first when it has changes. The last tab is
        emptied instead: there is always a project to draw on."""
        if index is None:
            index = self.tabs.currentIndex()
        if not 0 <= index < self.tabs.count():
            return False
        ctrl = self.tabs.widget(index).ctrl
        self.tabs.setCurrentIndex(index)
        if not self.confirm_discard(ctrl):
            return False
        self._drop_tab(index)
        return True

    def _drop_tab(self, index: int) -> None:
        """Close a tab without asking (who calls has asked)."""
        ctrl = self.tabs.widget(index).ctrl
        self._cancel_nesting(ctrl)                    # (its layout would go into whatever the tab shows next)
        from . import recovery
        recovery.drop(ctrl)                           # (closed on purpose: its unsaved copy goes)
        if ctrl.project.path is not None:
            self.closed_tabs.insert(0, str(ctrl.project.path))
            del self.closed_tabs[20:]
        if self.tabs.count() == 1:
            ctrl.new_project(*self._blank_values())
            self._name_new(ctrl)
            return
        canvas = self.tabs.widget(index)
        ctrl._recalc.stop()
        self.tabs.removeTab(index)
        canvas.setParent(None)
        canvas.deleteLater()

    def _close_tabs(self, ctrls: list[Controller]) -> bool:
        """Close these tabs with one question for all that have changes. A project that could not be saved (its name
        was not given) stays open, with the ones not closed yet."""
        keep = self.ctrl
        changed = [c for c in ctrls if c.dirty]
        if changed:
            names = "\n".join(f"• {c.title}" for c in changed[:15]) + ("\n…" if len(changed) > 15 else "")
            r = QMessageBox.question(self, "iyiCAM", f"Projects with changes that are not saved: {len(changed)}\n\n{names}\n\n"
                                                     "Save them before closing?",
                                     QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Save)
            if r == QMessageBox.Save:
                if not self._save_documents(changed):
                    return False
            elif r != QMessageBox.Discard:
                return False
        for c in ctrls:
            i = self._index_of(c)
            if i >= 0:
                self._drop_tab(i)
        self.activate(keep)                           # (the tab that was open, when it is still there)
        return True

    def close_all_tabs(self) -> bool:
        return self._close_tabs(self.documents())

    def close_saved_tabs(self) -> bool:
        """Close every tab without changes: nothing is asked and nothing is lost."""
        ctrls = [c for c in self.documents() if not c.dirty]
        if not ctrls:
            self.statusBar().showMessage("Every open project has changes that are not saved", 4000)
        return self._close_tabs(ctrls)

    def close_unsaved_tabs(self) -> bool:
        """Close every tab with changes (asking once whether to save them)."""
        ctrls = [c for c in self.documents() if c.dirty]
        if not ctrls:
            self.statusBar().showMessage("No open project has changes", 4000)
        return self._close_tabs(ctrls)

    def close_other_tabs(self, keep: int) -> None:
        keep_ctrl = self.tabs.widget(keep).ctrl
        for c in [c for c in self.documents() if c is not keep_ctrl]:
            i = self._index_of(c)
            if i < 0 or not self.close_tab(i):
                break
        self.activate(keep_ctrl)

    def reopen_closed_tab(self) -> None:
        while self.closed_tabs:
            path = self.closed_tabs.pop(0)
            if Path(path).is_file():
                self.open_project(path)
                return

    def duplicate_tab(self, index: int) -> None:
        """A copy of the project of a tab in a new tab (to try another layout or settings)."""
        from ..core.document import project_from_dict
        src = self.tabs.widget(index).ctrl
        c = self._new_tab()
        c.project = project_from_dict(src.project.to_dict())
        c.project.calc_cache = src.kept_toolpaths()          # (the toolpaths as they were calculated)
        c.project.metadata.pop("gcode_folder", None)         # (the copy has saved none)
        c._replace(c.project)
        c.dirty = True
        self._name_new(c, f"{src.title} copy")

    def next_tab(self, step: int = 1) -> None:
        n = self.tabs.count()
        if n > 1:
            self.tabs.setCurrentIndex((self.tabs.currentIndex() + step) % n)

    def _tab_menu(self, index: int, pos) -> None:
        if index < 0:
            return
        m = QMenu(self)
        ctrl = self.tabs.widget(index).ctrl
        self._act(m, "Close", lambda: self.close_tab(index))
        a = self._act(m, "Close Other Tabs", lambda: self.close_other_tabs(index))
        a.setEnabled(self.tabs.count() > 1)
        n_changed = sum(c.dirty for c in self.documents())
        a = self._act(m, "Close All Saved", self.close_saved_tabs)
        a.setEnabled(n_changed < self.tabs.count())
        a = self._act(m, "Close All Unsaved...", self.close_unsaved_tabs)
        a.setEnabled(n_changed > 0)
        self._act(m, "Close All", self.close_all_tabs)
        m.addSeparator()
        a = self._act(m, "Save", lambda: self.save_project(ctrl))
        a.setEnabled(ctrl.dirty)
        a = self._act(m, "Save A&ll", self.save_all)
        a.setEnabled(n_changed > 0)
        m.addSeparator()
        self._act(m, "Duplicate as New Tab", lambda: self.duplicate_tab(index))
        a = self._act(m, "Copy File Path", lambda: QApplication.clipboard().setText(str(ctrl.project.path)))
        a.setEnabled(ctrl.project.path is not None)
        a = self._act(m, "Open the Last G-code Folder", lambda: self.open_gcode_folder(ctrl))
        a.setEnabled(bool(ctrl.project.metadata.get("gcode_folder")))
        menus.show_menu(m, pos)

    def dragEnterEvent(self, ev) -> None:
        if ev.mimeData().hasUrls():
            ev.acceptProposedAction()

    def dropEvent(self, ev) -> None:
        """Files dropped on the window: projects open in tabs, drawings are imported into the open one."""
        for url in ev.mimeData().urls():
            f = url.toLocalFile()
            if f.lower().endswith(".icam"):
                self._safe(self.open_project, f)
            elif f and (self.ctrl.registry.importer_for(Path(f).suffix) is not None or is_picture(f)):
                self._safe(self.import_vectors, f)
        ev.acceptProposedAction()

    # -- layout ------------------------------------------------------------------------------------
    def _build_docks(self, c: Controller) -> None:
        self.layers_panel = LayersPanel(c)
        self.sheets_panel = SheetsPanel(c)
        tabs = QTabWidget()
        tabs.addTab(self.layers_panel, "Layers")
        tabs.addTab(self.sheets_panel, "Sheets")
        self.project_dock = self._dock("Project", tabs, Qt.LeftDockWidgetArea)
        from .veclib_panel import VectorLibraryPanel
        self.library_panel = VectorLibraryPanel(self)
        self.library_dock = self._dock("Vector Library", self.library_panel, Qt.LeftDockWidgetArea, scroll=True)
        self.tabifyDockWidget(self.project_dock, self.library_dock)
        self.project_dock.raise_()
        self.props_panel = PropertiesPanel(c)
        self.props_dock = self._dock("Selection", self.props_panel, Qt.LeftDockWidgetArea, scroll=True)
        self.transform_panel = TransformPanel(c)
        self.transform_panel.transformed.connect(lambda label, again: self._remember_repeat(("do", again), label))
        self.transform_dock = self._dock("Transform", self.transform_panel, Qt.LeftDockWidgetArea, scroll=True)
        self.tabifyDockWidget(self.props_dock, self.transform_dock)
        self.shaping_panel = ShapingPanel(c, lambda cmd: self.run_command(cmd))
        self.shaping_dock = self._dock("Shaping", self.shaping_panel, Qt.LeftDockWidgetArea, scroll=True)
        self.tabifyDockWidget(self.transform_dock, self.shaping_dock)
        self.transform_dock.raise_()
        self.toolpaths_panel = ToolpathsPanel(c, self)
        self.toolpaths_dock = self._dock("Toolpaths", self.toolpaths_panel, Qt.RightDockWidgetArea)
        self.cutorder_panel = CutOrderPanel(c, self)
        self.cutorder_dock = self._dock("Cut Order", self.cutorder_panel, Qt.RightDockWidgetArea)
        self.tabifyDockWidget(self.toolpaths_dock, self.cutorder_dock)
        from .simpanel import SimPanel
        self.sim_panel = SimPanel(self)
        self.sim_dock = self._dock("Simulation", self.sim_panel, Qt.RightDockWidgetArea)
        self.tabifyDockWidget(self.toolpaths_dock, self.sim_dock)
        self.sim_dock.visibilityChanged.connect(self._sim_dock_shown)
        self.toolpaths_dock.raise_()
        self.console = Console(c, self)
        self.console_dock = self._dock("Python Console", self.console, Qt.BottomDockWidgetArea)
        self.console_dock.hide()
        self.resizeDocks([self.project_dock, self.toolpaths_dock], [270, 340], Qt.Horizontal)

    def _dock(self, title: str, widget, area, scroll: bool = False) -> QDockWidget:
        """A dock of ``widget``; with ``scroll`` the widget scrolls inside it when the dock is made lower than it, so the
        dock beside it (the Layers above the Selection) can be made as high as one likes."""
        d = QDockWidget(title, self)
        d.setObjectName(title.replace(" ", "_"))
        if scroll:
            sa = QScrollArea()
            sa.setWidgetResizable(True)
            sa.setFrameShape(QFrame.NoFrame)
            sa.setWidget(widget)
            sa.setMinimumHeight(60)
            widget = sa
        d.setWidget(widget)
        self.addDockWidget(area, d)
        return d

    def _build_toolbar(self) -> None:
        top = QToolBar("Main")
        top.setObjectName("MainToolbar")
        top.setMovable(False)
        top.setIconSize(QSize(22, 22))
        self.addToolBar(Qt.TopToolBarArea, top)
        self.quick: dict[str, QAction] = {}

        def quick(name: str, text: str, slot, tip: str = "") -> QAction:
            a = QAction(icon(name), text, self)
            a.setToolTip(f"{text} ({tip})" if tip else text)
            a.triggered.connect(lambda checked=False: self._safe(slot))
            top.addAction(a)
            self._themed.append((a, name))
            self.quick[name] = a
            return a

        quick("new", "New project", self.new_project, "Ctrl+N")
        quick("open", "Open project", self.open_project, "Ctrl+O")
        quick("save", "Save project", self.save_project, "Ctrl+S")
        top.addSeparator()
        quick("undo", "Undo", lambda: self.ctrl.undo(), "Ctrl+Z")
        quick("redo", "Redo", lambda: self.ctrl.redo(), "Ctrl+Y")
        top.addSeparator()
        quick("fit", "Zoom to the whole sheet", lambda: self.canvas.zoom_extents(), "F")
        top.addSeparator()
        quick("nest", "Nest parts", self.nest, "Ctrl+Shift+N")
        tp = quick("toolpath", "New toolpath", lambda: None)
        self._toolpath_menu = QMenu(self)
        tp.setMenu(self._toolpath_menu)
        quick("material", "Material and heights: thickness, Z zero, safe Z, home", self.material_setup, "Ctrl+Shift+M")
        quick("cutorder", "Cut order, directions and start points", self.cut_order, "Ctrl+Alt+O")
        quick("recalculate", "Recalculate toolpaths", self.recalculate, "F5")
        quick("simulate", "Simulate", self.simulate, "F6")
        quick("gcode", "Save G-code", self.export_gcode, "Ctrl+Shift+E")
        button = top.widgetForAction(tp)
        if isinstance(button, QToolButton):
            button.setPopupMode(QToolButton.InstantPopup)

        tb = QToolBar("Drawing")
        tb.setObjectName("DrawingToolbar")
        tb.setOrientation(Qt.Vertical)
        self.addToolBar(Qt.LeftToolBarArea, tb)
        self.tool_group = QActionGroup(self)
        self.tool_actions: dict[str, QAction] = {}
        for name, cls in TOOLS.items():
            a = QAction(icon(name), TOOL_LABELS.get(name, name.title()), self)
            self._themed.append((a, name))
            a.setCheckable(True)
            key = TOOL_KEYS.get(name)
            if key:
                a.setShortcut(QKeySequence(key))
                a.setToolTip(f"{a.text()} ({key})")
            a.triggered.connect(lambda checked=False, n=name: self.set_tool(n))
            self.tool_group.addAction(a)
            tb.addAction(a)
            self.tool_actions[name] = a
            if name in ("nodes", "text"):
                tb.addSeparator()
        self.tool_actions["select"].setChecked(True)

        self.palette_tools = QToolBar("Colour Palette")
        self.palette_tools.setObjectName("PaletteToolbar")
        self.palette_tools.setMovable(False)
        self.palette_bar = PaletteBar(self.fill_with, self.outline_with)
        self.palette_tools.addWidget(self.palette_bar)
        self.addToolBar(Qt.RightToolBarArea, self.palette_tools)

    def _colour_command(self, cid: str, values: dict) -> None:
        cmd = self.ctrl.registry.commands.get(cid)
        if not self.ctrl.selected_objects():
            self.statusBar().showMessage(tr("Select the vectors to colour first"), 4000)
        elif cmd is not None and self.ctrl.run_command(cmd, values):
            self._remember_repeat(("cmd", cid, dict(values)), cmd.label.rstrip("."))

    def fill_with(self, colour: str | None) -> None:
        """The selection filled with a colour of the palette (None: no fill)."""
        self._colour_command("colour.fill", {"kind": "colour", "colour": colour} if colour else {"kind": "none"})

    def outline_with(self, colour: str) -> None:
        """The outline of the selection in a colour of the palette ("none": no outline); its width stays."""
        width = next((o.stroke_width for o in self.ctrl.selected_objects() if o.stroke_width), 0.0)
        self._colour_command("colour.line", {"line": "none"} if colour == "none" else
                             {"line": "own", "colour": colour, "width": width})

    # (setting, menu text, key, what it does)
    SNAP_OPTIONS = (
        ("snap_grid", "Snap to &Grid", "F7", "Snap to the grid (F7): coordinates are exactly on it"),
        ("snap_objects", "Snap to &Vectors", "F8", "Snap to nodes, middles, centres, crossings and the sheet (F8)"),
        ("snap_align", "Snap to &Alignments", "Shift+F8",
         "Snap level with a node, same X or same Y, with a dotted line (Shift+F8)"),
        ("snap_edges", "Snap to &Edges", "Shift+F7", "Snap to any point on a vector, not only to its special points "
                                                    "(Shift+F7)"),
    )
    SNAP_BUTTONS = {"snap_grid": "Grid", "snap_objects": "Vectors", "snap_align": "Level", "snap_edges": "Edges"}

    def _build_status(self) -> None:
        self.coords = QLabel()
        self.coords.setMinimumWidth(220)
        self.prompt = ElidedLabel()
        self.snap_label = QLabel()
        self.snap_label.setMinimumWidth(190)
        self.statusBar().addWidget(self.prompt, 1)
        self.sel_info = QLabel()
        self.sel_info.setToolTip("The vectors selected: how many, their contours (holes and inner pieces count) and the "
                                 "size of the box around them; and how many vectors the sheet has")
        self.statusBar().addPermanentWidget(self.sel_info)
        self._sel_timer = QTimer(self)
        self._sel_timer.setSingleShot(True)
        self._sel_timer.setInterval(60)
        self._sel_timer.timeout.connect(self._show_selection_info)
        self.statusBar().addPermanentWidget(self.snap_label)
        self.snap_buttons = {}
        s = self.ctrl.settings
        for key, _label, _shortcut, tip in self.SNAP_OPTIONS:
            b = QToolButton()
            b.setText(self.SNAP_BUTTONS[key])
            b.setCheckable(True)
            b.setChecked(bool(getattr(s, key)))
            b.setAutoRaise(True)
            b.setToolTip(tip + f". Reach: {s.snap_radius:g} pixels (Edit > Preferences); Alt while dragging: no snapping")
            b.toggled.connect(lambda v, k=key: self.set_snap(k, v))
            self.statusBar().addPermanentWidget(b)
            self.snap_buttons[key] = b
        self.statusBar().addPermanentWidget(self.coords)
        self.agent_button = QToolButton()
        self.agent_button.setAutoRaise(True)
        self.agent_button.clicked.connect(self.share_settings)
        self.agent_button.hide()
        self.statusBar().addPermanentWidget(self.agent_button)
        self._agent_timer = QTimer(self)
        self._agent_timer.timeout.connect(self._show_agent_state)
        self._agent_timer.start(5000)
        QTimer.singleShot(1500, self._show_agent_state)

    def _show_agent_state(self) -> None:
        """The agent of the web app in the status bar: whether it runs and is connected (a click opens its settings).
        Shown once it is set up or runs."""
        try:
            from ..share import config, svcrun
            from .share_settings import describe
            a = config.load()["agent"]
            if not (a.get("server_url") and a.get("key")) and svcrun.running_pid("agent") is None:
                self.agent_button.hide()
                return
            colour, head, detail = describe("agent")
        except Exception:                    # noqa: BLE001  (a status line never breaks the window)
            self.agent_button.hide()
            return
        self.agent_button.setText("● " + tr(f"Agent: {head}"))
        self.agent_button.setStyleSheet(f"QToolButton {{ color: {colour}; }}")
        self.agent_button.setToolTip((detail + "\n" if detail else "") + "Click: Edit > Server and Agent")
        self.agent_button.show()

    def _show_selection_info(self) -> None:
        """In the status bar, always to be seen: how many vectors are selected, their contours (closed, open) and the size
        of the box around them; with nothing selected, how many vectors the sheet has."""
        if not hasattr(self, "sel_info") or self.tabs.currentWidget() is None:
            return
        c = self.ctrl
        u = c.units
        objs = c.selected_objects()
        total = len(c.sheet.vectors) if c.sheet is not None else 0
        if not objs:
            self.sel_info.setText(tr("Nothing selected · {0} vector(s) on the sheet").format(total))
            return
        conts = [k for o in objs for k in o.contours]
        opened = sum(1 for k in conts if not k.closed)
        bb = BBox()
        for o in objs:
            bb = bb.union(o.bbox())
        text = tr("{0} of {1} vector(s) selected").format(len(objs), total)
        if len(conts) != len(objs) or opened:
            text += " · " + tr("{0} contour(s)").format(len(conts)) + (" (" + tr("{0} open").format(opened) + ")" if opened else "")
        text += f" · {u.fmt(bb.width)} × {u.fmt(bb.height)}"
        self.sel_info.setText(text)

    def set_snap(self, key: str, value: bool) -> None:
        """One of the snap options (the View menu, the buttons of the status bar and the preferences keep to each
        other)."""
        self._toggle(key, bool(value))
        self.sync_snap()

    NUDGE_PRESETS = (0.1, 1.0, 10.0)

    def _edit_options(self, menu: QMenu) -> None:
        """Vectors > Edit: the resize handles on or off, and the step of the arrow keys."""
        s = self.ctrl.settings
        menu.addSeparator()
        self.handles_action = self._act(menu, "Resize &Handles (Mouse)", self.set_resize_handles, None, True,
                                        s.resize_handles)
        self.handles_action.setToolTip("On: the handles round a selection scale and rotate it with the mouse. Off: a "
                                       "selection is only dragged, from anywhere inside it (the Transform panel still scales)")
        sub = menu.addMenu("&Arrow Key Step")
        group = QActionGroup(self)
        self.nudge_actions = {}
        self.nudge_actions["auto"] = self._act(sub, "&Automatic (follows the zoom)", lambda _on=True: self.set_nudge("auto"),
                                               None, True)
        sub.addSeparator()
        for mm in self.NUDGE_PRESETS:
            self.nudge_actions[mm] = self._act(sub, f"{mm:g} mm", lambda _on=True, v=mm: self.set_nudge("fixed", v), None, True)
        self.nudge_actions["custom"] = self._act(sub, "&Custom...", lambda _on=True: self._custom_nudge(), None, True)
        for a in self.nudge_actions.values():
            group.addAction(a)
        self.sync_edit_options()

    def set_resize_handles(self, on: bool) -> None:
        self.ctrl.settings.resize_handles = bool(on)
        self.ctrl.settings.save()
        self.canvas.update()
        self.statusBar().showMessage("Resize handles " + ("on" if on else "off: drag a selection from anywhere inside it"),
                                     5000)

    def set_nudge(self, mode: str, step: float | None = None) -> None:
        s = self.ctrl.settings
        s.nudge_mode = mode
        if step is not None:
            s.nudge_step = float(step)
        s.save()
        self.sync_edit_options()
        self.statusBar().showMessage("Arrow keys: " + ("automatic step (about 10 pixels, a round number)" if mode == "auto"
                                                       else f"{self.ctrl.units.fmt(s.nudge_step)} per press"), 5000)

    def _custom_nudge(self) -> None:
        from PySide6.QtWidgets import QInputDialog
        s, u = self.ctrl.settings, self.ctrl.units
        v, ok = QInputDialog.getDouble(self, "Arrow Key Step", f"Step ({u.name}):", u.to_display(s.nudge_step),
                                       0.001, 10000.0, 3)
        if ok and v > 0:
            self.set_nudge("fixed", u.from_display(v))
        else:
            self.sync_edit_options()

    def sync_edit_options(self) -> None:
        s = self.ctrl.settings
        if getattr(self, "handles_action", None) is not None and self.handles_action.isChecked() != s.resize_handles:
            self.handles_action.setChecked(s.resize_handles)
        acts = getattr(self, "nudge_actions", None)
        if not acts:
            return
        if s.nudge_mode != "fixed":
            key = "auto"
        else:
            key = next((mm for mm in self.NUDGE_PRESETS if abs(mm - s.nudge_step) < 1e-9), "custom")
        acts[key].setChecked(True)
        acts["custom"].setText("&Custom..." if key != "custom" else f"&Custom ({self.ctrl.units.fmt(s.nudge_step)})...")

    def sync_snap(self) -> None:
        s = self.ctrl.settings
        for key, a in getattr(self, "snap_actions", {}).items():
            if a.isChecked() != bool(getattr(s, key)):
                a.setChecked(bool(getattr(s, key)))
        for key, b in getattr(self, "snap_buttons", {}).items():
            if b.isChecked() != bool(getattr(s, key)):
                b.blockSignals(True)
                b.setChecked(bool(getattr(s, key)))
                b.blockSignals(False)
            b.setToolTip(b.toolTip().split(". Reach:")[0] + f". Reach: {s.snap_radius:g} pixels (Edit > Preferences); "
                         "Alt while dragging: no snapping")

    def _coords(self, x: float, y: float) -> None:
        u = self.ctrl.units
        self.coords.setText(f"X {u.to_display(x):.{u.decimals}f}   Y {u.to_display(y):.{u.decimals}f}{u.suffix}")

    def _tool_changed(self, name: str) -> None:
        a = self.tool_actions.get(name)
        if a is not None and not a.isChecked():
            a.setChecked(True)

    def set_tool(self, name: str) -> None:
        self.canvas.set_tool(TOOLS[name](self.canvas))

    # -- menus --------------------------------------------------------------------------------------
    def _act(self, menu: QMenu, text: str, slot, shortcut=None, checkable=False, checked=False) -> QAction:
        a = menu.addAction(text)
        a.triggered.connect(lambda checked_=False: self._safe(slot) if not checkable else self._safe(slot, checked_))
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        if checkable:
            a.setCheckable(True)
            a.setChecked(checked)
        return a

    def build_menus(self) -> None:
        mb = self.menuBar()
        mb.clear()
        c = self.ctrl            # (only for what every tab shares: the settings and the registry)
        s = c.settings
        m = mb.addMenu("&File")
        self._act(m, "&New...", self.new_project, QKeySequence.New)
        self._act(m, "&Open...", self.open_project, QKeySequence.Open)
        self.recent_menu = m.addMenu("Open &Recent")
        self.recent_menu.aboutToShow.connect(self._fill_recent)
        self._act(m, "Re&open Closed Tab", self.reopen_closed_tab, "Ctrl+Shift+T")
        m.addSeparator()
        self._act(m, "&Save", self.save_project, QKeySequence.Save)
        self._act(m, "Save &As...", self.save_project_as, QKeySequence.SaveAs)
        self._act(m, "Save A&ll", self.save_all)
        m.addSeparator()
        self._act(m, "&Close Tab", self.close_tab, QKeySequence.Close)
        self._act(m, "Close All Saved", self.close_saved_tabs)
        self._act(m, "Close All Unsaved...", self.close_unsaved_tabs)
        self._act(m, "Close All", self.close_all_tabs)
        m.addSeparator()
        self._act(m, "&Import Vectors...", self.import_vectors, "Ctrl+I")
        self._act(m, "Place Pic&ture...", self.place_picture)
        self._act(m, "&Export Vectors...", self.export_vectors)
        m.addSeparator()
        self._act(m, "Save &G-code...", self.export_gcode, "Ctrl+Shift+E")
        self._act(m, "Open the Last G-code &Folder", self.open_gcode_folder)
        self._act(m, "Open G-code (&Backplot)...", self.open_gcode)
        self._act(m, "Job &Report...", self.job_report)
        self._act(m, "Export &Image...", self.export_image)
        m.addSeparator()
        self._act(m, "&Quit", self.close, QKeySequence.Quit)

        m = mb.addMenu("&Edit")
        self.undo_action = self._act(m, "&Undo", lambda: self.ctrl.undo(), QKeySequence.Undo)
        self.redo_action = self._act(m, "&Redo", lambda: self.ctrl.redo(), QKeySequence.Redo)
        self.redo_action.setShortcuts([QKeySequence("Ctrl+Y"), QKeySequence("Ctrl+Shift+Z")])   # (both, as in CorelDRAW, on every system)
        self.repeat_action = self._act(m, "Re&peat", self.repeat_last, "Ctrl+R")
        self.repeat_action.setToolTip("Do the last action again (the same values, on what is selected now), as Ctrl+R in CorelDRAW")
        m.aboutToShow.connect(self._update_undo)
        m.addSeparator()
        self._act(m, "&Delete", self.delete, QKeySequence.Delete)
        self._act(m, "D&uplicate", self.duplicate, "Ctrl+D")
        self._act(m, "Cu&t", self.cut, QKeySequence.Cut)
        self._act(m, "&Copy", self.copy, QKeySequence.Copy)
        self._act(m, "&Paste", self.paste, QKeySequence.Paste)
        m.addSeparator()
        self._command_menus(m, "Edit")
        m.addSeparator()
        self._act(m, "&Preferences...", lambda: PreferencesDialog(self.ctrl, self).exec())
        self._act(m, "Server and &Agent...", self.share_settings)
        self._act(m, "&Keyboard Shortcuts...", self.edit_shortcuts)

        m = mb.addMenu("&View")
        self._act(m, "Zoom &Extents", lambda: self.canvas.zoom_extents(), "F")
        self._act(m, "Zoom &Selection", lambda: self.canvas.zoom_selection(), "Shift+F")
        m.addSeparator()
        self.colours_action = self._act(m, "Show &Colours and Pictures", lambda v: self._toggle("show_colours", v), "Shift+F9",
                                        True, s.show_colours)
        self.colours_action.setToolTip("The fills, the line colours and widths and the pictures of the drawing. Off: outlines "
                                       "only, in the colour of their layer (the wireframe view of CorelDRAW)")
        self._act(m, "Show &Toolpaths", lambda v: self._toggle("show_toolpaths", v), None, True, s.show_toolpaths)
        self._act(m, "Show Tool &Width", lambda v: self._toggle("show_tool_width", v), None, True, s.show_tool_width)
        self.solid_action = self._act(m, "Draw Toolpaths So&lid", lambda v: self._toggle("solid_toolpaths", v), "Ctrl+Shift+L",
                                      True, s.solid_toolpaths)
        self.solid_action.setToolTip("Show what the tool cuts, as wide as the tool and shaded by depth (light near the "
                                     "surface, the full colour at the bottom), as ArtCAM draws a toolpath solid")
        self.view_actions = {}
        for key, label in (("show_directions", "Show &Directions"), ("show_cut_order", "Show Cut &Order"),
                           ("show_route", "Show &Route Between Cuts"), ("show_starts", "Show &Start Points")):
            self.view_actions[key] = self._act(m, label, lambda v, k=key: self.set_view(k, v), None, True,
                                               getattr(s, key))
        self.sim_action = self._act(m, "Show Si&mulation", self._toggle_sim, None, True, self.canvas.show_sim)
        self._act(m, "Toolpaths of This Sheet &Only", self._toggle_sheet_only, None, True, s.toolpaths_of_sheet_only)
        m.addSeparator()
        self._act(m, "Clear &Guides", lambda: self.canvas.clear_guides())
        m.addSeparator()
        self.snap_actions = {}
        for key, label, shortcut, _tip in self.SNAP_OPTIONS:
            self.snap_actions[key] = self._act(m, label, lambda v, k=key: self.set_snap(k, v), shortcut, True,
                                               getattr(s, key))
        m.addSeparator()
        for d in (self.project_dock, self.library_dock, self.props_dock, self.transform_dock, self.shaping_dock, self.toolpaths_dock, self.cutorder_dock,
                  self.sim_dock, self.console_dock):
            m.addAction(d.toggleViewAction())
        m.addAction(self.palette_tools.toggleViewAction())

        tm = m.addMenu("&Appearance")
        group = QActionGroup(self)
        self.theme_actions = {}
        for name, label in (("system", "Follow the &System"), ("light", "&Light"), ("dark", "&Dark")):
            a = self._act(tm, label, lambda n=name: self.set_theme(n), None, True, s.theme == name)
            group.addAction(a)
            self.theme_actions[name] = a

        m = mb.addMenu("&Draw")
        for name, a in self.tool_actions.items():
            m.addAction(a)

        m = mb.addMenu("&Vectors")
        self._act(m, "Vector &Library", self.show_library)
        self._act(m, "Keep Selection in the Li&brary...", lambda: self.library_panel._safe(self.library_panel.add_selection))
        m.addSeparator()
        self._act(m, "Trace &Bitmap...", self.trace_bitmap)
        self._act(m, "Text on &Curve...", self.text_on_curve)
        sp = m.addMenu("&Start Points")
        sp.addAction(self.tool_actions["start"])
        sp.addSeparator()
        self._start_items(sp, keys=True)
        sp.addSeparator()
        self._act(sp, "Smart &Start Points...", self.start_points)
        m.addSeparator()
        subs = self._command_menus(m, "Vectors")
        if "/Transform" in subs:
            self._transform_panel_actions(subs["/Transform"])
        self._edit_options(subs.get("/Edit") or m.addMenu("Edit"))

        m = mb.addMenu("&Toolpaths")
        new = m.addMenu("&New Toolpath")
        self._operation_items(new)
        self._act(m, "Toolpath &Packages...", self.manage_packages)
        self._act(m, "Save Selected Toolpaths as a Pac&kage...", self.save_package)
        self.use_package_menu = m.addMenu("&Use a Package")
        self.use_package_menu.aboutToShow.connect(lambda: self._fill_packages(self.use_package_menu))
        self._act(m, "&Recalculate All", self.recalculate, "F5")
        self._act(m, "Cut &Order...", self.cut_order, "Ctrl+Alt+O")
        a = self._act(m, "&Draw the Cut Order", self.draw_cut_order, "O")
        a.setToolTip("Hold the button and draw a line over the cuts: they are numbered in the order the line crosses them, from "
                     "the number you give (type it, or on the Cut Order panel). Enter applies")
        self.inner_first_action = self._act(m, "Cut &Inner Pieces of All Parts First", self.toggle_inner_first, None, True,
                                            c.inner_first())
        self.inner_first_action.setToolTip("Cut the holes and inner pieces of all parts first, then the outlines, "
                                           "each in the order of the cut order strategy (the toolpaths of this project; "
                                           "new toolpaths start as Preferences says)")
        m.aboutToShow.connect(lambda: self.inner_first_action.setChecked(self.ctrl.inner_first()))
        m.addSeparator()
        self._act(m, "&Material Setup...", self.material_setup, "Ctrl+Shift+M")
        self._act(m, "&Tool Database...", lambda: ToolDatabaseDialog(self.ctrl, self).exec())
        m.addSeparator()
        self._act(m, "&Simulate", self.simulate, "F6")
        self._act(m, "Clear Simulation", self.clear_simulation)
        self._act(m, "Clear G-code Backplot", self.clear_backplot)
        self._act(m, "Removed &Material (Volume)...", self.removed_material)
        self._act(m, "Toolpath &Length...", self.toolpath_length)
        m.addSeparator()
        self._act(m, "Save Toolpath &Template...", self.save_toolpath_template)
        self._act(m, "Load Toolpath Template...", self.load_toolpath_template)
        m.addSeparator()
        self._act(m, "Save &G-code...", self.export_gcode)
        self._act(m, "&Post-processors...", lambda: PostEditorDialog(self.ctrl, self).exec())

        m = mb.addMenu("&Nesting")
        self._act(m, "&Nest Parts...", self.nest, "Ctrl+Shift+N")
        m.addSeparator()
        self._act(m, "&Stock of Plates...", lambda: StockDialog(self.ctrl, self).exec())
        self._act(m, "Add Selected Vectors to Stock", self.stock_from_selection)
        self._act(m, "Add &Leftover of Current Sheet to Stock...", self.leftover_to_stock)
        m.addSeparator()
        self._act(m, "Set Sheet &Outline from Selected Vectors", self.sheet_outline_from_selection)
        self._act(m, "&Clear Sheet Outline", lambda: self.ctrl.set_sheet_outline(None))

        m = mb.addMenu("&Plugins")
        if self.pm is not None:
            self._act(m, "Plugin &Manager...", lambda: PluginsDialog(self.ctrl, self.pm, self).exec())
        self._act(m, "Python &Console", lambda: self.console_dock.setVisible(not self.console_dock.isVisible()),
                  "Ctrl+`")
        m.addSeparator()
        self._command_menus(m, "Plugins")
        for top in sorted({cmd.menu.split("/")[0] for cmd in c.registry.commands.values()}
                          - {"Edit", "Vectors", "Plugins"}):
            self._command_menus(mb.addMenu(top), top)

        self.window_menu = mb.addMenu("&Window")
        self.window_menu.aboutToShow.connect(self._fill_window_menu)

        self._fill_toolpath_menu()

        m = mb.addMenu("&Help")
        self._act(m, "&Keyboard Shortcuts", self.shortcuts_help)
        self._act(m, "&G-code Words (I J K ...)...", lambda: GlossaryDialog(self).exec())
        self._act(m, "Licence and disclaimer", self.show_legal)
        self._act(m, "&About iyiCAM", self.about)
        self._apply_shortcuts()
        for a in mb.actions():
            if a.menu() is not None:
                decorate(a.menu())

    # -- keyboard shortcuts and Repeat (Ctrl+R) -------------------------------------------------------------------------
    #: what Repeat does not do again (it would undo / redo, or only open a window or a panel)
    #: (Copy changes nothing: copied and pasted, it is the paste that is done again; the functions tell what they did themselves)
    NOT_REPEATED = ("Edit/Undo", "Edit/Redo", "Edit/Repeat", "Edit/Copy", "Edit/Cut", "Edit/Paste", "Edit/Delete", "Edit/Duplicate", "Edit/Preferences", "Edit/Server and Agent", "Edit/Keyboard Shortcuts", "Vectors/Vector Library")
    REPEATED_MENUS = ("Edit", "Vectors")

    def _apply_shortcuts(self) -> None:
        """Every menu item gets its id; the program's keys are noted and the person's put over them; the items of the Edit
        and Vectors menus tell Repeat that they ran."""
        from . import shortcuts
        self.shortcut_actions = shortcuts.collect(self.menuBar())
        self.shortcut_defaults = {aid: shortcuts.keys_of(a) for aid, a in self.shortcut_actions.items()}
        kept = self.ctrl.settings.shortcuts
        for old, new in MOVED_ITEMS.items():             # (keys the person gave an item that is in another menu now)
            if isinstance(kept, dict) and old in kept and old not in self.shortcut_actions:
                kept.setdefault(new, kept.pop(old))
        shortcuts.apply(self.shortcut_actions, self.shortcut_defaults, kept)
        for aid, a in self.shortcut_actions.items():
            if (aid.split("/")[0] in self.REPEATED_MENUS and aid not in self.NOT_REPEATED and not a.isCheckable()
                    and not aid.endswith(" Panel") and a.property("iyicam_command") is None):
                a.triggered.connect(lambda checked=False, i=aid: self._remember_repeat(("action", i), i.split("/")[-1]))

    def share_settings(self) -> None:
        """Edit > Server and Agent: the agent and the server of the web app, their folders and their services."""
        from .share_settings import ShareSettingsDialog
        ShareSettingsDialog(self.ctrl, self).exec()

    def edit_shortcuts(self) -> None:
        from .shortcuts import ShortcutsDialog
        s = self.ctrl.settings
        dlg = ShortcutsDialog(self.shortcut_actions, self.shortcut_defaults, s.shortcuts, self)
        if not dlg.exec():
            return
        kept = {k: v for k, v in (s.shortcuts or {}).items() if k not in self.shortcut_actions}   # (items of plugins that are off now)
        s.shortcuts = {**kept, **dlg.overrides()}
        try:
            s.save()
        except OSError:
            pass
        from . import shortcuts
        shortcuts.apply(self.shortcut_actions, self.shortcut_defaults, s.shortcuts)

    def _remember_repeat(self, what: tuple, label: str) -> None:
        self._repeat = what
        if hasattr(self, "repeat_action"):
            try:
                self.repeat_action.setText(f"Re&peat {label}")
            except RuntimeError:                           # (the menus were built again meanwhile)
                pass

    def repeat_last(self) -> None:
        """Ctrl+R: the last command again with the same values (no window), the last transform of the panel, or the last
        action of the Edit and Vectors menus, on what is selected now."""
        what = getattr(self, "_repeat", None)
        if what is None:
            self.statusBar().showMessage("Nothing to repeat yet", 3000)
            return
        kind = what[0]
        if kind == "cmd":
            cmd = self.ctrl.registry.commands.get(what[1])
            if cmd is not None:
                n = len([o for o in self.ctrl.selected_objects() if self.ctrl.editable(o)])
                if n < cmd.min_selection:
                    self.statusBar().showMessage(tr("Repeat {0}: select at least {1} vector(s) first").format(
                        tr(cmd.label.rstrip(".")), cmd.min_selection), 5000)
                    return
                self.ctrl.run_command(cmd, dict(what[2]) if what[2] is not None else None)
        elif kind == "do":
            what[1](self.ctrl)                          # (on the document that is open now)
        elif kind == "call":
            what[1]()
        elif kind == "action":
            a = getattr(self, "shortcut_actions", {}).get(what[1])
            if a is not None:
                a.trigger()

    def _operation_items(self, menu: QMenu) -> None:
        """The kinds of toolpaths, each with its icon."""
        for op in self.ctrl.registry.operations.values():
            a = self._act(menu, op.label + "...", lambda o=op.id: self.new_toolpath(o))
            a.setProperty("iyicam_icon", op.id if op.id in OPERATIONS else "toolpath")
        decorate(menu)

    def _fill_toolpath_menu(self) -> None:
        self._toolpath_menu.clear()
        self._operation_items(self._toolpath_menu)
        self._toolpath_menu.addSeparator()
        pk = self._toolpath_menu.addMenu("Package")
        pk.aboutToShow.connect(lambda: self._fill_packages(pk))

    # -- packages of toolpaths --------------------------------------------------------------------------------------------
    def _fill_packages(self, menu: QMenu) -> None:
        from ..cam import tp_packages
        menu.clear()
        pkgs = tp_packages.load()
        for p in pkgs:
            self._act(menu, p["name"] + "...", lambda pid=p["id"]: self.apply_package(pid))
        if pkgs:
            menu.addSeparator()
        self._act(menu, "Toolpath Packages...", self.manage_packages)

    def manage_packages(self, select_id=None) -> None:
        from .packages import PackagesDialog
        dlg = PackagesDialog(self.ctrl, self, select_id if isinstance(select_id, str) else None)
        if dlg.exec() and dlg.to_apply:
            self.apply_package(dlg.to_apply)

    def save_package(self) -> None:
        """The toolpaths selected in the list (or all of them) as a new package; its window opens to change it."""
        from PySide6.QtWidgets import QInputDialog
        from ..cam import tp_packages
        ids = self.toolpaths_panel.selected_ids()
        tps = [t for t in self.ctrl.project.toolpaths if t.id in ids] or list(self.ctrl.project.toolpaths)
        if not tps:
            QMessageBox.information(self, "Package", "Create toolpaths first: a package is made of them.")
            return
        name, ok = QInputDialog.getText(self, "Save as a package", f"Name of the package ({len(tps)} toolpath(s)):")
        if not ok or not name.strip():
            return
        pkg = tp_packages.save(tp_packages.from_toolpaths(name.strip(), tps, self.ctrl.registry, self.ctrl.project))
        self.manage_packages(pkg["id"])

    def apply_package(self, pid: str) -> None:
        """A package of toolpaths on the vectors that are selected: its window, then its toolpaths (one undo step)."""
        from ..cam import tp_packages
        from .packages import PackageApplyDialog
        pkg = tp_packages.get(pid)
        if pkg is None:
            return
        ctrl = self.ctrl
        ids = [o.id for o in ctrl.selected_to_cut()]               # (none: the package goes on layers)
        dlg = PackageApplyDialog(ctrl, pkg, ids, self)
        if not dlg.exec():
            return
        try:
            tps, group = dlg.toolpaths()
        except tp_packages.PackageError as exc:
            QMessageBox.warning(self, "Package", str(exc))
            return
        ctrl.add_toolpaths(tps, f"Package {pkg['name']}")
        self.statusBar().showMessage(f"{len(tps)} toolpath(s) of the package {pkg['name']}" + (f" in the group {group}" if group else ""),
                                     6000)
        self._remember_repeat(("call", lambda: self.apply_package(pid)), f"Package {pkg['name']}")

    def _fill_window_menu(self) -> None:
        m = self.window_menu
        m.clear()
        self._act(m, "&Next Tab", lambda: self.next_tab(1), "Ctrl+PgDown")
        self._act(m, "&Previous Tab", lambda: self.next_tab(-1), "Ctrl+PgUp")
        m.addSeparator()
        for i, cv in enumerate(self.tabs.documents()):
            title = cv.ctrl.title.replace("&", "&&")
            a = self._act(m, f"&{i + 1}  {title}{' *' if cv.ctrl.dirty else ''}",
                          lambda i_=i: self.tabs.setCurrentIndex(i_))
            a.setCheckable(True)
            a.setChecked(i == self.tabs.currentIndex())

    PAGE_KEYS = ("Alt+F7", "Alt+F8", "Alt+F9", "Alt+F10", "Alt+F11")

    def _transform_panel_actions(self, menu: QMenu) -> None:
        """The pages of the transform panel at the top of the menu (Alt+F7 ... Alt+F11 open them)."""
        first = menu.actions()[0] if menu.actions() else None
        for (key, title), shortcut in zip(TRANSFORM_PAGES, self.PAGE_KEYS):
            a = QAction(f"{title} Panel", menu)
            a.setShortcut(QKeySequence(shortcut))
            a.triggered.connect(lambda checked=False, k=key: self._safe(self.show_transform, k))
            menu.insertAction(first, a)
        menu.insertSeparator(first)

    def show_library(self) -> None:
        self.library_dock.show()
        self.library_dock.raise_()

    def show_transform(self, page: str = "position") -> None:
        """Open the transform panel (on a page)."""
        self.transform_dock.show()
        self.transform_dock.raise_()
        self.transform_panel.show_page(page)

    def _command_menus(self, menu: QMenu, top: str) -> dict[str, QMenu]:
        """Add the commands of the menu ``top`` (in sub menus as they say); the sub menus by path."""
        subs: dict[str, QMenu] = {}
        for cmd in self.ctrl.registry.commands.values():
            parts = cmd.menu.split("/")
            if parts[0] != top:
                continue
            target = menu
            path = ""
            for name in parts[1:]:
                path += "/" + name
                if path not in subs:
                    subs[path] = target.addMenu(name)
                target = subs[path]
            if cmd.id in SEPARATED and not target.isEmpty():
                target.addSeparator()
            a = self._act(target, cmd.label, lambda c_=cmd: self.run_command(c_), cmd.shortcut)
            a.setProperty("iyicam_command", cmd.id)
            a.setToolTip(cmd.tooltip)
        return subs

    def rebuild_plugin_ui(self) -> None:
        self.build_menus()
        self.ctrl.toolpaths_changed.emit()

    def _update_undo(self) -> None:
        u = self.ctrl.undo_stack
        self.undo_action.setEnabled(u.can_undo)
        self.redo_action.setEnabled(u.can_redo)
        self.undo_action.setText(f"&Undo {u.undo_label}".strip())
        self.redo_action.setText(f"&Redo {u.redo_label}".strip())

    def _toggle(self, key: str, value: bool) -> None:
        setattr(self.ctrl.settings, key, value)
        for cv in self.tabs.documents():
            cv._tp_cache = None
            cv.update()

    def set_view(self, key: str, value: bool) -> None:
        """One of the "show ..." options of the drawing (the View menu and the cut order panel keep to each other)."""
        self._toggle(key, bool(value))
        a = getattr(self, "view_actions", {}).get(key)
        if a is not None and a.isChecked() != bool(value):
            a.setChecked(bool(value))
        self.cutorder_panel.sync_view()

    def _sim_dock_shown(self, visible: bool) -> None:
        """The simulation ends when its panel is closed (not while the window is being taken down)."""
        if not visible and getattr(self.sim_panel, "view", None) is not None:
            self.sim_panel.stop()

    def _toggle_sheet_only(self, value: bool) -> None:
        """The Toolpaths panel lists the toolpaths of the sheet shown only (or every toolpath of the project)."""
        self.ctrl.settings.toolpaths_of_sheet_only = bool(value)
        self.ctrl.settings.save()
        self.toolpaths_panel.refresh()

    def _toggle_sim(self, value: bool) -> None:
        self.canvas.show_sim = value
        self.canvas.update()

    def _fill_recent(self) -> None:
        self.recent_menu.clear()
        for f in self.ctrl.settings.recent_files:
            self._act(self.recent_menu, f, lambda f_=f: self.open_project(f_))

    def _item(self, menu: QMenu, text: str, hint: str, slot, enabled: bool = True) -> QAction:
        """A menu entry that shows the key of the action it repeats (the key itself is set on the menus above)."""
        a = self._act(menu, f"{text}\t{hint}" if hint else text, slot)
        a.setEnabled(enabled)
        return a

    def _command_item(self, menu: QMenu, cid: str, selected: int) -> None:
        cmd = self.ctrl.registry.commands.get(cid)
        if cmd is not None:
            a = self._item(menu, cmd.label, cmd.shortcut or "", lambda c_=cmd: self.run_command(c_),
                           selected >= cmd.min_selection)
            a.setProperty("iyicam_command", cid)

    def selected_cut_keys(self) -> list[str]:
        """Keys (``vector id:contour``) of the closed contours of the selected vectors: the ones that have a start."""
        return [f"{o.id}:{i}" for o in self.ctrl.selected_objects() if self.ctrl.editable(o)
                for i, c in enumerate(o.contours) if c.closed and c.segs]

    def _started(self, moved: int, keys=None) -> None:
        """Tell what a start point command did (the status bar), so that doing nothing is not silent."""
        if keys is not None and not keys:
            self.statusBar().showMessage("Select closed vectors first: only they have a start point", 5000)
        elif moved:
            self.statusBar().showMessage(f"{moved} start point(s) set by hand: smart start points keep them "
                                         "(undo: Ctrl+Z)", 4000)
        else:
            self.statusBar().showMessage("There is no other corner to start at", 3000)

    def start_at(self, place: str) -> None:
        """Start the selected vectors at a corner (``sw`` ...) or the middle of a side (``s`` ...): one change."""
        keys = self.selected_cut_keys()
        self._started(self.ctrl.starts_at_place(keys, place), keys)
        if keys:
            self._remember_repeat(("call", lambda: self.start_at(place)), "Start Point")

    def step_start(self, direction: int) -> None:
        """Start at the next (1) or previous (-1) corner: the vector under the pointer when the start point tool is
        on, else the selected vectors."""
        tool = self.canvas.tool
        if getattr(tool, "name", "") == "start" and tool.step(direction):
            return
        keys = self.selected_cut_keys()
        self._started(self.ctrl.step_starts(keys, direction), keys)
        if keys:
            self._remember_repeat(("call", lambda: self.step_start(direction)), "Next Corner" if direction > 0 else "Previous Corner")

    def start_opposite(self) -> None:
        keys = self.selected_cut_keys()
        self._started(self.ctrl.start_opposite(keys), keys)
        if keys:
            self._remember_repeat(("call", self.start_opposite), "Opposite Point")

    def start_here(self, point) -> None:
        """Start the selected vector that is nearest to ``point`` at its nearest point (a corner or a middle when
        one is near, with snapping to vectors on)."""
        best = None
        for o in self.ctrl.selected_objects():
            if not self.ctrl.editable(o):
                continue
            for i, c in enumerate(o.contours):
                if c.closed and c.segs:
                    d = c.nearest(point)[3]
                    if best is None or d < best[0]:
                        best = (d, o, i, c)
        if best is not None:
            q = best[3].nearest(point)[2]
            if self.ctrl.settings.snap_objects:
                q = vectorops.snap_on_contour(best[3], point, self.canvas.px(self.ctrl.settings.snap_radius))[0]
            self.ctrl.edit_start(best[1].id, best[2], q)

    def smart_start_selected(self) -> None:
        from .cutorder_panel import default_toolpath
        tid = default_toolpath(self.ctrl, self)
        if tid is None:
            self.statusBar().showMessage("Add a profile or engraving toolpath first", 5000)
            return
        moved = self.ctrl.smart_start_many(tid, self.selected_cut_keys())     # (one calculation for all of them)
        self.statusBar().showMessage(tr(f"{moved} start point(s) moved to the best place") + (
            tr("; Toolpaths > Recalculate All (F5) calculates the toolpaths") if moved and self.ctrl.stale else ""), 6000)

    def inward_start_selected(self) -> None:
        """Start the selected letters before the part that goes in, as a profile with that start setting does (its own
        calculation: the same places, checked against the cuts before them and the sheet round them)."""
        from .cutorder_panel import default_toolpath
        keys = self.selected_cut_keys()
        if not keys:
            self._started(0, keys)
            return
        tid = default_toolpath(self.ctrl, self)
        if tid is None:
            self.statusBar().showMessage("Add a profile or engraving toolpath first", 5000)
            return
        moved = self.ctrl.smart_start_many(tid, keys, start_mode="inward")
        self.statusBar().showMessage(f"{moved} start point(s) before the part that goes in" + (
            "; Toolpaths > Recalculate All (F5) calculates the toolpaths" if moved and self.ctrl.stale else ""), 6000)

    def release_selected_starts(self) -> None:
        keys = self.selected_cut_keys()
        for key in keys:
            self.ctrl.unlock_start(key, calc=False)
        self.ctrl.calc_if_auto()

    START_PLACES = (("sw", "Bottom Left Corner"), ("se", "Bottom Right Corner"), ("nw", "Top Left Corner"),
                    ("ne", "Top Right Corner"))
    START_SIDES = (("n", "Top Side"), ("s", "Bottom Side"), ("w", "Left Side"), ("e", "Right Side"))

    def _start_items(self, menu: QMenu, world=None, keys: bool = False) -> None:
        """What can be done with the start points of the selected vectors (``keys``: the menu bar, which sets the keys)."""
        if world is not None:
            self._act(menu, "Here (nearest corner or point)", lambda: self.start_here(world))
        for place, label in self.START_PLACES:
            self._act(menu, label, lambda p=place: self.start_at(p))
        sides = menu.addMenu("Middle of a Side")
        for place, label in self.START_SIDES:
            self._act(sides, label, lambda p=place: self.start_at(p))
        menu.addSeparator()
        self._act(menu, "Next Corner\t]" if not keys else "Next Corner", lambda: self.step_start(1),
                  "]" if keys else None)
        self._act(menu, "Previous Corner\t[" if not keys else "Previous Corner", lambda: self.step_start(-1),
                  "[" if keys else None)
        self._act(menu, "Opposite Point", self.start_opposite)
        menu.addSeparator()
        self._act(menu, "Smart (best place)", self.smart_start_selected)
        self._act(menu, "Before the Part That Goes In (Letters Cut Out)", self.inward_start_selected)
        self._act(menu, "Release (to smart start points)", self.release_selected_starts)

    def _start_menu(self, menu: QMenu, world=None) -> None:
        sm = menu.addMenu("Start Point")
        sm.setEnabled(bool(self.selected_cut_keys()))
        self._start_items(sm, world)
        sm.addSeparator()
        self._act(sm, "Draw on the Drawing (B)", lambda: self.set_tool("start"))
        self._act(sm, "Cut Order Panel", self.cut_order)

    def _canvas_menu(self, gpos, on_selection: bool = True, world=None) -> None:
        m = QMenu(self)
        c = self.ctrl
        n = len(c.selected_objects())
        if n and on_selection:
            self._item(m, "Cut", "Ctrl+X", self.cut)
            self._item(m, "Copy", "Ctrl+C", self.copy)
            self._item(m, "Paste", "Ctrl+V", self.paste, self._clipboard_has_vectors())
            self._item(m, "Duplicate", "Ctrl+D", self.duplicate)
            self._item(m, "Delete", "Del", self.delete)
            m.addSeparator()
            tm = m.addMenu("Transform")
            for cid in ("xform.move", "xform.rotate", "xform.scale", "xform.size", "xform.mirror", "xform.slant"):
                self._command_item(tm, cid, n)
            tm.addSeparator()
            for cid in ("xform.rot90l", "xform.rot90r", "xform.rot180", "xform.flip_h", "xform.flip_v"):
                self._command_item(tm, cid, n)
            tm.addSeparator()
            for (key, title), shortcut in zip(TRANSFORM_PAGES, self.PAGE_KEYS):
                self._item(tm, f"{title} Panel", shortcut, lambda k=key: self.show_transform(k))
            am = m.addMenu("Arrange")
            for cid in ("arrange.align", "arrange.center", "arrange.distribute", "arrange.array", "arrange.circular",
                        "arrange.along"):
                self._command_item(am, cid, n)
            m.addSeparator()
            self._act(m, "Edit Nodes", lambda: self.set_tool("nodes"))
            self._start_menu(m, world)
            m.addSeparator()
            sh = m.addMenu("Shaping")
            for cid in SHAPE_ORDER:
                if cid is None:
                    sh.addSeparator()
                else:
                    self._command_item(sh, cid, n)
            co = m.addMenu("Colours")
            for cid in ("colour.fill", "colour.line", "colour.none", "colour.copy", "colour.select", "colour.layers"):
                self._command_item(co, cid, n)
            od = m.addMenu("Order")
            for cid in ("order.front", "order.back", "order.forward", "order.backward"):
                self._command_item(od, cid, n)
            m.addSeparator()
            for cid in ("shape.combine", "shape.break_apart", "edit.group", "edit.ungroup", "edit.group_nested", "edit.join",
                        "corner.fillet", "corner.dogbone", "edit.reverse", "edit.rename"):
                self._command_item(m, cid, n)
            m.addSeparator()
            self._command_item(m, "select.all", n)
            self._command_item(m, "select.invert", n)
            m.addSeparator()
            tp = m.addMenu("New Toolpath")
            self._operation_items(tp)
        else:
            self._item(m, "Paste", "Ctrl+V", self.paste, self._clipboard_has_vectors())
            self._command_item(m, "select.all", n)
            m.addSeparator()
            self._act(m, "Zoom Extents", self.canvas.zoom_extents)
        menus.show_menu(m, gpos)
        m.deleteLater()

    # -- helpers ------------------------------------------------------------------------------------
    def _safe(self, fn, *args):
        try:
            return fn(*args)
        except Exception as exc:
            traceback.print_exc()
            QMessageBox.critical(self, "iyiCAM", f"{type(exc).__name__}: {exc}")
            return None

    def _update_title(self) -> None:
        p = self.ctrl.project
        name = p.path.name if p.path else p.name
        self.setWindowTitle(f"{name}{' *' if self.ctrl.dirty else ''} — iyiCAM {__version__}")

    def confirm_discard(self, ctrl: Controller | None = None) -> bool:
        """Whether the project of a tab (the open one) may go: asks to save when it has changes."""
        ctrl = ctrl or self.ctrl
        if not ctrl.dirty:
            return True
        self.activate(ctrl)
        r = QMessageBox.question(self, "iyiCAM", f"Save changes to \u201c{ctrl.title}\u201d?",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if r == QMessageBox.Save:
            return self.save_project()
        return r == QMessageBox.Discard

    # -- file ---------------------------------------------------------------------------------------
    def new_project(self) -> None:
        """A new project in a new tab (in the open one when that has never been used). The window offers the ready sheet sizes (which
        can be edited), and the ways to start: blank, or a template that a plugin brought (with the settings it asks for)."""
        from ..core import presets
        from .dialogs import PresetsDialog
        s = self.ctrl.settings
        dlg = QDialog(self)
        dlg.setWindowTitle("New Project")
        lay = QVBoxLayout(dlg)
        start = QComboBox()
        for t in presets.templates(self.ctrl.registry):
            start.addItem(t["label"], t["id"])
        last = s.recall("new_project_start").get("id", "")       # (the way the last project was started; at first a sheet)
        start.setCurrentIndex(max(0, start.findData(last if isinstance(last, str) else "")))
        lay.addWidget(QLabel("Start from"))
        lay.addWidget(start)
        desc = QLabel()
        desc.setWordWrap(True)
        desc.setEnabled(False)
        lay.addWidget(desc)
        row = QHBoxLayout()
        size = QComboBox()
        edit = QPushButton("Edit sizes...")
        row.addWidget(size, 1)
        row.addWidget(edit)
        lay.addLayout(row)
        params = [Param("width", "Width (X)", "length", 600.0, min=1.0),
                  Param("height", "Height (Y)", "length", 400.0, min=1.0),
                  Param("thickness", "Thickness", "length", 18.0, min=0.01)]
        form = ParamForm(params, s.recall("new_project", params), self.ctrl.units)
        lay.addWidget(form)
        zp = [Param("z_zero", "Z zero", "choice", s.recall("material").get("z_zero", "top")
                    if s.recall("material").get("z_zero") in ("top", "bottom") else "top",
                    choices=[("top", "Top of the material"), ("bottom", "The table (the board under the material)")],
                    help="The table: Z of the G-code is the height over the board the material lies on (Save G-code warns "
                         "and says which thickness it used)")]
        zform = ParamForm(zp, None, self.ctrl.units)
        lay.addWidget(zform)
        extra_holder = QVBoxLayout()
        lay.addLayout(extra_holder)
        state: dict = {"extra": None}

        def fill_sizes() -> None:
            size.blockSignals(True)
            size.clear()
            size.addItem("Ready sizes...", None)
            for name, w, h in self.ctrl.sheet_sizes():
                size.addItem(name, (w, h))
            size.blockSignals(False)

        def use_size(i: int) -> None:
            wh = size.itemData(i)
            if wh:
                form.widgets["width"].setValue(self.ctrl.units.to_display(wh[0]))
                form.widgets["height"].setValue(self.ctrl.units.to_display(wh[1]))

        def sizes_edit() -> None:
            if PresetsDialog(self.ctrl, dlg).exec():
                fill_sizes()

        def template_changed(*_) -> None:
            t = next((x for x in presets.templates(self.ctrl.registry) if x["id"] == start.currentData()), None)
            desc.setText(t["description"] if t else "")
            blank = start.currentData() == presets.BLANK          # (no sheet: no size to ask for now)
            form.setVisible(not blank)
            size.setVisible(not blank)
            edit.setVisible(not blank)
            if state["extra"] is not None:
                extra_holder.removeWidget(state["extra"])
                state["extra"].deleteLater()
                state["extra"] = None
            if t and t["params"]:
                state["extra"] = ParamForm(t["params"], s.recall("new_project:" + t["id"], t["params"]), self.ctrl.units)
                extra_holder.addWidget(state["extra"])
        fill_sizes()
        size.activated.connect(use_size)
        edit.clicked.connect(sizes_edit)
        start.currentIndexChanged.connect(template_changed)
        template_changed()
        lay.addWidget(buttons(dlg, "Create"))
        if dlg.exec():
            v = form.values()
            s.remember("new_project", v, params)
            tid = start.currentData() or ""
            s.remember("new_project_start", {"id": tid})
            extra = state["extra"].values() if state["extra"] is not None else {}
            if tid and state["extra"] is not None:
                s.remember("new_project:" + tid, extra, state["extra"].params)
            target = self.ctrl if self.ctrl.pristine else self._new_tab()
            try:
                target.new_project(v["width"], v["height"], v["thickness"], tid, extra)
            except Exception as exc:                      # (a template of a plugin that fails: said, nothing half made)
                QMessageBox.warning(self, "New Project", f"{type(exc).__name__}: {exc}")
                return
            target.project.material.z_zero = zform.values()["z_zero"]
            mem = dict(s.recall("material"))
            mem["z_zero"] = target.project.material.z_zero
            s.remember("material", mem)
            self._name_new(target)
            if not target.has_sheet:                      # (blank: the first thing is the first sheet)
                self.activate(target)
                if self.sheets_panel.add_first():
                    self.canvas.zoom_extents()

    def open_project(self, path: str | None = None) -> None:
        """Open a project in a new tab (in the open one when that has never been used); one that is open
        already is shown instead."""
        if not path:
            reg = self.ctrl.registry
            exts = sorted({e for imp in reg.importers.values() for e in imp.extensions})
            draw = " ".join(f"*.{e}" for e in exts)
            path = open_file(self, self.ctrl.settings, "project", "Open project",
                             f"Projects and drawings (*.icam {draw});;iyiCAM project (*.icam);;Drawings ({draw});;"
                             "All files (*)")
        if not path:
            return
        if Path(path).suffix.lower() in (".art", ".3dp"):      # (an ArtCAM model or project: sheets and toolpaths)
            self.open_artcam(path)
            return
        if not str(path).lower().endswith(".icam") and self.ctrl.registry.importer_for(Path(path).suffix) is not None:
            self.open_drawing(path)
            return
        same = self.tab_of_path(path)
        if same is not None:
            self.activate(same)
            if same.project.changed_on_disk() and QMessageBox.question(
                    self, "Open project", f"{Path(path).name} was changed by another program since it was opened here.\n"
                    "Read it again? What was changed here and not saved is lost.",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
                self._cancel_nesting(same)
                try:
                    same.open_project(path)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    QMessageBox.warning(self, "Open project", f"Cannot open {path}:\n{exc}")
                    return
                self._doc_changed(same)
            return
        fresh = self.ctrl.pristine
        c = self.ctrl if fresh else Controller(self.ctrl.registry, self.ctrl.settings, self.ctrl.tools)
        c.busy_parent = self
        try:
            c.open_project(path)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            QMessageBox.warning(self, "Open project", f"Cannot open {path}:\n{exc}")
            return
        if not fresh:
            self._attach(c)
        self._doc_changed(c)

    def open_artcam(self, path: str) -> None:
        """An ArtCAM model (.art) or project (.3dp) opened as a new project in a new tab (in the open one when that has
        never been used): its sheets, the vectors its toolpaths cut and the toolpaths (formats.artcam)."""
        from ..formats.artcam import ArtCamError, read_project
        report = ImportReport()
        try:
            p = run_busy(lambda: read_project(path, report), self, f"Reading {Path(path).name}...")
        except (ArtCamError, OSError) as exc:
            QMessageBox.warning(self, "Open", f"{Path(path).name} could not be opened.\n\n{exc}")
            return
        fresh = self.ctrl.pristine
        c = self.ctrl if fresh else Controller(self.ctrl.registry, self.ctrl.settings, self.ctrl.tools)
        c.busy_parent = self
        c._replace(p, calculate=True)
        c.dirty = True                                     # (it is not an iyiCAM project yet: saving asks where)
        if not fresh:
            self._attach(c)
        c.changed.emit()
        self.canvas.zoom_extents()
        self._doc_changed(c)
        self.last_import_report = report
        n = sum(len(s.vectors) for s in p.sheets)
        via = f" - {report.via}" if report.via else ""
        self.statusBar().showMessage(f"Opened {Path(path).name}: {len(p.sheets)} sheet(s), {n} vector(s), "
                                     f"{len(p.toolpaths)} toolpath(s){via}", 8000)
        if report.summary():
            QMessageBox.information(self, "Open", f"{Path(path).name}: {len(p.sheets)} sheet(s), {n} vector(s), "
                                                  f"{len(p.toolpaths)} toolpath(s).\n\n{report.summary()}")

    def open_drawing(self, path: str) -> list[VectorObject]:
        """A drawing (CorelDRAW, DXF, SVG, PLT ...) opened as a new project in a new tab (in the open one when that has
        never been used), named after the file. The drawing sits on the sheet from its lower left corner, and the sheet
        is the size of the drawing's page (CorelDRAW), or of the drawing when that is bigger than the sheet."""
        from ..core.geom import BBox, Transform
        fresh = self.ctrl.pristine
        c = self.ctrl if fresh else Controller(self.ctrl.registry, self.ctrl.settings, self.ctrl.tools)
        c.busy_parent = self
        if not fresh:
            self._attach(c)
        c.project.name = Path(path).stem
        objs = self.import_vectors(path, {})
        if not objs:
            if not fresh and not any(s.vectors for s in c.project.sheets):
                self.close_tab(self._index_of(c))
            return []
        bb = BBox()
        for o in objs:
            bb = bb.union(o.bbox())
        if bb.xmin < -1e-6 or bb.ymin < -1e-6:          # (a drawing off the corner of the sheet is moved onto it)
            T = Transform.translate(-min(bb.xmin, 0.0), -min(bb.ymin, 0.0))
            for o in objs:
                o.transform(T)
            bb = BBox()
            for o in objs:
                bb = bb.union(o.bbox())
        page = getattr(self.last_import_report, "page", None)
        s = c.sheet
        w, h = page if page and bb.xmax <= page[0] + 1.0 and bb.ymax <= page[1] + 1.0 else (s.width, s.height)
        s.width, s.height = max(w, math.ceil(bb.xmax - 1e-6)), max(h, math.ceil(bb.ymax - 1e-6))
        c.undo_stack.clear()                    # (a document that was just opened has nothing to undo)
        c.dirty = False
        c.changed.emit()
        self.canvas.zoom_extents()
        self._doc_changed(c)
        return objs

    # -- unsaved work kept aside (gui.recovery) ------------------------------------------------------------------------
    def start_recovery(self) -> None:
        """Write the unsaved projects aside every little while, for a program that does not close (a crash, the power)."""
        from . import recovery
        self._recovery_timer = QTimer(self)
        self._recovery_timer.setInterval(recovery.INTERVAL_MS)
        self._recovery_timer.timeout.connect(self.write_recovery)
        self._recovery_timer.start()

    def write_recovery(self) -> None:
        from . import recovery
        for c in self.documents():
            try:
                if not c.dirty:
                    recovery.drop(c)                 # (saved, or every change taken back: nothing to keep)
                    c._recovery_due = True
                elif getattr(c, "_recovery_due", True):
                    if recovery.write(c) is not None:
                        c._recovery_due = False
            except Exception:  # noqa: BLE001  (keeping a copy must never stop the work)
                pass

    def offer_recovery(self) -> int:
        """After a program that did not close: open its unsaved projects again (asked first). How many were opened."""
        from . import recovery
        left = recovery.left_over()
        if not left:
            return 0
        names = "\n".join(f"  {n.get('title') or k}  ({n.get('when', '')})" for k, n in left[:12])
        r = QMessageBox.question(
            self, "iyiCAM", "iyiCAM was not closed properly last time. These projects had unsaved changes:\n\n"
            f"{names}\n\nOpen them again as they were?\n(No: they are thrown away. Cancel: asked again the next time.)",
            QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, QMessageBox.Yes)
        if r not in (QMessageBox.Yes, QMessageBox.No):      # (Esc or the X of the window: nobody said to throw them away)
            return 0
        if r == QMessageBox.No:
            for k, _n in left:
                recovery.forget(k)
            return 0
        n = 0
        for k, note in left:
            fresh = self.ctrl.pristine
            c = self.ctrl if fresh else Controller(self.ctrl.registry, self.ctrl.settings, self.ctrl.tools)
            c.busy_parent = self
            try:
                recovery.restore(c, k, note)
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "iyiCAM", f"{note.get('title') or k} could not be opened again:\n{exc}\n\n"
                                                    f"The copy stays in {recovery.folder()}")
                continue
            if not fresh:
                self._attach(c)
            self._doc_changed(c)
            n += 1
        return n

    def restore_tabs(self) -> None:
        """Open the projects that were open when the program was closed."""
        s = self.ctrl.settings
        saved = [f for f in s.open_tabs if Path(f).is_file()]
        for f in saved:
            self.open_project(f)
        if saved:
            self.tabs.setCurrentIndex(min(max(0, s.active_tab), self.tabs.count() - 1))

    def save_project(self, ctrl: Controller | None = None) -> bool:
        ctrl = ctrl or self.ctrl
        if ctrl.project.path is None:
            return self.save_project_as(ctrl)
        if ctrl.project.changed_on_disk():
            box = QMessageBox(QMessageBox.Warning, "Save project", f"{ctrl.project.path.name} was changed by another program since "
                              "it was opened here (another iyiCAM, the web page).\nWriting over it loses what was changed there.",
                              QMessageBox.Cancel, self)
            other = box.addButton("Save under another name...", QMessageBox.AcceptRole)
            over = box.addButton("Write over it", QMessageBox.DestructiveRole)
            box.setDefaultButton(other)
            box.exec()
            if box.clickedButton() is other:
                return self.save_project_as(ctrl)
            if box.clickedButton() is not over:
                return False
        if not self._write_project(ctrl):
            return False
        self.statusBar().showMessage(f"Saved {ctrl.project.path}", 4000)
        return True

    def _write_project(self, ctrl: Controller, path: Path | None = None) -> bool:
        """Write the project; when that cannot be done (a full disk, a stick pulled out, a file held by another program) it is
        said, and the project stays open with its changes."""
        try:
            ctrl.save_project(path)
        except OSError as exc:
            QMessageBox.warning(self, "Save project", f"The project was not saved: {exc.strerror or exc}\n{path or ctrl.project.path}\n\n"
                                "It is still open with your changes. Save it in another place with File > Save As.")
            return False
        return True

    def save_project_as(self, ctrl: Controller | None = None) -> bool:
        ctrl = ctrl or self.ctrl
        fn, _ = save_file(self, ctrl.settings, "project", "Save project", f"{ctrl.project.name}.icam",
                          "iyiCAM project (*.icam)")
        if not fn:
            return False
        path = ctrl.project_file(fn)
        if path != Path(fn) and path != ctrl.project.path and path.exists() and QMessageBox.question(      # (not the name the file window asked about)
                self, "Save project", f"{path.name} is there already. Replace it?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return False
        if not self._write_project(ctrl, path):
            return False
        self._doc_changed(ctrl)
        return True

    def save_all(self) -> bool:
        """Save every project that has changes."""
        changed = [c for c in self.documents() if c.dirty]
        if not changed:
            self.statusBar().showMessage("No open project has changes", 4000)
            return True
        keep = self.ctrl
        done = self._save_documents(changed)
        if done:
            self.activate(keep)
            self.statusBar().showMessage(f"Projects saved: {len(changed)}", 4000)
        return done

    def _save_documents(self, ctrls: list[Controller]) -> bool:
        """Save these projects: first the ones that have a file, so that giving up on the name of a new one leaves
        none of them unsaved. False when one was given up (its tab is shown)."""
        for c in sorted(ctrls, key=lambda c: c.project.path is None):
            if c.project.path is None:
                self.activate(c)                      # (its drawing is seen while its name is asked)
            if not self.save_project(c):
                return False
        return True

    def place_picture(self, path: str | None = None) -> list[VectorObject]:
        """A photo or a drawing (PNG, JPEG ...) put on the sheet as it is, in the size it says of itself (no bigger than the
        sheet), to work after or to print; toolpaths leave it alone. Trace Bitmap makes vectors of one."""
        if not path:
            path = open_file(self, self.ctrl.settings, "import", "Place a picture",
                             "Pictures (" + " ".join(f"*.{e}" for e in PICTURE_FILES) + ")")
            if not path:
                return []
        try:
            pic, w, h = picture_file(path)
        except ValueError as exc:
            QMessageBox.warning(self, "Picture", f"{Path(path).name} could not be opened.\n\n{exc}")
            return []
        sh = self.ctrl.sheet
        k = min(1.0, sh.width / w, sh.height / h) if sh is not None else 1.0
        w, h = w * k, h * k
        x, y = ((sh.width - w) / 2, (sh.height - h) / 2) if sh is not None else (0.0, 0.0)
        o = VectorObject([frame((x, y), (x + w, y), (x + w, y + h), (x, y + h))], self.ctrl.layer_id, Path(path).stem, picture=pic)
        self.ctrl.add_vectors([o], "Place picture")
        self.ctrl.select([o.id])
        return [o]

    def import_vectors(self, path: str | None = None, options: dict | None = None) -> list[VectorObject]:
        reg = self.ctrl.registry
        if not path:
            exts = sorted({e for imp in reg.importers.values() for e in imp.extensions})
            filt = "Vector files (" + " ".join(f"*.{e}" for e in exts) + ");;" + ";;".join(
                f"{imp.label} (" + " ".join(f"*.{e}" for e in imp.extensions) + ")" for imp in reg.importers.values())
            path = open_file(self, self.ctrl.settings, "import", "Import vectors", filt)
            if not path:
                return []
        imp = reg.importer_for(Path(path).suffix)
        if imp is None and is_picture(path):
            return self.place_picture(path)
        if imp is None:
            QMessageBox.warning(self, "Import", f"No importer for {Path(path).suffix}")
            return []
        if options is None:
            dlg = ImportDialog(self.ctrl, path, self)
            if not dlg.exec():
                return []
            options = dlg.values()
        kw = {}
        ext = Path(path).suffix.lower().lstrip(".")
        if ext == "dxf":
            u = options.get("units", "auto")
            kw = {"join_tolerance": options.get("join", 0.05), "keep_layers": options.get("keep_layers", True),
                  "unit_scale": None if u == "auto" else float(u)}
        elif ext == "svg":
            kw = {"keep_layers": options.get("keep_layers", True), "scale": options.get("scale", 100.0) / 100.0}
        elif ext in ("plt", "hpgl", "hpg"):
            kw = {"join_tolerance": options.get("join", 0.05), "scale": options.get("scale", 100.0) / 100.0,
                  "keep_layers": options.get("keep_layers", True), "close": options.get("close", 0.5)}
        c = self.ctrl
        report = ImportReport()
        read = None
        if imp.func is import_cdr:
            # A CorelDRAW file goes through a converter program that may take a while: it is read away from the
            # drawing, in a thread (the window stays alive, with a Cancel button), and put into the project after.
            kw = {"scale": options.get("scale", 100.0) / 100.0}
            state: dict = {"label": f"Reading {Path(path).name}..."}
            scratch = Project("cdr")
            try:
                read = run_busy(lambda: import_cdr(path, scratch, scratch.sheets[0], report=report,
                                                   cancel=lambda: state["cancel"].is_set(), **kw),
                                self, state["label"], state=state)
            except CdrError as exc:
                if exc.code != "cdr_cancelled":
                    QMessageBox.warning(self, "Import", f"{Path(path).name} could not be opened.\n\n{exc}")
                return []
        elif imp.func is import_pdf:
            # PDF / AI / EPS may go through Ghostscript: read away from the drawing, like a CorelDRAW file
            kw = {"scale": options.get("scale", 100.0) / 100.0, "keep_layers": options.get("keep_layers", True),
                  "page": int(options.get("page", 1) or 1), "text_to_curves": options.get("text_to_curves", True)}
            state = {"label": f"Reading {Path(path).name}..."}
            scratch = Project("pdf")
            try:
                read = run_busy(lambda: import_pdf(path, scratch, scratch.sheets[0], report=report,
                                                   cancel=lambda: state["cancel"].is_set(), **kw),
                                self, state["label"], state=state)
            except PdfError as exc:
                if exc.code != "pdf_cancelled":
                    QMessageBox.warning(self, "Import", f"{Path(path).name} could not be opened.\n\n{exc}")
                return []
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "Import", f"{Path(path).name} could not be opened.\n\n{exc}")
                return []
        with c.edit(f"Import {Path(path).name}"):
            layer_id = c.layer.id                 # (the current layer of this sheet: one kept to other sheets is not)
            had = {l.id for l in c.project.layers}
            if read is not None:
                objs = read
                default = scratch.layers[0].id
                names = {l.id: l.name for l in scratch.layers}
                for o in objs:
                    # the layers of the file (PDF) by name; the rest on the current layer
                    o.layer_id = layer_id if o.layer_id == default else c.project.ensure_layer(names[o.layer_id]).id
                    c.sheet.vectors.append(o)
            else:
                objs = run_importer(imp.func, path, c.project, c.sheet, report, layer_id=layer_id, **kw)
            # the layers of the file (DXF, SVG) that are not there on this sheet (an isolated group of sheets has
            # layers of its own): the vectors go to the group's layers of those names, else they are drawn nowhere
            from ..core import scope
            scope.fix_layers(c.project, [c.sheet])
            used = {v.layer_id for s in c.project.sheets for v in s.vectors}
            c.project.layers = [l for l in c.project.layers if l.id in had or l.id in used] or c.project.layers
            hidden = {l.id for l in c.project.layers if not l.visible}
            seen = [o for o in objs if o.layer_id not in hidden]      # (layers that are off in the file come in hidden)
            if options.get("center") and objs:
                bb = BBox()
                for o in seen or objs:
                    bb = bb.union(o.bbox())
                T = Transform.translate(c.sheet.width / 2 - bb.center[0], c.sheet.height / 2 - bb.center[1])
                for o in objs:
                    o.transform(T)
        c.select([o.id for o in seen])
        self.canvas.zoom_extents()
        via = f" - {report.via}" if report.via else ""
        self.statusBar().showMessage(f"Imported {len(objs)} vector(s) from {Path(path).name}{via}", 5000)
        if report.summary():
            QMessageBox.warning(self, "Import", f"{Path(path).name}: {len(objs)} vector(s) imported.\n\n"
                                                f"{report.summary()}")
        self.last_import_report = report
        self.check_drawing([o.id for o in seen], str(path))
        return objs

    def check_drawing(self, ids: list[str], path: str = "") -> None:
        """Say what is to be looked at in a drawing that came in, and propose the toolpaths of the jobs before, in a small window
        beside it (none: nothing is shown)."""
        from .precheck_view import DrawingCheck
        old = self.drawing_check
        if old is not None:                              # (that of the drawing before: several files dropped at once are one list)
            if old.ctrl is self.ctrl:
                ids = [*old.ids, *ids]
            old.close()
        places = [p for p in (path, str(self.ctrl.project.path or ""), *self.ctrl.settings.recent_files[:5]) if p]
        w = DrawingCheck(self.ctrl, ids, self, list(dict.fromkeys(places)))
        self.drawing_check = w
        w.destroyed.connect(lambda *_: self.drawing_check is w and setattr(self, "drawing_check", None))
        w.refresh()

    def trace_bitmap(self, path: str | None = None, options: dict | None = None) -> list[VectorObject]:
        """Turn a picture (logo, scanned drawing) into vectors."""
        import numpy as np
        from ..core.trace import centerline, trace
        from .qtgeom import image_to_gray
        if not path:
            path = open_file(self, self.ctrl.settings, "image", "Trace bitmap",
                             "Images (*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff)")
            if not path:
                return []
        try:
            gray = image_to_gray(path)
        except ValueError as exc:
            QMessageBox.warning(self, "Trace bitmap", str(exc))
            return []
        h, w = gray.shape
        if options is None:
            params = [Param("width", "Width of the result", "length", min(self.ctrl.sheet.width * 0.8, 200.0),
                            min=0.01),
                      Param("threshold", "Threshold (0-255)", "int", 128, min=1, max=254,
                            help="Pixels darker than this become the shape"),
                      Param("mode", "Result", "choice", "outline",
                            choices=[("outline", "Outlines of the dark areas"),
                                     ("centerline", "Centre lines (single lines along strokes)")]),
                      Param("invert", "Trace light areas instead", "bool", False),
                      Param("smoothing", "Smoothing (pixels)", "float", 0.6, min=0.05, max=10.0),
                      Param("min_area", "Ignore specks smaller than (pixels)", "float", 8.0, min=0.0),
                      Param("center", "Centre on the sheet", "bool", True)]
            dlg = QDialog(self)
            dlg.setWindowTitle(f"Trace {Path(path).name} ({w} x {h} px)")
            lay = QVBoxLayout(dlg)
            memo = [q for q in params if q.name != "width"]   # the width follows the sheet, not the last trace
            form = ParamForm(params, self.ctrl.settings.recall("trace", memo), self.ctrl.units)
            lay.addWidget(form)
            lay.addWidget(buttons(dlg, "Trace"))
            if not dlg.exec():
                return []
            options = form.values()
            self.ctrl.settings.remember("trace", options, memo)
        px = options.get("width", 100.0) / max(1, w)
        if options.get("mode") == "centerline":
            contours = centerline(np.asarray(gray), options.get("threshold", 128), options.get("invert", False),
                                  px, options.get("smoothing", 0.6), max(4.0, options.get("min_area", 8.0) ** 0.5))
        else:
            contours = trace(np.asarray(gray), options.get("threshold", 128), options.get("invert", False), px,
                             options.get("min_area", 8.0), options.get("smoothing", 0.6))
        if not contours:
            QMessageBox.information(self, "Trace bitmap", "Nothing was found at this threshold.")
            return []
        c = self.ctrl
        obj = VectorObject(contours, c.layer_id, Path(path).stem)
        if options.get("center", True):
            bb = obj.bbox()
            obj.transform(Transform.translate(c.sheet.width / 2 - bb.center[0], c.sheet.height / 2 - bb.center[1]))
        c.add_vectors([obj], "Trace bitmap")
        self.statusBar().showMessage(f"Traced {len(contours)} contour(s)", 5000)
        return [obj]

    def text_on_curve(self, values: dict | None = None) -> VectorObject | None:
        """Lay text along the selected vector."""
        from .qtgeom import text_on_curve
        sel = self.ctrl.selected_objects()
        if len(sel) != 1 or not sel[0].contours:
            QMessageBox.information(self, "Text on curve", "Select one vector to put the text on.")
            return None
        if values is None:
            params = [Param("text", "Text", "str", "iyiCAM"), Param("font", "Font", "font", "DejaVu Sans"),
                      Param("height", "Capital height", "length", 20.0, min=0.1),
                      Param("spacing", "Extra letter spacing", "length", 0.0),
                      Param("offset", "Distance from the vector", "length", 0.0,
                            help="Positive moves the text to the left of the vector direction"),
                      Param("align", "Position", "choice", "center",
                            choices=[("start", "From the start"), ("center", "Centred"), ("end", "To the end")]),
                      Param("reverse", "Run along the reversed vector", "bool", False),
                      Param("bold", "Bold", "bool", False), Param("italic", "Italic", "bool", False)]
            dlg = QDialog(self)
            dlg.setWindowTitle("Text on Curve")
            lay = QVBoxLayout(dlg)
            form = ParamForm(params, self.ctrl.settings.recall("text_on_curve", params), self.ctrl.units)
            lay.addWidget(form)
            lay.addWidget(buttons(dlg, "Create"))
            if not dlg.exec():
                return None
            values = form.values()
            self.ctrl.settings.remember("text_on_curve", values, params)
        curve = sel[0].contours[0]
        if values.get("reverse"):
            curve = curve.reversed()
        cs = text_on_curve(values["text"], values["font"], values["height"], curve, values.get("bold", False),
                           values.get("italic", False), values.get("spacing", 0.0), values.get("offset", 0.0),
                           values.get("align", "center"))
        if not cs:
            return None
        obj = VectorObject(cs, self.ctrl.layer_id, values["text"][:24])
        self.ctrl.add_vectors([obj], "Text on curve")
        return obj

    def export_vectors(self, path: str | None = None, options: dict | None = None) -> None:
        reg = self.ctrl.registry
        filt = ";;".join(f"{e.label} (*.{e.extension})" for e in reg.exporters.values())
        fn, chosen = (path, "") if path else save_file(self, self.ctrl.settings, "export", "Export vectors",
                                                       self.ctrl.project.name, filt)
        if not fn:
            return
        ext = Path(fn).suffix.lower().lstrip(".")
        exp = reg.exporters.get(ext)
        if exp is None:
            exp = next((e for e in reg.exporters.values() if f"*.{e.extension}" in chosen), None)
            if exp is None:
                return
            fn += "." + exp.extension
        if options is None:
            options = {}
            if exp.params:
                dlg = ExportOptionsDialog(self.ctrl, exp, self)
                if not dlg.exec():
                    return
                options = dlg.values()
        objs = self.ctrl.selected_objects() or None
        try:
            exp.func(fn, self.ctrl.project, self.ctrl.sheet, objs, **options)
        except Exception as exc:  # noqa: BLE001  (a folder that cannot be written to, a plugin's exporter)
            QMessageBox.warning(self, "Export", f"{Path(fn).name} could not be written:\n\n{type(exc).__name__}: {exc}")
            return
        self.statusBar().showMessage(f"Exported {fn}", 5000)

    # -- editing ------------------------------------------------------------------------------------
    def run_command(self, cmd) -> None:
        values = None
        if cmd.params:
            dlg = CommandDialog(self.ctrl, cmd, self)
            if not dlg.exec():
                return
            values = dlg.values()
        if self.ctrl.run_command(cmd, values):
            self._remember_repeat(("cmd", cmd.id, dict(values) if values is not None else None), cmd.label.rstrip("."))

    def _show_report(self, ctrl, cmd, result: dict) -> None:
        """A command handed back a report (a measurement ...): show it where it can be read and copied."""
        if ctrl not in self.documents():                  # (its tab was closed in the meantime)
            return
        CommandReportDialog(ctrl, cmd, result, self).exec()

    def delete(self) -> None:
        """Delete key: the active tool decides (node editing deletes nodes, not vectors)."""
        if hasattr(self.canvas.tool, "delete_nodes"):
            self.canvas.tool.delete_nodes()
        else:
            had = bool(self.ctrl.selection)
            on = {o.layer_id for o in self.ctrl.selected_objects() if self.ctrl.editable(o)}
            self.ctrl.delete_selection()
            if had:
                self._remember_repeat(("call", self.delete), "Delete")
            if on:
                from .several import offer_empty_layers
                offer_empty_layers(self.ctrl, self, on)
        self.canvas.update()

    def duplicate(self) -> None:
        objs = self.ctrl.selected_objects()
        if objs:
            g = self.ctrl.settings.grid or 10.0
            copies = [o.copy() for o in objs]
            for o in copies:
                o.transform(Transform.translate(g, -g))
            self.ctrl.add_vectors(copies, "Duplicate")
            self._remember_repeat(("call", self.duplicate), "Duplicate")

    def copy(self) -> None:
        self._to_clipboard(self.ctrl.selected_objects(), self.ctrl.project)

    def cut(self) -> None:
        """Ctrl+X: the selected vectors go to the clipboard and out of the drawing (the ones on a locked or hidden
        layer stay: they cannot be changed)."""
        objs = [o for o in self.ctrl.selected_objects() if self.ctrl.editable(o)]
        if not objs:
            if self.ctrl.selection:
                self.statusBar().showMessage("The selected vectors are on a locked or hidden layer", 5000)
            return
        self._to_clipboard(objs, self.ctrl.project)
        self.ctrl.delete_selection()
        self.canvas.update()

    @staticmethod
    def _to_clipboard(objs, project) -> None:
        from ..core.document import vector_to_dict
        if objs:
            names = {l.id: l.name for l in project.layers}           # (for another project: the layer of the same name)
            QApplication.clipboard().setText(json.dumps({"iyicam-vectors": [vector_to_dict(o) for o in objs],
                                                         "layers": {i: names[i] for i in {o.layer_id for o in objs}
                                                                    if i in names}}))

    @staticmethod
    def _clipboard_has_vectors() -> bool:
        md = QApplication.clipboard().mimeData()
        return QApplication.clipboard().text().startswith('{"iyicam-vectors"') or             (md is not None and bool(_artcam_formats(md)))

    def paste(self) -> None:
        from ..core.document import vector_from_dict
        md = QApplication.clipboard().mimeData()
        if not QApplication.clipboard().text().startswith('{"iyicam-vectors"') and md is not None and _artcam_formats(md):
            self.paste_artcam(md)                   # (vectors copied in ArtCAM)
            return
        try:
            clip_ = json.loads(QApplication.clipboard().text())
            data, names = clip_["iyicam-vectors"], clip_.get("layers") or {}
        except (ValueError, KeyError, TypeError):
            return
        objs = []
        sheet = self.ctrl.sheet
        here = {l.name: l.id for l in self.ctrl.project.layers if sheet is not None and l.applies(sheet)}
        there = {v.id for s in self.ctrl.project.sheets for v in s.vectors}
        for d in data:
            o = vector_from_dict(d)
            if o.id in there:             # (one that was cut out is the same vector still: its toolpaths go on with it)
                o.id = new_id()
            there.add(o.id)
            if self.ctrl.project.layer(o.layer_id) is None:
                o.layer_id = here.get(names.get(o.layer_id), self.ctrl.layer_id)
            objs.append(o)
        if objs:
            self.ctrl.add_vectors(objs, "Paste")
            self._remember_repeat(("call", self.paste), "Paste")

    def paste_artcam(self, md) -> int:
        """Vectors copied in ArtCAM (formats.artclip), put where they were on ArtCAM's model, on the layer of their ArtCAM
        layer's name when this side has one, else on the current layer. How many were put in."""
        from ..formats import artclip
        c = self.ctrl
        got = _artcam_formats(md)
        art = bytes(md.data(got[artclip.ARTVECTOR])) if artclip.ARTVECTOR in got else None
        dgk = bytes(md.data(got[artclip.DGK])) if artclip.DGK in got else None
        contours, layers, lost = artclip.contours_of(art, dgk)
        if not contours:
            QMessageBox.information(self, "Paste", "The vectors copied in ArtCAM could not be read.")
            return 0
        here = {l.name: l.id for l in c.project.layers if l.applies(c.sheet)} if c.sheet is not None else {}
        objs = [VectorObject([ct], here.get(name, c.layer_id), "") for ct, name in zip(contours, layers)]
        c.add_vectors(objs, "Paste from ArtCAM")
        c.select([o.id for o in objs])
        self.statusBar().showMessage(f"{len(objs)} vector(s) pasted from ArtCAM"
                                     + (f"; {lost} could not be read" if lost else ""), 8000)
        if lost:
            QMessageBox.warning(self, "Paste", f"{lost} vector(s) copied in ArtCAM could not be read (a kind of curve "
                                               "iyiCAM does not know yet); the others were pasted.")
        return len(objs)

    # -- toolpaths ----------------------------------------------------------------------------------
    def new_toolpath(self, op_id: str, sheet_group: str = "") -> None:
        if not isinstance(sheet_group, str):             # (a menu passes its own "checked")
            sheet_group = ""
        ctrl = self.ctrl                                  # (the project the window was opened for: not the tab that is open later)
        tool = None
        if ctrl.settings.ask_tool:                        # the tool first, from the tool database, as it is there
            tool = self.ask_tool(ctrl, op_id)
            if tool is None:
                return
        dlg = ToolpathDialog(ctrl, op_id, None, self, sheet_group=sheet_group, tool=tool)
        dlg.check = lambda: self._check_toolpath(ctrl, dlg)

        def made() -> None:
            self._toolpath_made(ctrl, dlg, dlg.toolpath())   # (once: every call makes a new definition with a new id)
        dlg.open_modeless(made)

    def _check_toolpath(self, ctrl, dlg) -> bool:
        """Asked when Calculate is pressed, while the toolpath window is still open: are the vectors closed, can they be cut?
        False: back to the window, as it was set. What was chosen goes with the window (``dlg.verdict``): whatever is wrong
        with the drawing, the toolpath and its settings are kept."""
        t = dlg.peek()
        dlg.verdict = {"hold": None, "select": [], "told": False}
        op = ctrl.registry.operations.get(t.op)
        from . import openwarn
        if op is None:
            return True
        if openwarn.needs_closed(op, t.params):
            objs = openwarn.objects_of(ctrl, t.selection, openwarn.sheets_of(ctrl, t))
            said, ids = openwarn.decide(self, ctrl, objs, f"this {op.label} toolpath")
            if said == "cancel":
                return False
            if said == "select":
                dlg.verdict.update(hold=("Not calculated yet: some of its vectors are open. Close them (Vectors > Edit > Close "
                                         "Vectors), then calculate it again (F5)", ids), select=ids, told=True)
                return True
        said, ids = openwarn.cuttable(self, ctrl, t)
        if said == "change":
            return False
        if said != "go":
            dlg.verdict.update(select=ids, told=True)
        return True

    def _toolpath_made(self, ctrl, dlg, t) -> None:
        """The toolpath of the window goes in the list, whatever came out of it."""
        v = dlg.verdict
        ctrl.add_toolpath(t, v["hold"])
        self._toolpath_done(ctrl, t.id, v)

    def _toolpath_done(self, ctrl, tid: str, v: dict) -> None:
        if v["select"] and ctrl is self.ctrl:
            self._show_vectors(v["select"])
        if not v["told"]:                                    # (what is wrong was said already)
            self._report_for(ctrl, tid)

    def _show_vectors(self, ids: list) -> None:
        """Select these vectors, on the sheet that has the first of them."""
        c = self.ctrl
        ids = set(ids)
        if c.sheet is None or not any(v.id in ids for v in c.sheet.vectors):
            s = next((s for s in c.project.sheets if any(v.id in ids for v in s.vectors)), None)
            if s is None:
                return
            c.set_sheet(s.id)
        c.select([v.id for v in c.sheet.vectors if v.id in ids])

    def show_problem(self, tid: str) -> None:
        """Select the vectors that keep a toolpath from being cut."""
        self._show_vectors(self.ctrl.problem_vectors(tid))

    def ask_tool(self, ctrl, op_id: str, title: str = ""):
        """The tool of a new toolpath, chosen in the tool database (the one chosen last time for this kind is selected);
        None when the choice is cancelled."""
        op = ctrl.registry.operations[op_id]
        last = ctrl.settings.recall(f"toolpath:{op_id}").get("tool_id")
        dlg = ToolDatabaseDialog(ctrl, self, pick=True, select_id=last if ctrl.tools.get(last or "") else None,
                                 title=title or f"Tool for the new {op.label} toolpath")
        if not dlg.exec():
            return None
        return dlg.selected_tool()

    def edit_toolpath(self, tid: str) -> None:
        ctrl = self.ctrl
        t = ctrl.project.toolpath(tid)
        if t is None:
            return
        if t.op not in ctrl.registry.operations:
            QMessageBox.warning(self, "Toolpath", f"The toolpath type '{t.op}' is not available (missing plugin?).")
            return
        dlg = ToolpathDialog(ctrl, t.op, t, self)
        dlg.check = lambda: self._check_toolpath(ctrl, dlg)

        def edited() -> None:
            new = dlg.toolpath()
            if not dlg.keep_old.isChecked():
                if ctrl.apply_toolpath_edit(new, dlg.changed_strategy(), dlg.verdict["hold"], *dlg.from_preset()):
                    self._toolpath_done(ctrl, tid, dlg.verdict)
                    return
                if QMessageBox.question(self, "Toolpath", "This toolpath was deleted while its window was open. Make it again "
                                        "with these settings?", QMessageBox.Yes | QMessageBox.No) != QMessageBox.Yes:
                    return
            # the name was changed and the original stays: a new toolpath
            new.id = new_id()
            new.name = ctrl.unique_toolpath_name(new.name)
            new.sequence = {k: v for k, v in new.sequence.items() if k != "order"}
            self._toolpath_made(ctrl, dlg, new)
        dlg.open_modeless(edited)

    def show_new_toolpaths(self, ids: list) -> None:
        """New toolpaths were made: they are selected in the Toolpaths panel (what Simulate plays when some are selected)
        and the cut order panel shows the first of them, not the toolpath that was shown before."""
        if not ids:
            return
        self.toolpaths_panel.select_ids(ids)
        self.cutorder_panel.show_toolpath(ids[0], only_this=True)

    def _report_for(self, ctrl, tid: str) -> None:
        if ctrl is self.ctrl:
            self._report(tid)

    def _report(self, tid: str) -> None:
        t = self.ctrl.project.toolpath(tid)
        if t is None:
            return
        from ..post.naming import toolpath_name
        shown = toolpath_name(self.ctrl.project, t, self.ctrl.sheet)
        res = self.ctrl.results_for(t)
        errors = [r.error for r in res if r.error]
        warns = list(dict.fromkeys(w for r in res for w in r.warnings if "Traceback" not in w))
        n = sum(len(r.toolpaths) for r in res)
        if errors:
            QMessageBox.warning(self, "Toolpath", "\n".join(errors))
        elif warns and n == 0:
            # (nothing was made because of a setting, a cut depth of 0 ...: a line in the status bar was missed)
            QMessageBox.warning(self, "Toolpath", f"{shown}: no toolpath was made\n\n" + "\n".join(warns))
        elif warns:
            self.statusBar().showMessage(f"{shown}: " + "; ".join(warns), 10000)
        elif n == 0:
            self.statusBar().showMessage(f"{shown}: nothing to machine", 6000)

    def draw_cut_order(self) -> None:
        """Number the cuts by a line drawn over them (the Cut Order panel opens with it: it shows the order as it is made)."""
        self.cut_order()
        if sequenced_toolpaths(self.ctrl):
            self.cutorder_panel.draw_order()
            self.canvas.setFocus()

    def cut_order(self, tid: str | None = None) -> None:
        """Open the cut order panel (on the toolpath ``tid``): the order, the cutting direction and the start points
        of the cuts, shown on the drawing."""
        if not sequenced_toolpaths(self.ctrl):
            QMessageBox.information(self, "Cut order", "Add a profile or engraving toolpath first.")
            return
        s = self.ctrl.settings
        if not any(getattr(s, k) for k in ("show_cut_order", "show_route", "show_directions", "show_starts")):
            for key in ("show_cut_order", "show_directions", "show_starts"):    # (what the panel is about)
                self.set_view(key, True)
        self.cutorder_dock.show()
        self.cutorder_dock.raise_()
        self.cutorder_panel.refresh()
        self.cutorder_panel.show_toolpath(tid)

    def toggle_inner_first(self, on: bool) -> None:
        n = self.ctrl.set_inner_first(on)
        self.statusBar().showMessage(
            ("Inner pieces of all parts are cut first" if on else "Cut part by part")
            + (f" on {n} toolpath(s)" if n else ""), 5000)

    def material_setup(self) -> None:
        """Thickness, Z zero, safe Z, rapid-down clearance and the home position of the project."""
        MaterialDialog(self.ctrl, self).exec()

    def start_points(self, tid: str | None = None) -> None:
        self.cut_order(tid)

    def release_starts(self) -> None:
        self.ctrl.unlock_starts(list(self.ctrl.selection))

    def edit_tabs(self, tid: str) -> None:
        from .tools import TabTool
        self.canvas.set_tool(TabTool(self.canvas, tid))

    def recalculate(self, ids=None) -> None:
        """Calculate all toolpaths again (``ids``: only these), and say which of them could not be made."""
        ids = set(ids) if isinstance(ids, (list, set, tuple)) and ids else None
        if not self._vectors_for_again(ids):
            return
        self.ctrl.recalculate(ids)
        bad = [t.name for t in self.ctrl.project.toolpaths if any(r.error for r in self.ctrl.results_for(t))]
        if bad and not self.ctrl.stale:
            self.statusBar().showMessage(f"{len(bad)} toolpath(s) could not be made: {', '.join(bad[:5])}", 10000)

    def _vectors_for_again(self, ids: set | None) -> bool:
        """One toolpath is calculated again while vectors it does not have are selected on the drawing: does it cut those now?
        Asked for "Calculate again" on it, and for F5 with only it chosen in the list. (F5 did not ask when the toolpath waited to
        be calculated anyway: what was selected for it was left out without a word.) False: nothing is calculated."""
        ctrl = self.ctrl
        one = list(ids) if ids else self.toolpaths_panel.selected_ids()
        t = ctrl.project.toolpath(one[0]) if len(one) == 1 else None
        if t is None:
            return True
        from .openwarn import objects_of, sheets_of
        own = [o.id for o in objects_of(ctrl, t.selection, sheets_of(ctrl, t) if t.selection.mode == "layers" else None)]
        chosen = [o.id for o in ctrl.selected_to_cut()]
        if not own or set(chosen) <= set(own):             # (some of its own are selected: one was moved, looked at ...)
            return True
        from .openwarn import which_vectors
        from ..post.naming import toolpath_name
        new = which_vectors(self, ctrl, toolpath_name(ctrl.project, t, ctrl.sheet), own, chosen)
        if new is None:
            return False
        if set(new) != set(own):
            ctrl.give_vectors(t.id, new)
        return True

    def save_toolpath_template(self) -> None:
        tps = self.ctrl.project.toolpaths
        if not tps:
            return
        fn, _ = save_file(self, self.ctrl.settings, "template", "Save toolpath template", "toolpaths.icamtpl",
                          "Toolpath template (*.icamtpl)")
        if fn:
            from ..cam import tp_template
            self._write_text(fn, tp_template.dump(self.ctrl.project), "Save toolpath template")

    def load_toolpath_template(self) -> None:
        fn = open_file(self, self.ctrl.settings, "template", "Load toolpath template",
                       "Toolpath template (*.icamtpl)")
        if not fn:
            return
        from ..cam import tp_template
        try:
            new = tp_template.read(Path(fn).read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            QMessageBox.warning(self, "Load toolpath template", f"This is not a toolpath template: {exc}")
            return
        if not new:
            return
        with self.ctrl.edit("Load toolpath template", geometry=False):
            made, waiting = tp_template.add(self.ctrl.project, new, self.ctrl.sheet)
        self.ctrl.recalculate({t.id for t in made})        # (the ones that were there are calculated when the person says so)
        self.toolpaths_panel.select_ids([t.id for t in made])
        if waiting:
            QMessageBox.information(self, "Load toolpath template", f"{waiting} toolpath(s) of the template were made on chosen "
                                    "vectors: select the vectors and edit the toolpath to put it on them.")

    def export_gcode(self, ids=None, group: str = "") -> None:
        """Save G-code. ``ids``: the toolpaths to save (a list: the ones chosen on the panel, or a group); without
        them those selected in the Toolpaths panel are ticked."""
        if not isinstance(ids, (list, tuple, set)):      # (a menu or a button passes its own "checked")
            ids = None
        if not self.ctrl.project.toolpaths:
            QMessageBox.information(self, "Save G-code", "Create a toolpath first (Toolpaths ▸ New Toolpath).")
            return
        if self.ctrl.stale and (not ids or self.ctrl.stale_ids & set(ids) or not self.ctrl.results):
            if not self._calculate_again("Save G-code", "save"):
                return
        ids = ids or self.toolpaths_panel.selected_ids()
        ExportDialog(self.ctrl, self, only=set(ids) if ids else None, group=group).exec()

    def open_gcode_folder(self, ctrl: Controller | None = None) -> None:
        """The folder the G-code of this project was last saved in."""
        from .dialogs import show_gcode_folder
        show_gcode_folder(ctrl or self.ctrl, self)

    def simulate(self) -> None:
        """The 2D simulation of the selected toolpaths (all of the sheet when none is selected), as they were calculated:
        the tool runs over the sheet and what it cuts is painted as it goes."""
        self.sim_dock.show()
        self.sim_dock.raise_()
        self.sim_panel.start(play=True)

    def shaded_simulation(self) -> None:
        """The material as the whole job leaves it, shaded (3D), over the sheet: the calculated toolpaths, not again."""
        from ..cam.simulate import shade, simulate
        c = self.ctrl
        tps = self.sim_panel.chosen()                      # (with a G-code file opened over the sheet)
        if not tps:
            QMessageBox.information(self, "Simulate", "There are no calculated toolpaths on this sheet.")
            return
        sh = c.sheet
        prog = QProgressDialog("Simulating material removal...", "Cancel", 0, 100, self)
        prog.setWindowModality(Qt.WindowModal)
        prog.setMinimumDuration(400)

        def progress(k, n):
            prog.setValue(int(100 * k / max(1, n)))
            QApplication.processEvents()

        hm = simulate(tps, sh.width, sh.height, c.project.sheet_thickness(sh), c.settings.sim_resolution,
                      progress, prog.wasCanceled, sh.outline)
        prog.close()
        rgb = shade(hm)
        h, w, _ = rgb.shape
        img = QImage(rgb.tobytes(), w, h, 3 * w, QImage.Format_RGB888).copy()
        self.canvas.sim_image = img
        self.canvas.sim_rect = QRectF(hm.x0 - hm.res / 2, hm.y0 - hm.res / 2, w * hm.res, h * hm.res)
        self.canvas.show_sim = True
        self.sim_action.setChecked(True)
        self.canvas.update()
        st = PathStats()
        for tp in tps:
            st = st.merge(tp.stats(c.project.machine_for(tp)))
        self.statusBar().showMessage(f"Simulation done (resolution {hm.res:.2f} mm). Estimated machining time "
                                     f"{format_time(st.time_s)}", 8000)

    def open_gcode(self, path: str | None = None) -> list:
        """Show an existing G-code file over the sheet (uses the material setup to map coordinates)."""
        from ..cam.gcode_reader import ReadOptions, file_tools, read_gcode
        from ..post.engine import ORIGINS
        if not path:
            path = open_file(self, self.ctrl.settings, "gcode", "Open G-code",
                             "G-code (*.nc *.tap *.ngc *.gcode *.cnc *.txt *.u00 *.eia);;All files (*)")
            if not path:
                return []
        c = self.ctrl
        m, sh = c.project.material, c.sheet
        fx, fy = ORIGINS.get(m.xy_origin, (0.0, 0.0))
        try:
            text = Path(path).read_text(encoding="latin-1", errors="replace")
        except OSError as exc:
            QMessageBox.warning(self, "Open G-code", str(exc))
            return []
        from ..cam.job import project_tools
        opt = ReadOptions(fx * sh.width, fy * sh.height, c.project.sheet_thickness(sh) if m.z_zero == "bottom" else 0.0,
                          file_tools(text, c.tools.tools, project_tools(c.project, sh), path))
        c.backplot = read_gcode(text, opt)
        c.toolpaths_changed.emit()
        st = PathStats()
        for tp in c.backplot:
            st = st.merge(tp.stats(m.machine()))
        self.statusBar().showMessage(f"{Path(path).name}: {len(c.backplot)} tool(s) "
                                     f"({', '.join(dict.fromkeys(tp.tool.label for tp in c.backplot))}), cut length "
                                     f"{c.units.fmt(st.feed_length)}, estimated {format_time(st.time_s)}", 10000)
        return c.backplot

    def clear_backplot(self) -> None:
        self.ctrl.backplot = []
        self.ctrl.toolpaths_changed.emit()

    def clear_simulation(self) -> None:
        self.canvas.sim_image = None
        self.canvas.show_sim = False
        self.sim_action.setChecked(False)
        self.canvas.update()

    def nest(self, group: str | None = None) -> None:
        if not isinstance(group, str):                   # (a menu passes its own "checked")
            group = None
        c = self.ctrl
        if self.nesting_running(c):                      # (one at a time per project: two would move the same parts)
            QMessageBox.information(self, "Nesting", "A nesting of this project is running (see the status bar). Wait "
                                                     "for it or cancel it; other projects can be nested meanwhile.")
            return
        pool = [o for o in (c.selected_objects() or list(c.sheet.vectors)) if c.editable(o)]  # locked layers stay put
        if not pool:
            QMessageBox.information(self, "Nesting", "There are no vectors to nest (vectors on locked layers "
                                                     "are not moved).")
            return
        from . import openwarn
        if not openwarn.ask(self, c, pool, "nesting"):     # (an open outline would be nested as a thin line)
            return
        pool = [o for o in (c.selected_objects() or list(c.sheet.vectors)) if c.editable(o)]   # (closed ones are new)
        extra = [o.id for g in find_duplicates(pool) for o in g[1:]]
        if extra:  # the same shape twice in the same place would be nested as two parts: it looks like a copy
            r = QMessageBox.question(
                self, "Nesting", f"{len(extra)} vector(s) lie exactly on top of another vector (the same shape in the "
                "same place). Nesting would spread them out as separate parts.\n\nDelete the duplicates first?",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
            if r == QMessageBox.Cancel:
                return
            if r == QMessageBox.Yes:
                with c.edit("Delete duplicates"):
                    c.project.remove_vectors(extra)
        dlg = NestingDialog(c, self)
        if group:
            w = dlg.form.widgets.get("target") if hasattr(dlg, "form") else None
            if w is not None and w.findData(f"group:{group}") >= 0:
                w.setCurrentIndex(w.findData(f"group:{group}"))
        if not dlg.exec():
            return
        before = {s.id for s in c.project.sheets}
        start = c.sheet
        bar = self._nest_bar(c)
        try:
            job = dlg.start(lambda out: self._nest_done(c, dlg, out, before, start, bar), bar.show_progress)
        except clip.TooComplex as exc:    # (copies piled on one spot, on the plate or among the parts)
            bar.close_bar()
            QMessageBox.warning(self, "Nesting", f"This cannot be nested:\n{exc}")
            return
        bar.job = job
        self._nest_jobs[id(c)] = job

    def _cancel_nesting(self, ctrl) -> None:
        """Stop the nesting of this project in the background (nothing is put in)."""
        job = getattr(self, "_nest_jobs", {}).get(id(ctrl))
        if job is not None and job.running:
            job.cancel()

    def wait_nesting(self, ctrl=None, seconds: float | None = None) -> None:
        """(tests, scripts) Wait for the nestings in the background (of this project, or all), the interface going on."""
        for k, job in list(getattr(self, "_nest_jobs", {}).items()):
            if ctrl is None or k == id(ctrl):
                job.wait(seconds)

    def nesting_running(self, ctrl=None) -> bool:
        """Whether a nesting of this project (any, with None) is running in the background."""
        jobs = getattr(self, "_nest_jobs", {})
        return any(j.running for k, j in jobs.items() if ctrl is None or k == id(ctrl))

    def _nest_bar(self, c):
        """The progress of a nesting in the background, in the status bar: what it nests, how far, Cancel."""
        from PySide6.QtWidgets import QHBoxLayout, QProgressBar, QToolButton, QWidget
        if not hasattr(self, "_nest_jobs"):
            self._nest_jobs = {}
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(4, 0, 4, 0)
        label = QLabel(f"Nesting {c.title}")
        bar = QProgressBar()
        bar.setRange(0, 1000)
        bar.setMaximumWidth(160)
        bar.setTextVisible(True)
        stop = QToolButton()
        stop.setText("Cancel")
        stop.setToolTip("Stop this nesting: nothing is changed")
        now = QToolButton()
        now.setText("Finish now")
        now.setToolTip("Stop looking for a better layout: the best one so far is put in")
        now.clicked.connect(lambda: (w.job.enough(), now.setEnabled(False)) if w.job is not None else None)
        lay.addWidget(label)
        lay.addWidget(bar)
        lay.addWidget(now)
        lay.addWidget(stop)
        w.job = None

        def show_progress(k, n):
            bar.setValue(int(1000 * min(1.0, k / max(1, n))))
            bar.setFormat(f"{100 * k / max(1, n):.0f} %")

        def close_bar():
            self.statusBar().removeWidget(w)
            w.deleteLater()
        stop.clicked.connect(lambda: w.job.cancel() if w.job is not None else None)
        w.show_progress, w.close_bar = show_progress, close_bar
        self.statusBar().addPermanentWidget(w)
        w.show()
        return w

    def _nest_done(self, c, dlg, out, before, start, bar) -> None:
        """A nesting in the background is over (it was put into its project by then, or not)."""
        bar.close_bar()
        self._nest_jobs.pop(id(c), None)
        if out is None or c not in self.documents():        # (cancelled, refused, or the project was closed)
            return
        made = [s for s in out.sheets if s.id not in before]
        used = [s for s in out.sheets if s.id in before]
        joined = self._group_new_sheets(made, start, used, c)
        r = out.result
        lines = [f"Placed {out.placed} part(s) on {r.sheets} plate(s):"]
        from ..nesting.parts import not_parts
        from ..nesting.usage import usage_lines
        for sh, u in zip(out.sheets, r.utilization):
            lines.append(f"  {sh.name}: {u * 100:.1f}% used")
            lines += usage_lines(sh, skip=not_parts(c.project, sh))                     # (how much of the sheet the layout takes, a strip at its end apart)
        for sh, n, missing in out.holes:
            lines.append(f"  {sh.name}: {n} screw hole(s)" + (f", {missing} found no free place" if missing else ""))
        if out.lines:
            from ..nesting import align
            lines += ["", "Alignment lines (write these values on the sheet beside them):"]
            for m in out.lines:
                lines += [f"  {m.sheet.name}, {edge}: {text}" for edge, text in align.rows(c.project, m.sheet, c.units.fmt, tr)]
                lines += [f"  ⚠ {n}" for n in align.notes(m)]
        if out.squeezed:
            lines += ["", "Squeezed in:"] + squeeze_lines(out.parts, out.squeezed)
        if out.unplaced:
            lines.append(f"\n{out.unplaced} part(s) did not fit.")
        bought = out.plate_lines(c.units.fmt)              # (what it comes to in plates, when there were sizes to choose from)
        if bought:
            lines += ["", *bought]
        if made:
            lines.append(f"\n{len(made)} new sheet(s)" + (f" in the group {joined}" + (" (with the sheet it was nested "
                         "on)" if used else "") + "." if joined else ", in no group."))
        # (said in a window that does not stop the work: the nesting ran while you were working)
        box = QMessageBox(QMessageBox.Information, f"Nesting {c.title}", "\n".join(lines), QMessageBox.Ok, self)
        box.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.setModal(False)
        box.show()
        self._nest_report = box
        if self.ctrl is c:
            self.canvas.zoom_extents()

    def _group_new_sheets(self, made: list, start, used: list | None = None, c=None) -> str:
        """After a nesting that made new sheets: which group they go into (asked; the group of the sheet the nesting started
        on is offered first).  The sheets that were nested onto (the one it started on) go into a group chosen too.  On
        an isolated group they are the group's, nothing is asked."""
        from ..core.scope import group_new_sheets, groups_of_scope, scope_of
        c = c or self.ctrl
        if not made:
            return ""
        if scope_of(start):
            with c.edit("Group the new sheets", geometry=False):
                return group_new_sheets(c.project, made, None, start, used)
        dlg = NewSheetsGroupDialog(len(made), start.group if start is not None else "",
                                   groups_of_scope(c.project, ""), self, used=len(used or []))
        if not dlg.exec():
            choice = None if start is not None and start.group else ""
        else:
            choice = dlg.choice()
        with c.edit("Group the new sheets", geometry=False):
            name = group_new_sheets(c.project, made, choice, start, used)
        c.refresh_stale()
        c.toolpaths_changed.emit()
        c.sheet_changed.emit()
        return name

    def stock_from_selection(self) -> None:
        items = self.ctrl.stock_from_selection()
        if items:
            QMessageBox.information(self, "Stock", f"Added {len(items)} plate(s) to the stock.")
        else:
            QMessageBox.information(self, "Stock", "Select closed vectors that outline the plates first.")

    def leftover_to_stock(self) -> None:
        dlg = LeftoverDialog(self.ctrl, self)
        if dlg.exec():
            items = self.ctrl.leftover_to_stock(self.ctrl.sheet, *dlg.values())
            msg = (f"Added {len(items)} plate(s) to the stock: " + ", ".join(
                f"{it.width:.0f} x {it.height:.0f}" for it in items)) if items else \
                "Nothing worth keeping is left on this sheet."
            QMessageBox.information(self, "Stock", msg)

    def sheet_outline_from_selection(self) -> None:
        if not self.ctrl.set_sheet_outline_from_selection():
            QMessageBox.information(self, "Sheet outline", "Select the closed vectors that outline the plate "
                                    "(and its holes) first.")
        else:
            self.canvas.zoom_extents()

    def export_image(self) -> None:
        fn, _ = save_file(self, self.ctrl.settings, "export", "Export image", f"{self.ctrl.project.name}.png",
                          "PNG image (*.png);;JPEG image (*.jpg)")
        if fn:
            self.canvas.grab().save(fn)

    def toolpath_length(self, which: str = "") -> None:
        """How many metres the selected toolpaths, those of the sheet or all of them go."""
        from .length_dialog import ToolpathLengthDialog
        if getattr(self, "_length_dialog", None) is None:
            self._length_dialog = ToolpathLengthDialog(self)
        self._length_dialog.open_for(which if isinstance(which, str) else "")

    def removed_material(self) -> None:
        """The volume of the material the toolpaths cut away, toolpath by toolpath."""
        from .volume_dialog import RemovedMaterialDialog
        if self.ctrl.stale and self.ctrl.settings.auto_recalculate:
            self.ctrl.recalculate()
        dlg = RemovedMaterialDialog(self.ctrl, self)
        dlg.calculate()
        dlg.exec()

    def job_report(self) -> None:
        c = self.ctrl
        p = c.project
        if c.stale and not self._calculate_again("Job report", "report"):
            return
        fn, _ = save_file(self, self.ctrl.settings, "export", "Job report", f"{p.name}_report.html", "HTML (*.html)")
        if fn and self._write_text(fn, job_report_html(c), "Job report"):
            QDesktopServices.openUrl(QUrl.fromLocalFile(fn))

    def _write_text(self, fn: str, text: str, title: str) -> bool:
        """Write a file the person named; when it cannot be written it is said."""
        try:
            Path(fn).write_text(text, encoding="utf-8")
        except OSError as exc:
            QMessageBox.warning(self, title, f"Could not write the file: {exc}")
            return False
        return True

    def _calculate_again(self, title: str, what: str) -> bool:
        """The toolpaths are old: what was calculated is used as it is, they are calculated again only when the person says so
        (or when nothing was calculated yet). False: it was given up."""
        if not self.ctrl.results:
            self.ctrl.recalculate()
            return True
        r = QMessageBox.question(
            self, title, "The drawing or the settings changed after the toolpaths were calculated.\n\n"
            f"Yes: calculate them again first.\nNo: {what} the toolpaths as they were calculated.",
            QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, QMessageBox.No)
        if r == QMessageBox.Yes:
            self.ctrl.recalculate()
        return r != QMessageBox.Cancel

    # -- help -----------------------------------------------------------------------------------------
    def shortcuts_help(self) -> None:
        rows = [f"<tr><td><b>{TOOL_KEYS[n]}</b></td><td>{TOOL_LABELS[n]}</td></tr>" for n in TOOL_KEYS if TOOL_KEYS[n]]
        extra = [("F", "Zoom extents"), ("Shift+F", "Zoom selection"), ("Mouse wheel", "Zoom at cursor"),
                 ("Middle drag / Space+drag", "Pan"), ("Esc", "Back to the select tool"), ("Del", "Delete"),
                 ("Arrows", "Nudge (Shift x10, Ctrl x0.1)"), ("F5", "Recalculate toolpaths"), ("F6", "Simulate"),
                 ("F7 / F8", "Snap to grid / vectors"), ("Shift+F8 / Shift+F7", "Snap to alignments / edges"),
                 ("Alt (while dragging)", "No snapping"), ("Ctrl+D", "Duplicate"), ("Ctrl+J", "Join vectors"),
                 ("Ctrl+N / Ctrl+O", "New project / open project (each in a tab)"),
                 ("Ctrl+W", "Close tab"), ("Ctrl+Shift+T", "Reopen closed tab"),
                 ("Ctrl+PgUp / Ctrl+PgDown", "Previous / next tab"), ("Middle-click a tab", "Close it"),
                 ("Ctrl+Shift+O", "Offset"), ("Ctrl+G / Ctrl+Shift+G", "Group / ungroup"),
                 ("Ctrl+X / Ctrl+C / Ctrl+V", "Cut / copy / paste vectors (also between tabs)"),
                 ("Ctrl+drag a vector", "Copy it while moving (Ctrl+click toggles the selection)"),
                 ("Right-click a vector", "Cut, copy, paste, transform, arrange, edit nodes, new toolpath"),
                 ("Alt+F7 / F8 / F9 / F10 / F11", "Transform panel: position / rotate / scale and mirror / size / slant"),
                 ("Ctrl+M / Ctrl+Shift+R", "Move... / Rotate... by numbers"),
                 ("Ctrl+R", "Repeat the last action (the same values, on the selection)"),
                 ("Ctrl+Y / Ctrl+Shift+Z", "Redo"),
                 ("Edit > Keyboard Shortcuts...", "Change the shortcut of any function"),
                 ("O", "Draw the cut order: hold the button and draw a line over the cuts"),
                 ("Ctrl+Alt+O", "Cut order panel: order, directions and start points on the drawing"),
                 ("B", "Start point tool: click or drag on a vector to start its cut there"),
                 ("] / [", "Start point at the next / previous corner (of the selected vectors)")]
        rows += [f"<tr><td><b>{k}</b></td><td>{v}</td></tr>" for k, v in extra]
        QMessageBox.information(self, "Keyboard shortcuts", "<table>" + "".join(rows) + "</table>")

    def about(self) -> None:
        QMessageBox.about(self, "About iyiCAM",
                          f"<h3>iyiCAM {__version__}</h3><p>Modular 2D / 2.5D CAM for CNC routers.</p>"
                          "<p>Vector layers, sheets, toolpaths (profile, pocket, drill, engrave, V-carve), "
                          "true shape nesting, template post-processors and a Python plugin API.</p>"
                          "<p>G-code moves a machine: check every program in the preview before you run it. "
                          "The software is provided as is; see Help > Licence and disclaimer.</p>")

    def show_legal(self) -> None:
        from .legal_dialog import LegalDialog
        dlg = LegalDialog(self)
        dlg.agree.hide()
        dlg.ok.setEnabled(True)
        dlg.exec()

    def closeEvent(self, ev) -> None:
        keep = self.tabs.currentIndex()
        ev.ignore()                            # (an error on the way never closes the window with unsaved work in it)
        for c in self.documents():
            if not self.confirm_discard(c):
                self.activate(c)
                return
        for c in self.documents():
            c._recalc.stop()                   # (no calculation may start in a window that is closing)
            self._cancel_nesting(c)
        s = self.ctrl.settings
        files = [(i, str(c.project.path)) for i, c in enumerate(self.documents()) if c.project.path is not None]
        s.open_tabs = [f for _, f in files]
        s.active_tab = next((n for n, (i, _) in enumerate(files) if i == keep), 0)
        s.window_state = bytes(self.saveState().toBase64()).decode()
        s.window_geometry = bytes(self.saveGeometry().toBase64()).decode()
        try:
            s.save()
        except OSError:
            pass
        from . import recovery
        recovery.drop_all_of_this_program()            # (closed on purpose: nothing to recover)
        ev.accept()


def _artcam_formats(md) -> dict[str, str]:
    """The formats of vectors copied in ArtCAM on the clipboard: ``{ArtCAM's name: Qt's name}``."""
    from ..formats import artclip
    out = {}
    for f in md.formats():
        for name in (artclip.ARTVECTOR, artclip.DGK):
            if f == name or f.endswith(f'value="{name}"'):
                out[name] = f
    return out


def job_report_html(ctrl) -> str:
    """The job report in the units and the language of the window (``cam.jobreport``)."""
    from ..cam.jobreport import job_report_html as page
    return page(ctrl.project, ctrl.results, fmt=ctrl.units.fmt, tr=tr, old=ctrl.stale_ids if ctrl.stale else ())
