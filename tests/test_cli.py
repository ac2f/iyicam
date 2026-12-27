"""The command line: every command works, and every mistake is an error message, not a traceback."""
import json

import ezdxf
import pytest
from conftest import add_tp, end_mill, make_project

from iyicam import cli
from iyicam.core import shapes


@pytest.fixture
def job(tmp_path):
    p, s, objs = make_project([[shapes.rectangle(10, 10, 100, 60), shapes.circle((60, 40), 15)],
                               [shapes.circle((200, 60), 30)], [shapes.rectangle(250, 20, 80, 40)]], size=(500, 300))
    add_tp(p, "profile", end_mill(6), {"through": True}, objs)
    path = tmp_path / "job.icam"
    p.save(path)
    return path


def run(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def test_posts_plugins_and_info(capsys, job):
    code, out, _ = run(capsys, "posts")
    assert code == 0 and "mach3" in out and "ncstudio" in out
    assert run(capsys, "plugins")[0] == 0
    code, out, err = run(capsys, "info", str(job))
    assert code == 0 and "3 vectors" in out and "1 toolpath" in out


@pytest.mark.parametrize("post", ["mach3", "mach4", "fanuc", "linuxcnc", "ncstudio", "syntec"])
def test_gcode_for_every_post(capsys, job, tmp_path, post):
    out = tmp_path / f"out_{post}"
    code, text, err = run(capsys, "gcode", str(job), "--post", post, "-o", str(out))
    assert code == 0, err
    written = text.split()
    assert written and all(open(w, encoding="ascii").read().strip() for w in written)


def test_import_dxf_and_svg_then_gcode_and_nest(capsys, tmp_path):
    doc = ezdxf.new(units=4)   # millimetres
    doc.modelspace().add_circle((50, 50), 20)
    doc.modelspace().add_lwpolyline([(100, 0), (160, 0), (160, 40), (100, 40)], close=True)
    dxf = tmp_path / "a.dxf"
    doc.saveas(dxf)
    out = tmp_path / "a.icam"
    code, text, err = run(capsys, "import", str(dxf), "-o", str(out))
    assert code == 0 and "2 vectors" in text, err
    nested = tmp_path / "n.icam"
    code, text, err = run(capsys, "nest", str(out), "-o", str(nested), "--iterations", "3", "--fill-holes",
                          "--group-inner", "--width", "600", "--height", "400")
    assert code == 0 and "placed 2, unplaced 0" in text, err
    svg = tmp_path / "b.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="50mm" viewBox="0 0 100 50">'
                   '<rect x="10" y="5" width="30" height="20"/><text x="1" y="1">hi</text></svg>')
    code, text, err = run(capsys, "import", str(svg), "-o", str(tmp_path / "b.icam"))
    assert code == 0 and "1 vectors" in text and "TEXT" in err      # the text was left out, and it says so


@pytest.mark.parametrize("argv,message", [
    (["info", "nothere.icam"], "was not found"),
    (["gcode", "nothere.icam"], "was not found"),
    (["import", "nothere.dxf", "-o", "x.icam"], "was not found"),
    (["nest", "nothere.icam", "-o", "x.icam"], "was not found"),
])
def test_missing_files_are_reported(capsys, tmp_path, monkeypatch, argv, message):
    monkeypatch.chdir(tmp_path)
    code, out, err = run(capsys, *argv)
    assert code != 0 and message in err and "Traceback" not in err


def test_damaged_files_are_reported(capsys, tmp_path):
    bad = tmp_path / "bad.icam"
    bad.write_text("{this is not json")
    for argv in (["info", str(bad)], ["gcode", str(bad)], ["nest", str(bad), "-o", str(tmp_path / "o.icam")]):
        code, out, err = run(capsys, *argv)
        assert code != 0 and err.startswith("error:"), (argv, err)
    dxf = tmp_path / "bad.dxf"
    dxf.write_text("0\nSECTION\nnot a drawing")
    code, out, err = run(capsys, "import", str(dxf), "-o", str(tmp_path / "x.icam"))
    assert code != 0 and err.startswith("error:")
    odd = tmp_path / "odd.icam"
    odd.write_text(json.dumps({"format": "x", "sheets": "nope"}))
    code, out, err = run(capsys, "info", str(odd))
    assert code != 0 and "error:" in err


def test_bad_arguments_are_reported(capsys, job, tmp_path):
    assert run(capsys, "gcode", str(job), "--post", "nope")[0] == 2
    assert run(capsys, "gcode", str(job), "--sheet", "7")[0] == 2
    assert run(capsys, "gcode", str(job), "--sheet", "zero")[0] == 2
    code, out, err = run(capsys, "nest", str(job), "-o", str(tmp_path / "o.icam"), "--angles", "a,b")
    assert code == 2 and "--angles" in err
    code, out, err = run(capsys, "nest", str(job), "-o", str(tmp_path / "o.icam"), "--rotate-layer", "Nope=none")
    assert code == 2 and "--rotate-layer" in err
    code, out, err = run(capsys, "nest", str(job), "-o", str(tmp_path / "o.icam"), "--leftover", "wide")
    assert code != 0 and "error" in err


