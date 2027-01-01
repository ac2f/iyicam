"""Template driven post-processor engine.

A post-processor is described by *options* (number formats, arc handling,
modal behaviour, line numbers, ...) and text *blocks* (header, tool change,
move templates, footer).  Definitions are usually TOML files (see
``iyicam/post/builtin``); Python subclasses can override any hook for
controller specific logic.

Move templates use word placeholders that expand to ``<letter><number>`` or to
nothing when the value is modal and unchanged::

    linear = "{N}{G}{X}{Y}{Z}{F}"    ->  G1X10.5Y3F2000

Every block can also use the job / tool variables documented in
``docs/postprocessors.md``.
"""
from __future__ import annotations

import copy
import functools
import datetime as _dt
import math
import re
import string
import threading
from dataclasses import dataclass, field
from typing import Any

from ..cam.moves import (ArcMove, Comment, DrillCycle, Dwell, Feed, PathStats, Rapid, Toolpath, arc_sweep,
                         drill_expand, format_time)
from ..core.document import Project, Sheet

DEFAULT_OPTIONS: dict[str, Any] = {
    "units": "mm",               # mm | inch
    "line_ending": "lf",         # lf | crlf
    "decimals": 3,
    "feed_decimals": 0,
    "trailing_zeros": False,
    "leading_zero": True,
    "integer_point": False,      # write "10." instead of "10" (Fanuc style)
    "g_leading_zero": False,     # G00/G01 instead of G0/G1
    "arcs": "ijk",               # ijk | r | none
    "safe_arcs": True,           # arcs written as short straight lines: nothing for the controller to read wrong (pausing in
                                 # the middle of an arc and going on, an IJ mode lost by a reset ...); off: G2 / G3 as "arcs" says
    "arc_mode_each": True,       # with G2 / G3 and I J: the IJ mode (G91.1 / G90.1) on every arc line, not only at the start
    "ijk": "incremental",        # incremental | absolute
    "arc_max_sweep": 180.0,      # degrees, larger arcs are split
    "arc_min_radius": 0.01,
    "arc_max_radius": 5000.0,
    "arc_tolerance": 0.005,      # used when arcs are converted into lines
    "helical": True,             # allow G2/G3 with a Z change
    "arc_xy_always": True,       # always write X and Y on arc moves
    "modal_coords": True,
    "modal_motion": True,
    "modal_feed": True,
    "rapid_z_first": True,       # split diagonal rapids so the tool never dives sideways
    "start_from_home": True,     # the first rapid of a file travels at the home Z (the header went there), then goes down
    "first_stop_safe_z": False,  # on that first way down: stop at the safe Z first (off: straight down to where the cut begins)
    "line_numbers": False,
    "line_number_start": 10,
    "line_number_step": 10,
    "line_number_max": 99999,
    "line_number_space": True,   # "N10 G1X.." vs "N10G1X.."
    "comments": True,
    "uppercase": True,
    "drill_cycles": False,       # canned cycles G81/G83 instead of expanded moves
    "dwell_units": "s",          # s | ms
    "tool_change_first": True,
    "max_spindle": 0,            # 0 = no limit
    "split_by_tool": False,      # one file per tool (single spindle machines)
    "rotary_letter": "A",        # angle word when the material is wrapped around a rotary axis
    "rotary_feed": "inverse_time",  # inverse_time (G93) | degrees (degrees count as units) | plain
}

DEFAULT_BLOCKS: dict[str, str] = {
    "header": "%\n({file_name})\n{unit_code} G90 G17",
    "first_tool_change": "",
    "tool_change": "M5\nT{tool_number} M6\nS{spindle_speed} {spindle_dir_code}",
    "toolpath_start": "({toolpath_name})",
    "path_mode": "{path_code}",
    "corner_stop": "G61",
    "corner_go": "G64",
    "toolpath_end": "",
    "rapid": "{G} {X} {Y} {Z}",
    "linear": "{G} {X} {Y} {Z} {F}",
    "arc": "{G} {X} {Y} {Z} {I} {J} {F}",
    "arc_r": "{G} {X} {Y} {Z} {R} {F}",
    "drill": "G98 G81 {X} {Y} {Z} {R} {F}",
    "drill_peck": "G98 G83 {X} {Y} {Z} {R} {Q} {F}",
    "drill_dwell": "G98 G82 {X} {Y} {Z} {R} {P} {F}",
    "drill_next": "{X} {Y}",
    "drill_end": "G80",
    "dwell": "G4 P{dwell}",
    "comment": "({text})",
    "footer": "M5\nG0 Z{safe_z}\nG0 X{home_x} Y{home_y}\nM30\n%",
    "inverse_time_on": "G93",
    "inverse_time_off": "G94",
}

def check_arcs(lines: list[str], absolute: bool = False, radius_words: bool = False, step: float = 1e-4) -> str:
    """The first arc of ``lines`` (G-code as written, XY plane) that a controller would cut elsewhere than meant: its centre
    not as far from the end as from the start, or its end on its start (a full circle). ``""`` when every arc is right."""
    x = y = None
    mode = None
    tol = max(10 * step, 0.002)
    for ln in lines:
        body = re.sub(r"\(.*?\)|;.*$", "", ln).upper()
        for g in re.findall(r"G\s*0*(\d+)(?![\d.])", body):
            if g in ("0", "1", "2", "3"):
                mode = int(g)
        w = {m.group(1): float(m.group(2)) for m in re.finditer(r"([XYIJR])\s*(-?\d*\.?\d+)", body)}
        if not ("X" in w or "Y" in w):
            continue
        nx, ny = w.get("X", x), w.get("Y", y)
        if mode in (2, 3) and x is not None and not radius_words and ("I" in w or "J" in w):
            cx, cy = (w.get("I", 0.0), w.get("J", 0.0)) if absolute else (x + w.get("I", 0.0), y + w.get("J", 0.0))
            r0, r1 = math.hypot(x - cx, y - cy), math.hypot(nx - cx, ny - cy)
            if abs(r0 - r1) > tol:
                return f"'{ln}': radius {r0:.4f} at the start, {r1:.4f} at the end"
            if math.hypot(nx - x, ny - y) < step / 2:
                return f"'{ln}': it ends where it starts, a full circle"
        x, y = nx, ny
    return ""


