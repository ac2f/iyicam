"""Small pictures of vectors for lists: drawn when a row comes into view, kept after."""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QTransform
from PySide6.QtWidgets import QStyle, QStyledItemDelegate

from ..core.document import NONE
from . import looks, theme
from .qtgeom import contours_path

SIDE = 44           # of a picture in a list (pixels)
MOST = 4000         # segments: a part with more is drawn without its finest vectors (nobody sees them this small)


def preview(objs, project=None, side: int = SIDE, ratio: float = 1.0) -> QPixmap:
    """A picture of ``objs`` (a part: its outline first), ``side`` pixels square, with nothing behind it. A vector without a
    colour of its own is drawn in that of its layer, its shape in a light shade of it."""
    n = max(1, round(side * ratio))
    pm = QPixmap(n, n)
    pm.fill(Qt.transparent)
    boxes = [(o, o.bbox()) for o in objs]
    boxes = [(o, b) for o, b in boxes if not b.empty]
    if not boxes:
        pm.setDevicePixelRatio(ratio)
        return pm
    x0, y0 = min(b.xmin for _, b in boxes), min(b.ymin for _, b in boxes)
    x1, y1 = max(b.xmax for _, b in boxes), max(b.ymax for _, b in boxes)
    k = (n - 4 * ratio) / max(x1 - x0, y1 - y0, 1e-6)
    left = MOST
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setTransform(QTransform(k, 0, 0, -k, n / 2 - k * (x0 + x1) / 2, n / 2 + k * (y0 + y1) / 2))
    for i, (o, b) in enumerate(boxes):
        size = sum(len(c.segs) for c in o.contours)
        if i and (left < size or max(b.width, b.height) * k < 1.0):
            continue
        left -= size
        path = contours_path(o.contours)
        layer = project.layer(o.layer_id) if project is not None else None
        own = QColor(theme.adapt(QColor(layer.color if layer else "#4a5568")))
        if looks.coloured(o):
            looks.paint_fill(p, o, path)
        elif i == 0 and any(c.closed for c in o.contours):
            soft = QColor(own)
            soft.setAlpha(45)
            p.fillPath(path, soft)
        line = theme.adapt(QColor(o.stroke)) if o.stroke and o.stroke != NONE else own
        if o.fill or o.picture is not None:
            line.setAlpha(110)
        pen = QPen(line, 1.1 * ratio)
        pen.setCosmetic(True)
        p.strokePath(path, pen)
    p.end()
    pm.setDevicePixelRatio(ratio)
    return pm


class PreviewDelegate(QStyledItemDelegate):
    """Draws the first column of a table with the picture of its row in front of the text: only the rows that are seen are
    drawn, each once. ``objects(row)`` gives the vectors of a row."""

    def __init__(self, objects, project, parent=None, side: int = SIDE):
        super().__init__(parent)
        self.objects, self.project, self.side = objects, project, side
        self._made: dict[int, QPixmap] = {}

    def pixmap(self, row: int, ratio: float = 1.0) -> QPixmap:
        pm = self._made.get(row)
        if pm is None:
            pm = self._made[row] = preview(self.objects(row), self.project, self.side, ratio)
        return pm

    def paint(self, p, option, index) -> None:
        self.initStyleOption(option, index)
        text, option.text = option.text, ""
        style = option.widget.style()
        style.drawControl(QStyle.CE_ItemViewItem, option, p, option.widget)
        r = option.rect
        pm = self.pixmap(index.row(), p.device().devicePixelRatio())
        p.drawPixmap(r.left() + 3, r.top() + (r.height() - self.side) // 2, pm)
        selected = bool(option.state & QStyle.State_Selected)
        p.setPen(option.palette.color(option.palette.ColorRole.HighlightedText if selected else option.palette.ColorRole.Text))
        box = QRectF(r).adjusted(self.side + 10, 0, -4, 0)
        p.drawText(box, Qt.AlignVCenter | Qt.AlignLeft, option.fontMetrics.elidedText(text, Qt.ElideRight, int(box.width())))

    def sizeHint(self, option, index) -> QSize:
        s = super().sizeHint(option, index)
        return QSize(s.width() + self.side + 10, max(s.height(), self.side + 4))

    def updateEditorGeometry(self, editor, option, index) -> None:
        editor.setGeometry(option.rect.adjusted(self.side + 8, 0, 0, 0))
