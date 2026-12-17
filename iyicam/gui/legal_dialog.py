"""The licence and disclaimer, asked once when the program first opens (:func:`ensure_accepted`)."""
from __future__ import annotations

from PySide6.QtWidgets import QCheckBox, QDialog, QDialogButtonBox, QLabel, QPlainTextEdit, QVBoxLayout

from .. import i18n
from ..legal import LEGAL_VERSION, notice


class LegalDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Licence and disclaimer")
        self.resize(720, 620)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("G-code moves a machine: check every program in the preview before you run it."))
        text = QPlainTextEdit(notice(i18n.language()))
        text.setReadOnly(True)
        lay.addWidget(text, 1)
        self.agree = QCheckBox("I have read the licence and disclaimer and I accept them")
        lay.addWidget(self.agree)
        box = QDialogButtonBox()
        self.ok = box.addButton("I accept", QDialogButtonBox.ButtonRole.AcceptRole)
        box.addButton("Quit", QDialogButtonBox.ButtonRole.RejectRole)
        self.ok.setEnabled(False)
        self.agree.toggled.connect(self.ok.setEnabled)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay.addWidget(box)


def ensure_accepted(settings, parent=None) -> bool:
    """True when the current version was accepted (now or before); the answer is kept in the settings."""
    if getattr(settings, "legal_accepted", 0) >= LEGAL_VERSION:
        return True
    if LegalDialog(parent).exec() != QDialog.DialogCode.Accepted:
        return False
    settings.legal_accepted = LEGAL_VERSION
    settings.save()
    return True
