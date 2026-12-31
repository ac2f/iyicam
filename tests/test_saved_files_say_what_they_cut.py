"""What a saved file is called is what it cuts, and what is saved depends on what is ticked, never on which sheet of its side
is open (an isolated sheet is a side of its own)."""
import re

import pytest

from conftest import add_tp, end_mill, make_project, vbit
from iyicam.builtins import ensure_registered
from iyicam.cam.job import compute_all, sheet_toolpaths
from iyicam.core import shapes
from iyicam.core.registry import REGISTRY
from iyicam.post import naming
from iyicam.post.export import named_files

ensure_registered(REGISTRY)


def lowest(text: str) -> float:
    """The depth a G-code file really goes to (comments left out)."""
    code = re.sub(r"\([^)]*\)", "", text)
    return -min(float(z) for z in re.findall(r"Z(-?\d+(?:\.\d+)?)", code))


@pytest.mark.parametrize("op,params", [
    ("profile", {"through": True, "overcut": 0.0, "cut_depth": 0.5}),       # (kesim01c0.5 that cut 8 mm)
    ("profile", {"through": True, "overcut": 0.3, "cut_depth": 0.5}),
    ("profile", {"through": True, "cut_depth": 3.0, "finish_pass": 0.5, "stepdown": 2.0}),
    ("profile", {"through": False, "cut_depth": 0.5, "overcut": 2.0}),
    ("profile", {"through": False, "cut_depth": 6.0, "stepdown": 2.5, "tabs": True}),
    ("pocket", {"through": True, "overcut": 0.0, "cut_depth": 1.0}),
    ("pocket", {"cut_depth": 4.0, "start_depth": 1.0}),
    ("drill", {"through": True, "overcut": 1.0, "cut_depth": 2.0}),
    ("drill", {"through": False, "cut_depth": 5.0, "peck": 2.0}),
    ("engrave", {"cut_depth": 1.5}),
    ("engrave", {"depth_mode": "width", "line_width": 2.0, "cut_depth": 7.0}),
    ("fluting", {"start_depth": 1.0, "cut_depth": 2.0}),
    ("vcarve", {}),
])
def test_the_depth_in_the_name_is_the_depth_in_the_file(op, params):
    p, s, objs = make_project([shapes.circle((150, 100), 20)], size=(400, 300))
    s.thickness = 8.0                                                      # (not the project's 18)
    tool = vbit() if op == "vcarve" or params.get("depth_mode") == "width" else end_mill(4, stepdown=22)
    if op == "drill":
        tool = end_mill(4, stepdown=22)
        tool.type = "drill"
    add_tp(p, op, tool, params, objs)
    res = compute_all(p, REGISTRY)
    tps = sheet_toolpaths(p, res, s)
    assert tps and all(tp.moves for tp in tps), [r.error or r.warnings for r in res.values()]
    said = []
    (stem, text), = named_files(p, s, tps, REGISTRY.posts["mach3"], lambda g: said.append(
        naming.values_for(p, s, 1, 1, "x", "", g)) or naming.render(["c{cut_depth}z{safe_z}"], said[-1]))
    assert float(said[-1]["cut_depth"]) == pytest.approx(lowest(text), abs=2e-3)
    assert naming.segments(p, s, tps, "{final_depth}").split("-")[0] == said[-1]["cut_depth"]
    if op != "vcarve":                                                    # (a name with {cut_depth}, before it is calculated)
        assert float(naming.toolpath_values(p, p.toolpaths[0], s)["cut_depth"]) == pytest.approx(lowest(text), abs=2e-3)


def test_the_name_says_what_was_calculated_when_the_settings_changed_after_it():
    p, s, objs = make_project([shapes.rectangle(50, 50, 100, 60)], size=(400, 300))
    t = add_tp(p, "profile", end_mill(6), {"through": False, "cut_depth": 4.0}, objs)
    tps = sheet_toolpaths(p, compute_all(p, REGISTRY), s)
    t.params["cut_depth"], p.material.safe_z = 9.0, 33.0                    # (not calculated again: the file still cuts 4 mm)
    v = naming.values_for(p, s, 1, 1, "x", "", tps)
    assert v["cut_depth"] == "4" and v["safe_z"] == "10"


