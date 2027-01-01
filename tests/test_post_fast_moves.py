"""The moves of a file are written by a short way (what is the same for all of them is made ready once): the text is that of the
long way, which a post with a ``block`` of its own still takes."""
import math
import random

import pytest
from conftest import end_mill

from iyicam.cam.moves import ArcMove, Comment, DrillCycle, Feed, Rapid, Toolpath
from iyicam.core.document import Project
from iyicam.core.registry import REGISTRY
from iyicam.post.engine import PostJob

OPTIONS = [{}, {"trailing_zeros": True}, {"leading_zero": False, "integer_point": True}, {"units": "inch"}, {"arcs": "r"}, {"arcs": "none"},
           {"modal_coords": False, "modal_motion": False, "modal_feed": False}, {"line_numbers": True}, {"comments": False}]


def moves(r, n=120):
    out, x, y, z = [Rapid(0, 0, 10)], 0.0, 0.0, 10.0
    for _ in range(n):
        k = r.random()
        if k < .1:
            z = r.choice([10.0, -1.0, -3.5])
            out.append(Rapid(x, y, 10) if z > 0 else Feed(x, y, z, 800))
        elif k < .3:
            a, b, R = r.uniform(0, 6.28), r.uniform(0, 6.28), r.choice([3, 20.25])
            cx, cy = x - R * math.cos(a), y - R * math.sin(a)
            x, y = cx + R * math.cos(b), cy + R * math.sin(b)
            out.append(ArcMove(x, y, z, cx, cy, r.random() < .5, 2000))
        elif k < .35:
            out.append(Comment("a (b)"))
        elif k < .4:
            out.append(DrillCycle(x, y, -5.0, 2.0, r.choice([0.0, 2.0]), 0.0, 300.0))
            z = 2.0
        else:
            x, y = x + r.choice([0, .0004, r.uniform(-9, 9)]), y + r.choice([0, r.uniform(-9, 9)])
            out.append(Feed(x, y, z, r.choice([2500, 3000.25])))
    return out


def text(post, ms, extra, options, blocks=None):
    p = Project()
    q = type(post)(post.definition)
    q.options.update(options)
    q.blocks.update(blocks or {})
    job = PostJob([Toolpath(name="A (1)", tool=end_mill(6.0), moves=ms)], p, p.sheets[0], "f", extra={"date": "d", "time": "t"})
    return extra(q).generate(job)


def the_long_way(post):
    cls = type(post)
    post.__class__ = type("Own", (cls,), {"block": lambda self, name, variables: cls.block(self, name, variables)})
    return post


@pytest.mark.parametrize("post", sorted(REGISTRY.posts))
def test_the_short_way_writes_what_the_long_one_does(post):
    for k, o in enumerate(OPTIONS):
        ms = moves(random.Random(k))
        short = text(REGISTRY.posts[post], ms, lambda q: q, o)
        assert short == text(REGISTRY.posts[post], ms, the_long_way, o) and short.count("\n") > 100, o


def test_blocks_of_every_kind():
    ms = moves(random.Random(3), 60)
    for block in ("{G} {X} {Y} {Z} {F}\n(at {toolpath_name}) \t ;x", "{G} {X} {Y} {Z} {F} S{spindle_speed + 1}", "{G!s} {X:>12} {Y} {Z}", ""):
        post = REGISTRY.posts["mach3"]
        assert text(post, ms, lambda q: q, {}, {"linear": block}) == text(post, ms, the_long_way, {}, {"linear": block}), block
    with pytest.raises(KeyError, match="unknown post variable"):
        text(REGISTRY.posts["mach3"], ms, lambda q: q, {}, {"linear": "{nothing}"})
