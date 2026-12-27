"""Application preferences stored as JSON in the user directory."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from typing import Any, Iterable

from ..core import paths
from ..core.merge import three_way
from ..core.params import Param


@dataclass
class Settings:
    units: str = "mm"                 # display units: mm | cm | m | inch
    feed_units: str = "min"           # feed rates shown per minute (mm/min) or per second (mm/s): min | s
    grid: float = 10.0
    snap_grid: bool = False
    snap_objects: bool = True
    snap_align: bool = True           # level with a node (same X or same Y) when no point is near, with a dotted line
    snap_edges: bool = False          # any point on a vector (not only nodes, middles, centres and crossings)
    snap_radius: float = 10.0         # how near (screen pixels) the pointer has to be for something to catch it
    # a click on an empty spot inside the box of the selection: "clear" takes the selection away (a drag from there
    # moves it), "keep" keeps it (a drag moves it), "outside" is as anywhere else (a drag draws a selection box)
    empty_in_selection: str = "clear"
    inner_grouping: str = "part"      # the cut order of new toolpaths: "part" (a vector's inner pieces, then its outline) or "depth" (all inner pieces first)
    resize_handles: bool = True       # the handles round a selection scale and rotate it with the mouse (off: drag only)
    nudge_mode: str = "auto"          # arrow keys move by: auto (about NUDGE_PX on the screen, a round number) | fixed
    nudge_step: float = 1.0           # mm, the step of the arrow keys when nudge_mode is fixed
    show_colours: bool = True         # the fills, line colours and pictures of the drawing (off: outlines in the colour of their layer)
    show_toolpaths: bool = True
    show_tool_width: bool = False
    solid_toolpaths: bool = False     # the toolpaths drawn solid: what the tool cuts, shaded by depth (as ArtCAM)
    show_directions: bool = False
    show_cut_order: bool = False      # number the cuts of the toolpaths on the drawing
    order_inside_first: bool = True  # numbering cuts by clicking: a click on an outline numbers what lies inside it first
    show_route: bool = False          # arrows for the rapid moves between the cuts
    show_starts: bool = False         # where every cut starts and closes (and whether that is a good place)
    toolpaths_of_sheet_only: bool = True   # the Toolpaths panel lists the toolpaths of the sheet shown (one kept to a group of sheets is not listed on the others)
    strategy_directions: dict = field(default_factory=dict)  # cutting direction per cut order strategy
    sequence_defaults: dict = field(default_factory=dict)  # (no longer used: new toolpaths start from the default cut order; kept so older settings files load)
    memory: dict = field(default_factory=dict)  # what every dialog was last set to, by dialog (see remember)
    dirs: dict = field(default_factory=dict)    # the folder last used for every kind of file
    window_geometry: str = ""
    auto_recalculate: bool = False    # recalculate toolpaths after every edit (off: only when asked, F5)
    sheet_presets: list = field(default_factory=list)    # the sheet sizes the person keeps: [[name, width, height]] (empty: the built-in ones)
    calculate_on_open: bool = False   # a project opened from a file that keeps no calculated toolpaths has them calculated (kept ones never are)
    rename_makes_new: bool = True     # changing the name of a toolpath in its window saves a new toolpath (the old one stays)
    calc_mode: int = 4                # 2: "when asked" is the default; 3: also when a project is opened; 4: a changed name makes a new
                                      # toolpath (what an older file says of these is not kept)
    recent_files: list[str] = field(default_factory=list)
    disabled_plugins: list[str] = field(default_factory=list)
    last_post: str = "mach3"
    sim_resolution: float = 0.0       # 0 = automatic
    window_state: str = ""
    language: str = "auto"            # auto (the computer's) | en | tr: the language of the window
    theme: str = "system"             # system | light | dark
    shortcuts: dict = field(default_factory=dict)   # keyboard shortcuts the person changed: menu path -> [keys] ([]: none)
    ask_tool: bool = True             # a new toolpath asks for its tool from the tool database first
    open_tabs: list[str] = field(default_factory=list)   # the projects that were open when the program was closed
    experimental_gpu_nesting: bool = False   # Experimental: the nesting's layouts made on an NVIDIA graphics card (CuPy)
    active_tab: int = 0
    legal_accepted: int = 0           # the version of the licence and disclaimer the person accepted (iyicam.legal)

    def add_recent(self, path: str) -> None:
        if path in self.recent_files:
            self.recent_files.remove(path)
        self.recent_files.insert(0, path)
        del self.recent_files[10:]

    # -- what the dialogs remember ---------------------------------------------------------------
    def recall(self, key: str, params: Iterable[Param] | None = None) -> dict:
        """The values the dialog ``key`` was last accepted with. With ``params`` only values that still fit
        them come back (a known name, the right kind, in range, a choice that exists)."""
        stored = self.memory.get(key)
        if not isinstance(stored, dict):
            return {}
        if params is None:
            return dict(stored)
        out = {}
        for p in params:
            if p.name in stored and p.kind != "tool" and getattr(p, "remember", True):
                try:
                    v = stored[p.name]
                    out[p.name] = p.coerce(v) if v is not None else None
                except (TypeError, ValueError, IndexError, KeyError):
                    continue
        return out

    def remember(self, key: str, values: dict, params: Iterable[Param] | None = None, save: bool = True) -> None:
        """Keep the values of dialog ``key`` (the ones of ``params`` when given) for the next time."""
        names = None if params is None else {p.name for p in params if p.kind != "tool" and getattr(p, "remember", True)}
        clean = {k: _json_safe(v) for k, v in values.items() if names is None or k in names}
        clean = {k: v for k, v in clean.items() if v is not _DROP}
        if self.memory.get(key) != clean:
            self.memory[key] = clean
            if save:
                self.save()

    def last_dir(self, kind: str) -> str:
        """The folder last used for files of this kind (empty: the program's default)."""
        for d in (self.dirs.get(kind), self.dirs.get("any")):
            if d and os.path.isdir(d):
                return d
        return ""

    def set_last_dir(self, kind: str, path: str) -> None:
        """Remember the folder of ``path`` (a file or a folder) for files of this kind."""
        if not path:
            return
        d = path if os.path.isdir(path) else os.path.dirname(path)
        if d and self.dirs.get(kind) != d:
            self.dirs[kind] = d
            self.dirs["any"] = d
            self.save()

    # -- file ------------------------------------------------------------------------------------
    def save(self) -> None:
        """Write the settings; the file is replaced in one piece, so a crash never leaves half of it. A user
        directory that cannot be written to is not an error of the program.

        Only what was changed here is written over what is there: another iyiCAM that is open has written its own."""
        f = paths.settings_file()
        mine = json.loads(json.dumps(asdict(self)))
        base = getattr(self, "_base", None)
        out = mine
        if base is not None:
            try:
                theirs = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                theirs = None
            if isinstance(theirs, dict):
                put = three_way(base, mine, theirs, deep=True)
                out = {k: put.get(k, v) for k, v in mine.items()}
                a, b, c = (x.get("recent_files") for x in (base, mine, theirs))
                if isinstance(a, list) and isinstance(c, list) and a != b and a != c:       # (both opened files)
                    out["recent_files"] = (b + [x for x in c if x not in b])[:10]
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            paths.write_whole(f, json.dumps(out, indent=2))
        except OSError:
            return
        if base is not None:
            self._base = mine

    @classmethod
    def load(cls) -> "Settings":
        f = paths.settings_file()
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except OSError:
            data = {}
        except ValueError:
            data = None
        default = cls()
        if not isinstance(data, dict):
            paths.keep_damaged(f)              # (the next save would write over what the person had set)
            data = {}
        base = {**json.loads(json.dumps(asdict(default))), **json.loads(json.dumps(data))}      # (what save compares with)
        out = {}
        mode = data.get("calc_mode")
        mode = mode if isinstance(mode, int) else 0
        if mode < 2:                                           # (a file from before the manual default: ask again)
            data.pop("auto_recalculate", None)
        if mode < 3:
            data.pop("calculate_on_open", None)
        if mode < 4:
            data.pop("rename_makes_new", None)
        for fld in fields(cls):
            if fld.name not in data:
                continue
            v, d = data[fld.name], getattr(default, fld.name)
            # a value of another kind than the setting's (a hand-edited file) is ignored
            if isinstance(d, bool) != isinstance(v, bool) or not isinstance(v, type(d)) and not (
                    isinstance(d, float) and isinstance(v, int)):
                continue
            if isinstance(d, float):
                v = float(v)
            if fld.name == "units" and v not in UNIT_MM:
                continue
            if fld.name == "theme" and v not in ("system", "light", "dark"):
                continue
            if fld.name == "snap_radius" and not 2.0 <= v <= 60.0:
                continue
            out[fld.name] = v
        out["calc_mode"] = default.calc_mode           # (what is read now is written as the current kind)
        s = cls(**out)
        s._base = base
        return s


_DROP = object()


def _json_safe(v: Any) -> Any:
    """``v`` as something the settings file can hold, or ``_DROP``."""
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, (list, tuple)):
        items = [_json_safe(x) for x in v]
        return _DROP if any(x is _DROP for x in items) else items
    if isinstance(v, dict):
        items = {str(k): _json_safe(x) for k, x in v.items()}
        return _DROP if any(x is _DROP for x in items.values()) else items
    return _DROP


