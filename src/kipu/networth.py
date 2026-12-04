"""Net worth: latest balance per account, rolled forward with emailed flows where they are complete.

Each position says how much to trust it:

    verified   a statement, connector or manual balance, recent, nothing applied on top
    estimated  last balance + movements seen in email since (track_flows accounts)
    stale      last balance is older than the account's max_age_days
    unknown    no balance recorded yet
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from kipu import fx, store
from kipu.accounts import Account
from kipu.parsing.values import BOGOTA


@dataclass
class Position:
    account: Account
    status: str
    balance: Decimal | None = None          # in account currency; debt is positive for liabilities
    as_of: str | None = None                # when the anchoring balance was observed
    origin: str | None = None
    anchor: Decimal | None = None
    flows: Decimal = Decimal(0)
    flow_count: int = 0
    age_days: int | None = None
    balance_cop: Decimal | None = None

    def to_dict(self) -> dict:
        a = self.account
        d = {
            "account": a.id,
            "name": a.name,
            "entity": a.entity,
            "type": a.type,
            "currency": a.currency,
            "status": self.status,
            "balance": float(self.balance) if self.balance is not None else None,
            "balance_cop": float(self.balance_cop) if self.balance_cop is not None else None,
            "as_of": self.as_of,
            "source": self.origin,
            "age_days": self.age_days,
        }
        if self.flow_count:
            d["anchor_balance"] = float(self.anchor)
            d["flows_since_anchor"] = {"net": float(self.flows), "count": self.flow_count}
        if a.liability:
            d["liability"] = True
        return d


def latest_snapshot(db: sqlite3.Connection, account: Account, before: str | None = None) -> sqlite3.Row | None:
    refs = account.all_refs
    sql = f"SELECT * FROM balance_snapshots WHERE account_ref IN ({','.join('?' * len(refs))})"
    args: list = list(refs)
    if before:
        sql += " AND as_of <= ?"
        args.append(before)
    # On ties, prefer statements and connectors over hand-typed numbers.
    sql += " ORDER BY as_of DESC, CASE origin WHEN 'statement' THEN 0 WHEN 'connector' THEN 1 ELSE 2 END LIMIT 1"
    return db.execute(sql, args).fetchone()


def flows_since(db: sqlite3.Connection, account: Account, since: str) -> tuple[Decimal, int]:
    """Net change from emailed transactions after `since` (internal ones included: they move real money)."""
    refs = account.refs
    if not refs:
        return Decimal(0), 0
    row = db.execute(
        f"""
        SELECT COUNT(*) n,
               COALESCE(SUM(CASE WHEN direction = 'in' THEN amount_minor ELSE -amount_minor - fee_minor END), 0) net
        FROM transactions
        WHERE duplicate_of IS NULL AND entity = ? AND account_ref IN ({','.join('?' * len(refs))})
          AND occurred_at > ?
        """,
        [account.entity, *refs, since],
    ).fetchone()
    net = Decimal(row["net"]) / 100
    # For a credit card or loan, spending raises the debt and payments lower it.
    return (-net if account.liability else net), row["n"]


def inbound_since(db: sqlite3.Connection, account: Account, since: str) -> tuple[Decimal, int]:
    """Money your other accounts sent to this one (by internal reason) after `since`."""
    reasons = account.receives_from
    if not reasons:
        return Decimal(0), 0
    row = db.execute(
        f"""SELECT COUNT(*) n, COALESCE(SUM(amount_minor), 0) total FROM transactions
            WHERE duplicate_of IS NULL AND direction = 'out' AND entity != ?
              AND internal_reason IN ({','.join('?' * len(reasons))}) AND occurred_at > ?""",
        [account.entity, *reasons, since],
    ).fetchone()
    return Decimal(row["total"]) / 100, row["n"]


def loan_flows_since(db: sqlite3.Connection, account: Account, since: str) -> tuple[Decimal, int]:
    """Receivables: lending more raises what you are owed; repayments lower it."""
    row = db.execute(
        """SELECT COUNT(*) n,
                  COALESCE(SUM(CASE WHEN direction = 'out' THEN amount_minor ELSE -amount_minor END), 0) net
           FROM transactions WHERE duplicate_of IS NULL AND internal_reason = ? AND occurred_at > ?""",
        (account.loan_reason, since),
    ).fetchone()
    return Decimal(row["net"]) / 100, row["n"]


def position(db: sqlite3.Connection, account: Account, now: datetime | None = None) -> Position:
    now = now or datetime.now(BOGOTA)
    snap = latest_snapshot(db, account)
    if snap is None:
        return Position(account, "unknown")
    anchor = Decimal(snap["balance_minor"]) / 100
    as_of = datetime.fromisoformat(snap["as_of"])
    age = (now - as_of).days
    p = Position(account, "verified", anchor, snap["as_of"], snap["origin"], anchor=anchor, age_days=age)
    if account.track_flows:
        p.flows, p.flow_count = flows_since(db, account, snap["as_of"])
    if account.receives_from:
        inbound, n = inbound_since(db, account, snap["as_of"])
        p.flows, p.flow_count = p.flows + inbound, p.flow_count + n
    if account.type == "receivable":
        lent, n = loan_flows_since(db, account, snap["as_of"])
        p.flows, p.flow_count = p.flows + lent, p.flow_count + n
    p.balance = anchor + p.flows
    if p.flow_count:
        p.status = "estimated"
    if age > account.max_age_days:
        p.status = "stale"
    return p


def net_worth(db: sqlite3.Connection, accounts: list[Account], refresh_fx: bool = True) -> dict:
    rate = fx.usd_cop(db, refresh=refresh_fx)
    positions = [position(db, a) for a in accounts]
    total = Decimal(0)
    missing = []
    for p in positions:
        if p.balance is None:
            missing.append(p.account.id)
            continue
        if p.account.currency == "COP":
            p.balance_cop = p.balance
        elif p.account.currency == "USD" and rate:
            p.balance_cop = (p.balance * rate[0]).quantize(Decimal("1"))
        else:
            missing.append(p.account.id)
            continue
        total += -p.balance_cop if p.account.liability else p.balance_cop

    by_status: dict[str, Decimal] = {}
    for p in positions:
        if p.balance_cop is not None:
            by_status[p.status] = by_status.get(p.status, Decimal(0)) + p.balance_cop
    return {
        "total_cop": float(total),
        "as_of": datetime.now(BOGOTA).isoformat(timespec="seconds"),
        "fx": {"USD/COP": float(rate[0]), "day": rate[1], "source": "TRM"} if rate else None,
        "by_status_cop": {k: float(v) for k, v in by_status.items()},
        "positions": [p.to_dict() for p in positions],
        "missing": missing,
    }


def record(
    db: sqlite3.Connection,
    account: Account,
    amount: Decimal,
    *,
    as_of: datetime | None = None,
    currency: str | None = None,
    origin: str = "manual",
    source: str | None = None,
    detail: dict | None = None,
) -> None:
    as_of = (as_of or datetime.now(BOGOTA)).astimezone(BOGOTA)
    with db:
        db.execute(
            """INSERT INTO balance_snapshots (account_ref, as_of, balance_minor, currency, origin, source, detail, recorded_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                account.id,
                as_of.isoformat(timespec="seconds"),
                int((amount * 100).to_integral_value()),
                currency or account.currency,
                origin,
                source,
                json.dumps(detail, ensure_ascii=False) if detail else None,
                store.now(),
            ),
        )


def history(db: sqlite3.Connection, account: Account, limit: int = 24) -> list[dict]:
    refs = account.all_refs
    rows = db.execute(
        f"""SELECT as_of, balance_minor, currency, origin, source FROM balance_snapshots
            WHERE account_ref IN ({','.join('?' * len(refs))}) ORDER BY as_of DESC LIMIT ?""",
        [*refs, limit],
    )
    return [
        {"as_of": r["as_of"], "balance": r["balance_minor"] / 100, "currency": r["currency"],
         "origin": r["origin"], "source": r["source"]}
        for r in rows
    ]
