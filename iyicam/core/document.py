"""Project document: sheets, vector layers, vectors, material setup and toolpath definitions."""
from __future__ import annotations

import copy
import datetime as _dt
import hashlib
import json
import math
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Iterable, Iterator

from .colour import NONE, is_hex, turned, valid_fill
from .geom import Arc, BBox, Bezier, Contour, Line, Pt, Segment, Transform, contours_bbox
from .paths import write_whole
from .picture import Picture
from .stock import StockItem, rect_outline
from .tooling import Tool

FORMAT = "iyicam-project"
FORMAT_VERSION = 1

LAYER_COLORS = ["#1f77b4", "#d62728", "#2ca02c", "#9467bd", "#ff7f0e", "#17becf",
                "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22"]

XY_ORIGINS = ["bottom_left", "bottom_center", "bottom_right", "center_left", "center",
              "center_right", "top_left", "top_center", "top_right"]


def new_id() -> str:
    return uuid.uuid4().hex[:12]


@dataclass
class Layer:
    name: str
    color: str = "#1f77b4"
    visible: bool = True
    locked: bool = False
    id: str = field(default_factory=new_id)
    sheet_ids: list[str] | None = None   # the layer exists on these sheets only (None: on every sheet) ...
    sheet_group: str = ""                # ... and on the sheets of this group (either one makes it appear)
    group: str = ""                      # the folder the layer is in, in the list of layers ("" = none)

    def applies(self, sheet: "Sheet") -> bool:
        """Whether the layer is there on ``sheet``: a layer of one sheet or of one group of sheets is not shown on the others,
        and on an isolated group of sheets only its own layers are (core.scope)."""
        if getattr(sheet, "isolated", False) and sheet.group:
            return self.sheet_group == sheet.group or (self.sheet_ids is not None and sheet.id in self.sheet_ids)
        if self.sheet_ids is None and not self.sheet_group:
            return True
        return (self.sheet_ids is not None and sheet.id in self.sheet_ids) or (bool(self.sheet_group) and sheet.group == self.sheet_group)


@dataclass
class VectorObject:
    contours: list[Contour]
    layer_id: str
    name: str = ""
    id: str = field(default_factory=new_id)
    locked_starts: list[int] = field(default_factory=list)  # contours whose start point was set by hand
    fill: str | None = None          # what it is filled with (core.colour): "#rrggbb", a gradient, None: nothing
    stroke: str | None = None        # its line: "#rrggbb", "none": not drawn, None: in the colour of its layer
    stroke_width: float = 0.0        # mm (0: the thinnest line)
    picture: Picture | None = None   # a picture in the frame that the first contour is (core.picture): not cut, not nested

    def bbox(self) -> BBox:
        return contours_bbox(self.contours)

    @property
    def closed(self) -> bool:
        return bool(self.contours) and all(c.closed for c in self.contours)

    def transform(self, T: Transform) -> None:
        self.contours = [c.transformed(T) for c in self.contours]
        if self.fill and self.fill[0] != "#":
            self.fill = turned(self.fill, T)

    def look_like(self, other: "VectorObject") -> "VectorObject":
        """Take the colours of another vector (of the one this was made from)."""
        self.fill, self.stroke, self.stroke_width = other.fill, other.stroke, other.stroke_width
        return self

    def replace_contour(self, ci: int, pieces: list[Contour]) -> None:
        """Put ``pieces`` in the place of a contour. The contours after it have other numbers then: a start point set by hand
        goes with its contour (and with this one as long as it is one closed contour)."""
        whole = len(pieces) == 1 and pieces[0].closed
        self.contours = self.contours[:ci] + list(pieces) + self.contours[ci + 1:]
        self.locked_starts = [i if i <= ci else i + len(pieces) - 1 for i in self.locked_starts if i != ci or whole]

    def prune(self) -> bool:
        """Drop the contours that have no segments (a line of no length, ...); whether anything is left. Such a
        contour has no start, so nothing can be done with it."""
        if any(not c.segs for c in self.contours):
            keep = [i for i, c in enumerate(self.contours) if c.segs]
            self.contours = [self.contours[i] for i in keep]
            self.locked_starts = [keep.index(i) for i in self.locked_starts if i in keep]
        return bool(self.contours)

    def copy(self, keep_id: bool = False) -> "VectorObject":
        return VectorObject([c.copy() for c in self.contours], self.layer_id, self.name,
                            self.id if keep_id else new_id(), list(self.locked_starts), self.fill, self.stroke,
                            self.stroke_width, self.picture)


