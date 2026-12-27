"""One file kept by several programs (iyiCAM open twice, the web page beside it): what each of them changed is put together,
instead of the last one that saves taking away what the others had added."""
from __future__ import annotations


def three_way(base: dict, mine: dict, theirs: dict, deep: bool = False) -> dict:
    """``theirs`` (what is in the file now) with what changed from ``base`` (what was read) to ``mine``. What both changed is
    mine; what one changed and the other deleted stays. ``deep``: where both have a dict, it is put together key by key."""
    order = list(mine) if list(theirs) == list(base) else list(theirs)
    have = set(order)
    order += [k for k in (*theirs, *mine) if k not in have]
    none = object()
    out = {}
    for k in order:
        b, m, t = base.get(k, none), mine.get(k, none), theirs.get(k, none)
        if deep and isinstance(m, dict) and isinstance(t, dict):
            v = three_way(b if isinstance(b, dict) else {}, m, t)
        else:
            v = t if m is b or m == b else m
        if v is none and m is none and t is not none and t != b:
            v = t                                          # (deleted here, changed there)
        if v is not none:
            out[k] = v
    return out


def keyed(items: list[dict]) -> dict:
    """A list of dicts by their ``id`` (one that is there twice stays twice)."""
    out: dict = {}
    for d in items:
        n = 0
        while (d.get("id"), n) in out:
            n += 1
        out[(d.get("id"), n)] = d
    return out
