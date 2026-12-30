"""Other vectors for a toolpath that is there already: which ones it cuts, and where it is calculated then."""
from __future__ import annotations

from .document import Project, Selection, ToolpathDef
from .scope import is_isolated, scope_of


def place(project: Project, sheet_group: str, sheet_ids: list[str] | None, vector_ids: list[str]) -> tuple[str, list[str] | None]:
    """The ``sheet_group`` and ``sheet_ids`` of a toolpath of these vectors: as they are when every one of the vectors is on
    a sheet it is calculated on, else those of the side of the project the vectors are on (a toolpath kept to one sheet
    left out what was added on another, one of the project never cut a vector of an isolated sheet: both without a word)."""
    ids = set(vector_ids)
    holding = [s for s in project.sheets if any(v.id in ids for v in s.vectors)]
    if not holding:
        return sheet_group, sheet_ids
    side = sheet_group if is_isolated(project, sheet_group) else ""
    sides = list(dict.fromkeys(scope_of(s) for s in holding))
    if side not in sides:
        return sides[0], None
    here = [s for s in holding if scope_of(s) == side]
    if sheet_ids is not None:
        inside = all(s.id in sheet_ids for s in here)
    else:
        inside = not sheet_group or all(s.group == sheet_group for s in here)
    return (sheet_group, sheet_ids) if inside else (side, None)


def give(project: Project, t: ToolpathDef, vector_ids: list[str]) -> None:
    """``t`` cuts these vectors from now on."""
    t.sheet_group, t.sheet_ids = place(project, t.sheet_group, t.sheet_ids, vector_ids)
    t.selection = Selection("vectors", list(vector_ids), [])


def can_join(project: Project, own: list[str], more: list[str]) -> bool:
    """Whether one toolpath can cut both: not when they are on different sides of the project (an isolated group)."""
    ids = set(own) | set(more)
    return len({scope_of(s) for s in project.sheets if any(v.id in ids for v in s.vectors)}) <= 1
