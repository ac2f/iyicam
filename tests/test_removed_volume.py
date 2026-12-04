"""The volume of the material a toolpath cuts away (cam/volume.py), against shapes whose volume is known."""
import math

import pytest

from conftest import end_mill, vbit
from iyicam.cam.moves import Feed, Rapid, Toolpath
from iyicam.cam.volume import removed_volume


def square_cut(tool, depth, side=100.0, at=(50.0, 50.0)):
    x, y = at
    pts = [(x, y), (x + side, y), (x + side, y + side), (x, y + side), (x, y)]
    moves = [Rapid(x, y, 5.0), Feed(x, y, -depth, 500)] + [Feed(px, py, -depth, 3000) for px, py in pts[1:]] + [Rapid(x, y, 5.0)]
    return Toolpath("square", tool, moves)


def test_an_end_mill_round_a_square_takes_its_groove():
    tp = square_cut(end_mill(6.0), 10.0)
    want = (4 * 100 * 6 + math.pi * 9) * 10                 # (the groove, with the round outer corners)
    assert removed_volume([tp], 18.0, (600, 400)) == pytest.approx(want, rel=0.02)


def test_only_the_material_of_the_sheet_counts():
    deep = square_cut(end_mill(6.0), 25.0)                   # (deeper than the sheet: its thickness only)
    want = (4 * 100 * 6 + math.pi * 9) * 18
    assert removed_volume([deep], 18.0, (600, 400)) == pytest.approx(want, rel=0.02)
    assert removed_volume([square_cut(end_mill(6.0), 10.0, at=(-500, -500))], 18.0, (600, 400)) == 0.0


def test_a_v_bit_takes_a_v_groove_and_a_place_is_counted_once():
    tool = vbit(90.0, 20.0)
    line = Toolpath("v", tool, [Rapid(100, 100, 5), Feed(100, 100, -4, 500), Feed(300, 100, -4, 2000), Rapid(300, 100, 5)])
    one = removed_volume([line], 18.0, (600, 400))
    assert one == pytest.approx(200 * 4 * 4 + math.pi * 4 ** 3 / 3, rel=0.03)    # (a 90° V: as deep as half its width)
    assert removed_volume([line, line], 18.0, (600, 400)) == pytest.approx(one, rel=1e-6)


def test_the_window_lists_every_toolpath(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from gui_robot import populate, rwin_gen
    gen = rwin_gen(tmp_path, monkeypatch)
    win, robot = next(gen)
    try:
        objs = populate(win, select=False)
        c = win.ctrl
        c.select([o.id for o in objs if o.name in ("Panel", "Disc", "Pentagon")])
        c.settings.ask_tool = False
        win.new_toolpath("profile")
        assert c.project.toolpaths, robot.messages
        assert c.sheet_toolpaths(), (c.results, robot.messages)
        from iyicam.gui.volume_dialog import RemovedMaterialDialog, volume_text
        d = RemovedMaterialDialog(c, win)
        d.calculate()
        assert d.rows and all(v > 0 for _s, _n, v in d.rows)
        assert d.table.rowCount() == len(d.rows) and "cm³" in d.table.item(0, 3).text()
        assert d.sheet_totals[c.sheet.id] <= sum(v for _s, _n, v in d.rows) + 1e-6
        assert volume_text(2_500_000) == "2,500.0 cm³  (2.50 L)"
        win.removed_material()
        assert not robot.problems()
    finally:
        gen.close()
