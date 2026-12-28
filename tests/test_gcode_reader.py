import math

import pytest
from test_post import job_project

from iyicam.cam.gcode_reader import ReadOptions, read_gcode
from iyicam.cam.moves import ArcMove, DrillCycle, PathStats
from iyicam.core.registry import REGISTRY
from iyicam.post.engine import ORIGINS
from iyicam.post.export import post_toolpaths
from iyicam.post.loader import BUILTIN_DIR


def total(tps):
    st = PathStats()
    for tp in tps:
        st = st.merge(tp.stats())
    return st


@pytest.mark.parametrize("post_id", sorted(p.stem for p in BUILTIN_DIR.glob("*.toml")))
@pytest.mark.parametrize("variant", ["plain", "inch_origin_bottom", "r_arcs"])
def test_posted_gcode_reads_back_to_the_same_toolpaths(post_id, variant):
    """Post every built-in post, read it back and compare: catches arc, unit and offset errors."""
    p, s, tps = job_project()
    post = REGISTRY.posts[post_id]
    if variant != "plain":
        from iyicam.post.engine import PostProcessor
        d = dict(post.definition)
        opts = dict(d.get("options", {}))
        if variant == "r_arcs":
            opts["arcs"] = "r"
        else:
            opts["units"] = "inch"
            opts["decimals"] = 5
            p.material.z_zero = "bottom"
            p.material.xy_origin = "center"
        d["options"] = opts
        post = PostProcessor(d)
    files = post_toolpaths(p, s, tps, post, "rt")
    fx, fy = ORIGINS[p.material.xy_origin]
    opt = ReadOptions(fx * s.width, fy * s.height,
                      p.sheet_thickness(s) if p.material.z_zero == "bottom" else 0.0)
    back = [tp for _, text in files for tp in read_gcode(text, opt)]
    a, b = total(tps), total(back)
    assert b.feed_length == pytest.approx(a.feed_length, rel=2e-3)
    assert b.zmin == pytest.approx(a.zmin, abs=2e-3)
    for attr in ("xmin", "ymin", "xmax", "ymax"):
        assert getattr(b, attr) == pytest.approx(getattr(a, attr), abs=0.01)
    if variant == "plain" and post.options["drill_cycles"]:
        assert any(isinstance(m, DrillCycle) for tp in back for m in tp.moves)


def test_read_gcode_basics():
    text = """%
O1000 (test)
N10 G21 G90 G17
N20 T2 M6
N30 G0 X0 Y0 Z5
N40 G1 Z-1 F600
N50 G2 X10 Y0 I5 J0 F1200 ; half circle
N60 G91 G1 X5
N70 G90 G3 X25 Y0 R5
G20 G1 X1
M30
%"""
    tps = read_gcode(text)
    assert len(tps) == 1 and tps[0].tool.number == 2
    arcs = [m for m in tps[0].moves if isinstance(m, ArcMove)]
    assert len(arcs) == 2
    assert arcs[0].cw and (arcs[0].cx, arcs[0].cy) == (5, 0)
    assert not arcs[1].cw and arcs[1].cx == pytest.approx(20)
    assert tps[0].moves[-1].x == pytest.approx(25.4)
    st = tps[0].stats()
    assert st.feed_length == pytest.approx(6 + math.pi * 5 + 5 + math.pi * 5 + 0.4, abs=1e-6)


def tool(name, d, number=1):
    from iyicam.core.tooling import Tool
    return Tool(name=name, diameter=d, number=number)


def test_the_tool_of_a_file_is_the_one_it_names_and_not_the_last_of_that_number():
    from iyicam.cam.gcode_reader import file_tools
    lib = [tool("End Mill 3 mm", 3), tool("End Mill 4X22 mm ", 4), tool("End Mill 50mm", 50), tool("Drill", 5, 10)]
    head = "%\n( Tools: T1 End Mill 4X22 mm )\nT1M6\n"
    assert file_tools(head, lib)[1].diameter == 4 and file_tools(head, lib)[10].diameter == 5
    assert file_tools("(TOOLS T1 END MILL 50MM, T10 DRILL)\n", lib)[1].diameter == 50
    assert file_tools("( Tools: T1 End Mill 4X22 mm YMAX: 2952.8 SHEET_HEIGHT: 3200)\n", lib)[1].diameter == 4
    assert file_tools("( Tools: T1 End Mill 6 mm )\n", lib)[1].diameter == 6        # (deleted from the library: by its name)
    assert file_tools("T1M6\n", lib)[1].diameter == 3
    assert file_tools("T1M6\n", lib, [lib[1]])[1].diameter == 4                      # (the one the project cuts with)
    assert file_tools("T1M6\n", lib, name="C:\\a\\001d40-kesim0z15.tap")[1].diameter == 4
    assert file_tools("T1M6\n", lib, name="/a/1d4_Profile.tap")[1].diameter == 4 and file_tools("", lib, name="1d7.tap")[1].diameter == 7
    assert file_tools("T1M6\n", lib, name="001d50-kesim.tap")[1].diameter == 5
    assert file_tools("T1M6\n", lib, name="001d0-kesim.tap")[1].diameter == 3
    assert file_tools("T1M6\n", lib, name="003-kesim--DIA4MM.tap")[1].diameter == 4


def test_words_that_are_no_moves_are_not_read_as_moves():
    def ends(text):
        return [(m.x, m.y, m.z) for tp in read_gcode(text) for m in tp.moves if hasattr(m, "x")]
    base = "G90 G21\nG0 X10 Y10 Z5\n"
    assert ends(base + "G4 X1.5\nG1 X20\n") == [(10, 10, 5), (20, 10, 5)]
    assert ends(base + "G4P3M3G0Z45\n") == [(10, 10, 5), (10, 10, 45)]
    assert ends(base + "(a (b) X99)\n(open X88\nG1 X20\n") == [(10, 10, 5), (20, 10, 5)]
    got = ends(base + "G91 G28 Z0\nG90\nG53 G0 Z0\nG10 L2 P1 X0 Y0\nG0 X30 Y30\nG1 Z-2\n")
    assert got[0] == (10, 10, 5) and got[1][:2] == (30, 30) and got[1][2] > 0 and got[2] == (30, 30, -2) and len(got) == 3
    z = read_gcode("G0 X5 Y5\nG0 Z30\n", ReadOptions(z_offset=18.0))[0].moves[0].z
    assert z > 0                                                                      # (not at the table before Z is known)


def test_a_tool_called_early_cuts_after_its_change_and_other_cycles_are_holes():
    tps = read_gcode("T1 M6\nG0 X0 Y0 Z5\nT2\nG1 X10 F500\nM6\nG0 X20\nG73 X20 Y20 Z-6 R2 Q2\nX40\nG80\n")
    assert [tp.tool.number for tp in tps] == [1, 2] and tps[0].moves[-1].x == 10
    holes = [m for m in tps[1].moves if isinstance(m, DrillCycle)]
    assert [(h.x, h.z) for h in holes] == [(20, -6), (40, -6)]
    assert [tp.tool.number for tp in read_gcode("T1\nG1 X10\nT2\nG1 X20\n")] == [1, 2]     # (no M6 in the file)
