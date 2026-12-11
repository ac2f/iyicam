"""The Layers panel and the sheet as one works with them: a long list of layers stays where it was scrolled to when a
layer is clicked, a shape just drawn is seen at once, and the Layers can be made higher than the Selection allows."""
import pytest

pytest.importorskip("PySide6.QtWidgets")

from gui_robot import process, rwin_gen  # noqa: E402


@pytest.fixture
def win(tmp_path, monkeypatch):
    yield from ((w for w, _ in rwin_gen(tmp_path, monkeypatch)))


def _layers(win, n=60):
    from iyicam.gui.panels import LayersPanel
    with win.ctrl.edit("Layers", geometry=False):
        for k in range(n):
            win.ctrl.project.add_layer(f"L{k}")
    lp = win.findChild(LayersPanel)
    lp.refresh()
    process()
    return lp


def test_clicking_a_layer_far_down_keeps_the_list_where_it_was_scrolled(win):
    lp = _layers(win)
    lp.resize(260, 200)
    lp.tree.resize(250, 160)
    process()
    bar = lp.tree.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(bar.maximum())
    process()
    at = bar.value()
    it = lp.tree.topLevelItem(lp.tree.topLevelItemCount() - 3)
    lid = it.data(0, 0x0100)
    lp.tree.setCurrentItem(it)                             # (the click)
    process()
    assert win.ctrl.layer_id == lid
    assert bar.value() == at
    row = lp.tree.currentItem()
    assert row.data(0, 0x0100) == lid and row.font(0).bold()
    with win.ctrl.edit("Layer state", geometry=False):     # (a change made again from the project: the same)
        win.ctrl.project.layer(win.ctrl.layer_id).visible = False
    process()
    assert bar.value() == at


def test_a_shape_drawn_is_on_the_sheet_at_once(win):
    from iyicam.core import shapes
    from iyicam.core.document import VectorObject
    from iyicam.gui.tools import RectTool
    cv = win.canvas
    cv.set_tool(RectTool(cv))
    assert not cv._dragging()                              # (a drawing tool's preview is a method, not a drag)
    cv.repaint()
    rev = cv._rev
    win.ctrl.add_vectors([VectorObject([shapes.rectangle(10, 10, 50, 40)], win.ctrl.layer_id, "")], "Draw")
    process()
    assert cv._rev > rev
    cv.grab()
    assert cv._shown_same[3] == cv._rev and not cv._missing          # (drawn anew at once: never a picture of before)


def test_the_selection_dock_can_be_made_low_so_the_layers_get_high(win):
    for d in (win.props_dock, win.transform_dock):
        assert d.minimumSizeHint().height() < 120
