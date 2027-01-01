"""Document controller: the single source of truth shared by canvas, panels and dialogs."""
from __future__ import annotations

import time
from contextlib import contextmanager
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from ..cam.job import ComputeCancelled, ComputeResult, compute_all, refresh_order_warnings, sheet_toolpaths, sheets_for
from ..core import clip, paths, placement, vectorops
from ..core.commands import Command, CommandContext, CommandError, run_command
from ..core.document import XY_ORIGINS, Project, Sheet, ToolpathDef, VectorObject
from ..core.geom import Pt, Transform
from ..core.registry import REGISTRY, Registry
from ..core.stock import StockItem, normalized
from ..core.tooling import ToolLibrary
from ..core.undo import UndoStack
from ..core.vecgroups import follow_to
from ..nesting.parts import lines_and_waste
from ..nesting.stock import leftover_of_sheet, stock_from_vectors
from .busy import run_busy
from .cutcontrol import CutControl, CutPreview
from .settings import Settings, Units


class Controller(CutControl, QObject):
    changed = Signal()            # document content changed (vectors, layers, sheets, material)
    selection_changed = Signal()
    sheet_changed = Signal()      # active sheet switched
    toolpaths_changed = Signal()  # toolpath definitions or results changed
    toolpaths_added = Signal(list)  # new toolpaths were made (their ids): the panels show them
    project_replaced = Signal()   # new / opened project
    message = Signal(str)
    command_result = Signal(object)   # a command handed back a report to show: (command, result dict)
    repeatable = Signal(str, object)  # something was done by hand: (what, how to do it again to what is selected then): Ctrl+R
    units_changed = Signal()      # the display units of every document changed (they are a setting of the window)
    cut_view_changed = Signal()   # the cut that is looked at, or the preview of a cut order, changed (redraw)
    order_draft = Signal(object)  # an order being clicked on the drawing: (toolpath id, keys, picked keys), None when done
    order_inside_first_changed = Signal(bool)  # "insides first" of numbering by clicking was switched (on the drawing: I)

    AUTO_LIMIT_S = 1.5  # stop auto recalculation when a full calculation is slower than this
    last_result: dict | None = None   # what the last command that ran handed back (``CommandContext.result()``)

    def __init__(self, registry: Registry = REGISTRY, settings: Settings | None = None,
                 tools: ToolLibrary | None = None):
        """One document. The settings and the tool library are shared by the documents of a window (the tabs):
        pass the ones of the first."""
        super().__init__()
        self.registry = registry
        self.settings = settings or Settings()
        self._units = Units(self.settings.units, self.settings.feed_units)
        self.tools = tools if tools is not None else ToolLibrary.load_or_default(paths.tools_file())
        self.undo_stack = UndoStack()
        self.project = Project()
        self.sheet_id = self.project.sheets[0].id
        self.layer_id = self.project.layers[0].id
        self.selection: list[str] = []
        self.results: dict[tuple[str, str], ComputeResult] = {}
        self.backplot: list = []  # toolpaths read from an existing G-code file (display / simulation only)
        self.stale = False
        self._sigs: dict[str, str] = {}         # toolpath id -> what it depended on when it was calculated
        self._removed: dict[str, tuple[str, dict]] = {}    # deleted toolpath id -> (the same, its results): for undo
        self.stale_ids: set[str] = set()        # the toolpaths whose own vectors or settings changed since
        self.dirty = False
        self.last_compute_s = 0.0
        self.busy_parent = None       # the window the "please wait" window of a long calculation belongs to
        self.cut_preview: CutPreview | None = None    # a toolpath calculated with other cut order settings (shown only)
        self.focus_cut: str | None = None             # the cut (vector contour key) the cut order panel points at
        self.focus_tid: str | None = None             # the toolpath the cut order panel shows: only its order on the drawing
        self._computing = False
        self._compute_again = False
        self._order_seen: tuple | None = None
        self.toolpaths_changed.connect(self._follow_order)            # (first: before the panels show the warnings)
        self._recalc = QTimer(self)
        self._recalc.setSingleShot(True)
        self._recalc.setInterval(250)
        self._recalc.timeout.connect(self._auto_recalculate)

    def _follow_order(self) -> None:
        """The toolpaths were put in another order (or one was switched on or off): what is said about the order follows."""
        now = tuple((t.id, t.enabled) for t in self.project.toolpaths)
        if now != self._order_seen:
            self._order_seen = now
            if self.results:
                refresh_order_warnings(self.project, self.results)

    def _busy_window(self):
        """The window the progress box belongs to, unless that is gone (a timer can fire while a window closes)."""
        w = self.busy_parent
        try:
            from shiboken6 import isValid
            return w if w is not None and isValid(w) else None
        except ImportError:
            return w

    # -- convenience ------------------------------------------------------------------
    @property
    def sheet(self) -> Sheet:
        s = self.project.sheet(self.sheet_id) if self.sheet_id is not None else None
        if s is None:
            if not self.project.sheets:            # (a blank project: no sheet yet; an empty one that is no part of it)
                if getattr(self, "_no_sheet", None) is None:
                    self._no_sheet = Sheet("(no sheet)", 0.0, 0.0)
                self._no_sheet.vectors = []
                return self._no_sheet
            s = self.project.sheets[0]
            self.sheet_id = s.id
        return s

    @property
    def has_sheet(self) -> bool:
        """Whether the project has a sheet to draw on (a blank one has none until one is added)."""
        return bool(self.project.sheets)

    @property
    def layer(self):
        l = self.project.layer(self.layer_id)
        if l is None or not l.applies(self.sheet):         # (a layer that is not on this sheet is not the current one)
            l = next(iter(self.project.layers_for(self.sheet)), None) or self.project.layers[0]
            self.layer_id = l.id
        return l

    @property
    def units(self) -> Units:
        if self._units.name != self.settings.units or self._units.feed != self.settings.feed_units:
            self._units = Units(self.settings.units, self.settings.feed_units)   # (changed through the settings, perhaps in another tab)
        return self._units

    @property
    def pristine(self) -> bool:
        """A new, untouched document: opening a file may take its place (a tab that was never used)."""
        p = self.project
        return (p.path is None and not self.dirty and not p.toolpaths and not self.undo_stack.can_undo
                and not any(s.vectors for s in p.sheets))

    @property
    def title(self) -> str:
        p = self.project
        return p.path.stem if p.path else p.name

    def selected_objects(self) -> list[VectorObject]:
        s = self.sheet
        return s.pick(self.selection)

    def selected_to_cut(self) -> list[VectorObject]:
        """The selected vectors that are seen on the drawing: what a toolpath of "the selected vectors" is made of. (One left
        selected on a layer that was hidden afterwards is not seen to be selected, so it is not cut.)"""
        out = []
        for o in self.selected_objects():
            layer = self.project.layer(o.layer_id)
            if layer is None or (layer.visible and layer.applies(self.sheet)):
                out.append(o)
        return out

    def editable(self, obj: VectorObject) -> bool:
        layer = self.project.layer(obj.layer_id)
        return layer is None or (layer.visible and not layer.locked and layer.applies(self.sheet))

    # -- project lifecycle -----------------------------------------------------------------
    def _replace(self, project: Project, calculate: bool | None = None) -> None:
        """Show this project. ``calculate``: whether its toolpaths are calculated when none are kept with it (a new project, one
        that was imported); None: a project that was saved, for which the setting decides. Kept toolpaths are never
        calculated again here, also when they are old."""
        from ..core.scope import fix_toolpaths
        fix_toolpaths(project)                     # (a file saved before: toolpaths of an isolated group's sheets left outside it)
        self.cut_preview = None
        self.focus_cut = None
        self.focus_tid = None
        self.project = project
        self.sheet_id = project.sheets[0].id if project.sheets else None
        self.layer_id = project.layers[0].id
        self.selection = []
        self.results = {}
        self._sigs = {}
        self._removed = {}
        self.stale = bool(project.toolpaths)
        self.stale_ids = {t.id for t in project.toolpaths}
        self.undo_stack.clear()
        self.dirty = False
        self.project_replaced.emit()
        self.sheet_changed.emit()
        self.changed.emit()
        self.selection_changed.emit()
        self.toolpaths_changed.emit()
        kept = self._kept_results(project)
        if kept is not None:                       # (the toolpaths as they were calculated and saved: not calculated again)
            self.results, sigs = kept
            if sigs is None:
                self._mark_calculated({t.id for t in project.toolpaths})
            else:                                  # (the ones that were old when they were saved still are)
                self._sigs = sigs
                self.refresh_stale()
            self.toolpaths_changed.emit()
        elif project.toolpaths:
            if calculate is None:
                calculate = self.settings.calculate_on_open
            if calculate:
                self.recalculate()
            else:
                self.message.emit("The file has no calculated toolpaths: Toolpaths > Recalculate All (F5) calculates them")

    def new_project(self, width: float = 600.0, height: float = 400.0, thickness: float = 18.0, template: str = "",
                    values: dict | None = None) -> None:
        """A new project: blank with this size, or started by the template (a plugin's way to start a project)."""
        from ..core import presets
        p = presets.create(width, height, thickness, template, values, self.registry)
        self._apply_material_defaults(p)
        self._replace(p, calculate=True)

    def sheet_sizes(self) -> list[tuple[str, float, float]]:
        """The sheet sizes on offer: the person's list, the built-in ones, and what plugins add."""
        from ..core import presets
        return presets.sizes(self.settings.sheet_presets, self.registry)

    MATERIAL_MEMORY = ("z_zero", "xy_origin", "safe_z", "clearance", "home_x", "home_y", "home_z", "rapid_rate")

    def _apply_material_defaults(self, p: Project) -> None:
        """A new project starts with the material setup (heights, zero, origin, home) that was set last."""
        v = self.settings.recall("material")
        m = p.material
        try:
            if v.get("z_zero") in ("top", "bottom"):
                m.z_zero = v["z_zero"]
            if v.get("xy_origin") in XY_ORIGINS:
                m.xy_origin = v["xy_origin"]
            for name, attr, low in (("safe_z", "safe_z", 0.1), ("clearance", "clearance", 0.0),
                                    ("rapid_rate", "rapid_rate", 1.0)):
                if isinstance(v.get(name), (int, float)) and not isinstance(v.get(name), bool) and v[name] >= low:
                    setattr(m, attr, float(v[name]))
            home = [v.get("home_x"), v.get("home_y"), v.get("home_z")]
            if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in home):
                m.home = tuple(float(x) for x in home)
        except (TypeError, ValueError):
            pass

    def open_project(self, path: str | Path) -> None:
        p = Project.load(path)
        self.registry.emit("project_loaded", p)
        self._replace(p)
        self.settings.add_recent(str(path))

    @staticmethod
    def _kept_results(project: Project) -> tuple[dict, dict | None] | None:
        """The calculated toolpaths kept in the file the project came from, and what each was calculated from (None: all are of
        the project as it is)."""
        from ..cam import store
        d = getattr(project, "calc_cache", None)
        if not d or not project.toolpaths:
            return None
        try:
            if d.get("version") != store.VERSION:
                return None
            if store.usable(project, d):
                return store.results_from_dict(d), None
            sigs = dict(d["sigs"]) if isinstance(d.get("sigs"), dict) else {}
            for t in project.toolpaths:                    # (kept by a version whose signatures had more in them)
                if t.id in sigs and sigs[t.id] == store.toolpath_signature(project, t, everything=True):
                    sigs[t.id] = store.toolpath_signature(project, t)
            return store.results_from_dict(d), sigs
        except (AttributeError, KeyError, TypeError, ValueError, IndexError):     # (a file of another version: as one without)
            return None

    def kept_toolpaths(self) -> dict | None:
        """The calculated toolpaths as they are kept in a file: also the old ones, as they were calculated."""
        if not self.results or not self.project.toolpaths:
            return None
        from ..cam import store
        self.refresh_stale()
        return store.results_to_dict(self.project, self.results, self._sigs, not self.stale)

    def project_file(self, path: str | Path) -> Path:
        """The file a project named ``path`` is saved in: ``Plaka 1.5`` is ``Plaka 1.5.icam`` (the .5 is no kind of file), the
        ending of a drawing it was read from is replaced (``logo.dxf``: ``logo.icam``)."""
        path = Path(path)
        if path.suffix.lower() == ".icam":
            return path
        drawing = path.suffix.lower() in (".art", ".3dp") or self.registry.importer_for(path.suffix) is not None
        return path.with_suffix(".icam") if drawing else path.with_name(path.name + ".icam")

    def save_project(self, path: str | Path | None = None) -> Path:
        path = self.project_file(path or self.project.path)
        self.project.save(path, self.kept_toolpaths())          # (what is calculated is kept in the file, as it is)
        self.registry.emit("project_saved", self.project)
        self.dirty = False
        self.settings.add_recent(str(path))
        self.changed.emit()
        return path

    # -- editing ------------------------------------------------------------------------------
    @contextmanager
    def edit(self, label: str, geometry: bool = True):
        """Wrap a modification: undo checkpoint before, notifications after."""
        self.undo_stack.checkpoint(self.project, label)
        try:
            yield self.project
        except Exception:
            self.undo_stack.rollback(self.project)
            raise
        if self.undo_stack.unchanged(self.project):   # (nothing changed: no step that Undo would take back for nothing)
            self.undo_stack.discard_last()
            return
        self.dirty = True
        self._after_change(geometry)

    def _after_change(self, geometry: bool = True) -> None:
        _ = self.layer   # a current layer that is gone (undone, deleted) is replaced by the first one
        if self.sheet is not None:
            # a vector put on a layer that is not there on this sheet (one of another side of the project: an isolated
            # group of sheets has layers of its own) would be drawn nowhere and be in no layer: it goes to this
            # side's layer of that name (core.scope)
            from ..core import scope
            scope.fix_layers(self.project, [self.sheet])
            scope.fix_toolpaths(self.project)              # (a toolpath of one isolated group's sheets is that group's)
        if self.cut_preview is not None:      # (a preview is of the document as it was)
            self.cut_preview = None
            self.cut_view_changed.emit()
        self.selection = [v.id for v in self.sheet.pick(self.selection)]
        self.changed.emit()
        self.selection_changed.emit()
        if geometry and self.project.toolpaths:
            self.refresh_stale()          # (only the toolpaths whose own vectors changed are old)
            self.toolpaths_changed.emit()
            if self.settings.auto_recalculate and self.last_compute_s < self.AUTO_LIMIT_S:
                self._recalc.start()

    def notify(self, geometry: bool = True) -> None:
        """Announce changes made without :meth:`edit` (call ``checkpoint`` first)."""
        self.dirty = True
        self._after_change(geometry)

    def checkpoint(self, label: str) -> None:
        self.undo_stack.checkpoint(self.project, label)

    def _keep_revisions(self) -> dict:
        """The revision numbers of the G-code files (and the folder they were saved in) are not part of what undo takes back: a
        number that was used is not used again."""
        import copy
        return {k: copy.deepcopy(self.project.metadata[k]) for k in ("revisions", "gcode_folder") if k in self.project.metadata}

    def undo(self) -> None:
        kept = self._keep_revisions()
        if self.undo_stack.undo(self.project):
            self.project.metadata.update(kept)
            self._after_undo()

    def redo(self) -> None:
        kept = self._keep_revisions()
        if self.undo_stack.redo(self.project):
            self.project.metadata.update(kept)
            self._after_undo()

    def _after_undo(self) -> None:
        if self.project.sheet(self.sheet_id) is None:
            self.sheet_id = self.project.sheets[0].id if self.project.sheets else None
            self.sheet_changed.emit()
        for t in self.project.toolpaths:                 # (one that was deleted is there again)
            if t.id in self._removed and not any(k[0] == t.id for k in self.results):
                self._sigs[t.id], kept = self._removed.pop(t.id)
                self.results.update(kept)
        self.dirty = True
        self._after_change(True)
        self.toolpaths_changed.emit()

    # -- selection --------------------------------------------------------------------------------
    def select(self, ids, mode: str = "replace") -> None:
        ids = [v.id for v in self.sheet.pick(ids)]
        if mode == "replace":
            new = list(dict.fromkeys(ids))
        elif mode == "add":
            new = list(dict.fromkeys(self.selection + ids))
        elif mode == "toggle":
            cur = dict.fromkeys(self.selection)             # (an ordered set: thousands are toggled at once)
            for i in ids:
                if i in cur:
                    del cur[i]
                else:
                    cur[i] = None
            new = list(cur)
        else:  # remove
            gone = set(ids)
            new = [i for i in self.selection if i not in gone]
        if new != self.selection:
            self.selection = new
            self.selection_changed.emit()
            self.registry.emit("selection_changed", self.project, list(new))

    def add_first_sheet(self, width: float, height: float, thickness: float | None = None, name: str = "") -> Sheet:
        """A sheet of this size (and its own thickness) added and opened."""
        with self.edit("Add sheet", geometry=False):
            s = self.project.add_sheet(name or None, width, height, thickness)   # (its own thickness: given, else the last sheet's)
        self.sheet_id = None
        self.set_sheet(s.id)
        return s

    def set_sheet(self, sid: str) -> None:
        if sid != self.sheet_id and self.project.sheet(sid) is not None:
            self.sheet_id = sid
            self.selection = []
            self._layer_of_side()
            self.clear_cut_preview()                    # (a preview is of the sheet it was made for)
            self.set_focus_cut(None)
            self.sheet_changed.emit()
            self.selection_changed.emit()
            self.changed.emit()

    def _layer_of_side(self) -> None:
        """The current layer is one that is there on the sheet open (another side of the project has layers of its own:
        core.scope): the layer of the same name there, else its first one."""
        sh = self.sheet
        l = self.project.layer(self.layer_id) if self.layer_id else None
        if sh is None or (l is not None and l.applies(sh)):
            return
        here = self.project.layers_for(sh)
        same = next((x for x in here if l is not None and x.name == l.name), None)
        if same or here:
            self.layer_id = (same or here[0]).id

    def set_layer(self, lid: str) -> None:
        self.layer_id = lid
        self.changed.emit()

    # -- vectors -----------------------------------------------------------------------------------
    def add_vectors(self, objs: list[VectorObject], label: str = "Add vectors", select: bool = True) -> None:
        objs = [o for o in objs if o.prune()]   # a vector of nothing is not added
        if not objs:
            return
        if not self.project.sheets:             # (a blank project: there is nothing to put them on yet)
            self.message.emit("Add a sheet first (Sheets panel: +): a blank project has no sheet to draw on")
            return
        with self.edit(label):
            self.sheet.vectors.extend(objs)
            follow_to(self.project, self.sheet, [o.id for o in objs])      # (cut out of another sheet and pasted here)
        if select:
            self.select([o.id for o in objs])

    # -- stock of plates (leftovers and sheet sizes that jobs are nested onto) --------------------------
    def set_stock(self, items: list[StockItem], label: str = "Edit stock") -> None:
        with self.edit(label, geometry=False):
            self.project.stock = list(items)

    def add_stock(self, items: list[StockItem], label: str = "Add to stock") -> None:
        with self.edit(label, geometry=False):
            self.project.stock.extend(items)

    def stock_from_selection(self, quantity: int = 1, leftover: bool = True) -> list[StockItem]:
        """Plates drawn as closed vectors: each outline is a plate, closed vectors inside it are its holes."""
        items = stock_from_vectors(self.selected_objects(), quantity, leftover)
        if items:
            self.add_stock(items, "Add selected vectors to stock")
        return items

    def leftover_to_stock(self, sheet: Sheet | None = None, clearance: float = 3.0, min_width: float = 30.0,
                          min_area: float = 2500.0) -> list[StockItem]:
        """What is left of a sheet once its parts are cut out, added to the stock as plates."""
        sheet = sheet or self.sheet
        items = leftover_of_sheet(sheet, clearance, min_width, min_area, skip=lines_and_waste(self.project, sheet))
        if items:
            self.add_stock(items, "Add leftover to stock")
        return items

    @staticmethod
    def _apply_outline(s: Sheet, outline: list[list[Pt]] | None) -> None:
        if not outline:
            s.outline = None
            return
        outline = clip.normalize(outline)
        w, h, norm = normalized(outline)
        T = Transform.translate(-min(x for poly in outline for x, _ in poly),
                                -min(y for poly in outline for _, y in poly))
        for v in s.vectors:
            v.transform(T)
        s.width, s.height, s.outline = w, h, norm

    def set_sheet_outline(self, outline: list[list[Pt]] | None, sheet: Sheet | None = None) -> None:
        """Make the sheet a plate of any shape (``None``: a plain rectangle again).

        The outline is given in sheet coordinates; the sheet is moved so the outline starts at the
        origin, with everything on it, and the sheet size becomes the size of the outline."""
        with self.edit("Sheet outline"):
            self._apply_outline(sheet or self.sheet, outline)

    def set_sheet_outline_from_selection(self) -> bool:
        """The selected closed vectors become the outline of the sheet (and are used up doing so)."""
        objs = [o for o in self.selected_objects() if any(c.closed for c in o.contours)]
        polys = clip.normalize([p for o in objs for p in vectorops.region([c for c in o.contours if c.closed])])
        if not polys:
            return False
        ids = {o.id for o in objs}
        with self.edit("Sheet outline"):
            self.sheet.vectors = [v for v in self.sheet.vectors if v.id not in ids]
            self._apply_outline(self.sheet, polys)
        self.select([])
        return True

    def delete_selection(self) -> None:
        ids = [o.id for o in self.selected_objects() if self.editable(o)]
        if not ids:
            return
        with self.edit("Delete"):
            self.project.remove_vectors(ids)
        self.select([])

    MAX_COPIES = 20000    # vectors one transformation may make: more is a mistake that would only hang the program

    def transform_selection(self, T: Transform, copies: int = 0, label: str = "Transform") -> bool:
        """Apply ``T`` to the selected vectors (one undo step). With ``copies`` > 0 the vectors stay as they are and
        that many copies are made, the first one moved by ``T``, the second by ``T`` twice, and so on; the last
        copies are selected, so that applying it again goes on from there. Whether anything was done."""
        objs = [o for o in self.selected_objects() if self.editable(o)]
        if not objs:
            self.message.emit("Select the vectors first")
            return False
        if abs(T.det) < 1e-12:
            self.message.emit("That would flatten the vectors to nothing")
            return False
        if placement.is_identity(T):          # (copies on the very spot of the vectors would only be a pile)
            return False
        if copies <= 0:
            with self.edit(label):
                for o in objs:
                    o.transform(T)
            return True
        if copies * len(objs) > self.MAX_COPIES:
            self.message.emit(f"That would make {copies * len(objs)} vectors; at most {self.MAX_COPIES} are made at once")
            return False
        last: list[VectorObject] = []
        with self.edit(label):
            step = Transform.identity()
            for k in range(copies):
                step = T @ step                   # (from the original each time: no error builds up)
                made = []
                for o in objs:
                    n = o.copy()
                    n.transform(step)
                    if n.prune():
                        self.sheet.vectors.append(n)
                        made.append(n)
                last = made or last
        self.select([n.id for n in last])
        return True

    def run_command(self, cmd: Command, values: dict | None = None, show_report: bool = True) -> bool:
        """Run a vector command as one undo step.  What it handed back is in :attr:`last_result`; a report in it is shown in a
        window (``show_report=False``: not, for a script that reads :attr:`last_result` itself)."""
        ctx = CommandContext(self.project, self.sheet, [o.id for o in self.selected_objects()
                                                        if self.editable(o)], self.layer_id)
        # (what the toolpaths of this sheet cut, for the commands that keep clear of it: screw holes)
        enabled = {t.id for t in self.project.toolpaths if getattr(t, "enabled", True)}
        ctx.toolpaths = [tp for (tid, sid), r in self.results.items() if sid == self.sheet.id and tid in enabled
                         for tp in (r.toolpaths if r is not None else [])]
        nt = getattr(self, "node_tool", None)         # (nodes picked in the node tool: the lines between them)
        ctx.nodes = nt.picked() if nt is not None else {}
        self.undo_stack.checkpoint(self.project, cmd.label.rstrip("."))
        try:
            run_command(cmd, ctx, values)
        except CommandError as exc:
            if self.undo_stack.unchanged(self.project):
                self.undo_stack.discard_last()
            else:   # it had already changed something when it found it cannot go on: back to how it was
                self.undo_stack.rollback(self.project)
                self._after_change(True)
            self.message.emit(str(exc))
            return False
        except Exception:
            self.undo_stack.rollback(self.project)
            raise
        result = ctx.result()
        self.last_result = result                                   # (what the command handed back: the console returns it)
        nothing = self.undo_stack.unchanged(self.project)
        if nothing:                                                 # (a measuring or a command that found nothing to do:
            self.undo_stack.discard_last()                          #  no step that Undo would take back for nothing)
        # (the status bar keeps one text: every message in it, not only the last one that overwrote the others)
        said = ctx.messages + ["⚠ " + w for w in ctx.warnings]
        if said:
            self.message.emit(" · ".join(said))
        if not nothing:
            self.dirty = True
        if ctx.new_selection is not None:
            self.selection = [v.id for v in self.sheet.pick(ctx.new_selection)]
        self._after_change(not nothing)
        if result["report"] and show_report:
            self.command_result.emit((cmd, result))                 # (after the drawing is up to date: the window opens over it)
        return True

    # -- toolpaths -----------------------------------------------------------------------------------
    def hold_toolpath(self, tid: str, why: str, vector_ids: list[str]) -> None:
        """The toolpath is in the list but not calculated, with what is to be put right first said on it: it is calculated when
        the person asks for it (F5)."""
        t = self.project.toolpath(tid)
        if t is None:
            return
        self.results = {k: v for k, v in self.results.items() if k[0] != tid}
        for s in sheets_for(self.project, t):
            self.results[(tid, s.id)] = ComputeResult(error=why, problem_vectors=list(vector_ids))
        self._sigs.pop(tid, None)                              # (not calculated: old until it is)
        self.refresh_stale()
        self.toolpaths_changed.emit()

    def problem_vectors(self, tid: str) -> list[str]:
        """The vectors that keep a toolpath from being cut (those that are still there)."""
        ids = [i for (t, _s), r in self.results.items() if t == tid for i in r.problem_vectors]
        return [i for i in dict.fromkeys(ids) if self.find_vector(i) is not None]

    def unique_toolpath_name(self, name: str) -> str:
        """``name``, or with a number after it when a toolpath is already called that."""
        taken = {t.name for t in self.project.toolpaths}
        out, n = name, 2
        while out in taken:
            out, n = f"{name} {n}", n + 1
        return out

    def add_toolpath(self, tdef: ToolpathDef, hold: tuple[str, list[str]] | None = None) -> None:
        """``hold``: ``(why, vectors)``: it is not calculated yet (:meth:`hold_toolpath`)."""
        # a new toolpath starts with the default cut order (strategy, inner pieces first, direction, start points ...):
        # nothing chosen for another toolpath is carried over. Only the cutting directions set on purpose as the default
        # ("Use these for new toolpaths too" of the directions table) are used.
        if self.settings.strategy_directions and "directions" not in tdef.sequence:
            tdef.sequence["directions"] = dict(self.settings.strategy_directions)
        self._default_grouping(tdef)
        from ..core.scope import scope_new_toolpath
        scope_new_toolpath(self.project, tdef, self.sheet)     # (made on a sheet of an isolated group: the group's)
        with self.edit(f"Add toolpath {tdef.name}", geometry=False):
            self.project.toolpaths.append(tdef)
        if hold is not None:
            self.hold_toolpath(tdef.id, *hold)
        else:
            self.recalculate({tdef.id})
        self.toolpaths_added.emit([tdef.id])

    def _default_grouping(self, tdef: ToolpathDef) -> None:
        """A new toolpath that cuts vector by vector takes the inner pieces order of Preferences (part by part unless
        set: a vector's inner pieces, then its outline)."""
        g = getattr(self.settings, "inner_grouping", "part")
        if "grouping" not in tdef.sequence and g in ("part", "depth"):
            tdef.sequence["grouping"] = g

    def add_toolpaths(self, tdefs: list[ToolpathDef], label: str = "Add toolpaths") -> None:
        """Several new toolpaths at once (a package): one undo step, one calculation."""
        if not tdefs:
            return
        for t in tdefs:
            if self.settings.strategy_directions and "directions" not in t.sequence:
                t.sequence["directions"] = dict(self.settings.strategy_directions)
            self._default_grouping(t)
        from ..core.scope import scope_new_toolpath
        for t in tdefs:
            scope_new_toolpath(self.project, t, self.sheet)
        with self.edit(label, geometry=False):
            self.project.toolpaths.extend(tdefs)
        self.recalculate({t.id for t in tdefs})
        self.toolpaths_added.emit([t.id for t in tdefs])

    def replace_toolpath(self, tdef: ToolpathDef) -> None:
        with self.edit(f"Edit toolpath {tdef.name}", geometry=False):
            self.project.toolpaths = [tdef if t.id == tdef.id else t for t in self.project.toolpaths]
        self.recalculate({tdef.id})

    #: what the toolpath window edits (the rest of a toolpath: its order, group, whether it is on, is not touched by it)
    EDITED_BY_WINDOW = ("name", "tool", "params", "selection", "sheet_ids", "sheet_group", "safe_z", "clearance", "corner_stop")

    def apply_toolpath_edit(self, edited: ToolpathDef, strategy: str | None = None,
                            hold: tuple[str, list[str]] | None = None, sequence: dict | None = None,
                            group: str | None = None) -> bool:
        """The toolpath window was accepted: its fields are put on the toolpath as it is *now* (what changed meanwhile, like the
        cut order or the group, stays). ``strategy``: the cut order strategy, when it was changed in the window; ``sequence`` and
        ``group``: what a preset put on in the window set of them. False when the toolpath is gone."""
        cur = self.project.toolpath(edited.id)
        if cur is None:
            return False
        before = self._before_retune(cur)
        with self.edit(f"Edit toolpath {edited.name}", geometry=False):
            for f in self.EDITED_BY_WINDOW:
                setattr(cur, f, getattr(edited, f))
            cur.sequence.update(sequence or {})
            if strategy:
                cur.sequence["strategy"] = strategy
            if group is not None:
                cur.group = group
        if hold is not None:
            self.hold_toolpath(cur.id, *hold)
        elif not self._retune(cur, *before):        # (only the safe Z, the feeds, the spindle changed: no calculation)
            self.recalculate({cur.id})
        return True

    def give_vectors(self, tid: str, vector_ids: list[str]) -> bool:
        """The toolpath cuts these vectors from now on (one undo step); it is not calculated here."""
        from ..core.tpvectors import give
        t = self.project.toolpath(tid)
        if t is None:
            return False
        with self.edit(f"Edit toolpath {t.name}", geometry=False):
            give(self.project, t, vector_ids)
        self.toolpaths_changed.emit()
        return True

    # -- what changes without a calculation (cam/retune.py) -----------------------------------------------
    def _before_retune(self, t: ToolpathDef) -> tuple:
        """What :meth:`_retune` needs to know of a toolpath before it is changed: whether it was as calculated, its tool and
        the safe Z it was calculated with."""
        import copy
        fresh = bool(self.results_for(t)) and t.id in self._sigs and self._sigs[t.id] == self._signature(t)
        return fresh, copy.deepcopy(t.tool), t.safe_z, self.project.material.safe_z

    def _retune(self, t: ToolpathDef, fresh: bool, old_tool, old_own, old_project_safe: float) -> bool:
        """When a toolpath that was as calculated changed only in what the moves carry (its safe Z, or the project's that it
        follows, its feed and plunge rates, the spindle, the tool number), those go into its moves and it stays as calculated:
        True. Anything else (the tool's size, a depth, the vectors): False, it has to be calculated again."""
        import copy
        from ..cam import retune
        if not fresh or not retune.same_path(old_tool, t.tool):
            return False
        # as it was, but for those: is that what it was calculated as?
        was = copy.deepcopy(t)
        was.tool, was.safe_z = copy.deepcopy(old_tool), old_own
        m = self.project.material
        now_safe = m.safe_z
        m.safe_z = old_project_safe
        try:
            same = self._signature(was) == self._sigs.get(t.id)
        finally:
            m.safe_z = now_safe
        if not same:
            return False
        old_safe = old_own if old_own is not None else old_project_safe
        new_safe = t.safe_z if t.safe_z is not None else now_safe
        for r in self.results_for(t):
            for tp in (r.toolpaths if r is not None else []):
                if retune.same_path(tp.tool, old_tool):       # (a second tool of the toolpath, a clearing one, keeps its own)
                    retune.retune(tp, old_tool, t.tool, old_safe, new_safe)
        self._mark_calculated({t.id})
        self.toolpaths_changed.emit()
        return True

    def retune_toolpath(self, tid: str, values: dict) -> bool:
        """Change what a calculated toolpath can change without being calculated again (``values``: ``name``, ``safe_z``
        (None: the project's), ``feed_rate``, ``plunge_rate``, ``spindle_speed``, ``number``), as one undo step. True when the
        moves took them; False when the toolpath was not as calculated (it is changed and waits for Recalculate)."""
        return self.retune_toolpaths([tid], values) == 1

    def retune_toolpaths(self, ids, values: dict) -> int:
        """The same for several toolpaths at once (:meth:`retune_toolpath`), one undo step; how many took it into their moves."""
        chosen = set(ids)
        todo = [t for t in self.project.toolpaths if t.id in chosen]
        if not todo:
            return 0
        for t in todo:
            safe = values.get("safe_z", t.safe_z)
            clear = t.clearance if t.clearance is not None else self.project.material.clearance
            if safe is not None and clear > safe + 1e-9:
                raise ValueError("The rapid-down clearance cannot be higher than the safe Z")
        before = [self._before_retune(t) for t in todo]
        with self.edit(f"Values of {todo[0].name}" if len(todo) == 1 else "Values of several toolpaths", geometry=False):
            for t in todo:
                if values.get("name"):
                    t.name = str(values["name"])
                if "safe_z" in values:
                    t.safe_z = values["safe_z"]
                tool = t.tool.copy() if hasattr(t.tool, "copy") else t.tool
                for k in ("feed_rate", "plunge_rate", "spindle_speed", "number"):
                    if k in values and values[k] is not None:
                        setattr(tool, k, type(getattr(tool, k))(values[k]))
                tool.id = t.tool.id
                t.tool = tool
        took = sum(1 for t, was in zip(todo, before) if self._retune(t, *was))
        if took < len(todo):
            self.refresh_stale()
            self.toolpaths_changed.emit()
        return took

    def retune_project_safe_z(self, fresh: dict) -> int:
        """Material Setup changed the project's safe Z: the toolpaths that follow it and were as calculated (``fresh``: id ->
        what :meth:`_before_retune` said before the change) take it into their moves. How many did."""
        n = 0
        for t in self.project.toolpaths:
            if t.id in fresh and self._retune(t, *fresh[t.id]):
                n += 1
        return n

    def remove_toolpaths(self, ids: set[str]) -> None:
        with self.edit("Delete toolpath", geometry=False):
            self.project.toolpaths = [t for t in self.project.toolpaths if t.id not in ids]
        self._toolpaths_went(ids)

    def remove_layers(self, ids, move_to: str | None = None) -> int:
        """Delete layers (one undo step); their vectors go with them, or to the layer ``move_to``. How many went."""
        p = self.project
        ids = [i for i in ids if p.layer(i) is not None and i != move_to]
        if not ids:
            return 0
        with self.edit("Delete layer" if len(ids) == 1 else "Delete layers"):
            for lid in ids:
                p.remove_layer(lid, move_to)
            if self.layer_id in ids:
                self.layer_id = move_to or p.layers[0].id
                self._layer_of_side()
        return len(ids)

    def remove_sheet(self, sid: str) -> None:
        """Delete a sheet with the toolpaths that are its alone (one undo step gives them all back)."""
        self.remove_sheets([sid])

    def remove_sheets(self, ids) -> None:
        """Delete sheets with the toolpaths that are theirs alone, one undo step. Deleting every sheet leaves an empty one of
        the size of the first."""
        results, sigs = dict(self.results), dict(self._sigs)
        ids = [s.id for s in self.project.sheets if s.id in set(ids)]
        if not ids:
            return
        size = self.project.sheets[0]
        with self.edit("Delete sheet" if len(ids) == 1 else "Delete sheets"):
            went = {t.id for sid in ids for t in self.project.remove_sheet(sid)}
            left = self.project.sheets
            if len(left) == 1 and not left[0].vectors and left[0].thickness is None and left[0].id != size.id:
                left[0].width, left[0].height, left[0].thickness = size.width, size.height, size.thickness
        if went:
            self.results.update({k: r for k, r in results.items() if k[0] in went})     # (the change let go of them: kept for undo)
            self._sigs.update({t: s for t, s in sigs.items() if t in went})
            self._toolpaths_went(went)
            self.message.emit(f"Toolpaths deleted with the sheet: {len(went)} (Undo brings them back)")

    def _toolpaths_went(self, ids: set[str]) -> None:
        for tid in ids:                                  # (undo gives it back as calculated as it was)
            kept = {k: v for k, v in self.results.items() if k[0] == tid}
            if kept and (sig := self._sigs.pop(tid, None)):
                self._removed[tid] = (sig, kept)
        self.results = {k: v for k, v in self.results.items() if k[0] not in ids}
        if not self.project.toolpaths:
            self.stale = False                           # (nothing is left that could be old)
        self.toolpaths_changed.emit()

    # -- groups of toolpaths -----------------------------------------------------------------------------
    def groups(self) -> list[str]:
        """The names of the groups, in the order their first toolpath comes."""
        return list(dict.fromkeys(t.group for t in self.project.toolpaths if t.group))

    def group_ids(self, name: str) -> list[str]:
        return [t.id for t in self.project.toolpaths if t.group == name]

    def set_group(self, ids, name: str) -> int:
        """Put the toolpaths in the group ``name`` ("" takes them out of their group). How many changed."""
        name = (name or "").strip()
        ids = set(ids)
        todo = [t for t in self.project.toolpaths if t.id in ids and t.group != name]
        if not todo:
            return 0
        with self.edit("Group toolpaths" if name else "Ungroup toolpaths", geometry=False):
            for t in todo:
                t.group = name
        self.toolpaths_changed.emit()
        return len(todo)

    def rename_group(self, old: str, new: str) -> int:
        return self.set_group(self.group_ids(old), new) if new.strip() else 0

    def enable_only(self, ids, enabled: bool = True) -> None:
        """Switch the toolpaths ``ids`` on (``enabled``) and every other off: only they are saved and shown."""
        ids = set(ids)
        with self.edit("Switch toolpaths", geometry=False):
            for t in self.project.toolpaths:
                t.enabled = (t.id in ids) == enabled
        self.toolpaths_changed.emit()

    def move_sheet(self, sid: str, delta: int) -> bool:
        """Move a sheet up (-1) or down (1) in the list: the order of the sheets is the order of their files and of their numbers."""
        sh = self.project.sheets
        i = next((k for k, s in enumerate(sh) if s.id == sid), None)
        if i is None or not 0 <= i + delta < len(sh):
            return False
        with self.edit("Reorder sheets", geometry=False):
            sh[i], sh[i + delta] = sh[i + delta], sh[i]
        self.sheet_changed.emit()
        return True

    # -- groups of sheets --------------------------------------------------------------------------------
    def sheet_groups(self) -> list[str]:
        """The names of the groups of sheets, in the order their first sheet comes."""
        return list(dict.fromkeys(s.group for s in self.project.sheets if s.group))

    def sheets_in(self, name: str) -> list[Sheet]:
        return [s for s in self.project.sheets if s.group == name]

    def set_sheet_group(self, ids, name: str) -> int:
        """Put the sheets in the group ``name`` ("" takes them out of their group). How many changed. A toolpath of a group that
        is left without a sheet calculates nothing until sheets are put in it again."""
        name = (name or "").strip()
        ids = set(ids)
        todo = [s for s in self.project.sheets if s.id in ids and s.group != name]
        if not todo:
            return 0
        from ..core.scope import set_group
        with self.edit("Group sheets" if name else "Ungroup sheets", geometry=False):
            set_group(self.project, [s.id for s in todo], name)
        self.refresh_stale()
        self.toolpaths_changed.emit()
        self.sheet_changed.emit()
        self.calc_if_auto()
        return len(todo)

    def rename_sheet_group(self, old: str, new: str) -> None:
        """A group's new name, on its sheets and on the layers and toolpaths that are its."""
        from ..core.scope import rename_group
        new = (new or "").strip()
        if not new or new == old:
            return
        if any(s.group == new for s in self.project.sheets):
            self.message.emit(f"There is a group named {new} already: choose another name")
            return
        with self.edit("Rename group", geometry=False):
            rename_group(self.project, old, new)
        self.toolpaths_changed.emit()
        self.sheet_changed.emit()

    def isolate(self, ids) -> str:
        """Isolate the sheets (their group, or a new group of them): see core.scope.  The name of the group."""
        from ..core.scope import isolate
        with self.edit("Isolate", geometry=False):
            name = isolate(self.project, ids)
        self._after_isolation()
        return name

    def unisolate(self, group: str) -> None:
        from ..core.scope import unisolate
        with self.edit("End isolation", geometry=False):
            unisolate(self.project, group)
        self._after_isolation()

    def _after_isolation(self) -> None:
        self.dirty = True
        if self.layer_id is not None and self.sheet is not None:
            l = self.project.layer(self.layer_id)
            if l is None or not l.applies(self.sheet):       # (the current layer is one of the sheet's side)
                here = self.project.layers_for(self.sheet)
                self.layer_id = here[0].id if here else self.layer_id
        self.refresh_stale()
        self.toolpaths_changed.emit()
        self.sheet_changed.emit()
        self.changed.emit()
        self.calc_if_auto()

    def arrange_sheets(self, order: list[str], groups: dict[str, str]) -> bool:
        """The sheets in a new order (``order``: their ids) and their groups (``groups``: id -> group, "" for none), as the
        sheets panel was dragged: one undo step. False when nothing changes."""
        sh = {s.id: s for s in self.project.sheets}
        new = [sh[i] for i in order if i in sh] + [s for s in self.project.sheets if s.id not in set(order)]
        same = [s.id for s in new] == [s.id for s in self.project.sheets] and \
            all(sh[i].group == (groups.get(i, sh[i].group) or "") for i in sh)
        if same:
            return False
        from ..core.scope import set_group
        with self.edit("Arrange sheets", geometry=False):
            self.project.sheets = new
            by_group: dict[str, list[str]] = {}
            for i, g in groups.items():
                if i in sh:
                    by_group.setdefault((g or "").strip(), []).append(i)
            for g, ids in by_group.items():                  # (into an isolated group: isolated with it; out: not)
                set_group(self.project, ids, g)
        self.refresh_stale()
        self.toolpaths_changed.emit()
        self.sheet_changed.emit()
        self.calc_if_auto()
        return True

    def move_toolpath(self, tid: str, delta: int, listed=None) -> None:
        """A toolpath ``delta`` places on (or back) in the order. ``listed``: the ids the person sees; the others are not
        counted (a step past the toolpath of another sheet would change nothing in the list)."""
        tps = self.project.toolpaths
        seen = [k for k, t in enumerate(tps) if listed is None or t.id in listed or t.id == tid]
        at = next((n for n, k in enumerate(seen) if tps[k].id == tid), None)
        if at is None or not 0 <= at + delta < len(seen):
            return
        with self.edit("Reorder toolpaths", geometry=False):
            tps.insert(seen[at + delta], tps.pop(seen[at]))
        self.toolpaths_changed.emit()

    def set_toolpath_order(self, ids: list[str]) -> bool:
        """Put the toolpaths in the order of ``ids`` (the ones not listed keep their places after them); one undo step.
        The order is the order they are cut in and named by. Whether it changed."""
        tps = self.project.toolpaths
        by_id = {t.id: t for t in tps}
        new = [by_id[i] for i in ids if i in by_id]
        new += [t for t in tps if t.id not in set(ids)]
        if [t.id for t in new] == [t.id for t in tps]:
            return False
        with self.edit("Reorder toolpaths", geometry=False):
            self.project.toolpaths[:] = new
        self.toolpaths_changed.emit()
        return True

    def recalculate(self, only: set[str] | None = None, force_smart: set[str] | None = None,
                    apply_starts: bool = True) -> dict:
        """Calculate the toolpaths. A calculation that takes more than a moment runs in a thread: the program
        stays alive and a window with a Cancel button appears (nothing is changed when it is cancelled)."""
        if self._computing:   # asked from inside the event loop of a calculation that is running
            self._compute_again = True
            return {}
        # the calculation that a change asked for a moment later is this one: a change that calculates at once (a start
        # point placed, ...) left it waiting, and when the calculation took longer than its wait it came due in the
        # middle and everything was calculated again after it
        pending = self._recalc.isActive()
        self._recalc.stop()
        t0 = time.perf_counter()
        events: list = []
        state: dict = {}

        def progress(k, n, name):
            state["k"], state["n"], state["label"] = k, n, f"Calculating {name} ({k + 1} of {n})..."

        self._computing = True
        try:
            res = run_busy(lambda: compute_all(self.project, self.registry, only, self.results, force_smart,
                                               cancel=lambda: state["cancel"].is_set(), progress=progress,
                                               events=events),
                           self._busy_window(), "Calculating toolpaths...", ComputeCancelled, state=state)
        except ComputeCancelled:
            self.stale = True
            self.message.emit("Calculation cancelled: Toolpaths > Recalculate All (F5) calculates again")
            self.toolpaths_changed.emit()
            return {}
        finally:
            self._computing = False
        for hook, args in events:   # the hooks of plugins run here, not in the thread
            self.registry.emit(hook, *args)
        if only is None:
            self.results = res
            self.stale = False
            self.last_compute_s = time.perf_counter() - t0
        else:
            self.results = {k: v for k, v in self.results.items() if k[0] not in only}
            self.results.update(res)
        self._store_orders(res)                    # (first: an order that is kept is one of the things they are calculated from)
        self._mark_calculated({t.id for t in self.project.toolpaths} if only is None else set(only))
        before = set(self.stale_ids)
        if apply_starts and self._apply_start_updates(res, force_smart or set()):
            # the vectors now carry the start points; toolpaths sharing them follow: also those that were not asked for
            # (a new toolpath that moves the start points of vectors other toolpaths cut must not leave them red)
            followers = self.refresh_stale() - before
            return self.recalculate(None if only is None else set(only) | followers, apply_starts=False)
        self.toolpaths_changed.emit()
        if self._compute_again:   # something asked for a calculation while this one ran
            self._compute_again = False
            return self.recalculate()
        if pending and self.stale_ids & {t.id for t in self.project.toolpaths}:
            self._recalc.start()  # (what this calculation left out is still to be done)
        return res

    # -- cut order and start points -------------------------------------------------------------
    def _store_orders(self, res: dict) -> None:
        """Remember the calculated order: it is what a frozen order or a manual edit starts from."""
        for t in self.project.toolpaths:
            orders = [res[(t.id, s.id)].order for s in sheets_for(self.project, t)
                      if (t.id, s.id) in res and res[(t.id, s.id)].order is not None]
            if orders:
                t.sequence["order"] = [k for o in orders for k in o]

    def _apply_start_updates(self, res: dict, forced: set[str]) -> bool:
        """Write smart start points into the vectors (a new node where needed)."""
        from ..core import vectorops
        from ..core.geom import dist
        updates = {}
        for (tid, _), r in res.items():
            t = self.project.toolpath(tid)
            if t is not None and r.start_updates and (t.sequence.get("smart_starts") or tid in forced):
                updates.update(r.start_updates)
        if not updates:
            return False
        if forced:
            self.undo_stack.checkpoint(self.project, "Optimise start points")
        changed = 0
        for key, q in updates.items():
            vid, ci = key.rsplit(":", 1)
            o = self.find_vector(vid)
            ci = int(ci)
            if o is None or ci >= len(o.contours) or ci in o.locked_starts:
                continue
            c = vectorops.set_start_point(o.contours[ci], q)
            if dist(c.start, o.contours[ci].start) > 1e-3:
                o.contours[ci] = c
                changed += 1
        if not changed:
            if forced:
                self.undo_stack.discard_last()
            return False
        self.dirty = True
        self.changed.emit()
        if forced:
            self.message.emit(f"Moved {changed} start point(s)")
        return True

    def find_vector(self, vid: str) -> VectorObject | None:
        for s in self.project.sheets:
            o = s.vector(vid)
            if o is not None:
                return o
        return None

    def set_sequence(self, tid: str, **changes) -> None:
        """Change cut order / start point settings of a toolpath and recalculate it (this is a command: the
        panel calls it when the person presses Apply)."""
        t = self.project.toolpath(tid)
        if t is None:
            return
        with self.edit("Cut order settings", geometry=False):
            t.sequence.update(changes)
        self.recalculate({tid})

    def reset_order(self, tid: str, **changes) -> None:
        """Forget the order the toolpath has (a hand-made one too) and order it again from nothing with its
        settings (``changes`` are applied with it)."""
        self.set_sequence(tid, order=[], auto_order=True, **changes)

    def calc_if_auto(self, only: set[str] | None = None) -> None:
        """What an edit does about the toolpaths: they are calculated again only when the setting says so
        (otherwise they are marked as old and the person calculates when ready: F5)."""
        if self.stale and self.settings.auto_recalculate:
            self.recalculate(only)

    def inner_first(self) -> bool:
        """Whether the toolpaths of the project that cut vector by vector cut the inner pieces first (no such
        toolpath: the default, yes)."""
        from ..cam.profile import ProfileOp
        tps = [t for t in self.project.toolpaths
               if (op := self.registry.operations.get(t.op)) is not None and issubclass(op, ProfileOp)]
        return all(t.sequence.get("grouping", "depth") == "depth" for t in tps)

    def set_inner_first(self, on: bool) -> int:
        """Cut the inner pieces of all parts first (``on``) or part by part, on every toolpath of the project
        that cuts vector by vector (new toolpaths start with the default, inner pieces first). Returns how many
        toolpaths changed."""
        from ..cam.profile import ProfileOp
        grouping = "depth" if on else "part"
        ids = set()
        todo = [t for t in self.project.toolpaths
                if (op := self.registry.operations.get(t.op)) is not None and issubclass(op, ProfileOp)
                and t.sequence.get("grouping", "depth") != grouping]
        if todo:                                          # (no undo step, and nothing made dirty, when nothing changes)
            with self.edit("Cut order: inner pieces first" if on else "Cut order: part by part", geometry=False):
                for t in todo:
                    t.sequence["grouping"] = grouping
                    ids.add(t.id)
        if ids:
            self.recalculate(ids)
        return len(ids)

    def reorder_now(self, tid: str) -> None:
        """Order the cuts with the toolpath's strategy once (a frozen order stays frozen)."""
        self.set_sequence(tid, order=[])

    def optimise_starts(self, tids: set[str]) -> None:
        """Move the start points of the toolpaths' vectors to the best places, once."""
        self.recalculate(set(tids), force_smart=set(tids))

    def cut_order(self, tid: str, sheet: Sheet | None = None) -> list[str]:
        """Cut keys of a toolpath on a sheet, in machining order."""
        t = self.project.toolpath(tid)
        s = sheet or self.sheet
        if t is None:
            return []
        on_sheet = {f"{o.id}:{i}" for o in self.project.vectors_for(t, s) for i in range(len(o.contours))}
        return [k for k in t.sequence.get("order", []) if k in on_sheet]

    def sheet_cut_keys(self, tid: str, sheet: Sheet | None = None) -> list[str]:
        """The cuts of a toolpath on a sheet in the order they are made; cuts the stored order does not have yet (a
        project opened with kept toolpaths, vectors added since) follow in the order the calculation made them."""
        t = self.project.toolpath(tid)
        s = sheet or self.sheet
        if t is None:
            return []
        mine = self.cut_order(tid, s)
        known = set(mine)
        res = self.results.get((tid, s.id))
        made = list(res.order or []) if res is not None else []
        keys = [f"{o.id}:{i}" for o in self.project.vectors_for(t, s) for i, c in enumerate(o.contours) if c.segs]
        valid = set(keys)
        extra = [k for k in dict.fromkeys(made) if k in valid and k not in known]
        known |= set(extra)
        return mine + extra + [k for k in keys if k not in known]

    def set_sheet_order(self, tid: str, new_mine: list[str], sheet: Sheet | None = None) -> None:
        """Cut this sheet's cuts of a toolpath in the order ``new_mine`` (the other sheets keep theirs); freezes the order."""
        t = self.project.toolpath(tid)
        if t is None or not new_mine:
            return
        want = set(new_mine)
        it = iter(new_mine)
        order = [next(it) if k in want else k for k in t.sequence.get("order", [])]
        order += list(it)                       # (cuts the stored order did not have)
        if order == list(t.sequence.get("order", [])) and t.sequence.get("auto_order") is False:
            return
        self.set_sequence(tid, order=order, auto_order=False)

    def numbered_keys(self, tid: str) -> tuple[list[str], int]:
        """``(keys, n)``: this sheet's cuts of a toolpath in the order the cut order panel numbers them (the first ``n``,
        each the number of its place) and after them the contours that have no cut (too small for the tool, not
        calculated yet). Places given by hand (the panel's rows, the clicked numbers) are places in this list."""
        from ..cam import cutinfo
        shown = [c["key"] for c in cutinfo.first_per_key(self.cuts_of(tid))]
        seen = set(shown)
        rest = [k for k in self.sheet_cut_keys(tid) if k not in seen]
        if not shown:
            return rest, len(rest)                   # (nothing calculated: every contour is numbered as it is stored)
        return shown + rest, len(shown)

    def containment_parents(self, tid: str) -> dict[str, str]:
        """``{inner: outline}``: the closed contour of this sheet's vectors of a toolpath that lies around each contour
        (the innermost one); contours with nothing around them are not in it."""
        from ..cam import sequence as seq
        t = self.project.toolpath(tid)
        if t is None:
            return {}
        items = [seq.SeqItem(f"{o.id}:{i}", c) for o in self.project.vectors_for(t, self.sheet)
                 for i, c in enumerate(o.contours) if c.segs]
        seq.containment(items)
        return {it.key: it.parent for it in items if it.parent is not None}

    def outline_first(self, tid: str, order: list[str], parents: dict[str, str] | None = None) -> list[tuple[str, str]]:
        """``(outline, inner)`` for every closed contour that ``order`` cuts before a cut inside it (a hole of the part, a
        piece in a hole): the part would come loose before its inside is cut. The calculation always cuts the inside first,
        so such an order is changed when it is applied. ``parents``: :meth:`containment_parents`, when it is at hand
        (finding what lies in what is the slow part)."""
        if parents is None:
            parents = self.containment_parents(tid)
        pos = {k: i for i, k in enumerate(order)}
        return [(p, k) for k, p in parents.items() if k in pos and p in pos and pos[p] < pos[k]]

    def set_manual_order(self, tid: str, index: int, picked: list[str]) -> None:
        """Cut ``picked`` from position ``index`` (0 based, a row of the cut order panel) on; freezes the order."""
        from ..cam.sequence import manual_from
        if self.project.toolpath(tid) is not None:
            self.set_sheet_order(tid, manual_from(self.numbered_keys(tid)[0], index, picked))

    def set_start_point(self, vid: str, ci: int, point, lock: bool = True) -> None:
        """Start a vector contour at ``point`` (a new node where there is none) and keep it there."""
        from ..core import vectorops
        o = self.find_vector(vid)
        if o is None or not 0 <= ci < len(o.contours) or not o.contours[ci].closed:
            return
        with self.edit("Set start point"):
            o.contours[ci] = vectorops.set_start_point(o.contours[ci], point)
            if lock and ci not in o.locked_starts:
                o.locked_starts.append(ci)

    def unlock_starts(self, ids: list[str]) -> None:
        objs = [o for o in (self.find_vector(i) for i in ids) if o is not None and o.locked_starts]
        if not objs:
            return
        with self.edit("Unlock start points"):
            for o in objs:
                o.locked_starts = []

    def _auto_recalculate(self) -> None:
        if self.stale:
            old = self.stale_ids & {t.id for t in self.project.toolpaths}
            self.recalculate(old if old and self.results and len(old) < len(self.project.toolpaths) else None)

    # -- which toolpaths are old ---------------------------------------------------------------------
    def _signature(self, t) -> str:
        from ..cam.store import toolpath_signature
        try:
            return toolpath_signature(self.project, t)
        except Exception:      # noqa: BLE001  (a toolpath that cannot be described is taken as changed)
            return ""

    def _mark_calculated(self, ids: set[str]) -> None:
        """The toolpaths ``ids`` are as they were calculated now."""
        for t in self.project.toolpaths:
            if t.id in ids:
                self._sigs[t.id] = self._signature(t)
        self.refresh_stale()

    def refresh_stale(self) -> set[str]:
        """Which toolpaths changed (their own vectors, sheets or settings) since they were calculated, or have no result on a
        sheet with vectors of theirs; ``stale`` is whether any did."""
        tps = self.project.toolpaths
        self._sigs = {k: v for k, v in self._sigs.items() if any(t.id == k for t in tps)}
        self.stale_ids = {t.id for t in tps if not self._sigs.get(t.id) or self._sigs[t.id] != self._signature(t)
                          or any((t.id, s.id) not in self.results and self.project.vectors_for(t, s)
                                 for s in sheets_for(self.project, t))}
        self.stale = bool(self.stale_ids)
        return self.stale_ids

    def sheet_toolpaths(self, sheet: Sheet | None = None, enabled_only: bool = True):
        return sheet_toolpaths(self.project, self.results, sheet or self.sheet, enabled_only)

    def results_for(self, tdef: ToolpathDef) -> list[ComputeResult]:
        return [self.results[(tdef.id, s.id)] for s in sheets_for(self.project, tdef)
                if (tdef.id, s.id) in self.results]

    # -- misc -------------------------------------------------------------------------------------------
    def set_units(self, name: str) -> None:
        self.settings.units = name
        self.changed.emit()
        self.units_changed.emit()

    def save_tools(self) -> None:
        self.tools.save(paths.tools_file())
