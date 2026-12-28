"""Templates of toolpaths (``.icamtpl``): the toolpaths of a project, to have them in another one.

A toolpath of layers is kept with the names of its layers and machines the layers of those names in the other project. One of
chosen vectors has nothing there to machine: it comes without vectors, for the person to choose them (it is not put on their
layer, where it would cut more than was chosen). The order of the cuts and the group of sheets are of the old project: a
toolpath takes the side of the sheet that is open."""
from __future__ import annotations

import json

from ..core.document import new_id, toolpath_from_dict, toolpath_to_dict

FORMAT = "iyicam-toolpaths"


def dump(project) -> str:
    """The toolpaths of the project as the text of a template."""
    layers = {layer.id: layer.name for layer in project.layers}
    data = []
    for t in project.toolpaths:
        d = toolpath_to_dict(t)
        d["selection"]["layer_names"] = [layers.get(i, "") for i in t.selection.layer_ids]
        d["selection"]["vectors"] = []
        data.append(d)
    return json.dumps({"format": FORMAT, "toolpaths": data}, indent=1)


def read(text: str) -> list[tuple]:
    """``[(toolpath, names of its layers)]`` of a template; ValueError, KeyError, TypeError or AttributeError when it is none."""
    data = json.loads(text)
    if not isinstance(data, dict) or "toolpaths" not in data:
        raise ValueError("this is not a toolpath template")
    return [(toolpath_from_dict(d), [str(n) for n in d.get("selection", {}).get("layer_names", []) if n]) for d in data["toolpaths"]]


def add(project, items: list[tuple], sheet=None) -> tuple[list, int]:
    """Put what :func:`read` gave in the project (``sheet``: the one that is open). The toolpaths, and how many of them wait for
    their vectors to be chosen."""
    from ..core.scope import scope_of
    side = scope_of(sheet)
    groups = {s.group for s in project.sheets if s.group and not s.isolated}
    there = {layer.name: layer for layer in (project.layers_for(sheet) if sheet is not None else project.layers)}

    def layer(name: str) -> str:
        if name not in there:
            there[name] = project.add_layer(name)
            there[name].sheet_group = side
        return there[name].id

    made, waiting = [], 0
    for t, names in items:
        t.id = new_id()
        t.sheet_ids = None
        t.sheet_group = side or (t.sheet_group if t.sheet_group in groups else "")
        for k in ("order", "auto_order"):                # (the order set by hand is of vectors that are not here)
            t.sequence.pop(k, None)
        t.selection.vector_ids = []
        t.selection.layer_ids = [layer(n) for n in names] if t.selection.mode == "layers" else []
        waiting += t.selection.mode != "layers"
        project.toolpaths.append(t)
        made.append(t)
    return made, waiting
