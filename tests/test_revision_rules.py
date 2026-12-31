"""When the revision of the G-code counts up (iyicam/post/revision.py), the date variables of the file and toolpath names
(the date the project was made and today, in any form), and the preview following a toolpath that was just made."""
import datetime as dt
import json
import os

import pytest
from conftest import add_tp, end_mill, make_project

from iyicam.core import shapes
from iyicam.core.document import Project
from iyicam.post import naming, revision

DAY1 = dt.datetime(2026, 12, 8, 9, 30)
DAY2 = dt.datetime(2026, 12, 9, 8, 0)


def _save(p, key="project", fp=None, now=DAY1, rule=None):
    """One save of a scope: the number it takes, then what the rule keeps for the next one."""
    n = revision.to_use(p, key, rule, fp, now)
    revision.saved(p, key, n, rule, fp, now)
    return n


def test_every_save_is_a_new_revision_by_default():
    p = Project("t")
    assert revision.rule_of(p) == "every" and revision.scope_of(p) == "set"
    assert [_save(p) for _ in range(3)] == [1, 2, 3]
    assert p.metadata["revisions"]["project"] == 4


def test_only_when_the_toolpaths_changed():
    p = Project("t")
    revision.set_rule(p, "changed")
    assert _save(p, fp="a") == 1
    assert _save(p, fp="a") == 1                 # (the same toolpaths: the same revision)
    assert _save(p, fp="b") == 2                 # (something changed)
    assert _save(p, fp="b") == 2
    revision.set_stored(p, "project", 7)         # (a number typed: it is taken as it is)
    assert _save(p, fp="c") == 7 and _save(p, fp="d") == 8


def test_once_a_day_and_never():
    p = Project("t")
    revision.set_rule(p, "daily")
    assert _save(p, now=DAY1) == 1 and _save(p, now=DAY1.replace(hour=17)) == 1
    assert _save(p, now=DAY2) == 2 and _save(p, now=DAY2) == 2
    q = Project("t")
    revision.set_rule(q, "never")
    assert [_save(q) for _ in range(3)] == [1, 1, 1]


def test_every_scope_counts_for_itself():
    p = Project("t")
    a, b = p.sheets[0], p.add_sheet("B", 100, 100)
    a.group = "Pleksi"
    assert revision.key_for("sheet", a) == "sheet:" + a.id and revision.key_for("group", a) == "group:Pleksi"
    assert revision.key_for("group", b) == "project" and revision.key_for("project", a) == "project"
    for _ in range(2):
        _save(p, revision.key_for("sheet", a))
    assert revision.stored(p, revision.key_for("sheet", a)) == 3 and revision.stored(p, revision.key_for("sheet", b)) == 1
    assert p.metadata["revisions"]["sheets"][a.id] == 3


def test_reading_a_number_changes_nothing_in_the_project():
    p = Project("t")
    before = json.dumps(p.metadata, sort_keys=True)
    assert revision.for_sheet(p, p.sheets[0]) == 1 and json.dumps(p.metadata, sort_keys=True) == before


def test_the_fingerprint_follows_the_toolpaths_not_their_names():
    p, s, objs = make_project([[shapes.rectangle(10, 10, 100, 60)]])
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)

    class Tp:
        def_id = t.id
    one = revision.fingerprint(p, [(s, [Tp()])])
    t.name = "Another name"
    assert revision.fingerprint(p, [(s, [Tp()])]) == one
    t.params["through"] = False
    t.params["cut_depth"] = 5.0
    assert revision.fingerprint(p, [(s, [Tp()])]) != one


def test_the_date_variables_take_any_form():
    v = naming.values("Job", now=dt.datetime(2026, 12, 8, 9, 5, 7), created=dt.datetime(2026, 11, 2, 14, 15))
    assert v["date"] == "2026-12-08" and v["time"] == "0905" and v["project_date"] == "2026-11-02" and v["project_time"] == "1415"
    parts = ["{project_date:%y%m%d}", "{date:%d.%m.%Y}", "{time:%H-%M-%S}", "R{revision:02}"]
    assert naming.check(parts)[0] == parts
    assert naming.render(parts, {**v, "revision": "3"}) == "261102_08.12.2026_09-05-07_R03"
    assert naming.render(["{date:%H:%M}"], v) == "09_05"                # (a colon is not written in a file name)
    assert naming.fill("Rev {project_date:%Y}", v) == "Rev 2026"
    for n in ("project_date", "project_time", "date", "time"):
        assert n in naming.NAMES and n in naming.TOOLPATH_NAMES
    with pytest.raises(naming.NamingError):
        naming.check(["{projet_date:%Y}"])


