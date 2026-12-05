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
import urllib.error
import urllib.request

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QMessageBox,
                               QPushButton, QScrollArea, QSpinBox, QTabWidget, QVBoxLayout, QWidget)

from ..share import config, services, svcrun
from ..share.agent import agent_id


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


class ServiceBox(QGroupBox):
    """The state of one service and what can be done with it."""

    def __init__(self, which: str, save, parent=None):
        super().__init__("Service", parent)
        self.which, self.save = which, save
        self.state = QLabel()
        self.state.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.state.setWordWrap(True)
        lay = QVBoxLayout(self)
        lay.addWidget(self.state)
        row = QHBoxLayout()
        self.b_install = QPushButton("Install Service")
        self.b_install.setToolTip("Starts with the computer, before anyone signs in, and again after a fault "
                                  "(Windows asks for an administrator)")
        self.b_remove = QPushButton("Remove Service")
        self.b_start = QPushButton("Start")
        self.b_stop = QPushButton("Stop")
        self.b_bg = QPushButton("Run in Background")
        self.b_bg.setToolTip("Without a service: runs until this user signs out (no administrator needed)")
        self.b_log = QPushButton("Log")
        self.b_log.setToolTip("What it said last")
        for b in (self.b_install, self.b_remove, self.b_start, self.b_stop, self.b_bg, self.b_log):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.b_install.clicked.connect(lambda: self._service("install"))
        self.b_remove.clicked.connect(lambda: self._service("remove"))
        self.b_start.clicked.connect(self._start)
        self.b_stop.clicked.connect(self._stop)
        self.b_bg.clicked.connect(self._background)
        self.b_log.clicked.connect(self._show_log)
        if not services.supported():
            for b in (self.b_install, self.b_remove):
                b.setEnabled(False)
        self.refresh()

    def _service_state(self) -> str:
        if not services.supported():
            return "not supported"
        try:
            return services.status(self.which)
        except services.ServiceError as exc:
            return str(exc)

    def refresh(self) -> None:
        st = self._service_state()
        bg = svcrun.running_pid(self.which)
        installed = st not in ("not installed", "not supported")
        running = st == "running"
        if running:
            text = "The service is running."
        elif installed:
            text = f"The service is installed: {st}."
        else:
            text = "No service is installed."
        if bg is not None and not running:
            text += f"  Running in the background (process {bg})."
        self.state.setText(text)
        self.b_remove.setEnabled(installed)
        self.b_start.setEnabled(installed and not running)
        self.b_stop.setEnabled(running or bg is not None)
        self.b_bg.setEnabled(not running and bg is None)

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

    def _busy(self, action: str) -> None:
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        box: dict = {}
        t = threading.Thread(target=lambda: box.setdefault("r", self._run(action)), daemon=True)
        t.start()
        while t.is_alive():
            QApplication.processEvents()
            t.join(0.05)
        QApplication.restoreOverrideCursor()
        code, text = box.get("r", (1, ""))
        if code != 0:
            QMessageBox.warning(self, "Service", (text or f"It did not work (exit code {code}).").replace("error: ", ""))
        self.refresh()

    def _service(self, action: str) -> None:
        if action == "install":
            if not self.save():
                return
            if svcrun.running_pid(self.which) is not None:
                self._stop_background()
        elif action == "remove" and QMessageBox.question(self, "Service", "Remove the service?") != QMessageBox.StandardButton.Yes:
            return
        self._busy(action)

    def _start(self) -> None:
        if not self.save():
            return
        self._busy("start")

    def _stop(self) -> None:
        if self._service_state() == "running":
            self._busy("stop")
        else:
            self._stop_background()
            self.refresh()

    def _stop_background(self) -> None:
        pid = svcrun.running_pid(self.which)
        if pid is None:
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

    def _background(self) -> None:
        if not self.save():
            return
        args = services.cli_program() + ["service-run", self.which]
        kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
                    "cwd": str(services.ROOT)}
        if os.name == "nt":
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP | 0x00000008  # DETACHED
        else:
            kw["start_new_session"] = True
        try:
            subprocess.Popen(args, **kw)
        except OSError as exc:
            QMessageBox.warning(self, "Service", str(exc))
            return
        QTimer.singleShot(1500, self.refresh)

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
        self.a_service = ServiceBox("agent", self.save)
        v.addWidget(self.a_service)
        tabs.addTab(_scrolled(page), "Agent")

        # -- the server --------------------------------------------------------------------------------------------
        page = QWidget()
        v = QVBoxLayout(page)
        intro = QLabel("The server is the web app for any browser (the CAM runs in the browser), and the place the "
                       "agents connect to. On the internet put it behind an HTTPS proxy.")
        intro.setWordWrap(True)
        v.addWidget(intro)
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
        self.s_service = ServiceBox("server", self.save)
        v.addWidget(self.s_service)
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
        self.resize(760, 860)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh_services)
        self._timer.start(3000)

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
        t.start()
        while t.is_alive():
            QApplication.processEvents()
            t.join(0.05)
        QApplication.restoreOverrideCursor()
        ok, text = box.get("r", (False, ""))
        self.a_test.setStyleSheet("color: #2e7d32" if ok else "color: #c62828")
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
