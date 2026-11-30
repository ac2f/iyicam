"""The colour of a vector under the mouse: darker on a light sheet, lighter on a dark one, for every colour of a layer
(a pale layer colour was made lighter and the vector vanished on a white sheet)."""
import pytest

pytest.importorskip("PySide6.QtGui")

from PySide6.QtGui import QColor  # noqa: E402

from iyicam.gui import theme  # noqa: E402


def _lum(c: QColor) -> float:
    return 0.299 * c.redF() + 0.587 * c.greenF() + 0.114 * c.blueF()


COLOURS = ["#ffffff", "#ffff00", "#80ff80", "#c0c0c0", "#ffe4b5", "#00ffff", "#ff8080", "#000000", "#0000ff",
           "#202020", "#808080", "#ff0000"] + [QColor.fromHsvF(h / 24, s, v).name() for h in range(24)
                                                for s in (0.2, 0.6, 1.0) for v in (0.3, 0.7, 1.0)]


@pytest.mark.parametrize("which", [theme.LIGHT, theme.DARK])
def test_the_vector_under_the_mouse_stands_out_more_than_the_others(monkeypatch, which):
    monkeypatch.setattr(theme, "_current", which)
    sheet = _lum(QColor(which.sheet))
    for name in COLOURS:
        for alpha in (255, 110):                         # (a locked layer is drawn see-through)
            c = QColor(name)
            c.setAlpha(alpha)
            plain = theme.adapt(QColor(c))
            h = theme.hover(plain)
            assert h.alpha() == 255, name
            assert abs(_lum(h) - sheet) >= abs(_lum(plain) - sheet) - 1e-9, name    # (never closer to the sheet)
            assert abs(_lum(h) - sheet) > 0.12, name                                # (always to be seen)
            if which.dark:
                assert _lum(h) >= _lum(plain) - 1e-9, name
            else:
                assert _lum(h) <= _lum(plain) + 1e-9, name                          # (darker, as asked)