@dataclass
class MaterialSetup:
    """Stock definition.  Toolpaths are computed with Z = 0 at the material top."""

    thickness: float = 18.0
    z_zero: str = "top"            # 'top' or 'bottom' (machine Z zero)
    safe_z: float = 10.0           # rapid height above the material surface
    clearance: float = 2.0         # rapid-down height above the surface before plunging
    home: tuple[float, float, float] = (0.0, 0.0, 20.0)  # X, Y in sheet coordinates, Z above surface
    xy_origin: str = "bottom_left"  # where X0 Y0 lies on the sheet
    rapid_rate: float = 8000.0     # mm/min, used for time estimates
    z_rapid_rate: float = 3000.0   # mm/min: Z alone in a rapid (0: as the others)
    accel: float = 200.0           # mm/s2: how fast the machine speeds up and slows down (the estimate of the time follows it)
    corner_dev: float = 0.05       # mm: how far the machine may cut off a corner (the speed through corners follows it)
    time_scale: float = 1.0        # what the machine really did over what the estimate says (set by the calibration)
    corner_mode: str = ""          # how the machine takes corners: "" as it is set (nothing written; the estimate slows for corners) |
                                   # "blend": straight through without slowing (G64 written after the header, like ArtCAM) |
                                   # "exact": a stop at every corner (G61)

    def machine(self):
        """What the time estimate needs to know of the machine (cam/timing.py)."""
        from ..cam.timing import Machine
        return Machine(self.rapid_rate, self.z_rapid_rate, self.accel, self.corner_dev, self.time_scale,
                       {"blend": "blend", "exact": "stop"}.get(self.corner_mode, "slow"))
    rotary: bool = False           # sheets are wrapped around a rotary axis: Y becomes the angle
    rotary_diameter: float = 100.0  # cylinder diameter at the material surface


@dataclass
class Sheet:
    name: str
    width: float = 1220.0
    height: float = 2440.0
    vectors: list[VectorObject] = field(default_factory=list)
    thickness: float | None = None  # the thickness of this sheet (None only before it is first kept: then the material's)
    id: str = field(default_factory=new_id)
    # outlines of the material (outer boundaries and holes) when the plate is not a full rectangle
    # (a leftover); the sheet size is then the bounding box of the outline
    outline: list[list[Pt]] | None = None
    group: str = ""     # the sheets of one group are nested onto together and can have toolpaths of their own ("" = none)
    isolated: bool = False   # the group of the sheet is isolated: its layers, toolpaths, nesting and G-code are its own
                             # and nothing of the rest of the project is on it (core.scope); every sheet of the group says so

    def region(self) -> list[list[Pt]]:
        """Outlines of the material: the outline of a leftover, else the rectangle."""
        if self.outline:
            return [list(p) for p in self.outline]
        return rect_outline(self.width, self.height)

    def vector(self, vid: str) -> VectorObject | None:
        for v in self.vectors:
            if v.id == vid:
                return v
        return None

    def pick(self, ids) -> list[VectorObject]:
        """The vectors with these ids that are on the sheet, in the order of ``ids`` (one pass over the sheet:
        asking for many one by one is quadratic)."""
        ids = list(ids)
        if len(ids) < 8:
            return [v for v in (self.vector(i) for i in ids) if v is not None]
        by_id = {v.id: v for v in self.vectors}
        return [by_id[i] for i in ids if i in by_id]

    def bbox(self) -> BBox:
        bb = BBox()
        for v in self.vectors:
            bb = bb.union(v.bbox())
        return bb


