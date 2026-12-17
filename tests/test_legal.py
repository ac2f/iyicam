"""The licence and disclaimer: both languages, kept in the package, asked once."""
from iyicam import legal


def test_both_languages_say_the_machine_is_the_users_and_limit_liability():
    tr, en = legal.notice("tr"), legal.notice("en")
    assert "G-kodu bir makineyi doğrudan hareket ettirir" in tr
    assert "olduğu gibi" in tr and "Kast ve ağır kusur" in tr
    assert "G-code moves a machine directly" in en and '"as is"' in en
    assert legal.notice("de") == tr                     # (a language without its own text: Turkish)
    assert "[ŞEHİR]" in legal.unfilled(tr)


def test_asked_once_then_kept(monkeypatch):
    import pytest
    pytest.importorskip("PySide6")
    from iyicam.gui import legal_dialog as L

    class S:
        legal_accepted = 0
        saved = 0

        def save(self):
            self.saved += 1

    s = S()
    asked = []
    monkeypatch.setattr(L.LegalDialog, "__init__", lambda self, parent=None: asked.append(1))
    monkeypatch.setattr(L.LegalDialog, "exec", lambda self: L.QDialog.DialogCode.Rejected)
    assert L.ensure_accepted(s) is False and s.legal_accepted == 0
    monkeypatch.setattr(L.LegalDialog, "exec", lambda self: L.QDialog.DialogCode.Accepted)
    assert L.ensure_accepted(s) is True and s.legal_accepted == legal.LEGAL_VERSION and s.saved == 1
    assert L.ensure_accepted(s) is True and len(asked) == 2      # (accepted: not asked again)
