"""The folders that are shared and left out, the listings the agent sends ahead, and the settings and services of the
agent and the server."""
import gzip
import json
import os
import sys
import threading
import time

import pytest

from iyicam.share import config, index as index_mod, services
from iyicam.share.agent import Agent
from iyicam.share.index import FolderIndex
from iyicam.share.relay import ListingCache, Relay, clean_listing
from iyicam.share.rootfs import Exclude, FsError, RootFS

from test_share_server import KEY, Browser, start, wait_for


@pytest.fixture
def tree(tmp_path):
    d = tmp_path / "jobs"
    for p in ("a/deep/deeper", "b", "node_modules/pkg", "Archive/2019", "Archive/2020", "Old stuff"):
        (d / p).mkdir(parents=True)
    (d / "top.dxf").write_text("0\nEOF\n")
    (d / "a" / "part.icam").write_text("{}")
    (d / "node_modules" / "pkg" / "x.dxf").write_text("0\nEOF\n")
    (d / "Archive" / "2019" / "old.dxf").write_text("0\nEOF\n")
    (d / "Archive" / "2020" / "new.dxf").write_text("0\nEOF\n")
    (d / "copy.bak.dxf").write_text("0\nEOF\n")
    return d


# ---------------------------------------------------------------------------------------------
# what is left out
# ---------------------------------------------------------------------------------------------

def test_names_paths_and_tails_are_left_out_of_everything(tree):
    fs = RootFS([str(tree)], exclude=["node_modules", "archive/2019", str(tree / "Old stuff"), "*.BAK.dxf"])
    names = [e["name"] for e in fs.list("jobs")["entries"]]
    assert names == ["a", "Archive", "b", "top.dxf"]                      # (case and Turkish letters do not matter)
    assert [e["name"] for e in fs.list("jobs/Archive")["entries"]] == ["2020"]
    for path in ("jobs/node_modules", "jobs/node_modules/pkg/x.dxf", "jobs/Archive/2019/old.dxf", "jobs/Old stuff",
                 "jobs/copy.bak.dxf", "jobs/NODE_MODULES/pkg"):
        with pytest.raises(FsError) as e:
            fs.read(path) if path.endswith(".dxf") else fs.list(path)
        assert e.value.code == "path_not_allowed", path
    with pytest.raises(FsError):
        fs.write("jobs/node_modules/new.dxf", b"x")
    assert fs.read("jobs/Archive/2020/new.dxf")


def test_an_exclusion_by_name_matches_whole_names_with_wildcards():
    ex = Exclude(["Temp", "~$*", "İşler eski"])
    assert ex.name("temp") and ex.name("TEMP") and ex.name("~$drawing.dxf") and ex.name("isler ESKI")
    assert not ex.name("Temporary") and not ex.name("my temp")
    assert not Exclude([]) and Exclude(["x"])


# ---------------------------------------------------------------------------------------------
# the index of the agent
# ---------------------------------------------------------------------------------------------

class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make_index(tree, exclude=None):
    sent = []
    clock = Clock()
    ix = FolderIndex(RootFS([str(tree)], exclude=exclude), lambda puts, drops, reset: sent.append((dict(puts), list(drops), reset)),
                     clock=clock)
    ix.enabled = True
    return ix, sent, clock


def puts_of(sent):
    return [p for puts, _d, _r in sent for p in puts]


def test_the_start_lists_the_roots_and_two_levels_and_sends_them_once(tree):
    ix, sent, clock = make_index(tree, ["node_modules"])
    ix.start()
    ix.flush()
    assert sent[0][2] is True                                                # (the first batch resets the server's copy)
    got = set(puts_of(sent))
    assert {"", "jobs", "jobs/a", "jobs/b", "jobs/Archive"} <= got
    assert "jobs/a/deep/deeper" not in got and not any("node_modules" in p for p in got)
    sent.clear()
    clock.t += 60
    ix.tick()
    assert sent == []                                                        # nothing changed: nothing goes


