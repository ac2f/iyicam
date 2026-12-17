"""The licence and disclaimer of iyiCAM (``locale/legal_<lang>.txt``): shown by the installer, asked once when the
program first opens (again when :data:`LEGAL_VERSION` goes up) and kept under Help > About.

G-code moves a machine: checking it before it runs, and the safety of the machine, are the person's who runs it.
The texts are samples to be filled in: ``[FIELDS]`` in brackets are left for the owner (see :func:`unfilled`)."""
from __future__ import annotations

import re
from pathlib import Path

LEGAL_VERSION = 1
_DIR = Path(__file__).resolve().parent / "locale"
_FIELD = re.compile(r"\[[A-ZÇĞİÖŞÜ0-9 ,/.-]{3,}\]")


def notice(lang: str = "tr") -> str:
    """The text in ``lang`` (Turkish when there is none in that language)."""
    for name in (f"legal_{lang}.txt", "legal_tr.txt"):
        try:
            return (_DIR / name).read_text(encoding="utf-8-sig")
        except OSError:
            continue
    return ""


def unfilled(text: str) -> list[str]:
    """The ``[FIELDS]`` still to be filled in."""
    return sorted(set(_FIELD.findall(text)))
