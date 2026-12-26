"""HPGL / HP-GL/2: the ``.plt`` files of plotters, vinyl cutters and bending machines; import and export.

**Import.**  The pen moves (``PU``/``PD``/``PA``/``PR``), arcs and circles (``AA``/``AR``/``AT``/``RT``/``CI``), rectangles
(``EA``/``ER``), Bezier curves (``BZ``/``BR``) and encoded polylines (``PE``, which some cutters write) are read; the pen
of each stroke (``SP``) can become a layer of its own (*Pen 1*, *Pen 2* ...).  User units (``IP``/``SC``) and rotation
(``RO``) are followed.  Text (``LB``) and fills are left out and said so.  A plotter unit is 0.025 mm (1016 to the inch).

CorelDRAW writes its drawings far from the origin (often at negative coordinates): a drawing that is not on the sheet is
moved so that its lower left corner is the corner of the sheet.  Outlines whose two ends are left a hair apart (a few
hundredths of a millimetre, which many programs do) are closed when the gap is within ``close_gaps``.

**Export.**  The format CorelDRAW writes, which cutters and bending machines read: ``IN``, the pens, then for every outline
``SP<pen>``, ``PU x y`` and one ``PD x y`` per point, at the end ``SP0``.  Arcs and curves are straight pieces (a machine
need not know arcs) unless ``curves="arcs"``.
"""
from __future__ import annotations

import math
from pathlib import Path

from ..core import vectorops
from ..core.document import Project, Sheet, VectorObject
from ..core.geom import Arc, Bezier, Contour, Line, Segment, polar
from .report import ImportReport

PLU = 0.025  # millimetres per plotter unit
# drawing commands that are not read
UNSUPPORTED = {"EW": "edge wedge (EW)", "WG": "filled wedge (WG)", "RA": "filled rectangle (RA)",
               "RR": "filled rectangle (RR)", "PM": "polygon (PM)", "FP": "filled polygon (FP)", "EP": "polygon edge (EP)"}
PEN_COLORS = ["#000000", "#d32f2f", "#388e3c", "#1976d2", "#f9a825", "#7b1fa2", "#00838f", "#ef6c00"]
ESC = "\x1b"
ETX = "\x03"


def _is_letter(c: str) -> bool:
    return ("A" <= c <= "Z") or ("a" <= c <= "z")


def _numbers(arg: str) -> list[float]:
    out = []
    for tok in arg.replace(",", " ").split():
        try:
            out.append(float(tok))
        except ValueError:
            # (glued numbers: "100-200" is 100 and -200)
            cur = ""
            for ch in tok:
                if ch in "+-" and cur and cur[-1] not in "eE":
                    try:
                        out.append(float(cur))
                    except ValueError:
                        pass
                    cur = ch
                else:
                    cur += ch
            try:
                out.append(float(cur))
            except ValueError:
                pass
    return out


def tokens(text: str):
    """``(command, argument text)`` of an HPGL program, in order.  ``PE`` gives its encoded bytes as they are, ``LB`` its
    text; device control sequences (``ESC . ...``) of serial plotters are skipped."""
    i, n = 0, len(text)
    label_end = ETX
    while i < n:
        c = text[i]
        if c == ESC:                                   # ESC . X [params] : / ESC % ... A|B (PCL switches)
            j = i + 1
            if j < n and text[j] == ".":
                j += 2
                k = j
                while k < n and (text[k].isdigit() or text[k] in ";"):
                    k += 1
                if k < n and text[k] == ":":
                    j = k + 1
            elif j < n and text[j] == "%":
                j += 1
                while j < n and (text[j].isdigit() or text[j] in "-+"):
                    j += 1
                j += 1
            else:
                j += 1
            i = j
            continue
        if _is_letter(c) and i + 1 < n and _is_letter(text[i + 1]):
            cmd = (c + text[i + 1]).upper()
            i += 2
            if cmd == "LB":
                j = text.find(label_end, i)
                j = n if j < 0 else j
                yield cmd, text[i:j]
                i = j + 1
                continue
            if cmd == "PE":
                j = text.find(";", i)
                j = n if j < 0 else j
                yield cmd, text[i:j]
                i = j + 1
                continue
            if cmd == "DT":                           # the end of a label from now on
                if i < n and text[i] not in ";":
                    label_end = text[i]
                    i += 1
                while i < n and text[i] in ",01 ":
                    i += 1
                if i < n and text[i] == ";":
                    i += 1
                yield cmd, ""
                continue
            j = i
            while j < n and text[j] != ";" and not _is_letter(text[j]) and text[j] != ESC:
                j += 1
            yield cmd, text[i:j]
            i = j + 1 if j < n and text[j] == ";" else j
            continue
        i += 1


