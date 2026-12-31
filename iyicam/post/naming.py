"""The names of the G-code files: a few prefixes, each with variables, the way the blocks of a post are written.

``{project_name}``, ``{sheet_name}``, ``{date}`` ... are put in where they are written; the parts (prefixes) are joined by a
separator (``_``). Used by the Save G-code window of the desktop program, the page (Output tab) and the engine
(``gcode`` takes ``name_parts``), so a file is called the same wherever it is saved."""
from __future__ import annotations

import datetime as _dt
import math
import re

DEFAULT_PARTS = ["{project_name}"]
DEFAULT_SEP = "_"
MAX_PARTS = 8

_V = [
    ("project_name", "Name of the project", "Projenin adı"), ("sheet_name", "Name of the sheet", "Sacın adı"),
    ("sheet_number", "Number of the sheet (1, 2 ...)", "Sacın numarası (1, 2 ...)"),
    ("sheet_count", "How many sheets", "Kaç sac var"), ("post_name", "Name of the post", "Postun adı"),
    ("group", "Group of toolpaths saved (or empty)", "Kaydedilen takım yolu grubu (ya da boş)"),
    ("toolpath_count", "Number of toolpaths in the file", "Dosyadaki takım yolu sayısı"),
    ("tool_number", "Number(s) of the tools in the file (1+2)", "Dosyadaki takımların numaraları (1+2)"),
    ("tool_name", "Name(s) of the tools in the file", "Dosyadaki takımların adları"),
    ("tool_diameter", "Diameter(s) of the tools in the file", "Dosyadaki takımların çapları"),
    ("toolpath_name", "Name(s) of the toolpaths in the file (A+B)", "Dosyadaki takım yollarının adları (A+B)"),
    ("safe_z", "Safe Z (the highest of the file)", "Güvenli Z (dosyadaki en yüksek)"),
    ("cut_depth", "Cut depth(s) of the toolpaths in the file", "Dosyadaki takım yollarının kesim derinlikleri"),
    ("sheet_group", "Group of the sheet (or empty)", "Sacın grubu (ya da boş)"),
    ("revision", "Revision number (counts up by itself, or typed)", "Revizyon numarası (kendiliğinden artar, elle de yazılır)"),
    ("material_thickness", "Thickness of the material", "Malzeme kalınlığı"),
    ("sheet_width", "Width of the sheet", "Sac genişliği"), ("sheet_height", "Height of the sheet", "Sac yüksekliği"),
    ("date", "Date of today (2026-11-18; {date:%d.%m.%y}: 18.11.26)", "Bugünün tarihi (2026-11-18; {date:%d.%m.%y}: 18.11.26)"),
    ("time", "Time now (0930; {time:%H.%M}: 09.30)", "Şu anki saat (0930; {time:%H.%M}: 09.30)"),
    ("project_date", "Date the project was made (2026-11-02; any form: {project_date:%y%m%d})",
     "Projenin oluşturulduğu tarih (2026-11-02; her biçimde: {project_date:%y%m%d})"),
    ("project_time", "Time the project was made (1415)", "Projenin oluşturulduğu saat (1415)"),
    ("segments", "A part for every toolpath of the file, a group stacked into one (see the part of a toolpath)",
     "Dosyadaki her takım yolu için bir parça; bir grup tek parçada toplanır (takım yolu parçasına bak)"),
]
VARIABLES: list[dict] = [{"name": n, "text": {"en": en, "tr": tr}} for n, en, tr in _V]
NAMES = {v["name"] for v in VARIABLES}
_FIELD = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
# a field: a variable or a sum of variables and numbers, with a format after the last ":" (``{revision:03}``: three digits with
# zeros in front, ``{tool_diameter:.1}``: one decimal, ``{sheet_number + 100}``, ``{sheet_height/10:.0}``)
#: what can be written in a {field}: (example, what it gives) — the Save G-code window lists them under "Formats"
FORMATS: list[tuple[str, str]] = [
    ("{revision:03}", "zeros in front up to 3 digits: 7 -> 007 (any width: {sheet_number:04} -> 0002)"),
    ("{tool_diameter:.1}", "this many decimals: 6 -> 6.0 ({feed_rate/60:.0}: no decimals)"),
    ("{cut_depth:05.1}", "both: 7 -> 007.0"),
    ("{sheet_number + 100}", "a sum: + - * / and brackets with numbers and variables (sheet 2 -> 102)"),
    ("{sheet_height/10:.0}", "a sum with a format: 3050 -> 305"),
    ("{project_name:08}", "a text: zeros in front up to the width (only the width counts)"),
    ("{date:%d.%m.%Y}", "a date or time in any form: %d day, %m month, %y / %Y year, %H hour, %M minute, %S second "
                        "(18.11.2026); also {time:...}, {project_date:...}, {project_time:...}"),
    ("[a{allowance}]", "toolpath part ({segments}) only: the piece in brackets is left out when its variable is empty or 0"),
]
_ANY = re.compile(r"\{([^{}]*)\}")
_SPEC = re.compile(r"^(0?)(\d{1,2})?(?:\.(\d))?$")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
JOIN = "+"
_BAD = re.compile(r"[^\w\-. ()+,=#@]+", re.UNICODE)


