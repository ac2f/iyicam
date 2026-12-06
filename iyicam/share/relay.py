"""The relay: what lets browsers reach the files of a computer that only makes OUTGOING connections.

The agent (``iyicam agent``, :mod:`iyicam.share.agent`) sits in the workshop behind a router.  It asks the server "is there
anything for me?" (a long poll, held open for up to :data:`HOLD_SEC`, which a proxy in between survives), does what a browser
asked - list, stat, read or write a file inside its roots - and sends the answer back.  Nothing reaches into the workshop.

A call of a browser becomes a **job** in a queue; browsers take turns, any number of them can share the one agent.  The
body of a write travels the other way (the agent fetches it with the job's id) so that a file is bytes all the way, not
base64 in JSON.  Nothing of a file stays on the server after the call.

There is one agent per server: a second one with another id is refused while the first is connected (two computers
under one key would answer the same path differently).

**Listings.**  A new agent sends the listings of the folders it watches (:mod:`iyicam.share.index`) ahead of time and
again when they change; :class:`ListingCache` keeps them, and a browser that opens one of those folders is answered at
once, without a round trip to the agent.  The answers to a poll carry the cache's ``index`` (a token that is new when
the server starts, so the agent knows to send everything again) and the folders browsers opened (``hot``), which the
agent then watches closely and lists ahead.  An older agent sends nothing and is asked every time, as before.  Only
names, sizes and times are kept, in memory.
"""
from __future__ import annotations

import json
import re
import secrets
import threading
import time
from collections import OrderedDict, deque

from .rootfs import SEARCH_LIMIT, FsError, Matcher, _fold

HOLD_SEC = 25.0                  # how long a poll waits for a job before it answers "nothing" (a proxy gives up near 100 s)
ONLINE_SEC = 35.0                # an agent not heard of for this long is not connected
JOB_TIMEOUT = 120.0              # how long a browser's call waits for the agent (a big file over a slow line)
MAX_PENDING = 32
AGENT_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
CACHE_ENTRIES = 2_000_000        # files and folders kept in all the listings together
HOT_AGAIN = 30.0                 # a folder is said to be in use again only after this long


def _key(path: str) -> str:
    return _fold(path.strip("/"))


def clean_listing(path: str, listing: object) -> dict | None:
    """A listing as the agent sent it, only what a listing has, or ``None`` when it is not one."""
    if not isinstance(listing, dict) or not isinstance(listing.get("entries"), list):
        return None
    ents = []
    for e in listing["entries"][:20000]:
        if not isinstance(e, dict) or not isinstance(e.get("name"), str) or not isinstance(e.get("path"), str):
            return None
        try:
            ents.append({"name": e["name"][:255], "path": e["path"][:4096], "dir": bool(e.get("dir")),
                         "size": int(e.get("size") or 0), "mtime": float(e.get("mtime") or 0.0)})
        except (TypeError, ValueError):
            return None
    out = {"path": path.strip("/"), "entries": ents}
    if listing.get("truncated"):
        out["truncated"] = True
    return out


class ListingCache:
    """The folder listings the agent sent: ``path -> listing``, the oldest forgotten beyond :data:`CACHE_ENTRIES`."""

    def __init__(self, max_entries: int = CACHE_ENTRIES):
        self.max_entries = max_entries
        self.epoch = secrets.token_hex(6)
        self._lock = threading.Lock()
        self._data: OrderedDict[str, dict] = OrderedDict()
        self._count = 0

    def __len__(self) -> int:
        return len(self._data)

    def get(self, path: str) -> dict | None:
        with self._lock:
            return self._data.get(_key(path))

    def clear(self, new_epoch: bool = False) -> None:
        with self._lock:
            self._data.clear()
            self._count = 0
            if new_epoch:
                self.epoch = secrets.token_hex(6)

    def search(self, path: str, match: Matcher, limit: int = SEARCH_LIMIT) -> dict:
        """What :meth:`RootFS.search <iyicam.share.rootfs.RootFS.search>` finds, looked for in the listings kept here
        (only the folders the agent sent: ``partial`` always)."""
        k = _key(path)
        pre = k + "/" if k else ""
        with self._lock:
            listings = [v for p, v in self._data.items() if p == k or p.startswith(pre)]
        found: list[dict] = []
        for li in sorted(listings, key=lambda li: (li["path"].count("/"), _fold(li["path"]))):
            for e in li["entries"]:
                if match(e["name"], e["dir"]):
                    found.append(dict(e))
                    if len(found) >= limit:
                        break
            if len(found) >= limit:
                break
        found.sort(key=lambda x: (not x["dir"], _fold(x["name"])))
        return {"path": path.strip("/"), "entries": found, "partial": True, "folders": len(listings), "from": "cache"}

    def apply(self, puts: dict, drops: list, reset: bool = False) -> int:
        """What the agent sent; the number of listings taken."""
        n = 0
        with self._lock:
            if reset:
                self._data.clear()
                self._count = 0
            for p in drops if isinstance(drops, list) else []:
                if isinstance(p, str):
                    old = self._data.pop(_key(p), None)
                    if old is not None:
                        self._count -= len(old["entries"])
            for p, listing in (puts.items() if isinstance(puts, dict) else ()):
                if not isinstance(p, str) or len(p) > 4096:
                    continue
                clean = clean_listing(p, listing)
                if clean is None:
                    continue
                k = _key(p)
                old = self._data.pop(k, None)
                if old is not None:
                    self._count -= len(old["entries"])
                self._data[k] = clean
                self._count += len(clean["entries"])
                n += 1
            while self._count > self.max_entries and self._data:
                _k, old = self._data.popitem(last=False)
                self._count -= len(old["entries"])
        return n


