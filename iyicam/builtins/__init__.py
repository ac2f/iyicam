"""Built-in features, registered through the same API that plugins use."""
from __future__ import annotations

from ..core import paths
from ..core.params import Param
from ..core.registry import REGISTRY, Registry
from ..plugins.api import PluginAPI


def register(api: PluginAPI) -> None:
    from ..cam.drill import DrillOp
    from ..cam.engrave import EngraveOp
    from ..cam.fluting import FlutingOp
    from ..cam.inlay import InlayOp
    from ..cam.pocket import PocketOp
    from ..cam.profile import ProfileOp
    from ..cam.vcarve import VCarveOp
    from ..formats import artcam, cdr, dxf, hpgl, pdf, svg
    from ..post.loader import BUILTIN_DIR, load_posts
    from .commands import commands

    for op in (ProfileOp, PocketOp, DrillOp, EngraveOp, VCarveOp, InlayOp, FlutingOp):
        api.add_operation(op)
    for cmd in commands():
        api.add_command(cmd)
    for post in load_posts([BUILTIN_DIR]):
        api.add_postprocessor(post)
    api.add_importer(("dxf",), "AutoCAD DXF", dxf.import_dxf)
    api.add_importer(("svg",), "Scalable Vector Graphics", svg.import_svg)
    api.add_importer(("plt", "hpgl", "hpg"), "HPGL plotter file", hpgl.import_hpgl)
    api.add_importer(("cdr",), "CorelDRAW", cdr.import_cdr)
    api.add_importer(("art", "3dp"), "ArtCAM model / project", artcam.import_artcam)
    api.add_importer(("pdf",), "PDF", pdf.import_pdf)
    api.add_importer(("ai",), "Adobe Illustrator", pdf.import_pdf)
    api.add_importer(("eps", "ps"), "Encapsulated PostScript", pdf.import_pdf)
    api.add_exporter("dxf", "AutoCAD DXF", dxf.export_dxf, [
        Param("version", "AutoCAD version", "choice", dxf.DEFAULT_DXF_VERSION, choices=list(dxf.DXF_VERSIONS),
              help="The release other programs are told the file is from. Try an older one (2000, or R12) when "
                   "a program does not take the file or does not show its layers.")])
    api.add_exporter("svg", "Scalable Vector Graphics", svg.export_svg)
    api.add_exporter("plt", "HPGL plotter file", hpgl.export_plt, [
        Param("pens", "Pens", "choice", "layers", choices=[("layers", "A pen for each layer (SP1, SP2 ...)"),
                                                             ("one", "Everything with pen 1")],
              help="Cutters and bending machines that know pens can treat each layer apart"),
        Param("curves", "Arcs and curves", "choice", "lines",
              choices=[("lines", "Short straight pieces (every machine reads them)"), ("arcs", "Arcs as arcs (AA)")]),
        Param("tolerance", "Straight pieces at most this far from the curve", "length", 0.025, min=0.001, max=1.0),
        Param("origin", "Zero point", "choice", "sheet",
              choices=[("sheet", "The corner of the sheet"), ("drawing", "The lower left corner of the drawing")]),
        Param("separator", "Numbers separated by", "choice", "space",
              choices=[("space", "Space (as CorelDRAW writes)"), ("comma", "Comma")])])
    api.add_exporter("pdf", "PDF", pdf.export_pdf)
    api.add_exporter("eps", "Encapsulated PostScript", pdf.export_eps)


USER_POST_ERRORS: dict[str, str] = {}   # the posts of the user that could not be loaded: {path: what is wrong}


def load_user_posts(registry: Registry = REGISTRY) -> list:
    """Posts in ``~/.iyicam/posts`` (they may ``extends`` a built-in post)."""
    from ..post.loader import BUILTIN_DIR, load_posts, read_definition
    known = {p.stem: read_definition(p) for p in BUILTIN_DIR.glob("*.toml")}
    api = PluginAPI("user-posts", registry)
    out = []
    USER_POST_ERRORS.clear()
    for post in load_posts([paths.posts_dir()], known, USER_POST_ERRORS):
        out.append(api.add_postprocessor(post))
    return out


_done: set[int] = set()


def ensure_registered(registry: Registry = REGISTRY) -> Registry:
    """Register built-ins once per registry (safe to call repeatedly)."""
    if id(registry) not in _done:
        register(PluginAPI("builtin", registry))
        _done.add(id(registry))
    return registry
