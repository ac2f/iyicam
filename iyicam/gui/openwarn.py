"""The warning about vectors that are not closed (their last node is not on their first).

An open vector is nested as a thin line (other parts may go inside a frame whose corner does not quite meet), and a
pocket, a V-carving or a profile inside / outside leaves it out or cuts it on the line. Before nesting and before such a
toolpath the window says how many there are and how wide the widest gap is, and offers to close them (a line from the
end back to the start, as Vectors ▸ Close Vectors does), to select them (to look at them), or to go on.
"""
from __future__ import annotations

import math

from PySide6.QtWidgets import QCheckBox, QMessageBox

from ..core import vectorops
from ..i18n import tr
from ..core.geom import Line

MEMORY = "warn:open_vectors"          # (settings memory: {"off": true} when the warning is not wanted any more)


def open_contours(objects) -> list[tuple[object, int, float]]:
    """``(vector, contour index, gap mm)`` of every open contour of these vectors."""
    out = []
    for o in objects:
        for i, c in enumerate(o.contours):
            if not c.closed and c.segs:
                out.append((o, i, math.dist(c.start, c.end)))
    return out


def closable(c) -> bool:
    """A single straight line is not closed (a line back over itself has no inside)."""
    return not (len(c.segs) == 1 and isinstance(c.segs[0], Line))


def nearly_closed(c, gap: float) -> bool:
    """The ends a hair apart for the size of the vector: it was meant to be closed (a drawing exported with a gap)."""
    bb = c.bbox()
    return gap <= max(0.5, 0.02 * math.hypot(bb.width, bb.height))


def needs_closed(op, values: dict) -> bool:
    """Whether a toolpath of this kind with these settings works on the inside of closed vectors."""
    from ..cam.cutcheck import needs_closed as engine_needs_closed
    return engine_needs_closed(op, values)


def ask(parent, ctrl, objects, what: str) -> bool:
    """The warning for these vectors before ``what`` ("nesting", "this pocket toolpath" ...). True: go on (closed if
    asked); False: stop (also when the open vectors were selected to look at them)."""
    said, ids = decide(parent, ctrl, objects, what)
    if said == "select":
        ctrl.select(ids)
    return said == "go"


def decide(parent, ctrl, objects, what: str) -> tuple[str, list[str]]:
    """The warning of :func:`ask` and what was chosen: "go" (on; closed if asked), "select" (the open vectors are to be
    looked at: their ids come with it; nothing is selected here) or "cancel"."""
    found = open_contours(objects)
    if not found:
        return "go", []
    memo = ctrl.settings.recall(MEMORY)
    if memo.get("off"):
        return "go", []
    vectors = list({o.id: o for o, _, _ in found}.values())
    near = [g for o, i, g in found if nearly_closed(o.contours[i], g)]
    lines = len(found) - len(near)
    kinds = []
    if near:
        kinds.append(f"{len(near)} nearly closed (their ends {max(near):.3g} mm apart at most: meant to be closed)")
    if lines:
        kinds.append(f"{lines} open line(s) (the widest gap {max(g for o, i, g in found if not nearly_closed(o.contours[i], g)):.3g} mm)")
    effect = ("they are nested as thin lines: other parts may be placed inside a shape whose ends do not meet"
              if what == "nesting" else
              "the inside of an open vector is not known: it is left out or cut on the line")
    text = (f"{len(found)} contour(s) of {len(vectors)} vector(s) are not closed, their last node is not on their first: "
            + "; ".join(tr(k) for k in kinds) + ".\n\n" + tr(f"For {what} {effect}."))
    box = QMessageBox(QMessageBox.Warning, "Open vectors", text, QMessageBox.NoButton, parent)
    close_b = box.addButton("Close and continue", QMessageBox.AcceptRole)
    select_b = box.addButton("Select them", QMessageBox.ActionRole)
    go_b = box.addButton("Continue anyway", QMessageBox.DestructiveRole)
    box.addButton(QMessageBox.Cancel)
    box.setDefaultButton(close_b)
    box.setInformativeText("Close: a line is drawn from the end of each back to its start (Vectors ▸ Close Vectors); "
                           "a single straight line is left as it is.")
    again = QCheckBox("Do not warn me about open vectors again")
    box.setCheckBox(again)
    box.exec()
    clicked = box.clickedButton()
    if again.isChecked() and clicked in (close_b, go_b):
        ctrl.settings.remember(MEMORY, {"off": True})
    if clicked is close_b:
        close(ctrl, found)
        return "go", []
    if clicked is select_b:
        return "select", [o.id for o in vectors]
    return ("go" if clicked is go_b else "cancel"), []


def close(ctrl, found) -> int:
    """Close these open contours (one undo step); how many were closed."""
    todo = [(o, i) for o, i, _ in found if closable(o.contours[i])]
    if not todo:
        return 0
    by_vector: dict = {}
    for o, i in todo:
        by_vector.setdefault(id(o), (o, set()))[1].add(i)
    with ctrl.edit("Close open vectors"):
        for o, idx in by_vector.values():
            # (a gap of a hundredth or less is snapped shut, a wider one gets a line back to the start)
            o.contours = [vectorops.close(c, max(1e-3, min(0.01, math.dist(c.start, c.end)))) if i in idx else c
                          for i, c in enumerate(o.contours)]
    return len(todo)