@dataclass
class Selection:
    """Which vectors a toolpath machines: explicit vector ids or whole layers."""

    mode: str = "vectors"  # 'vectors' | 'layers'
    vector_ids: list[str] = field(default_factory=list)
    layer_ids: list[str] = field(default_factory=list)


@dataclass
class ToolpathDef:
    name: str
    op: str                      # registered operation type id
    tool: Tool
    params: dict = field(default_factory=dict)
    selection: Selection = field(default_factory=Selection)
    enabled: bool = True
    sheet_ids: list[str] | None = None  # None = every sheet
    id: str = field(default_factory=new_id)
    sequence: dict = field(default_factory=dict)  # cut order and start point settings (cam.sequence)
    safe_z: float | None = None      # the heights of this toolpath when they are not the project's (Material Setup):
    clearance: float | None = None   # None = the project's safe Z / rapid-down clearance
    group: str = ""                  # the name of the group of toolpaths this one is in ("" = none): a group is saved,
                                     # switched on and off, and sent to the machine as one
    sheet_group: str = ""            # calculated only on the sheets of this group of sheets ("" = see ``sheet_ids``)
    corner_stop: bool = False        # the machine stops at the corners of this toolpath, and only there (cam/corners.py); written
                                     # between the moves, which stay as they are: no calculation depends on it


