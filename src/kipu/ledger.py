"""Rebuild every derived table from stored emails, in one pass.

    emails ─┐
            ├─ rows ─ statement supersedes emails ─ PSE dedupe ─ categories ─ untracked money ─ write
    PDFs  ──┘   (+ statement balances)

Derived tables (transactions, parse_log, statement_log, statement balances) are
replaced atomically; manual/connector balances and your category rules are kept.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import date

from kipu import accounts, untracked
from kipu.categories import categorize, load_rules, load_trips
from kipu.parsing.engine import InternalRules, _dedupe_pse, parse_emails
from kipu.statements.engine import Coverage, parse_statements


@dataclass
class LedgerStats:
    messages: int = 0
    status: Counter = field(default_factory=Counter)          # emails
    statements: Counter = field(default_factory=Counter)      # PDFs
    balances: int = 0
    statement_movements: int = 0
    transactions: int = 0
    internal: int = 0
    duplicates: int = 0                                       # PSE confirmations
    superseded: int = 0                                       # emails replaced by a reconciled statement
    uncategorized: int = 0
    estimated: int = 0                                        # monthly remainders of untracked wallets


def _supersede(rows: list[dict], coverage: list[Coverage]) -> int:
    """Within a period a reconciled statement covers, the statement is the record.

    Each email transaction is pointed at the statement line it duplicates (same
    direction and amount, within two days); one with no counterpart is still
    superseded, since the statement accounts for every peso of the period.
    """
    count = 0
    for cov in coverage:
        def covered(r: dict) -> bool:
            return (r["entity"] == cov.entity and r["account_ref"] == cov.account_ref
                    and cov.start <= r["occurred_on"] <= cov.end)

        statement_rows = [r for r in rows if r["template"].endswith(".movement") and covered(r)]
        used: set[str] = set()
        for r in rows:
            if r["template"].endswith(".movement") or r["duplicate_of"] or not covered(r):
                continue
            day = date.fromisoformat(r["occurred_on"])
            match = next(
                (s for s in statement_rows
                 if s["key"] not in used and s["direction"] == r["direction"]
                 and s["amount_minor"] == r["amount_minor"]
                 and abs((date.fromisoformat(s["occurred_on"]) - day).days) <= 2),
                None,
            )
            if match:
                used.add(match["key"])
                # The email knows the exact time and kind; keep those on the statement row.
                match["occurred_at"], match["kind"] = r["occurred_at"], r["kind"]
                match["internal"], match["internal_reason"] = r["internal"] or match["internal"], (
                    r["internal_reason"] or match["internal_reason"])
            r["duplicate_of"] = match["key"] if match else f"statement:{cov.source}"
            count += 1
    return count


def rebuild_all(
    db: sqlite3.Connection, owner_names: list[str], country: str = "co", passwords: list[str] | None = None
) -> LedgerStats:
    accts = accounts.load_optional()
    receivables = [a for a in accts if a.type == "receivable"]
    rules = InternalRules(owner_names, country, receivables)
    emails = parse_emails(db, rules, country)
    statements = parse_statements(db, rules, country, passwords)
    rows = emails.rows + statements.rows

    stats = LedgerStats(
        messages=emails.messages, status=emails.status, statements=statements.status,
        balances=len(statements.balances), statement_movements=len(statements.rows),
    )
    stats.superseded = _supersede(rows, statements.coverage)
    stats.duplicates = _dedupe_pse(rows)
    categorize(rows, load_rules(db, country), load_trips(db))
    estimated = untracked.apply(rows, accts, untracked.load_cash_expenses())
    rows += estimated
    stats.estimated = len(estimated)

    live = [r for r in rows if r["duplicate_of"] is None]
    stats.transactions = len(live)
    stats.internal = sum(1 for r in live if r["internal"])
    stats.uncategorized = sum(1 for r in live if r["category"] is None)

    cols = [c for c in rows[0] if c != "key"] if rows else []
    with db:
        db.execute("DELETE FROM transactions")
        db.execute("DELETE FROM parse_log")
        db.execute("DELETE FROM statement_log")
        db.execute("DELETE FROM balance_snapshots WHERE origin = 'statement'")
        db.executemany(
            "INSERT INTO parse_log (gm_msgid, status, template, detail, parsed_at) VALUES (?, ?, ?, ?, ?)",
            emails.log,
        )
        db.executemany(
            "INSERT OR REPLACE INTO statement_log (gm_msgid, filename, status, parser, detail) VALUES (?, ?, ?, ?, ?)",
            statements.log,
        )
        db.executemany(
            """INSERT INTO balance_snapshots
               (account_ref, as_of, balance_minor, currency, origin, source, detail, recorded_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            statements.balances,
        )
        if rows:
            db.executemany(
                f"INSERT INTO transactions ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                [tuple(r[c] for c in cols) for r in rows],
            )
    return stats
