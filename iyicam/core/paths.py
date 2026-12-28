"""Per-user data locations (overridable with the ``IYICAM_HOME`` environment variable)."""
from __future__ import annotations

import os
import time
from pathlib import Path


def user_dir() -> Path:
    base = os.environ.get("IYICAM_HOME")
    p = Path(base) if base else Path.home() / ".iyicam"
    return p


def ensure(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    return p


def put_in_place(tmp: str | Path, path: str | Path, patience: float = 2.0) -> None:
    """``os.replace``, tried again for a moment when the file is held: on Windows a file that another program reads just then (a
    virus scanner, a backup, the window that shows the state of the service) cannot be replaced, and is free a blink later."""
    end = time.monotonic() + patience
    while True:
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if os.name != "nt" or time.monotonic() > end or os.path.isdir(path) or not os.path.exists(tmp) \
                    or (os.path.exists(path) and not os.access(path, os.W_OK)):        # (write protected: it will not get better)
                raise
            time.sleep(0.01)


def write_whole(path: str | Path, text: str) -> Path:
    """Write a text file in one piece: beside it first and onto the disk, then in its place. A full disk, a stick pulled out
    or the power going leaves the file that was there as it was."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        put_in_place(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return path


def keep_damaged(path: str | Path) -> Path | None:
    """A file that cannot be read is put aside (``tools.damaged-1.json``) before the program writes a new one in its place:
    what is in it can still be saved by hand."""
    import shutil
    path = Path(path)
    try:
        for n in range(1, 100):
            to = path.with_name(f"{path.stem}.damaged-{n}{path.suffix}")
            if not to.exists():
                shutil.copy2(path, to)
                return to
            if to.read_bytes() == path.read_bytes():          # (kept already: the file is read more than once)
                return to
    except OSError:
        pass
    return None


def plugins_dir() -> Path:
    return user_dir() / "plugins"


def posts_dir() -> Path:
    return user_dir() / "posts"


def tools_file() -> Path:
    return user_dir() / "tools.json"


def settings_file() -> Path:
    return user_dir() / "settings.json"


def gpu_libs_dir() -> Path:
    """Where the packaged program installs CuPy (it has no Python of its own to install it into): one folder per
    Python version, since the libraries are made for one."""
    import sys
    return user_dir() / "gpu" / f"py{sys.version_info[0]}{sys.version_info[1]}"


def use_gpu_libs() -> None:
    """The packaged program finds the CuPy it installed (from the source the Python's own CuPy is used)."""
    import sys
    d = gpu_libs_dir()
    if getattr(sys, "frozen", False) and d.is_dir() and str(d) not in sys.path:
        sys.path.append(str(d))
        # the CUDA libraries look for their headers in the site-packages folders: this folder is the program's one
        import site
        own = getattr(site, "getsitepackages", None)

        def getsitepackages(prefixes=None):
            out = list(own(prefixes) if own else [])
            return out if str(d) in out else out + [str(d)]
        site.getsitepackages = getsitepackages
        import warnings                  # (CuPy finds its libraries in that folder without a CUDA_PATH)
        warnings.filterwarnings("ignore", message="CUDA path could not be detected")
