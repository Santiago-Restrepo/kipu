"""Read-side queries shared by the CLI and the MCP server.

Defaults favor the question "where did my money go?": duplicates are always
excluded and internal movements (between your own accounts) are excluded
unless asked for.
"""

from __future__ import annotations

import sqlite3
from calendar import monthrange
from datetime import date

GROUPS = {
    "counterparty": "UPPER(COALESCE(counterparty, '?'))",
    "kind": "kind",
    "entity": "entity",
    "account": "entity || ':' || COALESCE(account_ref, '?')",
    "month": "substr(occurred_on, 1, 7)",
    "category": "COALESCE(category, 'Sin categoría')",
    "trip": "COALESCE(trip, 'Sin viaje')",
}

REIMBURSEMENTS = "Reembolsos"

# Shown alongside totals so a reader (human or LLM) knows what email cannot see.
BLIND_SPOTS = [
    "Nu: debit-card purchases and Bre-B sends are not emailed; they appear when the monthly statement arrives, so the current month is incomplete for Nu.",
    "Nequi: QR, cash and Nequi-to-Nequi payments are not emailed; each closed month they appear as one "
    "estimated 'Gastos sin detalle' row, and the current month is incomplete until it closes.",
    "Amounts are COP. Money friends pay you back only nets out once categorized as 'Reembolsos'.",
]


def period(month: str | None = None, start: str | None = None, end: str | None = None) -> tuple[str, str]:
    """Inclusive [start, end] dates as ISO strings. `month` is YYYY-MM."""
    if month:
        y, m = (int(x) for x in month.split("-"))
        return date(y, m, 1).isoformat(), date(y, m, monthrange(y, m)[1]).isoformat()
    return start or "0000-01-01", end or "9999-12-31"


def _where(
    start: str, end: str, *, entity=None, kind=None, direction=None, search=None, include_internal=False,
    category=None, trip=None,
) -> tuple[str, list]:
    sql = ["duplicate_of IS NULL", "occurred_on BETWEEN ? AND ?"]
    args: list = [start, end]
    if not include_internal:
        sql.append("internal = 0")
    if entity:
        sql.append("entity = ?")
        args.append(entity)
    if kind:
        sql.append("kind = ?")
        args.append(kind)
    if direction:
        sql.append("direction = ?")
        args.append(direction)
    if category:
        if category == "Sin categoría":
            sql.append("category IS NULL")
        else:
            sql.append("category = ?")
            args.append(category)
    if trip:
        sql.append("trip = ?")
        args.append(trip)
    if search:
        sql.append("(counterparty LIKE ? OR description LIKE ? OR counterparty_key LIKE ?)")
        args += [f"%{search}%"] * 3
    return " AND ".join(sql), args


def list_transactions(
    db: sqlite3.Connection,
    *,
    start: str,
    end: str,
    entity: str | None = None,
    kind: str | None = None,
    direction: str | None = None,
    search: str | None = None,
    category: str | None = None,
    trip: str | None = None,
    include_internal: bool = False,
    limit: int = 50,
) -> list[dict]:
    where, args = _where(
        start, end, entity=entity, kind=kind, direction=direction, search=search, include_internal=include_internal,
        category=category, trip=trip,
    )
    rows = db.execute(
        f"""
        SELECT occurred_at, entity, account_ref, kind, direction, amount_minor, fee_minor, currency,
               counterparty, counterparty_key, reference, description, internal_reason, category, trip
        FROM transactions WHERE {where}
        ORDER BY occurred_at DESC LIMIT ?
        """,
        [*args, limit],
    )
    return [
        {
            "when": r["occurred_at"],
            "entity": r["entity"],
            "account": r["account_ref"],
            "kind": r["kind"],
            "direction": r["direction"],
            "amount": r["amount_minor"] / 100,
            **({"fee": r["fee_minor"] / 100} if r["fee_minor"] else {}),
            "currency": r["currency"],
            "counterparty": r["counterparty"],
            "category": r["category"],
            **({"trip": r["trip"]} if r["trip"] else {}),
            **({"key": r["counterparty_key"]} if r["counterparty_key"] else {}),
            **({"reference": r["reference"]} if r["reference"] else {}),
            **({"description": r["description"]} if r["description"] else {}),
            **({"internal": r["internal_reason"]} if r["internal_reason"] else {}),
        }
        for r in rows
    ]


