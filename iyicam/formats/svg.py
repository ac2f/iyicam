"""SVG import (svgelements) and export."""
from __future__ import annotations

import base64
import copy
import io
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote_to_bytes
from xml.sax.saxutils import escape

from svgelements import SVG, Arc as SArc, Close, Color, CubicBezier, Group, Image as SImage, Length, Line as SLine, Matrix, Move, Path as SPath
from svgelements import QuadraticBezier, Shape, Use, Viewbox

from ..core import vectorops
from ..core.colour import NONE, Gradient, gradient, hex_of
from ..core.document import Project, Sheet, VectorObject
from ..core.geom import Arc, Bezier, Contour, Line, Segment, dist
from ..core.picture import Picture, file_size, frame, png, rgba, whole_frame
from .report import ImportReport

PX = 25.4 / 96.0  # svgelements works in 96 dpi pixels
INKSCAPE = "{http://www.inkscape.org/namespaces/inkscape}"


def _mm_per_px(svg) -> float:
    """Millimetres in one of svgelements' pixels.

    A pixel is 25.4 / 96 mm, except that svgelements takes 3.7795296 pixels (not 96 / 25.4 = 3.77952756)
    for a millimetre: a drawing sized in mm or cm would come out 5e-7 too large."""
    size = str(svg.values.get("width", "")).strip().lower()
    if size.endswith(("mm", "cm")):
        return 1.0 / Length("1mm").value(ppi=96)
    return PX


def _plain(path: str | Path):
    """The file for svgelements, which draws a ``<symbol>`` where it is written (it is only drawn where it is used), does
    not fit one into the size it is used at and puts an ``<svg>`` inside an ``<svg>`` at a wrong place: both are written
    as groups that are moved and scaled. The tips of lines, masks and patterns (``<marker>`` ...) are no drawing either, only
    what they are used on is. A file with none of them is read as it is."""
    data = Path(path).read_bytes()
    if not re.search(rb"<(?:[\w.-]+:)?(?:symbol|marker|mask|pattern)\b", data) and len(re.findall(rb"<(?:[\w.-]+:)?svg\b", data)) < 2:
        return str(path)
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return str(path)

    def tag(e) -> str:
        return e.tag.rsplit("}", 1)[-1] if isinstance(e.tag, str) else ""

    def like(e, name: str) -> str:
        return e.tag[:-len(tag(e))] + name

    def size(v, whole: float, default: float) -> float:
        try:
            return float(Length(v).value(ppi=96, relative_length=whole)) if v not in (None, "", "auto") else default
        except (TypeError, ValueError):
            return default

    def box(e) -> list[float] | None:
        try:
            v = [float(t) for t in re.split(r"[\s,]+", (e.get("viewBox") or "").strip())]
        except ValueError:
            return None
        return v if len(v) == 4 and v[2] > 0 and v[3] > 0 else None

    def placed(e, x: float, y: float, w: float, h: float) -> str:
        """The transform that fits what is in ``e`` into a window."""
        b = box(e)
        return f"translate({x!r},{y!r})" if b is None else \
            Viewbox.viewbox_transform(x, y, w, h, *b, e.get("preserveAspectRatio") or "xMidYMid meet")

    symbols = {e.get("id"): e for e in root.iter() if tag(e) == "symbol" and e.get("id")}
    originals = {k: copy.deepcopy(e) for k, e in symbols.items()}
    count = 0

    def walk(e, W: float, H: float, inside: tuple[str, ...]) -> None:
        nonlocal count
        for child in list(e):
            kind = tag(child)
            if kind in ("symbol", "marker", "mask", "pattern"):
                child.tag = like(child, "defs")
            if kind == "use":
                ref = next((v for k, v in child.attrib.items() if k.rsplit("}", 1)[-1] == "href"), "").strip().lstrip("#")
                sym = originals.get(ref)
                if sym is None:
                    continue
                child.tag = like(child, "g")
                x, y = size(child.get("x"), W, 0.0), size(child.get("y"), H, 0.0)
                w = size(child.get("width"), W, size(sym.get("width"), W, W))
                h = size(child.get("height"), H, size(sym.get("height"), H, H))
                for k in [k for k in child.attrib if k in ("x", "y", "width", "height") or k.rsplit("}", 1)[-1] == "href"]:
                    del child.attrib[k]
                child[:] = []
                count += 1
                if ref in inside or len(inside) > 8 or count > 20000 or w <= 0 or h <= 0:   # (a symbol in itself: endless)
                    continue
                g = copy.deepcopy(sym)
                g.tag = child.tag
                for k in ("id", "x", "y", "width", "height", "viewBox", "preserveAspectRatio"):
                    g.attrib.pop(k, None)
                g.set("transform", placed(sym, x, y, w, h))
                child.append(g)
                b = box(sym)
                walk(g, *(b[2:] if b else (w, h)), inside + (ref,))
                continue
            if kind == "svg":
                w, h = size(child.get("width"), W, W), size(child.get("height"), H, H)
                at = placed(child, size(child.get("x"), W, 0.0), size(child.get("y"), H, 0.0), w, h)
                b = box(child)
                child.tag = like(child, "g")
                child.set("transform", f"{child.get('transform') or ''} {at}".strip())
                for k in ("x", "y", "width", "height", "viewBox", "preserveAspectRatio"):
                    child.attrib.pop(k, None)
                if w <= 0 or h <= 0:
                    child[:] = []
                walk(child, *(b[2:] if b else (w, h)), inside)
                continue
            walk(child, W, H, inside)

    b = box(root)
    walk(root, *(b[2:] if b else (size(root.get("width"), 1000.0, 1000.0), size(root.get("height"), 1000.0, 1000.0))), ())
    return io.BytesIO(ET.tostring(root, encoding="utf-8"))


