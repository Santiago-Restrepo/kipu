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
from kipu.parsing.values import normalize_name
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


def _name_rank(statement: str | None, email: str | None) -> int:
    """0: the names agree, 1: can't tell (missing or masked), 2: different people."""
    if not statement or not email or "***" in statement:
        return 1
    s, e = normalize_name(statement), normalize_name(email)
    return 0 if s and e and (e.startswith(s) or s.startswith(e)) else 2


def _supersede(rows: list[dict], coverage: list[Coverage]) -> int:
    """Within a period a reconciled statement covers, the statement is the record.

    Each email transaction is pointed at the statement line it duplicates (same
    direction and amount, within two days; agreeing names first, then the closest
    day); one with no counterpart is still superseded, since the statement accounts
    for every peso of the period.
    """
    count = 0
    for cov in coverage:
        def covered(r: dict) -> bool:
            return (r["entity"] == cov.entity and r["account_ref"] == cov.account_ref
                    and cov.start <= r["occurred_on"] <= cov.end)

        statement_rows = [r for r in rows if r["template"].endswith(".movement") and covered(r)]
        emails = [r for r in rows if not r["template"].endswith(".movement") and not r["duplicate_of"] and covered(r)]
        pairs = []
        for i, r in enumerate(emails):
            day = date.fromisoformat(r["occurred_on"])
            for j, s in enumerate(statement_rows):
                gap = abs((date.fromisoformat(s["occurred_on"]) - day).days)
                if s["direction"] == r["direction"] and s["amount_minor"] == r["amount_minor"] and gap <= 2:
                    pairs.append((_name_rank(s["counterparty"], r["counterparty"]), gap, i, j))
        matched: dict[int, dict] = {}
        used: set[int] = set()
        # Pairs whose names agree are taken first, so a disagreeing name only wins a line nobody else claims.
        for _, _, i, j in sorted(pairs):
            if i in matched or j in used:
                continue
            matched[i] = statement_rows[j]
            used.add(j)
        for i, r in enumerate(emails):
            match = matched.get(i)
            if match:
                # The email knows the exact time and the full name; the statement may know the kind better.
                match["occurred_at"], match["occurred_on"] = r["occurred_at"], r["occurred_on"]
                if match["kind"] == "transfer":
                    match["kind"] = r["kind"]
                if _name_rank(match["counterparty"], r["counterparty"]) != 2:
                    match["counterparty"] = r["counterparty"] or match["counterparty"]
                match["counterparty_key"] = match["counterparty_key"] or r["counterparty_key"]
                match["reference"] = match["reference"] or r["reference"]
                match["internal"], match["internal_reason"] = r["internal"] or match["internal"], (
                    r["internal_reason"] or match["internal_reason"])
            r["duplicate_of"] = match["key"] if match else f"statement:{cov.source}"
            count += 1
    return count


def _own_unnamed_inflows(rows: list[dict]) -> int:
    """A statement inflow with no sender ('RECIBI POR BRE-B DE:') is your own money when another
    of your accounts sent that amount to you the same day or the day before."""
    live = [r for r in rows if r["duplicate_of"] is None]
    sent = [r for r in live if r["direction"] == "out" and r["internal_reason"] == "self"]
    used: set[str] = set()
    count = 0
    for r in live:
        if not (r["direction"] == "in" and not r["counterparty"] and not r["internal"]
                and r["template"].endswith(".movement")):
            continue
        day = date.fromisoformat(r["occurred_on"])
        match = next((s for s in sent if s["key"] not in used and s["entity"] != r["entity"]
                      and s["amount_minor"] == r["amount_minor"]
                      and 0 <= (day - date.fromisoformat(s["occurred_on"])).days <= 1), None)
        if match:
            used.add(match["key"])
            r["internal"], r["internal_reason"] = 1, "self"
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
    _own_unnamed_inflows(rows)
    stats.duplicates = _dedupe_pse(rows)
    categorize(rows, load_rules(db, country), load_trips(db))
    estimated = untracked.apply(rows, accts, untracked.load_cash_expenses(), coverage=statements.coverage)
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