def decode_pe(data: str) -> list[tuple[str, object]]:
    """The encoded polyline of ``PE`` (HP-GL/2): ``("pen", n)``, ``("move", (x, y, pen_down, absolute))`` in the units
    of the program."""
    out: list[tuple[str, object]] = []
    seven = False
    frac = 0
    up_next = absolute_next = False
    nums: list[float] = []
    pending: str | None = None                   # a flag waiting for its number
    i, n = 0, len(data)

    def number(start: int) -> tuple[int, int] | None:
        """The integer whose characters start at ``start``: ``(value, next index)``."""
        val, mul, j = 0, 1, start
        while j < n:
            b = ord(data[j])
            if seven:
                if 63 <= b <= 94:
                    val += (b - 63) * mul
                    mul *= 32
                elif 95 <= b <= 126:
                    val += (b - 95) * mul
                    return val, j + 1
                else:
                    return None
            else:
                if 63 <= b <= 126:
                    val += (b - 63) * mul
                    mul *= 64
                elif 191 <= b <= 254:
                    val += (b - 191) * mul
                    return val, j + 1
                else:
                    return None
            j += 1
        return None

    while i < n:
        ch = data[i]
        if ch in ":<>=7" and pending is None and not nums:
            if ch == "<":
                up_next = True
            elif ch == "=":
                absolute_next = True
            elif ch == "7":
                seven = True
            else:
                pending = ch
            i += 1
            continue
        got = number(i)
        if got is None:
            i += 1
            continue
        raw, i = got
        v = -(raw >> 1) if raw & 1 else raw >> 1
        if pending == ":":
            out.append(("pen", v))
            pending = None
            continue
        if pending == ">":
            frac = max(0, v)
            pending = None
            continue
        nums.append(v / (1 << frac) if frac else float(v))
        if len(nums) == 2:
            out.append(("move", (nums[0], nums[1], not up_next, absolute_next)))
            nums = []
            up_next = absolute_next = False
    return out


class _Units:
    """User units (``IP`` / ``SC``) to plotter units, and the rotation of ``RO``."""

    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self.p1, self.p2 = (0.0, 0.0), (10000.0, 10000.0)
        self.ip_given = False
        self.sc: tuple | None = None                     # (xmin, xmax or factor, ymin, ymax or factor, type)
        self.rot = 0.0

    def ip(self, v: list[float]) -> None:
        if len(v) >= 4:
            self.p1, self.p2 = (v[0], v[1]), (v[2], v[3])
            self.ip_given = True
        elif len(v) >= 2:
            dx, dy = self.p2[0] - self.p1[0], self.p2[1] - self.p1[1]
            self.p1 = (v[0], v[1])
            self.p2 = (v[0] + dx, v[1] + dy)
            self.ip_given = True
        else:
            self.ip_given = False

    def scale(self, v: list[float]) -> None:
        if len(v) >= 4:
            kind = int(v[4]) if len(v) >= 5 else 0
            self.sc = (v[0], v[1], v[2], v[3], kind)
        else:
            self.sc = None

    def factors(self) -> tuple[float, float, float, float]:
        """``(fx, fy, ox, oy)``: plotter = o + f * user."""
        if self.sc is None:
            return 1.0, 1.0, 0.0, 0.0
        xmin, a, ymin, b, kind = self.sc
        if kind == 2:                                    # point factor: SC xmin,xfactor,ymin,yfactor,2
            return a, b, self.p1[0] - xmin * a, self.p1[1] - ymin * b
        w, h = a - xmin, b - ymin
        if abs(w) < 1e-12 or abs(h) < 1e-12:
            return 1.0, 1.0, 0.0, 0.0
        fx = (self.p2[0] - self.p1[0]) / w
        fy = (self.p2[1] - self.p1[1]) / h
        ox, oy = self.p1[0] - xmin * fx, self.p1[1] - ymin * fy
        if kind == 1:                                    # isotropic: the smaller factor, centred
            f = min(abs(fx), abs(fy))
            fx2, fy2 = math.copysign(f, fx), math.copysign(f, fy)
            ox = self.p1[0] + ((self.p2[0] - self.p1[0]) - w * fx2) / 2 - xmin * fx2
            oy = self.p1[1] + ((self.p2[1] - self.p1[1]) - h * fy2) / 2 - ymin * fy2
            fx, fy = fx2, fy2
        return fx, fy, ox, oy


