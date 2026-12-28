"""The language of the window: English (the program's own words) or a translation of them (``locale/<lang>.json``).

The program is written in English and keeps working in English: what is translated is only what a person sees.
:func:`tr` turns a text into the chosen language. A text that is made with values in it (``f"{n} holes placed"``)
is found by its pattern: the dictionary has ``"{0} holes placed"`` and the values are put back in their places
(``{0}`` ... in the translation, in the order the words of that language want them).

The dictionary is a plain JSON object, English -> translation; a text it does not have stays English."""
from __future__ import annotations

import json
import re
from pathlib import Path

LANGS = {"en": "English", "tr": "Türkçe"}
_DIR = Path(__file__).resolve().parent / "locale"

_lang = "en"
_table: dict[str, str] = {}
_loose: dict[str, str] = {}                            # (pieces of the texts: their lines, their words without &)
_templates: list[tuple[str, re.Pattern, str]] = []     # (the longest fixed part, the pattern, the translation)
_COUNTED = re.compile(r"\{0\} (cut\(s\)|(vector|sheet|part|toolpath|hole|layer|plate|shape|line|file|tool)(s\b|\(s\)))")   # ("Profile 1 cuts ..." does)
_cache: dict[str, str] = {}
_CACHE_MAX = 20000
_PH = re.compile(r"\{(\d+)\}")


def system_language() -> str:
    """The language of the computer, when there is a translation for it (else English)."""
    code = ""
    try:
        from PySide6.QtCore import QLocale
        code = QLocale.system().name().split("_")[0].lower()
    except Exception:  # noqa: BLE001  (no Qt: the command line)
        import locale
        try:
            code = (locale.getlocale()[0] or "").split("_")[0].lower()
        except (ValueError, TypeError):
            code = ""
        if code.startswith("turkish"):
            code = "tr"
    return code if code in LANGS else "en"


def resolve(setting: str | None) -> str:
    """The language a setting means: ``""`` / ``"auto"`` is the computer's."""
    return setting if setting in LANGS else system_language()


def language() -> str:
    return _lang


def set_language(lang: str) -> None:
    """Use ``lang`` from now on (a language without a dictionary is English)."""
    global _lang
    _table.clear()
    _loose.clear()
    _templates.clear()
    _cache.clear()
    _lang = lang if lang in LANGS else "en"
    if _lang == "en":
        return
    f = _DIR / f"{_lang}.json"
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _lang = "en"
        return
    for en, out in data.items():
        if not isinstance(out, str) or not out or en.startswith("//"):
            continue
        if _PH.search(en):
            _add_template(en, out)
        else:
            _table[en] = out
    for en, out in list(_table.items()):
        if "&" in en or en.endswith("..."):   # (a menu item's words alone: its tip, its window's title)
            a, b = _bare(en), _bare(out)
            _loose.setdefault(a, b)
            if a.endswith("...") and b.endswith("..."):
                _loose.setdefault(a[:-3], b[:-3])
        a, b = en.split("\n"), out.split("\n")
        if len(a) > 1 and len(a) == len(b):   # (a text of several lines: each line alone, as when it is put together)
            for x, y in zip(a, b):
                if x.strip() and not _PH.search(x):
                    _loose.setdefault(x, y)
    _templates.sort(key=lambda t: -len(t[0]))     # (the most specific first)


def _bare(t: str) -> str:
    """A menu text without its shortcut letter (``&&`` is a real ``&``)."""
    return t.replace("&&", "\0").replace("&", "").replace("\0", "&")


def _add_template(en: str, out: str) -> None:
    parts = _PH.split(en)              # literal, index, literal, index, ...
    rx, fixed = [], ""
    for i, p in enumerate(parts):
        if i % 2 == 0:
            lit = p.replace("{{", "{").replace("}}", "}")
            rx.append(re.escape(lit))
            if len(lit.strip()) > len(fixed):
                fixed = lit.strip()
        else:
            # ("{0} vectors" is a count: anything else before the word is the rest of a sentence that is not known,
            # "... inside some of the selected vectors", and only its last word would be translated)
            rx.append(f"(?P<g{p}>[^A-Za-z]*?)" if i == 1 and _COUNTED.match(en) else f"(?P<g{p}>.*?)")
    if not fixed:                      # (only values: it would match anything)
        return
    try:
        pat = re.compile("^" + "".join(rx) + "$", re.S)
    except re.error:
        return
    _templates.append((fixed, pat, out))