_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}


class NamingError(ValueError):
    pass


def _split(field: str) -> tuple[str, str | None]:
    """``(expression, format)`` of what is between the braces; a date format (``%...``) is everything after the first colon
    (``{date:%H:%M}``)."""
    i = field.find(":%")
    if i >= 0:
        return field[:i].strip(), field[i + 1:].strip()
    if ":" in field:
        expr, spec = field.rsplit(":", 1)
        if _SPEC.match(spec.strip()) and spec.strip():
            return expr.strip(), spec.strip()
    return field.strip(), None


def _names_in(part: str) -> list[str]:
    return [n for f in _ANY.findall(part) for n in _IDENT.findall(_split(f)[0])]


def unknown(parts: list[str]) -> list[str]:
    """The variables written in the parts that do not exist."""
    return sorted({m for p in parts for m in _names_in(p) if m not in NAMES})


#: the date variables: the key of ``vals`` that holds the whole date and time (ISO), for a date format ``{date:%d.%m.%y}``
WHEN = {"date": "date@", "time": "date@", "project_date": "project_date@", "project_time": "project_date@"}


def _when_text(expr: str, spec: str, vals: dict) -> str:
    raw = vals.get(WHEN.get(expr, ""), "")
    try:
        when = _dt.datetime.fromisoformat(str(raw))
    except ValueError:
        return str(vals.get(expr, ""))
    try:
        return when.strftime(spec)
    except ValueError:
        return str(vals.get(expr, ""))


def project_created(project) -> _dt.datetime:
    """When the project was made: kept in it (``metadata["created"]``); a project from before that has the time of its
    file, else now."""
    raw = project.metadata.get("created") if isinstance(getattr(project, "metadata", None), dict) else None
    if isinstance(raw, str):
        try:
            return _dt.datetime.fromisoformat(raw)
        except ValueError:
            pass
    path = getattr(project, "path", None)
    try:
        if path is not None:
            return _dt.datetime.fromtimestamp(path.stat().st_mtime)
    except OSError:
        pass
    return _dt.datetime.now()


def when_values(now: _dt.datetime | None = None, created: _dt.datetime | None = None) -> dict:
    """The date variables: today and when the project was made."""
    now = now or _dt.datetime.now()
    created = created or now
    return {"date": now.strftime("%Y-%m-%d"), "time": now.strftime("%H%M"), "date@": now.isoformat(timespec="seconds"),
            "project_date": created.strftime("%Y-%m-%d"), "project_time": created.strftime("%H%M"),
            "project_date@": created.isoformat(timespec="seconds")}