def summary(
    db: sqlite3.Connection,
    *,
    start: str,
    end: str,
    group_by: str = "counterparty",
    direction: str = "out",
    entity: str | None = None,
    kind: str | None = None,
    category: str | None = None,
    include_internal: bool = False,
    top: int = 15,
) -> dict:
    if group_by not in GROUPS:
        raise ValueError(f"group_by must be one of {sorted(GROUPS)}")
    where, args = _where(start, end, entity=entity, kind=kind, direction=direction, include_internal=include_internal,
                         category=category)
    total = db.execute(
        f"SELECT COUNT(*) n, COALESCE(SUM(amount_minor), 0) t, COALESCE(SUM(fee_minor), 0) f FROM transactions WHERE {where}",
        args,
    ).fetchone()
    expr = GROUPS[group_by]
    # SQLite's UPPER is ASCII-only; group case-insensitively but show a real spelling.
    label = "MAX(COALESCE(counterparty, '?'))" if group_by == "counterparty" else expr
    rows = db.execute(
        f"""
        SELECT {label} AS k, COUNT(*) n, SUM(amount_minor) t FROM transactions WHERE {where}
        GROUP BY {expr} ORDER BY t DESC LIMIT ?
        """,
        [*args, top],
    ).fetchall()
    grand = total["t"] or 1
    extra = {}
    if direction == "out" and not (entity or kind or category):
        r_where, r_args = _where(start, end, direction="in", category=REIMBURSEMENTS)
        reimbursed = db.execute(f"SELECT COALESCE(SUM(amount_minor), 0) FROM transactions WHERE {r_where}",
                                r_args).fetchone()[0]
        extra = {"reimbursed": reimbursed / 100, "net_of_reimbursements": (total["t"] - reimbursed) / 100}
    return {
        "period": {"start": start, "end": end},
        "direction": direction,
        "currency": "COP",
        "count": total["n"],
        "total": total["t"] / 100,
        "fees": total["f"] / 100,
        **extra,
        "groups": [
            {group_by: r["k"], "count": r["n"], "total": r["t"] / 100, "share": round(r["t"] / grand, 4)}
            for r in rows
        ],
        "excludes": "internal transfers between your own accounts and duplicate confirmations"
        if not include_internal
        else "duplicate confirmations",
        "blind_spots": BLIND_SPOTS,
    }


def cashflow(db: sqlite3.Connection, *, start: str, end: str) -> list[dict]:
    """Per month: money in and out, excluding internal movements."""
    where, args = _where(start, end)
    rows = db.execute(
        f"""
        SELECT substr(occurred_on, 1, 7) month,
               SUM(CASE WHEN direction = 'in' AND COALESCE(category, '') != 'Reembolsos'
                        THEN amount_minor ELSE 0 END) inflow,
               SUM(CASE WHEN direction = 'in' AND category = 'Reembolsos' THEN amount_minor ELSE 0 END) reimbursed,
               SUM(CASE WHEN direction = 'out' THEN amount_minor + fee_minor ELSE 0 END) outflow
        FROM transactions WHERE {where}
        GROUP BY month ORDER BY month
        """,
        args,
    )
    return [
        {
            "month": r["month"],
            "in": r["inflow"] / 100,                                  # income, reimbursements excluded
            "out": (r["outflow"] - r["reimbursed"]) / 100,            # spending net of reimbursements
            "reimbursed": r["reimbursed"] / 100,
            "net": (r["inflow"] + r["reimbursed"] - r["outflow"]) / 100,
        }
        for r in rows
    ]


def coverage(db: sqlite3.Connection) -> dict:
    """How much of the stored email became data, and how fresh it is."""
    status = dict(db.execute("SELECT status, COUNT(*) FROM parse_log GROUP BY status").fetchall())
    last_sync = db.execute("SELECT MAX(finished_at) FROM sync_runs").fetchone()[0]
    latest = {
        r[0]: r[1]
        for r in db.execute(
            "SELECT entity, MAX(occurred_at) FROM transactions WHERE duplicate_of IS NULL GROUP BY entity"
        )
    }
    return {"emails": status, "last_sync": last_sync, "latest_transaction_by_entity": latest}