def _drop_spindle_stop(text: str) -> str:
    """A block without its lines that only stop the spindle (``M5`` / ``M05``, with or without a comment)."""
    return "\n".join(ln for ln in text.split("\n")
                     if not re.fullmatch(r"\s*M0?5\s*(\(.*\)|;.*)?\s*", ln, re.I))


OPTION_CHOICES: dict[str, tuple[str, ...]] = {
    "units": ("mm", "inch"), "line_ending": ("lf", "crlf"), "arcs": ("ijk", "r", "none"),
    "ijk": ("incremental", "absolute"), "dwell_units": ("s", "ms"),
    "rotary_feed": ("inverse_time", "degrees", "plain"),
}


def checked_options(given: dict) -> dict:
    """The options of a post definition, each of the kind the engine expects (numbers as numbers, ...).

    A post that says ``decimals = "many"`` is refused here, with a message naming the option, instead of
    failing with a TypeError in the middle of writing the G-code."""
    if not isinstance(given, dict):
        raise ValueError("[options] must be a table")
    out = dict(given)
    for key, value in given.items():
        default = DEFAULT_OPTIONS.get(key)
        if default is None:
            continue                                  # an option of a plugin or a later version
        if isinstance(default, bool):
            ok = isinstance(value, bool)
        elif isinstance(default, int):
            ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) \
                and float(value).is_integer()
            if ok:
                out[key] = int(value)
        elif isinstance(default, float):
            ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        else:
            ok = isinstance(value, str) and (key not in OPTION_CHOICES or value in OPTION_CHOICES[key])
        if not ok:
            if isinstance(default, str) and key in OPTION_CHOICES:
                want = "one of " + ", ".join(OPTION_CHOICES[key])
            else:
                want = ("true or false" if isinstance(default, bool) else "a whole number" if isinstance(default, int)
                        else "a number" if isinstance(default, float) else "text")
            raise ValueError(f"option {key} must be {want}, not {value!r}")
    return out


ORIGINS = {
    "bottom_left": (0.0, 0.0), "bottom_center": (0.5, 0.0), "bottom_right": (1.0, 0.0),
    "center_left": (0.0, 0.5), "center": (0.5, 0.5), "center_right": (1.0, 0.5),
    "top_left": (0.0, 1.0), "top_center": (0.5, 1.0), "top_right": (1.0, 1.0),
}


def tool_kind(t) -> tuple:
    """What makes one tool in the machine: two toolpaths with the same are cut with the same tool."""
    return t.type, t.diameter, t.angle if t.is_tapered else 0, t.tip_diameter, t.corner_radius


def one_tool(a, b) -> bool:
    """Whether two toolpaths go in one file when every tool has a file of its own (where tools are changed by hand they often
    all have one number)."""
    return a.number == b.number and tool_kind(a) == tool_kind(b)


@dataclass
class PostJob:
    toolpaths: list[Toolpath]
    project: Project
    sheet: Sheet
    file_name: str = "output"
    program_number: int = 1000
    extra: dict = field(default_factory=dict)  # additional template variables


class _Vars(dict):
    """Format mapping that reports unknown placeholders clearly."""

    def __missing__(self, key):
        raise KeyError(f"unknown post variable {{{key}}}")


#: the variables that hold text somebody typed (see PostProcessor.block)
_TEXT_VARS = {"file_name", "project_name", "sheet_name", "post_name", "tool_name", "toolpath_name", "tools", "text"}


_BLANKS = re.compile(r"[ \t]+")
_LINE_BREAKS = re.compile(r"[\r\n]+")


@functools.lru_cache(maxsize=512)
def _plain_text(v: str) -> str:
    """Text somebody typed, as it may stand in a comment: on one line, its brackets square."""
    return _LINE_BREAKS.sub(" ", v).replace("(", "[").replace(")", "]")


@functools.lru_cache(maxsize=1024)
def _parsed(tpl: str):
    """The pieces of a block, ``((text, name, format), ...)``, read once (a block is written for every move of a job: reading
    it again each time was most of the time a G-code took); None when it uses what only ``str.format`` does (an index, an
    attribute, a nested field, a conversion)."""
    out = []
    for text, name, spec, conv in string.Formatter().parse(tpl):
        if name is not None and (conv or not name or any(ch in name for ch in ".[") or "{" in (spec or "")):
            return None
        out.append((text, name, spec or ""))
    return tuple(out)


def _render(tpl: str, variables: dict) -> str:
    """``tpl.format(**variables)``, quicker; an unknown variable is reported as such."""
    parts = _parsed(tpl)
    if parts is None:
        return string.Formatter().vformat(tpl, (), _Vars(variables))
    out = []
    for text, name, spec in parts:
        out.append(text)
        if name is not None:
            try:
                v = variables[name]
            except KeyError:
                raise KeyError(f"unknown post variable {{{name}}}") from None
            out.append(format(v, spec))
    return "".join(out)


