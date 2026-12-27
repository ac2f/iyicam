"""What a file says to the spindle and the coolant from one toolpath to the next, and tools that share a number."""
import copy
import re

import pytest

from conftest import add_tp, end_mill, make_project
from iyicam.builtins import ensure_registered
from iyicam.cam.job import compute_all, sheet_toolpaths
from iyicam.core import shapes
from iyicam.core.registry import REGISTRY
from iyicam.post.engine import PostProcessor
from iyicam.post.export import post_toolpaths

ensure_registered(REGISTRY)
POSTS = ["mach3", "mach4", "linuxcnc", "fanuc", "syntec", "ncstudio", "ncstudio_atc"]


def tool(number=1, d=6.0, rpm=18000, coolant="off", turn="cw"):
    t = end_mill(d)
    t.number, t.spindle_speed, t.coolant, t.spindle_dir = number, rpm, coolant, turn
    return t


def files(tools, post):
    p, s, objs = make_project([[shapes.rectangle(10 + 90 * i, 10, 50, 40)] for i in range(len(tools))], size=(600, 300))
    for t, o in zip(tools, objs):
        add_tp(p, "profile", t, {"cut_depth": 3.0, "through": False}, [o])
    tps = sheet_toolpaths(p, compute_all(p, REGISTRY), s)
    return [text for _suffix, text in post_toolpaths(p, s, tps, REGISTRY.posts[post] if isinstance(post, str) else post, "x")]


def spoken(text, words):
    """The words of the program that are one of ``words`` (M03 is M3), comments left out."""
    body = re.sub(r"\(.*?\)", "", text)
    return [w for w in (m[0] + str(int(m[1:])) for m in re.findall(r"[SMT]\d+", body)) if w in words]


@pytest.mark.parametrize("post", POSTS)
def test_the_speed_of_every_toolpath_is_written_when_the_tool_stays(post):
    out = "".join(files([tool(rpm=18000), tool(rpm=9000), tool(rpm=9000), tool(rpm=12000)], post))
    assert spoken(out, {"S18000", "S9000", "S12000"}) == ["S18000", "S9000", "S12000"]
    assert len(spoken(out, {"T1"})) <= 1 and len(spoken(out, {"M6"})) <= 1          # (the tool is not changed for it)


def test_the_speed_stands_before_the_first_move_of_its_toolpath():
    lines = files([tool(rpm=18000), tool(rpm=9000)], "mach3")[0].splitlines()
    at = next(i for i, ln in enumerate(lines) if "S9000" in ln)
    xs = [i for i, ln in enumerate(lines) if (m := re.search(r"X(\d+)", ln)) and int(m[1]) > 80 and not ln.startswith("(")]
    assert at < xs[0]


def test_a_post_that_says_it_itself_or_leaves_the_spindle_to_the_person_is_left_alone():
    d = copy.deepcopy(REGISTRY.posts["mach3"].definition)
    d["blocks"]["tool_same"] = "S{spindle_speed}"
    assert files([tool(rpm=18000), tool(rpm=9000)], PostProcessor(d))[0].count("S9000") == 1
    d["blocks"].pop("tool_same")
    d["blocks"]["tool_change"] = "M5\nT{tool_number} M6"
    assert "S9000" not in files([tool(rpm=18000), tool(rpm=9000)], PostProcessor(d))[0]


def test_a_speed_written_with_the_tool_change_does_not_change_the_tool_again():
    d = copy.deepcopy(REGISTRY.posts["mach3"].definition)
    d["blocks"]["tool_change"] = "T{tool_number} M6 S{spindle_speed} {spindle_dir_code}\nG4 P3"
    out = files([tool(rpm=18000), tool(rpm=9000)], PostProcessor(d))[0]
    assert spoken(out, {"T1", "M6"}) == ["T1", "M6"] and "S9000 M3" in out
    d["blocks"]["tool_change"] = "T{tool_number} M6\nS{spindle_speed} {spindle_dir_code}\nG4P3"
    out = files([tool(rpm=18000), tool(rpm=9000)], PostProcessor(d))[0].splitlines()
    assert out[out.index("S9000 M3") + 1] == "G4P3"                                 # (the wait for the speed belongs to it)