def objects_of(ctrl, selection, sheets=None) -> list:
    """The vectors a toolpath's selection takes (its vectors, or every vector on its layers)."""
    sheets = ctrl.project.sheets if sheets is None else sheets
    if selection.mode == "layers":
        layers = set(selection.layer_ids)
        return [o for s in sheets for o in s.vectors if o.layer_id in layers]
    ids = set(selection.vector_ids)
    return [o for s in sheets for o in s.vectors if o.id in ids]


def which_vectors(parent, ctrl, name: str, own: list[str], chosen: list[str]) -> list[str] | None:
    """A toolpath that has vectors of its own is calculated again while others are selected on the drawing: which ones does it
    cut? The ids, or None to go back. (It kept its own and only a line in its window said so: what was selected for it was
    left out; and taken without a word, a toolpath opened to change a depth would be made of whatever was selected.)"""
    from ..core.tpvectors import can_join
    both = own + [i for i in chosen if i not in set(own)]
    box = QMessageBox(QMessageBox.Question, "Vectors of the toolpath",
                      f"The toolpath {name} cuts {len(own)} vector(s) of its own, but {len(chosen)} vector(s) are selected on the "
                      "drawing now.\n\nWhich ones should it cut?", QMessageBox.NoButton, parent)
    new_b = box.addButton(f"The selected ones ({len(chosen)})", QMessageBox.AcceptRole)
    # (all of its own are selected as well: the selected ones are both already)
    both_b = box.addButton(f"Its own and the selected ({len(both)})", QMessageBox.AcceptRole) \
        if len(own) < len(both) != len(chosen) and can_join(ctrl.project, own, chosen) else None
    own_b = box.addButton(f"Its own, as before ({len(own)})", QMessageBox.AcceptRole)
    back_b = box.addButton(QMessageBox.Cancel)
    box.setDefaultButton(new_b)
    box.setEscapeButton(back_b)
    box.exec()
    clicked = box.clickedButton()
    if clicked is new_b:
        return list(chosen)
    if both_b is not None and clicked is both_b:
        return both
    return list(own) if clicked is own_b else None


def refuse(parent, ctrl, problems) -> tuple[str, list[str]]:
    """Vectors that cannot be cut (on one another, parts closer together than the tool needs, a hole the tool does not
    fit in). Nothing that was set is lost: the toolpath is kept in the list with a warning on it ("keep"), and is made when
    the drawing is put right and it is calculated again; "select" keeps it and selects the vectors to put right (their ids
    come with it), "change" goes back to the settings (a smaller tool ...)."""
    box = QMessageBox(QMessageBox.Warning, "Cannot be cut", problems.text().replace("; ", ".\n\n") + ".",
                      QMessageBox.NoButton, parent)
    box.setInformativeText("The toolpath is kept in the list with its settings and a warning, without cuts. Move the parts "
                           "apart, weld the vectors that overlap or delete the copy, then calculate it again (F5). Or go "
                           "back and take a smaller tool.")
    select_b = box.addButton("Keep it and select them", QMessageBox.AcceptRole)
    box.addButton("Keep it", QMessageBox.AcceptRole)
    change_b = box.addButton("Back to the settings", QMessageBox.RejectRole)
    box.setDefaultButton(select_b)
    box.setEscapeButton(change_b)
    box.exec()
    clicked = box.clickedButton()
    if clicked is select_b:
        return "select", problems.vector_ids()
    return ("change" if clicked is change_b else "keep"), []


def cuttable(parent, ctrl, tdef) -> tuple[str, list[str]]:
    """Whether the vectors of a new / changed toolpath can be cut with its tool: "go" when they can, else what was chosen in
    the window that says why (:func:`refuse`)."""
    from ..cam.cutcheck import Problems, check_toolpath
    from ..core.clip import TooComplex
    op = ctrl.registry.operations.get(tdef.op)
    if op is None:
        return "go", []
    problems = Problems()
    try:
        for s in sheets_of(ctrl, tdef):                    # (vectors of two sheets never lie on one another)
            p = check_toolpath(op, op(tdef.params).values, objects_of(ctrl, tdef.selection, [s]), tdef.tool.diameter)
            problems.overlaps += p.overlaps
            problems.tight += p.tight
            problems.narrow += p.narrow
    except TooComplex:                                     # (the calculation says it, on the toolpath)
        return "go", []
    return refuse(parent, ctrl, problems) if problems else ("go", [])


def sheets_of(ctrl, tdef) -> list:
    """The sheets a toolpath is calculated on (a layer may have other vectors on the others: not its own)."""
    from ..cam.job import sheets_for
    return sheets_for(ctrl.project, tdef)
