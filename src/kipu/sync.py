"""Download financial emails into the local store."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from kipu import store
from kipu.mail import message
from kipu.mail.imap import Gmail


@dataclass
class SyncResult:
    query: str
    matched: int
    new: int
    fetched: int


def build_query(senders: list[str], since: date) -> str:
    return f"from:({' OR '.join(senders)}) after:{since:%Y/%m/%d}"


def sync(
    db: sqlite3.Connection,
    gmail: Gmail,
    senders: list[str],
    since: date,
    on_progress: Callable[[int, int], None] | None = None,
) -> SyncResult:
    """Fetch every message from `senders` since `since` that is not stored yet.

    Always searches the whole window and skips known ids, so a sender added to
    the registry later still gets its full history.
    """
    query = build_query(senders, since)
    run_id = store.start_run(db, query)

    uids = gmail.search(query)
    msgids = gmail.fetch_msgids(uids)
    known = store.known_msgids(db, list(msgids.values()))
    new_uids = sorted(uid for uid, mid in msgids.items() if mid not in known)

    fetched = 0
    for batch in gmail.fetch_full(new_uids):
        with db:
            for m in batch:
                parsed = message.parse(m.raw)
                if store.insert_raw(
                    db,
                    gm_msgid=m.gm_msgid,
                    gm_thrid=m.gm_thrid,
                    labels=m.labels,
                    received_at=m.received_at,
                    raw=m.raw,
                    parsed=parsed,
                ):
                    fetched += 1
        if on_progress:
            on_progress(fetched, len(new_uids))

    store.finish_run(db, run_id, matched=len(uids), fetched=fetched)
    return SyncResult(query=query, matched=len(uids), new=len(new_uids), fetched=fetched)
