"""Interactive canvas tools: selection/transform, node editing, drawing and measuring."""
from __future__ import annotations

import math
import time

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPolygonF, QTransform
from PySide6.QtWidgets import QMenu, QMessageBox

from ..i18n import tr
from ..core import shapes, vectorops
from ..core.document import VectorObject
from ..core.geom import Arc, BBox, Bezier, Contour, Line, Pt, Transform, add, dist, sub
from . import menus, snap as snapping, theme
from .qtgeom import contours_path


def qtransform(T: Transform) -> QTransform:
    return QTransform(T.a, T.b, T.c, T.d, T.e, T.f)


class CanvasTool:
    name = "tool"
    prompt = ""
    cursor = Qt.CrossCursor

    def __init__(self, canvas):
        self.canvas = canvas
        self.ctrl = canvas.ctrl

    def activate(self) -> None:
        pass

    def deactivate(self) -> None:
        pass

    def cancel(self) -> None:
        pass

    def leave(self) -> None:
        """The pointer left the drawing."""

    def press(self, ev, w: Pt) -> None:
        pass

    def move(self, ev, w: Pt) -> None:
        pass

    def release(self, ev, w: Pt) -> None:
        pass

    def double_click(self, ev, w: Pt) -> None:
        pass

    def key(self, ev) -> bool:
        return False

    def paint(self, p: QPainter) -> None:
        pass

    def context_menu(self, pos, w: Pt) -> bool:
        return False

    # helpers
    def s(self, pt: Pt) -> QPointF:
        return self.canvas.world_to_screen(*pt)

    def say(self, text: str) -> None:
        self.canvas.prompt.emit(text)


def _sel_bbox(objs) -> BBox:
    bb = BBox()
    for o in objs:
        bb = bb.union(o.bbox())
    return bb


def _box_place(bb: BBox | None, T: Transform) -> tuple[float, float] | None:
    """Where in the box ``bb`` (0..1 across and up) the point lies that ``T``, a turn or a scaling, leaves where it is."""
    if bb is None or bb.empty:
        return None
    a, b, c, d = T.a - 1.0, T.b, T.c, T.d - 1.0          # (x' = a x + c y + e, y' = b x + d y + f)
    det = a * d - b * c
    if abs(det) > 1e-12:
        x, y = (-T.e * d + T.f * c) / det, (-T.f * a + T.e * b) / det
    else:                                                # (scaled along one axis only: every point of the other one stays)
        x = -T.e / a if abs(a) > 1e-12 else bb.center[0]
        y = -T.f / d if abs(d) > 1e-12 else bb.center[1]
    return ((x - bb.xmin) / bb.width if bb.width > 1e-9 else 0.5, (y - bb.ymin) / bb.height if bb.height > 1e-9 else 0.5)


def _same_on(ctrl, T: Transform, at: tuple[float, float] | None) -> Transform:
    """The turn or scaling ``T`` done again on what is selected now: about the same place of its box."""
    if at is None:
        return T
    bb = _sel_bbox([o for o in ctrl.selected_objects() if ctrl.editable(o)])
    if bb.empty:
        return T
    x, y = bb.xmin + at[0] * bb.width, bb.ymin + at[1] * bb.height
    return Transform(T.a, T.b, T.c, T.d, x - T.a * x - T.c * y, y - T.b * x - T.d * y)


# ---------------------------------------------------------------------------
# selection / transform
# ---------------------------------------------------------------------------

NUDGE_PX = 10.0          # the automatic arrow key step is about this many pixels on the screen
_NICE = (1.0, 2.0, 5.0)


def nice_step(mm: float) -> float:
    """The round number (1, 2 or 5 times a power of ten, 0.001 to 1000 mm) nearest ``mm`` on a log scale."""
    mm = min(1000.0, max(0.001, mm))
    best, bd = 1.0, math.inf
    for e in range(-3, 4):
        for m in _NICE:
            v = m * 10.0 ** e
            d = abs(math.log(v) - math.log(mm))
            if d < bd:
                best, bd = v, d
    return round(best, 6)


def nudge_step(settings, mm_per_px: float) -> float:
    """The step of the arrow keys (mm): fixed, or (auto) a round number of about NUDGE_PX pixels at this zoom, so a far
    view moves a lot and a close one finely. Snapping to the grid makes the fixed step the grid's."""
    if getattr(settings, "nudge_mode", "auto") == "fixed":
        if settings.snap_grid and settings.grid > 0:
            return float(settings.grid)
        return max(1e-6, float(getattr(settings, "nudge_step", 1.0) or 1.0))
    return nice_step(NUDGE_PX * mm_per_px)


