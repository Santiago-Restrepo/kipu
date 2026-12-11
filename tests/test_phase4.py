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


def _rows(db, rows):
    """rows: (day YYYY-MM-DD, direction, amount COP, category, counterparty)"""
    for i, (day, direction, amount, category, counterparty) in enumerate(rows):
        db.execute("INSERT INTO raw_messages (gm_msgid, from_addr, subject, size, raw, fetched_at) "
                   "VALUES (?, 'x@y', 's', 1, x'00', 'now')", (f"m{i}",))
        db.execute(
            """INSERT INTO transactions (gm_msgid, entity, template, occurred_at, occurred_on, direction,
                                         amount_minor, fee_minor, kind, category, counterparty)
               VALUES (?, 'nu', 't', ?, ?, ?, ?, 0, 'purchase', ?, ?)""",
            (f"m{i}", f"{day}T10:00:00-05:00", day, direction, amount * 100, category, counterparty),
        )


def test_compare_month_against_previous_average(tmp_path):
    from kipu import queries, store

    db = store.connect(tmp_path / "k.db")
    rows = [("2026-06-15", "out", 999999, "Mercado", "PARTIAL MONTH")]   # data starts mid-June: left out
    for m in ("07", "08", "09", "10"):
        rows += [(f"2026-{m}-01", "in", 4000000, "Salario", "ACME SAS"),
                 (f"2026-{m}-05", "out", 400000, "Mercado", "EXITO"),
                 (f"2026-{m}-07", "out", 40000, "Suscripciones", "STREAMFLIX")]
    rows += [("2026-07-20", "out", 200000, "Restaurantes y cafés", "EURO MURANO")]
    rows += [("2026-11-01", "in", 4000000, "Salario", "ACME SAS"),
             ("2026-11-05", "out", 600000, "Mercado", "EXITO"),
             ("2026-11-07", "out", 70000, "Suscripciones", "STREAMFLIX"),
             ("2026-11-09", "out", 300000, "Tecnología", "TIENDA NUEVA")]
    _rows(db, rows)

    r = queries.compare_month(db, "2026-11", months=6)
    assert r["baseline_months"] == ["2026-07", "2026-08", "2026-09", "2026-10"]
    assert r["cashflow"]["this_month"]["out"] == 970000
    assert r["cashflow"]["average"]["out"] == 490000          # (4 * 440000 + 200000) / 4
    assert r["cashflow"]["this_month"]["savings_rate"] == round(3030000 / 4000000, 4)

    cats = {c["category"]: c for c in r["categories"]}
    assert [c["category"] for c in r["categories"]][:2] == ["Tecnología", "Mercado"]   # biggest change first
    assert (cats["Mercado"]["average"], cats["Mercado"]["change"], cats["Mercado"]["change_pct"]) == (400000, 200000, 0.5)
    assert cats["Tecnología"]["change_pct"] is None                                    # new category
    assert cats["Restaurantes y cafés"] == {"category": "Restaurantes y cafés", "this_month": 0, "average": 50000,
                                            "change": -50000, "change_pct": -1.0, "months_with_spending": 1}
    assert r["new_counterparties"] == [{"counterparty": "TIENDA NUEVA", "this_month": 300000}]
    assert [c["counterparty"] for c in r["recurring_up"]] == ["EXITO", "STREAMFLIX"]


def test_compare_month_needs_history(tmp_path):
    from kipu import queries, store

    db = store.connect(tmp_path / "k.db")
    _rows(db, [("2026-11-01", "out", 1000, "Mercado", "EXITO")])
    with pytest.raises(ValueError, match="No complete month"):
        queries.compare_month(db, "2026-11")
    assert queries.last_closed_month(__import__("datetime").date(2026, 1, 15)) == "2025-12"


def test_init_points_to_ai_assistants(tmp_path, monkeypatch):
    from kipu import cli

    monkeypatch.setenv("KIPU_HOME", str(tmp_path))
    text = cli._next_steps("accounts.example.toml")
    assert "claude mcp add kipu --scope user -- kipu mcp" in text
    assert "agy mcp add kipu kipu mcp" in text
    assert "argument mcp" in text and "accounts.example.toml" in text
