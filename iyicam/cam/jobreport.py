"""The job report: the toolpaths of every sheet with their tools, depths, cut lengths and times, as one HTML page.

The desktop program writes it in its units and its language (``gui.main_window.job_report_html``), the web app as it is."""
from __future__ import annotations

import html
from collections.abc import Callable, Iterable

from ..core.document import Project
from ..nesting import align
from ..post.naming import toolpath_name
from .job import sheets_for
from .moves import PathStats, format_time


def job_report_html(project: Project, results: dict, inch: bool = False, fmt: Callable[[float], str] | None = None,
                    tr: Callable[[str], str] = str, old: Iterable[str] = ()) -> str:
    """The report of ``project`` (``results``: what :func:`iyicam.service.ops.calculate` gave); lengths in mm or inches, or as
    ``fmt`` writes them. ``tr`` puts the words in another language; ``old``: the ids of the toolpaths that changed since they were
    calculated (the page says so: its times and lengths are of what was calculated)."""
    if fmt is None:
        k = 25.4 if inch else 1.0
        unit = " in" if inch else " mm"
        dec = 4 if inch else 2

        def fmt(v: float) -> str:
            return f"{round(v / k, dec):g}{unit}"
    old = set(old)

    def e(text: str) -> str:
        return html.escape(tr(text))

    plain = html.escape
    m = project.material
    zero = "Top of the material" if m.z_zero == "top" else "The table (the board under the material)"
    out = [f"<html><head><meta charset='utf-8'><title>{plain(project.name)}</title>"
           "<style>body{font-family:sans-serif;margin:24px}table{border-collapse:collapse}"
           "td,th{border:1px solid #bbb;padding:4px 8px;text-align:left}th{background:#eee}</style></head><body>",
           f"<h1>{plain(project.name)}</h1>",
           *([f"<p>{plain(str(project.path))}</p>"] if project.path is not None else []),
           f"<p>{e('Z zero')}: {e(zero)}, {e('XY origin')}: {e(m.xy_origin.replace('_', ' ').title())}, "
           f"{e('Safe Z')}: {fmt(m.safe_z)}</p>"]
    for s in project.sheets:
        rows, total, n = [], PathStats(), 0
        for tdef in project.toolpaths:
            if not tdef.enabled or all(x.id != s.id for x in sheets_for(project, tdef)):
                continue
            r = results.get((tdef.id, s.id))
            sel = tdef.selection
            if (r is None or r.error) and not (sel.mode == "layers" and any(v.layer_id in sel.layer_ids for v in s.vectors)
                                               or sel.mode != "layers" and s.pick(sel.vector_ids)):
                continue                                    # (nothing of it lies on this sheet)
            if r is None or r.error:                        # (left out without a word it would be missing at the machine)
                why = r.error if r is not None else "Not calculated"
                rows.append(f"<tr><td></td><td>{plain(toolpath_name(project, tdef, s))}</td><td colspan=6>⚠ {e(why)}</td></tr>")
                continue
            for tp in r.toolpaths:
                st = tp.stats(project.machine_for(tp))
                total, n = total.merge(st), n + 1
                t = tp.tool
                note = f"<br>⚠ {e('Changed since it was calculated')}" if tdef.id in old else ""
                rows.append(f"<tr><td>{n}</td><td>{plain(tp.name)}{note}</td><td>T{t.number} {plain(t.describe())}</td>"
                            f"<td>{t.spindle_speed}</td><td>{t.feed_rate:g} / {t.plunge_rate:g}</td>"
                            f"<td>{fmt(-st.zmin)}</td><td>{fmt(st.feed_length)}</td><td>{format_time(st.time_s)}</td></tr>")
        out.append(f"<h2>{plain(s.name)} — {fmt(s.width)} x {fmt(s.height)} x {fmt(project.sheet_thickness(s))}</h2>")
        marks = align.rows(project, s, fmt, tr)
        if marks:
            out.append(f"<h3>{e('Alignment lines')}</h3><table>" + "".join(f"<tr><th>{plain(a)}</th><td>{plain(b)}</td></tr>"
                                                                           for a, b in marks) + "</table><p></p>")
        if not rows:
            out.append(f"<p>{e('No toolpaths.')}</p>")
            continue
        heads = ("Toolpath", "Tool", "Spindle", "Feed / plunge", "Depth", "Cut length", "Time")
        out.append("<table><tr><th>#</th>" + "".join(f"<th>{e(x)}</th>" for x in heads) + "</tr>")
        out += rows
        if n:
            out.append(f"<tr><th colspan=6>{e('Total')}</th><th>{fmt(total.feed_length)}</th><th>{format_time(total.time_s)}</th></tr>")
        out.append("</table>")
    out.append("</body></html>")
    return "\n".join(out)
