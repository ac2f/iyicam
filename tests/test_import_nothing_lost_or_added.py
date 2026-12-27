"""Drawings whose picture on the screen of the program that made them is not the plain list of their shapes: rows of blocks,
things that are not shown, symbols, a drawing inside a drawing. What lands on the sheet is what was seen, or it is said."""
import ezdxf
import pytest

from iyicam.core.document import Project
from iyicam.formats.dxf import import_dxf
from iyicam.formats.report import ImportReport
from iyicam.formats.svg import import_svg

HEAD = 'width="100mm" height="100mm" viewBox="0 0 100 100"'


def dxf(tmp_path, build):
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    build(doc, doc.modelspace())
    f = tmp_path / "a.dxf"
    doc.saveas(f)
    p, r = Project(), ImportReport()
    s = p.sheets[0] if p.sheets else p.add_sheet(None, 1000, 1000)
    return import_dxf(f, p, s, report=r), r


def svg(tmp_path, body, head=HEAD):
    f = tmp_path / "a.svg"
    f.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" {head}>{body}</svg>',
                 encoding="utf-8")
    p, r = Project(), ImportReport()
    s = p.sheets[0] if p.sheets else p.add_sheet(None, 1000, 1000)
    return import_svg(f, p, s, report=r), r


def boxes(objs):
    return sorted(tuple(round(v, 2) + 0.0 for v in (o.bbox().xmin, o.bbox().ymin, o.bbox().xmax, o.bbox().ymax)) for o in objs)


def test_every_block_of_a_row_of_blocks_comes(tmp_path):
    def build(d, m):
        d.blocks.new("B").add_circle((0, 0), 5)
        m.add_blockref("B", (100, 100), dxfattribs={"column_count": 3, "row_count": 2, "column_spacing": 20, "row_spacing": 30})
        outer = d.blocks.new("OUTER")                    # (and a row inside another block)
        outer.add_blockref("B", (0, 0), dxfattribs={"column_count": 2, "column_spacing": 12})
        m.add_blockref("OUTER", (300, 0))
    objs, r = dxf(tmp_path, build)
    assert boxes(objs) == sorted([(95 + 20 * i, 95 + 30 * j, 105 + 20 * i, 105 + 30 * j) for i in range(3) for j in range(2)]
                                 + [(295, -5, 305, 5), (307, -5, 317, 5)])
    assert r.clean


def test_what_a_dxf_file_hides_is_not_cut_and_is_said(tmp_path):
    def build(d, m):
        b = d.blocks.new("DYN")                          # (a dynamic block keeps the shapes of its other states, invisible)
        b.add_circle((0, 0), 5)
        b.add_circle((0, 0), 9, dxfattribs={"invisible": 1})
        m.add_blockref("DYN", (50, 50))
        m.add_lwpolyline([(0, 0), (10, 0), (10, 10)], close=True, dxfattribs={"invisible": 1})
    objs, r = dxf(tmp_path, build)
    assert boxes(objs) == [(45, 45, 55, 55)]
    assert r.skipped == {"invisible CIRCLE": 1, "invisible LWPOLYLINE": 1}


def test_a_drawing_that_is_only_on_a_layout_or_in_another_file_is_said(tmp_path):
    def build(d, m):
        d.layout("Layout1").add_circle((5, 5), 3)
        d.add_xref_def("other.dwg", "OTHER")
        m.add_blockref("OTHER", (0, 0))
    objs, r = dxf(tmp_path, build)
    assert not objs
    assert r.skipped == {"external reference (other.dwg)": 1, "CIRCLE on a layout (paper space)": 1}


def test_a_symbol_is_drawn_where_it_is_used_and_only_there(tmp_path):
    objs, _ = svg(tmp_path, '<symbol id="s" viewBox="0 0 10 10"><rect width="10" height="10"/></symbol>'
                            '<use href="#s" x="20" y="20" width="40" height="40"/>'
                            '<use xlink:href="#s" width="20" height="10" transform="translate(70 0)"/>')
    assert boxes(objs) == [(20, 40, 60, 80), (75, 90, 85, 100)]       # (the second keeps its proportions, in the middle)
    objs, _ = svg(tmp_path, '<symbol id="s"><rect width="10" height="10"/></symbol><use href="#s" x="20" y="20"/>')
    assert boxes(objs) == [(20, 70, 30, 80)]


def test_symbols_in_symbols_and_one_that_uses_itself(tmp_path):
    objs, _ = svg(tmp_path, '<symbol id="a" viewBox="0 0 10 10"><rect width="5" height="5"/></symbol>'
                            '<symbol id="b" viewBox="0 0 10 10"><use href="#a" width="10" height="10"/><use href="#b"/></symbol>'
                            '<g transform="translate(10,0)"><use href="#b" width="20" height="20"/></g>')
    assert boxes(objs) == [(10, 90, 20, 100)]


@pytest.mark.parametrize("attrs,box", [
    ('x="10" y="10" width="50" height="50" viewBox="0 0 10 10"', (10, 40, 60, 90)),
    ('x="10" y="10" width="50%" height="50%" viewBox="0 0 10 10"', (10, 40, 60, 90)),
    ('x="10" y="10"', (10, 80, 20, 90)),
    ('viewBox="0 0 20 20"', (0, 50, 50, 100)),
])
def test_a_drawing_inside_a_drawing(tmp_path, attrs, box):
    objs, _ = svg(tmp_path, f'<svg {attrs}><rect width="10" height="10"/></svg>')
    assert boxes(objs) == [box]


def test_what_an_svg_file_hides_is_not_cut(tmp_path):
    objs, _ = svg(tmp_path, '<g visibility="hidden"><rect width="10" height="10"/>'
                            '<rect x="50" width="10" height="10" visibility="visible"/></g>'
                            '<rect style="visibility:hidden" width="9" height="9"/><rect x="20" width="10" height="10"/>')
    assert boxes(objs) == [(20, 90, 30, 100), (50, 90, 60, 100)]