class Project:
    def __init__(self, name: str = "Untitled"):
        self.name = name
        self.units = "mm"
        self.material = MaterialSetup()
        self.layers: list[Layer] = [Layer("Default", LAYER_COLORS[0])]
        self.sheets: list[Sheet] = [Sheet("Sheet 1", 600.0, 400.0)]
        self.toolpaths: list[ToolpathDef] = []
        self.stock: list[StockItem] = []  # plates (leftovers, sheet sizes) that jobs are nested onto
        # (when the project was made: the {project_date} of file and toolpath names)
        self.metadata: dict = {"created": _dt.datetime.now().isoformat(timespec="seconds")}
        self.path: Path | None = None
        self.disk: list | None = None         # its file as it was last read or written here: [time, size, digest]
        self.calc_cache: dict | None = None   # toolpaths kept in the file this was opened from (cam/store.py)

    def machine_for(self, tp):
        """The machine for the time estimate of a calculated toolpath: with a stop at its corners when it is set to have one."""
        mc = self.material.machine()
        t = self.toolpath(tp.def_id) if getattr(tp, "def_id", "") else None
        return replace(mc, corner_stop=True) if t is not None and t.corner_stop else mc

    # -- layers -------------------------------------------------------------------
    def layers_for(self, sheet: "Sheet") -> list[Layer]:
        """The layers that are there on this sheet."""
        return [l for l in self.layers if l.applies(sheet)]

    def layer(self, lid: str) -> Layer | None:
        for l in self.layers:
            if l.id == lid:
                return l
        return None

    def layer_by_name(self, name: str) -> Layer | None:
        for l in self.layers:
            if l.name == name:
                return l
        return None

    def add_layer(self, name: str, color: str | None = None) -> Layer:
        if color is None:
            color = LAYER_COLORS[len(self.layers) % len(LAYER_COLORS)]
        l = Layer(name, color)
        self.layers.append(l)
        return l

    def next_layer_name(self) -> str:
        """The name offered for a new layer: "Layer 3" for the third, the next number no layer has."""
        taken, n = {l.name for l in self.layers}, len(self.layers) + 1
        while f"Layer {n}" in taken:
            n += 1
        return f"Layer {n}"

    def ensure_layer(self, name: str, color: str | None = None) -> Layer:
        return self.layer_by_name(name) or self.add_layer(name, color)

    def remove_layer(self, lid: str, move_to: str | None = None) -> None:
        """Delete a layer; its vectors move to ``move_to`` (or are deleted when None). A sheet that is left without a layer
        (an isolated group has layers of its own) gets a new one."""
        from .scope import scope_of
        for s in self.sheets:
            if move_to is None:
                s.vectors = [v for v in s.vectors if v.layer_id != lid]
            else:
                for v in s.vectors:
                    if v.layer_id == lid:
                        v.layer_id = move_to
        self.layers = [l for l in self.layers if l.id != lid]
        for t in self.toolpaths:
            t.selection.layer_ids = [x for x in t.selection.layer_ids if x != lid]
        if not self.layers:
            self.layers.append(Layer("Default", LAYER_COLORS[0]))
        for s in self.sheets:
            if not self.layers_for(s):
                self.layers.append(Layer("Default", LAYER_COLORS[0], sheet_group=scope_of(s)))

    # -- sheets --------------------------------------------------------------------
    def sheet(self, sid: str) -> Sheet | None:
        for s in self.sheets:
            if s.id == sid:
                return s
        return None

    def add_sheet(self, name: str | None = None, width: float | None = None,
                  height: float | None = None, thickness: float | None = None, like: Sheet | None = None) -> Sheet:
        """A new sheet with a thickness of its own: the one given, else that of ``like`` (else of the last sheet). Every sheet
        has its own thickness: there is no thickness of the project that sheets follow."""
        ref = like or (self.sheets[-1] if self.sheets else None)
        s = Sheet(name or self.next_sheet_name(),
                  width if width is not None else (ref.width if ref else 600.0),
                  height if height is not None else (ref.height if ref else 400.0),
                  thickness=float(thickness) if thickness is not None else
                  (self.sheet_thickness(ref) if ref is not None else self.material.thickness))
        if like is not None and like.isolated and like.group:   # (a sheet made from one of an isolated group is in it)
            s.group, s.isolated = like.group, True
        self.sheets.append(s)
        return s

    def next_sheet_name(self) -> str:
        """The name of a new sheet: "Sheet 3" for the third, the next number no sheet has (one was deleted before it)."""
        taken, n = {s.name for s in self.sheets}, len(self.sheets) + 1
        while f"Sheet {n}" in taken:
            n += 1
        return f"Sheet {n}"

    def remove_sheet(self, sid: str) -> list[ToolpathDef]:
        """Take a sheet away, and with it the toolpaths that are its alone (they would stay in the list and cut nothing):
        those kept to it, those of vectors that were on it only, those of a group it was the last sheet of. A toolpath whose
        parts are on other sheets stays and cuts them there. Returns the toolpaths that went."""
        from .scope import scope_of
        gone = self.sheet(sid)
        for t in self.toolpaths:   # (of layers, its parts moved to other sheets before: it goes on cutting them there)
            if gone is not None and t.sheet_ids == [sid] and t.selection.mode == "layers":
                lids = set(t.selection.layer_ids)
                if not any(v.layer_id in lids for v in gone.vectors):
                    t.sheet_ids = [sid, *(s.id for s in self.sheets if s is not gone and scope_of(s) == scope_of(gone)
                                          and any(v.layer_id in lids for v in s.vectors))]
        self.sheets = [s for s in self.sheets if s.id != sid]
        went = [t for t in self.toolpaths if gone is not None and self._goes_with(t, gone)]
        self.toolpaths = [t for t in self.toolpaths if not any(t is x for x in went)]
        if not self.sheets:
            self.sheets.append(Sheet("Sheet 1"))
        for t in self.toolpaths:
            if t.sheet_ids is not None:
                t.sheet_ids = [x for x in t.sheet_ids if x != sid]
        return went

    def _goes_with(self, t: ToolpathDef, gone: Sheet) -> bool:
        """Whether the toolpath ``t`` was only that of the sheet ``gone`` (which is not in the project any more)."""
        if t.selection.mode != "layers" and t.selection.vector_ids:
            ids = set(t.selection.vector_ids)
            if any(v.id in ids for s in self.sheets for v in s.vectors):
                return False                              # (it cuts its vectors where they are)
            if any(v.id in ids for v in gone.vectors):
                return True
        if t.sheet_ids is None:
            return bool(t.sheet_group) and t.sheet_group == gone.group and all(s.group != gone.group for s in self.sheets)
        return gone.id in t.sheet_ids and all(x == gone.id for x in t.sheet_ids)

    def sheet_thickness(self, sheet: Sheet) -> float:
        return sheet.thickness if sheet.thickness is not None else self.material.thickness

    # -- vectors -------------------------------------------------------------------
    def iter_vectors(self) -> Iterator[tuple[Sheet, VectorObject]]:
        for s in self.sheets:
            for v in s.vectors:
                yield s, v

    def find_vector(self, vid: str) -> tuple[Sheet, VectorObject] | None:
        for s, v in self.iter_vectors():
            if v.id == vid:
                return s, v
        return None

    def remove_vectors(self, ids: Iterable[str]) -> None:
        ids = set(ids)
        for s in self.sheets:
            s.vectors = [v for v in s.vectors if v.id not in ids]

    def vectors_for(self, tdef: ToolpathDef, sheet: Sheet) -> list[VectorObject]:
        sel = tdef.selection
        if sel.mode == "layers":
            lids = set(sel.layer_ids)
            return [v for v in sheet.vectors if v.layer_id in lids and v.picture is None]
        ids = set(sel.vector_ids)
        return [v for v in sheet.vectors if v.id in ids and v.picture is None]          # (a picture is not cut)

    # -- toolpaths -------------------------------------------------------------------
    def toolpath(self, tid: str) -> ToolpathDef | None:
        for t in self.toolpaths:
            if t.id == tid:
                return t
        return None

    # -- persistence -------------------------------------------------------------------
    def to_dict(self) -> dict:
        return project_to_dict(self)

    def load_state(self, d: dict) -> None:
        """Be as the state ``d`` (one this project gave, :meth:`to_dict`). A contour that is the same in it stays the very one it
        is, with all that was worked out of it (its box, its lines, its saved form)."""
        here = {}
        for s in self.sheets:
            for v in s.vectors:
                for c in v.contours:
                    form = c.memo().get("dict")
                    if form is not None:
                        here[id(form)] = c
        other = project_from_dict(d, here)
        path, disk = self.path, self.disk
        self.__dict__.update(other.__dict__)
        self.path, self.disk = path, disk

    def save(self, path: str | Path, calc: dict | None = None) -> None:
        """Write the project; ``calc``: the calculated toolpaths to keep in the file (cam/store.py)."""
        path = Path(path)
        d = self.to_dict()
        if calc:
            d["calc"] = calc
        text = json.dumps(d, separators=(",", ":"))
        write_whole(path, text)                                       # (a crash never leaves half a project)
        self.path = path
        self.disk = _stamp(path, text.encode("utf-8"))

    def changed_on_disk(self) -> bool:
        """Whether its file is another than the one read or written here: another program (a second iyiCAM, the web page, a
        copy put back) saved it since. A file that is gone, or that was only touched, is not."""
        if self.path is None or not self.disk:
            return False
        try:
            st = Path(self.path).stat()
            if [st.st_mtime_ns, st.st_size] == list(self.disk[:2]):
                return False
            now = _stamp(self.path, Path(self.path).read_bytes())
            if now[2] != self.disk[2]:
                return True
            self.disk = now                                      # (only touched, or too new to go by its time: not read again)
            return False
        except OSError:
            return False

    @classmethod
    def load(cls, path: str | Path) -> "Project":
        path = Path(path)
        data = path.read_bytes()
        d = json.loads(data.decode("utf-8"))
        p = project_from_dict(d)
        p.path = path
        p.disk = _stamp(path, data)
        if not isinstance(p.metadata.get("created"), str):   # (a project from before it was kept: the time of its file)
            try:
                p.metadata["created"] = _dt.datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")
            except OSError:
                pass
        p.calc_cache = d.get("calc") if isinstance(d.get("calc"), dict) else None     # the toolpaths kept in the file
        return p