def _layers_by_id(path: str | Path) -> dict[str, str]:
    """Inkscape layer label of every element that has an id (the label of the closest layer above it)."""
    out: dict[str, str] = {}
    try:
        root = ET.parse(str(path)).getroot()
    except (ET.ParseError, OSError):
        return out

    def walk(node, layer):
        if node.get(INKSCAPE + "groupmode") == "layer":
            layer = node.get(INKSCAPE + "label") or node.get("id") or layer
        if layer and node.get("id"):
            out[node.get("id")] = layer
        for child in node:
            walk(child, layer)
    walk(root, None)
    return out


def _layer_name(e, by_id: dict[str, str]) -> str | None:
    """Inkscape layer label of an element: found by its id in the file, else inherited through its group."""
    vals = getattr(e, "values", None) or {}
    name = by_id.get(str(vals.get("id") or ""))
    if name:
        return name
    own = (vals.get("attributes") or {}) if isinstance(vals.get("attributes"), dict) else {}
    if vals.get(INKSCAPE + "groupmode") == "layer" and INKSCAPE + "label" not in own:
        return vals.get(INKSCAPE + "label") or None
    return None


def _hex(c) -> str | None:
    """A colour of svgelements (one that lets the paper through is mixed with white)."""
    if c is None or getattr(c, "value", None) is None or not c.alpha:
        return None
    a = c.alpha / 255.0
    return hex_of(*(255 - (255 - v) * a for v in (c.red, c.green, c.blue)))


