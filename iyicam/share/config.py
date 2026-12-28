"""The settings of the server (``iyicam serve``) and of the agent (``iyicam agent``), kept together in the user folder
(``~/.iyicam/share.json``).  The window's *Server and agent* settings write them; ``serve --settings`` and
``agent --settings`` (what the services run) read them.

The key of the agent is in this file too: it is the user's own folder (its mode is 0600 where that means something), and
on a command line the key would show in the list of processes.  The server's own key stays in ``server.key``.

``agent.json`` beside it is NOT this file: another program (CNC Assistant) keeps its own agent settings there.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

from ..core import paths

# left out of the shared folders unless the user takes them off the list: system folders, the recycle bin, the folders
# of programs and of version control, caches - nothing of them is a drawing, and they change all the time
DEFAULT_EXCLUDE = ["$RECYCLE.BIN", "System Volume Information", "AppData", "Application Data", "node_modules",
                   "__pycache__", "venv", "site-packages", "Temp", "Windows", "Program Files", "Program Files (x86)",
                   "ProgramData", "~$*"]

DEFAULTS: dict = {
    "agent": {"server_url": "", "key": "", "name": "", "roots": [], "exclude": list(DEFAULT_EXCLUDE), "max_file_mb": 64,
              "index": True},
    "server": {"host": "127.0.0.1", "port": 8300, "local": False, "roots": [], "exclude": list(DEFAULT_EXCLUDE),
               "trust_proxy": False, "max_file_mb": 64, "pyodide": ""},
}


def path() -> Path:
    return paths.user_dir() / "share.json"


def _str_list(v) -> list[str]:
    return [str(x) for x in v if str(x).strip()] if isinstance(v, list) else []


def clean(data: dict | None) -> dict:
    """``data`` on top of the defaults, every value of the kind it should be (a damaged file gives the defaults)."""
    out = copy.deepcopy(DEFAULTS)
    if not isinstance(data, dict):
        return out
    for part, d in out.items():
        given = data.get(part)
        if not isinstance(given, dict):
            continue
        for k, default in d.items():
            if k not in given:
                continue
            v = given[k]
            if isinstance(default, bool):
                d[k] = bool(v)
            elif isinstance(default, int):
                try:
                    d[k] = int(v)
                except (TypeError, ValueError):
                    pass
            elif isinstance(default, list):
                d[k] = _str_list(v)
            else:
                d[k] = str(v or "")
    out["agent"]["max_file_mb"] = max(1, min(1024, out["agent"]["max_file_mb"]))
    out["server"]["max_file_mb"] = max(1, min(1024, out["server"]["max_file_mb"]))
    out["server"]["port"] = max(1, min(65535, out["server"]["port"]))
    return out


def load(file: str | Path | None = None) -> dict:
    f = Path(file) if file else path()
    try:
        return clean(json.loads(f.read_text(encoding="utf-8-sig")))
    except (OSError, ValueError):
        return clean(None)


def save(data: dict, file: str | Path | None = None) -> Path:
    """Written whole or not at all, readable by the user only."""
    f = Path(file) if file else path()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(clean(data), fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    paths.put_in_place(tmp, f)
    return f