UNIT_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "inch": 25.4}       # (the display units, in millimetres)


class Units:
    """Conversion between internal millimetres and the display unit (feed rates stay in mm, or in inches)."""

    def __init__(self, name: str = "mm", feed: str = "min"):
        self.name = name
        self.feed = feed if feed in ("min", "s") else "min"

    @property
    def factor(self) -> float:
        return UNIT_MM.get(self.name, 1.0)

    @property
    def suffix(self) -> str:
        return " in" if self.name == "inch" else f" {self.name}" if self.name in UNIT_MM else " mm"

    @property
    def decimals(self) -> int:
        return {"inch": 4, "cm": 4, "m": 6}.get(self.name, 3)

    @property
    def step(self) -> float:
        """What the arrows of a length box add: a millimetre, a tenth of an inch or of a centimetre, a millimetre in metres."""
        return {"inch": 0.1, "cm": 0.1, "m": 0.001}.get(self.name, 1.0)

    @property
    def short_decimals(self) -> int:
        """Decimals of a length shown roughly (a route length)."""
        return {"mm": 0, "m": 3}.get(self.name, 1)

    @property
    def feed_factor(self) -> float:
        return 25.4 if self.name == "inch" else 1.0

    def to_display(self, v_mm: float) -> float:
        return v_mm / self.factor

    def from_display(self, v: float) -> float:
        return v * self.factor

    # feed rates are kept in mm/min; they are shown in mm/min, mm/s, in/min or in/s
    @property
    def feed_suffix(self) -> str:
        return (" in" if self.name == "inch" else " mm") + ("/s" if self.feed == "s" else "/min")

    @property
    def feed_decimals(self) -> int:
        return (3 if self.name == "inch" else 2) if self.feed == "s" else 1

    def feed_to_display(self, v_mm_min: float) -> float:
        return v_mm_min / self.feed_factor / (60.0 if self.feed == "s" else 1.0)

    def feed_from_display(self, v: float) -> float:
        return v * self.feed_factor * (60.0 if self.feed == "s" else 1.0)

    def fmt_feed(self, v_mm_min: float) -> str:
        return f"{self.feed_to_display(v_mm_min):.{self.feed_decimals}f}".rstrip("0").rstrip(".") + self.feed_suffix

    def fmt(self, v_mm: float) -> str:
        return f"{self.to_display(v_mm):.{self.decimals}f}".rstrip("0").rstrip(".") + self.suffix