def _formatted(value: float, spec: str | None) -> str:
    m = _SPEC.match(spec or "")
    if not m:
        return f"{value:g}" if value != int(value) else str(int(value))
    zero, width, dec = m.group(1), int(m.group(2) or 0), m.group(3)
    text = f"{value:.{int(dec)}f}" if dec is not None else (str(int(round(value))) if abs(value - round(value)) < 1e-9 else f"{value:g}")
    if width:
        neg = text.startswith("-")
        body = text[1:] if neg else text
        body = body.rjust(width - (1 if neg else 0), "0")            # (zeros in front: 1 -> 001)
        text = ("-" if neg else "") + body
    return text


def field_text(field: str, vals: dict) -> str:
    """What one ``{...}`` of a prefix becomes."""
    from ..core import calc
    expr, spec = _split(field)
    if spec is not None and spec.startswith("%") and expr in WHEN:
        return _when_text(expr, spec, vals)
    if _IDENT.fullmatch(expr):
        raw = str(vals.get(expr, ""))
        if spec is None:
            return raw
        try:
            return _formatted(float(raw.replace(",", ".")), spec)
        except ValueError:
            m = _SPEC.match(spec)                                    # (a text: only the width is kept, zeros in front)
            return raw.rjust(int(m.group(2) or 0), "0") if m and raw else raw
    nums = {}
    for k, v in vals.items():
        try:
            nums[k] = float(str(v).replace(",", "."))
        except ValueError:
            pass
    v = calc.evaluate(expr, nums)
    return "" if v is None else _formatted(v, spec)


def fill(template: str, vals: dict) -> str:
    """A text with ``{variables}`` of ``vals`` put in (sums and formats too: ``{sheet_number:02}``, ``{diameter*2}``); a brace of a
    name ``vals`` does not have stays as it is. For the names of tools, toolpath packages and their groups."""
    if "{" not in (template or ""):
        return template or ""
    return _ANY.sub(lambda m: field_text(m.group(1), vals)
                    if all(n in vals for n in _IDENT.findall(_split(m.group(1))[0])) else m.group(0), template)


def check(parts, sep: str = DEFAULT_SEP) -> tuple[list[str], str]:
    """``(parts, separator)`` cleaned, or :class:`NamingError` with what is wrong."""
    if parts is None:
        parts = DEFAULT_PARTS
    if not isinstance(parts, (list, tuple)) or not all(isinstance(p, str) for p in parts):
        raise NamingError("the parts of the name must be a list of texts")
    parts = [p.strip() for p in parts if p.strip()][:MAX_PARTS] or list(DEFAULT_PARTS)
    if not isinstance(sep, str) or len(sep) > 4 or _BAD.search(sep.replace(" ", "")):
        raise NamingError("the separator is at most 4 characters, none of them a path character")
    bad = unknown(parts)
    if bad:
        raise NamingError("unknown variable(s): " + ", ".join("{" + b + "}" for b in bad))
    return parts, sep


def _revision_text(revision) -> str:
    try:
        return "" if revision is None else str(int(revision))
    except (TypeError, ValueError, OverflowError):
        return ""


def values(project_name: str = "", sheet_name: str = "", sheet_number: int = 1, sheet_count: int = 1, post_name: str = "",
           group: str = "", toolpath_count: int = 0, tool_number=None, tool_name: str = "", thickness=None,
           width=None, height=None, now: _dt.datetime | None = None, tool_diameter=None, toolpath_name: str = "",
           safe_z=None, cut_depth=None, sheet_group: str = "", revision=None,
           created: _dt.datetime | None = None) -> dict:
    """The value of every variable (as text); ``created``: when the project was made (else ``now``)."""
    now = now or _dt.datetime.now()

    def num(v):
        return "" if v is None else f"{v:g}"
    return {"project_name": project_name, "sheet_name": sheet_name, "sheet_number": str(sheet_number),
            "sheet_count": str(sheet_count), "post_name": post_name, "group": group, "toolpath_count": str(toolpath_count),
            "tool_number": "" if tool_number is None else str(tool_number), "tool_name": tool_name,
            "material_thickness": num(thickness), "sheet_width": num(width), "sheet_height": num(height),
            **when_values(now, created), "tool_diameter": num(tool_diameter),
            "toolpath_name": toolpath_name, "safe_z": num(safe_z), "cut_depth": num(cut_depth), "sheet_group": sheet_group,
            "revision": _revision_text(revision)}