class RelayError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class _Job:
    __slots__ = ("id", "op", "params", "body", "done", "status", "out", "taken")

    def __init__(self, op: str, params: dict, body: bytes | None):
        self.id = secrets.token_hex(8)
        self.op, self.params, self.body = op, params, body
        self.done = threading.Event()
        self.status, self.out, self.taken = 0, b"", False


class Relay:
    def __init__(self, hold: float = HOLD_SEC, online_sec: float = ONLINE_SEC, job_timeout: float = JOB_TIMEOUT):
        self.hold, self.online_sec, self.job_timeout = hold, online_sec, job_timeout
        self._cv = threading.Condition()
        self._agent: dict | None = None            # {id, name, roots, last_seen}
        self._pending: deque[_Job] = deque()
        self._inflight: dict[str, _Job] = {}
        self._closed = False
        self.cache = ListingCache()
        self._hot: dict[str, str] = {}               # folders browsers opened, not yet told to the agent
        self._hot_said: dict[str, float] = {}

    # -- what a browser's side asks ---------------------------------------------------------------
    def _online(self) -> bool:
        return self._agent is not None and time.time() - self._agent["last_seen"] < self.online_sec

    def status(self) -> dict | None:
        """``{connected, name, roots}`` or ``None`` when no agent was ever seen / it is gone."""
        with self._cv:
            if not self._online():
                return None
            return {"connected": True, "name": self._agent["name"], "roots": list(self._agent["roots"])}

    def submit(self, op: str, params: dict, body: bytes | None = None) -> tuple[int, bytes]:
        """One call for the agent: ``(status, body)`` as the agent answered; waits for it."""
        with self._cv:
            if not self._online():
                raise FsError("agent_offline", "the agent (iyicam agent on the workshop computer) is not connected")
            if len(self._pending) + len(self._inflight) >= MAX_PENDING:
                raise FsError("too_busy", "too many calls are waiting for the agent")
            job = _Job(op, params, body)
            self._pending.append(job)
            self._cv.notify_all()
        deadline = time.time() + self.job_timeout
        gone = False
        while True:                                  # (an agent that goes away is noticed, not waited for)
            left = deadline - time.time()
            if left <= 0:
                break
            if job.done.wait(min(left, 2.0)):
                return job.status, job.out
            with self._cv:
                if not self._online() and not job.taken:
                    gone = True
                    break
        with self._cv:                               # nobody answered: forget the call
            try:
                self._pending.remove(job)
            except ValueError:
                pass
            self._inflight.pop(job.id, None)
        if job.done.is_set():
            return job.status, job.out
        if gone:
            raise FsError("agent_offline", "the agent (iyicam agent on the workshop computer) is not connected")
        raise FsError("agent_timeout", "the agent did not answer in time")

    # -- what the agent's side does -----------------------------------------------------------------
    def poll(self, agent_id: object, name: object, roots: object, hold: float | None = None) -> dict | None:
        """The agent says it is there (and what its roots are) and takes the next job, waiting up to ``hold`` seconds."""
        if not isinstance(agent_id, str) or not AGENT_ID.match(agent_id):
            raise RelayError(400, "invalid_agent", "the agent id is not valid")
        names = [str(r)[:200] for r in roots][:64] if isinstance(roots, list) else []
        end = time.time() + (self.hold if hold is None else hold)
        with self._cv:
            if self._online() and self._agent["id"] != agent_id:
                raise RelayError(409, "agent_taken", "another agent is connected to this server")
            if self._agent is not None and self._agent["id"] != agent_id:
                self.cache.clear(new_epoch=True)     # (another computer: the listings of the last one are not its)
                self._hot.clear()
            self._agent = {"id": agent_id, "name": str(name or "")[:60], "roots": names, "last_seen": time.time()}
            while True:
                self._agent["last_seen"] = time.time()
                if self._hot:                        # (the agent is told at once which folder is open)
                    return None
                if self._pending:
                    job = self._pending.popleft()
                    job.taken = True
                    self._inflight[job.id] = job
                    return {"id": job.id, "op": job.op, "params": job.params, "body_size": len(job.body) if job.body is not None else 0}
                left = end - time.time()
                if left <= 0 or self._closed:
                    return None
                self._cv.wait(min(left, 5.0))

    def opened(self, path: str) -> None:
        """A browser opened ``path`` from the cache: the agent watches it closely (said again only after a while)."""
        k, now = _key(path), time.time()
        with self._cv:
            if now - self._hot_said.get(k, 0.0) < HOT_AGAIN:
                return
            self._hot_said[k] = now
            if len(self._hot_said) > 4096:
                self._hot_said = {p: t for p, t in self._hot_said.items() if now - t < HOT_AGAIN}
            self._hot[k] = path.strip("/")
            self._cv.notify_all()

    def hints(self) -> list[str]:
        """The folders opened since the last poll (taken: each is said once)."""
        with self._cv:
            out = list(self._hot.values())[:256]
            self._hot.clear()
            return out

    def index(self, agent_id: str, epoch: object, puts: object, drops: object, reset: bool) -> int:
        """Listings from the agent (:class:`ListingCache`); refused when they were made for an earlier cache."""
        with self._cv:
            self._check(agent_id)
            self._agent["last_seen"] = time.time()
        if epoch != self.cache.epoch:
            raise RelayError(409, "stale_index", "the server started again: send everything again")
        return self.cache.apply(puts, drops, reset)

    def body(self, agent_id: str, job_id: str) -> bytes:
        with self._cv:
            self._check(agent_id)
            job = self._inflight.get(job_id)
        if job is None or job.body is None:
            raise RelayError(404, "no_such_job", "there is no such call")
        return job.body

    def reply(self, agent_id: str, job_id: str, status: int, out: bytes) -> bool:
        """The agent's answer; ``False`` when nobody waits for it any more."""
        with self._cv:
            self._check(agent_id)
            self._agent["last_seen"] = time.time()
            job = self._inflight.pop(job_id, None)
        if job is None:
            return False
        job.status, job.out = status, out
        job.done.set()
        return True

    def bye(self, agent_id: str) -> None:
        """The agent is stopping: it is gone now, not 35 seconds from now."""
        with self._cv:
            if self._agent is not None and self._agent["id"] == agent_id:
                self._agent = None
            self._cv.notify_all()

    def _check(self, agent_id: str) -> None:
        if self._agent is None or self._agent["id"] != agent_id:
            raise RelayError(409, "unknown_agent", "this agent is not the connected one; poll first")

    def close(self) -> None:
        with self._cv:
            self._closed = True
            self._cv.notify_all()


