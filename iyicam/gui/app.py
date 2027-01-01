"""Application start-up: settings, plugins, main window."""
from __future__ import annotations

import os
import sys

from ..builtins import ensure_registered, load_user_posts
from ..core import paths
from ..core.registry import REGISTRY
from ..plugins.manager import PluginManager


def create_window(argv: list[str] | None = None, load_plugins: bool = True, splash: bool = False):
    """Build the application objects; returns ``(app, window)`` without entering the event loop. With
    ``splash`` the start-up window is shown at once and ``window.splash`` is it (``main`` closes it)."""
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(argv if argv is not None else sys.argv)
    from .settings import Settings
    settings = Settings.load()
    from .. import i18n
    from . import i18n_qt
    i18n_qt.install(i18n.resolve(settings.language))   # (before anything is shown: every text goes through it)
    shown = None
    if splash:
        from . import splash as splash_mod
        try:
            shown = splash_mod.show()
        except Exception as exc:   # (a start-up picture must never stop the program)
            print(f"iyiCAM: splash: {exc}", file=sys.stderr)

    def step(text):
        if shown is not None:
            shown.step(text)

    step("Loading the interface...")

    from . import theme
    from .controller import Controller
    from .main_window import MainWindow

    app.setApplicationName("iyiCAM")
    app.setOrganizationName("iyiCAM")
    step("Loading operations and posts...")
    ensure_registered(REGISTRY)
    try:
        load_user_posts(REGISTRY)
    except Exception as exc:  # a broken user post must not stop the application
        print(f"iyiCAM: user posts: {exc}", file=sys.stderr)
    step("Reading the settings...")
    theme.apply(app, settings.theme)
    app.setWindowIcon(theme.app_icon())
    pm = PluginManager(REGISTRY, [paths.plugins_dir()], settings.disabled_plugins)
    if load_plugins:
        step("Loading plugins...")
        for info in pm.load_all():
            if info.error:
                print(f"iyiCAM: plugin {info.key} failed:\n{info.error}", file=sys.stderr)
    step("Opening the main window...")
    ctrl = Controller(REGISTRY, settings)
    win = MainWindow(ctrl, pm)
    win.splash = shown
    return app, win


def crash_log_file():
    return paths.user_dir() / "error.log"


def install_crash_log(show=None) -> None:
    """An error that nothing caught goes to ``error.log`` in the user folder and is shown in a box: a program
    without a console (the packaged one) would otherwise fail without a word."""
    import datetime
    import traceback

    busy = []

    def hook(etype, value, tb):
        if issubclass(etype, KeyboardInterrupt):
            return
        text = "".join(traceback.format_exception(etype, value, tb))
        log = crash_log_file()
        try:
            log.parent.mkdir(parents=True, exist_ok=True)
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(f"--- {datetime.datetime.now():%Y-%m-%d %H:%M:%S}\n{text}\n")
        except OSError:
            pass
        if sys.__stderr__ is not None:
            print(text, file=sys.__stderr__)
        if busy:                       # (an error inside the box that reports an error)
            return
        busy.append(1)
        try:
            (show or _show_crash)(f"{etype.__name__}: {value}", log)
        finally:
            busy.clear()

    sys.excepthook = hook
    _native_crash_log()


_fault_file = None


def _native_crash_log() -> None:
    """A crash inside Qt or another library (not a Python error: the program is gone at once) writes where it was in
    the Python code to ``error.log``: what led to it can be found and mended."""
    global _fault_file
    import faulthandler
    try:
        log = crash_log_file()
        log.parent.mkdir(parents=True, exist_ok=True)
        if _fault_file is None:
            _fault_file = open(log, "a", encoding="utf-8")        # noqa: SIM115  (open for as long as the program runs)
        faulthandler.enable(file=_fault_file, all_threads=True)
    except (OSError, ValueError, RuntimeError):
        pass


def _show_crash(message: str, log) -> None:
    from PySide6.QtWidgets import QMessageBox
    QMessageBox.critical(None, "iyiCAM", f"Something went wrong:\n\n{message}\n\nThe details are in\n{log}\n"
                                         "Your work in the other tabs is not affected; save it when you can.")


def _own_taskbar_group() -> None:
    """Windows: the program gets its own taskbar button and icon (not the one of the Python it runs on)."""
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("iyiCAM.iyiCAM")
        except (AttributeError, OSError):
            pass


def _keep_clipboard() -> None:
    """Windows: what was copied here is handed over to the system (it is only promised until the program ends)."""
    if sys.platform != "win32" or "PySide6.QtWidgets" not in sys.modules:
        return
    try:
        import ctypes
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None and app.clipboard().ownsClipboard():
            ctypes.WinDLL("ole32").OleFlushClipboard()
    except (AttributeError, OSError, RuntimeError):
        pass


def leave(code: int) -> None:
    """End the program once its window is closed (everything is saved by then).

    What Python does at its end (threads waited for, ``atexit``) is done here, then the process ends at once. Left to itself
    Python takes the libraries down one after the other with windows of theirs still there: on Windows the closed program
    then often ended as a crash inside Qt ("Aborted", no Python code running), noted by the system each time. PySide's own
    step at the end does the same from ``atexit`` (every Qt object deleted, one by one, in no order) and crashed there after
    a long session: it is left out, the system takes the memory back. What was copied stays on the clipboard."""
    import atexit
    import threading
    _keep_clipboard()
    qtcore = sys.modules.get("PySide6.QtCore")
    take_down = getattr(qtcore, "__moduleShutdown", None)
    if take_down is not None:
        atexit.unregister(take_down)
    for step in (getattr(threading, "_shutdown", None), getattr(atexit, "_run_exitfuncs", None)):
        try:
            if step is not None:
                step()
        except Exception:  # noqa: BLE001  (the program is ending)
            pass
    for out in (sys.stdout, sys.stderr, _fault_file):
        try:
            if out is not None:
                out.flush()
        except (OSError, ValueError):
            pass
    if sys.platform == "win32":
        import ctypes
        kernel = ctypes.WinDLL("kernel32")
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        kernel.TerminateProcess(kernel.GetCurrentProcess(), code & 0xFFFFFFFF)
    os._exit(code)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    from . import handover
    files = [a for a in argv[1:] if not a.startswith("-")]
    if files and "--new-window" not in argv and handover.hand_over(files):
        return 0                        # (iyiCAM is open already: the files are opened in its window)
    _own_taskbar_group()
    app, win = create_window(argv, splash="--no-splash" not in argv)
    install_crash_log()
    splash = getattr(win, "splash", None)
    if splash is not None:
        splash.step("Opening the projects of the last session...")
    win.restore_tabs()                  # the projects of the last session, then the files named now
    for f in files:
        handover.open_file(win, f)
    if splash is not None:
        splash.step("Ready")
    win.show()
    win.canvas.zoom_extents()
    if splash is not None:
        splash.finish(win)
        win.splash = None
    from .legal_dialog import ensure_accepted
    if not ensure_accepted(win.ctrl.settings, win):    # (the licence and disclaimer, once: refused, the program closes)
        return 0
    from PySide6.QtCore import QTimer
    QTimer.singleShot(0, win.offer_recovery)     # (what was not saved when the program did not close: asked, in the window)
    win.start_recovery()
    win.receiver = handover.Receiver(win)        # (files double-clicked from now on come here)
    return app.exec()