class SelectTool(CanvasTool):
    name = "select"
    overlay_only = True       # (what it draws is over the drawing; a change of the selection or the drawing redraws it)
    prompt = ("Click to select (Shift or Ctrl: add, or take out what is selected). Drag to move (Ctrl+drag: copy), handles to "
              "scale/rotate, double-click to edit nodes. Arrows nudge. B: start points. Transform panel: Alt+F7..F11.")
    cursor = Qt.ArrowCursor
    HANDLE = 5.0
    DRAG_PICTURE = 60     # more vectors than this are dragged as a picture of them
    GAP = 3.0             # the handles stand this many pixels outside the selection: its outline stays free to grab
    SMALL = 44.0          # a side shorter than this on the screen has no middle handle (the corners would cover it)

    def __init__(self, canvas):
        super().__init__(canvas)
        self.mode: str | None = None
        self.start: Pt | None = None
        self.cur: Pt | None = None
        self.anchor: Pt | None = None
        self.preview: Transform | None = None
        self.press_screen: QPointF | None = None
        self.src = None                       # the features of the dragged selection that cling, and the one the grid takes
        self.grab = 0
        self.copying = False                  # Ctrl was down when the drag began: it makes a copy
        self.unselect_on_click: str | None = None   # Shift/Ctrl+click on a selected vector takes it out when it is only a click
        self.clear_on_click = False           # pressed on an empty spot inside the selection: a click there unselects

    def cancel(self) -> None:
        self.mode = None
        self.preview = None
        self.copying = False
        self.unselect_on_click = None
        self.clear_on_click = False

    def _empty_spot(self) -> str:
        """What an empty spot inside the selection's box does (Preferences): clear, keep or outside."""
        v = getattr(self.ctrl.settings, "empty_in_selection", "clear")
        return v if v in ("clear", "keep", "outside") else "clear"

    def _screen_box(self) -> QRectF | None:
        """The selection's box on the screen (``None``: nothing editable selected)."""
        objs = [o for o in self.ctrl.selected_objects() if self.ctrl.editable(o)]
        if not objs:
            return None
        bb = BBox()
        for o in objs:                        # (the canvas keeps every vector's box: this is on every mouse move)
            bb = bb.union(self.canvas.obj_bbox(o))
        return QRectF(self.s((bb.xmin, bb.ymax)), self.s((bb.xmax, bb.ymin))).normalized()

    def _handles(self) -> dict[str, QPointF]:
        """The handles on the screen, a little outside the selection's box; none when they are switched off
        (Vectors > Edit > Resize Handles), no middle ones on a side too short to have room for them."""
        if not getattr(self.ctrl.settings, "resize_handles", True):
            return {}
        r = self._screen_box()
        if r is None:
            return {}
        d = self.HANDLE + self.GAP
        x0, y0, x1, y1 = r.left() - d, r.top() - d, r.right() + d, r.bottom() + d   # (screen: y grows downwards)
        xm, ym = r.center().x(), r.center().y()
        out = {"nw": QPointF(x0, y0), "ne": QPointF(x1, y0), "se": QPointF(x1, y1), "sw": QPointF(x0, y1)}
        if r.width() >= self.SMALL:
            out["n"], out["s"] = QPointF(xm, y0), QPointF(xm, y1)
        if r.height() >= self.SMALL:
            out["w"], out["e"] = QPointF(x0, ym), QPointF(x1, ym)
        out["rot"] = QPointF(xm, y0 - 26)
        return out

    def _in_selection_box(self, pos: QPointF) -> bool:
        """Whether the pointer is inside the box of the selection (a selected rectangle is dragged from inside it)."""
        r = self._screen_box()
        return r is not None and r.adjusted(-1, -1, 1, 1).contains(pos)

    def _handle_at(self, pos: QPointF) -> str | None:
        for k, q in self._handles().items():
            if abs(q.x() - pos.x()) <= self.HANDLE + 2 and abs(q.y() - pos.y()) <= self.HANDLE + 2:
                return k
        return None

    def press(self, ev, w: Pt) -> None:
        if ev.button() != Qt.LeftButton:
            return
        self.press_screen = ev.position()
        self.start = w
        self.cur = w
        self.copying = False
        self.unselect_on_click = None
        self.clear_on_click = False
        h = self._handle_at(ev.position())
        if h is not None:
            self.mode = "rotate" if h == "rot" else "scale:" + h
            self.bb = _sel_bbox([o for o in self.ctrl.selected_objects() if self.ctrl.editable(o)])
            # the handle stands a little outside the box: what it moves is the box's edge, so the pointer's distance
            # to that edge is kept (no jump when it is taken)
            bb = self.bb
            ex = bb.xmin if "w" in h else bb.xmax if "e" in h else w[0]
            ey = bb.ymin if "s" in h else bb.ymax if "n" in h else w[1]
            self.grab_off = (ex - w[0], ey - w[1])
            return
        obj = self.canvas.hit(w)
        mods = ev.modifiers()
        if (obj is None and not (mods & (Qt.ShiftModifier | Qt.ControlModifier)) and self._empty_spot() != "outside"
                and self._in_selection_box(ev.position())):
            # inside the box of what is selected (a rectangle's empty middle): a drag moves it; a click unselects
            # (or keeps it: Preferences)
            self.mode = "move"
            self.clear_on_click = self._empty_spot() == "clear"
            self.anchor = w
            self.src, self.grab = self.canvas.move_sources(
                [o for o in self.ctrl.selected_objects() if self.ctrl.editable(o)], w)
            return
        if obj is not None:
            if mods & Qt.ShiftModifier:
                # Shift+click adds, or takes out a selected one; Shift+drag moves it straight: which shows when the mouse moves
                if obj.id in self.ctrl.selection:
                    self.unselect_on_click = obj.id
                else:
                    self.ctrl.select([obj.id], "add")
            elif mods & Qt.ControlModifier:
                # Ctrl+click toggles, Ctrl+drag copies: which of the two it is shows when the mouse moves
                self.copying = True
                if obj.id in self.ctrl.selection:
                    self.unselect_on_click = obj.id
                else:
                    self.ctrl.select([obj.id], "add")
            elif obj.id not in self.ctrl.selection:
                self.ctrl.select([obj.id])
            self.mode = "move"
            self.anchor = w                      # (where it was taken: the pointer moves it, what clings is a feature)
            self.src, self.grab = self.canvas.move_sources(
                [o for o in self.ctrl.selected_objects() if self.ctrl.editable(o)], w)
            return
        self.mode = "band"

    def move(self, ev, w: Pt) -> None:
        cv = self.canvas
        if self.mode is None:
            o = cv.hit(w)
            cv.hover_id = o.id if o else None
            h = self._handle_at(ev.position())
            if h == "rot":
                cv.setCursor(Qt.CrossCursor)
            elif h in ("ne", "sw"):
                cv.setCursor(Qt.SizeBDiagCursor)
            elif h in ("nw", "se"):
                cv.setCursor(Qt.SizeFDiagCursor)
            elif h in ("n", "s"):
                cv.setCursor(Qt.SizeVerCursor)
            elif h in ("e", "w"):
                cv.setCursor(Qt.SizeHorCursor)
            elif (o is not None and o.id in self.ctrl.selection
                  or o is None and self._empty_spot() == "keep" and self._in_selection_box(ev.position())):
                # (an empty spot where a click unselects has the plain arrow: the move cursor comes with the drag)
                cv.setCursor(Qt.SizeAllCursor)
            else:
                cv.setCursor(Qt.ArrowCursor)
            cv.snap_done()
            return
        self.cur = w
        moved = self.press_screen is not None and (ev.position() - self.press_screen).manhattanLength() > 3
        if not moved:
            return
        if self.mode == "move":
            dx, dy = w[0] - self.anchor[0], w[1] - self.anchor[1]
            axes = (True, True)
            if ev.modifiers() & Qt.ShiftModifier:  # constrain to horizontal / vertical
                axes = (True, False) if abs(dx) >= abs(dy) else (False, True)
                dx, dy = (dx, 0.0) if axes[0] else (0.0, dy)
            copy = self.copying or bool(ev.modifiers() & Qt.ControlModifier)
            # a feature of what is dragged (a corner, a middle, a node) clings to the drawing, exactly; a copy may
            # cling to the vectors it is a copy of
            dx, dy = cv.snap_move(self.src, self.grab, (dx, dy), frozenset() if copy else set(self.ctrl.selection),
                                  axes)
            self.preview = Transform.translate(dx, dy)
            cv.setCursor(Qt.DragCopyCursor if copy else Qt.SizeAllCursor)
            self.say(f"{'Copy' if copy else 'Move'} dX {self.ctrl.units.fmt(dx)}  dY {self.ctrl.units.fmt(dy)}"
                     "  (Alt: no snapping)")
        elif self.mode == "rotate":
            c = self.bb.center
            a = math.atan2(w[1] - c[1], w[0] - c[0]) - math.atan2(self.start[1] - c[1], self.start[0] - c[0])
            deg = math.degrees(a)
            if ev.modifiers() & Qt.ShiftModifier:
                deg = round(deg / 15) * 15
            self.preview = Transform.rotate(math.radians(deg), c)
            self.say(f"Rotate {deg:.1f}° (Shift: 15° steps)")
        elif self.mode and self.mode.startswith("scale:"):
            off = getattr(self, "grab_off", (0.0, 0.0))
            self.preview = self._scale_transform(self.mode[6:], cv.snap((w[0] + off[0], w[1] + off[1])), ev.modifiers())
        elif self.mode == "band":
            cv.snap_done()

    def _scale_transform(self, h: str, w: Pt, mods) -> Transform:
        bb = self.bb
        about_centre = bool(mods & Qt.ControlModifier)
        # fixed point: the opposite side (or the centre with Ctrl)
        ax = bb.xmax if "w" in h else bb.xmin if "e" in h else None
        ay = bb.ymax if "s" in h else bb.ymin if "n" in h else None
        if about_centre:
            ax = bb.center[0] if ax is not None else None
            ay = bb.center[1] if ay is not None else None
        hx = bb.xmin if "w" in h else bb.xmax
        hy = bb.ymin if "s" in h else bb.ymax
        sx = (w[0] - ax) / (hx - ax) if ax is not None and abs(hx - ax) > 1e-9 else 1.0
        sy = (w[1] - ay) / (hy - ay) if ay is not None and abs(hy - ay) > 1e-9 else 1.0
        if len(h) == 2 and not (mods & Qt.ShiftModifier):
            s = sx if abs(sx) >= abs(sy) else sy
            sx = sy = s
        sx = sx if abs(sx) > 1e-3 else 1e-3
        sy = sy if abs(sy) > 1e-3 else 1e-3
        piv = (ax if ax is not None else bb.center[0], ay if ay is not None else bb.center[1])
        self.say(f"Scale {sx * 100:.1f}% x {sy * 100:.1f}%  (Shift: free, Ctrl: about centre)")
        return Transform.scale(sx, sy, piv)

    def release(self, ev, w: Pt) -> None:
        mode, T = self.mode, self.preview
        copy = mode == "move" and (self.copying or bool(ev.modifiers() & Qt.ControlModifier))
        unselect = self.unselect_on_click
        clear = self.clear_on_click
        self.mode = None
        self.preview = None
        self.copying = False
        self.unselect_on_click = None
        self.clear_on_click = False
        self.canvas.snap_done()
        self.canvas.setCursor(self.cursor)
        if ev.button() != Qt.LeftButton:
            return
        if mode == "move" and T is None and unselect is not None:       # (only a Shift+click or Ctrl+click)
            self.ctrl.select([unselect], "remove")
            self.say(self.prompt)
            return
        if mode == "move" and T is None and clear:                      # (a click on an empty spot in the box)
            o = self.canvas.hit_inside(w)
            self.ctrl.select([o.id] if o is not None else [])
            return
        if mode == "band":
            a, b = self.start, w
            far = self.press_screen is not None and (ev.position() - self.press_screen).manhattanLength() > 3
            if far:
                r = BBox.of_points([a, b])
                crossing = b[0] < a[0]
                ids = [o.id for o in self.canvas.objects_in_rect(r, crossing)]
                m = ev.modifiers()
                if m & Qt.ShiftModifier:          # (a box round nothing but selected vectors takes them out)
                    self.ctrl.select(ids, "remove" if set(ids) <= set(self.ctrl.selection) else "add")
                else:
                    self.ctrl.select(ids, "toggle" if m & Qt.ControlModifier else "replace")
            else:
                o = self.canvas.hit_inside(w)              # (a click inside a filled shape or a picture takes it)
                if ev.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier):
                    if o is not None:
                        self.ctrl.select([o.id], "toggle")
                else:
                    self.ctrl.select([o.id] if o is not None else [])
            return
        if T is not None and copy:
            if self.ctrl.transform_selection(T, 1, "Copy"):  # (the copies are selected, the originals stay)
                self.ctrl.repeatable.emit("Copy", lambda c: c.transform_selection(T, 1, "Copy"))
        elif T is not None:
            label = {"move": "Move"}.get(mode, "Rotate" if mode == "rotate" else "Scale")
            fixed = _box_place(getattr(self, "bb", None), T) if mode != "move" else None
            if self.ctrl.transform_selection(T, 0, label):
                self.ctrl.repeatable.emit(label, lambda c: c.transform_selection(_same_on(c, T, fixed), 0, label))
        self.say(self.prompt)

    def double_click(self, ev, w: Pt) -> None:
        obj = self.canvas.hit(w)
        if obj is not None:
            self.ctrl.select([obj.id])
            self.canvas.set_tool(NodeTool(self.canvas))

    def key(self, ev) -> bool:
        k = ev.key()
        if k in (Qt.Key_Delete, Qt.Key_Backspace):
            self.ctrl.delete_selection()
            return True
        steps = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0), Qt.Key_Up: (0, 1), Qt.Key_Down: (0, -1)}
        if k in steps and self.ctrl.selection:
            g = nudge_step(self.ctrl.settings, self.canvas.px(1.0))
            if ev.modifiers() & Qt.ShiftModifier:
                g *= 10
            elif ev.modifiers() & Qt.ControlModifier:
                g /= 10
            dx, dy = steps[k]
            T = Transform.translate(dx * g, dy * g)
            if self.ctrl.transform_selection(T, 0, "Nudge"):
                self.ctrl.repeatable.emit("Nudge", lambda c: c.transform_selection(T, 0, "Nudge"))
            auto = getattr(self.ctrl.settings, "nudge_mode", "auto") != "fixed"
            self.say(f"Nudged {self.ctrl.units.fmt(g)} ({'automatic step, follows the zoom' if auto else 'fixed step'}; "
                     "Shift x10, Ctrl /10)")
            return True
        return False

    def paint(self, p: QPainter) -> None:
        cv = self.canvas
        if self.mode == "band" and self.start and self.cur:
            a, b = self.s(self.start), self.s(self.cur)
            crossing = self.cur[0] < self.start[0]
            col = QColor("#2ca02c") if crossing else QColor("#1f78b4")
            pen = QPen(col, 1, Qt.DashLine if crossing else Qt.SolidLine)
            p.setPen(pen)
            fill = QColor(col)
            fill.setAlpha(30)
            p.setBrush(fill)
            p.drawRect(QRectF(a, b).normalized())
        if self.preview is not None:
            p.save()
            pen = QPen(QColor("#1f78b4"), 1.5)
            pen.setCosmetic(True)
            objs = self.ctrl.selected_objects()
            if len(objs) > self.DRAG_PICTURE:
                # (many vectors: drawn once, the picture is put up moved, turned or scaled on every move of the mouse)
                pm, at, V = cv.selection_picture(objs, pen)
                p.setTransform(V.inverted()[0] * qtransform(self.preview) * V)
                t = self.preview
                p.setRenderHint(QPainter.SmoothPixmapTransform, (t.a, t.b, t.c, t.d) != (1.0, 0.0, 0.0, 1.0))
                p.drawPixmap(at, pm)
            else:
                p.setTransform(qtransform(self.preview) * cv.view_transform())
                p.setPen(pen)
                p.setBrush(Qt.NoBrush)
                for o in objs:
                    p.drawPath(cv.obj_path(o))
            p.restore()
            return
        box = self._screen_box()
        if box is not None:                      # (the box shows the selection also when the handles are off)
            p.setPen(QPen(QColor(theme.get().handle_edge), 1, Qt.DotLine))
            p.setBrush(Qt.NoBrush)
            p.drawRect(box)
        hs = self._handles()
        if hs:
            p.setPen(QPen(QColor(theme.get().handle_edge), 1, Qt.DotLine))
            p.drawLine(QPointF(box.center().x(), box.top()), hs["rot"])
            t = theme.get()
            p.setPen(QPen(QColor(t.handle_edge), 1))
            p.setBrush(QBrush(QColor(t.handle_fill)))
            for k, q in hs.items():
                if k == "rot":
                    p.drawEllipse(q, self.HANDLE, self.HANDLE)
                else:
                    p.drawRect(QRectF(q.x() - self.HANDLE, q.y() - self.HANDLE, 2 * self.HANDLE, 2 * self.HANDLE))


# ---------------------------------------------------------------------------
# node editing
# ---------------------------------------------------------------------------