# -- the Save G-code window -------------------------------------------------------------------------------------
pytest.importorskip("PySide6.QtWidgets")


@pytest.fixture
def job(tmp_path, monkeypatch):
    """Three sheets (the last one isolated): A on the first, B on the second, C of layers on both, D on the isolated one, E
    cuts nothing."""
    from gui_robot import rwin_gen

    from iyicam.core import scope
    from iyicam.core.document import Selection, ToolpathDef, VectorObject
    gen = rwin_gen(tmp_path / "h", monkeypatch)
    win, robot = next(gen)
    c = win.ctrl
    p = c.project
    s1 = p.sheets[0]
    s1.name = "Bir"
    s2, s3 = p.add_sheet("Iki", 600, 400), p.add_sheet("Uc", 600, 400)
    layer = p.layers[0].id
    vec = []
    for k, s in enumerate((s1, s2, s3)):
        vec.append(VectorObject([shapes.rectangle(40 + 10 * k, 40, 80, 60)], layer))
        s.vectors.append(vec[-1])
    scope.isolate(p, [s3.id])

    def tp(name, sel, **kw):
        p.toolpaths.append(ToolpathDef(name, "profile", end_mill(6), {"through": True, "overcut": 0.0, "cut_depth": 0.5}, sel, **kw))
        return p.toolpaths[-1]
    t = {"A": tp("A", Selection("vectors", [vec[0].id]), sheet_ids=[s1.id]),
         "B": tp("B", Selection("vectors", [vec[1].id]), sheet_ids=[s2.id]),
         "C": tp("C", Selection("layers", [], [layer])),
         "D": tp("D", Selection("vectors", [vec[2].id]), sheet_group=s3.group),
         "E": tp("E", Selection("vectors", ["gone"]), sheet_ids=[s1.id])}
    c.recalculate()
    yield win, robot, c, (s1, s2, s3), t
    gen.close()


def window(c, win, ids, folder=None):
    from iyicam.gui.dialogs import ExportDialog
    d = ExportDialog(c, win, only={t.id for t in ids})
    while d._name_rows.count() > 1:
        d._remove_prefix(d._name_rows.itemAt(0).layout())
    d._name_rows.itemAt(0).layout().itemAt(0).widget().setText("{toolpath_name}c{cut_depth}")
    if folder is not None:
        d.folder.setText(str(folder))
    d._soon.timeout.emit()                                                  # (a new name: the G-code is shown again)
    return d


def plain(text):
    return re.sub(r"\( Generated by[^\n]*", "", text.replace("\r\n", "\n"))


@pytest.mark.parametrize("ticks", ["A", "B", "D", "AB", "BD", "C", "ABCD"])
@pytest.mark.parametrize("scope", ["project", "sheet"])
def test_the_sheet_that_is_open_changes_nothing_on_its_side(job, tmp_path, ticks, scope):
    """Of the sheets of one side, which one is open changes nothing; an isolated sheet (and what it cuts) is never shown from
    the rest, nor the rest from it."""
    win, robot, c, sheets, t = job
    c.project.metadata["revisions"] = {"project": 2, "groups": {}, "sheets": {sheets[0].id: 3, sheets[1].id: 5, sheets[2].id: 7},
                                       "scope": scope, "rule": "never", "version": 2}
    side_of = {0: "ABCE", 1: "ABCE", 2: "D"}
    seen = []
    for k, open_sheet in enumerate(sheets):
        c.set_sheet(open_sheet.id)
        d = window(c, win, [t[x] for x in ticks], tmp_path / str(k))
        names = [d.list.item(i).text() for i in range(d.list.count())]
        assert {n.split("  ")[1] if n.startswith("[") else n.split("  ")[0] for n in names} == set(side_of[k])
        mine = [x for x in ticks if x in side_of[k]]
        written = d._save() if mine else []
        seen.append((names, d.name_preview.text(), plain(d.text.toPlainText()), d.revision.value(), d.heights.text(),
                     sorted((f.name, plain(f.read_text())) for f in written)))
        d.close()
        cut = {"A": 1, "B": 1, "C": 2, "D": 1}
        by_sheet = {"A": {0}, "B": {1}, "C": {0, 1}, "D": {2}}
        files = seen[-1][-1]
        assert len(files) == len(set().union(set(), *(by_sheet[x] for x in mine)))   # (a file for every sheet cut on)
        assert sum(text.count(f"( {x} -") for x in mine for _n, text in files) == sum(cut[x] for x in mine)  # (none left out)
        for name, text in files:
            assert float(re.search(r"c([\d.]+?)(_\d+)?\.", name).group(1)) == pytest.approx(lowest(text))
    assert seen[0] == seen[1]
    assert not [m for m in robot.messages if m[0] in ("warning", "question")]


