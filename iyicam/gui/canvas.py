"""The 2D design view: sheet, grid, vectors, toolpaths and interactive tools."""
from __future__ import annotations

import math
import time
from collections import OrderedDict
from contextlib import contextmanager
from operator import is_

from PySide6.QtCore import QLineF, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath, QPen, QPixmap, QTransform
from PySide6.QtWidgets import QWidget

from ..core import clip
from ..core.document import VectorObject
from ..core.geom import Arc, BBox, Pt, dist
from ..i18n import tr
from . import cutview, looks, snap as snapping, theme
from .qtgeom import contours_path, solid_color, toolpath_paths, toolpath_solid

TP_COLORS = ["#e6550d", "#3182bd", "#31a354", "#756bb1", "#de2d26", "#636363", "#fd8d3c", "#6baed6"]


def _pieces(path: QPainterPath, size: int = 300) -> list[tuple[QPainterPath, QRectF]]:
    """``path`` cut into pieces of about ``size`` elements, each with its box (a piece goes on from where the one before
    ended, so the lines join up). A toolpath is one long path: drawn whole on every tile of the drawing, a big one was
    stroked as many times as there are tiles."""
    n = path.elementCount()
    if n <= size:
        return [(path, path.controlPointRect())] if n else []
    out = []
    cur = QPainterPath()
    count = 0
    last = None
    i = 0
    E = QPainterPath.ElementType
    while i < n:
        e = path.elementAt(i)
        if e.type == E.MoveToElement:
            cur.moveTo(e.x, e.y)
            i += 1
        elif e.type == E.LineToElement:
            cur.lineTo(e.x, e.y)
            i += 1
        else:                                          # (a curve: its two control points come after it)
            c1, c2 = path.elementAt(i + 1), path.elementAt(i + 2)
            cur.cubicTo(e.x, e.y, c1.x, c1.y, c2.x, c2.y)
            e = c2
            i += 3
        last = (e.x, e.y)
        count += 1
        if count >= size and i < n:
            out.append((cur, cur.controlPointRect()))
            cur = QPainterPath()
            cur.moveTo(*last)
            count = 0
    if cur.elementCount() > 1:
        out.append((cur, cur.controlPointRect()))
    return out


