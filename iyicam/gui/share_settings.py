"""Edit > Server and Agent: the settings of ``iyicam agent`` and ``iyicam serve`` (:mod:`iyicam.share.config`), the folders
they share and leave out, and their services (:mod:`iyicam.share.services`).

A running service reads the settings again when they are saved (:mod:`iyicam.share.svcrun`): saving needs no
administrator.  Installing, removing, starting and stopping a service do: Windows asks.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QMessageBox,
                               QPushButton, QScrollArea, QSpinBox, QTabWidget, QVBoxLayout, QWidget)

from ..share import autostart, config, services, svcrun
from ..i18n import tr
from ..share.agent import agent_id
from . import collector


class FolderList(QWidget):
    """A list of folders (and, for what is left out, of names), with the buttons that change it."""

    def __init__(self, items: list[str], names: bool = False, defaults: list[str] | None = None, parent=None):
        super().__init__(parent)
        self.list = QListWidget()
        self.list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.list.setMinimumHeight(90)
        for it in items:
            self.list.addItem(it)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.list, 1)
        col = QVBoxLayout()
        b = QPushButton("Add Folder...")
        b.clicked.connect(self._add_folder)
        col.addWidget(b)
        if names:
            b = QPushButton("Add Name...")
            b.setToolTip("A folder or file name anywhere in the shared folders: node_modules, Old*, *.bak; or a path "
                         "below a shared folder: Archive/2019")
            b.clicked.connect(self._add_name)
            col.addWidget(b)
        b = QPushButton("Remove")
        b.clicked.connect(self._remove)
        col.addWidget(b)
        if defaults is not None:
            self._defaults = defaults
            b = QPushButton("Defaults")
            b.setToolTip("Adds the usual ones again: system folders, the recycle bin, program folders, caches")
            b.clicked.connect(self._add_defaults)
            col.addWidget(b)
        col.addStretch(1)
        lay.addLayout(col)

    def items(self) -> list[str]:
        return [self.list.item(i).text() for i in range(self.list.count())]

    def _has(self, text: str) -> bool:
        return any(os.path.normcase(t) == os.path.normcase(text) for t in self.items())

    def _add(self, text: str) -> None:
        text = text.strip()
        if text and not self._has(text):
            self.list.addItem(text)

    def _add_folder(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Folder")
        if d:
            self._add(os.path.normpath(d))

    def _add_name(self) -> None:
        text, ok = QInputDialog.getText(self, "Leave Out",
                                        "Name (wildcards * and ? allowed) or a path below a shared folder:")
        if ok:
            self._add(text)

    def _remove(self) -> None:
        for it in self.list.selectedItems():
            self.list.takeItem(self.list.row(it))

    def _add_defaults(self) -> None:
        for d in self._defaults:
            self._add(d)


GREEN, AMBER, RED, GRAY = "#2e7d32", "#b26a00", "#c62828", "#808080"


def service_state(which: str) -> str:
    """What the service manager says: ``running``, ``stopped``, ..., ``not installed`` or ``not supported``."""
    if not services.supported():
        return "not supported"
    try:
        return services.status(which)
    except services.ServiceError as exc:
        return str(exc)


def describe(which: str, svc: str | None = None) -> tuple[str, str, str]:
    """``(colour, headline, details)`` of the agent or the server of this user folder, as the window shows it.
    ``svc``: the state of the service, when it is known (asking the service manager is left out without it)."""
    st = svcrun.read_state(which)
    as_service = svc == "running"
    running = st["running"] or as_service
    if not running:
        if svc and svc not in ("not installed", "not supported", "stopped"):
            return AMBER, f"The service is {svc}", ""
        return GRAY, "Not running", ("The web app cannot reach the files of this computer." if which == "agent" else
                                     "The web app is not served from this computer.")
    how = tr("as a service") if as_service else tr(f"in the background (process {st['pid']})")
    since = time.strftime("%H:%M", time.localtime(st["since"])) if st.get("since") else ""
    state, msg = st.get("state"), st.get("message") or ""
    if which == "agent":
        server = st.get("server") or ""
        if state == "connected":
            return GREEN, "Connected", (f"To {server}, since {since}; runs {how}." if since else f"To {server}; runs {how}.")
        if state == "unreachable":
            return RED, "Cannot reach the server", f"{msg}. It keeps trying; runs {how}."
        if state == "refused":
            return RED, "The server refused it", f"{msg}. It keeps trying; runs {how}."
        if state == "key_refused":
            return RED, "The server does not take the key", "Correct the key and save: it starts again by itself."
        if state == "not_set_up":
            return RED, "Not set up", "Give the server address and its key, then save: it starts again by itself."
        return AMBER, "Connecting...", tr("Runs {0}.").format(how)
    if state == "listening":
        return GREEN, "Running", (f"On {msg}, since {since}; runs {how}." if since else f"On {msg}; runs {how}.")
    if state == "cannot_listen":
        return RED, "Cannot start", f"{msg}. Change the port or the address and save."
    return AMBER, "Starting...", tr("Runs {0}.").format(how)


class ServiceBox(QGroupBox):
    """Whether the agent (or the server) runs and is connected, and what can be done with it: start, stop, start again,
    start at sign-in (no administrator), or as a service with the computer (an administrator)."""

    def __init__(self, which: str, save, parent=None):
        super().__init__("Running", parent)
        self.which, self.save = which, save
        self.dot = QLabel("●")
        self.headline = QLabel()
        f = self.headline.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() * 1.15)
        self.headline.setFont(f)
        self.detail = QLabel()
        self.detail.setWordWrap(True)
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(self.dot)
        top.addWidget(self.headline, 1)
        lay.addLayout(top)
        lay.addWidget(self.detail)

        row = QHBoxLayout()
        self.b_start = QPushButton("Start")
        self.b_stop = QPushButton("Stop")
        self.b_restart = QPushButton("Restart")
        self.b_log = QPushButton("Log")
        self.b_start.setToolTip("Saves the settings and starts it (as the service when one is installed, otherwise in "
                                "the background until you sign out)")
        self.b_restart.setToolTip("Stops it and starts it again")
        self.b_log.setToolTip("What it said last")
        for b in (self.b_start, self.b_stop, self.b_restart, self.b_log):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.b_start.clicked.connect(self._start)
        self.b_stop.clicked.connect(self._stop)
        self.b_restart.clicked.connect(self._restart)
        self.b_log.clicked.connect(self._show_log)

        self.c_login = QCheckBox("Start when I sign in to Windows" if os.name == "nt" else "Start when I sign in")
        self.c_login.setToolTip("No administrator needed. It runs while you are signed in.")
        self.c_login.setEnabled(autostart.supported())
        self.c_login.toggled.connect(self._login_toggled)
        lay.addWidget(self.c_login)

        svc_row = QHBoxLayout()
        self.svc_text = QLabel()
        self.svc_text.setWordWrap(True)
        self.svc_text.setStyleSheet(f"color: {GRAY}")
        self.b_install = QPushButton("Install Service")
        self.b_install.setToolTip("Starts with the computer, before anyone signs in, and again after a fault "
                                  "(Windows asks for an administrator)")
        self.b_remove = QPushButton("Remove Service")
        svc_row.addWidget(self.svc_text, 1)
        svc_row.addWidget(self.b_install)
        svc_row.addWidget(self.b_remove)
        lay.addLayout(svc_row)
        self.b_install.clicked.connect(lambda: self._service("install"))
        self.b_remove.clicked.connect(lambda: self._service("remove"))
        if not services.supported():
            for b in (self.b_install, self.b_remove):
                b.setEnabled(False)
        self.refresh()

    # -- what is shown -------------------------------------------------------------------------------------------
    def refresh(self) -> None:
        svc = service_state(self.which)
        colour, head, detail = describe(self.which, svc)
        self.dot.setStyleSheet(f"color: {colour}; font-size: 18px")
        self.headline.setText(head)
        self.headline.setStyleSheet(f"color: {colour}")
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail))
        installed = svc not in ("not installed", "not supported")
        svc_running = svc == "running"
        bg = svcrun.running_pid(self.which)
        running = svc_running or bg is not None
        self.b_start.setEnabled(not running)
        self.b_stop.setEnabled(running)
        self.b_restart.setEnabled(running)
        if not services.supported():
            self.svc_text.setText("No service on this system.")
        elif installed:
            self.svc_text.setText(f"Service: installed ({svc}); it starts with the computer, before anyone signs in.")
        else:
            self.svc_text.setText("Service: not installed. With one it starts with the computer, before anyone signs in "
                                  "(needs an administrator).")
        self.b_install.setEnabled(services.supported() and not installed)
        self.b_remove.setEnabled(installed)
        on = autostart.supported() and autostart.enabled(self.which)
        self.c_login.blockSignals(True)
        self.c_login.setChecked(on)
        self.c_login.blockSignals(False)
        self.c_login.setEnabled(autostart.supported() and (on or not installed))
        self.c_login.setToolTip("The service already starts it with the computer." if installed and not on else
                                "No administrator needed. It runs while you are signed in.")

    # -- what is done ----------------------------------------------------------------------------------------------
    def _run(self, action: str) -> tuple[int, str]:
        """The service action, as an administrator when this program is not one (Windows asks)."""
        if services.is_admin():
            try:
                if action == "install":
                    services.install(self.which)
                else:
                    getattr(services, action)(self.which)
                return 0, ""
            except services.ServiceError as exc:
                return 1, str(exc)
        return services.elevated_service(action, self.which)

    def _busy(self, action: str) -> bool:
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        box: dict = {}
        t = threading.Thread(target=lambda: box.setdefault("r", self._run(action)), daemon=True)
        collector.start(t)
        while t.is_alive():
            QApplication.processEvents()
            t.join(0.05)
        collector.look()
        QApplication.restoreOverrideCursor()
        code, text = box.get("r", (1, ""))
        if code != 0:
            QMessageBox.warning(self, "Service", (text or f"It did not work (exit code {code}).").replace("error: ", ""))
        self.refresh()
        return code == 0

    def _installed(self) -> bool:
        return service_state(self.which) not in ("not installed", "not supported")

    def _service(self, action: str) -> None:
        if action == "install":
            if not self.save():
                return
            self._stop_background()
            if self._busy("install") and autostart.supported() and autostart.enabled(self.which):
                try:
                    autostart.disable(self.which)             # (the service starts it now: one way is enough)
                except OSError:
                    pass
        elif action == "remove":
            if QMessageBox.question(self, "Service", "Remove the service?") != QMessageBox.StandardButton.Yes:
                return
            self._busy("remove")
        self.refresh()

    def _start(self) -> None:
        if not self.save():
            return
        if self._installed():
            self._busy("start")
            return
        try:
            autostart.start_background(self.which)
        except OSError as exc:
            QMessageBox.warning(self, "Start", str(exc))
            return
        self._watch()

    def _stop(self) -> None:
        if service_state(self.which) == "running":
            self._busy("stop")
        self._stop_background()
        self.refresh()

    def _restart(self) -> None:
        if not self.save():
            return
        if service_state(self.which) == "running":
            self._busy("restart")
            return
        self._stop_background()
        try:
            autostart.start_background(self.which)
        except OSError as exc:
            QMessageBox.warning(self, "Restart", str(exc))
        self._watch()

    def _watch(self) -> None:
        """Looks again soon: a start is seen within a second or two."""
        for ms in (500, 1500, 3000):
            QTimer.singleShot(ms, self.refresh)

    def _stop_background(self) -> None:
        pid = svcrun.running_pid(self.which)
        if pid is None or service_state(self.which) == "running":
            return
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            else:
                import signal
                os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        for _ in range(40):
            if svcrun.running_pid(self.which) is None:
                break
            threading.Event().wait(0.1)

    def _login_toggled(self, on: bool) -> None:
        try:
            if on:
                if not self.save():
                    raise OSError("the settings could not be saved")
                autostart.enable(self.which)
            else:
                autostart.disable(self.which)
        except OSError as exc:
            QMessageBox.warning(self, "Start at sign-in", str(exc))
        self.refresh()

    def _show_log(self) -> None:
        p = svcrun.log_path(self.which)
        try:
            text = p.read_text(encoding="utf-8", errors="replace")[-20000:]
        except OSError:
            text = ""
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Log - {p}")
        lay = QVBoxLayout(dlg)
        from PySide6.QtWidgets import QPlainTextEdit
        ed = QPlainTextEdit(text or "(empty)")
        ed.setReadOnly(True)
        ed.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        lay.addWidget(ed)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        dlg.resize(820, 460)
        ed.moveCursor(ed.textCursor().MoveOperation.End)
        dlg.exec()


def check_agent(url: str, key: str, timeout: float = 10.0) -> tuple[bool, str]:
    """Whether the server answers and takes the key (without signing in as the agent: a running one is not disturbed)."""
    url = url.strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        return False, "The address must start with https:// (or http://)"
    if not key.strip():
        return False, "The key is missing"
    req = urllib.request.Request(url + "/agent/body/check", headers={"Authorization": "Bearer " + key.strip(),
                                                                      "X-Agent-Id": agent_id(), "User-Agent": "iyicam-agent"})
    try:
        with urllib.request.urlopen(req, timeout=timeout):
            return True, "The server takes the key."
    except urllib.error.HTTPError as exc:
        try:
            code = json.loads(exc.read().decode("utf-8")).get("error", "")
        except (ValueError, UnicodeDecodeError):
            code = ""
        if code in ("unknown_agent", "no_such_job"):
            return True, "The server takes the key."
        if code == "bad_key":
            return False, "The server does not take this key."
        if code == "throttled":
            return False, "Too many wrong keys from this address: wait a little and try again."
        if exc.code == 404:
            return False, "There is no iyiCAM server at this address (it answers 404)."
        return False, f"The server answered {exc.code}."
    except (urllib.error.URLError, OSError) as exc:
        return False, f"The server cannot be reached: {getattr(exc, 'reason', exc)}"


def _scrolled(page: QWidget) -> QScrollArea:
    sa = QScrollArea()
    sa.setWidgetResizable(True)
    sa.setFrameShape(QScrollArea.Shape.NoFrame)
    sa.setWidget(page)
    return sa


class ShareSettingsDialog(QDialog):
    def __init__(self, ctrl=None, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.setWindowTitle("Server and Agent")
        self.cfg = config.load()
        a, s = self.cfg["agent"], self.cfg["server"]
        tabs = QTabWidget()

        # -- the agent ---------------------------------------------------------------------------------------------
        page = QWidget()
        v = QVBoxLayout(page)
        intro = QLabel("The agent shares folders of this computer with the iyiCAM web app on a server. Only the folders "
                       "below are shared; what is left out is not listed, opened, written or watched.")
        intro.setWordWrap(True)
        v.addWidget(intro)
        self.a_service = ServiceBox("agent", self.save)
        v.addWidget(self.a_service)
        form = QFormLayout()
        self.a_url = QLineEdit(a["server_url"])
        self.a_url.setPlaceholderText("https://iyicam.example.com")
        form.addRow("Server address", self.a_url)
        self.a_key = QLineEdit(a["key"])
        self.a_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.a_key.setPlaceholderText("ABCDEF-GHJKLM-NPQRST-UVWXYZ")
        show = QCheckBox("Show")
        show.toggled.connect(lambda on: self.a_key.setEchoMode(QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
        row = QHBoxLayout()
        row.addWidget(self.a_key, 1)
        row.addWidget(show)
        form.addRow("Key of the server", row)
        self.a_name = QLineEdit(a["name"])
        self.a_name.setPlaceholderText(socket.gethostname())
        form.addRow("Name of this computer", self.a_name)
        self.a_mb = QSpinBox()
        self.a_mb.setRange(1, 1024)
        self.a_mb.setValue(a["max_file_mb"])
        self.a_mb.setSuffix(" MB")
        form.addRow("Largest file", self.a_mb)
        self.a_index = QCheckBox("Send the folder listings to the server ahead (folders open at once)")
        self.a_index.setToolTip("Only names, sizes and dates of the shared folders travel, never what is in a file. The "
                                "folders that were opened are watched for changes; the others are looked at now and then.")
        self.a_index.setChecked(a["index"])
        form.addRow("", self.a_index)
        v.addLayout(form)
        test = QHBoxLayout()
        b = QPushButton("Test Connection")
        b.clicked.connect(self._test)
        self.a_test = QLabel()
        self.a_test.setWordWrap(True)
        test.addWidget(b)
        test.addWidget(self.a_test, 1)
        v.addLayout(test)
        g = QGroupBox("Shared folders (allowed)")
        gl = QVBoxLayout(g)
        self.a_roots = FolderList(a["roots"])
        gl.addWidget(self.a_roots)
        hint = QLabel("None: the home folder. A network drive is given by its \\\\server\\folder path (a service does not see Z:).")
        hint.setWordWrap(True)
        gl.addWidget(hint)
        v.addWidget(g)
        g = QGroupBox("Left out (not shared, not watched)")
        gl = QVBoxLayout(g)
        self.a_exclude = FolderList(a["exclude"], names=True, defaults=config.DEFAULT_EXCLUDE)
        gl.addWidget(self.a_exclude)
        v.addWidget(g)
        tabs.addTab(_scrolled(page), "Agent")

        # -- the server --------------------------------------------------------------------------------------------
        page = QWidget()
        v = QVBoxLayout(page)
        intro = QLabel("The server is the web app for any browser (the CAM runs in the browser), and the place the "
                       "agents connect to. On the internet put it behind an HTTPS proxy.")
        intro.setWordWrap(True)
        v.addWidget(intro)
        self.s_service = ServiceBox("server", self.save)
        v.addWidget(self.s_service)
        form = QFormLayout()
        self.s_host = QComboBox()
        self.s_host.setEditable(True)
        self.s_host.addItem("127.0.0.1", "127.0.0.1")
        self.s_host.addItem("0.0.0.0", "0.0.0.0")
        self.s_host.setItemData(0, "This computer only (behind a proxy on this computer)", Qt.ItemDataRole.ToolTipRole)
        self.s_host.setItemData(1, "Every network of this computer (phones on the same Wi-Fi)", Qt.ItemDataRole.ToolTipRole)
        self.s_host.setCurrentText(s["host"])
        form.addRow("Address to listen on", self.s_host)
        self.s_port = QSpinBox()
        self.s_port.setRange(1, 65535)
        self.s_port.setValue(s["port"])
        form.addRow("Port", self.s_port)
        self.s_proxy = QCheckBox("Behind a reverse proxy with HTTPS (takes the address from it)")
        self.s_proxy.setChecked(s["trust_proxy"])
        form.addRow("", self.s_proxy)
        self.s_mb = QSpinBox()
        self.s_mb.setRange(1, 1024)
        self.s_mb.setValue(s["max_file_mb"])
        self.s_mb.setSuffix(" MB")
        form.addRow("Largest file", self.s_mb)
        key_row = QHBoxLayout()
        self.s_key = QLineEdit()
        self.s_key.setReadOnly(True)
        self.s_key.setEchoMode(QLineEdit.EchoMode.Password)
        self._load_server_key()
        kshow = QCheckBox("Show")
        kshow.toggled.connect(lambda on: self.s_key.setEchoMode(QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
        kcopy = QPushButton("Copy")
        kcopy.clicked.connect(lambda: QApplication.clipboard().setText(self.s_key.text()))
        knew = QPushButton("New Key")
        knew.setToolTip("Every browser and agent that uses the old one is signed out at once")
        knew.clicked.connect(self._new_key)
        for w in (self.s_key, kshow, kcopy, knew):
            key_row.addWidget(w, 1 if w is self.s_key else 0)
        form.addRow("Key of this server", key_row)
        v.addLayout(form)
        self.s_local = QCheckBox("Share folders of this computer (instead of an agent's)")
        self.s_local.setChecked(s["local"])
        v.addWidget(self.s_local)
        self.s_folders = QGroupBox("Folders of this computer")
        gl = QVBoxLayout(self.s_folders)
        gl.addWidget(QLabel("Shared (allowed):"))
        self.s_roots = FolderList(s["roots"])
        gl.addWidget(self.s_roots)
        gl.addWidget(QLabel("Left out:"))
        self.s_exclude = FolderList(s["exclude"], names=True, defaults=config.DEFAULT_EXCLUDE)
        gl.addWidget(self.s_exclude)
        v.addWidget(self.s_folders)
        self.s_local.toggled.connect(self.s_folders.setEnabled)
        self.s_folders.setEnabled(s["local"])
        v.addStretch(1)
        tabs.addTab(_scrolled(page), "Server")

        lay = QVBoxLayout(self)
        where = QLabel(f"Settings: {config.path()}")
        where.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        where.setStyleSheet("color: gray")
        lay.addWidget(tabs, 1)
        lay.addWidget(where)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel |
                              QDialogButtonBox.StandardButton.Apply)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        bb.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(self.save)
        lay.addWidget(bb)
        from .dialogs import fit
        fit(self, 760, 860)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh_services)
        self._timer.start(2000)

    def _refresh_services(self) -> None:
        self.a_service.refresh()
        self.s_service.refresh()

    def _load_server_key(self) -> None:
        from ..service.keys import KeyStore
        try:
            self.s_key.setText(KeyStore().get())
        except OSError:
            self.s_key.setText("")

    def _new_key(self) -> None:
        if QMessageBox.question(self, "New Key", "Make a new key? Every browser and agent that uses the old one is "
                                "signed out at once.") != QMessageBox.StandardButton.Yes:
            return
        from ..service.keys import KeyStore
        try:
            self.s_key.setText(KeyStore().rotate())
        except OSError as exc:
            QMessageBox.warning(self, "New Key", str(exc))

    def _test(self) -> None:
        self.a_test.setText("...")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        box: dict = {}
        url, key = self.a_url.text(), self.a_key.text()
        t = threading.Thread(target=lambda: box.setdefault("r", check_agent(url, key)), daemon=True)
        collector.start(t)
        while t.is_alive():
            QApplication.processEvents()
            t.join(0.05)
        collector.look()
        QApplication.restoreOverrideCursor()
        ok, text = box.get("r", (False, ""))
        from .theme import text_colour
        self.a_test.setStyleSheet(f"color: {text_colour('#2e7d32' if ok else '#c62828').name()}")
        self.a_test.setText(text)

    def values(self) -> dict:
        d = config.load()
        d["agent"].update(server_url=self.a_url.text().strip().rstrip("/"), key=self.a_key.text().strip(),
                          name=self.a_name.text().strip(), max_file_mb=self.a_mb.value(), index=self.a_index.isChecked(),
                          roots=self.a_roots.items(), exclude=self.a_exclude.items())
        d["server"].update(host=self.s_host.currentText().strip() or "127.0.0.1", port=self.s_port.value(),
                           trust_proxy=self.s_proxy.isChecked(), max_file_mb=self.s_mb.value(),
                           local=self.s_local.isChecked(), roots=self.s_roots.items(), exclude=self.s_exclude.items())
        return d

    def save(self) -> bool:
        try:
            config.save(self.values())
        except OSError as exc:
            QMessageBox.warning(self, "Server and Agent", str(exc))
            return False
        return True

    def accept(self) -> None:
        if self.save():
            super().accept()
