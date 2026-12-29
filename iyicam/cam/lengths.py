"""How far the tool goes in calculated toolpaths: the length it cuts and the length of its rapids."""
from __future__ import annotations

from dataclasses import dataclass, field

from .moves import PathStats


@dataclass
class LengthRow:
    sheet: object
    tdef: object
    stats: PathStats


@dataclass
class Lengths:
    rows: list[LengthRow] = field(default_factory=list)
    missing: list = field(default_factory=list)         # toolpaths that were asked for and have no cuts calculated
    off: list = field(default_factory=list)             # left out: they are switched off

    @property
    def total(self) -> PathStats:
        out = PathStats()
        for r in self.rows:
            out = out.merge(r.stats)
        return out


def toolpath_lengths(project, results: dict, tdefs, sheets, switched_off: bool = True) -> Lengths:
    """The lengths of ``tdefs`` on ``sheets``, a row for each toolpath on each sheet it cuts. ``results`` are those of
    ``compute_all``: nothing is calculated here. ``switched_off``: count the toolpaths that are switched off too."""
    out = Lengths()
    for t in tdefs:
        if not switched_off and not t.enabled:
            out.off.append(t)
            continue
        found = False
        for sh in sheets:
            res = results.get((t.id, sh.id))
            tps = [tp for tp in res.toolpaths if tp.moves] if res is not None else []
            if tps:
                st = PathStats()
                for tp in tps:
                    st = st.merge(tp.stats(project.machine_for(tp)))
                out.rows.append(LengthRow(sh, t, st))
                found = True
        if not found:
            out.missing.append(t)
    return out
