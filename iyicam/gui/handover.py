"""Files opened from outside (double-clicked in the Explorer) while iyiCAM runs are opened in the window that is there.

The second program hands their names to the first one over a local socket (a named pipe of this user) and ends. Started
without a file the program opens a window of its own, as ever."""
from __future__ import annotations

import hashlib
import json
import os
import sys

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from ..core import paths

WAIT_MS = 8000            # how long the running program may take to answer (it may be calculating) before a window is opened here


def name() -> str:
    """The name of the socket: one for each user folder (a program with another one is another program)."""
    home = os.path.normcase(os.path.abspath(paths.user_dir()))
    return "iyicam-" + hashlib.sha256(home.encode("utf-8", "replace")).hexdigest()[:24]


def hand_over(files: list[str], wait_ms: int = WAIT_MS) -> bool:
    """Give ``files`` to the iyiCAM that is running; False when there is none (or it does not answer)."""
    if not files:
        return False
    sock = QLocalSocket()
    sock.connectToServer(name())
    if not sock.waitForConnected(500):
        return False
    if sys.platform == "win32":                   # (this program was started by the click: it may pass the front on)
        try:
            import ctypes
            ctypes.windll.user32.AllowSetForegroundWindow(-1)
        except (AttributeError, OSError):
            pass
    sock.write(json.dumps([os.path.abspath(f) for f in files]).encode("utf-8") + b"\n")
    sock.flush()
    ok = sock.waitForReadyRead(wait_ms) and bytes(sock.readAll()).startswith(b"ok")
    sock.disconnectFromServer()
    return bool(ok)


class Receiver(QObject):
    """Takes the files of programs started after this one and opens them in ``win``."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.waiting: list[str] = []
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.UserAccessOption)
        self.server.newConnection.connect(self._connected)
        if not self.server.listen(name()) and sys.platform != "win32":
            probe = QLocalSocket()                 # (a socket file left by a program that did not close)
            probe.connectToServer(name())
            if not probe.waitForConnected(200):
                QLocalServer.removeServer(name())
                self.server.listen(name())
        self.timer = QTimer(self)
        self.timer.setInterval(300)
        self.timer.timeout.connect(self._open)

    def _connected(self) -> None:
        while (sock := self.server.nextPendingConnection()) is not None:
            sock.readyRead.connect(lambda s=sock: self._read(s))
            sock.disconnected.connect(sock.deleteLater)
            if sock.canReadLine():
                self._read(sock)

    def _read(self, sock) -> None:
        if not sock.canReadLine():
            return
        try:
            files = json.loads(bytes(sock.readLine()).decode("utf-8"))
        except ValueError:
            return
        sock.write(b"ok\n")
        sock.flush()
        self.waiting += [f for f in files if isinstance(f, str)] if isinstance(files, list) else []
        self.to_front()
        QTimer.singleShot(0, self._open)

    def to_front(self) -> None:
        w = self.win
        if w.isMinimized():
            w.setWindowState(w.windowState() & ~Qt.WindowMinimized)
        w.raise_()
        w.activateWindow()

    def _open(self) -> None:
        """Open what came; while a window is waiting for an answer it waits too (the project under it would change)."""
        from PySide6.QtWidgets import QApplication
        if QApplication.activeModalWidget() is not None:
            self.timer.start()
            return
        self.timer.stop()
        files, self.waiting = self.waiting, []
        for f in files:
            open_file(self.win, f)


def open_file(win, path: str) -> None:
    """A project in a tab of its own; a drawing as a new project."""
    if path.lower().endswith(".icam"):
        win.open_project(path)
    else:
        win.open_drawing(path)