def test_a_project_with_nothing_to_do(capsys, tmp_path):
    p, s, _ = make_project([])
    path = tmp_path / "empty.icam"
    p.save(path)
    assert run(capsys, "info", str(path))[0] == 0
    code, out, err = run(capsys, "gcode", str(path), "-o", str(tmp_path / "e.nc"))
    assert code == 1                    # nothing was written: not a success, and not a crash
    code, out, err = run(capsys, "nest", str(path), "-o", str(tmp_path / "n.icam"))
    assert code in (0, 1) and "Traceback" not in err


def test_help_lists_the_commands_without_opening_a_window(capsys, monkeypatch):
    from iyicam import __main__ as entry

    def no_window(*_a, **_k):
        raise AssertionError("the window must not open for --help")
    monkeypatch.setattr("iyicam.gui.app.main", no_window)
    with pytest.raises(SystemExit) as exit_:
        entry.main(["--help"])
    assert exit_.value.code == 0
    out = capsys.readouterr().out
    assert "nest" in out and "gcode" in out


def test_export_dxf_with_layers_and_every_version(capsys, job, tmp_path):
    from iyicam.core.document import Project
    p = Project.load(job)
    p.add_layer("Pocket", "#00aa00")
    p.sheets[0].vectors[0].layer_id = p.layers[-1].id
    p.save(job)
    code, out, err = run(capsys, "export", str(job))
    f = job.with_suffix(".dxf")
    assert code == 0 and "3 vectors" in out and f.exists() and err == ""
    doc = ezdxf.readfile(str(f))
    assert doc.acad_release == "R2010" and "Pocket" in doc.layers and doc.layers.get("Pocket").rgb == (0, 170, 0)
    for given, release in (("2018", "R2018"), ("R2013", "R2013"), ("2000", "R2000"), ("12", "R12"), ("r2004", "R2004")):
        out_file = tmp_path / f"v{given}.dxf"
        assert run(capsys, "export", str(job), "-o", str(out_file), "--dxf-version", given)[0] == 0
        assert ezdxf.readfile(str(out_file)).acad_release == release
    code, _, _ = run(capsys, "export", str(job), "-o", str(tmp_path / "s.svg"))
    assert code == 0 and (tmp_path / "s.svg").read_text(encoding="utf-8").startswith("<svg")


def test_export_mistakes_are_messages(capsys, job, tmp_path):
    for argv, text in ((("export", str(job), "--dxf-version", "1999"), "unknown DXF version"),
                       (("export", str(job), "-o", str(tmp_path / "a.svg"), "--dxf-version", "2000"), "for .dxf"),
                       (("export", str(job), "-o", str(tmp_path / "a.xyz")), "no exporter"),
                       (("export", str(job), "--sheet", "9"), "--sheet"),
                       (("export", str(tmp_path / "missing.icam")), "was not found")):
        code, _, err = run(capsys, *argv)
        assert code != 0 and text in err and "Traceback" not in err, argv


def test_export_all_sheets_one_file_each(capsys, job, tmp_path):
    from iyicam.core import shapes
    from iyicam.core.document import Project, VectorObject
    p = Project.load(job)
    second = p.add_sheet("Second")
    second.vectors.append(VectorObject([shapes.circle((50, 50), 20)], p.layers[0].id, "c"))
    p.save(job)
    code, out, _ = run(capsys, "export", str(job), "--sheet", "all", "-o", str(tmp_path / "all.dxf"))
    assert code == 0
    counts = [len(list(ezdxf.readfile(str(tmp_path / f"all_{i}.dxf")).modelspace())) for i in (1, 2)]
    assert counts == [4, 1]                                   # (the first vector holds two outlines)


def test_gcode_that_lacks_a_toolpath_is_no_success(tmp_path, capsys):
    """A script that saves and cuts must not take files that lack a toolpath for the whole job."""
    from conftest import add_tp, end_mill, make_project
    p, _s, objs = make_project([[shapes.rectangle(20, 20, 50, 40)], [shapes.rectangle(100, 20, 50, 40)]])
    add_tp(p, "profile", end_mill(6.0), {"cut_depth": 3.0, "through": False}, [objs[0]]).name = "good"
    bad = add_tp(p, "no_such_kind", end_mill(6.0), {}, [objs[1]])
    bad.name = "Harfler"
    f = tmp_path / "j.icam"
    p.save(f)
    code, out, err = run(capsys, "gcode", str(f), "-o", str(tmp_path / "e.nc"))
    assert code == 1 and "Harfler" in err and (tmp_path / "e.nc").is_file() and "e.nc" in out
    # one that cuts nothing is said as well; one that is switched off is not
    bad.op, bad.params = "profile", {"cut_depth": 0.0, "through": False}
    p.save(f)
    code, out, err = run(capsys, "gcode", str(f), "-o", str(tmp_path / "e.nc"))
    assert code == 1 and "Harfler" in err
    bad.enabled = False
    p.save(f)
    assert run(capsys, "gcode", str(f), "-o", str(tmp_path / "e.nc"))[::2] == (0, "")