def test_only_changes_that_show_are_sent(tree):
    ix, sent, clock = make_index(tree, ["node_modules", "Temp"])
    ix.start()
    ix.flush()
    ix.want(["jobs/a"])                                                      # (a browser has it open: watched closely)
    ix.tick()
    sent.clear()
    clock.t += 5
    (tree / "a" / "~$lock.tmp").write_text("x")                              # a kind of file the app does not show
    (tree / "node_modules" / "pkg" / "y.dxf").write_text("x")                 # inside what is left out
    (tree / "Temp").mkdir()                                                  # a folder that is left out
    ix.tick()
    # (nothing of that is sent; Windows may report the time of a folder made a moment ago late, which resends its
    # parent once with the same names: allowed)
    for puts, _d, _r in sent:
        for p, listing in puts.items():
            assert p == "jobs/a" and [e["name"] for e in listing["entries"]] == ["deep", "part.icam"]
    sent.clear()
    (tree / "a" / "new.dxf").write_text("0\nEOF\n")
    clock.t += 5
    ix.tick()
    assert puts_of(sent) == ["jobs/a"]
    assert "new.dxf" in [e["name"] for e in sent[-1][0]["jobs/a"]["entries"]]


def test_a_new_folder_is_known_and_a_removed_one_is_dropped(tree):
    ix, sent, clock = make_index(tree)
    ix.start()
    ix.flush()
    sent.clear()
    (tree / "fresh").mkdir()                                                 # (in a folder of the first look)
    time.sleep(0.02)
    os.utime(tree, None)
    clock.t += index_mod.COLD_EVERY + 1
    ix.tick()
    assert {"jobs", "jobs/fresh"} <= set(puts_of(sent))
    sent.clear()
    import shutil
    shutil.rmtree(tree / "Archive")
    clock.t += index_mod.COLD_EVERY + 1
    ix.tick()
    drops = [d for _p, ds, _r in sent for d in ds]
    assert "jobs/Archive" in drops
    assert not any(k.startswith("jobs/Archive") for k in ix.known)


def test_an_opened_folder_lists_the_folders_inside_it_ahead(tree):
    ix, sent, clock = make_index(tree)
    ix.start()
    ix.flush()
    assert "jobs/a/deep/deeper" not in ix.known
    ix.want(["jobs/a/deep"])
    ix.tick()
    assert "jobs/a/deep/deeper" in ix.known and "jobs/a/deep/deeper" in puts_of(sent)


def test_what_could_not_be_sent_is_sent_later(tree):
    fail = {"on": True}
    sent = []

    def send(puts, drops, reset):
        if fail["on"]:
            raise OSError("offline")
        sent.append((puts, drops, reset))

    ix = FolderIndex(RootFS([str(tree)]), send)
    ix.enabled = True
    ix.start()
    ix.flush()
    assert sent == []
    fail["on"] = False
    ix.flush()
    assert sent and sent[0][2] is True and "jobs" in puts_of(sent)


def test_forgotten_folders_beyond_the_limit_are_dropped(tree, monkeypatch):
    monkeypatch.setattr(index_mod, "MAX_FOLDERS", 4)
    ix, sent, clock = make_index(tree)
    ix.start()
    ix._trim()
    assert len(ix.known) <= 4 and "" in ix.known


# ---------------------------------------------------------------------------------------------
# the server's copy
# ---------------------------------------------------------------------------------------------

def test_the_cache_takes_only_listings_and_forgets_the_oldest():
    c = ListingCache(max_entries=3)
    ent = {"name": "x.dxf", "path": "j/x.dxf", "dir": False, "size": 3, "mtime": 1.0, "secret": "no"}
    assert c.apply({"j": {"entries": [ent, ent]}, "k": {"entries": "bad"}, "l": {"entries": [{"name": 1}]}}, []) == 1
    assert c.get("J/") == {"path": "j", "entries": [{k: v for k, v in ent.items() if k != "secret"}] * 2}
    c.apply({"m": {"entries": [ent, ent]}}, [])
    assert c.get("j") is None and c.get("m") is not None                     # (4 entries > 3: the oldest went)
    c.apply({}, ["m"])
    assert c.get("m") is None
    c.apply({"n": {"entries": []}}, [], reset=False)
    c.apply({"o": {"entries": []}}, [], reset=True)
    assert c.get("n") is None and c.get("o") is not None
    assert clean_listing("x", {"entries": [{"name": "a", "path": "x/a", "size": "big"}]}) is None