def test_a_limited_speed_that_stays_the_same_is_not_written_again():
    d = copy.deepcopy(REGISTRY.posts["mach3"].definition)
    d["options"]["max_spindle"] = 8000
    assert files([tool(rpm=18000), tool(rpm=9000)], PostProcessor(d))[0].count("S8000") == 1


@pytest.mark.parametrize("post", ["mach3", "mach4", "linuxcnc", "fanuc", "syntec"])
@pytest.mark.parametrize("second", [1, 2])
def test_the_coolant_stops_for_a_toolpath_without_it(post, second):
    out = files([tool(1, coolant="flood"), tool(second), tool(second, coolant="mist")], post)[0]
    assert spoken(out, {"M8", "M9", "M7"})[-4:-1] == ["M8", "M9", "M7"]
    assert "M9" not in spoken(files([tool(1), tool(2)], "mach3")[0].split("M30")[0].rsplit("G0 Z", 1)[0], {"M9"})


def test_a_sum_with_a_name_that_is_not_there_is_never_written_as_zero():
    d = copy.deepcopy(REGISTRY.posts["mach3"].definition)
    for bad in ("{safe_zz + 5}", "{safe_z / 0}", "{tool_name * 2}"):
        d["blocks"]["footer"] = f"G0 Z{bad}\nM30"
        with pytest.raises(ValueError, match="safe_z|tool_name"):
            files([tool()], PostProcessor(d))
    d["blocks"]["footer"] = "G0 Z{safe_z + 5}\nM30"
    assert "Z15" in files([tool()], PostProcessor(d))[0]


def test_different_tools_with_one_number_in_a_file_are_told():
    p, s, objs = make_project([[shapes.rectangle(10 + 90 * i, 10, 50, 40)] for i in range(3)], size=(600, 300))
    for t, o in zip((tool(1, 4.0), tool(1, 6.0), tool(2, 6.0)), objs):
        add_tp(p, "profile", t, {"cut_depth": 3.0, "through": False}, [o])
    tps = sheet_toolpaths(p, compute_all(p, REGISTRY), s)
    from iyicam.post.export import same_number_tools
    said = same_number_tools(tps, REGISTRY.posts["mach3"])
    assert len(said) == 1 and "T1" in said[0] and "4 mm" in said[0] and "6 mm" in said[0]
    assert not same_number_tools(tps[1:], REGISTRY.posts["mach3"])
    assert not same_number_tools(tps[:1], REGISTRY.posts["mach3"])
    from iyicam.service import ops
    r = ops.op_gcode({"project": p.to_dict(), "post": "mach3"})
    assert any("T1" in w and "6 mm" in w for w in r["warnings"])
    assert not any("T1" in w for w in ops.op_gcode({"project": p.to_dict(), "post": "mach3", "per_toolpath": True})["warnings"])


@pytest.mark.parametrize("second", [1, 2])
@pytest.mark.parametrize("post", ["fanuc", "mach3", "mach4", "linuxcnc", "syntec"])
def test_the_mist_stops_before_the_flood(post, second):
    """M7 and M8 are two valves: M8 does not close the first."""
    for a, b, on in (("mist", "flood", "M8"), ("flood", "mist", "M7")):
        out = files([tool(1, coolant=a), tool(second, coolant=b), tool(second, coolant=b)], post)[0]
        codes = [m for m in re.findall(r"(?<![A-Z])M0?([789])(?!\d)", re.sub(r"\(.*?\)", "", out))]
        at = codes.index(on[1])
        assert codes[at - 1] == "9" and codes.count(on[1]) == 1, (codes, out)
        assert not re.search(r"M9 *M[78]", out)                             # (one M word in a line)