class RemoteFS:
    """The same face as :class:`~iyicam.share.rootfs.RootFS`, answered by the agent."""

    def __init__(self, relay: Relay, max_bytes: int):
        self.relay, self.max_bytes = relay, max_bytes

    def _ask(self, op: str, params: dict, body: bytes | None = None) -> bytes:
        status, out = self.relay.submit(op, params, body)
        if status >= 400:
            try:
                d = json.loads(out.decode("utf-8"))
                code = str(d.pop("error", "os_error"))
                msg = str(d.pop("message", "the agent could not do this"))
            except (ValueError, UnicodeDecodeError, AttributeError):
                raise FsError("os_error", f"the agent answered {status}") from None
            raise FsError(code, msg, **{k: v for k, v in d.items() if isinstance(k, str)})
        return out

    def roots(self) -> list[dict]:
        st = self.relay.status()
        return [{"name": n, "path": n} for n in (st["roots"] if st else [])]

    def list(self, path: str = "") -> dict:
        if self.relay.status() is not None:
            got = self.relay.cache.get(path)
            if got is not None:                  # (the copy the agent keeps up to date: no round trip)
                self.relay.opened(path)
                return got
        return json.loads(self._ask("list", {"path": path}))

    def search(self, path: str = "", query: str = "", exts=None, limit: int = SEARCH_LIMIT, seconds: float = 10.0) -> dict:
        """The agent walks its folders; an agent that cannot search (an older one) or is not there is answered from the
        listings it sent."""
        match = Matcher(query, exts)                    # (a search for nothing is refused here, not by the agent)
        params = {"path": path, "query": query, "exts": list(exts or []), "limit": limit, "seconds": seconds}
        try:
            out = json.loads(self._ask("search", params))
            out.setdefault("query", query)
            return out
        except FsError as exc:
            if exc.code not in ("bad_request", "agent_offline", "agent_timeout"):
                raise
            if exc.code != "bad_request" and not len(self.relay.cache):
                raise
        out = self.relay.cache.search(path, match, limit)
        out["query"] = query
        return out

    def stat(self, path: str) -> dict:
        return json.loads(self._ask("stat", {"path": path}))

    def read(self, path: str) -> bytes:
        return self._ask("read", {"path": path})

    def write(self, path: str, data: bytes, overwrite: bool = False) -> dict:
        return json.loads(self._ask("write", {"path": path, "overwrite": bool(overwrite)}, data))
