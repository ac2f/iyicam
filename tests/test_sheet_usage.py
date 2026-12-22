"""How much of a sheet a layout takes, told apart from a strip that runs on alone towards the end of the sheet."""
import pytest

from iyicam.core import shapes
from iyicam.core.document import Sheet, VectorObject
from iyicam.nesting.usage import sheet_usage, usage_dict, usage_lines


def sheet(boxes, size=(1500, 3000)):
    s = Sheet("t", *size)
    for x, y, w, h in boxes:
        s.vectors.append(VectorObject([shapes.rectangle(x, y, w, h)], "l"))
    return s


def grid(cols=6, rows=8, size=230, step=240):
    return [(10 + i * step, 10 + j * step, size, size) for i in range(cols) for j in range(rows)]


def test_a_layout_takes_the_sheet_up_to_where_it_ends():
    u = sheet_usage(sheet(grid()))
    assert u.axis == "y" and u.reach == pytest.approx(10 + 7 * 240 + 230) and not u.strip_end
    assert u.taken == pytest.approx(u.reach / 3000)
    assert u.covered == pytest.approx(48 * 230 * 230 / (1500 * 3000))


def test_a_strip_running_on_alone_is_said_apart():
    u = sheet_usage(sheet(grid() + [(10, 1940, 40, 900)]))
    assert u.reach == pytest.approx(1930, abs=10)                    # (the layout ends where the grid ends)
    assert u.strip_end == pytest.approx(2840) and u.strip_width == pytest.approx(40)
    beyond = 1500 * (2840 - u.reach)
    assert u.strip_covered == pytest.approx(40 * (2840 - u.reach) / beyond, rel=0.05)
    lines = usage_lines(sheet(grid() + [(10, 1940, 40, 900)]))
    assert len(lines) == 2 and "a strip 40 wide runs on to 2840" in lines[1]
    assert usage_dict(sheet(grid() + [(10, 1940, 40, 900)]))["strip_end"] == pytest.approx(2840)


def test_along_x_and_what_lies_off_the_sheet():
    u = sheet_usage(sheet([(10, 10 + 250 * j, 600, 240) for j in range(6)], size=(3000, 1500)))
    assert u.axis == "x" and u.reach == pytest.approx(610) and u.size(u.width, u.reach) == pytest.approx((610, 1500))
    assert sheet_usage(sheet([(-900, 10, 100, 100)])) is None        # (nothing on the sheet)


def test_the_report_reads_in_turkish():
    from iyicam import i18n
    i18n.set_language("tr")
    try:
        line = usage_lines(sheet(grid() + [(10, 1940, 40, 900)]))[1]
        assert "şerit" in i18n.tr(line)
    finally:
        i18n.set_language("en")
