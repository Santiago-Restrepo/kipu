"""Phase 4: Kipu installable by others (cross-platform secrets, guided init)."""

import keyring
import pytest
from keyring.backend import KeyringBackend

from kipu import secrets


class MemoryKeyring(KeyringBackend):
    priority = 1

    def __init__(self):
        self.items = {}

    def get_password(self, service, username):
        return self.items.get((service, username))

    def set_password(self, service, username, password):
        self.items[(service, username)] = password

    def delete_password(self, service, username):
        self.items.pop((service, username), None)


@pytest.fixture
def store(monkeypatch):
    """Windows/Linux path: secrets go through `keyring` (an in-memory backend here)."""
    previous = keyring.get_keyring()
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    monkeypatch.setattr(secrets, "_macos", lambda: False)
    yield backend
    keyring.set_keyring(previous)


def test_keyring_roundtrip_strips_app_password_spaces(store, monkeypatch):
    typed = iter(["abcd efgh ijkl mnop", "abcd efgh ijkl mnop"])
    monkeypatch.setattr(secrets.getpass, "getpass", lambda prompt: next(typed))
    secrets.prompt_and_store(secrets.IMAP_SERVICE, "ana@example.com", "Gmail app password")
    assert secrets.get_password(secrets.IMAP_SERVICE, "ana@example.com") == "abcdefghijklmnop"
    assert secrets.has_password(secrets.IMAP_SERVICE, "ana@example.com")


def test_mismatched_entries_store_nothing(store, monkeypatch):
    typed = iter(["12345678", "1234567"])
    monkeypatch.setattr(secrets.getpass, "getpass", lambda prompt: next(typed))
    with pytest.raises(secrets.SecretStoreError):
        secrets.prompt_and_store(secrets.PDF_SERVICE, secrets.PDF_ACCOUNT, "Statement password")
    assert store.items == {}


def test_missing_secret_says_how_to_store_it(store):
    with pytest.raises(secrets.SecretNotFound, match="kipu secret pdf"):
        secrets.get_password(secrets.PDF_SERVICE, secrets.PDF_ACCOUNT)
    assert not secrets.has_password(secrets.IMAP_SERVICE, "ana@example.com")


def test_accounts_example_ships_with_the_package():
    from importlib.resources import files

    text = (files("kipu") / "accounts.example.toml").read_text()
    assert "[[account]]" in text and "receivable" in text