class Canvas(QWidget):
    cursor_moved = Signal(float, float)
    prompt = Signal(str)
    tool_changed = Signal(str)
    snap_info = Signal(str)       # what the pointer has clung to, in words ("" when nothing)

    PICK_PX = 6.0

    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumSize(300, 200)
        self.scale = 1.0
        self.cx, self.cy = 300.0, 200.0
        self._paths: dict[str, tuple[list, QPainterPath]] = {}
        self._hits = None                  # (the boxes of what can be clicked, in one table)
        # the drawing is kept as tiles of TILE x TILE pixels on a grid fixed to the sheet (at one zoom): panning puts the
        # same tiles up again and draws only those that come into view; tiles not drawn yet are drawn a few at a time,
        # the middle of the view first, with the program free in between
        self._tiles: OrderedDict = OrderedDict()   # ((what is drawn, scale), (column, row)) -> picture
        self._frame = None                 # (the last whole view: (what is drawn, view, picture), stands in while zooming)
        self._wide = None                  # (the widest whole view drawn: stands in where nothing else is)
        self._cut_view: tuple | None = None    # (what of the cut order view is in the tiles)
        self._shown_selection: set = set()     # (what is selected in the tiles kept)
        self._shown_same = None            # (what is drawn, as the tiles on the screen have it)
        self._missing = 0                  # (tiles of the view not drawn yet)
        self._work = QTimer(self)
        self._work.setSingleShot(True)
        self._work.timeout.connect(self._draw_more)
        self._ahead = QTimer(self)         # (nothing happens: the tiles round the view are drawn before they are asked for)
        self._ahead.setSingleShot(True)
        self._ahead.timeout.connect(self._draw_ahead)
        self._view = None                  # (the size of a tile drawn as if it were the widget: width, height)
        self._cull_px = 4.0                # (how far past the edge of the view a vector still is drawn, in pixels)
        self._thin = (None, False)         # (whether the vectors in view are many: the same for every tile of a view)
        self._sel_pic = None               # (the selection drawn once, put up moved while it is dragged)
        self._gen = 0                      # (counts the requests to draw all of it anew)
        self._zoomed_at = 0.0              # (when the view was last zoomed: while the wheel turns, no tile is drawn)
        self._rev = 0                      # (counts the changes of what is drawn: a picture of before is not put up)
        self._bboxes: dict[str, tuple[list, BBox]] = {}
        self._tp_cache: list | None = None
        self._tp_kept: dict = {}           # (the lines of the toolpaths of the sheet, by the toolpath)
        self._pan_from: QPointF | None = None
        self._space = False
        self.mouse_world: Pt = (0.0, 0.0)
        self.snap_marker: tuple[Pt, str] | None = None     # where the pointer (or what is dragged) has clung, and to what
        self.snap_extra: snapping.Snap | None = None       # the rest of it: the feature that clings, dotted lines
        self._snapper = snapping.Snapper(self)
        self.hover_id: str | None = None
        self.sim_image: QImage | None = None
        self.sim_rect: QRectF | None = None
        self.show_sim = False
        self.sim2d = None                       # the 2D simulation panel while it plays (simpanel.SimPanel)
        self.tool = None
        self.context_menu_hook = None
        self._guide_drag: list | None = None  # [kind, index or None, value]
        self._fit_when_shown = True           # (a view made before the widget has its size would be wrong)
        ctrl.changed.connect(self._doc_changed)
        ctrl.selection_changed.connect(self._view_moved)      # (the tiles with what was selected or let go are drawn anew)
        ctrl.cut_view_changed.connect(self._cut_view_changed)
        ctrl.toolpaths_changed.connect(self._tp_changed)
        ctrl.sheet_changed.connect(self._sheet_changed)
        ctrl.project_replaced.connect(lambda: self.zoom_extents())
        from .tools import SelectTool
        self.set_tool(SelectTool(self))

    def showEvent(self, ev) -> None:
        super().showEvent(ev)
        if self._fit_when_shown:
            self._fit_when_shown = False
            self.zoom_extents()

    # -- view transform ---------------------------------------------------------------------
    def width(self) -> int:
        """The width of the view (of the tile being drawn, while one is)."""
        return self._view[0] if self._view is not None else super().width()

    def height(self) -> int:
        return self._view[1] if self._view is not None else super().height()

    def world_to_screen(self, x: float, y: float) -> QPointF:
        return QPointF(self.width() / 2 + (x - self.cx) * self.scale, self.height() / 2 - (y - self.cy) * self.scale)

    def screen_to_world(self, p: QPointF) -> Pt:
        return ((p.x() - self.width() / 2) / self.scale + self.cx, -(p.y() - self.height() / 2) / self.scale + self.cy)

    def view_transform(self) -> QTransform:
        s = self.scale
        return QTransform(s, 0, 0, -s, self.width() / 2 - self.cx * s, self.height() / 2 + self.cy * s)

    def px(self, n: float) -> float:
        """``n`` screen pixels in world units."""
        return n / self.scale

    def zoom_extents(self) -> None:
        if not getattr(self.ctrl, "has_sheet", True):
            self.update()
            return
        sh = self.ctrl.sheet
        bb = BBox(0, 0, sh.width, sh.height).union(sh.bbox()) if sh.vectors else BBox(0, 0, sh.width, sh.height)
        self.zoom_to(bb)

    def zoom_to(self, bb: BBox, margin: float = 0.06) -> None:
        w, h = max(bb.width, 1e-3), max(bb.height, 1e-3)
        W, H = max(1, self.width()), max(1, self.height())
        self.scale = min(W / (w * (1 + 2 * margin)), H / (h * (1 + 2 * margin)))
        self.cx, self.cy = bb.center
        self.update()

    def zoom_beside(self, bb: BBox, covered: QRect) -> None:
        """Zoom to ``bb`` in what a window that lies over the view (``covered``) leaves free of it, at its left or right."""
        W, H = max(1, self.width()), max(1, self.height())
        left, right = max(0, min(W, covered.left())), max(0, min(W, covered.right()))
        if covered.top() >= H or covered.bottom() <= 0 or right <= left:
            left, right = W, W                                   # (it lies beside the view: all of it is free)
        x0, x1 = (0, left) if left >= W - right else (right, W)
        if x1 - x0 < 60:                                         # (nothing worth it is free)
            x0, x1 = 0, W
        self.zoom_to(bb)
        self.scale = min((x1 - x0) / max(bb.width, 1e-3), H / max(bb.height, 1e-3)) / 1.12
        self.cx -= ((x0 + x1) / 2 - W / 2) / self.scale
        self.update()

    def zoom_selection(self) -> None:
        bb = BBox()
        for o in self.ctrl.selected_objects():
            bb = bb.union(o.bbox())
        if not bb.empty:
            self.zoom_to(bb.inflated(max(bb.width, bb.height) * 0.1 + 1))

    def zoom_by(self, factor: float, anchor: QPointF | None = None) -> None:
        anchor = anchor or QPointF(self.width() / 2, self.height() / 2)
        wx, wy = self.screen_to_world(anchor)
        self.scale = max(1e-4, min(1e5, self.scale * factor))
        nx, ny = self.screen_to_world(anchor)
        self.cx += wx - nx
        self.cy += wy - ny
        self._zoomed_at = time.perf_counter()
        self._view_moved()

    @contextmanager
    def at_origin(self):
        """Meanwhile the world's (0, 0) is at the (0, 0) of the screen (for what is drawn once and put up where the view is)."""
        keep = (self.cx, self.cy, self._view)
        self.cx, self.cy, self._view = 0.0, 0.0, (0.0, 0.0)
        try:
            yield
        finally:
            self.cx, self.cy, self._view = keep

    # -- caches ----------------------------------------------------------------------------------
    def update(self, *args) -> None:
        """Draw all of it anew. (What the pointer does, which changes nothing under it, only asks for :meth:`update_overlay`.)"""
        self._gen += 1
        super().update(*args)

    def update_overlay(self) -> None:
        """Draw what lies over the drawing anew (the tool, the hovered vector, the rulers): the drawing is as it was."""
        super().update()

    def _view_moved(self) -> None:
        """The view was panned or zoomed: the tiles of the drawing that are kept are put up at once, the others are drawn
        a few at a time (meanwhile the picture of the view before stands in for them, moved along)."""
        super().update()

    def _doc_changed(self) -> None:
        self._hits = None
        if len(self._paths) > 2 * len(self.ctrl.sheet.vectors) + 1000:      # (those of vectors that are long gone)
            self._paths.clear()
            self._bboxes.clear()
        self._snapper.invalidate()
        self._bump()

    def _cut_view_changed(self) -> None:
        now = cutview.in_tiles(self.ctrl)
        if self._cut_view == now:                 # (only another cut is looked at: it lies over the drawing)
            self.update_overlay()
            return
        self._cut_view = now
        self._bump()

    def _tp_changed(self) -> None:
        self._tp_cache = None
        self._bump()

    def _sheet_changed(self) -> None:
        had = getattr(self, "_had_sheet", True)
        self._had_sheet = getattr(self.ctrl, "has_sheet", True)
        if not had and self._had_sheet:
            QTimer.singleShot(0, self.zoom_extents)     # (the first sheet of a blank project: show it whole)
        self._hits = None
        self._paths.clear()
        self._bboxes.clear()
        self._snapper.invalidate()
        self._tp_cache = None
        self.sim_image = None
        self._bump()

    def invalidate(self, obj: VectorObject | None = None) -> None:
        self._snapper.invalidate()
        self._hits = None
        if obj is None:
            self._paths.clear()
            self._bboxes.clear()
        else:
            self._paths.pop(obj.id, None)
            self._bboxes.pop(obj.id, None)
        self._bump()

    def obj_bbox(self, o: VectorObject) -> BBox:
        """Cached bounding box (hit testing and snapping run on every mouse move)."""
        key = [c.memo() for c in o.contours]            # (another one as soon as the contour is changed or replaced)
        hit = self._bboxes.get(o.id)
        if hit is None or len(hit[0]) != len(key) or not all(map(is_, hit[0], key)):
            hit = (key, o.bbox())
            self._bboxes[o.id] = hit
        return hit[1]

    def obj_path(self, o: VectorObject) -> QPainterPath:
        key = [c.memo() for c in o.contours]
        hit = self._paths.get(o.id)
        if hit is None or len(hit[0]) != len(key) or not all(map(is_, hit[0], key)):
            hit = (key, contours_path(o.contours))
            self._paths[o.id] = hit
        return hit[1]

    # -- tools --------------------------------------------------------------------------------------
    def set_tool(self, tool) -> None:
        if self.tool is not None:
            self.tool.deactivate()
        self.tool = tool
        tool.activate()
        self.setCursor(tool.cursor)
        self.prompt.emit(tool.prompt)
        self.tool_changed.emit(tool.name)
        self.update()

    def cancel_tool(self) -> None:
        from .tools import SelectTool
        if not isinstance(self.tool, SelectTool):
            self.set_tool(SelectTool(self))
        else:
            self.tool.cancel()

    # -- hit testing / snapping --------------------------------------------------------------------
    def visible_objects(self) -> list[VectorObject]:
        proj = self.ctrl.project
        sheet = self.ctrl.sheet
        hidden = {l.id for l in proj.layers if not (l.visible and l.applies(sheet))}
        return [o for o in sheet.vectors if o.layer_id not in hidden]

    def hit(self, p: Pt, tol_px: float | None = None, editable_only: bool = True) -> VectorObject | None:
        tol = self.px(tol_px or self.PICK_PX)
        best, bd = None, math.inf
        for o in reversed(self._near(p, tol)):
            if editable_only and not self.ctrl.editable(o):
                continue
            if not self.obj_bbox(o).inflated(tol).contains(p):
                continue
            for c in o.contours:
                d = c.nearest(p)[3]
                if d < bd:
                    best, bd = o, d
        return best if bd <= tol else None

    def hit_inside(self, p: Pt) -> VectorObject | None:
        """The topmost vector whose fill (or picture) is under ``p``: a click inside a coloured shape takes it."""
        if not self.ctrl.settings.show_colours:
            return None
        for o in reversed(self._near(p, 0.0)):
            if not (o.fill or o.picture is not None) or not self.ctrl.editable(o):
                continue
            path = self.obj_path(o)
            if o.picture is not None and len(o.contours) > 1:       # (a picture in a shape: what is seen of it, not its frame)
                path = contours_path(o.contours[1:])
            if path.contains(QPointF(*p)):
                return o
        return None

    def _box_table(self):
        """``(vectors shown, table of their boxes)``, in the order they are drawn: kept until a vector changes (the
        pointer asks on every move, and every tile of the drawing asks)."""
        import numpy as np
        now = (self._rev, id(self.ctrl.sheet))
        if self._hits is not None and self._hits[3] == now:      # (nothing changed since: as it was, without a look)
            return self._hits[2], self._hits[1]
        objs = self.visible_objects()
        key = [o.contours for o in objs]
        # (the very same lists of contours: one that was moved has a new list)
        if self._hits is None or len(self._hits[0]) != len(key) or any(a is not b for a, b in zip(self._hits[0], key)):
            boxes = [self.obj_bbox(o) for o in objs]
            self._hits = (key, np.array([(b.xmin, b.ymin, b.xmax, b.ymax) for b in boxes], float).reshape(-1, 4), objs, now)
        else:
            self._hits = self._hits[:3] + (now,)
        return self._hits[2], self._hits[1]

    def _near(self, p: Pt, tol: float) -> list[VectorObject]:
        """The vectors whose box is near ``p`` (in the order they are drawn)."""
        return self.objects_near_box(p[0] - tol, p[1] - tol, p[0] + tol, p[1] + tol)

    def objects_near_box(self, x0: float, y0: float, x1: float, y1: float) -> list[VectorObject]:
        """The vectors shown whose box meets the box ``x0, y0 - x1, y1`` (in the order they are drawn)."""
        import numpy as np
        objs, B = self._box_table()
        if not objs:
            return []
        m = (B[:, 0] <= x1) & (x0 <= B[:, 2]) & (B[:, 1] <= y1) & (y0 <= B[:, 3])
        return [objs[i] for i in np.flatnonzero(m)]

    def objects_in_rect(self, r: BBox, crossing: bool) -> list[VectorObject]:
        out = []
        rect = r.corners()
        for o in self.visible_objects():
            if not self.ctrl.editable(o):
                continue
            bb = self.obj_bbox(o)
            if r.contains_box(bb):
                out.append(o)
            elif crossing and r.intersects(bb):
                lines = [c.flatten(self.px(1.0)) + ([c.start] if c.closed else []) for c in o.contours]
                if clip.clip_lines(lines, [rect]):
                    out.append(o)
        return out

    def snap(self, p: Pt, exclude: set[str] | frozenset = frozenset(), raw: bool = False) -> Pt:
        """The pointer at ``p`` clung to what is near (nodes, middles, centres, crossings, sheet, guides, alignments,
        the grid; Alt: free). The marker shows what it clung to."""
        res = self._snapper.point(p, exclude, raw)
        self._show_snap(res)
        return res.point

    def move_sources(self, objs, grab: Pt):
        """``(points, grab index)`` of a selection that is about to be dragged: the features that cling."""
        return self._snapper.sources(objs, grab)

    def snap_move(self, sources, grab: int, delta: Pt, exclude=frozenset(), axes=(True, True)) -> Pt:
        """The move of a selection by ``delta``, clung to what is near: a feature of it exactly on a point of the
        drawing, else level with one, else on the grid. ``axes`` says which of X and Y may change."""
        res = self._snapper.move(sources, grab, delta, exclude, axes)
        self._show_snap(res)
        return res.delta

    def snap_done(self) -> None:
        """A press or a release: whatever held the pointer lets go, and the marker goes."""
        self._snapper.release()
        self._show_snap(snapping.Snap())

    def _show_snap(self, res: snapping.Snap) -> None:
        self.snap_marker = (res.target, res.kind) if res.caught and res.target is not None else None
        self.snap_extra = res if self.snap_marker else None
        text = ""
        if self.snap_marker:
            u = self.ctrl.units
            (x, y), kind = self.snap_marker
            text = f"{snapping.label(kind)}  ({u.fmt(x)}, {u.fmt(y)})"
        if text != getattr(self, "_snap_text", ""):
            self._snap_text = text
            self.snap_info.emit(text)

    # -- guides ----------------------------------------------------------------------------------------
    RULER = 18

    def guides(self) -> list[list]:
        return self.ctrl.project.metadata.get("guides", {}).get(self.ctrl.sheet_id, [])

    def set_guides(self, guides: list[list]) -> None:
        with self.ctrl.edit("Guides", geometry=False):
            self.ctrl.project.metadata.setdefault("guides", {})[self.ctrl.sheet_id] = guides

    def _snap_guides(self, p: Pt, tol: float):
        hs = [v for k, v in self.guides() if k == "h"]
        vs = [v for k, v in self.guides() if k == "v"]
        gx = min(vs, key=lambda v: abs(v - p[0]), default=None)
        gy = min(hs, key=lambda v: abs(v - p[1]), default=None)
        nx = gx is not None and abs(gx - p[0]) <= tol
        ny = gy is not None and abs(gy - p[1]) <= tol
        if nx and ny:
            return (gx, gy), "node"
        if nx:
            return (gx, p[1]), "guide"
        if ny:
            return (p[0], gy), "guide"
        return None, ""

    def _ruler_hit(self, pos: QPointF) -> str | None:
        if pos.y() < self.RULER and pos.x() >= self.RULER:
            return "h"
        if pos.x() < self.RULER and pos.y() >= self.RULER:
            return "v"
        return None

    def _guide_value(self, kind: str, pos: QPointF) -> float:
        x, y = self.screen_to_world(pos)
        v = y if kind == "h" else x
        s = self.ctrl.settings
        if s.snap_grid and s.grid > 0:
            v = round(v / s.grid) * s.grid
        return v

    def clear_guides(self) -> None:
        if self.guides():
            self.set_guides([])

    # -- painting -------------------------------------------------------------------------------------
    def grid_step(self) -> float:
        g = self.ctrl.settings.grid if self.ctrl.settings.grid > 0 else 10.0
        while g * self.scale < 8:
            g *= 5 if str(g)[0] in "12" else 2
        while g * self.scale > 120:
            g /= 5 if str(g)[0] in "15" else 2
        return g

    @staticmethod
    def _outline_path(sh) -> QPainterPath:
        """The material of a leftover (outer boundaries and holes, even-odd)."""
        path = QPainterPath()
        path.setFillRule(Qt.OddEvenFill)
        for poly in sh.outline:
            path.moveTo(*poly[0])
            for q in poly[1:]:
                path.lineTo(*q)
            path.closeSubpath()
        return path

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        t = theme.get()
        p.fillRect(self.rect(), QColor(t.canvas))
        if not getattr(self.ctrl, "has_sheet", True):     # (a blank project: nothing to draw on yet)
            p.setPen(QColor(t.text))
            f = p.font()
            f.setPointSize(f.pointSize() + 2)
            p.setFont(f)
            p.drawText(self.rect(), Qt.AlignCenter, "No sheet yet.\nAdd the first sheet: Sheets panel, +\n"
                                                      "(its size, its thickness and where Z is 0)")
            p.end()
            return
        sh = self.ctrl.sheet
        T = self.view_transform()
        if self.sim2d is None or self.sim2d.view is None:         # (a simulation that plays changes on every frame)
            # what lies under the pointer stays as it was: drawn once into tiles and put up again whenever only the pointer
            # moved (thousands of vectors drawn anew on each mouse move made the program stutter)
            self._paint_tiles(p, sh)
            T = self.view_transform()
        else:
            self._paint_base(p, sh, T)
        self._paint_over(p, T)

    #: the side of a tile of the drawing, in pixels of the screen
    TILE = 384
    #: tiles kept (about 1 MB each): a few views' worth, so that panning back and zooming back find them
    KEEP_TILES = 160
    #: how long one round of drawing tiles may take (ms): the program answers the mouse in between
    ROUND_MS = 30.0
    #: while the view is zoomed step after step (the wheel), tiles are drawn this long (ms) after the last step: those of
    #: the zooms in between would not be seen
    ZOOM_PAUSE_MS = 90.0
    #: a vector is drawn in a tile when it is this near to it (pixels): what is drawn round a vector (its start point and
    #: direction) is not cut off at the edge of a tile
    TILE_MARGIN = 16.0

    def _tile_grid(self, dpr: float) -> tuple[float, float]:
        """The view put on whole pixels of the screen (``cx``, ``cy`` moved by less than a pixel), so that the tiles fall
        on whole pixels and are put up sharp: the pixel where the world's (0, 0) is."""
        s = self.scale * dpr
        ox = round(super().width() / 2 * dpr - self.cx * s)
        oy = round(super().height() / 2 * dpr + self.cy * s)
        self.cx = (super().width() / 2 * dpr - ox) / s
        self.cy = (oy - super().height() / 2 * dpr) / s
        return ox, oy

    def _same(self, sh, dpr: float) -> tuple:
        """What the picture of the drawing depends on apart from where the view is."""
        n = len(self.ctrl.selection)               # (how the selected are drawn depends on how many they are)
        return (dpr, sh.id, self._drawn_settings(), self._rev, self._gen, self._many(), theme.get().canvas, n < 50, n > self.MANY)

    def _drop_reselected(self, sh, selection: set) -> bool:
        """The selection is another than the one in the tiles: those that show a vector that was selected or let go are
        dropped. (All of the drawing was drawn anew for every click.) Whether anything was."""
        if selection == self._shown_selection:
            return False
        other = selection ^ self._shown_selection
        self._shown_selection = selection
        self._frame = self._wide = None
        boxes = [self.obj_bbox(o) for o in sh.vectors if o.id in other]
        if len(boxes) > 200:
            self._tiles.clear()
            return True
        for key in list(self._tiles):
            (same, scale), (i, j) = key
            side, m = self.TILE / (scale * same[0]), (self.TILE_MARGIN + 2.0) / scale
            x0, x1, y0, y1 = i * side - m, (i + 1) * side + m, -(j + 1) * side - m, -j * side + m
            if same[1] != sh.id or any(b.xmin <= x1 and b.xmax >= x0 and b.ymin <= y1 and b.ymax >= y0 for b in boxes):
                del self._tiles[key]
        return True

    def _many(self) -> bool:
        """Whether many vectors are in view (they are then drawn with the thinnest line): worked out once per view, and
        the same for every tile of it."""
        key = (self.scale, self.cx, self.cy, super().width(), super().height(), self._rev)
        if self._thin[0] != key:
            x0, y1 = self.screen_to_world(QPointF(-4, -4))
            x1, y0 = self.screen_to_world(QPointF(super().width() + 4, super().height() + 4))
            self._thin = (key, len(self.objects_near_box(x0, y0, x1, y1)) > self.MANY)
        return self._thin[1]

    def _view_tiles(self, ox: float, oy: float, dpr: float, more: int = 0) -> list[tuple[int, int]]:
        """The tiles that cover the view (and ``more`` rows of them on every side), the middle first."""
        TS = self.TILE
        W, H = super().width() * dpr, super().height() * dpr
        cols = range(math.floor(-ox / TS) - more, math.floor((W - ox) / TS) + 1 + more)
        rows = range(math.floor(-oy / TS) - more, math.floor((H - oy) / TS) + 1 + more)
        mx, my = W / 2, H / 2
        return sorted(((i, j) for i in cols for j in rows),
                      key=lambda t: (ox + (t[0] + 0.5) * TS - mx) ** 2 + (oy + (t[1] + 0.5) * TS - my) ** 2)

    def _paint_tiles(self, p: QPainter, sh) -> None:
        """The drawing, from its tiles. Tiles not drawn yet are drawn now for a short while, the rest a moment later; until
        then the picture of the view before stands in for them (only when nothing changed but the view: a picture of
        before is never put up after a change)."""
        dpr = self.devicePixelRatioF()
        ox, oy = self._tile_grid(dpr)
        same = self._same(sh, dpr)
        skey = (same, self.scale)
        reselected = self._drop_reselected(sh, set(self.ctrl.selection))
        need = self._view_tiles(ox, oy, dpr)
        have, missing = {}, []
        for t in need:
            pm = self._tiles.get((skey, t))
            if pm is None:
                missing.append(t)
            else:
                self._tiles.move_to_end((skey, t))
                have[t] = pm
        changed = reselected or self._shown_same != same            # (not only the view: all of it is drawn now, nothing stands in)
        t0 = time.perf_counter()
        drawn = self._drawn(same)
        stand_in = any(f is not None and f[0] == drawn for f in (self._frame, self._wide))
        wait = self.ZOOM_PAUSE_MS - (t0 - self._zoomed_at) * 1000.0
        budget = 0.0 if (not changed and stand_in and wait > 0) else self.ROUND_MS    # (the wheel turns: drawn after it)
        done = 0
        while missing and (changed or (budget > 0 and (not done or (time.perf_counter() - t0) * 1000.0 < budget))):
            done += 1
            t = missing.pop(0)
            have[t] = self._draw_tile(sh, skey, t, dpr)
        self._shown_same = same
        self._missing = len(missing)
        if missing:
            for old in (self._wide, self._frame):     # (the picture of before, moved along, where tiles are missing)
                if old is not None and old[0] == drawn:       # (one of before a change showed what was deleted or hidden)
                    a = old[1]
                    k = self.scale / a[0]
                    T0 = self.view_transform()
                    p.save()
                    p.setTransform(QTransform(k, 0, 0, k, T0.dx() - a[1] * k, T0.dy() - a[2] * k))
                    p.drawPixmap(0, 0, old[2])
                    p.restore()
            self._work.start(max(0, round(wait)) if budget == 0.0 else 0)
        TS = self.TILE
        for (i, j), pm in have.items():
            p.drawPixmap(QPointF((ox + i * TS) / dpr, (oy + j * TS) / dpr), pm)
        if not missing:
            self._keep_frame(drawn, dpr, have, ox, oy)
            self._ahead.start(self.AHEAD_MS)

    @staticmethod
    def _drawn(same: tuple) -> tuple:
        """What a picture that stands in shows (:meth:`_same` but for the width of the lines, which goes with the zoom)."""
        return same[:5] + same[6:]

    #: how long nothing may happen (ms) before the tiles round the view are drawn
    AHEAD_MS = 150

    def _draw_ahead(self) -> None:
        """Nothing is going on: draw one tile next to the view, or the small picture of the whole sheet, and come back for the
        next (panning then finds them drawn, and zooming out has something to show at once)."""
        if (self._missing or self._pan_from is not None or not self.isVisible() or not getattr(self.ctrl, "has_sheet", True)
                or (self.sim2d is not None and self.sim2d.view is not None) or self._dragging()):
            return
        sh, dpr = self.ctrl.sheet, self.devicePixelRatioF()
        ox, oy = self._tile_grid(dpr)
        same = self._same(sh, dpr)
        if same != self._shown_same or set(self.ctrl.selection) != self._shown_selection:                  # (something changed and is not on the screen yet)
            return
        skey = (same, self.scale)
        around = self._view_tiles(ox, oy, dpr, 1)
        if len(around) <= self.KEEP_TILES * 3 // 4:
            for t in around:
                if (skey, t) not in self._tiles:
                    self._draw_tile(sh, skey, t, dpr)
                    self._ahead.start(1)
                    return
        self._keep_sheet(sh, self._drawn(same), dpr)

    def _keep_sheet(self, sh, drawn: tuple, dpr: float) -> None:
        """Draw the whole sheet small as the widest picture kept, unless there is one of what is drawn now."""
        if self._wide is not None and self._wide[0] == drawn:
            return
        W, H = super().width(), super().height()
        s = min(W / max(sh.width, 1e-3), H / max(sh.height, 1e-3)) / 1.12
        if s >= self.scale:
            return
        pm = QPixmap(max(1, round(W * dpr)), max(1, round(H * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(QColor(theme.get().canvas))
        keep = (self.scale, self.cx, self.cy)
        self.scale, self.cx, self.cy = s, sh.width / 2, sh.height / 2
        q = QPainter(pm)
        try:
            q.setRenderHint(QPainter.Antialiasing)
            self._paint_base(q, sh, self.view_transform())
            T = self.view_transform()
        finally:
            q.end()
            self.scale, self.cx, self.cy = keep
        self._wide = (drawn, (s, T.dx(), T.dy()), pm)

    def _keep_frame(self, drawn: tuple, dpr: float, have: dict, ox: float, oy: float) -> None:
        """Keep the whole view as one picture (to stand in for tiles while zooming); the widest one is kept too."""
        T = self.view_transform()
        view = (self.scale, T.dx(), T.dy())
        if self._frame is not None and self._frame[0] == drawn and (self._frame[1] == view or self._pan_from is not None):
            return                            # (while the view is panned: once it is let go)
        pm = QPixmap(max(1, round(super().width() * dpr)), max(1, round(super().height() * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(QColor(theme.get().canvas))
        q = QPainter(pm)
        TS = self.TILE
        for (i, j), tile in have.items():
            q.drawPixmap(QPointF((ox + i * TS) / dpr, (oy + j * TS) / dpr), tile)
        q.end()
        self._frame = (drawn, view, pm)
        if self._wide is None or self._wide[0] != drawn or self.scale <= self._wide[1][0] * 1.0001:
            self._wide = self._frame

    def _draw_more(self) -> None:
        """Draw the next tiles of the view (called again until all are drawn)."""
        if self._missing:
            super().update()

    def _draw_tile(self, sh, skey: tuple, t: tuple[int, int], dpr: float) -> QPixmap:
        """Draw one tile: the drawing as if the widget were that tile."""
        TS = self.TILE
        pm = QPixmap(TS, TS)
        pm.setDevicePixelRatio(dpr)
        pm.fill(QColor(theme.get().canvas))
        s = self.scale
        keep = (self.cx, self.cy, self._view, self._cull_px)
        side = TS / dpr
        self.cx = t[0] * TS / (s * dpr) + side / (2 * s)
        self.cy = -t[1] * TS / (s * dpr) - side / (2 * s)
        self._view = (side, side)
        self._cull_px = self.TILE_MARGIN
        q = QPainter(pm)
        try:
            q.setRenderHint(QPainter.Antialiasing)
            self._paint_base(q, sh, self.view_transform())
        finally:
            q.end()
            self.cx, self.cy, self._view, self._cull_px = keep
        self._tiles[(skey, t)] = pm
        while len(self._tiles) > self.KEEP_TILES:
            self._tiles.popitem(last=False)
        return pm

    def selection_picture(self, objs: list, pen: QPen):
        """The vectors ``objs`` drawn once with ``pen`` on a clear picture, for as long as the view and the drawing stay as
        they are: ``(picture, its top left on the screen, the view it was drawn in)``. Dragging thousands of vectors put
        all their lines on the screen on every move of the mouse."""
        dpr = self.devicePixelRatioF()
        T = self.view_transform()
        key = (T.m11(), T.dx(), T.dy(), super().width(), super().height(), dpr, self._rev, tuple(o.id for o in objs))
        if self._sel_pic is not None and self._sel_pic[0] == key:
            return self._sel_pic[1]
        bb = BBox()
        for o in objs:
            bb = bb.union(self.obj_bbox(o))
        W, H = super().width(), super().height()
        a, b = self.world_to_screen(bb.xmin, bb.ymax), self.world_to_screen(bb.xmax, bb.ymin)
        r = QRectF(a, b).adjusted(-3, -3, 3, 3).intersected(QRectF(-W, -H, 3 * W, 3 * H))
        pm = QPixmap(max(1, math.ceil(r.width() * dpr)), max(1, math.ceil(r.height() * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        q = QPainter(pm)
        q.setRenderHint(QPainter.Antialiasing)
        q.setTransform(T * QTransform.fromTranslate(-r.x(), -r.y()))
        q.setPen(pen)
        q.setBrush(Qt.NoBrush)
        group_pen = QPen(pen)
        group_pen.setColor(QColor(theme.get().selection_group))
        was = False
        for o in objs:
            g = len(o.contours) > 1
            if g != was:
                q.setPen(group_pen if g else pen)
                was = g
            q.drawPath(self.obj_path(o))
        q.end()
        self._sel_pic = (key, (pm, r.topLeft(), T))
        return self._sel_pic[1]
    #: with more vectors than this in view they are drawn with the thinnest line, which Qt draws several times quicker
    MANY = 400

    def _drawn_settings(self) -> tuple:
        """The settings the picture of the drawing depends on (one changed without a word is seen all the same)."""
        s = self.ctrl.settings
        return (s.grid, s.show_colours, s.show_toolpaths, s.solid_toolpaths, s.show_tool_width, s.show_directions, s.units, theme.get().dark,
                *(getattr(s, k, None) for k in ("show_cut_order", "show_route", "show_starts")),
                self.show_sim, bool(getattr(self.tool, "own_numbers", False)), self.ctrl.project.material.xy_origin)

    def _paint_hover(self, p: QPainter, T) -> None:
        o = self.ctrl.sheet.vector(self.hover_id) if self.hover_id else None
        if o is None or o.id in self.ctrl.selection:
            return
        layer = self.ctrl.project.layer(o.layer_id)
        if layer is not None and (not layer.visible or not layer.applies(self.ctrl.sheet)):
            return
        pen = QPen(theme.hover(QColor(layer.color if layer else "#000000")), 2.4)
        pen.setCosmetic(True)
        p.save()
        p.setTransform(T)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawPath(self.obj_path(o))
        p.restore()

    def _paint_over(self, p: QPainter, T) -> None:
        """What lies over the drawing: the cut that is looked at, the hovered vector, the tool, the snap marker and the rulers."""
        if not getattr(self.tool, "own_numbers", False):
            cutview.paint_focus_over(p, self)
        self._paint_hover(p, T)
        if self.tool is not None:
            self.tool.paint(p)
        if self.snap_marker is not None:
            self._paint_snap(p)
        self._paint_rulers(p)
        p.end()

    def _dragging(self) -> bool:
        """Whether the selection is being dragged (moved, turned, scaled): the select tool's ``preview`` is then the
        transform of the drag. (The drawing tools have a ``preview`` too, a method: with those the picture of what lay
        under them was put up for as long as the tool was on, and a shape just drawn was not seen until the view moved.)"""
        pv = getattr(self.tool, "preview", None)
        return pv is not None and not callable(pv)

    def _bump(self) -> None:
        self._rev += 1
        self.update()

    def _paint_base(self, p: QPainter, sh, T) -> None:
        """The sheet, the grid, the vectors, the toolpaths and the rest: all but what a tool draws over it."""
        t = theme.get()
        # sheet
        p.setTransform(T)
        if sh.outline:  # a leftover: material only inside its outline
            p.fillRect(QRectF(0, 0, sh.width, sh.height), QColor(t.sheet_shadow))
            p.fillPath(self._outline_path(sh), QColor(t.sheet))
        else:
            p.fillRect(QRectF(0, 0, sh.width, sh.height), QColor(t.sheet))
        if self.show_sim and self.sim_image is not None and self.sim_rect is not None:
            p.save()
            p.translate(self.sim_rect.x(), self.sim_rect.y() + self.sim_rect.height())
            p.scale(self.sim_rect.width() / self.sim_image.width(), -self.sim_rect.height() / self.sim_image.height())
            p.drawImage(0, 0, self.sim_image)
            p.restore()
        sim = self.sim2d.view if self.sim2d is not None else None
        if sim is not None:
            sim.paint(p)                        # (what the tool has cut so far, under the vectors)
        self._paint_grid(p, sh)
        pen = QPen(QColor(t.sheet_edge), 1.2)
        pen.setCosmetic(True)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        if sh.outline:
            p.drawPath(self._outline_path(sh))
        else:
            p.drawRect(QRectF(0, 0, sh.width, sh.height))
        self._paint_origin(p, sh)
        if self.ctrl.settings.solid_toolpaths and self.ctrl.settings.show_toolpaths and (sim is None or self.sim2d.paints_paths()):
            self._toolpath_cache()
            self._paint_solid(p)                 # (under the vectors, as in ArtCAM)
        # vectors: those in view, with one pen per layer
        sel = set(self.ctrl.selection)
        m = self._cull_px
        x0, y1 = self.screen_to_world(QPointF(-m, -m))
        x1, y0 = self.screen_to_world(QPointF(self.width() + m, self.height() + m))
        shown = self.objects_near_box(x0, y0, x1, y1)
        thin = self._thin[1] if self._view is not None else len(shown) > self.MANY      # (a tile: as for the whole view)
        sel_thin = thin and len(sel) > self.MANY
        pens: dict = {}
        last = None
        colours = bool(self.ctrl.settings.show_colours)
        for o in shown:
            k = (len(o.contours) > 1,) if o.id in sel else o.layer_id      # (selected: a tuple, whether it is a group)
            if colours and looks.coloured(o):
                path = self.obj_path(o)
                looks.paint_fill(p, o, path)
                if isinstance(k, tuple):
                    pass                                                    # (the dashed line of the selection goes on top)
                elif o.stroke and o.stroke != looks.NONE:
                    p.strokePath(path, looks.pen(o, self.scale, theme.adapt if not o.fill else None))
                    continue
                elif o.fill or o.picture is not None:
                    # nothing that is cut may be out of sight: a white shape on the white sheet keeps a faint outline
                    layer = self.ctrl.project.layer(k)
                    faint = QColor(theme.adapt(QColor(layer.color if layer else "#000000")))
                    faint.setAlpha(80)
                    pen = QPen(faint, 1.0)
                    pen.setCosmetic(True)
                    p.strokePath(path, pen)
                    continue
            if k != last:
                last = k
                pen = pens.get(k)
                if pen is None:
                    if isinstance(k, tuple):
                        pen = QPen(QColor(t.selection_group if k[0] else t.selection), 1.0 if sel_thin else 2.0)
                        pen.setStyle(Qt.DashLine)
                    else:
                        layer = self.ctrl.project.layer(k)
                        color = QColor(theme.adapt(QColor(layer.color if layer else "#000000")))
                        if layer is not None and layer.locked:
                            color.setAlpha(110)
                        pen = QPen(color, 1.0 if thin else 1.3)
                    pen.setCosmetic(True)
                    pens[k] = pen
                p.setPen(pen)
            p.drawPath(self.obj_path(o))
        # toolpaths
        if self.ctrl.settings.show_toolpaths and (sim is None or self.sim2d.paints_paths()):
            self._paint_toolpaths(p)
        if not getattr(self.tool, "own_numbers", False):    # (the order tool draws the numbers it is making)
            cutview.paint_cut_view(p, self)
        # start points / directions of selected vectors
        p.resetTransform()
        self._paint_group_frames(p, [o for o in shown if o.id in sel and len(o.contours) > 1])
        for o in shown:
            if o.id not in sel:
                continue
            for c in o.contours:
                if c.segs:
                    self._paint_start(p, c, self.ctrl.settings.show_directions or len(sel) < 50)
        self._paint_guides(p)
        if sim is not None:
            sim.paint_tool(p, self)

    MANY_GROUPS = 150          # (with more selected groups than this only their colour tells them)

    def _paint_group_frames(self, p: QPainter, groups: list) -> None:
        """Round every selected group a frame of its own with how many contours are in it: several vectors selected together
        and one vector of several contours looked the same."""
        if not groups or len(groups) > self.MANY_GROUPS:
            return
        col = QColor(theme.get().selection_group)
        f = QFont(p.font())
        f.setPixelSize(11)
        p.setFont(f)
        fm = QFontMetricsF(f)
        for o in groups:
            bb = self.obj_bbox(o)
            r = QRectF(self.world_to_screen(bb.xmin, bb.ymax), self.world_to_screen(bb.xmax, bb.ymin)).adjusted(-3, -3, 3, 3)
            soft = QColor(col)
            soft.setAlpha(22)
            p.fillRect(r, soft)
            p.setPen(QPen(col, 1.0, Qt.DotLine))
            p.setBrush(Qt.NoBrush)
            p.drawRect(r)
            text = tr(f"Group: {len(o.contours)} contours")
            w, h = fm.horizontalAdvance(text) + 8, fm.height() + 2
            if r.width() < w or r.height() < 1.5 * h:         # (too small on the screen for words)
                continue
            tag = QRectF(r.left(), r.top(), w, h)
            p.fillRect(tag, col)
            p.setPen(QColor(theme.get().sheet))
            p.drawText(tag, Qt.AlignCenter, text)

    def _paint_snap(self, p: QPainter) -> None:
        """What the pointer has clung to: a marker of the kind of point, dotted lines to what it is level with, a ring
        on the feature of a dragged selection that clings, and the name of the kind."""
        (x, y), kind = self.snap_marker
        extra = self.snap_extra
        q = self.world_to_screen(x, y)
        col = QColor("#ff00aa")
        if extra is not None:
            for a, b in extra.lines:
                pen = QPen(col, 1.0, Qt.DotLine)
                p.setPen(pen)
                p.drawLine(self.world_to_screen(*a), self.world_to_screen(*b))
            if extra.source is not None and extra.target is not None and extra.source != extra.target:
                p.setPen(QPen(col, 1.2))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(self.world_to_screen(*extra.source), 4, 4)
        p.setPen(QPen(col, 1.8))
        p.setBrush(Qt.NoBrush)
        if kind in ("grid", "align"):
            p.drawLine(q + QPointF(-6, 0), q + QPointF(6, 0))
            p.drawLine(q + QPointF(0, -6), q + QPointF(0, 6))
        elif kind == "centre":
            p.drawEllipse(q, 6, 6)
            p.drawPoint(q)
        elif kind == "quadrant":
            p.drawPolygon([q + QPointF(0, -7), q + QPointF(7, 0), q + QPointF(0, 7), q + QPointF(-7, 0)])
        elif kind == "mid":
            p.drawPolygon([q + QPointF(0, -7), q + QPointF(7, 5), q + QPointF(-7, 5)])
        elif kind == "intersection":
            p.drawLine(q + QPointF(-6, -6), q + QPointF(6, 6))
            p.drawLine(q + QPointF(-6, 6), q + QPointF(6, -6))
        elif kind == "edge":
            p.drawLine(q + QPointF(-6, 3), q + QPointF(6, 3))
            p.drawLine(q + QPointF(-6, -3), q + QPointF(6, -3))
        elif kind == "guide":
            p.drawEllipse(q, 4, 4)
        else:                                                  # node, sheet
            p.drawRect(QRectF(q.x() - 6, q.y() - 6, 12, 12))
        font = p.font()
        font.setPixelSize(10)
        p.setFont(font)
        text = snapping.label(kind)
        w = 6.2 * len(text) + 8
        box = QRectF(q.x() + 10, q.y() + 8, w, 14)
        p.setPen(QPen(col, 1))
        bg = QColor(theme.get().panel)
        bg.setAlpha(225)
        p.setBrush(bg)
        p.drawRoundedRect(box, 3, 3)
        p.setPen(QColor(theme.get().text))
        p.drawText(box, Qt.AlignCenter, text)

    def _paint_guides(self, p: QPainter) -> None:
        items = [(k, v, False) for k, v in self.guides()]
        if self._guide_drag is not None:
            kind, idx, val = self._guide_drag
            if idx is not None:
                items = [it for i, it in enumerate(items) if i != idx]
            items.append((kind, val, True))
        for kind, v, active in items:
            p.setPen(QPen(QColor("#0097a7" if not active else "#e65100"), 1, Qt.DashLine))
            if kind == "h":
                y = self.world_to_screen(0, v).y()
                p.drawLine(QPointF(0, y), QPointF(self.width(), y))
            else:
                x = self.world_to_screen(v, 0).x()
                p.drawLine(QPointF(x, 0), QPointF(x, self.height()))

    def _paint_rulers(self, p: QPainter) -> None:
        R = self.RULER
        W, H = self.width(), self.height()
        u = self.ctrl.units
        t = theme.get()
        p.fillRect(QRectF(0, 0, W, R), QColor(t.ruler))
        p.fillRect(QRectF(0, 0, R, H), QColor(t.ruler))
        p.setPen(QPen(QColor(t.ruler_text), 1))
        p.drawLine(QPointF(R, R), QPointF(W, R))
        p.drawLine(QPointF(R, R), QPointF(R, H))
        g = self.grid_step()
        while g * self.scale < 40:  # labelled ticks need room
            g *= 5 if str(g)[0] in "12" else 2
        font = p.font()
        font.setPixelSize(9)
        p.setFont(font)
        x0, y0 = self.screen_to_world(QPointF(R, H))
        x1, y1 = self.screen_to_world(QPointF(W, R))
        for i in range(math.floor(x0 / g), math.ceil(x1 / g) + 1):
            x = self.world_to_screen(i * g, 0).x()
            if x < R:
                continue
            p.drawLine(QPointF(x, R - 6), QPointF(x, R))
            p.drawText(QPointF(x + 2, R - 7), f"{u.to_display(i * g):g}")
            xm = self.world_to_screen((i + 0.5) * g, 0).x()
            p.drawLine(QPointF(xm, R - 3), QPointF(xm, R))
        for j in range(math.floor(y0 / g), math.ceil(y1 / g) + 1):
            y = self.world_to_screen(0, j * g).y()
            if y < R:
                continue
            p.drawLine(QPointF(R - 6, y), QPointF(R, y))
            p.save()
            p.translate(R - 7, y - 2)
            p.rotate(-90)
            p.drawText(QPointF(0, 0), f"{u.to_display(j * g):g}")
            p.restore()
            ym = self.world_to_screen(0, (j + 0.5) * g).y()
            p.drawLine(QPointF(R - 3, ym), QPointF(R, ym))
        # cursor position
        q = self.world_to_screen(*self.mouse_world)
        p.setPen(QPen(QColor("#d84315"), 1))
        if q.x() > R:
            p.drawLine(QPointF(q.x(), 0), QPointF(q.x(), R))
        if q.y() > R:
            p.drawLine(QPointF(0, q.y()), QPointF(R, q.y()))
        p.fillRect(QRectF(0, 0, R, R), QColor(t.canvas))

    def _paint_grid(self, p: QPainter, sh) -> None:
        g = self.grid_step()
        if g * self.scale < 6:
            return
        x0, y0 = self.screen_to_world(QPointF(0, self.height()))
        x1, y1 = self.screen_to_world(QPointF(self.width(), 0))
        x0, y0 = max(0.0, x0), max(0.0, y0)
        x1, y1 = min(sh.width, x1), min(sh.height, y1)
        if x1 <= x0 or y1 <= y0:
            return
        g0 = theme.get().grid_rgb
        a_minor, a_major = theme.get().grid_alpha
        minor = QPen(QColor(g0, g0, g0, a_minor), 1)
        major = QPen(QColor(g0, g0, g0, a_major), 1)
        minor.setCosmetic(True)
        major.setCosmetic(True)
        # (the lines in two batches, minor and major: one call each instead of thousands, every frame of a drag)
        i0, i1 = math.ceil(x0 / g), math.floor(x1 / g)
        j0, j1 = math.ceil(y0 / g), math.floor(y1 / g)
        lines: dict[bool, list] = {False: [], True: []}
        for i in range(i0, i1 + 1):
            lines[i % 10 == 0].append(QLineF(i * g, y0, i * g, y1))
        for j in range(j0, j1 + 1):
            lines[j % 10 == 0].append(QLineF(x0, j * g, x1, j * g))
        aa = p.testRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.Antialiasing, False)     # (lines along the axes: as sharp without, and several times quicker)
        for is_major, ls in lines.items():
            if ls:
                p.setPen(major if is_major else minor)
                p.drawLines(ls)
        p.setRenderHint(QPainter.Antialiasing, aa)

    def _paint_origin(self, p: QPainter, sh) -> None:
        from ..post.engine import ORIGINS
        fx, fy = ORIGINS.get(self.ctrl.project.material.xy_origin, (0, 0))
        o = (fx * sh.width, fy * sh.height)
        p.save()
        p.resetTransform()
        q = self.world_to_screen(*o)
        p.setPen(QPen(QColor("#c00000"), 2))
        p.drawLine(q, q + QPointF(28, 0))
        p.setPen(QPen(QColor("#008000"), 2))
        p.drawLine(q, q + QPointF(0, -28))
        p.setPen(QPen(QColor(theme.get().text), 1))
        p.drawEllipse(q, 3, 3)
        p.restore()

    def _paint_start(self, p: QPainter, c, arrow: bool) -> None:
        q = self.world_to_screen(*c.start)
        p.setPen(QPen(QColor("#ffffff"), 1.2))                 # (a white rim: it shows on the vector's own line)
        p.setBrush(QBrush(QColor("#1a9641")))
        p.drawEllipse(q, 4, 4)
        if not arrow:
            return
        seg = c.segs[0]
        m = seg.point_at(0.5)
        t = seg.tangent_at(0.5)
        qm = self.world_to_screen(*m)
        ang = math.atan2(-t[1], t[0])
        a1 = qm + QPointF(-9 * math.cos(ang - 0.45), -9 * math.sin(ang - 0.45))
        a2 = qm + QPointF(-9 * math.cos(ang + 0.45), -9 * math.sin(ang + 0.45))
        p.drawPolygon([qm, a1, a2])

    def _paint_toolpaths(self, p: QPainter) -> None:
        self._toolpath_cache()
        for feed, rapid, drills, color, width, _solid, _tool in self._tp_cache:
            c = QColor(color)
            if self.ctrl.settings.solid_toolpaths:      # (the solid shows the cuts: only the moves in the air on it)
                rp = QPen(QColor(220, 30, 30, 140), 0.8, Qt.DashLine)
                rp.setCosmetic(True)
                p.setPen(rp)
                self._draw_pieces(p, rapid, self._world_view())
                continue
            self._paint_lines(p, feed, rapid, drills, c, width)

    def _toolpath_cache(self) -> None:
        if self._tp_cache is None:
            self._tp_cache = []
            ctrl = self.ctrl
            idx = {t.id: i for i, t in enumerate(ctrl.project.toolpaths)}
            for tp in ctrl.sheet_toolpaths() + list(ctrl.backplot):
                feed, rapid, drills, solid = self._tp_lines(tp, bool(ctrl.settings.solid_toolpaths))
                color = "#8e44ad" if tp.op == "gcode" else TP_COLORS[idx.get(tp.def_id, 0) % len(TP_COLORS)]
                st = tp.stats(timed=False)
                width = tp.tool.radius_at_depth(-st.zmin) * 2 if tp.tool.is_tapered else tp.tool.diameter
                self._tp_cache.append((feed, rapid, drills, color, width, solid, tp.tool))
            here = {id(tp) for tp in ctrl.sheet_toolpaths(enabled_only=False)} | {id(tp) for tp in ctrl.backplot}
            self._tp_kept = {k: v for k, v in self._tp_kept.items() if k in here}

    def _tp_lines(self, tp, solid: bool) -> tuple:
        """The lines of a toolpath to draw, in pieces with their boxes (a tile of the drawing draws only those that reach it).
        Kept while its moves are the same: every change of the project made them anew for all toolpaths."""
        kept = self._tp_kept.get(id(tp))
        if kept is None or kept[0] is not tp or kept[1] is not tp.moves or kept[2] != len(tp.moves):
            feed, rapid, drills = toolpath_paths(tp)
            kept = self._tp_kept[id(tp)] = [tp, tp.moves, len(tp.moves), _pieces(feed), _pieces(rapid), drills, None]
        if solid and kept[6] is None:
            kept[6] = [(z, _pieces(path)) for z, path in toolpath_solid(tp)]
        return kept[3], kept[4], kept[5], kept[6] if solid else []

    def _world_view(self, grow: float = 0.0) -> QRectF:
        """What the view (or the tile being drawn) shows, in world units, ``grow`` wider on every side."""
        m = self._cull_px
        x0, y1 = self.screen_to_world(QPointF(-m, -m))
        x1, y0 = self.screen_to_world(QPointF(self.width() + m, self.height() + m))
        return QRectF(x0 - grow, y0 - grow, x1 - x0 + 2 * grow, y1 - y0 + 2 * grow)

    @staticmethod
    def _draw_pieces(p: QPainter, pieces: list, view: QRectF) -> None:
        for path, box in pieces:
            if box.intersects(view):
                p.drawPath(path)

    def _paint_lines(self, p: QPainter, feed, rapid, drills, c: QColor, width: float) -> None:
        view = self._world_view()
        if self.ctrl.settings.show_tool_width:
            wc = QColor(c)
            wc.setAlpha(60)
            pen = QPen(wc, width)
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(pen)
            self._draw_pieces(p, feed, self._world_view(width / 2))
        pen = QPen(c, 1.0)
        pen.setCosmetic(True)
        p.setPen(pen)
        self._draw_pieces(p, feed, view)
        rp = QPen(QColor(220, 30, 30, 140), 0.8, Qt.DashLine)
        rp.setCosmetic(True)
        p.setPen(rp)
        self._draw_pieces(p, rapid, view)
        if drills:
            p.setPen(pen)
            r = self.px(5)
            for x, y in drills:
                p.drawEllipse(QPointF(x, y), r, r)
                p.drawLine(QPointF(x - r, y), QPointF(x + r, y))
                p.drawLine(QPointF(x, y - r), QPointF(x, y + r))

    def _paint_solid(self, p: QPainter) -> None:
        """The toolpaths drawn solid, as ArtCAM does: every cut as wide as the tool at its depth, shallow cuts first
        and light, the deepest last and in the full colour of the toolpath (what is seen is the shape the tool leaves)."""
        sheet = self.ctrl.sheet
        thick = (sheet.thickness if sheet is not None and sheet.thickness else None) or self.ctrl.project.material.thickness
        layers = []
        for _f, _r, _d, color, _w, solid, tool in self._tp_cache:
            for z, path in solid:
                layers.append((z, path, color, tool))
        deepest = max([thick or 0.0] + [-z for z, *_ in layers]) if layers else 0.0
        through = thick or deepest
        for z, path, color, tool in sorted(layers, key=lambda l: -l[0]):
            depth = -z
            width = tool.radius_at_depth(depth) * 2 if tool.is_tapered else tool.diameter
            pen = QPen(solid_color(color, depth, through), max(width, 1e-3))
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(pen)
            self._draw_pieces(p, path, self._world_view(width / 2))

    # -- events ----------------------------------------------------------------------------------------
    def resizeEvent(self, ev) -> None:
        if ev.oldSize().width() <= 0:
            self.zoom_extents()
        super().resizeEvent(ev)

    def wheelEvent(self, ev) -> None:
        d = ev.angleDelta().y()
        if d:
            self.zoom_by(1.2 ** (d / 120.0), ev.position())

    def _world(self, ev) -> Pt:
        return self.screen_to_world(ev.position())

    def mousePressEvent(self, ev) -> None:
        self.setFocus()
        if ev.button() == Qt.MiddleButton or (ev.button() == Qt.LeftButton and self._space):
            self._pan_from = ev.position()
            self.setCursor(Qt.ClosedHandCursor)
            return
        kind = self._ruler_hit(ev.position()) if ev.button() == Qt.LeftButton else None
        if kind is not None:
            # pick up an existing guide under the cursor (along the ruler) or start a new one
            # an existing guide is picked up where it meets the other ruler: horizontal guides on
            # the left ruler, vertical guides on the top ruler
            pos = ev.position()
            idx = None
            for i, (k, v) in enumerate(self.guides()):
                q = self.world_to_screen(v, v)
                if k != kind and abs((q.y() if k == "h" else q.x()) - (pos.y() if k == "h" else pos.x())) < 4:
                    idx, kind = i, k
            if idx is None:
                self._guide_drag = [kind, None, self._guide_value(kind, pos)]
            else:
                self._guide_drag = [kind, idx, self.guides()[idx][1]]
            return
        light = getattr(self.tool, "overlay_only", False)
        self.tool.press(ev, self._world(ev))
        self.update_overlay() if light else self.update()

    def mouseMoveEvent(self, ev) -> None:
        w = self._world(ev)
        self.mouse_world = w
        if self._pan_from is not None:
            d = ev.position() - self._pan_from
            self._pan_from = ev.position()
            self.cx -= d.x() / self.scale
            self.cy += d.y() / self.scale
            self._view_moved()
            return
        self.cursor_moved.emit(*w)
        if self._guide_drag is not None:
            self._guide_drag[2] = self._guide_value(self._guide_drag[0], ev.position())
            self.update()
            return
        self.tool.move(ev, w)
        self.update_overlay()

    def mouseReleaseEvent(self, ev) -> None:
        if self._pan_from is not None and ev.button() in (Qt.MiddleButton, Qt.LeftButton):
            self._pan_from = None
            self.setCursor(self.tool.cursor)
            self._view_moved()
            return
        if self._guide_drag is not None:
            kind, idx, val = self._guide_drag
            self._guide_drag = None
            guides = [list(g) for g in self.guides()]
            if ev.position().x() < self.RULER or ev.position().y() < self.RULER:
                if idx is not None:  # dragged back onto a ruler: delete
                    del guides[idx]
                    self.set_guides(guides)
            else:
                if idx is None:
                    guides.append([kind, val])
                else:
                    guides[idx][1] = val
                self.set_guides(guides)
            self.update()
            return
        light = getattr(self.tool, "overlay_only", False)
        self.tool.release(ev, self._world(ev))
        self.update_overlay() if light else self.update()

    def mouseDoubleClickEvent(self, ev) -> None:
        light = getattr(self.tool, "overlay_only", False)
        self.tool.double_click(ev, self._world(ev))
        self.update_overlay() if light else self.update()

    def keyPressEvent(self, ev) -> None:
        if ev.key() == Qt.Key_Space and not ev.isAutoRepeat():
            self._space = True
            self.setCursor(Qt.OpenHandCursor)
            return
        light = getattr(self.tool, "overlay_only", False)
        if self.tool.key(ev):
            self.update_overlay() if light else self.update()
            return
        k = ev.key()
        if k == Qt.Key_Escape:
            self.cancel_tool()
        elif k in (Qt.Key_F, Qt.Key_Home):
            self.zoom_extents()
        elif k in (Qt.Key_Plus, Qt.Key_Equal):
            self.zoom_by(1.25)
        elif k == Qt.Key_Minus:
            self.zoom_by(0.8)
        else:
            super().keyPressEvent(ev)
            return
        self.update()

    def keyReleaseEvent(self, ev) -> None:
        if ev.key() == Qt.Key_Space and not ev.isAutoRepeat():
            self._space = False
            self.setCursor(self.tool.cursor)
            return
        super().keyReleaseEvent(ev)

    def over_selection(self, w: Pt) -> bool:
        """Whether ``w`` is on a selected vector or inside the box around the selection."""
        objs = self.ctrl.selected_objects()
        if not objs:
            return False
        bb = BBox()
        for o in objs:
            bb = bb.union(self.obj_bbox(o))
        return bb.inflated(self.px(self.PICK_PX)).contains(w)

    def contextMenuEvent(self, ev) -> None:
        pos = QPointF(ev.pos())
        w = self.screen_to_world(pos)
        if self.tool.context_menu(pos, w):
            return
        if self.tool.name == "select":     # (a vector that is right-clicked is the one the menu is about)
            obj = self.hit(w)
            if obj is not None and obj.id not in self.ctrl.selection:
                self.ctrl.select([obj.id])
        if self.context_menu_hook is not None:
            self.context_menu_hook(ev.globalPos(), self.over_selection(w), w)

    def leaveEvent(self, ev) -> None:
        self.hover_id = None
        if self.tool is not None:
            self.tool.leave()
        self.snap_done()
        self.update_overlay()
