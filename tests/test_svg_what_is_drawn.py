"""SVG: a shape cut to a frame is said when it comes in whole; the tips of lines, masks and patterns are no shapes."""
import pytest

from iyicam.core.document import Project
from iyicam.formats.report import ImportReport
from iyicam.formats.svg import import_svg

HEAD = ('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="200mm" height="100mm" '
        'viewBox="0 0 200 100">')
ROUND = '<clipPath id="a"><circle cx="50" cy="50" r="20"/></clipPath>'
BOX = '<rect x="40" y="40" width="100" height="40"/>'


def read(tmp_path, body):
    f = tmp_path / "a.svg"
    f.write_text(HEAD + body + "</svg>", encoding="utf-8")
    p, report = Project(), ImportReport()
    if not p.sheets:
        p.add_sheet(None, 600, 400)
    return import_svg(f, p, p.sheets[0], report=report), report


@pytest.mark.parametrize("body", [
    f'<defs>{ROUND}</defs><g clip-path="url(#a)">{BOX}</g>',
    f'{ROUND}<g clip-path="url(#a)">{BOX}</g>',
    f'<defs>{ROUND}</defs><rect style="clip-path:url(#a)" x="40" y="40" width="100" height="40"/>',
    f'<defs>{ROUND}<g id="s">{BOX}</g></defs><use xlink:href="#s" clip-path="url(#a)"/>',
    f'<defs>{ROUND}</defs><path clip-path="url(#a)" d="M50 50H100" fill="none" stroke="red"/>'])
def test_a_shape_cut_to_a_frame_is_said(tmp_path, body):
    made, report = read(tmp_path, body)
    assert len(made) == 1
    assert len(report.notes) == 1 and report.notes[0].startswith("1 shape(s) are cut to a frame")


@pytest.mark.parametrize("body", [
    BOX,
    f'<defs><clipPath id="a"><rect width="200" height="100"/></clipPath></defs><g clip-path="url(#a)">{BOX}</g>',  # (the page)
    f'<defs><clipPath id="a">{BOX}</clipPath></defs><g clip-path="url(#a)">{BOX}</g>',                         # (just itself)
    f'<defs>{ROUND}</defs><g transform="translate(5 0)" clip-path="url(#a)"><circle cx="50" cy="50" r="19"/></g>',
    f'<g clip-path="url(#nowhere)">{BOX}</g>'])
def test_nothing_is_said_when_nothing_is_cut_away(tmp_path, body):
    made, report = read(tmp_path, body)
    assert len(made) == 1 and not report.notes


@pytest.mark.parametrize("kind", ["marker", "mask", "pattern", "symbol"])
def test_what_is_only_used_by_others_is_no_shape(tmp_path, kind):
    made, _ = read(tmp_path, f'<{kind} id="k"><path d="M0 0L4 4L0 4z"/></{kind}>{BOX}')
    assert len(made) == 1 and made[0].bbox().width == pytest.approx(100, abs=0.01)


@pytest.mark.parametrize("clip, said", [(b"100 100 m 200 100 l 150 200 l h W n", 1), (b"100 100 100 100 re W n", 0),
                                        (b"0 0 m 720 0 l 720 360 l 0 360 l 0 100 l h W n", 0)])
def test_a_pdf_says_it_too_but_not_for_a_plain_box(tmp_path, clip, said):
    from test_pdf_import import make_pdf
    from iyicam.formats.pdf import read_pdf_bytes
    report = ImportReport()
    shapes, *_ = read_pdf_bytes(make_pdf(clip + b" 120 120 m 300 120 l 300 150 l 120 160 l h f"), 1, report)
    assert len(shapes) == 1
    assert sum("came in whole" in n for n in report.notes) == said
