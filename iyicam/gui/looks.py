"""How the vectors and the pictures of the drawing are painted: fills, gradients, lines of a width and colour, photos.

One place for the canvas, the previews of the lists and the exported image."""
from __future__ import annotations

from collections import OrderedDict

import numpy as np
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient, QTransform

from ..core.colour import NONE, cmyk_pixels, gradient
from ..core import picture as _pictures
from ..core.picture import Picture, corners
from .qtgeom import contours_path

#: the pixels of the pictures shown (bytes at most): what was not looked at longest goes first
KEEP_BYTES = 400_000_000
_images: "OrderedDict[tuple, list[QImage]]" = OrderedDict()


def _load(pic: Picture) -> QImage:
    img = QImage.fromData(pic.data)
    if img.isNull():
        return img
    if img.format() == getattr(QImage, "Format_CMYK8888", None):          # (print colours as everywhere else: core.colour)
        h, w = img.height(), img.width()
        q = np.frombuffer(img.constBits(), np.uint8, h * img.bytesPerLine()).reshape(h, img.bytesPerLine())[:, :w * 4]
        out = cmyk_pixels(255 - q.reshape(h, w, 4) if pic.inks == "plain" else q.reshape(h, w, 4))
        img = QImage(out.tobytes(), w, h, 3 * w, QImage.Format_RGB888).copy()
    elif pic.inks == "turned":
        img.invertPixels()
    if pic.mask:
        m = QImage.fromData(pic.mask).convertToFormat(QImage.Format_Grayscale8)
        if not m.isNull():
            if m.size() != img.size():
                m = m.scaled(img.size(), Qt.IgnoreAspectRatio, Qt.SmoothTransformation).convertToFormat(QImage.Format_Grayscale8)
            img = img.convertToFormat(QImage.Format_ARGB32)
            m.setText("", "")
            alpha = QImage(m.constBits(), m.width(), m.height(), m.bytesPerLine(), QImage.Format_Alpha8)
            q = QPainter(img)
            q.setCompositionMode(QPainter.CompositionMode_DestinationIn)
            q.drawImage(0, 0, alpha)
            q.end()
    return img.convertToFormat(QImage.Format_ARGB32_Premultiplied if img.hasAlphaChannel() else QImage.Format_RGB32)


