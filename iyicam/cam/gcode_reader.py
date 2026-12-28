"""Read G-code back into toolpaths (backplot / simulation of existing files)."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from ..core.tooling import Tool
from .moves import ArcMove, DrillCycle, Dwell, Feed, Rapid, Toolpath

_WORD = re.compile(r"([A-Z])\s*([-+]?(?:\d+\.?\d*|\.\d+))")


_CLEAR = 10.0                                       # (mm over the material: the height taken when the file has not said one yet)


@dataclass
class ReadOptions:
    x_offset: float = 0.0   # added to X/Y after unit conversion (output origin -> sheet coordinates)
    y_offset: float = 0.0
    z_offset: float = 0.0   # subtracted from Z (e.g. the thickness when Z zero is at the bottom)
    tools: dict[int, Tool] = field(default_factory=dict)
    default_tool: Tool | None = None


def _strip(line: str) -> str:
    if "(" in line:                      # (a comment may hold parentheses, and may be left open: no words are read out of it)
        out, depth = [], 0
        for ch in line:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(0, depth - 1)
            elif not depth:
                out.append(ch)
        line = "".join(out)
    return line.split(";", 1)[0].strip().upper()


_TOOLS_LINE = re.compile(r"^\W*TOOLS\W+(T\d+ .*)$", re.I | re.M)
_TOOL_SIZE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:mm|x\s*\d)", re.I)


def _named_size(name: str) -> float:
    """The diameter the name of a file says, 0 when none: ``001d40-cut.tap`` 4.0 (tenths, after a number with zeros before it),
    ``1d4_Profile.tap`` 4, ``1d10_Profile.tap`` 10, ``003-cut--DIA3MM.tap`` 3."""
    name = re.split(r"[\\/]", name)[-1]
    if m := re.match(r"(\d+) ?d(\d+)(?!\d)", name, re.I):
        return int(m[2]) / (10.0 if m[1][0] == "0" and len(m[2]) > 1 else 1.0)
    m = re.search(r"DIA(\d+(?:\.\d+)?)MM", name, re.I)
    return float(m[1]) if m else 0.0


def file_tools(text: str, library, used=(), name: str = "") -> dict[int, Tool]:
    """The tools a file was made with, by number, out of the tool ``library``. On a machine without a tool changer many tools
    have the same number: the one the file names in its heading (as iyiCAM writes it) is taken, else the one the project uses
    (``used``: tools of its toolpaths, those of the open sheet first), else the first of the library. A file with no such
    heading may say the diameter in its ``name``."""
    def key(s: str) -> str:
        return re.sub(r"[\s()\[\]]+", " ", s).strip().lower()

    out: dict[int, Tool] = {}
    for t in list(used) + list(library):
        out.setdefault(t.number, t)
    m = _TOOLS_LINE.search(text[:5000])
    size = 0.0 if m else _named_size(name)
    if size > 0:
        numbers = {int(n) for n in re.findall(r"T0*(\d+)", "\n".join(map(_strip, text.splitlines())))} or {1}
        if len(numbers) == 1:                      # (one tool in the file: the one its name is about)
            n = numbers.pop()
            same = [t for t in list(used) + list(library) if t.number == n and not t.is_tapered]
            out[n] = next((t for t in same if abs(t.diameter - size) < 1e-6), None) or \
                Tool(name=f"End Mill {size:g} mm", diameter=size, number=n)
    named: dict[int, list[str]] = {}
    for n, name in re.findall(r"T(\d+) (.*?)(?=, T\d+ |$)", m[1]) if m else []:
        named.setdefault(int(n), []).append(key(name.split(" YMAX")[0]))
    for n, names in named.items():
        if len(names) > 1:                         # (two tools of one number in the file: the heading does not say which is when)
            continue
        same = [t for t in list(used) + list(library) if t.number == n]
        found = next((t for t in same if names[0] in (key(t.label), key(t.name))), None)
        if found is None and (says := _TOOL_SIZE.search(names[0])):      # (not in the library any more: its size is in the name)
            d = float(says[1].replace(",", "."))
            found = next((t for t in same if abs(t.diameter - d) < 1e-6), None)
            if found is None and d > 0:
                found = Tool(name=name_of(m[1], n), diameter=d, number=n)
        if found is not None:
            out[n] = found
    return out


def name_of(tools: str, number: int) -> str:
    m = re.search(rf"T{number} (.*?)(?=, T\d+ |$)", tools)
    return m[1].strip(" )\r") if m else ""


# other canned cycles that go down to Z at X Y: drawn as a hole (73 with pecks)
_HOLES = {73: 83, 76: 82, 85: 81, 86: 82, 87: 82, 88: 82, 89: 82}
_NO_MOVE = {10, 28, 30, 52, 53, 92}               # (machine coordinates and offsets: not a place on the sheet)


def read_gcode(text: str, opt: ReadOptions | None = None) -> list[Toolpath]:
    """Interpret G0/G1/G2/G3 (IJK or R), G17, G20/G21, G90/G91, G90.1/G91.1, G81-G83, G4, T/M6."""
    opt = opt or ReadOptions()
    k = 1.0
    absolute, ijk_inc = True, True
    motion = 0
    feed = 1000.0
    pos = [None, None, None]
    out: list[Toolpath] = []
    cycle = None  # (code, z, r, q, p)
    tool = opt.default_tool or Tool()
    waits = None                                   # (a tool called before its change: Fanuc programs call the next one early)
    changes = any(re.search(r"M\s*0?6(?![\d.])", _strip(ln)) for ln in text.splitlines())

    def cur() -> Toolpath:
        if not out or out[-1].tool is not tool:
            out.append(Toolpath(f"T{tool.number} {tool.name}", tool, [], "gcode"))
        return out[-1]

    def sheet(x, y, z):
        return (x * k + opt.x_offset, y * k + opt.y_offset, z * k - opt.z_offset)

    for raw in text.splitlines():
        line = _strip(raw)
        if not line or line.startswith("%") or line.startswith("O"):
            continue
        words: list[tuple[str, float]] = [(a, float(b)) for a, b in _WORD.findall(line)]
        gs = [v for a, v in words if a == "G"]
        ms = [v for a, v in words if a == "M"]
        vals = {a: v for a, v in words if a != "G"}
        for g in gs:
            if g in (0, 1, 2, 3):
                motion = int(g)
                cycle = None
            elif g == 20:
                k = 25.4
            elif g == 21:
                k = 1.0
            elif g == 90:
                absolute = True
            elif g == 91:
                absolute = False
            elif abs(g - 90.1) < 1e-6:
                ijk_inc = False
            elif abs(g - 91.1) < 1e-6:
                ijk_inc = True
            elif g == 80:
                cycle = None
            elif g in (81, 82, 83) or g in _HOLES:
                cycle = (_HOLES.get(int(g), int(g)), None, None, 0.0, 0.0)
            elif g == 4:
                p = vals.get("P", vals.get("X", 0.0))
                cur().moves.append(Dwell(p / 1000.0 if p > 100 else p))
        if "T" in vals:
            waits = int(vals["T"])
        if waits is not None and (6 in ms or not changes):
            src = opt.tools.get(waits) or opt.default_tool
            tool = src.copy() if src is not None else Tool()
            tool.number, waits = waits, None
        if "F" in vals:
            feed = vals["F"] * k
        if _NO_MOVE.intersection(gs):
            if 28 in gs or 30 in gs or 53 in gs:
                pos[2] = None                      # (the height after it is the machine's)
            continue
        if 4 in gs and not any(g in (0, 1, 2, 3) for g in gs):
            continue                               # (G4 X1.5: X is the time)
        has_xyz = any(a in vals for a in "XYZ")
        if cycle is not None and (has_xyz or "R" in vals):
            code, cz, cr, cq, cp = cycle
            cz = vals.get("Z", cz)
            cr = vals.get("R", cr)
            cq = vals.get("Q", cq)
            cp = vals.get("P", cp)
            cycle = (code, cz, cr, cq, cp)
            x = vals.get("X", pos[0] / k if pos[0] is not None else 0.0)
            y = vals.get("Y", pos[1] / k if pos[1] is not None else 0.0)
            if cz is not None and cr is not None:
                sx, sy, sz = sheet(x, y, cz)
                rz = sheet(0, 0, cr)[2]
                cur().moves.append(DrillCycle(sx, sy, sz, rz, feed, cq * k if code == 83 else 0.0,
                                              cp / 1000.0 if cp > 100 else cp))
            pos[0], pos[1] = x * k, y * k
            continue
        if not has_xyz and not (motion in (2, 3) and any(a in vals for a in "IJR")):
            continue
        tgt = []
        for i, a in enumerate("XYZ"):
            base = pos[i] / k if pos[i] is not None else 0.0
            if a in vals:
                tgt.append(vals[a] if absolute else base + vals[a])
            else:
                tgt.append(base if pos[i] is not None else None)
        if None in tgt:  # unknown start position: take what we have
            tgt = [t if t is not None else (_CLEAR + opt.z_offset) / k if i == 2 else 0.0 for i, t in enumerate(tgt)]
        x, y, z = tgt
        sx, sy, sz = sheet(x, y, z)
        tp = cur()
        if motion == 0:
            tp.moves.append(Rapid(sx, sy, sz))
        elif motion == 1:
            tp.moves.append(Feed(sx, sy, sz, feed))
        else:
            px, py = (pos[0] / k, pos[1] / k) if pos[0] is not None else (x, y)
            if "R" in vals:
                r = vals["R"]
                d = math.hypot(x - px, y - py)
                if d < 1e-12 or abs(r) < d / 2 - max(1e-3, abs(r) * 1e-4):
                    tp.moves.append(Feed(sx, sy, sz, feed))
                    pos = [x * k, y * k, z * k]
                    continue
                h = math.sqrt(max(0.0, r * r - d * d / 4))
                mx, my = (px + x) / 2, (py + y) / 2
                ux, uy = -(y - py) / d, (x - px) / d  # left normal of the chord
                # the centre is on the right of the chord for G2 with R > 0 (minor arc)
                side = -1 if motion == 2 else 1
                if r < 0:
                    side = -side
                cx, cy = mx + side * ux * h, my + side * uy * h
            else:
                i_, j_ = vals.get("I", 0.0), vals.get("J", 0.0)
                cx, cy = (px + i_, py + j_) if ijk_inc else (i_, j_)
            ccx, ccy, _ = sheet(cx, cy, 0)
            tp.moves.append(ArcMove(sx, sy, sz, ccx, ccy, motion == 2, feed))
        pos = [x * k, y * k, z * k]
    return [tp for tp in out if tp.moves]
