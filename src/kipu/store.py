"""Local SQLite store.

`raw_messages` is the source of truth: every financial email exactly as
received. Everything derived later (transactions, balances) is rebuilt from it
by re-running parsers, so improving a parser never needs a re-download.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from kipu.mail.message import ParsedMessage

# Append-only: each entry upgrades the schema by one version.
MIGRATIONS = [
    """
    CREATE TABLE raw_messages (
        gm_msgid     TEXT PRIMARY KEY,          -- Gmail's stable id; idempotency key
        gm_thrid     TEXT,
        message_id   TEXT,                      -- RFC 822 Message-ID
        from_addr    TEXT NOT NULL,
        from_name    TEXT,
        subject      TEXT NOT NULL,
        sent_at      TEXT,                      -- Date header, ISO 8601 UTC
        received_at  TEXT,                      -- Gmail INTERNALDATE, ISO 8601 UTC
        labels       TEXT,
        attachments  TEXT NOT NULL DEFAULT '[]',-- JSON [{filename, content_type, size}]
        size         INTEGER NOT NULL,
        raw          BLOB NOT NULL,
        fetched_at   TEXT NOT NULL
    );
    CREATE INDEX raw_messages_from ON raw_messages (from_addr, received_at);
    CREATE INDEX raw_messages_received ON raw_messages (received_at);

    CREATE TABLE sync_runs (
        id           INTEGER PRIMARY KEY,
        started_at   TEXT NOT NULL,
        finished_at  TEXT,
        query        TEXT NOT NULL,
        matched      INTEGER,
        fetched      INTEGER
    );
    """,
    """
    -- Cache of each message's body flattened to one line of text.
    CREATE TABLE message_text (
        gm_msgid TEXT PRIMARY KEY REFERENCES raw_messages (gm_msgid),
        text     TEXT NOT NULL
    );

    -- Derived: rebuilt from raw_messages on every parse.
    CREATE TABLE transactions (
        id               INTEGER PRIMARY KEY,
        gm_msgid         TEXT NOT NULL REFERENCES raw_messages (gm_msgid),
        seq              INTEGER NOT NULL DEFAULT 0,      -- nth transaction in the email
        entity           TEXT NOT NULL,
        account_ref      TEXT,                            -- as the email names it: '1234', 'credit:4321', 'nequi'
        template         TEXT NOT NULL,
        occurred_at      TEXT NOT NULL,                   -- ISO 8601, Bogotá time
        occurred_on      TEXT NOT NULL,                   -- YYYY-MM-DD, Bogotá
        direction        TEXT NOT NULL CHECK (direction IN ('in', 'out')),
        amount_minor     INTEGER NOT NULL,                -- cents, always positive
        fee_minor        INTEGER NOT NULL DEFAULT 0,
        currency         TEXT NOT NULL DEFAULT 'COP',
        kind             TEXT NOT NULL,
        counterparty     TEXT,
        counterparty_key TEXT,                            -- Bre-B key, when given
        reference        TEXT,                            -- CUS, transaction id or receipt number
        description      TEXT,
        internal         INTEGER NOT NULL DEFAULT 0,      -- moves money between your own accounts
        internal_reason  TEXT,
        duplicate_of     TEXT,                            -- '<gm_msgid>:<seq>' of the canonical row
        UNIQUE (gm_msgid, seq)
    );
    CREATE INDEX transactions_day ON transactions (occurred_on);

    CREATE TABLE parse_log (
        gm_msgid  TEXT PRIMARY KEY REFERENCES raw_messages (gm_msgid),
        status    TEXT NOT NULL CHECK (status IN ('parsed', 'ignored', 'unmatched', 'failed')),
        template  TEXT,
        detail    TEXT,
        parsed_at TEXT NOT NULL
    );
    """,
    """
    -- Balances observed at a point in time. 'statement' rows are derived from PDFs and
    -- rebuilt on every parse; 'manual' and 'connector' rows are kept forever.
    CREATE TABLE balance_snapshots (
        id            INTEGER PRIMARY KEY,
        account_ref   TEXT NOT NULL,      -- matched to an account through its refs (or its id)
        as_of         TEXT NOT NULL,      -- ISO 8601, Bogotá time
        balance_minor INTEGER NOT NULL,
        currency      TEXT NOT NULL,
        origin        TEXT NOT NULL CHECK (origin IN ('statement', 'manual', 'connector')),
        source        TEXT,               -- gm_msgid/filename, 'hapi', 'cli'
        detail        TEXT,               -- JSON with statement extras
        recorded_at   TEXT NOT NULL
    );
    CREATE INDEX balance_snapshots_ref ON balance_snapshots (account_ref, as_of);

    -- Decrypted attachment text cache (PDF parsing is slow).
    CREATE TABLE attachment_text (
        gm_msgid TEXT NOT NULL REFERENCES raw_messages (gm_msgid),
        filename TEXT NOT NULL,
        text     TEXT NOT NULL,
        PRIMARY KEY (gm_msgid, filename)
    );

    CREATE TABLE statement_log (
        gm_msgid TEXT NOT NULL,
        filename TEXT NOT NULL,
        status   TEXT NOT NULL CHECK (status IN ('parsed', 'ignored', 'unmatched', 'failed', 'locked')),
        parser   TEXT,
        detail   TEXT,
        PRIMARY KEY (gm_msgid, filename)
    );

    CREATE TABLE fx_rates (
        day    TEXT NOT NULL,             -- YYYY-MM-DD the rate is valid for
        pair   TEXT NOT NULL,             -- 'USD/COP'
        rate   TEXT NOT NULL,             -- decimal string
        source TEXT NOT NULL,
        PRIMARY KEY (day, pair)
    );
    """,
    """
    ALTER TABLE transactions ADD COLUMN category TEXT;
    ALTER TABLE transactions ADD COLUMN category_source TEXT;   -- default | user | claude | internal
    CREATE INDEX transactions_category ON transactions (category);

    -- Your categorization rules (defaults live in the registry). '' means "any".
    CREATE TABLE category_rules (
        id         INTEGER PRIMARY KEY,
        pattern    TEXT NOT NULL,               -- matched against the normalized counterparty
        category   TEXT NOT NULL,
        direction  TEXT NOT NULL DEFAULT '',    -- '' | in | out
        kind       TEXT NOT NULL DEFAULT '',
        source     TEXT NOT NULL,               -- user | claude
        created_at TEXT NOT NULL,
        UNIQUE (pattern, direction, kind)
    );
    """,
    """
    -- Trips: inside the dates, spending abroad is "Viajes" and tagged with the trip.
    CREATE TABLE trips (
        id         INTEGER PRIMARY KEY,
        name       TEXT NOT NULL UNIQUE,
        start_on   TEXT NOT NULL,               -- YYYY-MM-DD, inclusive
        end_on     TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    ALTER TABLE transactions ADD COLUMN trip TEXT;
    """,
    """
    -- Transactions outside a trip's dates that belong to it (flights, currency bought before leaving).
    -- tx_key is '<gm_msgid>:<seq>': stable across rebuilds because raw mail never changes.
    CREATE TABLE trip_items (
        trip_id INTEGER NOT NULL REFERENCES trips (id) ON DELETE CASCADE,
        tx_key  TEXT NOT NULL,
        UNIQUE (trip_id, tx_key)
    );
    """,
]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds") if dt else None


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    for i, script in enumerate(MIGRATIONS[version:], start=version + 1):
        with conn:
            conn.executescript(script)
            conn.execute(f"PRAGMA user_version = {i}")


def known_msgids(conn: sqlite3.Connection, msgids: list[str]) -> set[str]:
    known: set[str] = set()
    for i in range(0, len(msgids), 500):
        chunk = msgids[i : i + 500]
        marks = ",".join("?" * len(chunk))
        rows = conn.execute(f"SELECT gm_msgid FROM raw_messages WHERE gm_msgid IN ({marks})", chunk)
        known.update(r[0] for r in rows)
    return known


def insert_raw(
    conn: sqlite3.Connection,
    *,
    gm_msgid: str,
    gm_thrid: str | None,
    labels: str | None,
    received_at: datetime | None,
    raw: bytes,
    parsed: ParsedMessage,
) -> bool:
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO raw_messages
            (gm_msgid, gm_thrid, message_id, from_addr, from_name, subject, sent_at,
             received_at, labels, attachments, size, raw, fetched_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            gm_msgid,
            gm_thrid,
            parsed.message_id,
            parsed.from_addr,
            parsed.from_name,
            parsed.subject,
            _iso(parsed.sent_at),
            _iso(received_at),
            labels,
            json.dumps([a.__dict__ for a in parsed.attachments]),
            len(raw),
            raw,
            now(),
        ),
    )
    return cur.rowcount == 1


def start_run(conn: sqlite3.Connection, query: str) -> int:
    with conn:
        cur = conn.execute("INSERT INTO sync_runs (started_at, query) VALUES (?, ?)", (now(), query))
    return cur.lastrowid


def finish_run(conn: sqlite3.Connection, run_id: int, matched: int, fetched: int) -> None:
    with conn:
        conn.execute(
            "UPDATE sync_runs SET finished_at = ?, matched = ?, fetched = ? WHERE id = ?",
            (now(), matched, fetched, run_id),
        )