def _plain(s: str) -> str | None:
    t = _table.get(s)
    if t is not None:
        return t
    t = _loose.get(s)
    if t is not None:
        return t
    core = s.strip()
    if core and core != s:              # (the same words with spaces around them)
        t = _table.get(core) or _loose.get(core)
        if t is not None:
            i = s.index(core)
            return s[:i] + t + s[i + len(core):]
    for end in ("...", "…", ":"):       # (a name with "..." after it: a menu item that opens a window)
        if s.endswith(end) and len(s) > len(end):
            t = _table.get(s[:-len(end)]) or _loose.get(s[:-len(end)])
            if t is not None:
                return t + end
    return None


_NUMBERED = re.compile(r"Sheet \d+$")
_COUNTS = re.compile(r"\d+ [a-z]+(, \d+ [a-z]+)*$")


def _value(v: str) -> str:
    """A value put into a text: translated when it is a text of the program itself (a name of a choice ...)."""
    t = _plain(v)
    if t is None and _NUMBERED.match(v):    # (the name a sheet is given: "Sheet 2" as the list of sheets shows it)
        t = _by_template(v)
    if t is None and _COUNTS.match(v):  # (what the program counted, "1 open, 2 crossing": only when every word of it is known)
        got = [_plain(x) or _by_template(x) for x in v.split(", ")]
        t = ", ".join(got) if all(got) else None
    return t if t is not None else v


def _by_template(s: str, sep: str = "") -> str | None:
    """``sep``: only by a pattern that has it too (one of a single line, or of a single message, would take the others
    as a value of its)."""
    for fixed, pat, out in _templates:
        if fixed not in s or (sep and sep not in out):
            continue
        m = pat.match(s)
        if m is None:
            continue
        got = m.groupdict()
        if len(fixed) < 6:
            # (a pattern of a word or two, "Cut {0}": only when what is put in is a number or a word of the program,
            # else it would take any text that happens to begin with that word)
            if not all(not re.search(r"[A-Za-z]{2}", v) or _plain(v) is not None for v in got.values()):
                continue
        vals = {k[1:]: _value(v) for k, v in got.items()}
        return _PH.sub(lambda mm: vals.get(mm.group(1), mm.group(0)), out.replace("{{", "\0").replace("}}", "\1")) \
            .replace("\0", "{").replace("\1", "}")
    return None


_KEYS = re.compile(r"^(.*\S)( \(((Ctrl|Shift|Alt|Meta|Num)\+)*([A-Z0-9]|F\d{1,2}|Del|Esc|PgUp|PgDown|Home|End|Space|"
                   r"Tab|Enter|Return|Backspace|Ins|[\[\]`+\-=])(, ((Ctrl|Shift|Alt|Meta)\+)*\S+)*\))$")


def tr(s):
    """``s`` in the language of the window (``s`` itself when it is English or not known)."""
    if _lang == "en" or not isinstance(s, str) or not s:
        return s
    hit = _cache.get(s)
    if hit is not None:
        return hit
    head, tab, keys = s.partition("\t")
    if tab and "\n" not in s:           # (a menu item with its shortcut in the column on the right: "Cut\tCtrl+X")
        return tr(head) + tab + keys
    out = _plain(s)
    if out is None and any(c.isalpha() for c in s):
        m = _KEYS.match(s)              # (a tip with its keyboard shortcut after it: "Cut (Ctrl+X)")
        if m is not None and m.group(2)[2:-1].isdigit():      # ("... vectors (1)": a number, not a key, where the text has one)
            out = _by_template(s)
        if m is not None and out is None:
            head = tr(m.group(1))
            out = head + m.group(2) if head != m.group(1) else None
        for sep in ("\n", " · "):      # (a text put together of lines, a status of several messages: each on its own)
            if out is None and sep in s:
                out = _by_template(s, sep)
                parts = s.split(sep)
                done = [tr(x) for x in parts] if out is None else parts
                if done != parts:
                    out = sep.join(done)
        if out is None and s.startswith("⚠ "):
            out = "⚠ " + tr(s[2:])
        if out is None:
            out = _by_template(s)
    if out is None:
        out = s
    if len(_cache) > _CACHE_MAX:
        _cache.clear()
    _cache[s] = out
    return out