class NodeTool(CanvasTool):
    name = "nodes"
    prompt = ("Node editing: drag nodes and bezier handles, double-click a span to insert a node, Del deletes "
              "selected nodes, right-click for span/node options, Esc to finish.")
    cursor = Qt.ArrowCursor
    R = 4.0

    def __init__(self, canvas):
        super().__init__(canvas)
        self.sel: set[tuple[str, int, int]] = set()
        self.drag = None
        self.span = None
        self.orig: dict = {}
        self.moved = False
        self.known: dict[tuple[str, int], tuple[VectorObject, int]] = {}    # what the picked nodes are of: the vector, its nodes

    def _drop_old(self) -> None:
        """Nodes are picked by their number: once the vector is another one (an undo, another sheet) or has other nodes, a
        number means another node or none, and Delete would take the wrong one away."""
        def there(key) -> bool:
            o, ci = self._obj(key[0]), key[1]
            if o is None or ci >= len(o.contours):
                return False
            now = (o, vectorops.node_count(o.contours[ci]))
            was = self.known.setdefault(key[:2], now)
            return was[0] is o and was[1] == now[1]
        self.sel = {k for k in self.sel if there(k)}
        if self.span is not None and not there(self.span[1:3]):
            self.span = None
        if self.drag is not None and not there(self.drag[1:3]):     # (undone while it was dragged: its step is gone as well)
            self.drag = None
            self.moved = False

    def _know(self, oid: str, ci: int) -> None:
        o = self._obj(oid)
        self.known[(oid, ci)] = (o, vectorops.node_count(o.contours[ci]))

    def cancel(self) -> None:
        """Esc, or another tool, in the middle of a drag: everything where it was."""
        self._drop_old()
        if self.drag is None:
            return
        for (oid, ci), c in self.orig.items():
            o = self._obj(oid)
            if o is not None and ci < len(o.contours):
                o.contours[ci] = c
                self.canvas.invalidate(o)
        self.drag = None
        self.moved = False
        self.ctrl.undo_stack.discard_last()

    def activate(self) -> None:
        super().activate()
        self.ctrl.node_tool = self          # (Vectors > Straighten Lines works on the lines between the nodes picked here)

    def deactivate(self) -> None:
        self.cancel()
        if getattr(self.ctrl, "node_tool", None) is self:
            self.ctrl.node_tool = None
        super().deactivate()

    def picked(self) -> dict[str, dict[int, set[int]]]:
        """The nodes picked, by vector and contour."""
        self._drop_old()
        out: dict[str, dict[int, set[int]]] = {}
        for oid, ci, ni in self.sel:
            out.setdefault(oid, {}).setdefault(ci, set()).add(ni)
        return out

    def straighten(self, oid: str, ci: int, segs: set[int]) -> None:
        self._apply(oid, ci, lambda c: vectorops.straighten(c, segs)[0], "Straighten lines")

    def targets(self) -> list[VectorObject]:
        return [o for o in self.ctrl.selected_objects() if self.ctrl.editable(o)]

    def _pick(self, pos: QPointF):
        best = None
        tol = 7.0
        for o in self.targets():
            for ci, c in enumerate(o.contours):
                for si, sg in enumerate(c.segs):
                    if isinstance(sg, Bezier):
                        for which, cp in ((1, sg.c1), (2, sg.c2)):
                            q = self.s(cp)
                            d = math.hypot(q.x() - pos.x(), q.y() - pos.y())
                            if d <= tol and (best is None or d < best[0]):
                                best = (d, ("ctrl", o.id, ci, si, which))
                for ni, pt in enumerate(c.nodes()):
                    q = self.s(pt)
                    d = math.hypot(q.x() - pos.x(), q.y() - pos.y())
                    if d <= tol and (best is None or d < best[0] or best[1][0] == "ctrl" and d < best[0] + 2):
                        best = (d, ("node", o.id, ci, ni))
        if best:
            return best[1]
        w = self.canvas.screen_to_world(pos)
        tolw = self.canvas.px(6)
        for o in self.targets():
            for ci, c in enumerate(o.contours):
                si, t, q, d = c.nearest(w)
                if d <= tolw:
                    return ("span", o.id, ci, si, t)
        return None

    def _obj(self, oid: str) -> VectorObject | None:
        return self.ctrl.sheet.vector(oid)

    def press(self, ev, w: Pt) -> None:
        if ev.button() != Qt.LeftButton:
            return
        self._drop_old()
        hit = self._pick(ev.position())
        self.moved = False
        if hit is None:
            obj = self.canvas.hit(w)
            self.sel.clear()
            self.span = None
            if obj is not None:
                self.ctrl.select([obj.id], "toggle" if ev.modifiers() & Qt.ShiftModifier else "replace")
            return
        self._know(hit[1], hit[2])
        if hit[0] == "span":
            self.span = hit
            self.sel.clear()
            return
        self.span = None
        if hit[0] == "node":
            key = hit[1:4]
            if ev.modifiers() & Qt.ShiftModifier:
                self.sel ^= {key}
            elif key not in self.sel:
                self.sel = {key}
        self.drag = hit
        self.start = w
        self.ctrl.checkpoint("Edit nodes")
        self.orig = {}
        for (oid, ci, ni) in (self.sel if hit[0] == "node" else {hit[1:4]}):
            o = self._obj(oid)
            if o is not None:
                self.orig[(oid, ci)] = o.contours[ci]

    def move(self, ev, w: Pt) -> None:
        self._drop_old()
        if self.drag is None:
            h = self._pick(ev.position())
            self.canvas.setCursor(Qt.SizeAllCursor if h and h[0] != "span" else
                                  Qt.PointingHandCursor if h else Qt.ArrowCursor)
            return
        kind = self.drag[0]
        oid, ci = self.drag[1], self.drag[2]
        o = self._obj(oid)
        if o is None:
            return
        target = self.canvas.snap(w, exclude={oid})
        self.moved = True
        if kind == "ctrl":
            si, which = self.drag[3], self.drag[4]
            o.contours[ci] = vectorops.move_control(self.orig[(oid, ci)], si, which, target)
        else:
            ni = self.drag[3]
            base = self.orig[(oid, ci)].nodes()[ni]
            dx, dy = target[0] - base[0], target[1] - base[1]
            for (soid, sci) in self.orig:
                c = self.orig[(soid, sci)]
                nodes = c.nodes()
                for (koid, kci, kni) in self.sel:
                    if koid == soid and kci == sci:
                        c = vectorops.move_node(c, kni, (nodes[kni][0] + dx, nodes[kni][1] + dy))
                so = self._obj(soid)
                so.contours[sci] = c
                self.canvas.invalidate(so)
        self.canvas.invalidate(o)

    def release(self, ev, w: Pt) -> None:
        self._drop_old()
        if self.drag is not None:
            self.drag = None
            if self.moved:
                self.ctrl.notify()
            else:
                self.ctrl.undo_stack.discard_last()

    def double_click(self, ev, w: Pt) -> None:
        hit = self._pick(ev.position())
        if hit and hit[0] == "span":
            self._apply(hit[1], hit[2], lambda c: vectorops.insert_node(c, hit[3], hit[4]), "Insert node")

    def _apply(self, oid: str, ci: int, fn, label: str) -> None:
        o = self._obj(oid)
        if o is None:
            return
        with self.ctrl.edit(label):
            res = fn(o.contours[ci])
            o.replace_contour(ci, res if isinstance(res, list) else [res])
        self.sel.clear()
        self.span = None

    def delete_nodes(self) -> None:
        self._drop_old()
        if not self.sel:
            return
        with self.ctrl.edit("Delete nodes"):
            by: dict[tuple[str, int], list[int]] = {}
            for oid, ci, ni in self.sel:
                by.setdefault((oid, ci), []).append(ni)
            for (oid, ci), nodes in by.items():
                o = self._obj(oid)
                c = o.contours[ci]
                for ni in sorted(nodes, reverse=True):
                    c = vectorops.delete_node(c, ni)
                o.contours[ci] = c
                o.contours = list(o.contours)
        self.sel.clear()

    def key(self, ev) -> bool:
        if ev.key() == Qt.Key_Escape and self.drag is not None:
            self.cancel()
            return True
        if ev.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            if self.drag is None:
                self.delete_nodes()
            return True
        return False

    def context_menu(self, pos, w: Pt) -> bool:
        hit = self._pick(pos)
        if hit is None:
            return False
        m = QMenu(self.canvas)
        oid, ci = hit[1], hit[2]
        self._know(oid, ci)
        o = self._obj(oid)
        c = o.contours[ci]
        if hit[0] == "node":
            ni = hit[3]
            if c.closed:      # (kept by smart start points, and the toolpaths follow at once)
                m.addAction("Set as start point", lambda: self.ctrl.edit_start(oid, ci, c.nodes()[ni]))
            m.addAction("Delete node", lambda: (self.sel.clear(), self.sel.add((oid, ci, ni)), self.delete_nodes()))
            seg = ni if ni < len(c.segs) else len(c.segs) - 1
            t = 0.0 if ni < len(c.segs) else 1.0
            m.addAction("Break at node", lambda: self._apply(oid, ci, lambda c: vectorops.break_at(c, seg, t),
                                                             "Break vector"))
            between = vectorops.segments_between(c, self.picked().get(oid, {}).get(ci, set()))
            if any(isinstance(c.segs[i], Line) for i in between):
                m.addAction("Straighten lines between the picked nodes (0° / 90°)",
                            lambda: self.straighten(oid, ci, between))
        elif hit[0] == "span":
            si, t = hit[3], hit[4]
            m.addAction("Insert node here", lambda: self._apply(oid, ci, lambda c: vectorops.insert_node(c, si, t),
                                                                "Insert node"))
            if c.closed:
                m.addAction("Set start point here", lambda: self.ctrl.edit_start(oid, ci, c.segs[si].point_at(t)))
            m.addAction("Break here", lambda: self._apply(oid, ci, lambda c: vectorops.break_at(c, si, t), "Break vector"))
            if isinstance(c.segs[si], Line):
                m.addAction("Straighten this line (0° / 90°)", lambda: self.straighten(oid, ci, {si}))
            m.addSeparator()
            for kind, label in (("line", "Convert span to line"), ("arc", "Convert span to arc"),
                                ("bezier", "Convert span to bezier")):
                m.addAction(label, lambda k=kind: self._apply(oid, ci, lambda c: vectorops.convert_segment(c, si, k),
                                                              "Convert span"))
        else:
            return False
        m.addSeparator()
        m.addAction("Reverse direction", lambda: self._apply(oid, ci, lambda c: c.reversed(), "Reverse"))
        if c.closed:
            m.addAction("Open (break at start)", lambda: self._apply(oid, ci, lambda c: vectorops.break_at(c, 0, 0.0),
                                                                     "Open vector"))
        else:
            m.addAction("Close", lambda: self._apply(oid, ci, lambda c: vectorops.close(c), "Close vector"))
        menus.show_menu(m, self.canvas.mapToGlobal(pos.toPoint()))
        return True

    def paint(self, p: QPainter) -> None:
        self._drop_old()
        if self.span is not None:
            o = self._obj(self.span[1])
            if o is not None and self.span[2] < len(o.contours) and self.span[3] < len(o.contours[self.span[2]].segs):
                seg = o.contours[self.span[2]].segs[self.span[3]]
                p.save()
                p.setTransform(self.canvas.view_transform())
                pen = QPen(QColor("#ff7f00"), 3.5)
                pen.setCosmetic(True)
                p.setPen(pen)
                p.drawPath(contours_path([Contour([seg], False)]))
                p.restore()
        R = self.R
        for o in self.targets():
            for ci, c in enumerate(o.contours):
                p.setPen(QPen(QColor("#888888"), 1))
                for sg in c.segs:
                    if isinstance(sg, Bezier):
                        a, c1, c2, b = self.s(sg.a), self.s(sg.c1), self.s(sg.c2), self.s(sg.b)
                        p.drawLine(a, c1)
                        p.drawLine(b, c2)
                        p.setBrush(QBrush(QColor("#ffffff")))
                        p.drawEllipse(c1, R - 1, R - 1)
                        p.drawEllipse(c2, R - 1, R - 1)
                for ni, pt in enumerate(c.nodes()):
                    q = self.s(pt)
                    selected = (o.id, ci, ni) in self.sel
                    p.setPen(QPen(QColor("#1f3b73"), 1))
                    if selected:
                        p.setBrush(QBrush(QColor("#e31a1c")))
                    elif ni == 0:
                        p.setBrush(QBrush(QColor("#1a9641")))
                    else:
                        p.setBrush(QBrush(QColor("#ffffff")))
                    sz = R + (1.5 if ni == 0 else 0)
                    p.drawRect(QRectF(q.x() - sz, q.y() - sz, 2 * sz, 2 * sz))