def _gradients(path: str | Path) -> dict[str, Gradient]:
    """The gradients of a file by their id: their direction in the box of what they fill (``userSpaceOnUse`` too: near enough
    for a gradient that goes from edge to edge)."""
    out: dict[str, Gradient] = {}
    try:
        root = ET.parse(str(path)).getroot()
    except (ET.ParseError, OSError):
        return out
    found = {e.get("id"): e for e in root.iter() if e.tag.rsplit("}", 1)[-1] in ("linearGradient", "radialGradient") and e.get("id")}

    def num(v, default):
        try:
            return float(v[:-1]) / 100 if v.endswith("%") else float(v)
        except (AttributeError, ValueError):
            return default

    def stops(e, depth=0):
        res = []
        for s in e:
            if s.tag.rsplit("}", 1)[-1] != "stop":
                continue
            style = dict(p.split(":", 1) for p in (s.get("style") or "").replace(" ", "").split(";") if ":" in p)
            c = Color(style.get("stop-color") or s.get("stop-color") or "black")
            o = num(style.get("stop-opacity") or s.get("stop-opacity"), 1.0)
            h = hex_of(*(255 - (255 - v) * o for v in (c.red or 0, c.green or 0, c.blue or 0)))
            res.append((min(1.0, max(0.0, num(s.get("offset"), 0.0))), h))
        ref = next((v for k, v in e.attrib.items() if k.rsplit("}", 1)[-1] == "href"), "").lstrip("#")
        if not res and ref in found and depth < 8:
            return stops(found[ref], depth + 1)
        return sorted(res, key=lambda t: t[0])
    for gid, e in found.items():
        st = stops(e)
        if not st:
            continue
        if len(st) == 1:
            st = [(0.0, st[0][1]), (1.0, st[0][1])]
        if e.tag.endswith("linearGradient"):
            dx = num(e.get("x2"), 1.0) - num(e.get("x1"), 0.0)
            dy = num(e.get("y2"), 0.0) - num(e.get("y1"), 0.0)
            m = re.search(r"rotate\(\s*([-\d.]+)", e.get("gradientTransform") or "")
            a = math.degrees(math.atan2(-dy, dx)) - (float(m.group(1)) if m else 0.0)
            out[gid] = Gradient("linear", (round(a % 360, 3),), st)
        else:
            own = e.get("gradientUnits") != "userSpaceOnUse"
            # (the radius reaches the edge of the box; here the last colour is reached in the corner)
            k = (num(e.get("r"), 0.5) if own else 0.5) * math.sqrt(2.0)
            out[gid] = Gradient("radial", (num(e.get("cx"), 0.5) if own else 0.5, 1 - num(e.get("cy"), 0.5) if own else 0.5),
                                [(min(1.0, p * k), c) for p, c in st])
    return out


def _svg_picture(e, path, m) -> VectorObject | None:
    """An <image>: the picture in the file, or one that lies next to it."""
    url = str(getattr(e, "url", "") or "")
    if url.startswith("data:"):
        head, _, body = url.partition(",")
        data = base64.b64decode(re.sub(r"\s", "", body)) if head.endswith("base64") else unquote_to_bytes(body)
    else:
        f = Path(path).parent / url
        if not url or "://" in url or not f.is_file():
            return None
        data = f.read_bytes()
    size = file_size(data)
    if size is None:
        return None
    x, y, w, h = float(e.x or 0), float(e.y or 0), float(e.width or size[0]), float(e.height or size[1])
    if str(e.values.get("preserveAspectRatio", "")).strip() != "none":
        k = min(w / size[0], h / size[1])
        x, y, w, h = x + (w - size[0] * k) / 2, y + (h - size[1] * k) / 2, size[0] * k, size[1] * k
    pts = [m(e.transform.point_in_matrix_space(p)) for p in ((x, y + h), (x + w, y + h), (x + w, y), (x, y))]
    return VectorObject([frame(*pts)], "", "Picture", stroke=NONE, picture=Picture(data, *size))