@pytest.fixture
def indexed(tmp_path, tree):
    srv = start(tmp_path, relay=Relay(hold=0.3, online_sec=2.0, job_timeout=8.0), max_file_mb=1)
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    agent = Agent(url, KEY, [str(tree)], name="workshop", max_bytes=1024 * 1024, quiet=True, hold_timeout=10,
                  exclude=["node_modules"])
    t = threading.Thread(target=agent.run, daemon=True)
    t.start()
    yield srv, agent, tree
    agent.stop.set()
    t.join(5)
    srv.shutdown()
    srv.server_close()


def test_folders_open_from_the_servers_copy_and_follow_changes(indexed, monkeypatch):
    srv, agent, tree = indexed
    b = Browser(srv.server_address[1])
    assert b.login()[0] == 200
    assert wait_for(lambda: srv.relay.cache.get("jobs/a") is not None, 10)
    asked = []
    real = srv.relay.submit
    monkeypatch.setattr(srv.relay, "submit", lambda op, params, body=None: (asked.append((op, params)), real(op, params, body))[1])
    for path in ("", "jobs", "jobs/a", "jobs/Archive"):
        st, out = b.json("GET", f"/api/files/list?path={path}")
        assert st == 200, out
    assert asked == []                                                       # no round trip to the agent
    names = [e["name"] for e in b.json("GET", "/api/files/list?path=jobs")[1]["entries"]]
    assert "node_modules" not in names and names[:2] == ["a", "Archive"]
    # the folder is open in a browser: a file made in it shows within seconds, without asking the agent
    (tree / "a" / "made.dxf").write_text("0\nEOF\n")
    assert wait_for(lambda: "made.dxf" in [e["name"] for e in b.json("GET", "/api/files/list?path=jobs/a")[1]["entries"]], 8)
    assert asked == []
    # a folder deeper than the first look is asked for once, and its insides are then known
    st, out = b.json("GET", "/api/files/list?path=jobs/a/deep")
    assert st == 200 and [e["name"] for e in out["entries"]] == ["deeper"]
    assert wait_for(lambda: srv.relay.cache.get("jobs/a/deep/deeper") is not None, 8)
    # what is written is in the copy before the write is answered
    st, out = b.json("PUT", "/api/files/write?path=jobs/b/saved.nc", b"G0 X0")
    assert st == 200
    assert "saved.nc" in [e["name"] for e in srv.relay.cache.get("jobs/b")["entries"]]
    # what is left out is not in the copy either, and cannot be asked for
    assert all("node_modules" not in k for k in srv.relay.cache._data)
    assert b.json("GET", "/api/files/list?path=jobs/node_modules")[1]["error"] == "path_not_allowed"


def test_a_server_that_started_again_gets_everything_again(indexed):
    srv, agent, tree = indexed
    assert wait_for(lambda: srv.relay.cache.get("jobs/a") is not None, 10)
    srv.relay.cache.clear(new_epoch=True)
    assert wait_for(lambda: srv.relay.cache.get("jobs/a") is not None, 10)


def test_listings_of_an_old_epoch_are_refused_and_bad_bodies_too(indexed):
    srv, agent, tree = indexed
    assert wait_for(lambda: srv.relay.status() is not None)
    b = Browser(srv.server_address[1])
    h = {"Authorization": "Bearer " + KEY, "X-Agent-Id": agent.id, "Content-Type": "application/json"}
    st, _h, out = b.req("POST", "/agent/index", json.dumps({"epoch": "old", "put": {}, "drop": []}), h)
    assert st == 409 and json.loads(out)["error"] == "stale_index"
    st, _h, out = b.req("POST", "/agent/index", gzip.compress(b"not json"), {**h, "Content-Encoding": "gzip"})
    assert st == 400
    st, _h, out = b.req("POST", "/agent/index", json.dumps({"epoch": srv.relay.cache.epoch}),
                        {**h, "Authorization": "Bearer WRONG-WRONG-WRONG-WRONG"})
    assert st == 401