def ascii_text(text: str) -> str:
    """``text`` with letters like ı, ş, ğ, ü, ö, ç written as i, s, g, u, o, c, and nothing else outside ASCII. Machine
    controllers and the USB sticks they read often cannot open a file whose name has such a letter (it was shown empty),
    and write a ? for it inside the file."""
    import unicodedata
    text = text.replace("ı", "i").replace("İ", "I").replace("ß", "ss").replace("ø", "o").replace("Ø", "O")
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if ord(ch) < 128)


def clean(text: str) -> str:
    """A text that can be (a part of) a file name: ASCII letters, digits and a few signs (ı is i, ş is s ...), the rest
    becomes ``_``."""
    out = _BAD.sub("_", ascii_text(text)).strip(" ._")
    out = re.sub(r"_{2,}", "_", out)
    if out.split(".")[0].upper() in _RESERVED:            # (CON, NUL ... are not file names on Windows)
        out = "_" + out
    return out


def render(parts, vals: dict, sep: str = DEFAULT_SEP) -> str:
    """The name: every part with its variables put in, empty parts left out, the rest joined by ``sep``; at most 120
    characters, never empty."""
    parts, sep = check(parts, sep)
    done = []
    for p in parts:
        t = clean(_ANY.sub(lambda m: field_text(m.group(1), vals), p))
        if t:
            done.append(t)
    return (sep.join(done) or "job")[:120]


def own_name(name: str, taken: set[str]) -> str:
    """``name`` (with its extension, and the folder it is in), or with ``_2``, ``_3`` ... after it when a file of the same save has
    that name: never the name of another file, whatever that one is called. ``taken`` (lower case: Windows sees no
    difference) gets the name given."""
    head, slash, last = name.rpartition("/")
    stem, dot, ext = last.rpartition(".")
    if not dot:
        stem, ext = last, ""
    out, n = name, 1
    while out.lower() in taken:
        n += 1
        out = f"{head}{slash}{stem}_{n}{dot}{ext}"
    taken.add(out.lower())
    return out


def uses(parts, *names: str) -> bool:
    """Whether a variable of ``names`` is written in the parts."""
    return any(m in names for p in parts or [] for m in _names_in(p))


def joined(items) -> str:
    """Several values of one variable (the toolpaths of a file): each once, in order, joined by ``+``."""
    out = []
    for v in items:
        t = "" if v is None else (f"{v:g}" if isinstance(v, float) else str(v))
        if t and t not in out:
            out.append(t)
    return JOIN.join(out)


def calculated_depth(tps) -> float | None:
    """How deep the calculated toolpaths ``tps`` really cut: the lowest point of their moves, below the surface (None: they
    have no cuts). It is what the G-code goes to, so a name made of it cannot say another depth than the file cuts."""
    from ..cam.moves import ArcMove, DrillCycle, Feed
    low = [m.z for tp in tps for m in getattr(tp, "moves", None) or [] if isinstance(m, (Feed, ArcMove, DrillCycle))]
    return round(max(0.0, -min(low)), 3) + 0.0 if low else None


def planned_depth(project, tdef, sheet=None) -> float | None:
    """How deep the settings of a toolpath send the tool (a cut through: the thickness, never the hidden cut depth)."""
    thick = project.sheet_thickness(sheet) if sheet is not None else project.material.thickness
    cls = project_op(tdef)
    if cls is None:
        d = tdef.params.get("cut_depth")
        return float(d) if isinstance(d, (int, float)) else None
    return cls(tdef.params).planned_depth(thick, tdef.tool)