def _contours(sp: SPath, m) -> list[Contour]:
    """The contours of a path; ``m`` takes its points to the sheet."""
    contours: list[Contour] = []
    segs: list[Segment] = []

    def flush(closed: bool):
        nonlocal segs
        if segs:
            if closed and dist(segs[-1].b, segs[0].a) > 1e-9:
                segs.append(Line(segs[-1].b, segs[0].a))
            elif closed:
                segs[-1] = segs[-1].with_ends(segs[-1].a, segs[0].a)
            contours.append(Contour(segs, closed))
        segs = []

    for seg in sp:
        if isinstance(seg, Move):
            flush(False)
            continue
        if isinstance(seg, Close):
            flush(True)
            continue
        a = m(seg.start)
        b = m(seg.end)
        if isinstance(seg, SLine):
            if dist(a, b) > 1e-9:
                segs.append(Line(a, b))
        elif isinstance(seg, CubicBezier):
            segs.append(Bezier(a, m(seg.control1), m(seg.control2), b))
        elif isinstance(seg, QuadraticBezier):
            q = m(seg.control)
            segs.append(Bezier(a, (a[0] + 2 / 3 * (q[0] - a[0]), a[1] + 2 / 3 * (q[1] - a[1])),
                               (b[0] + 2 / 3 * (q[0] - b[0]), b[1] + 2 / 3 * (q[1] - b[1])), b))
        elif isinstance(seg, SArc):
            if abs(seg.rx - seg.ry) <= 1e-6 * max(1.0, abs(seg.rx)):
                if abs(seg.sweep) >= 2 * math.pi - 1e-9:
                    for sub in seg.as_cubic_curves():
                        segs.append(Bezier(m(sub.start), m(sub.control1), m(sub.control2), m(sub.end)))
                elif dist(a, b) > 1e-9:
                    segs.append(Arc.through(a, m(seg.point(0.5)), b))
            else:
                for sub in seg.as_cubic_curves():
                    segs.append(Bezier(m(sub.start), m(sub.control1), m(sub.control2), m(sub.end)))
        # keep the chain exactly connected
        if len(segs) >= 2 and segs[-2].b != segs[-1].a:
            segs[-1] = segs[-1].with_ends(segs[-2].b, segs[-1].b)
    flush(False)
    return [c for c in contours if c.segs]


def _clips(svg: SVG, m) -> dict[int, list[Contour]]:
    """What the pictures and shapes of a file are cut to: ``id(element)`` -> the contours of the nearest ``clip-path`` round it."""
    out: dict[int, list[Contour]] = {}
    root = Matrix(svg.viewbox_transform or "")

    def cut(ref: str, at: Matrix) -> list[Contour]:
        hit = re.match(r"url\(\s*['\"]?#([^)'\"]+)", ref)
        found = []
        for e in (svg.objects.get(hit.group(1)) or []) if hit else []:
            if isinstance(e, Shape):
                sp = SPath(e)
                sp.transform = sp.transform * ~root * at       # (drawn in the space of what it cuts)
                sp.reify()
                found += [c for c in _contours(sp, m) if c.closed]
        return found

    def walk(e, clip) -> None:
        ref = str(e.values.get("clip-path") or "") if hasattr(e, "values") else ""
        if ref:
            try:
                clip = cut(ref, Matrix(e.transform)) or clip
            except Exception:  # noqa: BLE001  (a clip that cannot be read: the whole picture is shown)
                pass
        if isinstance(e, (Group, Use)):
            for sub in e:
                walk(sub, clip)
        elif clip and isinstance(e, (SImage, Shape)):
            out[id(e)] = clip
    walk(svg, None)
    return out