# ---------------------------------------------------------------------------
# serialisation
# ---------------------------------------------------------------------------

def _stamp(path: Path, data: bytes) -> list:
    """Time, size and hash of a file. The time of a file saved just now is left out (0): the clock of a disk goes in steps
    (15 ms, 2 s on a memory stick), and another saving within the same step would look like this one."""
    try:
        st = Path(path).stat()
        when = [st.st_mtime_ns if abs(time.time() - st.st_mtime) > 3.0 else 0, st.st_size]
    except OSError:
        when = [0, 0]
    return [*when, hashlib.sha1(data).hexdigest()]


def _r(v: float) -> float:
    return round(v, 9)


def contour_to_dict(c: Contour) -> dict:
    """The contour as it is saved. The same dict is given again while the contour is the same (an undo step of thousands of
    vectors is then only of those that changed): it must not be changed."""
    memo = c.memo() if isinstance(c, Contour) else {}
    d = memo.get("dict")
    if d is None:
        d = memo["dict"] = _contour_to_dict(c)
    return d


def _contour_to_dict(c: Contour) -> dict:
    if not c.segs:
        return {"closed": c.closed, "start": [0, 0], "segs": []}
    out = []
    for s in c.segs:
        if isinstance(s, Line):
            out.append(["L", _r(s.b[0]), _r(s.b[1])])
        elif isinstance(s, Arc):
            out.append(["A", _r(s.b[0]), _r(s.b[1]), _r(s.bulge)])
        elif isinstance(s, Bezier):
            out.append(["C", _r(s.c1[0]), _r(s.c1[1]), _r(s.c2[0]), _r(s.c2[1]), _r(s.b[0]), _r(s.b[1])])
        else:
            raise TypeError(type(s))
    return {"closed": c.closed, "start": [_r(c.start[0]), _r(c.start[1])], "segs": out}


