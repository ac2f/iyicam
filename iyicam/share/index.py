"""The agent's copy of the folder listings that the server keeps, so that a browser opens a folder at once instead of
waiting for a round trip to the workshop computer.

Only what is shared is looked at (the roots, less what the exclusions leave out, only the kinds of file the app shows),
and not all of it: nothing is crawled.  The index knows

* the roots and the folders up to :data:`START_DEPTH` levels below them (at most :data:`START_BUDGET` folders), looked
  at when the agent starts;
* every folder a browser opened, and the folders inside it (the next click is then instant too).

A folder a browser used in the last :data:`HOT_SEC` seconds is listed again every :data:`HOT_EVERY` seconds (a file that
grows changes its size); any other known folder only has its own modification time looked at, every :data:`COLD_EVERY`
seconds (it changes when an entry is added, removed or renamed), and is listed again only then.  A listing that comes out
the same as before (a temporary file of a program, a file of a kind the app does not show, a change in a folder that is
left out) sends nothing.  What did change goes to the server in batches.

At most :data:`MAX_FOLDERS` folders are known; those not used for the longest time are forgotten (the server is told,
and lists them through the agent again when they are opened).  No file is read: only names, sizes and times travel.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Callable

from .rootfs import FsError, RootFS, folder_signature

START_DEPTH = 3              # "" (the roots) is 0, a root 1: two levels below the roots are looked at at the start
START_BUDGET = 3000          # ... at most this many
CHILDREN_AHEAD = 400         # the folders inside an opened folder that are listed ahead of the click
HOT_SEC = 600.0              # a folder opened this recently is watched closely
HOT_EVERY = 2.0
COLD_EVERY = 20.0
COLD_PER_TICK = 800          # folders whose time is looked at in one tick (a slow network drive stays usable)
MAX_FOLDERS = 20000
BATCH_BYTES = 2 * 1024 * 1024
TICK = 0.5


def digest(listing: dict) -> str:
    return hashlib.sha1(json.dumps(listing, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class _Folder:
    __slots__ = ("sig", "digest", "listing", "used", "checked", "children", "depth")

    def __init__(self, depth: int):
        self.sig = None
        self.digest = ""
        self.listing: dict | None = None
        self.used = 0.0
        self.checked = 0.0
        self.children: list[str] = []
        self.depth = depth


class FolderIndex:
    """``send(puts, drops, reset)`` takes a batch to the server and raises when it could not."""

    def __init__(self, fs: RootFS, send: Callable[[dict, list, bool], None], clock: Callable[[], float] = time.time):
        self.fs, self.send, self.clock = fs, send, clock
        self.known: dict[str, _Folder] = {}
        self._puts: dict[str, dict] = {}
        self._drops: set[str] = set()
        self._reset = True                   # (the first batch tells the server to forget what an earlier run sent)
        self._wanted: list[str] = []
        self._lock = threading.RLock()
        self._wlock = threading.Lock()
        self._send_lock = threading.Lock()
        self._wake = threading.Event()
        self.stop = threading.Event()
        self.enabled = False                 # (the server says it keeps listings: poll answers carry its "index")
        self._cold_at = 0
        self.sent = 0                        # (counts, for the tests and the log)
        self.scans = 0

    # -- what the agent tells it ---------------------------------------------------------------
    def want(self, paths: list[str]) -> None:
        """Folders a browser opened (from the server, or a listing the agent made itself): watched closely, and the
        folders inside them listed ahead."""
        with self._wlock:                    # (not the lock of a scan: the answer to the browser does not wait for it)
            self._wanted.extend(p for p in paths if isinstance(p, str))
        self._wake.set()

    def resync(self) -> None:
        """The server has nothing (it started again): everything known goes again, after a reset."""
        with self._lock:
            self._reset = True
            self._drops.clear()
            for p, f in self.known.items():
                if f.listing is not None:
                    self._puts[p] = f.listing
        self._wake.set()

    def refresh(self, folder: str) -> None:
        """A file was written in ``folder``: listed again and sent before the write is answered."""
        with self._lock:
            self._scan(folder)
        self.flush()

    # -- the work ------------------------------------------------------------------------------
    def _forget(self, path: str) -> None:
        """``path`` and everything known below it."""
        pre = path + "/"
        for p in [p for p in self.known if p == path or p.startswith(pre) or path == ""]:
            del self.known[p]
            self._puts.pop(p, None)
            self._drops.add(p)

    def _real(self, path: str) -> str | None:
        if path == "":
            return None
        return self.fs.resolve(path)[0]

    def _sig(self, path: str):
        if path == "":
            return tuple(folder_signature(r) for _n, r in self.fs.table())
        return folder_signature(self._real(path))

    def _scan(self, path: str, depth: int | None = None) -> _Folder | None:
        """Lists ``path`` again; queues it for the server when it changed.  ``None``: it is gone or not allowed."""
        f = self.known.get(path)
        if f is None:
            f = _Folder(depth if depth is not None else path.count("/") + (0 if path == "" else 1))
        try:
            sig = self._sig(path)
            listing = self.fs.list(path)
        except (FsError, OSError):
            if path in self.known:
                self._forget(path)
            return None
        self.scans += 1
        f.sig, f.checked = sig, self.clock()
        d = digest(listing)
        children = [e["path"] for e in listing.get("entries", []) if e.get("dir")]
        seen_before = f.listing is not None
        old = set(f.children)
        new = [c for c in children if c not in old] if seen_before else []
        gone = old - set(children)
        f.children = children
        self.known[path] = f
        if d != f.digest:
            f.digest, f.listing = d, listing
            self._puts[path] = listing
            self._drops.discard(path)
        for g in gone:
            if g in self.known:
                self._forget(g)
        # a folder made inside a known one is known too (the click into it is then instant)
        for c in new:
            if c not in self.known and len(self.known) < MAX_FOLDERS and (f.used or f.depth < START_DEPTH):
                self._scan(c, f.depth + 1)
        return f

    def start(self) -> None:
        """The roots and a few levels below them, breadth first, at most :data:`START_BUDGET` folders."""
        queue, n = [("", 0)], 0
        while queue and n < START_BUDGET and not self.stop.is_set():
            path, depth = queue.pop(0)
            with self._lock:
                f = self.known.get(path) or self._scan(path, depth)
            n += 1
            if f is not None and depth < START_DEPTH:
                queue.extend((c, depth + 1) for c in f.children)

    def _ahead(self, path: str) -> None:
        now = self.clock()
        f = self.known.get(path) or self._scan(path)
        if f is None:
            return
        f.used = now
        for c in f.children[:CHILDREN_AHEAD]:
            if c not in self.known:
                self._scan(c, f.depth + 1)

    def tick(self) -> None:
        """One round: what was asked for, the folders in use, a share of the others; then the batch for the server."""
        now = self.clock()
        with self._wlock:
            wanted, self._wanted = self._wanted, []
        with self._lock:
            for p in dict.fromkeys(wanted):
                self._ahead(p)
            cold = []
            for p, f in list(self.known.items()):
                if p not in self.known:
                    continue
                if now - f.used < HOT_SEC:
                    if now - f.checked >= HOT_EVERY:
                        self._scan(p)
                elif now - f.checked >= COLD_EVERY:
                    cold.append(p)
            for p in cold[:COLD_PER_TICK]:
                f = self.known.get(p)
                if f is None:
                    continue
                try:
                    sig = self._sig(p)
                except (FsError, OSError):
                    sig = None
                if sig is None or sig != f.sig:
                    self._scan(p)
                else:
                    f.checked = now
            self._trim()
        self.flush()

    def _trim(self) -> None:
        over = len(self.known) - MAX_FOLDERS
        if over <= 0:
            return
        old = sorted((p for p in self.known if p != ""), key=lambda p: (self.known[p].used, -p.count("/")))
        for p in old[:over]:
            if p in self.known:
                del self.known[p]
                self._puts.pop(p, None)
                self._drops.add(p)

    def flush(self) -> None:
        """Sends what changed, in batches; what could not be sent is kept for the next try."""
        if not self.enabled:
            return
        with self._send_lock:
            while True:
                with self._lock:
                    if not self._puts and not self._drops and not self._reset:
                        return
                    puts: dict[str, dict] = {}
                    size = 0
                    for p in list(self._puts):
                        listing = self._puts.pop(p)
                        puts[p] = listing
                        size += 200 + 120 * len(listing.get("entries", ()))
                        if size >= BATCH_BYTES:
                            break
                    drops = sorted(self._drops)
                    self._drops.clear()
                    reset, self._reset = self._reset, False
                try:
                    self.send(puts, drops, reset)
                    self.sent += len(puts) + len(drops)
                except Exception:              # noqa: BLE001  (offline, refused: tried again at the next tick)
                    with self._lock:
                        for p, listing in puts.items():
                            if p in self.known:
                                self._puts.setdefault(p, listing)
                        self._drops.update(d for d in drops if d not in self.known)
                        self._reset = self._reset or reset
                    return

    def run(self) -> None:
        """The thread of the index: the first look, then a tick every :data:`TICK` seconds (sooner when asked)."""
        try:
            self.start()
        except Exception:                      # noqa: BLE001  (a folder that cannot be read is no reason to stop)
            pass
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception:                  # noqa: BLE001
                pass
            self._wake.wait(TICK)
            self._wake.clear()