def _depths(project, sheet, tps) -> list[float]:
    """The depth of every toolpath of a file, in their order (the passes of one toolpath count as one)."""
    by: dict = {}
    for tp in tps:
        by.setdefault(getattr(tp, "def_id", None) or id(tp), []).append(tp)
    out = []
    for key, mine in by.items():
        d = calculated_depth(mine)
        tdef = project.toolpath(key) if isinstance(key, str) else None
        if d is None and tdef is not None:
            d = planned_depth(project, tdef, sheet)
        if d is not None:
            out.append(float(d))
    return out


def values_for(project, sheet, index: int, count: int, post_name: str, group: str, tps, revision=None,
               now: _dt.datetime | None = None, segment: str | None = None, segment_sep: str | None = None,
               stack: bool = True) -> dict:
    """The variables for a file holding the calculated toolpaths ``tps`` (every toolpath of the file counts: names, tools
    and depths are joined with ``+``, the safe Z is the highest)."""
    defs = [project.toolpath(t.def_id) for t in tps]
    safe = [t.safe_z for t in tps] or [project.material.safe_z]      # (the one they were calculated with: it is in the file)
    v = values(project.name, sheet.name, index, count, post_name, group, len(tps), None, "", project.sheet_thickness(sheet),
               sheet.width, sheet.height, now=now, sheet_group=sheet.group, revision=revision, safe_z=max(safe),
               created=project_created(project))
    v.update({"tool_number": joined(t.tool.number for t in tps), "tool_name": joined(t.tool.label for t in tps),
              "tool_diameter": joined(float(t.tool.diameter) for t in tps),
              "toolpath_name": joined(toolpath_name(project, d, sheet) if d is not None else t.name for d, t in zip(defs, tps)),
              "cut_depth": joined(_depths(project, sheet, tps))})
    v["segments"] = segments(project, sheet, list(tps), segment or DEFAULT_SEGMENT,
                             DEFAULT_SEGMENT_SEP if segment_sep is None else segment_sep, stack)
    return v



# ------------------------------------------------------------------------------------------------------------------
# names of toolpaths: the same {variables}, sums and formats as the prefixes, with the toolpath's own values

TOOLPATH_VARIABLES: list[dict] = [{"name": n, "text": {"en": en, "tr": tr}} for n, en, tr in [
    ("tool_name", "Name of the tool", "Takımın adı"), ("tool_number", "Number of the tool", "Takımın numarası"),
    ("tool_diameter", "Diameter of the tool", "Takımın çapı"),
    ("feed_rate", "Feed rate (mm/min)", "İlerleme hızı (mm/dk)"), ("plunge_rate", "Plunge rate (mm/min)", "Dalma hızı (mm/dk)"),
    ("spindle_speed", "Spindle speed (rpm)", "Devir (dev/dk)"), ("stepdown", "Stepdown", "Paso derinliği"),
    ("cut_depth", "Cut depth", "Kesim derinliği"), ("allowance", "Allowance", "Pay"),
    ("material_thickness", "Thickness of the material", "Malzeme kalınlığı"), ("safe_z", "Safe Z", "Güvenli Z"),
    ("operation", "Kind of toolpath", "Takım yolu türü"), ("group", "Group", "Grup"),
    ("sheet_group", "Sheet group (the toolpath's own, else that of the sheet shown)", "Sac grubu (takım yolununki, yoksa gösterilen sacınki)"),
    ("sheet_name", "Name of the sheet shown", "Gösterilen sacın adı"), ("sheet_number", "Number of the sheet shown (1, 2 ...)", "Gösterilen sacın numarası (1, 2 ...)"),
    ("project_name", "Name of the project", "Projenin adı"),
    ("revision", "Revision number of the G-code (as the next save takes it)", "G-code revizyon numarası (bir sonraki kayıttaki)"),
    ("date", "Date of today (2026-11-18; {date:%d.%m.%y}: 18.11.26)", "Bugünün tarihi (2026-11-18; {date:%d.%m.%y}: 18.11.26)"),
    ("time", "Time now (0930)", "Şu anki saat (0930)"),
    ("project_date", "Date the project was made (2026-11-02)", "Projenin oluşturulduğu tarih (2026-11-02)"),
    ("project_time", "Time the project was made (1415)", "Projenin oluşturulduğu saat (1415)"),
]]
TOOLPATH_NAMES = {v["name"] for v in TOOLPATH_VARIABLES}