def contour_from_dict(d: dict) -> Contour:
    p = tuple(d["start"])
    segs: list[Segment] = []
    for s in d["segs"]:
        k = s[0]
        if k == "L":
            q = (s[1], s[2])
            segs.append(Line(p, q))
        elif k == "A":
            q = (s[1], s[2])
            segs.append(Arc(p, q, s[3]))
        elif k == "C":
            q = (s[5], s[6])
            segs.append(Bezier(p, (s[1], s[2]), (s[3], s[4]), q))
        else:
            raise ValueError(f"unknown segment kind {k!r}")
        p = q
    return Contour(segs, d.get("closed", False))


def vector_to_dict(v: VectorObject) -> dict:
    d = {"id": v.id, "layer": v.layer_id, "name": v.name, "contours": [contour_to_dict(c) for c in v.contours]}
    if v.locked_starts:
        d["locked_starts"] = list(v.locked_starts)
    if v.fill:
        d["fill"] = v.fill
    if v.stroke:
        d["stroke"] = v.stroke
    if v.stroke_width:
        d["stroke_width"] = v.stroke_width
    if v.picture is not None:
        d["picture"] = {"image": v.picture.stored(), **({"crop": list(v.picture.crop)} if v.picture.crop else {})}
    return d


def _state_contour(d: dict, here: dict) -> Contour:
    """The contour of a state of the project: the one of ``here`` (by its saved form) if it has it, else a new one, which
    knows its saved form already."""
    c = here.pop(id(d), None)                     # (each once: two vectors never share a contour)
    if c is None:
        c = contour_from_dict(d)
        c.memo()["dict"] = d
    return c