def image(pic: Picture, pixels: float = 1e9) -> QImage:
    """The pixels of a picture, in the smallest of its halved sizes that is at least ``pixels`` wide (a photo of 20 million
    points is not drawn from all of them on a small screen: it would be slow, and grainy)."""
    levels = _images.get(pic.key)
    if levels is None:
        levels = _images[pic.key] = [_load(pic)]
        total = sum(i.sizeInBytes() for v in _images.values() for i in v)
        while total > KEEP_BYTES and len(_images) > 1:
            total -= sum(i.sizeInBytes() for i in _images.popitem(last=False)[1])
    _images.move_to_end(pic.key)
    k = 0
    while levels[k].width() >= 2 * pixels and min(levels[k].width(), levels[k].height()) >= 2:
        if k + 1 == len(levels):
            a = levels[k]
            levels.append(a.scaled(max(1, a.width() // 2), max(1, a.height() // 2), Qt.IgnoreAspectRatio, Qt.SmoothTransformation))
        k += 1
    return levels[k]


def _rgba(pic: Picture):
    img = image(pic).convertToFormat(QImage.Format_RGBA8888)
    if img.isNull():
        return None
    h, w = img.height(), img.width()
    return np.frombuffer(img.constBits(), np.uint8, h * img.bytesPerLine()).reshape(h, -1)[:, :4 * w].reshape(h, w, 4).copy()


_pictures.DECODER = _rgba


def paint_picture(p: QPainter, o) -> bool:
    """Paint the picture a vector carries (the painter is in millimetres, y up); whether it could be."""
    q = corners(o.contours)
    if q is None:
        return False
    ll, lr, _ur, ul = q
    T = p.worldTransform()
    a, b = T.map(ll[0], ll[1]), T.map(lr[0], lr[1])
    c = o.picture.crop or (0.0, 0.0, 1.0, 1.0)
    wide = ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5 * p.device().devicePixelRatio() / max(1e-9, c[2] - c[0])
    img = image(o.picture, max(1.0, wide))
    if img.isNull():
        return False
    p.save()
    if len(o.contours) > 1:
        p.setClipPath(contours_path(o.contours[1:]), Qt.IntersectClip)
    # (0, 0) .. (1, 1), y down, onto the frame
    p.setTransform(QTransform(lr[0] - ll[0], lr[1] - ll[1], ll[0] - ul[0], ll[1] - ul[1], ul[0], ul[1]), True)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    w, h = img.width(), img.height()
    p.drawImage(QRectF(0, 0, 1, 1), img, QRectF(c[0] * w, c[1] * h, (c[2] - c[0]) * w, (c[3] - c[1]) * h))
    p.restore()
    return True


def brush(fill: str | None, box: QRectF) -> QBrush | None:
    """What a fill (core.colour) is painted with in a vector whose box is ``box``."""
    if not fill:
        return None
    g = gradient(fill)
    if g is None:
        return QBrush(QColor(fill))
    import math
    c = box.center()
    if g.kind == "linear":
        a = math.radians(g.at[0])
        dx, dy = math.cos(a), math.sin(a)
        r = abs(dx) * box.width() / 2 + abs(dy) * box.height() / 2            # (from edge to edge of the box, in its direction)
        q = QLinearGradient(c.x() - dx * r, c.y() - dy * r, c.x() + dx * r, c.y() + dy * r)
    else:
        q = QRadialGradient(box.x() + g.at[0] * box.width(), box.y() + g.at[1] * box.height(),
                            max(1e-9, math.hypot(box.width(), box.height()) / 2))
    for at, colour in g.stops:
        q.setColorAt(at, QColor(colour))
    return QBrush(q)


def coloured(o) -> bool:
    """Whether a vector has colours of its own (or a picture)."""
    return o.picture is not None or bool(o.fill) or bool(o.stroke)


def paint_fill(p: QPainter, o, path: QPainterPath) -> None:
    """The picture or the fill of a vector (nothing when it has none)."""
    if o.picture is not None:
        paint_picture(p, o)
    elif o.fill:
        b = brush(o.fill, path.boundingRect())
        if b is not None:
            p.fillPath(path, b)


def pen(o, scale: float = 0.0, seen=None) -> QPen:
    """The pen of a vector's own line. ``scale``: pixels per mm (a line thinner than a pixel is drawn a pixel wide);
    ``seen``: what makes a colour one that can be told from the sheet."""
    c = QColor(o.stroke)
    q = QPen(seen(c) if seen else c)
    if o.stroke_width * scale > 1.0 or (scale <= 0 and o.stroke_width > 0):
        q.setWidthF(o.stroke_width)
        q.setCosmetic(False)
    else:
        q.setWidthF(1.0)
        q.setCosmetic(True)
    q.setJoinStyle(Qt.MiterJoin)
    q.setCapStyle(Qt.FlatCap)
    return q


def paint_true(p: QPainter, o, path: QPainterPath | None = None) -> None:
    """A vector as it looks in print: its fill, then its line in its width; one with neither is not seen."""
    path = path if path is not None else contours_path(o.contours)
    paint_fill(p, o, path)
    if o.stroke and o.stroke != NONE:
        p.strokePath(path, pen(o))


def render(objs, w: float, h: float, px: int, paper: str = "#ffffff") -> QImage:
    """The vectors on a page of ``w`` x ``h`` mm as a picture ``px`` wide."""
    img = QImage(max(1, px), max(1, round(px * h / w)), QImage.Format_RGB32)
    img.fill(QColor(paper))
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    k = px / w
    p.setTransform(QTransform(k, 0, 0, -k, 0, h * k))
    for o in objs:
        paint_true(p, o)
    p.end()
    return img


# -- pictures from files -----------------------------------------------------------------------------------------------

PICTURE_FILES = ("png", "jpg", "jpeg", "bmp", "gif", "webp", "tif", "tiff")


def is_picture(path) -> bool:
    return str(path).lower().rsplit(".", 1)[-1] in PICTURE_FILES


def picture_file(path) -> tuple[Picture, float, float]:
    """The picture in a file, and its size on the drawing in millimetres (as its resolution says; without one 96 dots an inch)."""
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QImageIOHandler, QImageReader
    from ..core.picture import file_size
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as exc:
        raise ValueError(str(exc)) from exc
    r = QImageReader(str(path))
    r.setAutoTransform(True)
    img = r.read()
    if img.isNull():
        raise ValueError(r.errorString() or "This is not a picture this program can read")
    way = r.transformation()                       # (a photo of a phone that says it lies on its side)
    size = file_size(data) if data[:8] == b"\x89PNG\r\n\x1a\n" or data[:2] == b"\xff\xd8" else None
    if size is None or way != QImageIOHandler.TransformationNone:
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        photo = data[:2] == b"\xff\xd8"
        img.save(buf, "JPEG" if photo else "PNG", 95 if photo else -1)
        data, size = bytes(buf.data()), (img.width(), img.height())
    dx, dy = (d if d > 100 else 3780 for d in (img.dotsPerMeterX(), img.dotsPerMeterY()))
    return Picture(data, *size), size[0] / dx * 1000.0, size[1] / dy * 1000.0