# ---------------------------------------------------------------------------
# drawing tools
# ---------------------------------------------------------------------------

class DrawTool(CanvasTool):
    shape_name = "Vector"

    def commit(self, contours: list[Contour] | Contour, name: str | None = None) -> None:
        if isinstance(contours, Contour):
            contours = [contours]
        contours = [c for c in contours if c.segs]
        if not contours:
            return
        obj = VectorObject(contours, self.ctrl.layer_id, name or self.shape_name)
        self.ctrl.add_vectors([obj], f"Draw {name or self.shape_name}")

    def preview(self, p: QPainter, contours: list[Contour]) -> None:
        p.save()
        p.setTransform(self.canvas.view_transform())
        pen = QPen(QColor("#1f78b4"), 1.5, Qt.DashLine)
        pen.setCosmetic(True)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawPath(contours_path([c for c in contours if c.segs]))
        p.restore()


class PolylineTool(DrawTool):
    name = "polyline"
    shape_name = "Polyline"
    prompt = ("Click to add points, drag for smooth (bezier) points. Click the first point to close, "
              "Enter / double-click / right-click to finish, Backspace removes the last point, Shift = 15°.")

    def __init__(self, canvas):
        super().__init__(canvas)
        self.nodes: list[tuple[Pt, Pt | None]] = []
        self.pending: tuple[Pt, Pt | None] | None = None
        self.cur: Pt | None = None
        self.skip_release = False
        self.swallow_menu = False

    def cancel(self) -> None:
        self.nodes.clear()
        self.pending = None

    def context_menu(self, pos, w: Pt) -> bool:
        swallow, self.swallow_menu = self.swallow_menu, False
        return swallow

    def _constrain(self, w: Pt, mods) -> Pt:
        if self.nodes and mods & Qt.ShiftModifier:
            a = self.nodes[-1][0]
            ang = math.atan2(w[1] - a[1], w[0] - a[0])
            ang = round(ang / (math.pi / 12)) * (math.pi / 12)
            r = dist(a, w)
            return (a[0] + r * math.cos(ang), a[1] + r * math.sin(ang))
        return w

    def press(self, ev, w: Pt) -> None:
        if ev.button() == Qt.RightButton:
            self.swallow_menu = bool(self.nodes)
            self.finish(False)
            return
        if ev.button() != Qt.LeftButton:
            return
        p = self._constrain(self.canvas.snap(w), ev.modifiers())
        if len(self.nodes) >= 2:
            q = self.s(self.nodes[0][0])
            if math.hypot(q.x() - ev.position().x(), q.y() - ev.position().y()) < 8:
                self.finish(True)
                self.skip_release = True
                return
        self.pending = (p, None)
        self.press_pos = ev.position()

    def move(self, ev, w: Pt) -> None:
        self.cur = self._constrain(self.canvas.snap(w), ev.modifiers())
        if self.pending is not None and (ev.buttons() & Qt.LeftButton):
            if (ev.position() - self.press_pos).manhattanLength() > 4:
                p = self.pending[0]
                self.pending = (p, sub(w, p))

    def release(self, ev, w: Pt) -> None:
        if self.skip_release:
            self.skip_release = False
            return
        if self.pending is not None:
            if not self.nodes or dist(self.nodes[-1][0], self.pending[0]) > 1e-9:
                self.nodes.append(self.pending)
            self.pending = None
            self.say(f"{len(self.nodes)} point(s). " + self.prompt)

    def double_click(self, ev, w: Pt) -> None:
        self.finish(False)
        self.skip_release = True

    def key(self, ev) -> bool:
        k = ev.key()
        if k in (Qt.Key_Return, Qt.Key_Enter):
            self.finish(False)
            return True
        if k == Qt.Key_Backspace and self.nodes:
            self.nodes.pop()
            return True
        if k == Qt.Key_C and len(self.nodes) >= 3:
            self.finish(True)
            return True
        return False

    def contour(self, nodes, closed: bool) -> Contour:
        segs = []
        pairs = list(zip(nodes, nodes[1:]))
        if closed:
            pairs.append((nodes[-1], nodes[0]))
        for (a, ha), (b, hb) in pairs:
            if dist(a, b) < 1e-9:
                continue
            if ha is None and hb is None:
                segs.append(Line(a, b))
            else:
                c1 = add(a, ha) if ha else a
                c2 = sub(b, hb) if hb else b
                segs.append(Bezier(a, c1, c2, b))
        return Contour(segs, closed and len(segs) >= 2)

    def finish(self, closed: bool) -> None:
        if len(self.nodes) >= 2:
            self.commit(self.contour(self.nodes, closed))
        self.nodes.clear()
        self.pending = None

    def paint(self, p: QPainter) -> None:
        nodes = list(self.nodes)
        if self.pending is not None:
            nodes.append(self.pending)
        elif self.cur is not None and nodes:
            nodes.append((self.cur, None))
        if len(nodes) >= 2:
            self.preview(p, [self.contour(nodes, False)])
        p.setPen(QPen(QColor("#1f78b4"), 1))
        p.setBrush(QBrush(QColor("white")))
        for pt, h in self.nodes:
            q = self.s(pt)
            p.drawRect(QRectF(q.x() - 3, q.y() - 3, 6, 6))


class TwoPointTool(DrawTool):
    """Press-drag-release or click-click shapes defined by two points."""

    def __init__(self, canvas):
        super().__init__(canvas)
        self.a: Pt | None = None
        self.b: Pt | None = None
        self.press_pos = None
        self.mods = Qt.NoModifier

    def cancel(self) -> None:
        self.a = self.b = None

    def make(self, a: Pt, b: Pt, mods) -> Contour | None:
        raise NotImplementedError

    def press(self, ev, w: Pt) -> None:
        if ev.button() != Qt.LeftButton:
            return
        p = self.canvas.snap(w)
        if self.a is None:
            self.a = p
            self.press_pos = ev.position()
        else:
            self._finish(p, ev.modifiers())

    def move(self, ev, w: Pt) -> None:
        self.mods = ev.modifiers()
        p = self.canvas.snap(w)               # (also before the first click: the marker shows where it would land)
        if self.a is not None:
            self.b = p
            c = self.make(self.a, self.b, self.mods)
            if c is not None:
                bb = c.bbox()
                u = self.ctrl.units
                self.say(f"{self.shape_name}: {u.fmt(bb.width)} x {u.fmt(bb.height)}")

    def release(self, ev, w: Pt) -> None:
        if self.a is not None and self.press_pos is not None and \
                (ev.position() - self.press_pos).manhattanLength() > 4:
            self._finish(self.canvas.snap(w), ev.modifiers())
        self.press_pos = None

    def _finish(self, b: Pt, mods) -> None:
        c = self.make(self.a, b, mods) if dist(self.a, b) > 1e-9 else None
        self.a = self.b = None
        if c is not None:
            self.commit(c)
        self.say(self.prompt)

    def paint(self, p: QPainter) -> None:
        if self.a is not None and self.b is not None:
            c = self.make(self.a, self.b, self.mods)
            if c is not None:
                self.preview(p, [c])


class LineTool(TwoPointTool):
    name = "line"
    shape_name = "Line"
    prompt = "Line: click or drag from the start point to the end point (Shift = 15°)."

    def make(self, a, b, mods):
        if mods & Qt.ShiftModifier:
            ang = round(math.atan2(b[1] - a[1], b[0] - a[0]) / (math.pi / 12)) * (math.pi / 12)
            r = dist(a, b)
            b = (a[0] + r * math.cos(ang), a[1] + r * math.sin(ang))
        return shapes.line(a, b)


class RectTool(TwoPointTool):
    name = "rectangle"
    shape_name = "Rectangle"
    prompt = "Rectangle: drag between two corners (Ctrl: from the centre, Shift: square)."
    corner_radius = 0.0

    def make(self, a, b, mods):
        dx, dy = b[0] - a[0], b[1] - a[1]
        if mods & Qt.ShiftModifier:
            m = max(abs(dx), abs(dy))
            dx, dy = math.copysign(m, dx or 1), math.copysign(m, dy or 1)
        if mods & Qt.ControlModifier:
            x0, y0, w, h = a[0] - abs(dx), a[1] - abs(dy), 2 * abs(dx), 2 * abs(dy)
        else:
            x0, y0, w, h = min(a[0], a[0] + dx), min(a[1], a[1] + dy), abs(dx), abs(dy)
        if w < 1e-9 or h < 1e-9:
            return None
        return shapes.rectangle(x0, y0, w, h, self.corner_radius)


class CircleTool(TwoPointTool):
    name = "circle"
    shape_name = "Circle"
    prompt = "Circle: drag from the centre to the radius (Shift: drag a diameter)."

    def make(self, a, b, mods):
        if mods & Qt.ShiftModifier:
            return shapes.circle(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2), dist(a, b) / 2)
        r = dist(a, b)
        return shapes.circle(a, r) if r > 1e-9 else None


class EllipseTool(TwoPointTool):
    name = "ellipse"
    shape_name = "Ellipse"
    prompt = "Ellipse: drag from the centre to a corner of its bounding box (Shift: circle)."

    def make(self, a, b, mods):
        rx, ry = abs(b[0] - a[0]), abs(b[1] - a[1])
        if mods & Qt.ShiftModifier:
            rx = ry = max(rx, ry)
        if rx < 1e-9 or ry < 1e-9:
            return None
        return shapes.ellipse(a, rx, ry)


class PolygonTool(TwoPointTool):
    name = "polygon"
    shape_name = "Polygon"
    sides = 6

    @property
    def prompt(self):
        return f"Polygon ({self.sides} sides, +/- to change): drag from the centre to a corner."

    def make(self, a, b, mods):
        r = dist(a, b)
        if r < 1e-9:
            return None
        rot = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) - 90
        return shapes.polygon(a, r, self.sides, rot)

    def key(self, ev) -> bool:
        if ev.key() in (Qt.Key_Plus, Qt.Key_Equal):
            self.sides = min(100, self.sides + 1)
        elif ev.key() == Qt.Key_Minus:
            self.sides = max(3, self.sides - 1)
        else:
            return False
        self.say(self.prompt)
        return True


class StarTool(PolygonTool):
    name = "star"
    shape_name = "Star"
    sides = 5
    ratio = 0.45

    @property
    def prompt(self):
        return f"Star ({self.sides} points, +/- to change): drag from the centre to a point."

    def make(self, a, b, mods):
        r = dist(a, b)
        if r < 1e-9:
            return None
        rot = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) - 90
        return shapes.star(a, r, r * self.ratio, self.sides, rot)


