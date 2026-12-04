"""End-to-end refresh: download new emails, then rebuild derived data."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta

from kipu import config, registry, secrets, store
from kipu.mail.imap import Gmail
from kipu.parsing.engine import rebuild
from kipu.sync import sync

DEFAULT_BACKFILL_DAYS = 365


def sync_and_parse(
    since: date | None = None, on_progress: Callable[[int, int], None] | None = None
) -> dict:
    cfg = config.load()
    since = since or date.today() - timedelta(days=DEFAULT_BACKFILL_DAYS)
    password = secrets.get_password(cfg.keychain_service, cfg.email)
    db = store.connect(config.db_path())
    try:
        with Gmail(cfg.email, password) as gmail:
            result = sync(db, gmail, registry.tracked_senders(cfg.country), since, on_progress)
        stats = rebuild(db, cfg.owner_names, cfg.country)
    finally:
        db.close()
    return {
        "since": since.isoformat(),
        "matched": result.matched,
        "downloaded": result.fetched,
        "transactions": stats.transactions,
        "emails": dict(stats.status),
        "statements": dict(stats.statements),
        "statement_balances": stats.balances,
        "uncategorized": stats.uncategorized,
    }
