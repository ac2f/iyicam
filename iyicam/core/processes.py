"""Whether helper processes can be started here.  In a browser (the web app's engine runs in Pyodide) there are no
processes: ``multiprocessing`` imports, but its pools need ``_multiprocessing``, which is not there.  Everything that
does work side by side asks this first and otherwise does it the usual way, one thing after the other."""
from __future__ import annotations

import sys


def available() -> bool:
    if sys.platform == "emscripten":
        return False
    try:
        import _multiprocessing  # noqa: F401
    except ImportError:
        return False
    return True