class ArcTool(DrawTool):
    name = "arc"
    shape_name = "Arc"
    prompt = "Arc: click the start point, the end point, then a point on the arc."

    def __init__(self, canvas):
        super().__init__(canvas)
        self.pts: list[Pt] = []
        self.cur: Pt | None = None

    def cancel(self) -> None:
        self.pts = []

    def press(self, ev, w):
        if ev.button() != Qt.LeftButton:
            return
        p = self.canvas.snap(w)
        if any(dist(p, q) < 1e-9 for q in self.pts):       # (the same place again, a double click: no arc goes through it)
            return
        self.pts.append(p)
        if len(self.pts) == 3:
            a, b, m = self.pts
            self.pts = []
            seg = Arc.through(a, m, b)
            if isinstance(seg, Arc) and abs(seg.sweep) > math.pi:
                s1, s2 = seg.split(0.5)
                self.commit(Contour([s1, s2], False))
            else:
                self.commit(Contour([seg], False))

    def move(self, ev, w):
        self.cur = self.canvas.snap(w)

    def paint(self, p):
        if len(self.pts) == 1 and self.cur:
            self.preview(p, [shapes.line(self.pts[0], self.cur)])
        elif len(self.pts) == 2 and self.cur and dist(self.cur, self.pts[0]) > 1e-9:
            self.preview(p, [Contour([Arc.through(self.pts[0], self.cur, self.pts[1])], False)])


class TextTool(DrawTool):
    name = "text"
    shape_name = "Text"
    prompt = "Text: click where the text baseline should start."

    def move(self, ev, w):
        self.canvas.snap(w)

    def press(self, ev, w):
        if ev.button() != Qt.LeftButton:
            return
        from .dialogs import TextDialog
        p = self.canvas.snap(w)
        dlg = TextDialog(self.ctrl, self.canvas)
        if dlg.exec():
            cs = dlg.contours()
            T = Transform.translate(*p)
            self.commit([c.transformed(T) for c in cs], dlg.text()[:24] or "Text")


class MeasureTool(CanvasTool):
    name = "measure"
    prompt = "Measure: drag between two points."

    def __init__(self, canvas):
        super().__init__(canvas)
        self.a = self.b = None
        self.dragging = False

    def press(self, ev, w):
        if ev.button() == Qt.LeftButton:
            self.a = self.b = self.canvas.snap(w)
            self.dragging = True

    def move(self, ev, w):
        p = self.canvas.snap(w)               # (the marker shows where the first point would be)
        if self.dragging:
            self.b = p
            u = self.ctrl.units
            dx, dy = self.b[0] - self.a[0], self.b[1] - self.a[1]
            self.say(f"Distance {u.fmt(math.hypot(dx, dy))}   dX {u.fmt(dx)}   dY {u.fmt(dy)}   "
                     f"angle {math.degrees(math.atan2(dy, dx)):.2f}°")

    def release(self, ev, w):
        self.dragging = False

    def paint(self, p):
        if self.a and self.b:
            qa, qb = self.s(self.a), self.s(self.b)
            p.setPen(QPen(QColor("#6a3d9a"), 1.5))
            p.drawLine(qa, qb)
            u = self.ctrl.units
            p.drawText(qb + QPointF(8, -8), u.fmt(dist(self.a, self.b)))


class TrimTool(CanvasTool):
    name = "trim"
    prompt = "Trim: click the part of a vector to remove; it is cut where it crosses other vectors."
    cursor = Qt.CrossCursor

    def move(self, ev, w):
        o = self.canvas.hit(w)
        self.canvas.hover_id = o.id if o else None

    def press(self, ev, w):
        from ..core.intersect import trim
        if ev.button() != Qt.LeftButton:
            return
        obj = self.canvas.hit(w)
        if obj is None:
            return
        ci = min(range(len(obj.contours)), key=lambda k: obj.contours[k].nearest(w)[3])
        target = obj.contours[ci]
        cutters = [c for o in self.canvas.visible_objects() for c in o.contours if c is not target]
        pieces = trim(target, w, cutters)
        if pieces is None:
            self.say("Nothing to trim here: the vector does not cross other vectors around this point.")
            return
        with self.ctrl.edit("Trim"):
            obj.replace_contour(ci, pieces)
            if not obj.contours:
                self.ctrl.project.remove_vectors([obj.id])
        self.say(self.prompt)


class TabTool(CanvasTool):
    """Add / remove manual tab positions of one profile toolpath."""

    name = "tabs"
    prompt = "Edit tabs: click on a vector to add a tab, click a tab to remove it. Esc when done."
    cursor = Qt.CrossCursor

    def __init__(self, canvas, tdef_id: str):
        super().__init__(canvas)
        self.tdef_id = tdef_id

    def tdef(self):
        return self.ctrl.project.toolpath(self.tdef_id)

    def activate(self) -> None:
        t = self.tdef()
        if t is not None and t.params.get("tab_mode") != "manual":
            self._store(self._seed(t))

    def _seed(self, t) -> list[list[float]]:
        """Start from the automatic positions so switching to manual changes nothing."""
        p = t.params
        pts = []
        if not p.get("tabs"):
            return pts
        for o in self.ctrl.project.vectors_for(t, self.ctrl.sheet):
            for c in o.contours:
                if not c.closed:
                    continue
                L = c.length()
                if L < max(p.get("tab_min_length", 40.0), 2 * p.get("tab_length", 8.0)):
                    continue
                n = max(1, round(L / max(1.0, p.get("tab_spacing", 300.0)))) if p.get("tab_mode") == "spacing" \
                    else max(1, int(p.get("tab_count", 4)))
                pts += [list(c.point_at_length((k + 0.5) * L / n)) for k in range(n)]
        return pts

    def _store(self, pts: list) -> None:
        import copy
        t = self.tdef()
        if t is None:
            return
        new = copy.deepcopy(t)
        new.params.update({"tab_points": pts, "tabs": True, "tab_mode": "manual"})
        self.ctrl.replace_toolpath(new)

    def press(self, ev, w):
        t = self.tdef()
        if ev.button() != Qt.LeftButton or t is None:
            return
        pts = [list(p) for p in t.params.get("tab_points") or []]
        pos = ev.position()
        for k, p in enumerate(pts):
            q = self.s(tuple(p))
            if math.hypot(q.x() - pos.x(), q.y() - pos.y()) <= 8:
                del pts[k]
                self._store(pts)
                return
        best, bd = None, self.canvas.px(15)
        for o in self.ctrl.project.vectors_for(t, self.ctrl.sheet):
            for c in o.contours:
                _, _, q, d = c.nearest(w)
                if d < bd:
                    best, bd = q, d
        if best is not None:
            pts.append(list(best))
            self._store(pts)

    def paint(self, p):
        t = self.tdef()
        if t is None:
            return
        p.setPen(QPen(QColor("#7f2704"), 1))
        p.setBrush(QBrush(QColor("#fd8d3c")))
        for pt in t.params.get("tab_points") or []:
            q = self.s(tuple(pt))
            p.drawRect(QRectF(q.x() - 5, q.y() - 5, 10, 10))


