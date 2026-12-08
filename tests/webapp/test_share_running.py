"""Whether the agent runs and is connected, as the window shows it: the agent says its state as it changes, the
process that runs it writes that down (``agent.status.json``), and it can start when the person signs in."""
import os
import subprocess
import sys
import threading
import time

import pytest

from iyicam.share import autostart, svcrun
from iyicam.share.agent import Agent
from iyicam.share.relay import Relay

from test_share_server import KEY, start, wait_for


def run_agent(url, key, tmp_path, **kw):
    states = []
    a = Agent(url, key, [str(tmp_path)], name="workshop", quiet=True, index=False,
              on_state=lambda st, msg: states.append((st, msg)), **kw)
    t = threading.Thread(target=a.run, daemon=True)
    t.start()
    return a, t, states


def test_the_agent_says_it_is_connected_at_once(tmp_path):
    # (the server holds a poll for 10 s: "connected" must not wait for it)
    srv = start(tmp_path, relay=Relay(hold=10.0, online_sec=12.0, job_timeout=8.0))
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    a, t, states = run_agent(url, KEY, tmp_path, hold_timeout=15)
    try:
        t0 = time.time()
        assert wait_for(lambda: ("connected", "") in states, 5)
        assert time.time() - t0 < 4 and states[0] == ("starting", "")
    finally:
        a.stop.set()
        srv.shutdown()
        srv.server_close()
        t.join(20)


def test_a_wrong_key_and_no_server_are_said(tmp_path):
    srv = start(tmp_path, relay=Relay(hold=0.3, online_sec=2.0, job_timeout=8.0))
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        a, t, states = run_agent(url, "WRONG-KEY", tmp_path)
        t.join(10)
        assert not t.is_alive() and states[-1][0] == "key_refused"
    finally:
        srv.shutdown()
        srv.server_close()
    a, t, states = run_agent(url, KEY, tmp_path)                       # (the server is gone now)
    try:
        assert wait_for(lambda: any(s == "unreachable" for s, _ in states), 10)
    finally:
        a.stop.set()
        t.join(20)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("IYICAM_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


def test_the_state_is_kept_with_the_process_that_wrote_it(home, monkeypatch):
    assert svcrun.read_state("agent") == {"running": False, "pid": None, "state": None, "message": "", "since": None}
    svcrun.write_state("agent", "connected", "", server="https://x")
    monkeypatch.setattr(svcrun, "running_pid", lambda which: os.getpid())   # (as the window sees this process)
    st = svcrun.read_state("agent")
    assert st["running"] and st["state"] == "connected" and st["server"] == "https://x"
    since = st["since"]
    time.sleep(0.02)
    svcrun.write_state("agent", "connected", "", server="https://x")         # (the same state goes on)
    assert svcrun.read_state("agent")["since"] == since
    svcrun.write_state("agent", "unreachable", "timed out", server="https://x")
    st = svcrun.read_state("agent")
    assert st["state"] == "unreachable" and st["message"] == "timed out" and st["since"] > since
    monkeypatch.setattr(svcrun, "running_pid", lambda which: os.getpid() + 1)  # (another process runs it now)
    st = svcrun.read_state("agent")
    assert st["running"] and st["state"] is None


def test_a_background_agent_writes_its_state(home, tmp_path):
    """``service-run agent`` as the window starts it: it says it is connected, and the window sees the process."""
    srv = start(tmp_path, relay=Relay(hold=5.0, online_sec=8.0, job_timeout=8.0))
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    from iyicam.share import config
    d = config.load()
    d["agent"].update(server_url=url, key=KEY, roots=[str(tmp_path)], index=False)
    config.save(d)
    p = subprocess.Popen([sys.executable, "-m", "iyicam", "service-run", "agent"], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, env={**os.environ, "IYICAM_HOME": str(home)})
    try:
        assert wait_for(lambda: svcrun.read_state("agent").get("state") == "connected", 30)
        st = svcrun.read_state("agent")
        assert st["pid"] and st["server"] == url        # (a venv's python.exe starts the real one: another process)
    finally:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
        p.kill()
        p.wait(10)
        srv.shutdown()
        srv.server_close()
    assert wait_for(lambda: not svcrun.read_state("agent")["running"], 5)


def test_start_at_sign_in(home, monkeypatch, tmp_path):
    cmd = autostart.command("agent")
    assert cmd[-4:] == ["service-run", "agent", "--home", str(home)]
    if sys.platform == "win32":
        assert not cmd[0].lower().endswith(("python.exe", "iyicam-cli.exe")) or not os.path.isfile(
            os.path.join(os.path.dirname(cmd[0]), "pythonw.exe"))              # (no console window at sign-in)
        monkeypatch.setattr(autostart, "RUN_KEY", r"Software\iyiCAM-test\Run")
    else:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    if not autostart.supported():
        pytest.skip("no sign-in start here")
    try:
        assert not autostart.enabled("agent")
        autostart.enable("agent")
        assert autostart.enabled("agent") and not autostart.enabled("server")
        if sys.platform == "win32":
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, autostart.RUN_KEY) as k:
                value = winreg.QueryValueEx(k, "iyiCAM Agent")[0]
            assert "service-run agent --home" in value
        autostart.disable("agent")
        autostart.disable("agent")                                            # (twice: nothing to remove)
        assert not autostart.enabled("agent")
    finally:
        if sys.platform == "win32":
            import winreg
            for sub in (r"Software\iyiCAM-test\Run", r"Software\iyiCAM-test"):
                try:
                    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, sub)
                except OSError:
                    pass


def test_what_the_window_says(monkeypatch):
    pytest.importorskip("PySide6")
    from iyicam.gui import share_settings as ss

    def state(**kw):
        d = {"running": True, "pid": 42, "state": None, "message": "", "since": None}
        d.update(kw)
        monkeypatch.setattr(svcrun, "read_state", lambda which: d)

    state(running=False, pid=None)
    assert ss.describe("agent", "not installed")[1] == "Not running"
    state(state="connected", server="https://cam.example", since=time.time())
    colour, head, detail = ss.describe("agent")
    assert colour == ss.GREEN and head == "Connected" and "https://cam.example" in detail and "process 42" in detail
    assert "as a service" in ss.describe("agent", "running")[2]
    state(state="unreachable", message="timed out")
    assert ss.describe("agent")[:2] == (ss.RED, "Cannot reach the server")
    state(state="key_refused")
    assert ss.describe("agent")[1] == "The server does not take the key"
    state()
    assert ss.describe("agent")[1] == "Connecting..."
    state(state="listening", message="0.0.0.0:8300")
    assert ss.describe("server")[:2] == (ss.GREEN, "Running")
