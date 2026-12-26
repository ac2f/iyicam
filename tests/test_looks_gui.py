"""The window: icons of the menus, the shaping panel, the colour palette, pictures, previews and the screw holes in the nesting."""
import pytest

pytest.importorskip("PySide6.QtWidgets")

from gui_robot import process, rwin_gen  # noqa: E402
from test_colours_pictures import photo  # noqa: E402
from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from iyicam.core import shapes  # noqa: E402
from iyicam.core.document import VectorObject  # noqa: E402
from iyicam.core.stock import StockItem  # noqa: E402
from iyicam.gui import glyphs, icons, menus  # noqa: E402


@pytest.fixture
def rwin(tmp_path, monkeypatch):
    yield from rwin_gen(tmp_path, monkeypatch)


def without_icon(menu, path=""):
    out = []
    for a in menu.actions():
        if a.isSeparator():
            continue
        if a.icon().isNull() and not a.isCheckable():
            out.append(path + a.text())
        if a.menu() is not None:
            out += without_icon(a.menu(), path + a.text() + "/")
    return out


def draw(c):
    objs = [VectorObject([shapes.rectangle(20, 20, 100, 60)], c.layer_id, "Box"),
            VectorObject([shapes.circle((200, 60), 40), shapes.circle((200, 60), 15)], c.layer_id, "Ring")]
    c.add_vectors(objs, "t")
    return objs


def test_every_menu_item_has_an_icon(rwin, monkeypatch):
    win, _ = rwin
    assert all(v in glyphs.G for v in [*glyphs.COMMANDS.values(), *glyphs.TEXTS.values(), *glyphs.OPERATIONS])
    assert not [m for a in win.menuBar().actions() for m in without_icon(a.menu())]
    assert {c.id for c in win.ctrl.registry.commands.values() if c.source == "builtin"} <= set(glyphs.COMMANDS)
    a, b = draw(win.ctrl)
    shown = []

    def show(menu, pos):
        icons.decorate(menu)
        shown.append(without_icon(menu))
        shown.append([x.text() for x in menu.actions() if x.menu() is not None])
    monkeypatch.setattr(menus, "show_menu", show)
    win.ctrl.select([a.id])
    win._canvas_menu(None)
    assert shown[0] == [] and {"Shaping", "Colours", "Order"} <= set(shown[1])
    win.set_theme("dark")                                          # (they follow the theme)
    assert not [m for a in win.menuBar().actions() for m in without_icon(a.menu())]


def test_the_panel_holds_the_shaping_tools(rwin):
    from iyicam.builtins.commands import SHAPE_ORDER
    win, _ = rwin
    sp = win.shaping_panel
    assert {c for c in SHAPE_ORDER if c} <= set(sp.shape_buttons) and all(not b.icon().isNull() for b in sp.shape_buttons.values())
    a, b = draw(win.ctrl)
    win.ctrl.select([])
    process()
    assert not sp.shape_buttons["edit.weld"].isEnabled()
    win.ctrl.select([a.id, b.id])
    process()
    sp.shape_buttons["shape.combine"].click()
    process()
    assert len(win.ctrl.sheet.vectors) == 1 and len(win.ctrl.sheet.vectors[0].contours) == 3


def test_the_palette_fills_and_colours_the_line(rwin):
    win, _ = rwin
    a, b = draw(win.ctrl)
    win.ctrl.select([a.id])
    process()
    bar = win.palette_bar
    red = next(i for i, (n, _) in enumerate(bar.cells) if n == "Red")
    at = bar._rect(red).center()
    QTest.mouseClick(bar, Qt.LeftButton, Qt.NoModifier, at)
    QTest.mouseClick(bar, Qt.RightButton, Qt.NoModifier, bar._rect(1).center())
    o = win.ctrl.sheet.vector(a.id)
    assert o.fill == bar.cells[red][1] and o.stroke == bar.cells[1][1]
    # it is seen on the drawing, and a click inside it selects it
    win.canvas.zoom_extents()
    win.ctrl.select([])
    process()
    img = win.canvas.grab().toImage()
    p = win.canvas.to_screen((70, 50)) if hasattr(win.canvas, "to_screen") else None
    if p is not None:
        p = QPointF(*p) if isinstance(p, tuple) else QPointF(p)
        c = QColor(img.pixel(p.toPoint()))
        assert abs(c.red() - QColor(o.fill).red()) < 8 and c.green() < 60
    assert win.canvas.hit_inside((70, 50)).id == a.id
    pic = photo(win.ctrl.project, 400, 50, 90, 60, clip=shapes.circle((445, 80), 25))
    win.ctrl.add_vectors([pic], "t")
    assert win.canvas.hit_inside((445, 80)).id == pic.id and win.canvas.hit_inside((405, 55)) is None      # (only what is seen of it)
    win.ctrl.select([a.id])
    QTest.mouseClick(bar, Qt.LeftButton, Qt.NoModifier, bar._rect(0).center())
    assert win.ctrl.sheet.vector(a.id).fill is None