class StartPointTool(CanvasTool):
    """Where the cuts of the vectors start (and close). Press on a vector and the start goes to that place of it: a
    corner, a middle, the extreme point of an arc when the pointer is near one (a ring and its name show it before
    the click), else where the line is nearest. Keep the button down and the start slides along the vector, to
    let go where it should stay. A click inside a closed vector picks its line nearest to the click. A start set this
    way is kept as it is by smart start points. Right click a start point to give it back to smart start points;
    ``]`` and ``[`` (or the arrows) step it to the next and the previous corner. Alt: no clinging to corners. With
    ``only`` (a cut key) the tool is about that one contour and is done after one change."""

    name = "start"
    prompt = ("Start point: click on a vector, or inside it, to start its cut there; drag to slide it along the vector "
              "(corners and middles cling, Alt: free). ] and [ step to the next / previous corner, right click "
              "releases it to smart start points, Esc when done.")
    cursor = Qt.CrossCursor
    overlay_only = True         # (all it draws lies over the drawing: a changed start redraws the drawing by itself)
    GRAB_PX = 9.0
    KIND_NAMES = {"node": "Corner", "quadrant": "Quadrant", "mid": "Middle", "edge": "On the vector",
                  "start": "Start point"}

    def __init__(self, canvas, only: str | None = None):
        super().__init__(canvas)
        self.only = only
        self.drag: tuple[VectorObject, int] | None = None
        self.live: Pt | None = None
        self.live_kind = ""
        self.hover: tuple | None = None          # (vector, contour index, where the start would go, kind, is the marker)
        self.last: tuple[str, int] | None = None     # the contour that was changed last (the keys step that one)
        self.pos: QPointF | None = None
        self._cache: dict = {}
        if only is not None:
            self.prompt = ("Start point of this cut: click on the vector where it should start, or drag the marker "
                           "along it (corners and middles cling, Alt: free). Esc cancels.")

    # -- what there is to pick ------------------------------------------------------------------------
    def _contours(self):
        """``(vector, contour index, contour)`` of the closed contours this tool is about."""
        for o in self.canvas.visible_objects():
            for ci, c in enumerate(o.contours):
                if c.closed and c.segs and (self.only is None or self.only == f"{o.id}:{ci}"):
                    yield o, ci, c

    def _features(self, c) -> list:
        hit = self._cache.get(id(c))
        if hit is None or hit[0] is not c:
            if len(self._cache) > 400:
                self._cache.clear()
            hit = self._cache[id(c)] = (c, vectorops.start_features(c))
        return hit[1]

    def _polygon(self, c) -> list:
        hit = self._cache.get(("poly", id(c)))
        if hit is None or hit[0] is not c:
            if len(self._cache) > 400:
                self._cache.clear()
            hit = self._cache[("poly", id(c))] = (c, c.flatten(0.1), abs(c.area()))
        return hit

    def _clings(self) -> bool:
        return bool(self.ctrl.settings.snap_objects) and not snapping.modifier_free()

    def _reach(self) -> float:
        return self.canvas.px(max(6.0, self.ctrl.settings.snap_radius))

    def _on(self, o, ci: int, w: Pt) -> tuple[Pt, str]:
        """Where the start of ``o``'s contour ``ci`` would go for the pointer at ``w``."""
        c = o.contours[ci]
        if self._clings():
            return vectorops.snap_on_contour(c, w, self._reach(), self._features(c))
        return c.nearest(w)[2], "edge"

    def _marker_at(self, pos: QPointF):
        for o, ci, c in self._contours():
            q = self.s(c.start)
            if math.hypot(q.x() - pos.x(), q.y() - pos.y()) <= self.GRAB_PX:
                return o, ci
        return None

    def _nearest(self, w: Pt):
        best, bd = None, max(self.canvas.px(12), self._reach())
        for o, ci, c in self._contours():
            if not o.bbox().inflated(bd).contains(w):
                continue
            d = c.nearest(w)[3]
            if d < bd:
                best, bd = (o, ci), d
        return best

    def _around(self, w: Pt):
        """The smallest closed contour that has ``w`` inside."""
        from ..core.geom import point_in_polygon
        best = None
        for o, ci, c in self._contours():
            if c.bbox().contains(w):
                _, poly, a = self._polygon(c)
                if (best is None or a < best[0]) and point_in_polygon(w, poly):
                    best = (a, o, ci)
        return None if best is None else best[1:]

    def _target(self, pos: QPointF, w: Pt):
        """``(vector, contour index, point, kind, marker)`` for a pointer: the start point under it (to grab), else the
        place of the nearest line, else that of the closed vector it is inside of."""
        m = self._marker_at(pos)
        if m is not None:
            return m[0], m[1], m[0].contours[m[1]].start, "start", True
        hit = self._nearest(w) or self._around(w)
        if hit is None:
            return None
        q, kind = self._on(hit[0], hit[1], w)
        return hit[0], hit[1], q, kind, False

    # -- doing it -------------------------------------------------------------------------------------
    def _set(self, o, ci: int, q: Pt) -> None:
        self.last = (o.id, ci)
        self.ctrl.edit_start(o.id, ci, q)
        if self.only is not None:
            self.canvas.cancel_tool()

    def _where(self, q: Pt) -> str:
        u = self.ctrl.units
        return f"{u.fmt(q[0])}, {u.fmt(q[1])}"

    def _look(self, pos: QPointF | None, w: Pt | None) -> None:
        """What the pointer is on: the ring where a click would put the start, the way the cursor and the prompt say."""
        self.hover = self._target(pos, w) if pos is not None and w is not None else None
        h = self.hover
        self.canvas.hover_id = h[0].id if h else None
        if h is None:
            self.canvas.setCursor(self.cursor)
            self.say(self.prompt)
        elif h[4]:
            self.canvas.setCursor(Qt.OpenHandCursor)
            if h[1] in h[0].locked_starts:
                self.say("Start point set by hand: drag it along the vector, ] and [ step it to the next / previous "
                         "corner, right click gives it back to smart start points")
            else:
                self.say("Start point: click to keep it where it is, or drag it along the vector, ] and [ step it "
                         "to the next / previous corner")
        else:
            self.canvas.setCursor(self.cursor)
            self.say(f"Click to start the cut at {self._where(h[2])} ({self.KIND_NAMES.get(h[3], '').lower()}); "
                     "drag to slide it along the vector, Alt: no clinging")
        self.canvas.update_overlay()

    def move(self, ev, w):
        self.pos = ev.position()
        if self.drag is not None:
            o, ci = self.drag
            self.live, self.live_kind = self._on(o, ci, w)
            self.say(f"Start point at {self._where(self.live)} ({self.KIND_NAMES.get(self.live_kind, '').lower()}): "
                     "let go to start the cut here, Esc cancels")
            self.canvas.update_overlay()
            return
        self._look(self.pos, w)

    def press(self, ev, w):
        if ev.button() == Qt.LeftButton:
            t = self._target(ev.position(), w)
            if t is None:
                return
            self.drag = (t[0], t[1])
            self.live, self.live_kind = t[2], t[3]
            self.hover = None
            self.canvas.setCursor(Qt.ClosedHandCursor)
            self.canvas.update_overlay()
            return
        if ev.button() == Qt.RightButton:
            m = self._marker_at(ev.position())
            hit = (m[0], m[1]) if m is not None else self._nearest(w) or (None, None)
            o, ci = hit
            if o is not None and ci in o.locked_starts:
                self.ctrl.unlock_start(f"{o.id}:{ci}")

    def release(self, ev, w):
        if self.drag is not None and ev.button() == Qt.LeftButton:
            o, ci = self.drag
            q, self.drag, self.live = self.live, None, None
            self.canvas.setCursor(self.cursor)
            self.say(self.prompt)
            if q is not None and (dist(q, o.contours[ci].start) > 1e-6 or ci not in o.locked_starts):
                self._set(o, ci, q)
            if self.canvas.tool is self:
                self._look(self.pos, w)

    def cancel(self) -> None:
        self.drag = None
        self.live = None
        self.hover = None

    def leave(self) -> None:
        self.hover = None

    def key(self, ev) -> bool:
        k = ev.key()
        if k == Qt.Key_Escape and self.drag is not None:
            self.cancel()
            self.canvas.setCursor(self.cursor)
            self.say(self.prompt)
            return True
        step = {Qt.Key_Right: 1, Qt.Key_BracketRight: 1, Qt.Key_Left: -1, Qt.Key_BracketLeft: -1}.get(k)
        if step is not None and self.drag is None:
            return self.step(step)
        return False

    def step_keys(self) -> list[str]:
        """The contour the keys are about: the one under the pointer, else the one changed last."""
        if self.hover is not None:
            return [f"{self.hover[0].id}:{self.hover[1]}"]
        if self.last is not None and self.ctrl.contour_of(f"{self.last[0]}:{self.last[1]}") is not None:
            return [f"{self.last[0]}:{self.last[1]}"]
        return []

    def step(self, direction: int) -> bool:
        """Start the contour under the pointer (or the one changed last) at its next / previous corner."""
        keys = self.step_keys()
        if not keys:
            return False
        got = self.ctrl.contour_of(keys[0])
        if got is None or not self.ctrl.step_starts(keys, direction):
            self.say("This vector has no other corner to start at")
            return False
        self.last = (got[0].id, got[1])
        if self.only is not None:
            self.canvas.cancel_tool()
            return True
        if self.pos is not None:
            self._look(self.pos, self.canvas.mouse_world)
        else:
            self.canvas.update_overlay()
        return True

    # -- the drawing --------------------------------------------------------------------------------------
    def _label(self, p, q: QPointF, text: str) -> None:
        font = p.font()
        font.setPixelSize(10)
        p.setFont(font)
        w = 6.2 * len(text) + 8
        box = QRectF(q.x() + 10, q.y() + 8, w, 14)
        col = QColor("#d6249f")
        p.setPen(QPen(col, 1))
        bg = QColor(theme.get().panel)
        bg.setAlpha(225)
        p.setBrush(bg)
        p.drawRoundedRect(box, 3, 3)
        p.setPen(QColor(theme.get().text))
        p.drawText(box, Qt.AlignCenter, text)

    def _paint_features(self, p, c) -> None:
        """The places of a contour a start can cling to: small marks, so that one sees them before it clings."""
        feats = self._features(c)
        if len(feats) > 400:
            return
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor("#4a90d9"), 1))
        for pt, kind, _ in feats:
            q = self.s(pt)
            if kind == "node":
                p.drawRect(QRectF(q.x() - 2.5, q.y() - 2.5, 5, 5))
            elif kind == "quadrant":
                p.drawPolygon([q + QPointF(0, -3.5), q + QPointF(3.5, 0), q + QPointF(0, 3.5), q + QPointF(-3.5, 0)])
            else:
                p.drawEllipse(q, 2, 2)

    def paint(self, p):
        for o, ci, c in self._contours():
            dragging = self.drag is not None and self.drag[0] is o and self.drag[1] == ci
            q = self.s(c.start)
            locked = ci in o.locked_starts
            p.setPen(QPen(QColor("#4a1486" if locked else "#08519c"), 1.2))
            p.setBrush(QBrush(QColor("#9e9ac8" if locked else "#6baed6")))
            if dragging:
                p.setBrush(Qt.NoBrush)
            if locked:
                p.drawRect(QRectF(q.x() - 4, q.y() - 4, 8, 8))
            else:
                p.drawEllipse(q, 3.5, 3.5)
        shown = self.drag if self.drag is not None else (self.hover[:2] if self.hover is not None else None)
        if shown is not None and self._clings():
            self._paint_features(p, shown[0].contours[shown[1]])
        if self.drag is not None and self.live is not None:
            q = self.s(self.live)
            p.setPen(QPen(QColor("#d6249f"), 1.5))
            p.setBrush(QBrush(QColor("#f1b6da")))
            p.drawEllipse(q, 5.5, 5.5)
            self._label(p, q, self.KIND_NAMES.get(self.live_kind, ""))
        elif self.hover is not None and not self.hover[4]:
            q = self.s(self.hover[2])
            p.setPen(QPen(QColor("#d6249f"), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(q, 6.5, 6.5)
            self._label(p, q, self.KIND_NAMES.get(self.hover[3], ""))


def confirm_outline_first(parent, num: dict[str, int], bad: list[tuple[str, str]]) -> bool:
    """An order made by hand cuts outlines before what lies inside them: say so. ``True``: apply it all the same (the
    calculation then cuts every inside first, the numbers of those cuts change); ``False``: go back and change it."""
    lines = [tr("#{0} (outline) before #{1} inside it").format(num.get(o, "?"), num.get(i, "?")) for o, i in bad[:8]]
    if len(bad) > 8:
        lines.append(tr("... and {0} more").format(len(bad) - 8))
    box = QMessageBox(QMessageBox.Warning, tr("Cut order"),
                      tr("This order cuts an outline before what lies inside it: the part comes loose before its holes "
                         "and inner pieces are cut, and they are cut in a loose part.") + "\n\n" + "\n".join(lines),
                      QMessageBox.NoButton, parent)
    back = box.addButton(tr("Go back and change it"), QMessageBox.RejectRole)
    go = box.addButton(tr("Apply: the insides are cut first"), QMessageBox.AcceptRole)
    box.setDefaultButton(back)
    box.exec()
    return box.clickedButton() is go


class OrderTool(CanvasTool):
    """Number the cuts by clicking them, or by drawing a line over them with the button held (the cuts take their numbers in
    the order the line crosses them), with the order they will have shown on every cut as it is made.

    ``mode``: ``"from"``: the clicked cuts take the places ``index``, ``index + 1``, ... (``index`` 0 based);
    ``"end"``: numbering from the end: the first clicked cut is cut last (``index`` places before the last), the next one
    before it, ...; ``"swap"``: every two cuts clicked exchange their places. Ctrl + click on a cut: numbering goes on
    after it (from the end: before it). A cut clicked again is taken back. Figures typed say where the numbering goes on."""

    name = "order"
    cursor = Qt.PointingHandCursor
    own_numbers = True
    overlay_only = True         # (a click changes only the numbers this tool draws over the drawing)
    MODES = ("from", "end", "swap")
    DRAG_PX = 6                 # a press that moves further than this draws a line
    TYPED_S = 1.5               # figures typed quicker than this one after the other are one number

    def __init__(self, canvas, tdef_id: str, index: int = 0, mode: str = "from", on_index=None):
        super().__init__(canvas)
        self.tdef_id = tdef_id
        self.index = max(0, index)
        self.mode = mode if mode in self.MODES else "from"
        self.picked: list[str] = []
        # every click: (the cut clicked, the cuts it put in, in the order they went into ``picked``): with "insides
        # first" a click on an outline puts in what lies inside it too, and Backspace or a second click takes it all back
        self.clicks: list[tuple[str, list[str]]] = []
        self.anchor: str | None = None        # Ctrl + click: the cut the numbering goes on after (from the end: before)
        # the cuts in the order of the cut order panel (its numbers), the contours that are not cut after them
        self.base, self.counted = self.ctrl.numbered_keys(tdef_id)
        self.prompt = self._prompt()
        # what does not change while the cuts are clicked, found once (with thousands of cuts, finding it on every
        # click and every frame made clicking and panning stutter)
        self._geo: dict[str, tuple] | None = None
        self._parents: dict[str, str] | None = None
        self._kids: dict[str, list[str]] | None = None
        self._memo: tuple | None = None
        self.on_index = on_index              # told when the start number is typed (the panel shows it)
        self.kept = False                     # something numbered before is in ``base`` already (Ctrl + click, a new start number)
        self.strokes: list[set[str]] = []     # the cuts every line put in: Backspace takes a line back as a whole
        self.stroke: list[Pt] | None = None   # the line being drawn
        self._down: tuple | None = None       # where the button went down: (screen, world, Ctrl)
        self._typed = ("", 0.0)
        self._lines: dict[str, np.ndarray] = {}
        self._boxes: tuple | None = None

    def activate(self) -> None:
        super().activate()
        self._draft()

    def deactivate(self) -> None:
        super().deactivate()
        self.ctrl.order_draft.emit(None)          # (the panel shows the order as it is again)

    def _draft(self) -> None:
        """The cut order panel shows the order as it is being clicked."""
        order, _num, bad = self._state()
        self.ctrl.order_draft.emit((self.tdef_id, order, list(self.picked), bad))

    @property
    def inside_first(self) -> bool:
        """A click on an outline numbers what lies inside it first (inside 1, outline 2, the next part 3 and 4, ...)."""
        return self.mode != "swap" and bool(getattr(self.ctrl.settings, "order_inside_first", True))

    def toggle_inside_first(self) -> None:
        self.ctrl.settings.order_inside_first = not getattr(self.ctrl.settings, "order_inside_first", True)
        try:
            self.ctrl.settings.save()
        except OSError:
            pass
        self.ctrl.order_inside_first_changed.emit(self.ctrl.settings.order_inside_first)
        self._status()
        self.canvas.update_overlay()

    def with_insides(self, k: str) -> list[str]:
        """``k`` and what lies inside it that is not numbered yet, in the order they are to be cut: the innermost first,
        each piece after its own holes (a letter in a hole: the letter's holes, the letter, the hole, ..., the outline)."""
        if not self.inside_first:
            return [k]
        if self._parents is None:
            self._parents = self.ctrl.containment_parents(self.tdef_id)
        kids = self._kids
        if kids is None:
            at = {key: i for i, key in enumerate(self.base)}
            kids = {}
            for inner, outer in self._parents.items():
                if inner in at:
                    kids.setdefault(outer, []).append(inner)
            for v in kids.values():
                v.sort(key=lambda key: at[key])          # (the insides keep the order they have among themselves)
            self._kids = kids
        taken = set(self.picked)
        out: list[str] = []
        stack: list[tuple[str, bool]] = [(k, False)]      # (no recursion: nesting of any depth)
        seen: set[str] = set()
        while stack:
            key, done = stack.pop()
            if done:
                out.append(key)
                continue
            if key in seen:
                continue
            seen.add(key)
            stack.append((key, True))
            for ch in reversed(kids.get(key, [])):
                if ch not in taken and ch not in seen:
                    stack.append((ch, False))
        return out

    def _take_back(self, k: str) -> None:
        """A numbered cut clicked again: the click that put it in is taken back (with the insides it put in); an inside
        put in with its outline is taken back on its own."""
        for i, (clicked, keys) in enumerate(self.clicks):
            if clicked == k:
                gone = set(keys)
                self.picked = [x for x in self.picked if x not in gone]
                del self.clicks[i]
                for st in self.strokes:
                    st.discard(k)
                return
        self.picked.remove(k)
        for _clicked, keys in self.clicks:
            if k in keys:
                keys.remove(k)

    def _state(self) -> tuple[list[str], dict[str, int], list[tuple[str, str]]]:
        """``(order, numbers, outlines before their insides)`` of what has been clicked, worked out once per click."""
        key = (tuple(self.picked), self.anchor, self.mode, self.index, len(self.base), id(self.base))
        if self._memo is None or self._memo[0] != key:
            order = self.result()
            if self._parents is None:
                self._parents = self.ctrl.containment_parents(self.tdef_id)
            self._memo = (key, order, self.numbered(order),
                          self.ctrl.outline_first(self.tdef_id, order, self._parents))
        return self._memo[1], self._memo[2], self._memo[3]

    def numbered(self, order: list[str]) -> dict[str, int]:
        """The number every cut of ``order`` will have: the panel's numbers (contours that are not cut have none)."""
        cut = set(self.base[:self.counted])
        out: dict[str, int] = {}
        for k in order:
            if k in cut:
                out[k] = len(out) + 1
        return out

    def bad_pairs(self) -> list[tuple[str, str]]:
        """``(outline, inner)``: outlines that the order being made cuts before what lies inside them."""
        return self._state()[2]

    def _prompt(self) -> str:
        n = self.counted
        if self.mode == "swap":
            head = "Swap places: click two cuts, they exchange their numbers (as many pairs as you like)."
        elif self.mode == "end":
            head = f"Numbering from the end: the first cut you click becomes #{max(1, n - self.index)}, the next one the one before."
        else:
            head = f"Numbering from #{self.index + 1}: click the cuts in the order they should be cut."
        if self.mode != "swap":
            head = tr(head) + tr(" Or hold the button and draw a line over them: they are numbered in the order it crosses them."
                     " Type a number to start from it.")
        if self.mode != "swap":
            head += tr(" Insides first: ON (a click on an outline numbers its insides first)." if self.inside_first
                       else " Insides first: OFF.") + tr(" I switches it.")
        return (tr(head) + " Ctrl+click: go on after that cut. Click a cut again to take it back. "
                "Enter (or double click) applies, Backspace takes the last one back, Esc cancels.")

    def result(self) -> list[str]:
        """The order of this sheet's cuts as it will be when applied."""
        from ..cam import sequence as seq
        if self.mode == "swap":
            pairs = [(self.picked[i], self.picked[i + 1]) for i in range(0, len(self.picked) - 1, 2)]
            return seq.swapped(self.base, pairs)
        index = self.index
        if self.anchor is not None and self.anchor not in self.picked:
            taken = set(self.picked)
            rest = [k for k in self.base if k not in taken]
            if self.anchor in rest:
                i = rest.index(self.anchor)
                index = i + 1 if self.mode == "from" else len(rest) - i
        if self.mode == "end":
            return seq.manual_from_end(self.base, index, self.picked)
        return seq.manual_from(self.base, index, self.picked)

    def _keys(self) -> dict[str, tuple]:
        """``{key: (vector, contour, bbox)}`` of the contours of the toolpath on this sheet."""
        if self._geo is None:
            t = self.ctrl.project.toolpath(self.tdef_id)
            if t is None:
                return {}
            self._geo = {f"{o.id}:{i}": (o, c, c.bbox()) for o in self.ctrl.project.vectors_for(t, self.ctrl.sheet)
                         for i, c in enumerate(o.contours) if c.segs}
        return self._geo

    def _at(self, w: Pt) -> str | None:
        """The vector contour at ``w``: the nearest line, else the smallest closed one around it."""
        from ..core.geom import point_in_polygon
        keys = self._keys()
        best, bd = None, self.canvas.px(12)
        x, y = w
        near = [(k, c, b) for k, (o, c, b) in keys.items()
                if b.xmin - bd <= x <= b.xmax + bd and b.ymin - bd <= y <= b.ymax + bd]
        for k, c, b in near:
            d = c.nearest(w)[3]
            if d < bd:
                best, bd = k, d
        if best is not None:
            return best
        around = [(abs(c.area()), k) for k, c, b in near
                  if c.closed and b.contains(w) and point_in_polygon(w, c.flatten(0.1))]
        return min(around)[1] if around else None

    def _status(self) -> None:
        self._draft()
        order, num, bad = self._state()
        warn = ""
        if bad:
            o, i = bad[0]
            warn = tr("  ⚠ The outline #{0} is cut before #{1} that lies inside it: cut the inside first").format(
                num.get(o, "?"), num.get(i, "?")) + (tr(" ({0} such)").format(len(bad)) if len(bad) > 1 else "")
        if self.mode == "swap":
            pairs = len(self.picked) // 2
            wait = tr(" - click the cut it changes places with") if len(self.picked) % 2 else ""
            self.say(tr("{0} pair(s) swapped{1}. Enter applies.").format(pairs, wait) + warn)
        else:
            last = num.get(self.picked[-1]) if self.picked else None
            nxt = "" if last is None else tr(": the last one is #{0}").format(last)
            what = tr("numbered from the end") if self.mode == "end" else tr("picked")
            inside = tr("  [Insides first: ON - I]") if self.inside_first else tr("  [Insides first: OFF - I]")
            self.say(tr("{0} {1}{2}. Enter applies.").format(len(self.picked), what, nxt) + inside + warn)

    # -- the start number ----------------------------------------------------------------------------
    def _fold(self) -> None:
        """What has been numbered so far stays as it is; numbering starts anew on top of it."""
        self.kept = self.kept or bool(self.picked)
        self.base, self.picked, self.clicks, self.strokes = self.result(), [], [], []
        self._kids = None

    def set_index(self, index: int, anew: bool = False) -> None:
        """Numbering goes on from place ``index`` (0 based); what is numbered already stays."""
        index = min(max(0, index), max(0, self.counted - 1))
        if index == self.index and self.anchor is None and not (anew and self.picked):
            return
        self._fold()
        self.index, self.anchor = index, None
        self.prompt = self._prompt()
        self._status()
        self.canvas.update_overlay()

    def set_mode(self, mode: str) -> None:
        if mode not in self.MODES or mode == self.mode:
            return
        self._fold()
        self.mode, self.anchor = mode, None
        self.prompt = self._prompt()
        self._status()
        self.canvas.update_overlay()

    def _type(self, figure: str) -> None:
        text, at = self._typed
        now = time.monotonic()
        text = (text if now - at < self.TYPED_S else "") + figure
        self._typed = (text, now)
        if int(text):
            self.set_index(int(text) - 1, anew=True)
            if self.on_index is not None:
                self.on_index(self.index)
            self.say(tr("Numbering goes on from the end, place {0}" if self.mode == "end" else "Numbering goes on from #{0}")
                     .format(self.index + 1))

    # -- a line drawn over the cuts --------------------------------------------------------------------
    def _snapshot(self) -> tuple:
        return (list(self.base), list(self.picked), [(c, list(ks)) for c, ks in self.clicks], self.anchor, self._kids,
                [set(st) for st in self.strokes], self.kept)

    def _go_back(self) -> None:
        self.base, self.picked, self.clicks, self.anchor, self._kids, self.strokes, self.kept = self._before

    def _crossed(self, a: Pt, b: Pt) -> list[str]:
        """The cuts whose line the piece ``a``-``b`` of the line drawn crosses, in the order it crosses them."""
        keys = self._keys()
        if self._boxes is None:
            names = list(keys)
            self._boxes = (names, np.array([[g[2].xmin, g[2].ymin, g[2].xmax, g[2].ymax] for g in keys.values()],
                                           dtype=float).reshape(-1, 4))
        names, bx = self._boxes
        near = np.nonzero((bx[:, 0] <= max(a[0], b[0])) & (bx[:, 2] >= min(a[0], b[0]))
                          & (bx[:, 1] <= max(a[1], b[1])) & (bx[:, 3] >= min(a[1], b[1])))[0]
        dx, dy = b[0] - a[0], b[1] - a[1]
        out = []
        for i in near:
            k = names[i]
            q = self._lines.get(k)
            if q is None:
                c = keys[k][1]
                pts = c.flatten(0.05)
                q = np.array(pts + pts[:1] if c.closed else pts, dtype=float).reshape(-1, 2)
                self._lines[k] = q
            if len(q) < 2:
                continue
            side = dx * (q[:, 1] - a[1]) - dy * (q[:, 0] - a[0])         # (which side of the line drawn every point is on)
            j = np.nonzero((side[:-1] >= 0) != (side[1:] >= 0))[0]
            if not len(j):
                continue
            t = side[j] / (side[j] - side[j + 1])
            x, y = q[j, 0] + t * (q[j + 1, 0] - q[j, 0]), q[j, 1] + t * (q[j + 1, 1] - q[j, 1])
            along = ((x - a[0]) * dx + (y - a[1]) * dy) / (dx * dx + dy * dy)
            along = along[(along >= 0) & (along <= 1)]
            if len(along):
                out.append((float(along.min()), k))
        return [k for _t, k in sorted(out)]

    def _touching(self, w: Pt) -> str | None:
        """The cut whose line is right at ``w`` (a line that starts or ends on a cut takes it too)."""
        k = self._at(w)
        return k if k is not None and self._keys()[k][1].nearest(w)[3] <= self.canvas.px(5) else None

    def _add(self, found: list[str]) -> bool:
        """Put in the cuts the line met that are not numbered yet, each with its insides when they go first."""
        new = False
        for k in found:
            if k in self.picked or k == self.anchor:
                continue
            if k not in self.base:
                self.base.append(k)
            keys = self.with_insides(k)
            keys = keys[::-1] if self.mode == "end" else keys
            self.picked.extend(keys)
            self.clicks.append((k, keys))
            self.strokes[-1].add(k)
            new = True
        return new

    def move(self, ev, w):
        if self._down is None or self.mode == "swap":
            super().move(ev, w)
            return
        if not ev.buttons() & Qt.LeftButton:             # (the button came up somewhere else)
            self._down = self.stroke = None
            return
        at, start, ctrl = self._down
        if self.stroke is None:
            if (ev.position() - at).manhattanLength() <= self.DRAG_PX:
                return
            if not (ctrl and self.anchor is not None):   # (what the press did as a click is taken back: it begins a line;
                self._go_back()                          #  Ctrl: the line goes on after the cut it begins on)
            self._press_at = self._last_press = None
            self.stroke = [start]
            self.strokes.append(set())
            first = self._touching(start)
            new = self._add([first] if first is not None else [])
        else:
            new = False
        a = self.stroke[-1]
        if a == w:
            return
        self.stroke.append(w)
        if self._add(self._crossed(a, w)) or new:
            self._status()

    def release(self, ev, w):
        if ev.button() != Qt.LeftButton:
            return
        self._down = None
        if self.stroke is None:
            return
        last = self._touching(w)
        if last is not None:
            self._add([last])
        n = len(self.strokes[-1])
        if not n:
            self.strokes.pop()
        self.stroke = None
        self._status()
        if not n:
            self.say(tr("The line crossed no cut that is not numbered yet"))
        self.canvas.update_overlay()

    def cancel(self) -> None:
        self._down = self.stroke = None

    def press(self, ev, w):
        if ev.button() != Qt.LeftButton:
            return
        k = self._at(w)
        # (what a double click may have to undo: Qt sends the second click of a double click as a press too; and a drag)
        self._before = self._snapshot()
        self._down = (ev.position(), w, bool(ev.modifiers() & Qt.ControlModifier))
        self.stroke = None
        if k is None:
            return
        self._prev_press, self._last_press = getattr(self, "_last_press", None), k
        self._press_at = (ev.position(), time.monotonic())
        if k not in self.base:
            self.base.append(k)
        if ev.modifiers() & Qt.ControlModifier and self.mode != "swap":
            self._fold()                                                   # (what has been clicked so far stays)
            self.anchor = k
            i = self.base.index(k)
            self.say(f"Numbering goes on {'after' if self.mode == 'from' else 'before'} #{i + 1}: click the next cuts.")
        elif self.mode != "swap" and k in self.picked:
            self._take_back(k)                       # (clicked again: taken back)
            self._status()
        else:
            keys = self.with_insides(k)
            # numbering from the end: the first cut clicked is cut last, so a part's cuts go in outline first
            self.picked.extend(keys[::-1] if self.mode == "end" else keys)
            self.clicks.append((k, keys[::-1] if self.mode == "end" else keys))
            self._status()
        self.canvas.update_overlay()

    def double_click(self, ev, w):
        """A double click on one cut applies the order; two quick clicks on two cuts are two clicks.

        Qt makes the second of two quick clicks a double click, wherever it is (the order was applied before it was
        finished). Mostly it sends that click as a press as well, just before: then the press has done the click."""
        if ev.button() != Qt.LeftButton:
            return
        k = self._at(w)
        at = getattr(self, "_press_at", None)
        pressed = at is not None and at[0] == ev.position() and time.monotonic() - at[1] < 0.1
        self._press_at = None
        if pressed:
            if k is None or k != getattr(self, "_prev_press", None):
                return                               # (a quick click on another cut: done by its press)
            # both clicks on one cut: the second press took it back; the double click keeps it and applies
            self._go_back()
            self.apply()
            return
        if k is not None and k != getattr(self, "_last_press", None):
            self.press(ev, w)
            self._press_at = None
            return
        self.apply()

    def key(self, ev) -> bool:
        if ev.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.apply()
            return True
        if ev.key() == Qt.Key_Backspace and self.picked:
            if self.clicks:
                k, keys = self.clicks.pop()              # (the last click, with the insides it put in)
                gone = set(keys)
                if self.strokes and k in self.strokes[-1]:       # (put in by a line: the whole line)
                    line = self.strokes.pop()
                    while self.clicks and self.clicks[-1][0] in line:
                        gone |= set(self.clicks.pop()[1])
                self.picked = [x for x in self.picked if x not in gone]
            else:
                self.picked.pop()
            self._status()
            self.canvas.update_overlay()
            return True
        if ev.key() == Qt.Key_I and self.mode != "swap" and not ev.modifiers() & (Qt.ControlModifier | Qt.AltModifier):
            self.toggle_inside_first()
            return True
        if self.mode != "swap" and ev.text() in tuple("0123456789") and not ev.modifiers() & (Qt.ControlModifier | Qt.AltModifier):
            self._type(ev.text())
            return True
        return False

    def apply(self) -> None:
        order = self.result()
        if (self.picked or self.kept) and order:
            bad = self.bad_pairs()
            if bad and not confirm_outline_first(self.canvas, self.numbered(order), bad):
                return                                   # (back to clicking: the red rings show what to change)
            self.ctrl.set_sheet_order(self.tdef_id, order)
            self.picked, self.kept = [], False
        self.canvas.cancel_tool()

    def _paint_stroke(self, p) -> None:
        pts = [self.s(q) for q in self.stroke]
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(Qt.NoBrush)
        for col, width in ((QColor(255, 255, 255, 170), 7), (QColor("#e6550d"), 3)):
            p.setPen(QPen(col, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPolyline(QPolygonF(pts))
        end = pts[-1]
        back = next((q for q in reversed(pts) if (q - end).manhattanLength() > 14), pts[0])     # (which way it goes at its end)
        d = end - back
        n = math.hypot(d.x(), d.y())
        if n > 1:
            ux, uy = d.x() / n, d.y() / n
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#e6550d"))
            p.drawPolygon(QPolygonF([end + QPointF(ux * 8, uy * 8), end + QPointF(-ux * 7 - uy * 7, -uy * 7 + ux * 7),
                                     end + QPointF(-ux * 7 + uy * 7, -uy * 7 - ux * 7)]))
        p.restore()

    def paint(self, p):
        if self.stroke is not None and len(self.stroke) > 1:
            self._paint_stroke(p)
        keys = self._keys()
        mine = set(self.picked)
        waiting = self.picked[-1] if self.mode == "swap" and len(self.picked) % 2 else None
        order, num, bad = self._state()
        wrong = {o for o, _ in bad}
        W, H = self.canvas.width() + 30, self.canvas.height() + 30
        for o, i in bad:                             # an outline cut before what is inside it: a red line to that cut
            if o in keys and i in keys:
                p.setPen(QPen(QColor("#cb181d"), 2, Qt.DashLine))
                p.drawLine(self.s(keys[o][1].start), self.s(keys[i][1].start))
        a = self.canvas.view_transform()
        T = (a.m11(), a.m21(), a.dx(), a.m12(), a.m22(), a.dy())   # (world to screen, without a call per cut)
        dpr = self.canvas.devicePixelRatioF()
        for k in order:                              # every cut with the number it will have; the clicked ones stand out
            g = keys.get(k)
            if g is None:
                continue
            x, y = g[1].start
            sx, sy = T[0] * x + T[1] * y + T[2], T[3] * x + T[4] * y + T[5]
            if not (-30 <= sx <= W and -30 <= sy <= H):
                continue                             # (out of view: thousands of numbers drawn for nothing)
            text = str(num[k]) if k in num else "–"
            look = "wait" if k == waiting else "mine" if k in mine else "rest"
            pm = _badge(text, look, k in wrong, dpr)
            w2, h2 = pm.width() / dpr / 2, pm.height() / dpr / 2
            p.drawPixmap(QPointF(sx - w2, sy - h2), pm)


_BADGES: dict = {}


def _badge(text: str, look: str, wrong: bool, dpr: float):
    """The picture of a number of the order tool, drawn once (thousands of round, smoothed badges drawn anew on each
    frame made clicking and panning stutter)."""
    key = (text, look, wrong, dpr)
    pm = _BADGES.get(key)
    if pm is not None:
        return pm
    from PySide6.QtGui import QFont, QPixmap
    if len(_BADGES) > 4000:
        _BADGES.clear()
    r = max(9.0, 4.0 + 3.5 * len(text))
    w, h = 2 * (r + 7), 2 * 16
    pm = QPixmap(max(1, round(w * dpr)), max(1, round(h * dpr)))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    q = QPainter(pm)
    q.setRenderHint(QPainter.Antialiasing)
    c = QPointF(w / 2, h / 2)
    if wrong:
        q.setPen(QPen(QColor("#cb181d"), 3))
        q.setBrush(Qt.NoBrush)
        q.drawEllipse(c, r + 5, 14)
    edge, width, fill = {"wait": ("#08519c", 2.0, QColor("#c6dbef")), "mine": ("#a50f15", 1.5, QColor("#fcbba1")),
                         "rest": ("#737373", 1.0, QColor(255, 255, 255, 210))}[look]
    q.setPen(QPen(QColor(edge), width))
    q.setBrush(QBrush(fill))
    q.drawEllipse(c, r, 9)
    font = QFont()
    font.setPixelSize(11)
    font.setBold(True)
    q.setFont(font)
    q.drawText(QRectF(c.x() - r, c.y() - 9, 2 * r, 18), Qt.AlignCenter, text)
    q.end()
    _BADGES[key] = pm
    return pm


TOOLS = {cls.name: cls for cls in (SelectTool, NodeTool, PolylineTool, LineTool, RectTool, CircleTool,
                                    EllipseTool, PolygonTool, StarTool, ArcTool, TextTool, MeasureTool, TrimTool,
                                    StartPointTool)}