def test_the_project_keeps_when_it_was_made_and_an_old_file_has_the_time_of_its_file(tmp_path):
    p = Project("t")
    made = dt.datetime.fromisoformat(p.metadata["created"])
    assert abs((dt.datetime.now() - made).total_seconds()) < 60 and naming.project_created(p) == made
    f = tmp_path / "new.icam"
    p.save(f)
    assert Project.load(f).metadata["created"] == p.metadata["created"]          # (kept in the file)
    old = tmp_path / "old.icam"
    d = p.to_dict()
    d["metadata"] = {}
    old.write_text(json.dumps(d), encoding="utf-8")
    os.utime(old, (dt.datetime(2025, 3, 4, 5, 6).timestamp(),) * 2)
    q = Project.load(old)
    assert q.metadata["created"].startswith("2025-03-04T05:06")
    q.metadata.pop("created")
    q.path = None
    assert abs((dt.datetime.now() - naming.project_created(q)).total_seconds()) < 60     # (nothing to go by: now)


def test_toolpath_names_take_the_dates_the_project_and_the_revision():
    p, s, objs = make_project([[shapes.rectangle(10, 10, 100, 60)]])
    p.metadata["created"] = "2026-11-02T14:15:00"
    p.name = "Kapak"
    t = add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    t.name = "{project_name} {project_date:%d%m%y} R{revision} {date}"
    assert naming.toolpath_name(p, t, s) == f"Kapak 021126 R1 {dt.date.today().isoformat()}"
    revision.set_rule(p, scope="project")
    revision.set_stored(p, "project", 5)
    assert naming.toolpath_name(p, t, s).startswith("Kapak 021126 R5 ")


def test_the_save_window_counts_by_the_rule_chosen(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from gui_robot import rwin_gen
    from test_cutedit import parts
    from iyicam.gui.dialogs import ExportDialog
    gen = rwin_gen(tmp_path / "h", monkeypatch)
    win, _ = next(gen)
    try:
        c, t, objs = parts(win)
        c.recalculate()
        out = tmp_path / "nc"
        out.mkdir()
        d = ExportDialog(c, win)
        d._tick(lambda t: t.enabled)
        d.folder.setText(str(out))
        d._add_prefix("R{revision}")
        d._add_prefix("{project_date:%y%m%d}")
        d.rev_rule.setCurrentIndex(d.rev_rule.findData("changed"))
        assert c.project.metadata["revisions"]["rule"] == "changed"
        d.save()
        d._tick(lambda t: t.enabled)                    # (what was saved is not ticked any more)
        d.save()                                        # (the same toolpaths: the same revision, the file again)
        d._tick(lambda t: t.enabled)
        assert d.revision.value() == 1
        made = dt.datetime.fromisoformat(c.project.metadata["created"]).strftime("%y%m%d")
        assert sorted(f.stem.split("_")[-2:] == ["R1", made] for f in out.rglob("*.tap")) == [True]
        c.project.toolpath(t.id).params["cut_depth"] = 3.0      # (a toolpath changed: the next save is a new revision)
        c.project.toolpath(t.id).params["through"] = False
        d._name_changed()
        assert d.revision.value() == 2 and "_R2_" in d.name_preview.text()
        d.close()
        d = ExportDialog(c, win)                         # (the rule is kept in the project)
        assert d.rev_rule.currentData() == "changed"
        d.close()
    finally:
        gen.close()


def test_a_new_toolpath_is_the_one_the_panels_show(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from gui_robot import process, rwin_gen
    from test_cutedit import parts
    from iyicam.core.document import Selection, ToolpathDef
    from iyicam.core.tooling import Tool
    gen = rwin_gen(tmp_path / "h", monkeypatch)
    win, _ = next(gen)
    try:
        c, first, objs = parts(win)
        win.cut_order(first.id)
        process()
        assert win.cutorder_panel.tid == first.id and win.toolpaths_panel.selected_ids() == [first.id]
        second = ToolpathDef("Second", "profile", Tool("EM3", "end_mill", 3.0, 2, stepdown=3.0), {"through": True},
                             Selection("vectors", [o.id for o in objs]))
        c.add_toolpath(second)
        process()
        assert win.toolpaths_panel.selected_ids() == [second.id]
        assert win.cutorder_panel.tid == second.id                 # (not the first one any more)
        win.cutorder_dock.hide()                                   # (a panel not on show: the new one when it is shown)
        third = ToolpathDef("Third", "profile", Tool("EM2", "end_mill", 2.0, 3, stepdown=2.0), {"through": True},
                            Selection("vectors", [o.id for o in objs]))
        c.add_toolpaths([third])
        process()
        win.cutorder_dock.show()
        process()
        assert win.toolpaths_panel.selected_ids() == [third.id] and win.cutorder_panel.tid == third.id
    finally:
        gen.close()