def parse_hpgl_pens(text: str, scale: float = PLU, report: ImportReport | None = None) -> list[tuple[int, Contour]]:
    """Pen-down strokes of an HPGL program as ``(pen, contour)`` (millimetres), in the order they were drawn."""
    units = _Units()
    fx, fy, ox, oy = units.factors()
    pos = (0.0, 0.0)                 # in plotter units (before the rotation)
    pen_down = False
    absolute = True
    pen = 1
    strokes: list[tuple[int, list[Segment]]] = []
    cur: list[Segment] = []
    noted: set[str] = set()

    def mm(p):
        x, y = p[0] * scale, p[1] * scale
        if units.rot:
            c, s = math.cos(units.rot), math.sin(units.rot)
            return (x * c - y * s, x * s + y * c)
        return (x, y)

    def flush():
        nonlocal cur
        if cur:
            strokes.append((pen, cur))
        cur = []

    def to_plotter(x, y, rel):
        return (pos[0] + x * fx, pos[1] + y * fy) if rel else (ox + x * fx, oy + y * fy)

    def line_to(nxt):
        nonlocal pos
        if pen_down:
            a, b = mm(pos), mm(nxt)
            if math.dist(a, b) > 1e-9:
                cur.append(Line(a, b))
        pos = nxt

    for cmd, arg in tokens(text):
        if cmd == "LB":
            if report is not None:
                report.skip("text (LB)")
            continue
        if cmd == "PE":
            for kind, val in decode_pe(arg):
                if kind == "pen":
                    flush()
                    pen = int(val) or pen
                    continue
                x, y, down, absl = val
                nxt = to_plotter(x, y, not absl)
                if not down:
                    flush()
                    pen_down = False
                    pos = nxt
                else:
                    pen_down = True
                    line_to(nxt)
            continue
        vals = _numbers(arg) if arg.strip() else []
        if cmd in UNSUPPORTED:
            if report is not None:
                report.skip(UNSUPPORTED[cmd])
            continue
        if cmd in ("PU", "PD", "PA", "PR"):
            if cmd == "PA":
                absolute = True
            elif cmd == "PR":
                absolute = False
            elif cmd == "PU":
                pen_down = False
                flush()
            else:
                pen_down = True
            for i in range(0, len(vals) - 1, 2):
                nxt = to_plotter(vals[i], vals[i + 1], not absolute)
                if not pen_down:
                    flush()
                    pos = nxt
                else:
                    line_to(nxt)
        elif cmd == "SP":
            flush()
            pen = int(vals[0]) if vals else 0
        elif cmd == "IP":
            units.ip(vals)
            fx, fy, ox, oy = units.factors()
        elif cmd == "SC":
            units.scale(vals)
            fx, fy, ox, oy = units.factors()
            if units.sc is not None and units.sc[4] != 2 and not units.ip_given and report is not None and "sc" not in noted:
                noted.add("sc")
                report.notes.append("SC (user units) without IP: the plotter's paper corners are taken as 0,0 and "
                                    "10000,10000; check the size.")
        elif cmd == "RO":
            flush()
            units.rot = math.radians(vals[0]) if vals else 0.0
        elif cmd in ("AA", "AR") and len(vals) >= 3:
            centre = to_plotter(vals[0], vals[1], cmd == "AR")
            sweep = math.radians(vals[2]) * (1 if fx * fy >= 0 else -1)
            r = math.dist(pos, centre)
            if r > 1e-9 and abs(sweep) > 1e-9:
                a0 = math.atan2(pos[1] - centre[1], pos[0] - centre[0])
                k_n = max(1, math.ceil(abs(sweep) / math.pi))
                cm = mm(centre)
                rm = r * scale
                a_rot = a0 + units.rot
                start = mm(pos)
                for k in range(k_n):
                    seg = Arc.from_center(cm, rm, a_rot + sweep * k / k_n, sweep / k_n)
                    seg = Arc(start, seg.b, seg.bulge)
                    if pen_down:
                        cur.append(seg)
                    start = seg.b
                end_a = a0 + sweep
                pos = (centre[0] + r * math.cos(end_a), centre[1] + r * math.sin(end_a))
        elif cmd in ("AT", "RT") and len(vals) >= 4:   # arc through the pen position, a second and an end point
            rel = cmd == "RT"
            p2 = to_plotter(vals[0], vals[1], rel)
            p3 = to_plotter(vals[2], vals[3], rel)
            a, b, c = mm(pos), mm(p2), mm(p3)
            if pen_down and math.dist(a, c) > 1e-9:
                if abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) > 1e-12:
                    cur.append(Arc.through(a, b, c))
                else:
                    cur.append(Line(a, c))   # three points on a line: a straight stroke
            pos = p3
        elif cmd in ("BZ", "BR") and len(vals) >= 6:   # cubic Bezier curves, three points each
            rel = cmd == "BR"
            for i in range(0, len(vals) - 5, 6):
                c1 = to_plotter(vals[i], vals[i + 1], rel)
                c2 = to_plotter(vals[i + 2], vals[i + 3], rel)
                end = to_plotter(vals[i + 4], vals[i + 5], rel)
                if pen_down and math.dist(mm(pos), mm(end)) + math.dist(mm(pos), mm(c1)) > 1e-9:
                    cur.append(Bezier(mm(pos), mm(c1), mm(c2), mm(end)))
                pos = end
        elif cmd in ("EA", "ER") and len(vals) >= 2:   # a rectangle with the pen position as one corner
            q = to_plotter(vals[0], vals[1], cmd == "ER")
            if abs(q[0] - pos[0]) > 1e-9 and abs(q[1] - pos[1]) > 1e-9:
                corners = [mm(p) for p in (pos, (q[0], pos[1]), q, (pos[0], q[1]), pos)]
                flush()
                strokes.append((pen, [Line(a, b) for a, b in zip(corners, corners[1:])]))
        elif cmd == "CI" and vals:
            r = vals[0] * abs(fx) * scale
            if r > 1e-9:
                cmm = mm(pos)
                a, b = polar(cmm, r, 0.0), polar(cmm, r, math.pi)
                flush()
                strokes.append((pen, [Arc(a, b, 1.0), Arc(b, a, 1.0)]))
        elif cmd in ("IN", "DF"):
            flush()
            pen_down, absolute = False, True
            if cmd == "IN":
                units.reset()
                fx, fy, ox, oy = units.factors()
                pos = (0.0, 0.0)
    flush()
    return [(p, Contour(s, len(s) > 1 and math.dist(s[0].a, s[-1].b) < 1e-9)) for p, s in strokes if s]