def test_an_agent_works_with_a_server_that_keeps_no_listings(tmp_path, tree):
    """An older server: no "index" in the answers to a poll. The agent sends nothing and is asked as before."""
    srv = start(tmp_path, relay=Relay(hold=0.3, online_sec=2.0, job_timeout=8.0), max_file_mb=1)
    orig = srv.relay.cache

    class Old:
        epoch = None

        def get(self, path):
            return None

    srv.relay.cache = Old()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    agent = Agent(url, KEY, [str(tree)], quiet=True, hold_timeout=10)
    t = threading.Thread(target=agent.run, daemon=True)
    t.start()
    try:
        b = Browser(srv.server_address[1])
        b.login()
        assert wait_for(lambda: srv.relay.status() is not None)
        assert b.json("GET", "/api/files/list?path=jobs")[0] == 200
        time.sleep(1.0)
        assert agent.index.enabled is False and agent.index.sent == 0
    finally:
        srv.relay.cache = orig
        agent.stop.set()
        t.join(5)
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------------------------
# settings and services
# ---------------------------------------------------------------------------------------------

def test_settings_are_kept_whole_and_a_damaged_file_gives_the_defaults(tmp_path):
    f = tmp_path / "share.json"
    d = config.load(f)
    assert d == config.clean(None) and "node_modules" in d["agent"]["exclude"]
    d["agent"].update(server_url="https://x.example", key="K", roots=["D:/Jobs"], max_file_mb="12")
    d["server"]["port"] = 99999
    config.save(d, f)
    back = config.load(f)
    assert back["agent"]["max_file_mb"] == 12 and back["agent"]["roots"] == ["D:/Jobs"] and back["server"]["port"] == 65535
    f.write_text("{broken")
    assert config.load(f) == config.clean(None)


def test_the_service_runs_this_program_with_the_users_settings(tmp_path):
    cmd = services.service_command("agent", tmp_path)
    assert cmd[-4:] == ["service-run", "agent", "--home", str(tmp_path)]
    if sys.platform == "win32":
        assert cmd[1].endswith("service_boot.py") and "--path" in cmd
    assert "Restart=always" in services.unit_text("server", str(tmp_path), "someone")
    with pytest.raises(services.ServiceError):
        services.status("other")


@pytest.mark.skipif(sys.platform != "win32", reason="the Service Control Manager")
def test_the_state_of_a_service_that_is_not_there():
    assert services.status("agent") in ("not installed", "running", "stopped", "starting", "stopping")


def test_the_runner_follows_the_settings(tmp_path, monkeypatch, tree):
    """``service-run``: a change of the settings starts the agent again with the new ones; nothing set up waits."""
    from iyicam.share import svcrun
    monkeypatch.setenv("IYICAM_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(svcrun, "RELOAD_EVERY", 0.1)
    srv = start(tmp_path, relay=Relay(hold=0.3, online_sec=2.0, job_timeout=8.0), max_file_mb=1)
    stop = threading.Event()
    t = threading.Thread(target=svcrun.serve_settings, args=("agent", stop), daemon=True)
    t.start()
    try:
        time.sleep(0.5)
        assert srv.relay.status() is None                                     # (not set up: it waits for settings)
        d = config.load()
        d["agent"].update(server_url=f"http://127.0.0.1:{srv.server_address[1]}", key=KEY, roots=[str(tree)], name="one")
        config.save(d)
        assert wait_for(lambda: (srv.relay.status() or {}).get("name") == "one", 10)
        time.sleep(0.05)
        d["agent"]["name"] = "two"
        config.save(d)
        os.utime(config.path(), (time.time() + 5, time.time() + 5))
        assert wait_for(lambda: (srv.relay.status() or {}).get("name") == "two", 40)
    finally:
        stop.set()
        t.join(40)
        srv.shutdown()
        srv.server_close()


def test_only_one_runner_per_user_folder(tmp_path, monkeypatch):
    from iyicam.share import svcrun
    monkeypatch.setenv("IYICAM_HOME", str(tmp_path))
    svcrun.pid_path("agent").write_text(str(os.getppid()) + "\n")          # (a process that is alive)
    assert svcrun.run("agent") == 3
    svcrun.pid_path("agent").write_text("999999\n")
    assert svcrun.running_pid("agent") is None
