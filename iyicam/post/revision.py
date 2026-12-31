"""The revision number of the saved G-code: when it counts up is a rule chosen by the person.

The numbers are kept in the project (``metadata["revisions"]``): ``project``, ``groups`` (by sheet group) and ``sheets`` (by
sheet id) and ``sets`` (by the toolpaths saved together) hold the number the next save uses; ``last`` holds what the last save of every scope was (its number, a fingerprint
of what was saved and the day). The rule (``rule``) and the scope (``scope``) are kept there too, so the project counts the same
way wherever it is opened.

The scope ``set`` counts for every combination of toolpaths: what is in a file decides whose number it takes. K1 saved alone twice
is at its third revision, K1 together with C1 at its first.

The rules:

* ``every``   – every save is a new revision (the number counts up after the save);
* ``changed`` – a new revision only when the toolpaths saved (or what they cut) changed since the last save;
* ``daily``   – a new revision on the first save of a day; the saves after it on that day keep its number;
* ``never``   – the number does not count by itself: it is typed.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json

RULES: list[dict] = [{"id": i, "text": {"en": en, "tr": tr}} for i, en, tr in [
    ("every", "on every save", "her kayıtta"),
    ("changed", "only when the toolpaths changed", "yalnızca takım yolları değişince"),
    ("daily", "once a day (the first save of a day)", "günde bir kez (günün ilk kaydında)"),
    ("never", "never (typed by hand)", "hiçbir zaman (elle yazılır)"),
]]
RULE_IDS = [r["id"] for r in RULES]
SCOPES = ("set", "project", "group", "sheet")
DEFAULT_RULE = "every"
DEFAULT_SCOPE = "set"
VERSION = 2                 # (a scope kept before combinations were counted was the only choice there was: it is not one)


def book(project) -> dict:
    """The revision numbers of the project (made when there are none yet)."""
    r = project.metadata.setdefault("revisions", {"project": 1, "groups": {}})
    r.setdefault("project", 1)
    for k in ("groups", "sheets", "sets", "last"):
        if not isinstance(r.get(k), dict):
            r[k] = {}
    return r


def _read(project) -> dict:
    """The revision numbers to read (nothing is added to the project)."""
    r = project.metadata.get("revisions") if isinstance(getattr(project, "metadata", None), dict) else None
    r = r if isinstance(r, dict) else {}
    return {"project": r.get("project", 1), **{k: (r.get(k) if isinstance(r.get(k), dict) else {})
                                               for k in ("groups", "sheets", "sets", "last")}}


def rule_of(project, default: str | None = None) -> str:
    r = project.metadata.get("revisions")
    rule = r.get("rule") if isinstance(r, dict) else None
    return rule if rule in RULE_IDS else (default if default in RULE_IDS else DEFAULT_RULE)


def scope_of(project, default: str | None = None) -> str:
    r = project.metadata.get("revisions")
    scope = r.get("scope") if isinstance(r, dict) and r.get("version") == VERSION else None
    return scope if scope in SCOPES else (default if default in SCOPES else DEFAULT_SCOPE)


def set_rule(project, rule: str | None = None, scope: str | None = None) -> None:
    r = book(project)
    if rule in RULE_IDS:
        r["rule"] = rule
    if scope in SCOPES:
        r["scope"], r["version"] = scope, VERSION


def key_for(scope: str, sheet, toolpaths=()) -> str:
    """Which number a file takes: the project's, that of the sheet's group, the sheet's, or that of the toolpaths in it
    (``toolpaths``: their ids, in any order)."""
    if scope == "set":
        return f"set:{sheet.id if sheet is not None else ''}:" + "+".join(sorted(set(toolpaths)))
    if scope == "sheet" and sheet is not None:
        return "sheet:" + sheet.id
    if scope == "group" and sheet is not None and getattr(sheet, "group", ""):
        return "group:" + sheet.group
    return "project"


def _int(v, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):
        return default


def stored(project, key: str) -> int:
    """The number kept for a scope (a sheet or group never saved: the project's)."""
    r = _read(project)
    base = _int(r.get("project"), 1)
    if key.startswith("set:"):                         # (a combination never saved starts at 1)
        return _int(r["sets"].get(key[4:]), 1)
    if key.startswith("sheet:"):
        return _int(r["sheets"].get(key[6:]), base)
    if key.startswith("group:"):
        return _int(r["groups"].get(key[6:]), base)
    return base


def set_stored(project, key: str, n: int) -> None:
    r = book(project)
    if key.startswith("set:"):
        r["sets"][key[4:]] = int(n)
    elif key.startswith("sheet:"):
        r["sheets"][key[6:]] = int(n)
    elif key.startswith("group:"):
        r["groups"][key[6:]] = int(n)
    else:
        r["project"] = int(n)


def fingerprint(project, items) -> str:
    """What was saved, for the rule ``changed``: the sheets and, in their order, the toolpaths of the files with everything
    they are calculated from (their settings, tool, the material and the vectors they cut; not their names). ``items``:
    ``[(sheet, calculated toolpaths)]``."""
    from ..cam.store import toolpath_signature
    sigs: dict[str, str] = {}
    out = []
    for sheet, tps in items:
        ids = []
        for tp in tps:
            d = project.toolpath(tp.def_id)
            if d is None:
                continue
            if d.id not in sigs:
                sigs[d.id] = toolpath_signature(project, d, everything=True)
            ids.append([d.id, sigs[d.id]])
        out.append([sheet.id, ids])
    return hashlib.sha1(json.dumps(out, separators=(",", ":")).encode()).hexdigest()


def today(now: _dt.datetime | None = None) -> str:
    return (now or _dt.datetime.now()).strftime("%Y-%m-%d")


def to_use(project, key: str, rule: str | None = None, fp: str | None = None, now: _dt.datetime | None = None) -> int:
    """The number the next save of a scope takes by the rule. With ``changed`` and ``daily`` the number of the last save is
    kept, and is one more when what is saved changed (``fp``) or the day is another one. A number that was typed since the
    last save (not the one that save had) is taken as it is."""
    rule = rule or rule_of(project)
    n = stored(project, key)
    if rule in ("changed", "daily"):
        last = _read(project)["last"].get(key)
        if isinstance(last, dict) and _int(last.get("revision"), -1) == n:
            if rule == "changed" and fp is not None and last.get("hash") != fp:
                n += 1
            elif rule == "daily" and last.get("day") != today(now):
                n += 1
    return n


def saved(project, key: str, used: int, rule: str | None = None, fp: str | None = None,
          now: _dt.datetime | None = None) -> int:
    """A save of a scope with the number ``used``: what is kept for the next one (``every``: one more; the other rules: the
    same, until the rule says it is a new revision). The number kept."""
    rule = rule or rule_of(project)
    nxt = used + 1 if rule == "every" else used
    set_stored(project, key, nxt)
    book(project)["last"][key] = {"revision": int(used), "hash": fp, "day": today(now)}
    return nxt


def counted(project, key: str) -> bool:
    """Whether a combination of toolpaths has a number of its own (it was saved, or its number was set)."""
    return key.startswith("set:") and key[4:] in _read(project)["sets"]


def last_save(project, key: str) -> dict | None:
    """What the last save of a scope was (``revision``, ``day``), or None."""
    last = _read(project)["last"].get(key)
    return last if isinstance(last, dict) else None


def for_sheet(project, sheet=None, now: _dt.datetime | None = None, toolpath=None) -> int:
    """The revision a toolpath name shows on a sheet (what the next save, of this toolpath alone, would take if nothing changes)."""
    return to_use(project, key_for(scope_of(project), sheet, [toolpath.id] if toolpath is not None else ()), now=now)