def parse_hpgl(text: str, scale: float = PLU, report: ImportReport | None = None) -> list[Contour]:
    """Pen-down strokes of an HPGL program as contours (millimetres)."""
    return [c for _p, c in parse_hpgl_pens(text, scale, report)]


def close_gaps(contours: list[Contour], gap: float) -> int:
    """Closes the open contours whose ends are at most ``gap`` apart (and that are much longer than the gap); how many."""
    n = 0
    if gap <= 0:
        return 0
    for c in contours:
        if c.closed or not c.segs:
            continue
        a, b = c.segs[0].a, c.segs[-1].b
        d = math.dist(a, b)
        if d <= gap and c.length() > 20 * max(d, 1e-6):
            if d > 1e-9:
                c.segs.append(Line(b, a))
            c.closed = True
            c._memo = None
            n += 1
    return n


def import_hpgl(path: str | Path, project: Project, sheet: Sheet, layer_id: str | None = None,
                join_tolerance: float = 0.05, scale: float = 1.0, report: ImportReport | None = None,
                keep_layers: bool = True, close: float = 0.5, **_) -> list[VectorObject]:
    text = Path(path).read_bytes().decode("latin-1")
    strokes = parse_hpgl_pens(text, PLU * scale, report)
    lid = layer_id or project.layers[0].id
    pens = sorted({p for p, _c in strokes})
    by_pen = keep_layers and len(pens) > 1
    objs: list[VectorObject] = []
    closed = 0
    for pen in pens:
        cs = [c for p, c in strokes if p == pen]
        cs = vectorops.join(cs, join_tolerance) if join_tolerance > 0 else cs
        closed += close_gaps(cs, close)
        target = lid
        if by_pen:
            from ..i18n import tr                   # (the name of a layer is not translated when it is shown)
            name = tr("Pen {0}").format(pen)
            target = project.ensure_layer(name, PEN_COLORS[(pen - 1) % len(PEN_COLORS)] if pen > 0 else None).id
        objs.extend(VectorObject([c], target) for c in cs)
    from .cdr import _onto_sheet
    _onto_sheet(objs, (sheet.width, sheet.height))
    sheet.vectors.extend(objs)
    if report is not None:
        report.read["stroke"] += len(objs)
        if closed:
            report.notes.append(f"{closed} outline(s) closed across a gap of up to {close:g} mm.")
    return objs


