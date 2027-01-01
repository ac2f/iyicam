"""Command line interface for batch work (no GUI needed).

    python -m iyicam posts
    python -m iyicam info job.icam
    python -m iyicam gcode job.icam --post mach3 --sheet all -o out/job.tap
    python -m iyicam import drawing.dxf -o job.icam --thickness 18
    python -m iyicam cdr-info drawing.cdr           # what a CorelDRAW file is made of (nothing of the drawing): for a file that does not open
    python -m iyicam export job.icam -o parts.dxf --dxf-version 2000
    python -m iyicam nest job.icam --width 2800 --height 2100 --spacing 8 -o nested.icam
    python -m iyicam nest job.icam --leftover 900x600:2 --stock leftovers.json -o nested.icam
    python -m iyicam nest job.icam --angles 0,22.5,90 --rotate-layer Grain=none -o nested.icam
    python -m iyicam nest job.icam --squeeze-angle 5 --squeeze-margin 3 --apply-squeeze -o nested.icam
    python -m iyicam serve --local --root ~/jobs    # the web app (the CAM runs in the browser); files of this computer (docs/web.md)
    python -m iyicam serve --host 0.0.0.0           # ... for a phone on the same network; files come from an agent
    python -m iyicam agent --server https://iyicam.example.com --key KEY --root ~/jobs   # shares folders of this computer
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .builtins import ensure_registered, load_user_posts
from .cam.job import compute_all, sheet_toolpaths
from .cam.moves import PathStats, format_time
from .core import paths
from .core.document import Project
from .core.registry import REGISTRY
from .formats.cdr import CdrError
from .formats.pdf import PdfError
from .formats.report import ImportReport, run_importer
from .plugins.manager import PluginManager

COMMANDS = ("posts", "info", "gcode", "import", "export", "nest", "plugins", "selftest", "serve", "agent", "service",
            "service-run", "cdr-info")


def _setup(plugins: bool = True) -> None:
    ensure_registered(REGISTRY)
    try:
        load_user_posts(REGISTRY)
    except Exception as exc:
        print(f"warning: user posts: {exc}", file=sys.stderr)
    if plugins:
        for info in PluginManager(REGISTRY, [paths.plugins_dir()]).load_all():
            if info.error:
                print(f"warning: plugin {info.key} failed to load", file=sys.stderr)


def cmd_selftest(a) -> int:
    from .selftest import run
    return run(gui=not a.no_gui)


def cmd_serve(a) -> int:
    """The web app and the meeting point of browsers and the agent (no CAM here: it runs in the browser); see docs/web.md."""
    from .service.keys import KeyStore
    from .share import server
    if a.show_key or a.new_key:
        keys = KeyStore()
        print(keys.rotate() if a.new_key else keys.get())
        return 0
    if a.settings:                                   # (the settings of the window: share.json; what the service runs)
        from .share import config
        c = config.load()["server"]
        return server.serve(c["host"], c["port"], local=c["local"], roots=c["roots"] or None, pyodide_dir=c["pyodide"] or None,
                            trust_proxy=c["trust_proxy"], max_file_mb=c["max_file_mb"], verbose=not a.quiet,
                            exclude=c["exclude"])
    return server.serve(a.host, a.port, local=a.local, roots=a.root or None, pyodide_dir=a.pyodide,
                        trust_proxy=a.trust_proxy, max_file_mb=a.max_file_mb, verbose=not a.quiet, exclude=a.exclude)


def cmd_agent(a) -> int:
    """The agent of this computer: shares folders with the web app through a server; see docs/web.md."""
    from .share import agent
    if a.settings:
        from .share import config
        c = config.load()["agent"]
        return agent.run(a.server or c["server_url"], a.key or os.environ.get("IYICAM_KEY", "") or c["key"],
                         roots=a.root or c["roots"] or None, name=a.name or c["name"], max_file_mb=c["max_file_mb"],
                         quiet=a.quiet, exclude=(a.exclude or []) + c["exclude"], index=c["index"] and not a.no_index)
    if not a.server:
        print("error: --server is needed (or --settings: the settings of the window)", file=sys.stderr)
        return 1
    return agent.run(a.server, a.key or os.environ.get("IYICAM_KEY", ""), roots=a.root or None, name=a.name,
                     max_file_mb=a.max_file_mb, quiet=a.quiet, exclude=a.exclude, index=not a.no_index)


def cmd_service(a) -> int:
    """Installs, removes, starts or stops the service of the agent or of the server (what the window does)."""
    if a.home:
        os.environ["IYICAM_HOME"] = a.home
    out = open(a.log, "w", encoding="utf-8") if a.log else None

    def say(text: str, err: bool = False) -> None:
        print(text, file=sys.stderr if err else sys.stdout)
        if out is not None:
            out.write(text + "\n")
            out.flush()

    from .share import services
    try:
        if a.action == "status":
            say(services.status(a.which))
        elif a.action == "command":
            say(" ".join(services.service_command(a.which, a.home)))
        else:
            getattr(services, a.action)(a.which, a.home) if a.action == "install" else getattr(services, a.action)(a.which)
            say(f"{a.which}: {services.status(a.which)}")
        return 0
    except services.NeedsAdmin as exc:
        say(f"error: {exc}", True)
        return 5
    except services.ServiceError as exc:
        say(f"error: {exc}", True)
        return 1
    finally:
        if out is not None:
            out.close()


def cmd_service_run(a) -> int:
    from .share import svcrun
    return svcrun.run(a.which, a.home)


def cmd_posts(a) -> int:
    for p in sorted(REGISTRY.posts.values(), key=lambda p: p.id):
        print(f"{p.id:16s} {p.name:32s} *.{p.extension:4s} {p.description}")
    return 0


def cmd_plugins(a) -> int:
    pm = PluginManager(REGISTRY, [paths.plugins_dir()])
    for i in pm.discover():
        print(f"{i.key:20s} {'enabled' if i.enabled else 'disabled'} {i.path or i.entry_point}")
    return 0


def cmd_info(a) -> int:
    p = Project.load(a.project)
    res = compute_all(p)
    print(f"{p.name}: {len(p.sheets)} sheet(s), {len(p.layers)} layer(s), {len(p.toolpaths)} toolpath(s)")
    for i, s in enumerate(p.sheets, 1):
        st = PathStats()
        for tp in sheet_toolpaths(p, res, s):
            st = st.merge(tp.stats(p.machine_for(tp)))
        print(f"  sheet {i} '{s.name}' {s.width:g} x {s.height:g}: {len(s.vectors)} vectors, "
              f"machining {format_time(st.time_s)}")
    for (tid, sid), r in res.items():
        t = p.toolpath(tid)
        for w in ([r.error] if r.error else []) + r.warnings:
            print(f"  ! {t.name}: {w.splitlines()[0]}")
    return 0


def cmd_gcode(a) -> int:
    from .post.export import same_number_tools, write_gcode
    p = Project.load(a.project)
    post = REGISTRY.posts.get(a.post)
    if post is None:
        print(f"unknown post '{a.post}', see 'iyicam posts'", file=sys.stderr)
        return 2
    res = compute_all(p)
    if a.sheet != "all" and not (a.sheet.isdigit() and 1 <= int(a.sheet) <= len(p.sheets)):
        print(f"error: --sheet must be 'all' or a number from 1 to {len(p.sheets)}", file=sys.stderr)
        return 2
    sheets = p.sheets if a.sheet == "all" else [p.sheets[int(a.sheet) - 1]]
    out = Path(a.output) if a.output else Path(a.project).with_suffix("." + post.extension)
    # (files that lack a toolpath are not the job: a script must see it)
    missing = 0
    for t in p.toolpaths:
        mine = [r for (tid, sid), r in res.items() if tid == t.id and any(s.id == sid for s in sheets)]
        why = next((r.error for r in mine if r.error), "") or \
            ("" if any(tp.moves for r in mine for tp in r.toolpaths) or not any(p.vectors_for(t, s) for s in sheets) else "it cuts nothing")
        if t.enabled and why:
            missing += 1
            print(f"error: {t.name} is not in the files: {why}", file=sys.stderr)
    written = []
    for i, s in enumerate(sheets, 1):
        tps = sheet_toolpaths(p, res, s)
        if not tps:
            continue
        path = out if len(sheets) == 1 else out.with_name(f"{out.stem}_{i}{out.suffix}")
        written += write_gcode(path, p, s, tps, post)
        for w in same_number_tools(tps, post):
            print(f"warning: {w}", file=sys.stderr)
    for w in written:
        print(w)
    return 0 if written and not missing else 1


def cmd_import(a) -> int:
    p = Project(Path(a.file).stem)
    p.material.thickness = a.thickness
    imp = REGISTRY.importer_for(Path(a.file).suffix)
    if imp is None:
        print(f"no importer for {a.file}", file=sys.stderr)
        return 2
    report = ImportReport()
    try:
        objs = run_importer(imp.func, a.file, p, p.sheets[0], report)
    except (CdrError, PdfError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if report.via:
        print(f"read as {report.via}", file=sys.stderr)
    if report.summary():
        print(report.summary(), file=sys.stderr)
    bb = p.sheets[0].bbox()
    if not bb.empty:
        p.sheets[0].width = max(p.sheets[0].width, bb.xmax + 10)
        p.sheets[0].height = max(p.sheets[0].height, bb.ymax + 10)
    p.save(a.output)
    print(f"{len(objs)} vectors -> {a.output}")
    return 0


def cmd_cdr_info(a) -> int:
    """What a CorelDRAW file is made of, and where the reader stops: for a file that does not open (a version newer than
    this program has seen).  Nothing of the drawing (coordinates, names, text) is in the answer, so it can be sent."""
    import json

    from .formats import cdr_native
    from .formats.cdr import CdrError, sniff
    try:
        kind = sniff(a.file)
    except CdrError as exc:
        print(f"error: {exc}", file=sys.stderr)
        kind = None
    out = cdr_native.diagnose(a.file)
    out["iyicam"] = __import__("iyicam").__version__
    if kind is not None:
        out["sniff"] = kind
    if a.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0 if out["read"].get("ok") else 1
    print(f"container   {out.get('container') or '?'}   size {out.get('size', '?')} bytes")
    for e in out.get("entries", []):
        print(f"  {e['name']:<48} {e['size']:>10}  {e['compression']}")
    if out.get("main"):
        print(f"drawing in  {out['main']}   ({out.get('external_streams', 0)} extra streams)")
    if "form" in out:
        print(f"RIFF form   {out['form']!r}   version {out['version']} ({out['version_name']})"
              + ("   NEWER than X8: read with the rules of X8" if out.get("newer_than_x8") else ""))
    sc = out.get("scan")
    if sc:
        print(f"records     {'followed to the end' if sc['ok'] else 'STOPPED: ' + sc['problem']}   depth {sc['depth']}   "
              f"versions the file says {sc['file_versions']}   chunks in other streams {sc['chunks_in_other_streams']}")
        print("  lists     " + ", ".join(f"{k} x{v}" for k, v in sc["lists"].items()))
        print("  records   " + ", ".join(f"{k} x{v}" for k, v in sc["records"].items()))
    rd = out["read"]
    if rd.get("ok"):
        size = f"{rd['size_mm'][0]} x {rd['size_mm'][1]} mm" if rd.get("size_mm") else "no outlines"
        print(f"read        {rd['shapes']} shapes on {rd['pages']} page(s), {size}"
              + (f", left out {rd['skipped']}" if rd.get("skipped") else "")
              + ("\n            NEWER than X8: never compared with a drawing of this version, check the size in CorelDRAW"
                 if rd.get("newer") else ""))
        return 0
    print(f"read        NO: {rd.get('error')}")
    return 1


def cmd_export(a) -> int:
    from .formats.dxf import DXF_VERSIONS
    p = Project.load(a.project)
    out = Path(a.output) if a.output else Path(a.project).with_suffix("." + a.format)
    exp = REGISTRY.exporters.get(out.suffix.lower().lstrip("."))
    if exp is None:
        print(f"error: no exporter for '{out.suffix}' (known: {', '.join(sorted(REGISTRY.exporters))})",
              file=sys.stderr)
        return 2
    if a.sheet != "all" and not (a.sheet.isdigit() and 1 <= int(a.sheet) <= len(p.sheets)):
        print(f"error: --sheet must be 'all' or a number from 1 to {len(p.sheets)}", file=sys.stderr)
        return 2
    options = {}
    if a.dxf_version:
        if exp.extension != "dxf":
            print("error: --dxf-version is for .dxf files", file=sys.stderr)
            return 2
        v = a.dxf_version.upper()
        v = v if v.startswith("R") else "R" + v
        if v not in dict(DXF_VERSIONS):
            print(f"error: unknown DXF version '{a.dxf_version}' (use {', '.join(k for k, _ in DXF_VERSIONS)})",
                  file=sys.stderr)
            return 2
        options["version"] = v
    sheets = p.sheets if a.sheet == "all" else [p.sheets[int(a.sheet) - 1]]
    for i, s in enumerate(sheets, 1):
        path = out if len(sheets) == 1 else out.with_name(f"{out.stem}_{i}{out.suffix}")
        exp.func(str(path), p, s, None, **options)
        print(f"{len(s.vectors)} vectors -> {path}")
    return 0


def cmd_nest(a) -> int:
    from .core.stock import StockItem, load_stock
    from .nesting.nest import NestSettings
    from .nesting.parts import nest_objects, nestable, not_parts, parse_angles, parse_rule, squeeze_lines
    from .nesting.stock import use_up
    p = Project.load(a.project)
    objs = nestable(p, p.sheets)
    step = a.rotation
    rots = [0.0] if step <= 0 else [k * step for k in range(int(round(360 / step)))]
    if a.combined is not None:  # steps of every size together
        from .nesting.tight import COMBINED, combined_angles
        try:
            rots = combined_angles(parse_angles(a.combined) if a.combined else COMBINED)
        except ValueError:
            print(f"--combined: numbers separated by commas expected, not {a.combined!r}", file=sys.stderr)
            return 2
    elif a.angles:  # any angles at all
        try:
            rots = parse_angles(a.angles)
        except ValueError:
            print(f"--angles: numbers separated by commas expected, not {a.angles!r}", file=sys.stderr)
            return 2
    layer_rules = {}
    for spec in a.rotate_layer or []:  # LAYER=RULE
        name, _, rule = spec.rpartition("=")
        layer = p.layer_by_name(name)
        if layer is None:
            print(f"--rotate-layer: no layer named {name!r}", file=sys.stderr)
            return 2
        try:
            layer_rules[layer.id] = parse_rule(rule)
        except ValueError as e:
            print(f"--rotate-layer: {e}", file=sys.stderr)
            return 2
    if a.direction:
        from .nesting.nest import DIRECTIONS
        a.gravity, a.gravity_only = DIRECTIONS[a.direction]
    st = NestSettings(a.width, a.height, a.margin, a.spacing, rots, a.gravity, iterations=a.iterations,
                      time_limit=a.time_limit, priority=a.priority, max_points=a.max_points, squeeze_angle=a.squeeze_angle,
                      squeeze_margin=a.squeeze_margin,
                      squeeze_step=a.squeeze_step, gravity_only=a.gravity_only, arrange=a.arrange, corner=a.corner,
                      gpu=a.gpu, min_leftover=a.min_leftover, flush=a.combined is not None)
    stock = [] if a.no_project_stock else list(p.stock)
    if a.stock:
        stock += load_stock(a.stock)
    for spec in a.leftover or []:  # WxH or WxH:quantity
        size, _, qty = spec.partition(":")
        w, _, h = size.lower().partition("x")
        stock.append(StockItem(f"Leftover {w}x{h}", float(w), float(h), None, int(qty or 1), True))
    from .core.stock import shaped_plate
    listed = 0
    for flag, kind in ((a.plate, "rect"), (a.plate_circle, "circle")):  # the sizes of this job, in the order they are given
        for spec in flag or []:
            size, _, qty = spec.partition(":")
            try:
                if kind == "rect":
                    w, _, h = size.lower().partition("x")
                    stock.append(shaped_plate("rect", f"{float(w):g} x {float(h):g}", int(qty or 1), width=float(w),
                                              height=float(h)))
                else:
                    stock.append(shaped_plate("circle", "", int(qty or 1), diameter=float(size)))
            except ValueError as e:
                print(f"--plate / --plate-circle: {spec!r}: {e}", file=sys.stderr)
                return 2
            listed += 1
    no_new = a.no_new_sheets or a.no_reserve
    if a.reserve:                                     # what does not fit the plates goes on sheets of this size
        size, _, qty = a.reserve.partition(":")
        w, _, h = size.lower().partition("x")
        try:
            st.sheet_width, st.sheet_height, st.reserve_quantity = float(w), float(h), int(qty or 0)
        except ValueError:
            print(f"--reserve: WxH or WxH:N expected, not {a.reserve!r}", file=sys.stderr)
            return 2
    st.stock_order = a.plate_order or ("listed" if listed else "leftovers")
    on_sheets = [p.sheets[0]] if a.place_on == "current" else list(p.sheets) if a.place_on == "all" else []
    plates = bool(stock) or no_new or bool(on_sheets)
    lines = None
    if a.lines is not None:
        from .nesting import align
        try:
            lines = dict(zip(align.SIDES, (int(n) for n in a.lines.split(",")), strict=True))
        except ValueError:
            print(f"--lines: four numbers (right,top,left,bottom) expected, not {a.lines!r}", file=sys.stderr)
            return 2
    out = nest_objects(p, objs, st, {o.id: a.quantity for o in objs}, [] if on_sheets else [p.sheets[0]],
                       stock=stock if plates else None, use_sheets=on_sheets if plates else None,
                       new_sheets=not no_new, layer_rules=layer_rules, tilt_step=a.tilt_step,
                       choose=(lambda strict, better: True) if a.apply_squeeze else None,
                       group_inner=a.group_inner, fill_holes=a.fill_holes, area=a.area, rest=a.draw_rest or "",
                       fixed_gap=a.fixed_gap, lines=lines)
    if plates and not a.keep_stock:
        p.stock = use_up(p.stock, out.plates)
    p.save(a.output)
    print(f"placed {out.placed}, unplaced {out.unplaced}, plates {out.result.sheets}")
    for note in getattr(out.result, "notes", []) or []:
        print(f"  ({note})")
    for sh, u, made in zip(out.sheets, out.result.utilization, out.plates):
        print(f"  {sh.name}: {sh.width:g} x {sh.height:g}{' (shape)' if sh.outline else ''}"
              f"{' (reserve)' if made is None else ''}, {u * 100:.1f}% used")
        from .nesting.usage import usage_lines
        for line in usage_lines(sh, skip=not_parts(p, sh)):
            print(line)
    for m in out.lines:
        for edge, text in align.rows(p, m.sheet):
            print(f"  {m.sheet.name}, {edge}: {text}")
        for n in align.notes(m):
            print(f"  ! {n}")
    for line in out.plate_lines():
        print(line.replace("m²", "m2"))
    if out.squeezed:
        print("squeezed in:")
        print("\n".join(squeeze_lines(out.parts, out.squeezed)))
    if out.suggestion is not None:
        print(f"suggestion: squeezing parts in would leave {len(out.suggestion.unplaced)} unplaced on "
              f"{out.suggestion.sheets} plate(s); use --apply-squeeze to take it:")
        print("\n".join(squeeze_lines(out.parts, out.suggestion.squeezed)))
    return 0


def _pip(args: list[str]) -> int:
    """``iyicam-cli pip ...``: the packaged program installs what it may use (CuPy) with the pip it carries."""
    try:
        from pip._internal.cli.main import main as pip_main
    except ImportError:
        print("pip is not in this program", file=sys.stderr)
        return 2
    return int(pip_main(args) or 0)


def main(argv: list[str] | None = None) -> int:
    if argv and argv[0] == "pip":
        return _pip(list(argv[1:]))
    ap = argparse.ArgumentParser(prog="iyicam", description="iyiCAM command line tools")
    ap.add_argument("--no-plugins", action="store_true", help="do not load user plugins")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("posts", help="list post-processors")
    sub.add_parser("plugins", help="list plugins")
    s = sub.add_parser("selftest", help="use every part of the program once and report what does not work")
    s.add_argument("--no-gui", action="store_true", help="leave out the window (a machine without Qt)")
    s = sub.add_parser("serve", help="the web app for any browser (the CAM runs in the browser), with a key of its own")
    s.add_argument("--host", default="127.0.0.1",
                   help="address to listen on; 0.0.0.0 = every network of this computer (a phone needs it)")
    s.add_argument("--port", type=int, default=8300)
    s.add_argument("--local", action="store_true",
                   help="the files of THIS computer are shared with the app (the folders of --root); without it files come "
                        "from an agent (iyicam agent) and the app still opens and saves files of the device itself")
    s.add_argument("--root", action="append", metavar="FOLDER",
                   help="with --local: a folder the app may open and save files in (repeat it for more; "
                        "default: IYICAM_ROOTS, else the home folder)")
    s.add_argument("--pyodide", metavar="DIR",
                   help="a Pyodide 0.27.7 'full' folder to serve instead of the jsDelivr CDN (offline use); wheels of ezdxf, "
                        "svgelements and their dependencies put in it are installed from there instead of from PyPI")
    s.add_argument("--show-key", action="store_true", help="print the key and stop")
    s.add_argument("--new-key", action="store_true",
                   help="make a new key and print it; every signed-in browser and agent is signed out at once")
    s.add_argument("--trust-proxy", action="store_true",
                   help="behind a reverse proxy: take the client address and scheme from X-Forwarded-For / -Proto")
    s.add_argument("--max-file-mb", type=int, default=64, help="largest file that is read or written through the server, MB")
    s.add_argument("--exclude", action="append", metavar="NAME|PATH",
                   help="with --local: left out of the shared folders: a folder (full path) or a name, * allowed (repeat it)")
    s.add_argument("--settings", action="store_true",
                   help="take everything from the settings of the window (share.json in the user folder)")
    s.add_argument("--quiet", action="store_true", help="do not log every request")
    s = sub.add_parser("agent", help="share folders of this computer with the web app, through a server (no CAM here)")
    s.add_argument("--server", metavar="URL", help="address of the server (iyicam serve), e.g. https://iyicam.example.com")
    s.add_argument("--key", metavar="KEY", help="the key of the server (iyicam serve --show-key there; or IYICAM_KEY)")
    s.add_argument("--root", action="append", metavar="FOLDER",
                   help="a folder to share (repeat it for more; default: IYICAM_ROOTS, else the home folder)")
    s.add_argument("--name", help="name of this computer as the app shows it (default: the computer name)")
    s.add_argument("--max-file-mb", type=int, default=64, help="largest file that is read or written, MB")
    s.add_argument("--exclude", action="append", metavar="NAME|PATH",
                   help="left out of the shared folders: a folder (full path), a name (node_modules, *.bak) or a "
                        "path below a shared folder (Archive/2019); repeat it for more")
    s.add_argument("--no-index", action="store_true",
                   help="send no folder listings ahead (every folder is listed when it is opened, as older agents do)")
    s.add_argument("--settings", action="store_true",
                   help="take the server, the key and the folders from the settings of the window (share.json)")
    s.add_argument("--quiet", action="store_true", help="log only problems")
    s = sub.add_parser("service", help="install, remove, start or stop the agent or the server as a service of this computer")
    s.add_argument("action", choices=["install", "remove", "start", "stop", "restart", "status", "command"])
    s.add_argument("which", choices=["agent", "server"])
    s.add_argument("--home", help="the user folder whose settings (share.json) the service uses (default: this user's)")
    s.add_argument("--log", help=argparse.SUPPRESS)
    s = sub.add_parser("service-run", help="what the service runs: the agent or the server with the settings, again "
                                           "when they change")
    s.add_argument("which", choices=["agent", "server"])
    s.add_argument("--home", help="the user folder whose settings (share.json) are used")
    s = sub.add_parser("info", help="summarise a project")
    s.add_argument("project")
    s = sub.add_parser("gcode", help="calculate toolpaths and write G-code")
    s.add_argument("project")
    s.add_argument("--post", default="mach3")
    s.add_argument("--sheet", default="1", help="sheet number or 'all'")
    s.add_argument("-o", "--output")
    s = sub.add_parser("import", help="create a project from a DXF / SVG / HPGL / CorelDRAW file")
    s.add_argument("file")
    s.add_argument("-o", "--output", required=True)
    s.add_argument("--thickness", type=float, default=18.0)
    s = sub.add_parser("cdr-info", help="what a CorelDRAW file is made of and where the reader stops (nothing of the "
                                        "drawing is in it); for a file that does not open")
    s.add_argument("file")
    s.add_argument("--json", action="store_true", help="the answer as JSON")
    s = sub.add_parser("export", help="write the vectors of a project as DXF (layers and their colours kept) or SVG")
    s.add_argument("project")
    s.add_argument("-o", "--output", help="the file (its extension decides the format; default: next to the project)")
    s.add_argument("--format", default="dxf", choices=["dxf", "svg"], help="format when -o is not given")
    s.add_argument("--sheet", default="1", help="sheet number or 'all'")
    s.add_argument("--dxf-version", metavar="VERSION",
                   help="AutoCAD release of the DXF: 2018, 2013, 2010 (default), 2007, 2004, 2000 or 12; "
                        "an older one when a program does not take the file or its layers")
    s = sub.add_parser("nest", help="nest every vector of a project")
    s.add_argument("project")
    s.add_argument("-o", "--output", required=True)
    s.add_argument("--width", type=float, default=2800.0)
    s.add_argument("--height", type=float, default=2100.0)
    s.add_argument("--margin", type=float, default=10.0)
    s.add_argument("--spacing", type=float, default=8.0)
    s.add_argument("--rotation", type=float, default=90.0, help="rotation step in degrees (0 = none)")
    s.add_argument("--combined", nargs="?", const="", metavar="STEPS",
                   help="steps of several sizes together, edges laid flush against each other, as tight as it gets "
                        "(default 90,45,15,5,1); instead of --rotation")
    s.add_argument("--area", default="free", choices=["free", "past"],
                   help="with --place-on current / all: every free spot of a sheet with parts on it, or only what lies past them")
    s.add_argument("--min-leftover", type=float, default=0.0,
                   help="free spots and leftover plates narrower than this (mm) are not used")
    s.add_argument("--fixed-gap", type=float, default=0.0,
                   help="gap to the parts that are on the sheets already, when it is more than --spacing")
    s.add_argument("--lines", nargs="?", const="1,2,0,0", metavar="RIGHT,TOP,LEFT,BOTTOM",
                   help="alignment lines on every sheet, so many on each edge (1,2,0,0 when nothing is said); their values are printed")
    s.add_argument("--draw-rest", choices=["past", "all"],
                   help="draw what is left of every sheet on it, on the layer Waste: past the parts, or everything round them")
    s.add_argument("--gravity", default="left", choices=["left", "bottom", "compact", "reach_x", "reach_y", "diag"])
    s.add_argument("--gravity-only", action="store_true",
                   help="free nesting: try only the --gravity direction (not the other directions as well)")
    s.add_argument("--direction", choices=["along_x", "along_y", "auto", "compact", "diag"],
                   help="free nesting, as in the window: along_x fills the width first (the leftover is a strip on top), "
                        "along_y the height first; a direction is kept. Overrides --gravity / --gravity-only")
    s.add_argument("--arrange", default="free", choices=["free", "rows", "columns"],
                   help="free: the parts interlock (default); rows: lined up along X, a row at a time; "
                        "columns: lined up along Y, a column at a time")
    s.add_argument("--corner", default="bl", choices=["bl", "br", "tl", "tr"],
                   help="rows / columns start in this corner of the plate (bottom left, bottom right, top left, top right)")
    s.add_argument("--iterations", type=int, default=8,
                   help="layouts tried (1 = one quick pass); the one using the least material is kept")
    s.add_argument("--time-limit", type=float, default=0.0,
                   help="seconds after which no further layout is tried (0 = no limit)")
    s.add_argument("--priority", choices=["low", "normal", "high"], default="low",
                   help="how the helpers on every processor run: low (the computer stays smooth), normal, high (fastest)")
    s.add_argument("--gpu", action="store_true",
                   help="experimental: the layouts made on an NVIDIA graphics card (CuPy); else the usual way")
    s.add_argument("--group-inner", action="store_true",
                   help="inner pieces stay with their part instead of being nested on their own")
    s.add_argument("--fill-holes", action="store_true", help="place smaller parts in the holes of parts")
    s.add_argument("--quantity", type=int, default=1)
    s.add_argument("--leftover", action="append", metavar="WxH[:N]",
                   help="a rectangular leftover plate to use first (N of them); can be repeated")
    s.add_argument("--plate", action="append", metavar="WxH[:N]",
                   help="a sheet size of this job with its quantity (N sheets, 1 by default); can be repeated, the sizes "
                        "are used in the order given, e.g. --plate 1000x2000:3 --plate 1500x2000:2")
    s.add_argument("--plate-circle", action="append", metavar="D[:N]",
                   help="a round plate of diameter D (N of them); can be repeated")
    s.add_argument("--reserve", metavar="WxH[:N]",
                   help="the reserve plate: what does not fit the plates above goes on sheets of this size (N of them at most, "
                        "no limit by default); it is always used last. Without it the --width x --height sheets are")
    s.add_argument("--no-reserve", action="store_true", help="no reserve plate: what does not fit the plates is reported")
    s.add_argument("--plate-order", choices=["leftovers", "listed", "largest", "best"],
                   help="the order the plates are used in: leftovers first and then small to large; as listed (the "
                        "default when --plate is given); large to small; best (the sizes are combined so that the "
                        "plates used add up to the least area)")
    s.add_argument("--place-on", choices=["new", "current", "all"], default="new",
                   help="current / all: the free area of the first / of every sheet is used first, around what stays on it")
    s.add_argument("--stock", metavar="FILE", help="stock file (JSON) with leftovers of any shape")
    s.add_argument("--no-project-stock", action="store_true", help="ignore the stock saved in the project")
    s.add_argument("--no-new-sheets", action="store_true", help="only use the leftovers and stock plates")
    s.add_argument("--keep-stock", action="store_true", help="do not take the plates used out of the project's stock")
    s.add_argument("--max-points", type=int, default=300,
                   help="points per part outline; more are simplified (much faster, a little looser), 0 = no limit")
    s.add_argument("--angles", metavar="LIST", help="any angles in degrees, e.g. 0,22.5,90 (instead of --rotation)")
    s.add_argument("--rotate-layer", action="append", metavar="LAYER=RULE",
                   help="how far the parts of a layer may turn: none, flip, limit:X, limit-flip:X, step:X, "
                        "default; can be repeated")
    s.add_argument("--tilt-step", type=float, default=5.0, help="step of limited rotation (limit:X), degrees")
    s.add_argument("--squeeze-angle", type=float, default=0.0,
                   help="parts that do not fit may be tilted by up to this many degrees (0 = no)")
    s.add_argument("--squeeze-margin", type=float, default=0.0,
                   help="... and come this many mm closer to the edge than the border gap (0 = no)")
    s.add_argument("--squeeze-step", type=float, default=2.0, help="tilt step of squeezing, degrees")
    s.add_argument("--apply-squeeze", action="store_true",
                   help="take the squeezed layout when it is better (else it is only suggested)")
    a = ap.parse_args(argv)
    if a.cmd not in ("serve", "agent", "service", "service-run"):        # (serve and agent do no CAM)
        # (the self test checks the program as it is installed: the plugins of the user are theirs, not part of it; a
        # plugin that fails there showed an error window in the middle of a build and waited for a click)
        _setup(not a.no_plugins and a.cmd != "selftest")
    try:
        return {"posts": cmd_posts, "plugins": cmd_plugins, "info": cmd_info, "gcode": cmd_gcode,
                "import": cmd_import, "export": cmd_export, "nest": cmd_nest, "selftest": cmd_selftest,
                "serve": cmd_serve, "agent": cmd_agent, "service": cmd_service, "service-run": cmd_service_run,
                "cdr-info": cmd_cdr_info}[a.cmd](a)
    except FileNotFoundError as exc:
        print(f"error: {exc.filename or exc} was not found", file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:   # a bad file or a bad number
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001  (e.g. a damaged DXF: ezdxf's own errors)
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
