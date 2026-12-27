"""Every file of a save has a name of its own: a file that is numbered because its name is taken does not take the name of another
(it was written over, and the toolpath in it never reached the machine)."""
import itertools
import re

import pytest

from conftest import add_tp, end_mill, make_project
from iyicam.cam.job import compute_all
from iyicam.core import shapes
from iyicam.core.registry import REGISTRY
from iyicam.post import naming
from iyicam.service import ops

ORDERS = sorted(set(itertools.permutations(["kesim", "kesim", "kesim_2"]))) + [("Kesim_2", "kesim", "KESIM", "kesim_3", "kesim_2")]


def project(names):
    p, s, objs = make_project([[shapes.rectangle(10 + 60 * i, 10, 40, 30)] for i in range(len(names))])
    for i, (n, o) in enumerate(zip(names, objs)):
        add_tp(p, "profile", end_mill(4.0 + i), {"cut_depth": 1.0 + i, "through": False}, [o]).name = n
    return p


def test_a_name_that_is_free():
    taken = set()
    assert [naming.own_name(n, taken) for n in ("a.tap", "A.tap", "a_2.tap", "a.tap", "b", "b", "r.1/a.tap", "r.1/a.tap")] == \
        ["a.tap", "A_2.tap", "a_2_2.tap", "a_3.tap", "b", "b_2", "r.1/a.tap", "r.1/a_2.tap"]


@pytest.mark.parametrize("names", ORDERS)
@pytest.mark.parametrize("parts", [None, ["{toolpath_name}"]])
def test_the_page_gives_every_file_its_own_name(names, parts):
    r = ops.op_gcode({"project": project(names).to_dict(), "post": "mach3", "per_toolpath": True, "file_name": "is",
                      **({"name_parts": parts} if parts else {})})
    got = [f["name"].lower() for f in r["files"]]
    assert len(got) == len(names) == len(set(got)), got


@pytest.mark.parametrize("names", ORDERS)
def test_the_save_window_writes_every_toolpath(names, tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from gui_robot import rwin_gen
    from iyicam.gui.dialogs import ExportDialog
    gen = rwin_gen(tmp_path, monkeypatch)
    win, _ = next(gen)
    try:
        c = win.ctrl
        c.project = project(names)
        c.results.clear()
        c.results.update(compute_all(c.project, REGISTRY))
        d = ExportDialog(c, win)
        d._tick(lambda t: True)
        d.per_toolpath.setChecked(True)
        d._name_rows.itemAt(0).layout().itemAt(0).widget().setText("{toolpath_name}")
        out = tmp_path / "out"
        d.folder.setText(str(out))
        written = d._save()
        files = [f.read_text() for f in out.iterdir()]
        assert len(written) == len(files) == len(names)
        deepest = sorted(min(float(z) for z in re.findall(r"Z(-?[\d.]+)", t)) for t in files)
        assert deepest == [-1.0 - i for i in reversed(range(len(names)))]            # (each toolpath, by its depth, in one file)
    finally:
        gen.close()
