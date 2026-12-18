"""Inner and outer outlines grouped by themselves, many vectors named at once, and a selected group seen to be one."""
import pytest

from iyicam.builtins import ensure_registered
from iyicam.core import shapes
from iyicam.core.commands import CommandContext, run_command
from iyicam.core.document import Project, VectorObject
from iyicam.core.geom import Contour, Line
from iyicam.core.registry import REGISTRY
from iyicam.core.vecgroups import nested

ensure_registered(REGISTRY)


def V(name, *cs, layer="L"):
    return VectorObject(list(cs), layer, name)


def sq(name, x, y, s, **kw):
    return V(name, shapes.rectangle(x, y, s, s), **kw)


def names(groups):
    return sorted(sorted(o.name for o in g) for g in groups)


def test_outlines_with_their_holes_and_parts_in_holes():
    ring = [sq("out", 0, 0, 100), sq("hole", 10, 10, 80), sq("part", 20, 20, 50), sq("its hole", 30, 30, 10)]
    lone = sq("alone", 200, 0, 20)
    assert names(nested(ring + [lone])) == [["hole", "out"], ["its hole", "part"]]
    assert names(nested(ring + [lone], whole=True)) == [["hole", "its hole", "out", "part"]]
    assert nested(ring)[0][0].name == "out"                                    # (the outline first)


def test_touching_crossing_and_equal_outlines_are_not_grouped():
    a = sq("a", 0, 0, 100)
    assert not nested([a, sq("crossing", 80, 80, 50)]) and not nested([a, sq("same", 0, 0, 100)]) and not nested([a, sq("beside", 100, 0, 20)])
    u = V("u", shapes.polyline([(0, 0), (100, 0), (100, 100), (70, 100), (70, 30), (30, 30), (30, 100), (0, 100)], True))
    assert not nested([u, sq("in the notch", 40, 50, 20)])                     # (in its box, not in it)
    bar = V("bar", shapes.rectangle(10, 70, 80, 10))
    assert not nested([u, bar])                                                # (its corners are in it, the notch goes through)


def test_a_group_already_made_and_open_lines():
    o = V("O", shapes.circle((50, 50), 40), shapes.circle((50, 50), 25))
    dot, line = sq("dot", 45, 45, 10), V("line", Contour([Line((15, 50), (20, 50))]))
    assert nested([o, dot]) == []                                              # (in its hole: a part of its own)
    assert names(nested([o, dot], whole=True)) == [["O", "dot"]]
    assert names(nested([o, dot, line], open_lines=True)) == [["O", "line"]]


def project():
    p = Project.new("x", 600, 400) if hasattr(Project, "new") else Project()
    if not p.sheets:
        p.add_sheet("S", 600, 400)
    return p, p.sheets[0], p.layers[0].id


def test_the_command_on_the_whole_sheet_keeps_layers_names_and_starts():
    p, s, lid = project()
    other = p.add_layer("Kazima")
    locked = p.add_layer("Kilitli")
    locked.locked = True
    out, hole = sq("Tabela", 0, 0, 100, layer=lid), sq("d", 10, 10, 20, layer=lid)
    hole.locked_starts = [0]
    s.vectors += [out, sq("yazi", 50, 50, 20, layer=other.id), hole, sq("k1", 200, 0, 90, layer=locked.id),
                  sq("k2", 210, 10, 9, layer=locked.id)]
    ctx = run_command(REGISTRY.commands["edit.group_nested"], CommandContext(p, s, []), {})
    assert [(v.name, v.layer_id, len(v.contours)) for v in s.vectors] == [
        ("Tabela", lid, 2), ("yazi", other.id, 1), ("k1", locked.id, 1), ("k2", locked.id, 1)]
    assert s.vectors[0].locked_starts == [1] and ctx.new_selection == [s.vectors[0].id]
    run_command(REGISTRY.commands["edit.group_nested"], CommandContext(p, s, []), {"layers": True})
    assert [(v.name, len(v.contours)) for v in s.vectors] == [("Tabela", 3), ("k1", 1), ("k2", 1)]
    before = [v.id for v in s.vectors]
    run_command(REGISTRY.commands["edit.group_nested"], CommandContext(p, s, []), {})
    assert [v.id for v in s.vectors] == before                                 # (nothing left to do: nothing changes)


