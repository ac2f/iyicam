"""Layers that are off or frozen in a DXF: what the drawing does not show comes in hidden, and the import says so."""
import ezdxf
import pytest

from iyicam.core.document import Project
from iyicam.formats.dxf import import_dxf
from iyicam.formats.report import ImportReport


def drawing(path):
    doc = ezdxf.new("R2010", units=4)                                  # (millimetres)
    for name in ("CUT", "NOTES", "OLD", "PART"):
        doc.layers.add(name)
    doc.layers.get("NOTES").off()
    doc.layers.get("OLD").freeze()
    m = doc.modelspace()
    m.add_circle((50, 50), 10, dxfattribs={"layer": "CUT"})
    m.add_circle((950, 50), 10, dxfattribs={"layer": "notes"})
    b = doc.blocks.new("B")
    b.add_circle((0, 0), 5, dxfattribs={"layer": "PART"})
    m.add_blockref("B", (100, 50), dxfattribs={"layer": "OLD"})        # frozen: nothing of the block is shown
    m.add_blockref("B", (150, 50), dxfattribs={"layer": "NOTES"})      # off: the things of the block on other layers are
    doc.saveas(path)
    return path


def where(p):
    layers = {la.id: la for la in p.layers}
    return {round(v.bbox().center[0]): (layers[v.layer_id].name.upper(), layers[v.layer_id].visible)
            for v in p.sheets[0].vectors}


@pytest.mark.parametrize("keep", [True, False])
def test_what_the_drawing_does_not_show_comes_in_hidden(tmp_path, keep):
    p, r = Project("x"), ImportReport()
    import_dxf(drawing(tmp_path / "a.dxf"), p, p.sheets[0], report=r, keep_layers=keep)
    got = where(p)
    assert got[950] == ("NOTES", False) and got[100] == ("OLD", False)
    assert got[50][1] and got[150][1] and (got[50][0] == "CUT") is keep and (got[150][0] == "PART") is keep
    assert "off or frozen" in r.summary() and "(2 line(s))" in r.summary() and r.clean


def test_a_layer_the_project_has_stays_as_it_is_and_it_is_said(tmp_path):
    p, r = Project("x"), ImportReport()
    p.add_layer("OLD")
    import_dxf(drawing(tmp_path / "a.dxf"), p, p.sheets[0], report=r)
    assert where(p)[100] == ("OLD", True) and "shown here because the project has these layers: OLD" in r.summary()


def test_the_window_selects_and_checks_only_what_is_seen(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from gui_robot import rwin_gen
    from PySide6.QtWidgets import QMessageBox
    for win, _ in rwin_gen(tmp_path, monkeypatch):
        said = []
        monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: said.append(a[-1]))
        win.import_vectors(str(drawing(tmp_path / "a.dxf")), {"center": True})
        c = win.ctrl
        hidden = {la.id for la in c.project.layers if not la.visible}
        sel = c.selected_objects()
        assert len(sel) == 2 and not any(o.layer_id in hidden for o in sel) and len(said) == 1
        xs = [o.bbox().center[0] for o in sel]                          # (centred by what is seen, not by a note far away)
        assert sum(xs) / 2 == pytest.approx(c.sheet.width / 2, abs=6)