def test_what_is_shown_is_what_is_written(job, tmp_path):
    win, _robot, c, sheets, t = job
    for per in (False, True):
        d = window(c, win, [t["A"], t["C"]], tmp_path / str(per))
        d.per_toolpath.setChecked(per)
        promised = d.name_preview.text()
        shown = plain(d.text.toPlainText())
        written = d._save()
        assert promised == "Files: " + ", ".join(f.name for f in written)
        first = [f for f in written if plain(f.read_text()).strip() in shown]
        assert len(first) == (2 if per else 1)                               # (every file of the first sheet, word for word)
        d.close()


def test_one_sheet_can_be_chosen_and_a_toolpath_of_another_is_still_saved(job, tmp_path):
    win, _robot, c, (s1, s2, s3), t = job
    d = window(c, win, [t["B"], t["C"]], tmp_path / "one")
    d.sheets.setCurrentIndex(d.sheets.findData(s1.id))
    assert [s.id for s in d._saved_sheets()] == [s1.id, s2.id]
    assert [tp.name for tp in d.toolpaths(s1)] == ["C"] and [tp.name for tp in d.toolpaths(s2)] == ["B"]
    d.close()


def test_a_ticked_toolpath_without_cuts_is_never_left_out_without_a_word(job, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    win, _robot, c, _sheets, t = job
    d = window(c, win, [t["A"], t["E"]], tmp_path / "out")
    assert [n for n, _why in d.left_out()] == ["E"] and "NOT IN THE FILES: E" in d.text.toPlainText()
    asked = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: asked.append(a[2]) or QMessageBox.No))
    assert d._save() == [] and "E: " in asked[0] and not (tmp_path / "out").exists()
    d.close()


def test_files_of_one_name_from_two_sheets_do_not_replace_each_other(job, tmp_path):
    win, _robot, c, (s1, s2, _s3), t = job
    s2.name = s1.name
    d = window(c, win, [t["A"], t["B"]], tmp_path / "out")
    d._name_rows.itemAt(0).layout().itemAt(0).widget().setText("{sheet_name}")
    written = d._save()
    assert len(written) == 2 == len({str(f).lower() for f in written}) and all(f.exists() for f in written)
    d.close()


def test_what_changes_while_the_window_is_open_is_asked_before_it_is_saved(job, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    win, _robot, c, (s1, *_), t = job
    d = window(c, win, [t["A"]], tmp_path / "out")
    s1.thickness = 11.0                                                    # (as Material Setup does)
    asked = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: asked.append(a[2]) or QMessageBox.Yes))
    f, = d._save()
    assert len(asked) == 1 and f.name == "Ac11.tap" and lowest(f.read_text()) == pytest.approx(11.0)
    d.close()


def test_a_number_typed_for_a_sheet_stays_with_that_sheet(job):
    win, _robot, c, (s1, s2, _s3), t = job
    d = window(c, win, [t["A"]])
    d.rev_scope.setCurrentIndex(d.rev_scope.findData("sheet"))
    d.revision.setValue(40)
    d._tick(lambda x: x.id == t["B"].id)
    assert d.revision.value() != 40 and d._revision_for(s1) == 40
    d._tick(lambda x: x.id == t["A"].id)
    assert d.revision.value() == 40
    d.close()
