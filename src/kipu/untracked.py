"""Money that leaves where no email can see it.

Two declarations in accounts.toml cover it:

    [[account]]
    id = "nequi"
    ...
    untracked_outflows = true    # QR, cash withdrawals and Nequi-to-Nequi are not emailed

    [[cash_expense]]             # a transfer to yourself that is really a payment in cash
    name = "Arriendo"
    category = "Vivienda"
    min = 1800000
    max = 2100000
    via = "nequi"                # optional: the wallet the cash leaves from

- A cash expense turns an own transfer of that size into spending, unless the money
  visibly landed in another of your accounts (then it was a real internal move).
  When a statement shows the money leaving `via` (an ATM withdrawal or a transfer
  of that size within a week), that outflow is the expense and the transfer that
  funded it stays internal.
- An untracked-outflow account is assumed to hold little: whatever entered it in a
  month and was not seen leaving was spent. Each closed month gets one estimated
  row for that remainder ("Gastos sin detalle"). The current month waits until it
  closes, since the money may still be in the account. A month a reconciled
  statement covers needs no estimate: every movement is known.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from kipu import accounts
from kipu.parsing.values import BOGOTA

UNDETAILED = "Gastos sin detalle"
SELF = "self"
SYNTHETIC_SEQ = 3000


@dataclass(frozen=True)
class CashExpense:
    name: str
    category: str
    min: int          # minor units
    max: int
    via: str | None = None


def load_cash_expenses() -> list[CashExpense]:
    p = accounts.path()
    if not p.exists():
        return []
    specs = tomllib.loads(p.read_text()).get("cash_expense", [])
    return [
        CashExpense(s["name"], s["category"], int(Decimal(str(s["min"])) * 100), int(Decimal(str(s["max"])) * 100),
                    s.get("via"))
        for s in specs
    ]


def _day(r: dict) -> date:
    return date.fromisoformat(r["occurred_on"])


def apply_cash_expenses(rows: list[dict], expenses: list[CashExpense], entity_of: dict[str, str]) -> set[str]:
    """Reclassify matching own transfers as spending. Returns keys of the receiving rows to leave out
    of the wallet's remainder (that money is already counted)."""
    live = [r for r in rows if r["duplicate_of"] is None]
    landed = [r for r in live if r["direction"] == "in" and r["internal_reason"] == SELF]
    earmarked: set[str] = set()
    for exp in expenses:
        via_entity = entity_of.get(exp.via) if exp.via else None
        # Where a statement shows the money leaving `via` (an ATM withdrawal, or a transfer to whoever
        # is paid), that outflow is the expense: it takes the expense's category unless you gave it one.
        paid_out = [r for r in live if r["direction"] == "out" and r["entity"] == via_entity and not r["internal"]
                    and r.get("kind") in ("cash_withdrawal", "transfer") and exp.min <= r["amount_minor"] <= exp.max]
        for w in paid_out:
            if w.get("category_source") != "user":
                w.update(category=exp.category, category_source="cash_expense", description=exp.name)
        for r in live:
            if not (r["direction"] == "out" and r["internal_reason"] == SELF and exp.min <= r["amount_minor"] <= exp.max):
                continue
            match = next((m for m in landed if m["amount_minor"] == r["amount_minor"]
                          and m["key"] not in earmarked and abs((_day(m) - _day(r)).days) <= 1), None)
            if match and match["entity"] != via_entity:
                continue  # it landed in a tracked account: a genuine move between your accounts
            if match and any(0 <= (_day(w) - _day(r)).days <= 7 for w in paid_out):
                continue  # the money left `via` where we can see it: that is the expense, this only funded it
            if match:
                earmarked.add(match["key"])
            r.update(internal=0, internal_reason=None, category=exp.category, category_source="cash_expense",
                     description=exp.name)
    return earmarked


def _month_end(month: str) -> date:
    y, m = (int(x) for x in month.split("-"))
    first_next = date(y + (m == 12), m % 12 + 1, 1)
    return first_next - timedelta(days=1)


def undetailed_rows(rows: list[dict], account: accounts.Account, earmarked: set[str], today: date,
                    covered: set[str] = frozenset()) -> list[dict]:
    """One estimated outflow per closed month: what entered the account and was not seen leaving.
    `covered` months (YYYY-MM) have a reconciled statement and need no estimate."""
    mine = sorted((r for r in rows if r["duplicate_of"] is None and r["entity"] == account.entity),
                  key=lambda r: r["occurred_at"])
    months: dict[str, list[dict]] = {}
    for r in mine:
        months.setdefault(r["occurred_on"][:7], []).append(r)
    out, carry = [], 0
    for month in sorted(months):
        if month >= today.strftime("%Y-%m"):
            break
        if month in covered:
            carry = 0
            continue
        group = months[month]
        inflow = sum(r["amount_minor"] for r in group if r["direction"] == "in" and r["key"] not in earmarked)
        outflow = sum(r["amount_minor"] + r["fee_minor"] for r in group if r["direction"] == "out")
        # A negative month was paid from money that arrived unseen; don't let it eat the next one.
        carry = max(carry + inflow - outflow, 0)
        if carry == 0:
            continue
        anchor = group[-1]
        when = datetime.combine(_month_end(month), time(23, 59), BOGOTA)
        out.append({
            "key": f"{anchor['gm_msgid']}:{SYNTHETIC_SEQ}", "gm_msgid": anchor["gm_msgid"], "seq": SYNTHETIC_SEQ,
            "entity": account.entity, "account_ref": account.refs[0] if account.refs else account.id,
            "template": f"untracked.{account.id}", "occurred_at": when.isoformat(timespec="seconds"),
            "occurred_on": when.date().isoformat(), "direction": "out", "amount_minor": carry, "fee_minor": 0,
            "currency": account.currency, "kind": "untracked",
            "counterparty": f"{account.name}: cash, QR and other unemailed payments", "counterparty_key": None,
            "reference": None, "description": "Estimated: came in and was not seen leaving", "internal": 0,
            "internal_reason": None, "duplicate_of": None, "category": UNDETAILED, "category_source": "inferred", "trip": None,
        })
        carry = 0
    return out


def _covered_months(coverage: list, entity: str) -> set[str]:
    """Months a reconciled statement covers from their first to their last day."""
    months = set()
    for c in coverage:
        start, end = date.fromisoformat(c.start), date.fromisoformat(c.end)
        if c.entity == entity and start.day == 1 and end == _month_end(c.end[:7]) and c.start[:7] == c.end[:7]:
            months.add(c.start[:7])
    return months


def apply(rows: list[dict], accts: list[accounts.Account], expenses: list[CashExpense],
          today: date | None = None, coverage: list | None = None) -> list[dict]:
    """Mutates rows for cash expenses and returns the estimated rows to add."""
    today = today or datetime.now(BOGOTA).date()
    earmarked = apply_cash_expenses(rows, expenses, {a.id: a.entity for a in accts})
    extra = []
    for a in accts:
        if a.untracked_outflows:
            extra += undetailed_rows(rows, a, earmarked, today, _covered_months(coverage or [], a.entity))
    return extra