# -- export ---------------------------------------------------------------------------------------------------------
def _pen_numbers(project: Project, objs: list[VectorObject], pens: str) -> dict[str, int]:
    if pens != "layers":
        return {o.layer_id: 1 for o in objs}
    used = [l.id for l in project.layers if any(o.layer_id == l.id for o in objs)]
    return {lid: i + 1 for i, lid in enumerate(used)}


def export_plt(path: str | Path, project: Project, sheet: Sheet, objects: list[VectorObject] | None = None,
               pens: str = "layers", curves: str = "lines", tolerance: float = 0.025, origin: str = "sheet",
               separator: str = "space") -> None:
    """The vectors (all of the sheet, or ``objects``) as an HPGL program in the form CorelDRAW writes."""
    objs = [o for o in (objects if objects is not None else sheet.vectors) if o.contours and o.picture is None]
    pen_of = _pen_numbers(project, objs, pens)
    sep = "," if separator == "comma" else " "
    dx = dy = 0.0
    if origin == "drawing" and objs:
        from ..core.geom import BBox
        bb = BBox()
        for o in objs:
            bb = bb.union(o.bbox())
        if not bb.empty:
            dx, dy = -bb.xmin, -bb.ymin
    tol = max(1e-4, float(tolerance))
    npens = max(pen_of.values(), default=1)
    head = ["IN;"] + [f"VS32,{i};" for i in range(1, max(8, npens) + 1)] + ["WU0;"] + \
        [f"PW0.350,{i};" for i in range(1, max(8, npens) + 1)] + ["LT;"]
    out = list(head)

    def unit(p) -> tuple[int, int]:
        return (int(round((p[0] + dx) / PLU)), int(round((p[1] + dy) / PLU)))

    for o in objs:
        pen = pen_of.get(o.layer_id, 1)
        for c in o.contours:
            if not c.segs:
                continue
            out.append(f"SP{pen};")
            start = unit(c.segs[0].a)
            out.append(f"PU{start[0]}{sep}{start[1]};")
            last = start
            down = False
            for s in c.segs:
                if curves == "arcs" and isinstance(s, Arc) and abs(s.bulge) > 1e-9:
                    if not down:                     # (an arc is drawn with the pen as it is: down first)
                        out.append("PD;")
                        down = True
                    cx, cy = s.center
                    sweep = math.degrees(s.sweep)
                    ctr = unit((cx, cy))
                    out.append(f"AA{ctr[0]}{sep}{ctr[1]}{sep}{sweep:.3f};")
                    last = unit(s.b)
                    continue
                for p in s.flatten(tol):
                    q = unit(p)
                    if q != last:
                        out.append(f"PD{q[0]}{sep}{q[1]};")
                        last = q
                        down = True
            if c.closed and last != start:
                out.append(f"PD{start[0]}{sep}{start[1]};")
    out.append("SP0;")
    Path(path).write_bytes(("\r\n".join(out)).encode("ascii"))