def toolpath_values(project, tdef, sheet=None) -> dict:
    """The value of every toolpath variable (as text); a feed rate per minute (``{feed_rate/60}`` is per second)."""
    def num(v):
        return "" if v is None else f"{float(v):g}"
    t = tdef.tool
    thick = project.sheet_thickness(sheet) if sheet is not None else project.material.thickness
    depth = planned_depth(project, tdef, sheet)
    return {"tool_name": t.label, "tool_number": str(t.number), "tool_diameter": num(t.diameter),
            "feed_rate": num(t.feed_rate), "plunge_rate": num(t.plunge_rate), "spindle_speed": num(t.spindle_speed),
            "stepdown": num(t.stepdown), "cut_depth": num(depth) if isinstance(depth, (int, float)) else "",
            "allowance": num(tdef.params.get("allowance")) if isinstance(tdef.params.get("allowance"), (int, float)) else "",
            "material_thickness": num(thick), "safe_z": num(tdef.safe_z if tdef.safe_z is not None else project.material.safe_z),
            "operation": tdef.op, "group": tdef.group or "",
            # (a toolpath not kept to a group of sheets takes the group of the sheet it is shown on: the same toolpath reads
            # "Pleksi" on a sheet of that group and nothing on a sheet of none)
            "sheet_group": tdef.sheet_group or (getattr(sheet, "group", "") if sheet is not None else "") or "",
            "sheet_name": getattr(sheet, "name", "") if sheet is not None else "",
            "sheet_number": next((str(i + 1) for i, s in enumerate(project.sheets) if sheet is not None and s.id == sheet.id), ""),
            "project_name": project.name, "revision": _revision_text(_revision_of(project, sheet, tdef)),
            **when_values(created=project_created(project))}


def _revision_of(project, sheet, tdef=None):
    from . import revision
    try:
        return revision.for_sheet(project, sheet, toolpath=tdef)
    except Exception:  # noqa: BLE001  (a name is never worth an error)
        return None


def toolpath_name(project, tdef, sheet=None) -> str:
    """The name of a toolpath as it is shown and written: ``{variables}``, sums and formats put in
    (``Profile Ø{tool_diameter} F{feed_rate/60:.1}`` -> ``Profile Ø6 F80.0``). A name without braces is as it is."""
    name = tdef.name or ""
    if "{" not in name:
        return name
    try:
        vals = toolpath_values(project, tdef, sheet)
    except Exception:  # noqa: BLE001  (a name is never worth an error)
        return name
    return _ANY.sub(lambda m: field_text(m.group(1), vals) if all(n in TOOLPATH_NAMES for n in _IDENT.findall(_split(m.group(1))[0]))
                    else m.group(0), name)



# ------------------------------------------------------------------------------------------------------------------
# a file name made of the toolpaths of the file: {segments}
#
# Every toolpath is a part of the name (``i_oyma2s1z10``). The name of the toolpath is written without its digits
# (``oyma01`` -> ``oyma``), so the numbers of a part start with its depth. Toolpaths that come one after the other with the
# same settings (name, side, depths, allowance, safe Z, tool) are stacked into one part with how many there are
# (``i_oyma2s1z10m3``): grouping by order, on by default. A part is written by the part template: its {variables} and its
# [optional pieces], a piece in brackets being left out when a variable in it has no value (``[s{step}]`` only when the cut
# takes more than one pass, ``[a{allowance}]`` only with an allowance, ``[m{count}]`` only for more than one toolpath).

