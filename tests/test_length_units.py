"""Lengths can be shown in centimetres and metres, and a length box takes a number with its own unit: 12cm, 1,2 m, 3in."""
import pytest

from iyicam.core.calc import evaluate_length


@pytest.mark.parametrize("text, unit_mm, want", [
    ("12cm", 1.0, 120.0), ("1,2 m", 1.0, 1200.0), ("3in", 1.0, 76.2), ("1m+5cm", 1.0, 1050.0), ("2*3 cm", 1.0, 60.0),
    ("120mm", 1000.0, 0.12), ("5", 10.0, 5.0), ("12 mm", 1.0, 12.0), ('2"', 1.0, 50.8), ("1 inch", 10.0, 2.54)])
def test_a_length_with_its_own_unit_is_turned_into_the_unit_of_the_box(text, unit_mm, want):
    assert evaluate_length(text, unit_mm) == pytest.approx(want)


@pytest.mark.parametrize("text", ["12 km", "abc", "12mmm", ""])
def test_what_is_not_a_length_is_none(text):
    assert evaluate_length(text) is None


def test_centimetres_and_metres_convert_lengths_but_feed_rates_stay_in_millimetres(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    import json
    from iyicam.core import paths
    from iyicam.gui.settings import Settings, Units
    cm, m = Units("cm"), Units("m")
    assert cm.to_display(125.0) == pytest.approx(12.5) and cm.from_display(12.5) == pytest.approx(125.0)
    assert m.fmt(2440.0) == "2.44 m" and cm.fmt(3.0) == "0.3 cm" and cm.suffix == " cm"
    assert m.fmt_feed(6000.0) == "6000 mm/min" and m.feed_from_display(6000.0) == pytest.approx(6000.0)
    f = tmp_path / "settings.json"
    monkeypatch.setattr(paths, "settings_file", lambda: f)
    for saved, read in (("m", "m"), ("cm", "cm"), ("km", "mm")):
        f.write_text(json.dumps({"units": saved}), encoding="utf-8")
        assert Settings.load().units == read


@pytest.mark.parametrize("suffix, typed, want", [
    (" mm", "12cm mm", 120.0), (" mm", "12 mm", 12.0), (" m", "120mm", 0.12), (" m", "120 mm m", 0.12),
    (" m", "1,5 m", 1.5), (" cm", "3in cm", 7.62), (" mm", "10+5", 15.0)])
def test_a_length_box_takes_a_number_with_its_own_unit(suffix, typed, want):
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtGui import QValidator
    from PySide6.QtWidgets import QApplication
    from iyicam.gui.wheelguard import QDoubleSpinBox
    QApplication.instance() or QApplication([])
    w = QDoubleSpinBox()
    w.setDecimals(4)
    w.setRange(-1e6, 1e6)
    w.setSuffix(suffix)
    assert w.validate(typed, 0)[0] == QValidator.State.Acceptable
    assert w.valueFromText(typed) == pytest.approx(want)


def test_a_feed_box_does_not_take_units():
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtGui import QValidator
    from PySide6.QtWidgets import QApplication
    from iyicam.gui.wheelguard import QDoubleSpinBox
    QApplication.instance() or QApplication([])
    w = QDoubleSpinBox()
    w.setSuffix(" mm/min")
    assert w.validate("12cm", 0)[0] == QValidator.State.Invalid


def test_the_preferences_offer_centimetres_and_metres(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from gui_robot import process, rwin_gen
    from iyicam.core.params import Param
    from iyicam.gui.dialogs import PreferencesDialog
    from iyicam.gui.forms import ParamForm
    gen = rwin_gen(tmp_path, monkeypatch)
    win, _ = next(gen)
    try:
        d = PreferencesDialog(win.ctrl, win)
        box = d.form.widgets["units"]
        box.setCurrentIndex(box.findData("cm"))
        d.accept()
        process()
        assert win.ctrl.settings.units == "cm" and win.ctrl.units.suffix == " cm"
        f = ParamForm([Param("d", "D", "length", 6.0)], None, win.ctrl.units)
        w = f.widgets["d"]
        assert w.value() == pytest.approx(0.6) and w.suffix() == " cm"
        w.lineEdit().setText("25mm")
        w.interpretText()
        assert f.values()["d"] == pytest.approx(25.0)
    finally:
        gen.close()