def import_svg(path: str | Path, project: Project, sheet: Sheet, layer_id: str | None = None,
               keep_layers: bool = True, scale: float = 1.0, report: ImportReport | None = None) -> list[VectorObject]:
    svg = SVG.parse(_plain(path), ppi=96)
    k = _mm_per_px(svg) * scale
    H = (svg.height or 0) * k
    by_id = _layers_by_id(path) if keep_layers else {}
    shades = _gradients(path)
    cuts, whole = None, 0

    def m(p) -> tuple[float, float]:
        return (float(p.x) * k, H - float(p.y) * k)

    created = []
    def layer_of(e) -> str:
        ln = _layer_name(e, by_id) if keep_layers else None
        return project.ensure_layer(ln).id if ln else layer_id or project.layers[0].id

    for e in svg.elements():
        if isinstance(e, (Shape, SImage)) and str(e.values.get("visibility") or "").strip() in ("hidden", "collapse"):
            continue
        if isinstance(e, SImage):
            try:
                obj = _svg_picture(e, path, m)
                cuts = _clips(svg, m) if cuts is None else cuts
                if obj is not None:
                    obj.contours += [c.copy() for c in cuts.get(id(e), [])]
            except (ValueError, TypeError, OSError, ZeroDivisionError, AttributeError):
                obj = None
            if obj is None:
                if report is not None:
                    report.skip("IMAGE")
                continue
            obj.layer_id = layer_of(e)
            sheet.vectors.append(obj)
            created.append(obj)
            if report is not None:
                report.read["IMAGE"] += 1
            continue
        if not isinstance(e, Shape) or isinstance(e, Group):
            if report is not None and type(e).__name__ in ("Text", "Image"):
                report.skip(type(e).__name__.upper())
            continue
        try:
            sp = SPath(e)
            sp.reify()
        except Exception as exc:  # noqa: BLE001
            if report is not None:
                report.error(f"{type(e).__name__} {getattr(e, 'id', '') or ''}: {type(exc).__name__}: {exc}")
            continue
        contours = _contours(sp, m)
        if not contours:
            continue
        if report is not None:
            cuts = _clips(svg, m) if cuts is None else cuts
            whole += id(e) in cuts and vectorops.sticks_out(contours, cuts[id(e)])
        lid = layer_of(e)
        name = str(getattr(e, "id", "") or "")
        ref = re.match(r"url\(\s*['\"]?#([^)'\"]+)", str(e.values.get("fill", "")))
        fill = shades[ref.group(1)].text() if ref and ref.group(1) in shades else _hex(e.fill)
        stroke = _hex(e.stroke)
        if not any(c.closed for c in contours) and stroke:
            fill = None
        obj = VectorObject(contours, lid, name if name != "None" else "", fill=fill, stroke=stroke or NONE,
                           stroke_width=float(e.implicit_stroke_width or 0.0) * k if stroke else 0.0)
        sheet.vectors.append(obj)
        created.append(obj)
        if report is not None:
            report.read[type(e).__name__.upper()] += 1
    if whole:
        report.came_whole(whole)
    return created


def contour_path_data(c: Contour, height: float) -> str:
    def p(pt):
        return f"{pt[0]:.4f},{height - pt[1]:.4f}"
    if not c.segs:
        return ""
    out = [f"M{p(c.start)}"]
    for s in c.segs:
        if isinstance(s, Line):
            out.append(f"L{p(s.b)}")
        elif isinstance(s, Arc):
            # in pieces of a quarter turn at most: the centre of an arc of half a turn or more is found again from its
            # rounded radius and ends only roughly (0.03 mm off at 4 decimals); a quarter arc's is found to the micron
            r = s.radius
            n = max(1, math.ceil(abs(s.sweep) / (math.pi / 2) - 1e-9))
            sweep = 0 if s.ccw else 1  # y is flipped in SVG
            for k in range(1, n + 1):
                q = s.b if k == n else s.point_at(k / n)
                out.append(f"A{r:.4f},{r:.4f} 0 0,{sweep} {p(q)}")
        elif isinstance(s, Bezier):
            out.append(f"C{p(s.c1)} {p(s.c2)} {p(s.b)}")
    if c.closed:
        out.append("Z")
    return " ".join(out)


def _svg_gradient(g: Gradient, gid: str) -> str:
    stops = "".join(f'<stop offset="{p:g}" stop-color="{c}"/>' for p, c in g.stops)
    if g.kind == "linear":
        # from edge to edge of the box (a unit square here) in the direction of the angle
        a = math.radians(g.at[0])
        dx, dy = math.cos(a), math.sin(a)
        r = (abs(dx) + abs(dy)) / 2
        return (f'<linearGradient id="{gid}" x1="{0.5 - dx * r:.5f}" y1="{0.5 + dy * r:.5f}" x2="{0.5 + dx * r:.5f}" '
                f'y2="{0.5 - dy * r:.5f}">{stops}</linearGradient>')
    return (f'<radialGradient id="{gid}" cx="{g.at[0]:.5f}" cy="{1 - g.at[1]:.5f}" fx="{g.at[0]:.5f}" fy="{1 - g.at[1]:.5f}" '
            f'r="{math.sqrt(0.5):.5f}">{stops}</radialGradient>')


