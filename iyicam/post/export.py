"""Write G-code files for a sheet using a post-processor."""
from __future__ import annotations

import os
from pathlib import Path

from ..cam.moves import Toolpath
from ..core.document import Project, Sheet
from ..core.registry import REGISTRY
from . import naming
from .engine import PostJob, PostProcessor


def post_toolpaths(project: Project, sheet: Sheet, toolpaths: list[Toolpath], post: PostProcessor,
                   file_name: str = "output", program_number: int = 1000) -> list[tuple[str, str]]:
    """``[(file suffix, gcode)]`` for the toolpaths of one sheet."""
    job = PostJob(toolpaths, project, sheet, file_name, program_number)
    REGISTRY.emit("before_post", job, post)
    files = post.generate_files(job)
    REGISTRY.emit("after_post", job, post, files)
    return files


def write_text(path: str | Path, text: str) -> Path:
    """Write a G-code file: ASCII (ı is i, ş is s ... not ?), the post's line endings kept, then read back: a file that
    is not on the disk as it was made (a full or pulled-out stick, a file another program holds) is an error, not a
    file left empty or cut short without a word."""
    path = Path(path)
    data = naming.ascii_text(text).encode("ascii", errors="replace")
    with open(path, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    if path.read_bytes() != data:
        raise OSError(f"{path.name} was not written whole: check the disk or the stick and save again")
    return path


def write_gcode(path: str | Path, project: Project, sheet: Sheet, toolpaths: list[Toolpath],
                post: PostProcessor, program_number: int = 1000) -> list[Path]:
    path = Path(path)
    if not path.suffix:
        path = path.with_suffix("." + post.extension)
    files = post_toolpaths(project, sheet, toolpaths, post, path.stem, program_number)
    path.parent.mkdir(parents=True, exist_ok=True)
    written = []
    for suffix, text in files:
        out = path.with_name(path.stem + suffix + path.suffix)
        written.append(write_text(out, text))
    return written


def tool_groups(post: PostProcessor, toolpaths: list[Toolpath]) -> list[list[Toolpath]]:
    """The toolpaths of each file the post writes: all in one, or (``split_by_tool``) one file per run of one tool."""
    if not post.options.get("split_by_tool"):
        return [list(toolpaths)]
    groups: list[list[Toolpath]] = []
    for tp in toolpaths:
        if groups and groups[-1][-1].tool.number == tp.tool.number:
            groups[-1].append(tp)
        else:
            groups.append([tp])
    return groups


def tool_kind(t) -> tuple:
    """What makes one tool in the machine: two toolpaths with the same are cut with the same tool."""
    return t.type, t.diameter, t.angle if t.is_tapered else 0, t.tip_diameter, t.corner_radius


def same_number_tools(toolpaths: list[Toolpath], post: PostProcessor) -> list[str]:
    """What to say about different tools that have one number in a file: a post changes the tool when the number changes, so
    nothing stops the machine between them."""
    out: list[str] = []
    for g in tool_groups(post, toolpaths):
        by: dict[int, dict] = {}
        for tp in g:
            t = tp.tool
            by.setdefault(t.number, {}).setdefault(tool_kind(t), t)
        for n, kinds in by.items():
            if len(kinds) > 1:
                names = ", ".join(f"{t.label} ({t.diameter:g} mm)" for t in kinds.values())
                said = (f"T{n} is more than one tool in a file: {names}. The machine does not stop to change them. Give each "
                        "tool a number of its own, or save one file per toolpath.")
                if said not in out:
                    out.append(said)
    return out


def named_groups(toolpaths: list[Toolpath], post: PostProcessor, stem_of) -> list[tuple[str, list[Toolpath]]]:
    """``[(file stem, its toolpaths)]``: the files :func:`named_files` writes, without their G-code."""
    groups = tool_groups(post, toolpaths)
    stems = [stem_of(g) for g in groups]
    if len(groups) > 1 and len(set(s.lower() for s in stems)) < len(stems):
        stems = [f"{s}_{i + 1}_T{g[0].tool.number}" for i, (s, g) in enumerate(zip(stems, groups))]
    return list(zip(stems, groups))


def named_files(project: Project, sheet: Sheet, toolpaths: list[Toolpath], post: PostProcessor, stem_of,
                program_number: int = 1000) -> list[tuple[str, str]]:
    """``[(file stem, gcode)]``: every file named by ``stem_of(its toolpaths)`` (with one file per tool each file is named by
    its own toolpaths; when two of them would have the same name the post's ``_1_T1`` ... is put after it)."""
    out = []
    for stem, g in named_groups(toolpaths, post, stem_of):
        job = PostJob(g, project, sheet, stem, program_number)
        REGISTRY.emit("before_post", job, post)
        with post._lock:
            text = post.generate(job)
        REGISTRY.emit("after_post", job, post, [("", text)])
        out.append((stem, text))
    return out


def write_named(folder: str | Path, project: Project, sheet: Sheet, toolpaths: list[Toolpath], post: PostProcessor,
                stem_of, program_number: int = 1000) -> list[Path]:
    """:func:`named_files` written into ``folder``."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    for stem, text in named_files(project, sheet, toolpaths, post, stem_of, program_number):
        written.append(write_text(folder / f"{stem}.{post.extension}", text))
    return written


def by_toolpath(toolpaths: list[Toolpath]) -> list[list[Toolpath]]:
    """The toolpaths of one file each: one list per toolpath of the project (``def_id``), in the order they are cut (a toolpath
    that makes several paths, a profile of several passes, stays in one file)."""
    out: list[list[Toolpath]] = []
    for tp in toolpaths:
        key = getattr(tp, "def_id", None) or id(tp)
        if out and (getattr(out[-1][0], "def_id", None) or id(out[-1][0])) == key:
            out[-1].append(tp)
        else:
            out.append([tp])
    return out


def per_toolpath_stem(stem: str, tps: list[Toolpath], parts=None, sep: str = "_") -> str:
    """The name of the file of one toolpath: ``stem`` with the toolpath's name after it, unless the name of the file is
    already made of the toolpaths (``{toolpath_name}``, ``{segments}``) and so differs from file to file."""
    from .naming import clean, uses
    if parts is not None and uses(parts, "toolpath_name", "segments"):
        return stem
    name = clean(tps[0].name if tps else "") or "toolpath"
    return f"{stem}{sep}{name}"[:150]