def test_a_picture_is_placed_from_a_file(rwin, tmp_path):
    win, robot = rwin
    img = QImage(300, 200, QImage.Format_RGB32)
    img.fill(QColor("#3366cc"))
    for name, kept in (("a.png", b"\x89PNG"), ("a.jpg", b"\xff\xd8"), ("a.bmp", b"\x89PNG")):
        f = tmp_path / name
        img.setDotsPerMeterX(5000)
        img.setDotsPerMeterY(5000)
        assert img.save(str(f))
        o, = win.import_vectors(str(f))
        assert o.picture.data.startswith(kept) and (o.picture.width, o.picture.height) == (300, 200)
        if name != "a.bmp":
            assert abs(o.bbox().width - 60) < 0.1 and abs(o.bbox().height - 40) < 0.1
    (tmp_path / "b.png").write_bytes(b"nothing")
    assert win.import_vectors(str(tmp_path / "b.png")) == [] and robot.messages


def test_previews_and_screw_holes_in_the_nesting_window(rwin):
    from iyicam.gui.dialogs import NestingDialog, PlateHolesDialog
    from iyicam.nesting import plate_holes as PH
    win, _ = rwin
    c = win.ctrl
    a, b = draw(c)
    c.project.stock = [StockItem("A", 260, 170, None, 1), StockItem("B", 130, 100, None, 1)]
    d = NestingDialog(c, win)
    pm = d.previews.pixmap(1).toImage()
    n = pm.width()
    solid = [QColor(pm.pixelColor(x, n // 2)).alpha() > 0 for x in (n // 2, n // 6)]
    assert solid == [False, True] and len(d.previews._made) == 1                 # (the hole is a hole; only what is looked at is drawn)
    assert [r[0] for r in d.hole_rows] == ["sheet", "stock", "stock", "sheet"]
    d.holes_table.clearSelection()
    d.holes_table.selectRow(1)
    d._put_holes(PH.stored(PH.complete({"diameter": 5.0})))
    d.holes_table.clearSelection()
    d.holes_table.selectRow(3)
    d._put_holes({"diameter": 3.0})
    assert "5" in d.holes_table.item(1, 2).text() and d.holes_table.item(2, 2).text() == "none"
    d.qty[0].setValue(8)                                           # (more than both plates hold)
    v = d.form.widgets["target"]
    v.setCurrentIndex(v.findData("new"))
    assert [r[0] for r in d.hole_rows] == ["stock", "stock", "sheet"]
    out = d.run()
    assert c.project.metadata["nesting"]["holes"] == {PH.RESERVE: {"diameter": 3.0}}
    made = {round(o.bbox().width, 3) for s in out.sheets for o in s.vectors if PH.is_hole(c.project, o)}
    assert made == {3.0, 5.0} and "B" not in {h[0].name for h in out.holes}
    # the window of the settings gives them back as they were put in, with the profiles of Draw > Screw Holes
    e = PlateHolesDialog(c, ["A"], PH.stored(PH.complete({"diameter": 5.0})), win)
    assert e.values()["diameter"] == 5.0 and e.values()["when"] == "first"
    # nested again: the holes on the sheet are no parts
    c.set_sheet(out.sheets[0].id)
    c.select([])
    assert not any(PH.is_hole(c.project, o) for o in NestingDialog(c, win).objs)
