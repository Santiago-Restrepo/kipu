"""Read PDF statements in stored emails: balances, plus movements where the statement lists them."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from dataclasses import dataclass, field

from kipu import registry, secrets, store
from kipu.parsing.engine import InternalRules, tx_row
from kipu.statements import parsers
from kipu.statements.parsers import StatementMismatch
from kipu.statements.pdf import Locked, cached_text, pdf_attachments

STATEMENT_SEQ_BASE = 1000  # keeps statement movements apart from the email's own transactions


@dataclass
class Coverage:
    """A statement that accounts for every movement of an account over a period."""
    entity: str
    account_ref: str
    start: str
    end: str
    source: str


@dataclass
class StatementOutput:
    balances: list[tuple] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)
    log: list[tuple] = field(default_factory=list)
    status: Counter = field(default_factory=Counter)
    coverage: list[Coverage] = field(default_factory=list)


class _Passwords:
    """Password lookup deferred until a PDF actually needs decrypting."""

    def __init__(self, given: list[str] | None):
        self._value = given

    def get(self) -> list[str]:
        if self._value is None:
            try:
                self._value = [secrets.get_password(secrets.PDF_SERVICE, secrets.PDF_ACCOUNT)]
            except secrets.SecretNotFound:
                self._value = []
        return self._value


def parse_statements(
    db: sqlite3.Connection, rules: InternalRules, country: str = "co", passwords: list[str] | None = None
) -> StatementOutput:
    pw = _Passwords(passwords)
    out = StatementOutput()
    seen_balances: set[tuple[str, str]] = set()
    seen_periods: set[tuple[str, str, str]] = set()

    rows = db.execute(
        "SELECT gm_msgid, from_addr, raw FROM raw_messages WHERE attachments LIKE '%pdf%' ORDER BY received_at"
    ).fetchall()
    for row in rows:
        entity = registry.entity_for(row["from_addr"], country)
        entity_key = entity.key if entity else ""
        for att in pdf_attachments(row["raw"], row["gm_msgid"]):
            found = parsers.find(entity_key, att.filename)
            parser, detail = None, None
            if found is None:
                status = "unmatched"
            elif found[0].parse is None:
                status, parser, detail = "ignored", found[0].name, found[0].reason
            else:
                p, fmatch = found
                parser = f"{p.entity}.{p.name}"
                try:
                    text = cached_text(db, att, pw.get())
                    results = p.parse(text, fmatch)
                    status = "parsed"
                except Locked:
                    status, detail = "locked", "no stored password opened it (kipu secret pdf)"
                    results = []
                except (StatementMismatch, ValueError) as e:
                    status, detail = "failed", str(e)
                    results = []
                for b in results:
                    as_of = b.as_of.isoformat(timespec="seconds")
                    # The same statement is often attached to several emails: keep one copy.
                    if (b.account_ref, as_of) in seen_balances:
                        continue
                    seen_balances.add((b.account_ref, as_of))
                    out.balances.append((
                        b.account_ref, as_of, int(b.balance * 100), b.currency, "statement",
                        f"{att.gm_msgid}/{att.filename}",
                        json.dumps(b.detail, ensure_ascii=False) if b.detail else None, store.now(),
                    ))
                    if not b.movements or not b.period_start:
                        continue
                    period = (b.movements_account, b.period_start.isoformat(), b.period_end.isoformat())
                    if period in seen_periods:
                        continue
                    seen_periods.add(period)
                    if not b.reconciled:
                        # A partial list would double count against emails; use the balance only.
                        detail = "movements do not reconcile with the balances; using emails for the period"
                        continue
                    for i, tx in enumerate(b.movements):
                        out.rows.append(tx_row(att.gm_msgid, STATEMENT_SEQ_BASE + i, entity_key,
                                               f"{parser}.movement", tx, rules))
                    out.coverage.append(Coverage(entity_key, b.movements_account, *period[1:], att.filename))
            out.status[status] += 1
            out.log.append((att.gm_msgid, att.filename, status, parser, detail))
    return out
