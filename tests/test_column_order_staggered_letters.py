"""Columns from the bottom left on a plate of parts in staggered rows (letters of a sign nested into each other): the
cut order keeps the support a person sees, also where no edge of a part looks at the part above it, and the audit no
longer calls a part of the row above "beside" one it only shares a sliver of its height with."""
from iyicam.cam import audit
from iyicam.cam import sequence as seq
from iyicam.core import shapes
from iyicam.core.document import Project, Selection, ToolpathDef, VectorObject
from iyicam.core.geom import BBox
from iyicam.core.tooling import Tool
from iyicam.service import ServiceHost


def hook(x, y, w=170.0, h=120.0, t=30.0):
    """A low bar with a tall post on its right end (like the foot of a letter): the bar's top edge looks up at nothing
    within reach, the post is beside what stands above the bar."""
    return shapes.polyline([(x, y), (x + w, y), (x + w, y + h), (x + w - t, y + h), (x + w - t, y + t), (x, y + t)],
                           closed=True)


def staggered(shift=60.0, dy=130.0):
    """Rows of them, every other row shifted to the left: a part of the row above hangs over the bar of the one below."""
    return [hook(100 + i * 185 - (shift if j % 2 else 0), 30 + j * dy) for j in range(5) for i in range(6)]


def computed(contours, size=(1230, 800), strategy="cols_bl"):
    p = Project("t")
    p.sheets[0].width, p.sheets[0].height = size
    for i, c in enumerate(contours):
        p.sheets[0].vectors.append(VectorObject([c], p.layers[0].id, f"p{i}"))
    tp = ToolpathDef("c", "profile", Tool("EM4", "end_mill", 4.0, 1), {"through": True, "side": "outside", "cut_depth": 8},
                     Selection("layers", [], [p.layers[0].id]))
    tp.sequence.update({"strategy": strategy, "grouping": "part"})
    p.toolpaths = [tp]
    c = ServiceHost().handle("compute", {"project": p.to_dict(), "preview": False})
    assert "error" not in c, c
    by = {v.id: v for v in p.sheets[0].vectors}
    order = c["results"][0]["order"]
    cb = {k: by[k.rsplit(":", 1)[0]].contours[int(k.rsplit(":", 1)[1])].bbox() for k in order}
    return audit.outlines(order, cb)


def test_parts_in_staggered_rows_are_cut_with_the_support_kept():
    for shift in (40.0, 90.0):
        order, boxes = computed(staggered(shift))
        assert audit.violations(order, boxes) == []


def test_the_boxes_tell_which_part_stands_on_the_hold_side():
    a = seq.SeqItem("a:0", hook(100, 30))
    b = seq.SeqItem("b:0", hook(40, 160))                # (above it and a little to the left: on its hold side)
    pairs = seq.box_holds([a, b], {"strategy": "cols_bl"})
    assert pairs == [("a:0", "b:0")]
    assert seq.box_holds([a, b], {"strategy": "zigzag_right"}) == []       # (held on the right only)
    assert seq.box_holds([a, b], {"strategy": "smart"}) == []              # (a route has no sweep)


def test_a_sliver_of_shared_height_is_not_beside():
    low = BBox(0, 0, 100, 100)
    high_right = BBox(140, 90, 240, 190)                 # (10 of 100 mm shared: the row above)
    beside = BBox(140, 40, 240, 140)                     # (60 of 100 mm shared: beside it)
    assert [r for *_, r in audit.violations(["r", "l"], {"r": high_right, "l": low})] == []
    assert [r for *_, r in audit.violations(["r", "l"], {"r": beside, "l": low})] == ["column"]
