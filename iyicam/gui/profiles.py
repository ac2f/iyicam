"""Profiles: the settings of a window kept under names (one per material, per machine ...), to be chosen from a list.

They are in a file of their own (``profiles.json``), read again before every change: several iyiCAM can be open at once, and
each writes the settings file from what it has in memory, which would lose the profiles made in the others."""
from __future__ import annotations

import json
import os

from PySide6.QtWidgets import QHBoxLayout, QInputDialog, QLabel, QMessageBox, QPushButton, QWidget

from ..core import paths
from ..core.params import Param
from .forms import ParamForm
from .settings import _DROP, _json_safe
from .wheelguard import QComboBox


def file():
    return paths.user_dir() / "profiles.json"


def _read() -> dict:
    try:
        data = json.loads(file().read_text(encoding="utf-8"))
        kinds = data["profiles"]
        return {str(k): {str(n): v for n, v in d.items() if isinstance(v, dict)}
                for k, d in kinds.items() if isinstance(d, dict)}
    except FileNotFoundError:
        return {}
    except (ValueError, KeyError, TypeError, AttributeError):       # (a file that is not one of ours any more: set aside,
        os.replace(file(), file().with_name("profiles.json.bad"))   # so that the next save does not write over it)
        return {}


def _write(data: dict) -> None:
    f = file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f"{f.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"format": "iyicam-profiles", "profiles": data}, indent=1, ensure_ascii=False), encoding="utf-8")
    paths.put_in_place(tmp, f)


def load(key: str) -> dict[str, dict]:
    """The profiles of the window ``key``: ``{name: values}``."""
    try:
        return _read().get(key, {})
    except OSError:
        return {}


def save(key: str, name: str, values: dict) -> None:
    clean = {k: s for k, v in values.items() if (s := _json_safe(v)) is not _DROP}
    data = _read()
    data.setdefault(key, {})[name] = clean
    _write(data)


def delete(key: str, name: str) -> None:
    data = _read()
    if data.get(key, {}).pop(name, None) is not None:
        _write(data)


class ProfileBar(QWidget):
    """The row over a form: the profile in use, and the buttons that save and delete. ``params`` are the settings a profile
    keeps (the others of the form stay as they are when a profile is chosen)."""

    def __init__(self, ctrl, key: str, form: ParamForm, params: list[Param], parent=None):
        super().__init__(parent)
        self.ctrl, self.key, self.form = ctrl, key, form
        self.params = [p for p in params if p.kind != "tool"]
        self._put: dict | None = None                  # what the form showed when the profile was put on it
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QLabel("Profile"))
        self.box = QComboBox()
        self.box.setToolTip("Choosing a profile puts its settings on this window; choose it again to take back what was changed")
        row.addWidget(self.box, 1)
        self.changed = QLabel("(changed)")
        row.addWidget(self.changed)
        self.save_button = QPushButton("Save")
        self.save_button.setToolTip("Keep the settings of this window in the chosen profile")
        self.new_button = QPushButton("Save as new...")
        self.new_button.setToolTip("Keep the settings of this window as a profile with a name of its own")
        self.delete_button = QPushButton("Delete")
        for b, slot in ((self.save_button, self.save), (self.new_button, self.save_new), (self.delete_button, self.delete)):
            b.setAutoDefault(False)                    # (Enter is the window's own button)
            b.clicked.connect(lambda _c=False, s=slot: s())
            row.addWidget(b)
        last = ctrl.settings.recall("profile:" + key).get("name")
        self._fill(last)
        stored = load(key).get(self.name())
        if stored is not None:                         # (the window opens as it was last used, which may differ from it)
            self._put = self._coerced(stored)
        self.box.activated.connect(lambda *_: self.apply())
        form.changed.connect(self._update)
        self._update()

    def name(self) -> str:
        """The chosen profile ("" when there is none)."""
        return self.box.currentData() or ""

    def _fill(self, name: str | None) -> None:
        self.box.clear()
        self.box.addItem("(no profile)", "")
        for n in sorted(load(self.key), key=str.casefold):
            self.box.addItem(n, n)
        self.box.setCurrentIndex(max(0, self.box.findData(name or "")))

    def _values(self) -> dict:
        v = self.form.values()
        return {p.name: v[p.name] for p in self.params}

    def _coerced(self, stored: dict) -> dict:
        """The values of a profile as the form can show them (what it does not have is as the program comes)."""
        out = {}
        for p in self.params:
            try:
                out[p.name] = p.coerce(stored.get(p.name, p.default))
            except (TypeError, ValueError, IndexError, KeyError):
                out[p.name] = p.default
        return out

    def _differs(self) -> bool:
        if self._put is None:
            return False
        now = self._values()
        return any(abs(a - b) > 1e-3 if isinstance(a, float) and isinstance(b, (int, float)) else a != b
                   for a, b in ((now[k], v) for k, v in self._put.items()))

    def _update(self) -> None:
        on = bool(self.name())
        differs = on and self._differs()
        self.changed.setVisible(differs)
        self.save_button.setEnabled(differs)
        self.delete_button.setEnabled(on)

    def _chosen(self) -> None:
        self.ctrl.settings.remember("profile:" + self.key, {"name": self.name()})
        self._update()

    def apply(self) -> None:
        """Put the chosen profile on the form."""
        stored = load(self.key).get(self.name())
        self._put = None
        if stored is not None:
            self._put = self._coerced(stored)
            self.form.set_values(self._put)
        elif self.name():                              # (deleted in another iyiCAM meanwhile)
            self._fill("")
        self._chosen()

    def _store(self, name: str) -> None:
        values = self._values()
        try:
            save(self.key, name, values)
        except OSError as exc:
            QMessageBox.warning(self, "Profile", f"The profile could not be saved:\n{exc}")
            return
        self._put = values
        self._fill(name)
        self._chosen()

    def save(self) -> None:
        if self.name():
            self._store(self.name())

    def save_new(self) -> None:
        name, ok = QInputDialog.getText(self, "Save as new profile", "Name of the profile:")
        name = " ".join(str(name).split())[:80]
        if not ok or not name:
            return
        same = next((n for n in load(self.key) if n.casefold() == name.casefold()), None)
        if same is not None:
            if QMessageBox.question(self, "Profile", f"There is a profile '{same}' already. Replace it?",
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            name = same
        self._store(name)

    def delete(self) -> None:
        name = self.name()
        if not name or QMessageBox.question(self, "Profile", f"Delete the profile '{name}'?",
                                            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            delete(self.key, name)
        except OSError as exc:
            QMessageBox.warning(self, "Profile", f"The profile could not be deleted:\n{exc}")
            return
        self._put = None
        self._fill("")
        self._chosen()