DEFAULT_SEGMENT = "{side}_{name}{depth}[a{allowance}][s{step}]z{safe_z}[m{count}]"
DEFAULT_SEGMENT_SEP = "-"
SEGMENT_VARIABLES: list[dict] = [{"name": n, "text": {"en": en, "tr": tr}} for n, en, tr in [
    ("side", "i inside, o outside, a along the line (p pocket, d drill, v v-carve, e engrave ...)",
     "i iç, o dış, a çizgi üstü (p cep, d delik, v v-oyma, e gravür ...)"),
    ("name", "Name of the toolpath, without its digits (oyma01: oyma)", "Takım yolunun adı, rakamları olmadan (oyma01: oyma)"),
    ("depth", "Depth (a cut through: the thickness)", "Derinlik (boydan boya: kalınlık)"),
    ("allowance", "Allowance, only when it is not 0 (+ bigger, - smaller)", "Pay, 0 değilse (+ büyük, - küçük)"),
    ("final_depth", "Depth the tool goes to (with the cut below the bottom)", "Takımın indiği derinlik (alt taşma ile)"),
    ("step", "Depth of a pass, only when there is more than one", "Paso derinliği, birden fazla paso varsa"),
    ("stepdown", "Depth of a pass", "Paso derinliği"), ("passes", "How many passes", "Kaç paso"),
    ("safe_z", "Safe Z", "Güvenli Z"), ("count", "How many toolpaths are stacked, only when more than one",
                                           "Kaç takım yolu toplandı, birden fazlaysa"),
    ("tool_diameter", "Diameter of the tool", "Takımın çapı"), ("tool_number", "Number of the tool", "Takımın numarası"),
    ("group", "Group", "Grup"), ("feed_rate", "Feed rate (mm/min)", "İlerleme hızı (mm/dk)"),
]]
SEGMENT_NAMES = {v["name"] for v in SEGMENT_VARIABLES}
_SIDE_OF_OP = {"pocket": "p", "drill": "d", "vcarve": "v", "engrave": "e", "fluting": "f", "inlay": "n"}
_OPTIONAL = re.compile(r"\[([^\[\]]*)\]")
_DIGITS = re.compile(r"\d+")


def name_without_digits(name: str) -> str:
    """The name of a toolpath for {segments}: its digits are left out (``oyma01`` -> ``oyma``, ``kesim_2`` -> ``kesim``),
    so the numbers of a part are its depths; a name of digits only stays as it is."""
    out = re.sub(r"[ _\-.]{2,}", lambda m: m.group(0)[0], _DIGITS.sub("", name or "")).strip(" _-.")
    return out or (name or "")


def group_order(project, tps: list) -> list:
    """The toolpaths of a file with the ones of a group one after the other (where the first of them is): a group is cut
    together. Toolpaths without a group keep their place."""
    out, placed = [], set()
    for tp in tps:
        if id(tp) in placed:
            continue
        d = project.toolpath(tp.def_id)
        g = d.group if d is not None else ""
        same = [x for x in tps if id(x) not in placed and g and (project.toolpath(x.def_id) or d).group == g] if g else [tp]
        for x in same:
            out.append(x)
            placed.add(id(x))
    return out


