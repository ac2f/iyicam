"""Looking for files on the workshop PC: by words or a pattern in the name, by the kind of file, at any depth; done by the
agent, and answered from the listings it sent when it cannot search (an older agent) or is gone."""
import os
import threading

import pytest

from iyicam.share.agent import Agent
from iyicam.share.relay import ListingCache, Relay
from iyicam.share.rootfs import FsError, Matcher, RootFS

from test_share_server import KEY, Browser, start, wait_for


@pytest.fixture
def tree(tmp_path):
    d = tmp_path / "shop"
    for p in ("Kapılar/2025", "Tabelalar/Eski", "node_modules/pkg", ".git/x"):
        (d / p).mkdir(parents=True)
    (d / "Kapılar" / "2025" / "beyaz kapı.plt").write_text("IN;")
    (d / "Kapılar" / "2025" / "siyah kapı.dxf").write_text("0\nEOF\n")
    (d / "Tabelalar" / "dükkan tabela.icam").write_text("{}")
    (d / "Tabelalar" / "Eski" / "İYİ kesim.nc").write_text("G0")
    (d / "Tabelalar" / "Eski" / "notes.docx").write_text("no")
    (d / "node_modules" / "pkg" / "kapı.dxf").write_text("0\nEOF\n")
    (d / ".git" / "x" / "kapı.plt").write_text("IN;")
    return d


def names(out):
    return sorted(e["name"] for e in out["entries"])


def test_words_in_any_case_and_with_turkish_letters_at_any_depth(tree):
    fs = RootFS([str(tree)], exclude=["node_modules"])
    out = fs.search("", "KAPI")
    # (the folder "Kapılar" too; nothing in a dot folder or a left-out one)
    assert names(out) == ["Kapılar", "beyaz kapı.plt", "siyah kapı.dxf"] and out["partial"] is False
    assert out["entries"][0]["dir"] and out["entries"][0]["path"] == "shop/Kapılar"
    assert names(fs.search("", "iyi kesim")) == ["İYİ kesim.nc"]                  # (every word, in any order)
    assert names(fs.search("", "kesim iyi")) == ["İYİ kesim.nc"]
    assert names(fs.search("shop/Tabelalar", "k")) == ["Eski", "dükkan tabela.icam", "İYİ kesim.nc"]   # (only below the folder)


def test_patterns_and_kinds_of_file(tree):
    fs = RootFS([str(tree)], exclude=["node_modules"])
    assert names(fs.search("", "*.plt")) == ["beyaz kapı.plt"]
    assert names(fs.search("", "", ["dxf", ".PLT"])) == ["beyaz kapı.plt", "siyah kapı.dxf"]       # (no folders: no words)
    assert names(fs.search("", "kapı", ["dxf"])) == ["Kapılar", "siyah kapı.dxf"]
    assert names(fs.search("", "notes")) == []                                    # (a kind the app does not open)
    with pytest.raises(FsError) as e:
        fs.search("", "  ")
    assert e.value.code == "bad_request"
    with pytest.raises(FsError) as e:
        fs.search("shop/../..", "x")
    assert e.value.code == "path_not_allowed"


def test_a_search_stops_at_its_limit_and_says_so(tree):
    fs = RootFS([str(tree)])
    out = fs.search("", "", ["plt", "dxf", "icam", "nc"], limit=2)
    assert len(out["entries"]) == 2 and out["partial"] is True
    out = fs.search("", "kapı", seconds=0)                                         # (no time at all: it stops at once)
    assert out["partial"] is True


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need rights on Windows")
def test_a_link_back_up_is_not_walked_round_and_round(tree):
    os.symlink(str(tree), str(tree / "Tabelalar" / "loop"))
    out = RootFS([str(tree)]).search("", "beyaz")
    assert names(out) == ["beyaz kapı.plt"] and out["partial"] is False


def test_matcher():
    m = Matcher("ka?ı*")
    assert m("Kapılar", True) and not m("akapı", False)
    assert Matcher("", ["dxf"])("a.DXF", False) and not Matcher("", ["dxf"])("dxf", True)


def test_the_listings_kept_on_the_server_are_searched_too():
    c = ListingCache()
    c.apply({"shop": {"entries": [{"name": "Kapılar", "path": "shop/Kapılar", "dir": True}]},
             "shop/Kapılar": {"entries": [{"name": "beyaz KAPI.plt", "path": "shop/Kapılar/beyaz KAPI.plt", "size": 3}]},
             "other": {"entries": [{"name": "kapı.dxf", "path": "other/kapı.dxf"}]}}, [])
    out = c.search("shop", Matcher("kapı"))
    assert names(out) == ["Kapılar", "beyaz KAPI.plt"] and out["partial"] and out["from"] == "cache"
    assert names(c.search("", Matcher("", ["dxf"]))) == ["kapı.dxf"]


@pytest.fixture
def relayed(tmp_path, tree):
    srv = start(tmp_path, relay=Relay(hold=0.3, online_sec=2.0, job_timeout=8.0), max_file_mb=1)
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    agent = Agent(url, KEY, [str(tree)], name="workshop", max_bytes=1024 * 1024, quiet=True, hold_timeout=10, exclude=["node_modules"])
    t = threading.Thread(target=agent.run, daemon=True)
    t.start()
    yield srv, agent
    agent.stop.set()
    t.join(5)
    srv.shutdown()
    srv.server_close()


def test_search_through_the_agent_and_from_the_listings_when_it_cannot(relayed, tree):
    srv, agent = relayed
    assert wait_for(lambda: srv.relay.status() is not None)
    b = Browser(srv.server_address[1])
    assert b.json("GET", "/api/files/search?q=kapi")[0] == 401
    b.login()
    st, out = b.json("GET", "/api/files/search?path=shop&q=" + "kap%C4%B1")
    assert st == 200 and names(out) == ["Kapılar", "beyaz kapı.plt", "siyah kapı.dxf"] and "from" not in out
    st, out = b.json("GET", "/api/files/search?path=&q=&ext=plt,nc")
    assert names(out) == ["beyaz kapı.plt", "İYİ kesim.nc"]
    st, out = b.json("GET", "/api/files/search?path=shop&q=")
    assert st == 400 and out["error"] == "bad_request"
    # an older agent knows no "search": the listings it sent are searched instead
    assert wait_for(lambda: srv.relay.cache.get("shop/Kapılar/2025") is not None, 10)
    real = agent.do
    agent.do = lambda job: (400, b'{"error": "bad_request", "message": "no such operation"}') if job.get("op") == "search" else real(job)
    st, out = b.json("GET", "/api/files/search?path=shop&q=beyaz")
    assert st == 200 and names(out) == ["beyaz kapı.plt"] and out["from"] == "cache" and out["partial"]


def test_a_local_server_searches_its_own_folders(tmp_path, tree):
    srv = start(tmp_path, local=True, roots=[str(tree)], max_file_mb=1)
    try:
        b = Browser(srv.server_address[1])
        b.login()
        st, out = b.json("GET", "/api/files/search?path=&q=tabela&limit=1")
        assert st == 200 and len(out["entries"]) == 1 and out["partial"] is True
    finally:
        srv.shutdown()
        srv.server_close()