def vector_from_dict(d: dict, images: dict | None = None, here: dict | None = None) -> VectorObject:
    """``images``: the pixels of the pictures of a project by their name (a vector on its own, on the clipboard, carries them
    itself)."""
    stroke = d.get("stroke")
    pic = d.get("picture")
    if isinstance(pic, dict):
        image = pic.get("image")
        pic = Picture.from_stored(image if isinstance(image, dict) else (images or {}).get(image) or {}, pic.get("crop"))
    else:
        pic = None
    return VectorObject([contour_from_dict(c) if here is None else _state_contour(c, here) for c in d["contours"]], d["layer"],
                        d.get("name", ""), d["id"], list(d.get("locked_starts", [])), valid_fill(d.get("fill")),
                        stroke if is_hex(stroke) or stroke == NONE else None, _pos(d.get("stroke_width"), 0.0), pic)


def toolpath_to_dict(t: ToolpathDef) -> dict:
    return {"id": t.id, "name": t.name, "op": t.op, "tool": t.tool.to_dict(),
            "params": _jsonable(t.params), "enabled": t.enabled, "sheets": t.sheet_ids,
            "selection": {"mode": t.selection.mode, "vectors": list(t.selection.vector_ids),
                          "layers": list(t.selection.layer_ids)}, "sequence": _jsonable(t.sequence),
            "safe_z": t.safe_z, "clearance": t.clearance, **({"group": t.group} if t.group else {}),
            **({"sheet_group": t.sheet_group} if t.sheet_group else {}), **({"corner_stop": True} if t.corner_stop else {})}


def _jsonable(v):
    if isinstance(v, Tool):
        return {"__tool__": v.to_dict()}
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return v


