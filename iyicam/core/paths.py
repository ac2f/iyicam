"""Per-user data locations (overridable with the ``IYICAM_HOME`` environment variable)."""
from __future__ import annotations

import os
from pathlib import Path


def user_dir() -> Path:
    base = os.environ.get("IYICAM_HOME")
    p = Path(base) if base else Path.home() / ".iyicam"
    return p


def ensure(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    return p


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