def _segment_values(project, sheet, tdef, tp) -> dict:
    from ..core.params import resolve
    def num(v):
        return "" if v is None else f"{float(v):g}"
    params = tdef.params if tdef is not None else {}
    op_cls = project_op(tdef)
    v = resolve(op_cls.params(), params) if op_cls is not None else dict(params)
    thick = project.sheet_thickness(sheet)
    real = calculated_depth([tp]) if tp is not None else None         # (what is in the file, before what the settings say)
    plan = (planned_depth(project, tdef, sheet) if tdef is not None else None) or 0.0
    final = plan if real is None else real
    depth = thick if v.get("through") and abs(final - plan) < 1e-3 else final
    tool = tp.tool if tp is not None else tdef.tool
    sd = float(v.get("stepdown") or 0.0) or max(0.01, float(tool.stepdown or 0.0) or final or 1.0)
    start = float(v.get("start_depth") or 0.0)
    passes = max(1, math.ceil((final - start) / sd - 1e-9)) if final > start else 0
    side = {"outside": "o", "inside": "i", "on": "a"}.get(v.get("side"), "") if "side" in v else ""
    side = side or _SIDE_OF_OP.get(tdef.op if tdef is not None else "", (tdef.op[:1] if tdef is not None else ""))
    safe = tp.safe_z if tp is not None else tdef.safe_z if tdef is not None and tdef.safe_z is not None else project.material.safe_z
    allowance = float(v.get("allowance") or 0.0) if "allowance" in v else 0.0
    name = toolpath_name(project, tdef, sheet) if tdef is not None else (tp.name if tp else "")
    return {"side": side, "name": name_without_digits(name), "op": tdef.op if tdef is not None else "",
            "allowance": num(allowance) if abs(allowance) > 1e-9 else "", "depth": num(depth), "final_depth": num(final), "stepdown": num(sd), "step": num(sd) if passes > 1 else "",
            "passes": str(passes), "safe_z": num(safe), "count": "", "tool_diameter": num(tool.diameter),
            "tool_number": str(tool.number), "group": (tdef.group if tdef is not None else "") or "",
            "feed_rate": num(tool.feed_rate)}


def project_op(tdef):
    if tdef is None:
        return None
    from ..core.registry import REGISTRY
    return REGISTRY.operations.get(tdef.op)


def render_segment(template: str, vals: dict) -> str:
    """One part: the [optional pieces] whose variables have a value, then the {variables} (sums and formats as anywhere)."""
    def opt(m):
        names = [n for f in _ANY.findall(m.group(1)) for n in _IDENT.findall(_split(f)[0])]
        return m.group(1) if all(str(vals.get(n, "")) not in ("", "0") for n in names) else ""
    text = _OPTIONAL.sub(opt, template or DEFAULT_SEGMENT)
    return _ANY.sub(lambda m: field_text(m.group(1), vals), text)


STACK_KEYS = ("op", "name", "side", "depth", "final_depth", "stepdown", "allowance", "safe_z", "tool_diameter", "tool_number")


def segments(project, sheet, tps: list, template: str = DEFAULT_SEGMENT, sep: str = DEFAULT_SEGMENT_SEP,
             stack: bool = True) -> str:
    """The parts of the toolpaths ``tps`` (in their order) joined by ``sep``. With ``stack`` (grouping by order) toolpaths
    that come one after the other with the same settings (:data:`STACK_KEYS`: name without digits, side, depths, allowance,
    safe Z, tool) are one part with their number (``count``); one that differs in anything starts a part of its own."""
    parts: list[tuple[tuple, dict, int]] = []       # (key of what is alike, values, how many)
    for tp in tps:
        d = project.toolpath(tp.def_id)
        v = _segment_values(project, sheet, d, tp)
        key = tuple(v[k] for k in STACK_KEYS)
        if stack and parts and parts[-1][0] == key:
            k, pv, n = parts[-1]
            parts[-1] = (k, pv, n + 1)
            continue
        parts.append((key, v, 1))
    out = []
    for _k, v, n in parts:
        v = dict(v)
        if n > 1:
            v["count"] = str(n)
        out.append(clean(render_segment(template, v)))
    return (sep if sep is not None else DEFAULT_SEGMENT_SEP).join(x for x in out if x)