def _svg_image(o: VectorObject, H: float, n: int) -> str:
    q = whole_frame(o.picture, o.contours)
    if q is None:
        return ""
    pic = o.picture
    data, mime = pic.data, pic.mime
    if pic.mask or pic.inks:
        px = rgba(pic)
        if px is not None:
            data, mime = png(px), "image/png"
    ll, lr, _ur, ul = q
    clip = o.contours[1:] or (o.contours[:1] if pic.crop else [])
    out = ""
    if clip:
        d = " ".join(contour_path_data(c, H) for c in clip)
        out = f'<clipPath id="cut{n}"><path d="{d}" clip-rule="evenodd"/></clipPath>'
    mat = (lr[0] - ll[0], -(lr[1] - ll[1]), ll[0] - ul[0], -(ll[1] - ul[1]), ul[0], H - ul[1])
    img = (f'<image width="1" height="1" preserveAspectRatio="none" transform="matrix({" ".join(f"{v:.6g}" for v in mat)})" '
           f'href="data:{mime};base64,{base64.b64encode(data).decode("ascii")}"/>')
    return out + (f'<g clip-path="url(#cut{n})">{img}</g>' if clip else img)


def export_svg(path: str | Path, project: Project, sheet: Sheet,
               objects: list[VectorObject] | None = None) -> None:
    """The vectors with their colours, gradients and pictures, one Inkscape layer per layer (a layer comes in several pieces
    when what covers what would change otherwise)."""
    W, H = sheet.width, sheet.height
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" '
             f'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" '
             f'width="{W:g}mm" height="{H:g}mm" viewBox="0 0 {W:g} {H:g}">']
    n = 0
    for layer, mine in layer_runs(project, objects if objects is not None else sheet.vectors):
        parts.append(f'<g inkscape:groupmode="layer" inkscape:label="{escape(layer.name, {chr(34): "&quot;"})}">')
        for o in mine:
            n += 1
            if o.picture is not None:
                parts.append(_svg_image(o, H, n))
                continue
            d = " ".join(contour_path_data(c, H) for c in o.contours)
            fill = o.fill or "none"
            g = gradient(o.fill)
            if g is not None:
                parts.append(_svg_gradient(g, f"fill{n}"))
                fill = f"url(#fill{n})"
            line, width = line_of(o, layer)
            stroke = f'stroke="{line}" stroke-width="{width:g}"' if line else 'stroke="none"'
            rule = ' fill-rule="evenodd"' if o.fill and len(o.contours) > 1 else ""
            parts.append(f'<path d="{d}" fill="{fill}"{rule} {stroke}/>')
        parts.append("</g>")
    parts.append("</svg>")
    Path(path).write_text("\n".join(parts), encoding="utf-8")


def layer_runs(project: Project, objs):
    """``(layer, its vectors)``: every layer once, unless a fill or a picture covers something: then in the order they are
    drawn, a layer coming again as often as it takes."""
    if not any(o.fill or o.picture is not None for o in objs):
        for layer in project.layers:
            mine = [o for o in objs if o.layer_id == layer.id]
            if mine:
                yield layer, mine
        return
    run: list = []
    for o in objs:
        if run and run[0].layer_id != o.layer_id:
            yield project.layer(run[0].layer_id) or project.layers[0], run
            run = []
        run.append(o)
    if run:
        yield project.layer(run[0].layer_id) or project.layers[0], run


def line_of(o: VectorObject, layer) -> tuple[str | None, float]:
    """The colour and the width (mm) of the line of a vector in a file: one with neither a line nor a fill gets the thin line
    of its layer (it would be gone)."""
    if o.stroke and o.stroke != NONE:
        return o.stroke, o.stroke_width or 0.1
    if o.stroke == NONE and o.fill or o.fill and o.stroke is None:
        return (None, 0.0) if o.stroke == NONE else (layer.color, 0.2)
    return layer.color, 0.2