class PostProcessor:
    """Template based post-processor.  Subclass and override hooks for custom logic."""

    def __init__(self, definition: dict | None = None, path=None):
        d = copy.deepcopy(definition or {})
        self.path = path
        self._lock = threading.RLock()
        self.id = d.get("id", "custom")
        self.name = d.get("name", self.id)
        self.description = d.get("description", "")
        self.extension = d.get("extension", "nc").lstrip(".")
        self.options = {**DEFAULT_OPTIONS, **checked_options(d.get("options", {}))}
        blocks = d.get("blocks", {})
        if not isinstance(blocks, dict) or not all(isinstance(t, str) for t in blocks.values()):
            raise ValueError("every entry of [blocks] must be text")
        self.blocks = {**DEFAULT_BLOCKS, **blocks}
        self.definition = d

    # -- public API -----------------------------------------------------------------
    def generate(self, job: PostJob) -> str:
        return self._generate(job, job.toolpaths)

    def generate_files(self, job: PostJob) -> list[tuple[str, str]]:
        """``[(file suffix, text)]``; several files when ``split_by_tool`` is set. A post keeps its working state in itself, so
        two jobs at once (threads of the service) take turns."""
        with self._lock:
            return self._generate_files(job)

    def _generate_files(self, job: PostJob) -> list[tuple[str, str]]:
        if not self.options["split_by_tool"]:
            return [("", self.generate(job))]
        groups: list[list[Toolpath]] = []
        for tp in job.toolpaths:
            if groups and one_tool(groups[-1][-1].tool, tp.tool):
                groups[-1].append(tp)
            else:
                groups.append([tp])
        files = []
        for i, g in enumerate(groups):
            suffix = f"_{i + 1}_T{g[0].tool.number}"
            files.append((suffix, self._generate(job, g)))
        return files

    # -- coordinate handling ---------------------------------------------------------
    def _setup(self, job: PostJob) -> None:
        m = job.project.material
        fx, fy = ORIGINS.get(m.xy_origin, (0.0, 0.0))
        self._ox = fx * job.sheet.width
        self._oy = fy * job.sheet.height
        thick = job.project.sheet_thickness(job.sheet)
        self._oz = thick if m.z_zero == "bottom" else 0.0
        self._k = 1.0 / 25.4 if self.options["units"] == "inch" else 1.0
        self._home_z = m.home[2]
        self._rotary = m.rotary and m.rotary_diameter > 0
        self._circ = math.pi * m.rotary_diameter
        self._yl = self.options["rotary_letter"] if self._rotary else "Y"
        self._inverse = self._rotary and self.options["rotary_feed"] == "inverse_time"

    def tx(self, x: float) -> float:
        return (x - self._ox) * self._k

    def ty(self, y: float) -> float:
        """Output Y, or the angle in degrees when the sheet is wrapped around a rotary axis."""
        if self._rotary:
            return (y - self._oy) / self._circ * 360.0
        return (y - self._oy) * self._k

    def tz(self, z: float) -> float:
        return (z + self._oz) * self._k

    # -- number formatting -----------------------------------------------------------
    def fmt(self, v: float, decimals: int | None = None, coord: bool = True) -> str:
        o = self.options
        d = o["decimals"] if decimals is None else decimals
        if -1.0 < v < 1.0 and abs(v) < 0.5 * 10 ** (-d):
            v = 0.0
        s = "%.*f" % (d, v)
        if not o["trailing_zeros"] and "." in s:
            s = s.rstrip("0").rstrip(".")
        if s in ("-0", "-0."):
            s = "0"
        if coord and o["integer_point"] and "." not in s:
            s += "."
        if not o["leading_zero"]:
            if s.startswith("0.") and len(s) > 2:
                s = s[1:]
            elif s.startswith("-0.") and len(s) > 3:
                s = "-" + s[2:]
        return s

    def fmt_feed(self, f: float) -> str:
        # an inch is 25.4 mm: one more decimal keeps inch feeds as close as whole mm/min (F39.4, not F39)
        d = self.options["feed_decimals"] + (1 if self._k != 1.0 else 0)
        return self.fmt(f * self._k, d, coord=False)

    def gcode(self, n: int) -> str:
        return f"G{n:02d}" if self.options["g_leading_zero"] else f"G{n}"

    # -- generation -------------------------------------------------------------------
    def _generate(self, job: PostJob, toolpaths: list[Toolpath]) -> str:
        self._setup(job)
        self.lines: list[str] = []
        self._ready: dict[str, tuple | None] = {}
        self._z_text = self._f_text = (None, "")
        self._own_blocks = type(self).block is PostProcessor.block and type(self)._block_text is PostProcessor._block_text \
            and type(self).emit is PostProcessor.emit
        self._last: dict[str, str | None] = {"X": None, "Y": None, "Z": None, "F": None, "G": None}
        self._pos: list[float] | None = None
        self._travel_z: float | None = None
        self._approach_z: float | None = None
        self._cycle: DrillCycle | None = None
        self._cycle_z0 = 0.0
        self._pending: Rapid | None = None
        stats = PathStats()
        for tp in toolpaths:
            stats = stats.merge(tp.stats(job.project.machine_for(tp)))
        base = self.job_vars(job, toolpaths, stats)
        self.block("header", base)
        if base.get("path_code") and not re.search(r"\bG6[14]\b", self.blocks.get("header", ""), re.I):
            self.block("path_mode", base)              # (how the machine takes corners: G64 straight through, G61 a stop at each)
        if self._inverse:
            self.block("inverse_time_on", base)
        prev_tool = None
        self._scanned, self._mode_word, self._track = 0, "", None
        for i, tp in enumerate(toolpaths):
            tv = {**base, **self.tool_vars(tp, prev_tool, job)}
            if prev_tool is None:
                if self.options["tool_change_first"]:
                    if self.blocks.get("first_tool_change"):
                        self.block("first_tool_change", tv)
                    else:                                    # (the spindle does not turn yet: no spindle stop before the first tool)
                        self._block_text(_drop_spindle_stop(self.blocks.get("tool_change") or ""), tv)
            elif prev_tool.number != tp.tool.number:
                self.block("tool_change", tv)
            else:
                self.block("tool_same", tv)
                self._same_tool(prev_tool, tp.tool, tv)
            self.block("toolpath_start", tv)
            if prev_tool is None:
                self._travel_z = self._written_z()
            # the first move of a toolpath always writes every coordinate
            self._last.update({"X": None, self._yl: None, "Z": None, "G": None})
            moves = tp.moves if i or not self._straight_down() else self._first_approach(tp.moves)
            codes = self._corner_codes(job, tp, tv)
            self._track = [] if codes else None
            for m in moves:
                self.move(m, tv)
            self._end_cycle(tv)
            if codes:
                self._stop_at_corners(*codes)
            self._scanned = len(self.lines)
            self.block("toolpath_end", tv)
            prev_tool = tp.tool
        if self._inverse:
            self.block("inverse_time_off", base)
        self.block("footer", base)
        if not self.options["safe_arcs"] and self.options["arcs"] != "none" and not self._rotary:
            bad = check_arcs(self.lines, self.options["ijk"] == "absolute", self.options["arcs"] == "r",
                             10 ** -self.options["decimals"])
            if bad:
                # (a file the controller would read as a circle somewhere else is never written)
                raise ValueError("G-code not written: an arc would not be cut where it is drawn (" + bad + "). "
                                 "Turn on \"Arcs as short straight lines\" in the post.")
        lines = self.finalize(self.lines, job)
        text = self._join(lines)
        from ..core.registry import REGISTRY
        for _, flt in REGISTRY.gcode_filters:
            text = flt(text, job, self)
        return text

    # -- a stop at the corners (cam/corners.py) ------------------------------------------
    _MODE = re.compile(r"(?<![A-Z\d])G(61(?:\.1)?|64)(?![\d.])((?:\s*[PQ]\s*\d*\.?\d+)*)", re.I)

    def _corner_codes(self, job: PostJob, tp: Toolpath, tv: dict) -> tuple[list[str], list[str]] | None:
        """The lines before a move that ends in a corner and before the one after it, for a toolpath that stops at its corners;
        ``None`` for the others, and in a file that stops at the end of every line already."""
        for ln in self.lines[self._scanned:]:            # (what the start of the file and the tool change set)
            for m in self._MODE.finditer(re.sub(r"\(.*?\)|;.*$", "", ln)):
                self._mode_word = " ".join(m.group(0).split()).upper()
        self._scanned = len(self.lines)
        t = job.project.toolpath(tp.def_id) if tp.def_id else None
        if t is None or not t.corner_stop or self._mode_word.startswith("G61"):
            return None
        kept, out = self.lines, []
        for name in ("corner_stop", "corner_go"):
            self.lines = []
            self.block(name, tv)
            out.append(self.lines)
        self.lines = kept
        if not out[0] or not out[1]:
            raise ValueError(f"G-code not written: the toolpath '{tp.name}' is to stop at its corners, and the post has no code for "
                             "it. Turn that off in the toolpath, or fill in the corner blocks of the post.")
        if out[1] == ["G64"] and self._mode_word:
            out[1] = [self._mode_word]                   # (as the start of the file says it: G64 P0.01)
        return out[0], out[1]

    def _note(self, line: int, x: float, y: float, z: float, arc: tuple | None = None) -> None:
        """A cutting move was written from line ``line`` on, from where the tool is to ``x y z`` (``arc``: its directions)."""
        if self._track is None or len(self.lines) == line:
            return
        if self._pos is None:
            self._track.append((line, len(self.lines), None))
            return
        d = (x - self._pos[0], y - self._pos[1], z - self._pos[2])
        L = math.hypot(*d)
        u = (d[0] / L, d[1] / L, d[2] / L) if L > 1e-12 else (0.0, 0.0, 0.0)
        self._track.append((line, len(self.lines), arc or (L, u, u)))

    def _stop_at_corners(self, stop: list[str], go: list[str]) -> None:
        """Put the lines that make the controller stop at the corners between the moves that were written. Lines are only added:
        every move stays as it was written. The file goes on as it was before when the toolpath is done."""
        from ..cam.corners import corner_stops
        track, self._track = self._track, None
        halt: list[bool] = []
        run: list = []
        for _a, _b, seg in [*track, (0, 0, None)]:
            if seg is not None:
                run.append(seg)
                continue
            halt += corner_stops(run)
            halt.append(False)
            run = []
        out, at, on = [], 0, False
        for (first, _last, _seg), want in zip(track, halt):
            if want != on:
                out += self.lines[at:first] + (stop if want else go)
                at, on = first, want
        if on:
            out += self.lines[at:track[-1][1]] + go
            at = track[-1][1]
        self.lines = out + self.lines[at:]

    def _spindle(self, t) -> tuple:
        rpm = min(t.spindle_speed, self.options["max_spindle"]) if self.options["max_spindle"] else t.spindle_speed
        return int(round(rpm)), "M4" if t.spindle_dir == "ccw" else "M3"

    def _same_tool(self, prev, tool, tv: dict) -> None:
        """The tool stays but this toolpath turns it at another speed, or without the coolant of the one before: said with the
        line the post says it with at a tool change (a post without one leaves it to the person, and so does this)."""
        own = self.blocks.get("tool_same") or ""
        lines = ((self.blocks.get("tool_change") or "") + "\n" + (self.blocks.get("first_tool_change") or "")).split("\n")
        at = next((i for i, ln in enumerate(lines) if "{spindle_speed}" in ln and not self._is_comment(ln.strip())), None)
        if at is not None and "{spindle_speed}" not in own and self._spindle(prev) != self._spindle(tool):
            ln = lines[at]
            if re.search(r"\{tool_number\}|M0*6(?!\d)|(?<![A-Z{])[XYZ]", ln, re.I):       # (it changes the tool too, or moves)
                ln = "S{spindle_speed} {spindle_dir_code}"
            self._block_text(ln, tv)
            if at + 1 < len(lines) and re.match(r"\s*G0?4(?!\d)", lines[at + 1], re.I):
                self._block_text(lines[at + 1], tv)                                     # (the wait until it turns that fast)
        if prev.coolant != tool.coolant and "{coolant_code}" not in own and any("{coolant_code}" in ln for ln in lines):
            self._block_text("{coolant_code}", tv)

    _Z_WORD = re.compile(r"(?<![A-Z])Z\s*(-?\d*\.?\d+)", re.I)

    def _written_z(self) -> float | None:
        """The Z the start of the file (header, first tool) sent the tool to, in the program's own millimetres; ``None``
        when it does not say (then the tool is taken to be at the home Z)."""
        for ln in reversed(self.lines):
            if self._is_comment(ln.strip()):
                continue
            body = re.sub(r"\(.*?\)|;.*$", "", ln)
            if re.search(r"(?<![A-Z\d])G0?[01](?!\d)|(?<![A-Z\d])G(?:43|53)(?!\d)", body, re.I) or re.match(r"\s*Z", body, re.I):
                z = self._Z_WORD.search(body)
                if z and not re.search(r"(?<![A-Z\d])G(?:28|30)(?!\d)", body, re.I):
                    try:
                        return float(z.group(1)) / self._k - self._oz
                    except ValueError:
                        return None
        return None

    def _straight_down(self) -> bool:
        o = self.options
        return bool(o["start_from_home"] and o["rapid_z_first"] and not o["first_stop_safe_z"])

    def _first_approach(self, moves: list) -> list:
        """The moves of the first toolpath of the file without the stops on the way down at its start: the tool goes over at
        the home Z (see ``start_from_home``) and then straight down to where the cut begins, not first to the safe Z."""
        lead = 0
        while lead < len(moves) and isinstance(moves[lead], (Rapid, Comment)):
            lead += 1
        rapids = [m for m in moves[:lead] if isinstance(m, Rapid)]
        if rapids:
            self._approach_z = rapids[0].z         # (the height it would have travelled at: never lower than that)
        keep: list = []
        for k, m in enumerate(rapids):
            nxt = rapids[k + 1] if k + 1 < len(rapids) else None
            if (nxt is not None and abs(nxt.x - m.x) < 1e-9 and abs(nxt.y - m.y) < 1e-9 and nxt.z <= m.z + 1e-9):
                continue          # (straight down again from here: this stop is left out)
            keep.append(m)
        notes = [m for m in moves[:lead] if isinstance(m, Comment)]
        return notes + keep + list(moves[lead:])

    def _join(self, lines: list[str]) -> str:
        eol = "\r\n" if self.options["line_ending"] == "crlf" else "\n"
        return eol.join(lines) + eol

    def finalize(self, lines: list[str], job: PostJob) -> list[str]:
        o = self.options
        out = []
        n = o["line_number_start"]
        for ln in lines:
            if o["uppercase"] and not self._is_comment(ln):
                ln = ln.upper()
            if (o["line_numbers"] and ln and not ln.startswith("%") and not self._is_comment(ln)
                    and not re.match(r"[O:]\d", ln)):          # (the program number line has no N word before it)
                ln = f"N{n}{' ' if o['line_number_space'] else ''}{ln}"
                n += o["line_number_step"]
                if n > o["line_number_max"]:
                    n = o["line_number_start"]
            out.append(ln)
        return out

    def _is_comment(self, ln: str) -> bool:
        return ln.startswith("(") or ln.startswith(";")

    # -- variables ---------------------------------------------------------------------
    def job_vars(self, job: PostJob, toolpaths: list[Toolpath], stats: PathStats) -> dict:
        m = job.project.material
        now = _dt.datetime.now()
        inch = self.options["units"] == "inch"
        v = {
            "file_name": job.file_name, "project_name": job.project.name, "sheet_name": job.sheet.name,
            "date": now.strftime("%Y-%m-%d"), "time": now.strftime("%H:%M"),
            "units": "inch" if inch else "mm", "unit_code": "G20" if inch else "G21",
            "path_code": {"blend": "G64", "exact": "G61"}.get(getattr(m, "corner_mode", ""), ""),
            "program_number": job.program_number, "post_name": self.name,
            "material_thickness": self.fmt(job.project.sheet_thickness(job.sheet) * self._k),
            "sheet_width": self.fmt(job.sheet.width * self._k), "sheet_height": self.fmt(job.sheet.height * self._k),
            # (the highest the toolpaths travel at: the end of the program must not go lower than they did)
            "safe_z": self.fmt(self.tz(max([m.safe_z] + [tp.safe_z for tp in toolpaths]))),
            "home_x": self.fmt(self.tx(m.home[0])), "home_y": self.fmt(self.ty(m.home[1])),
            "home_z": self.fmt(self.tz(m.home[2])),
            "toolpath_count": len(toolpaths), "total_time": format_time(stats.time_s), "N": "",
            "xmin": self.fmt(self.tx(stats.xmin) if math.isfinite(stats.xmin) else 0.0),
            "ymin": self.fmt(self.ty(stats.ymin) if math.isfinite(stats.ymin) else 0.0),
            "xmax": self.fmt(self.tx(stats.xmax) if math.isfinite(stats.xmax) else 0.0),
            "ymax": self.fmt(self.ty(stats.ymax) if math.isfinite(stats.ymax) else 0.0),
            "zmin": self.fmt(self.tz(stats.zmin)),
            "rotary_diameter": self.fmt(m.rotary_diameter * self._k) if m.rotary else "",
            "tools": ", ".join(sorted({f"T{t.tool.number} {t.tool.label}" for t in toolpaths})),
        }
        v.update(job.extra)
        return v

    def tool_vars(self, tp: Toolpath, prev, job: PostJob) -> dict:
        t = tp.tool
        rpm, turn = self._spindle(t)
        codes = {"mist": "M7", "flood": "M8"}
        coolant = codes.get(t.coolant, "")
        # (the toolpath before had it on: it would stay on, unless the tool change of the post stops it itself; M7 and M8 are two
        # valves, one does not close the other)
        stop = "M9" if prev is not None and prev.coolant in codes and prev.coolant != t.coolant and (
            prev.number == t.number or not re.search(r"M0*9(?!\d)", self.blocks.get("tool_change") or "", re.I)) else ""
        st = tp.stats(job.project.machine_for(tp))
        return {
            "tool_number": t.number, "tool_name": t.label, "tool_type": t.type,
            "tool_diameter": self.fmt(t.diameter * self._k), "tool_angle": self.fmt(t.angle, 1, coord=False),
            "spindle_speed": rpm, "spindle_dir_code": turn,
            "coolant_code": "\n".join(c for c in (stop, coolant) if c), "coolant_off": "M9" if coolant else "",
            "prev_tool_number": prev.number if prev else 0,
            "toolpath_name": tp.name, "feed_rate": self.fmt_feed(t.feed_rate), "plunge_rate": self.fmt_feed(t.plunge_rate),
            "toolpath_time": format_time(st.time_s),
        }

    # -- blocks --------------------------------------------------------------------------
    def block(self, name: str, variables: dict) -> None:
        self._block_text(self.blocks.get(name) or "", variables)

    def _move_block(self, name: str, tv: dict, words: dict) -> None:
        """``block(name, {**tv, **words})`` for the moves, of which a job has hundreds of thousands: what is the same for all of
        them is made ready once in a file, and the many variables of ``tv`` are not copied for each."""
        try:
            ready = self._ready[name]
        except KeyError:
            tpl = self._template(self.blocks.get(name) or "") if self._own_blocks else ""
            ready = self._ready[name] = None if not tpl or self._SUM.search(tpl) else _parsed(tpl)
        if ready is None:                          # (an empty block, one with a sum or what only str.format does, a post of its own)
            self.block(name, {**tv, **words})
            return
        out = []
        for text, var, spec in ready:
            if text:
                out.append(text)
            if var is None:
                continue
            v = words.get(var)
            if v is None:
                if var not in tv:
                    raise KeyError(f"unknown post variable {{{var}}}")
                v = tv[var]
                if var in _TEXT_VARS and isinstance(v, str):
                    v = _plain_text(v)
            out.append(v if not spec and type(v) is str else format(v, spec))
        text = "".join(out)
        for ln in text.split("\n") if "\n" in text else (text,):
            if "\t" in ln:
                ln = _BLANKS.sub(" ", ln)
            while "  " in ln:                      # (the words left out leave their blanks: quicker than the pattern)
                ln = ln.replace("  ", " ")
            ln = ln.strip()
            if ln:
                self.lines.append(ln)

    def _template(self, tpl: str) -> str:
        """A block as it is written by this post: without its comments when there are none, with the letter of the rotary axis."""
        key = (tpl, self.options["comments"], self._rotary and self._yl)
        cache = self.__dict__.setdefault("_tpl_cache", {})
        tpl = cache.get(key)
        if tpl is None:                        # (a block is written for every move: made ready once)
            tpl = key[0]
            if not self.options["comments"]:
                tpl = "\n".join(l for l in tpl.split("\n") if not self._is_comment(l.strip()))
            if self._rotary:  # Y positions are angles on a wrapped job
                tpl = re.sub(r"Y(?=\{(?:home_y|ymin|ymax)\})", self._yl, tpl)
            cache[key] = tpl
        return tpl

    def _block_text(self, tpl: str, variables: dict) -> None:
        if not tpl:
            return
        tpl = self._sums(self._template(tpl), variables)
        # names (of the project, a sheet, a toolpath, a tool ...) are text of other people: a line break or a bracket in one of them
        # would end its comment and start G-code of its own
        names = [k for k in _TEXT_VARS if isinstance(variables.get(k), str)]
        if names:
            variables = dict(variables)
            for k in names:
                variables[k] = _plain_text(variables[k])
        text = _render(tpl, variables)
        for ln in text.split("\n"):
            self.emit(ln)

    _SUM = re.compile(r"\{([^{}!:]*[-+*/^()][^{}!:]*)\}")

    def _sums(self, tpl: str, variables: dict) -> str:
        """``{sheet_height + 50}``: a sum of variables and numbers is worked out and written like a coordinate (the decimals
        and the units of the post); it is in the units of the file, as the variables are."""
        if "{" not in tpl or not self._SUM.search(tpl):
            return tpl
        from ..core import calc
        nums = {}
        for k, v in variables.items():
            try:
                nums[k] = float(str(v).replace(",", "."))
            except ValueError:
                pass

        def put(m):
            v = calc.evaluate(m.group(1), nums)
            if v is None:                          # (never a 0 in its place: Z0 is the top of the material)
                raise ValueError(f"{{{m.group(1)}}} cannot be worked out: a name in it is no variable with a number, or it "
                                 "divides by zero")
            return self.fmt(v)
        return self._SUM.sub(put, tpl)

    def emit(self, line: str) -> None:
        ln = _BLANKS.sub(" ", line).strip()
        if ln:
            self.lines.append(ln)

    def comment(self, text: str, variables: dict) -> None:
        if not self.options["comments"]:
            return
        clean = text.replace("(", "[").replace(")", "]") if self.blocks["comment"].lstrip().startswith("(") else text
        self.block("comment", {**variables, "text": clean})

    # -- words ------------------------------------------------------------------------------
    def _word(self, letter: str, value: str, modal: bool) -> str:
        if modal and self._last.get(letter) == value:
            return ""
        self._last[letter] = value
        return f"{letter}{value}"

    def _motion(self, n: int) -> str:
        g = self.gcode(n)
        if self.options["modal_motion"] and self._last["G"] == g:
            return ""
        self._last["G"] = g
        return g

    def _coords(self, x: float, y: float, z: float, force_xy: bool = False) -> dict:
        mc = self.options["modal_coords"]
        if self._z_text[0] != z:                   # (most moves stay at their depth)
            self._z_text = z, self.fmt(self.tz(z))
        return {"X": self._word("X", self.fmt(self.tx(x)), mc and not force_xy),
                "Y": self._word(self._yl, self.fmt(self.ty(y)), mc and not force_xy),
                "Z": self._word("Z", self._z_text[1], mc)}

    def _feed_word(self, f: float) -> str:
        if self._f_text[0] != f:
            self._f_text = f, self.fmt_feed(f)
        return self._word("F", self._f_text[1], self.options["modal_feed"])

    # -- moves ------------------------------------------------------------------------------
    def move(self, m, tv: dict) -> None:
        if isinstance(m, Comment):
            self.comment(m.text, tv)
            return
        if isinstance(m, DrillCycle):
            self.drill(m, tv)
            return
        if self._cycle is not None:
            if isinstance(m, Rapid) and m.z >= self._cycle_z0 - 1e-9:
                # travel at the initial level between canned cycle holes is implied by the
                # next hole; it is only written when the cycle series ends
                self._pending = m
                return
            self._end_cycle(tv)
        if isinstance(m, Dwell):
            d = m.seconds * (1000 if self.options["dwell_units"] == "ms" else 1)
            self.block("dwell", {**tv, "dwell": self.fmt(d, 3, coord=False)})
            return
        if isinstance(m, Rapid):
            self.rapid(m, tv)
        elif isinstance(m, Feed):
            self.linear(m.x, m.y, m.z, m.f, tv)
        elif isinstance(m, ArcMove):
            self.arc(m, tv)

    def rapid(self, m: Rapid, tv: dict) -> None:
        p = self._pos
        top = self._travel_z if getattr(self, "_travel_z", None) is not None else self._home_z
        if getattr(self, "_approach_z", None) is not None:
            top = max(top, self._approach_z)
        if p is None and self.options["start_from_home"] and self.options["rapid_z_first"] and m.z < top - 1e-9:
            # the first move of the file: the tool is where the header left it (the Z it went to, else the home Z: a job that goes
            # home first and then starts): it travels over at that height and goes down last, it does not dive on the way
            self._rapid_line(m.x, m.y, top, tv)
            self._rapid_line(m.x, m.y, m.z, tv)
            return
        if p is not None and self.options["rapid_z_first"]:
            moves_xy = abs(p[0] - m.x) > 1e-9 or abs(p[1] - m.y) > 1e-9
            if moves_xy and m.z > p[2] + 1e-9:
                self._rapid_line(p[0], p[1], m.z, tv)
            elif moves_xy and m.z < p[2] - 1e-9:
                self._rapid_line(m.x, m.y, p[2], tv)
        self._rapid_line(m.x, m.y, m.z, tv)

    def _rapid_line(self, x: float, y: float, z: float, tv: dict) -> None:
        w = self._coords(x, y, z)
        if not (w["X"] or w["Y"] or w["Z"]):
            self._pos = [x, y, z]
            return
        if self._track is not None:
            self._track.append((len(self.lines), 0, None))
        w["G"], w["N"] = self._motion(0), ""
        self._move_block("rapid", tv, w)
        self._pos = [x, y, z]

    def linear(self, x: float, y: float, z: float, f: float, tv: dict) -> None:
        w = self._coords(x, y, z)
        if not (w["X"] or w["Y"] or w["Z"]):
            self._pos = [x, y, z]
            return
        fw = self._rotary_feed(x, y, z, f) if self._rotary and self._pos is not None else self._feed_word(f)
        line = len(self.lines)
        w["G"], w["F"], w["N"] = self._motion(1), fw, ""
        self._move_block("linear", tv, w)
        self._note(line, x, y, z)
        self._pos = [x, y, z]

    def _rotary_feed(self, x: float, y: float, z: float, f: float) -> str:
        """Feed word that keeps the surface speed of a wrapped move at ``f``."""
        px, py, pz = self._pos
        flat = math.dist((px, py, pz), (x, y, z))
        mode = self.options["rotary_feed"]
        if flat < 1e-9 or mode == "plain":
            return self._feed_word(f)
        if mode == "inverse_time":  # F = 1 / minutes, required on every line
            self._last["F"] = None
            return "F" + self.fmt(f / flat, 3, coord=False)
        # degrees: the controller counts degrees like length units along the move
        out = math.hypot((x - px) * self._k, self.ty(y) - self.ty(py), (z - pz) * self._k)
        return self._word("F", self.fmt(f * out / flat, self.options["feed_decimals"], coord=False),
                          self.options["modal_feed"])

    def arc(self, m: ArcMove, tv: dict) -> None:
        o = self.options
        if self._pos is None:
            self.linear(m.x, m.y, m.z, m.f, tv)
            return
        sx, sy, sz = self._pos
        r = math.hypot(sx - m.cx, sy - m.cy)
        sweep = arc_sweep(sx, sy, m)
        if math.hypot(m.x - sx, m.y - sy) * self._k < 10 ** -o["decimals"] and abs(sweep) < math.pi:
            # start and end coincide in the output: a G2/G3 here would be read as a full circle (a tiny arc is a line; a real
            # full circle is cut in pieces below)
            self.linear(m.x, m.y, m.z, m.f, tv)
            return
        helical = abs(m.z - sz) > 1e-9
        if (o["arcs"] == "none" or o["safe_arcs"] or r * self._k < o["arc_min_radius"] or r * self._k > o["arc_max_radius"]
                or (helical and not o["helical"]) or self._rotary):  # wrapped arcs are no circles
            self._linearize(sx, sy, sz, m, r, sweep, tv)
            return
        max_sw = math.radians(o["arc_max_sweep"])
        if o["arcs"] == "r":
            # R words are ill-conditioned near 180 degrees: keep each arc to a quarter circle
            max_sw = min(max_sw, math.pi / 2)
        n = max(1, math.ceil(abs(sweep) / max_sw - 1e-9))
        if abs(sweep) > 2 * math.pi - 1e-6:
            n = max(n, 2)                                   # (a full circle is never one G2: start and end are the same place)
        a0 = math.atan2(sy - m.cy, sx - m.cx)
        for i in range(1, n + 1):
            if i == n:
                x, y, z = m.x, m.y, m.z
            else:
                a = a0 + sweep * i / n
                x, y, z = m.cx + r * math.cos(a), m.cy + r * math.sin(a), sz + (m.z - sz) * i / n
            px, py = self._pos[0], self._pos[1]
            w = self._coords(x, y, z, force_xy=o["arc_xy_always"])
            g = self._motion(2 if m.cw else 3)
            if o["arcs"] != "r" and o["arc_mode_each"]:
                # the IJ mode with every arc: a controller that lost it (a reset, a stop and go on) cannot read the centre
                # as absolute (or as incremental) where it is not
                self._last["G"] = self.gcode(2 if m.cw else 3)
                g = ("G90.1 " if o["ijk"] == "absolute" else "G91.1 ") + self.gcode(2 if m.cw else 3)
            words = {**w, "G": g, "F": self._feed_word(m.f), "N": "",
                     "I": "", "J": "", "K": "", "R": ""}
            if o["arcs"] == "r":
                sw = abs(sweep) / n
                rad = r * self._k * (-1 if sw > math.pi + 1e-9 else 1)
                words["R"] = "R" + self.fmt(rad)
            elif o["ijk"] == "absolute":
                words["I"] = "I" + self.fmt(self.tx(m.cx))
                words["J"] = "J" + self.fmt(self.ty(m.cy))
            else:
                words["I"] = "I" + self.fmt((m.cx - px) * self._k)
                words["J"] = "J" + self.fmt((m.cy - py) * self._k)
            line = len(self.lines)
            self._move_block("arc_r" if o["arcs"] == "r" else "arc", tv, words)
            if self._track is not None:
                s, b, e, rise = math.copysign(1.0, sweep), a0 + sweep * (i - 1) / n, a0 + sweep * i / n, z - self._pos[2]
                flat = r * abs(sweep) / n
                L = max(math.hypot(flat, rise), 1e-12)
                self._note(line, x, y, z, (L, (-math.sin(b) * s * flat / L, math.cos(b) * s * flat / L, rise / L),
                                           (-math.sin(e) * s * flat / L, math.cos(e) * s * flat / L, rise / L)))
            self._pos = [x, y, z]

    def _linearize(self, sx, sy, sz, m: ArcMove, r: float, sweep: float, tv: dict) -> None:
        tol = self.options["arc_tolerance"]
        step = 2 * math.acos(max(-1.0, 1 - tol / r)) if r > tol else math.pi / 4
        n = max(1, math.ceil(abs(sweep) / step))
        a0 = math.atan2(sy - m.cy, sx - m.cx)
        for i in range(1, n + 1):
            if i == n:
                self.linear(m.x, m.y, m.z, m.f, tv)
            else:
                a = a0 + sweep * i / n
                self.linear(m.cx + r * math.cos(a), m.cy + r * math.sin(a), sz + (m.z - sz) * i / n, m.f, tv)

    # -- drilling ------------------------------------------------------------------------------
    def drill(self, m: DrillCycle, tv: dict) -> None:
        block = "drill_peck" if m.peck > 0 else "drill_dwell" if m.dwell > 0 else "drill"
        # a cycle block that cannot say the dwell (e.g. G83) is written as moves, the dwell is never dropped
        if not self.options["drill_cycles"] or self._inverse or (m.dwell > 0 and "{P}" not in self.blocks[block]):
            z0 = self._pos[2] if self._pos else m.r
            for sub in drill_expand(z0, m):
                self.move(sub, tv)
            return
        c = self._cycle
        same = (c is not None and abs(c.z - m.z) < 1e-9 and abs(c.r - m.r) < 1e-9 and c.peck == m.peck
                and c.dwell == m.dwell and c.f == m.f)
        self._pending = None
        if self._track is not None:
            self._track.append((len(self.lines), 0, None))
        if same:
            mc = self.options["modal_coords"]
            self.block("drill_next", {**tv, "X": self._word("X", self.fmt(self.tx(m.x)), mc),
                                      "Y": self._word(self._yl, self.fmt(self.ty(m.y)), mc), "N": ""})
        else:
            self._end_cycle(tv)
            if self._pos is None:
                self._rapid_line(m.x, m.y, max(m.r, 0.0), tv)
            self._cycle_z0 = self._pos[2]
            self._last["X"] = self._last[self._yl] = None
            xw = self._word("X", self.fmt(self.tx(m.x)), False)
            yw = self._word(self._yl, self.fmt(self.ty(m.y)), False)
            words = {"X": xw, "Y": yw, "Z": "Z" + self.fmt(self.tz(m.z)), "R": "R" + self.fmt(self.tz(m.r)),
                     "Q": "Q" + self.fmt(m.peck * self._k) if m.peck > 0 else "",
                     "P": "P" + self.fmt(m.dwell * (1000 if self.options["dwell_units"] == "ms" else 1), 3,
                                         coord=False) if m.dwell > 0 else "",
                     "F": "F" + self.fmt_feed(m.f), "G": "", "N": ""}
            self.block(block, {**tv, **words})
            self._last["F"] = self.fmt_feed(m.f)
            self._cycle = m
        self._pos = [m.x, m.y, self._cycle_z0]

    def _end_cycle(self, tv: dict) -> None:
        if self._cycle is None:
            return
        self.block("drill_end", tv)
        self._cycle = None
        self._last["G"] = None
        self._last["Z"] = self.fmt(self.tz(self._cycle_z0))
        pending, self._pending = self._pending, None
        if pending is not None:
            self.rapid(pending, tv)