def test_many_outlines_are_grouped_quickly():
    import time
    objs = []
    for i in range(1500):
        x, y = 30 * (i % 50), 30 * (i // 50)
        objs += [V("o", shapes.circle((x, y), 12)), V("i", shapes.circle((x, y), 6))]
    t = time.perf_counter()
    assert len(nested(objs)) == 1500
    assert time.perf_counter() - t < 20


def test_names_by_rows_columns_and_as_clicked():
    p, s, lid = project()
    grid = {(r, c): sq(f"{r}{c}", 60 * c, 200 - 60 * r + (3 if c == 1 else 0), 40, layer=lid) for r in range(2) for c in range(3)}
    s.vectors += [grid[k] for k in [(1, 2), (0, 1), (0, 0), (1, 0), (0, 2), (1, 1)]]
    ids = [v.id for v in s.vectors]
    cmd = REGISTRY.commands["edit.rename"]

    def after(order, pattern="P{n}", sel=ids, **kw):
        run_command(cmd, CommandContext(p, s, sel), {"name": pattern, "order": order, **kw})
        return {k: v.name for k, v in grid.items()}
    assert after("rows") == {(0, 0): "P1", (0, 1): "P2", (0, 2): "P3", (1, 0): "P4", (1, 1): "P5", (1, 2): "P6"}
    assert after("columns", start=5, digits=3)[(1, 0)] == "P006"
    assert after("drawn")[(1, 2)] == "P1" and after("clicked", sel=ids[::-1])[(1, 1)] == "P1"
    assert after("rows", "{name}-a")[(1, 1)] == "P1-a" and set(after("rows", "Harf").values()) == {"Harf"}


# -- on the screen ---------------------------------------------------------------------------------------------------
pytest.importorskip("PySide6.QtWidgets")


@pytest.fixture
def rwin(tmp_path, monkeypatch):
    from gui_robot import rwin_gen
    yield from rwin_gen(tmp_path, monkeypatch)


def test_a_selected_group_looks_different(rwin):
    from PySide6.QtGui import QColor
    from iyicam.gui import theme
    win, _ = rwin
    c, lid = win.ctrl, win.ctrl.project.layers[0].id
    g = V("g", shapes.rectangle(100, 100, 200, 200), shapes.rectangle(150, 150, 80, 80), layer=lid)
    one = sq("one", 350, 100, 100, layer=lid)
    c.add_vectors([g, one], select=False)

    def count(ids, colour):
        c.select(ids)
        img = win.canvas.grab().toImage()
        want = QColor(colour).rgb()
        return sum(img.pixel(x, y) == want for x in range(0, img.width()) for y in range(0, img.height()))
    t = theme.get()
    assert count([g.id], t.selection_group) > 50 and count([g.id], t.selection) == 0
    assert count([one.id], t.selection_group) == 0 and count([one.id], t.selection) > 20
    c.select([g.id, one.id])
    assert "1</b> of them a group" in win.props_panel.info.text()


def test_the_name_box_names_all_selected(rwin):
    win, _ = rwin
    c, lid = win.ctrl, win.ctrl.project.layers[0].id
    objs = [sq("a", 200, 0, 40, layer=lid), sq("b", 0, 0, 40, layer=lid), sq("c", 100, 0, 40, layer=lid)]
    c.add_vectors(objs, select=False)
    c.select([o.id for o in objs])
    box = win.props_panel.name
    assert box.isEnabled() and box.text() == "" and box.placeholderText()
    box.editingFinished.emit()                                                 # (left without typing: nothing happens)
    assert [o.name for o in objs] == ["a", "b", "c"]
    box.setText("Harf {n}")
    box.setModified(True)
    box.editingFinished.emit()
    assert [o.name for o in c.sheet.vectors] == ["Harf 3", "Harf 1", "Harf 2"]
    c.undo()
    assert [o.name for o in c.sheet.vectors] == ["a", "b", "c"]
