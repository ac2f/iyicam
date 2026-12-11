"""Edit > Server and Agent: the settings are shown, changed and saved; the key is checked without disturbing an agent."""
import sys
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

sys.path.insert(0, str(Path(__file__).parent / "webapp"))

from iyicam.share import config  # noqa: E402
from iyicam.share.relay import Relay  # noqa: E402
from test_share_server import KEY, start  # noqa: E402


@pytest.fixture(autouse=True)
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_the_dialog_shows_and_saves_the_settings(tmp_path, monkeypatch):
    from iyicam.gui import share_settings
    from iyicam.gui.share_settings import ShareSettingsDialog
    monkeypatch.setattr(share_settings, "service_state", lambda which: "not installed")   # (not this computer's services)
    d = config.load()
    d["agent"].update(server_url="https://cam.example", key="ABC", roots=[str(tmp_path)], exclude=["node_modules"])
    config.save(d)
    dlg = ShareSettingsDialog()
    assert dlg.a_url.text() == "https://cam.example" and dlg.a_roots.items() == [str(tmp_path)]
    assert dlg.a_exclude.items() == ["node_modules"]
    dlg.a_url.setText("https://other.example/")
    dlg.a_exclude._add("Old*")
    dlg.a_exclude._add("old*")                                       # (the same again is not added twice)
    dlg.s_port.setValue(8400)
    dlg.s_local.setChecked(True)
    dlg.accept()
    back = config.load()
    assert back["agent"]["server_url"] == "https://other.example" and back["agent"]["exclude"] == ["node_modules", "Old*"]
    assert back["server"]["port"] == 8400 and back["server"]["local"] is True
    assert dlg.a_service.headline.text() == "Not running" and dlg.a_service.b_start.isEnabled()   # (whether it runs is shown)


def test_the_connection_test_checks_the_key_without_signing_in_as_the_agent(tmp_path):
    from iyicam.gui.share_settings import check_agent
    srv = start(tmp_path, relay=Relay(hold=0.3, online_sec=2.0, job_timeout=8.0))
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert check_agent(url, KEY) == (True, "The server takes the key.")
        ok, text = check_agent(url, "WRONG-WRONG-WRONG-WRONG")
        assert not ok and "does not take" in text
        assert srv.relay.status() is None                            # (no agent was signed in by the test)
        ok, text = check_agent("cam.example", KEY)
        assert not ok and "https://" in text
        ok, text = check_agent("http://127.0.0.1:9", KEY, timeout=2)
        assert not ok and "cannot be reached" in text
    finally:
        srv.shutdown()
        srv.server_close()


def test_the_menu_has_it(tmp_path):
    from iyicam.builtins import ensure_registered
    from iyicam.core.registry import REGISTRY
    from iyicam.gui.controller import Controller
    from iyicam.gui.main_window import MainWindow
    from iyicam.gui.settings import Settings
    ensure_registered(REGISTRY)
    st = Settings()
    st.save = lambda *a, **k: None
    w = MainWindow(Controller(REGISTRY, st))
    try:
        texts = [a.text().replace("&", "") for m in w.menuBar().actions() for a in m.menu().actions()]
        assert "Server and Agent..." in texts
    finally:
        w.deleteLater()