def _unjson(v):
    if isinstance(v, dict):
        if "__tool__" in v:
            return Tool.from_dict(v["__tool__"])
        return {k: _unjson(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_unjson(x) for x in v]
    return v


def toolpath_from_dict(d: dict) -> ToolpathDef:
    sel = d.get("selection", {})
    params = _unjson(d.get("params", {}))
    if d["op"] == "pocket" and params.get("raster_angle") and "raster_dir" not in params:
        params["raster_dir"] = "angle"  # (saved when a raster had only an angle, before it could be along X or Y)
    return ToolpathDef(d["name"], d["op"], Tool.from_dict(d["tool"]), params,
                       Selection(sel.get("mode", "vectors"), list(sel.get("vectors", [])),
                                 list(sel.get("layers", []))),
                       d.get("enabled", True), d.get("sheets"), d["id"], dict(d.get("sequence") or {}),
                       _height(d.get("safe_z")), _height(d.get("clearance")),
                       d["group"].strip() if isinstance(d.get("group"), str) else "",
                       d["sheet_group"].strip() if isinstance(d.get("sheet_group"), str) else "", d.get("corner_stop") is True)


def _pos(v, default: float, lo: float = 0.0) -> float:
    """A number from a project file that must be at least ``lo``; anything else is the default."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) and v >= lo else default


def _height(v):
    """A height from a project file: a number, or None (the project's) for anything else."""
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else None


def project_to_dict(p: Project) -> dict:
    m = p.material
    images: dict = {}

    def vector(v: VectorObject) -> dict:
        d = vector_to_dict(v)
        if v.picture is not None:                      # (the pixels once, whatever number of vectors show them)
            images[v.picture.key] = d["picture"]["image"]
            d["picture"]["image"] = v.picture.key
        return d
    out = {
        "format": FORMAT, "version": FORMAT_VERSION, "name": p.name, "units": p.units,
        "material": {"thickness": m.thickness, "z_zero": m.z_zero, "safe_z": m.safe_z,
                     "clearance": m.clearance, "home": list(m.home), "xy_origin": m.xy_origin,
                     "rapid_rate": m.rapid_rate, "rotary": m.rotary, "rotary_diameter": m.rotary_diameter,
                     "z_rapid_rate": m.z_rapid_rate, "accel": m.accel, "corner_dev": m.corner_dev, "time_scale": m.time_scale,
                     **({"corner_mode": m.corner_mode} if m.corner_mode else {})},
        "layers": [{"id": l.id, "name": l.name, "color": l.color, "visible": l.visible,
                    "locked": l.locked, **({"sheets": list(l.sheet_ids)} if l.sheet_ids is not None else {}),
                    **({"sheet_group": l.sheet_group} if l.sheet_group else {}),
                    **({"group": l.group} if l.group else {})} for l in p.layers],
        "sheets": [{"id": s.id, "name": s.name, "width": s.width, "height": s.height,
                    "thickness": s.thickness, "vectors": [vector(v) for v in s.vectors],
                    "outline": [[[x, y] for x, y in poly] for poly in s.outline] if s.outline else None,
                    **({"group": s.group} if s.group else {}),
                    **({"isolated": True} if s.isolated and s.group else {})}
                   for s in p.sheets],
        "stock": [it.to_dict() for it in p.stock],
        "toolpaths": [toolpath_to_dict(t) for t in p.toolpaths],
        "metadata": copy.deepcopy(p.metadata),  # snapshots (undo) must not share it
    }
    if images:
        out["images"] = images
    return out


def project_from_dict(d: dict, here: dict | None = None) -> Project:
    """``here``: the contours there are already, by the identity of their saved form (:meth:`Project.load_state`)."""
    if d.get("format") != FORMAT:
        raise ValueError("not an iyiCAM project")
    p = Project(d.get("name", "Untitled"))
    p.units = d.get("units", "mm")
    m = d.get("material", {})
    p.material = MaterialSetup(
        thickness=m.get("thickness", 18.0), z_zero=m.get("z_zero", "top"), safe_z=m.get("safe_z", 10.0),
        clearance=m.get("clearance", 2.0), home=tuple(m.get("home", (0, 0, 20))),
        xy_origin=m.get("xy_origin", "bottom_left"), rapid_rate=m.get("rapid_rate", 8000.0),
        rotary=m.get("rotary", False), rotary_diameter=m.get("rotary_diameter", 100.0),
        z_rapid_rate=_pos(m.get("z_rapid_rate"), 3000.0), accel=_pos(m.get("accel"), 200.0, 1.0),
        corner_dev=_pos(m.get("corner_dev"), 0.05, 1e-4), time_scale=_pos(m.get("time_scale"), 1.0, 0.05),
        corner_mode=m.get("corner_mode") if m.get("corner_mode") in ("blend", "exact") else "")
    p.layers = [Layer(l["name"], l.get("color", "#1f77b4"), l.get("visible", True), l.get("locked", False),
                      l["id"], [str(x) for x in l["sheets"]] if isinstance(l.get("sheets"), list) else None,
                      l["sheet_group"].strip() if isinstance(l.get("sheet_group"), str) else "",
                      l["group"].strip() if isinstance(l.get("group"), str) else "")
                for l in d.get("layers", [])] or p.layers
    p.sheets = [Sheet(s["name"], s.get("width", 600.0), s.get("height", 400.0),
                      [vector_from_dict(v, d.get("images"), here) for v in s.get("vectors", [])], s.get("thickness"), s["id"],
                      [[(float(x), float(y)) for x, y in poly] for poly in s["outline"]] if s.get("outline") else None,
                      s["group"].strip() if isinstance(s.get("group"), str) else "",
                      bool(s.get("isolated")) and bool(isinstance(s.get("group"), str) and s["group"].strip()))
                for s in d.get("sheets", [])] if isinstance(d.get("sheets"), list) else p.sheets
    for s in p.sheets:                     # (a sheet kept without a thickness of its own had the project's: it is its own now)
        if s.thickness is None:
            s.thickness = p.material.thickness
    # (a project kept without any sheet, a blank one, opens without any: the sheets are added by the person)
    p.stock = [StockItem.from_dict(x) for x in d.get("stock", [])]
    p.toolpaths = [toolpath_from_dict(t) for t in d.get("toolpaths", [])]
    p.metadata = d.get("metadata", {})
    return p
