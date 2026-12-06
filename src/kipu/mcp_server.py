"""Kipu MCP server (stdio). Read-only over the local database, plus `sync_now`."""

from __future__ import annotations

import functools
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from kipu import accounts, categories, config, networth, queries, store

INSTRUCTIONS = """\
Kipu is the user's local personal-finance ledger, built from their Colombian bank
emails (Lulo Bank, Nequi, Nu, Bancolombia, PSE). Amounts are COP.

- "Internal" transactions move money between the user's own accounts (their own
  name, or one of their banks/funds as counterparty: paying their own credit card,
  contributing to their pension fund). They are excluded by default so totals
  reflect real income and spending.
- Some movements never reach email (see `blind_spots` in summaries); say so when
  it matters instead of presenting totals as complete.
- Net worth: `get_net_worth`. Each account carries a status (verified / estimated /
  stale / unknown); mention stale or unknown accounts rather than hiding them.
- Hapi (US investments): Kipu only knows the values recorded into it. When the Hapi
  connector is available and the user asks about net worth, read the Hapi portfolio
  value (total incl. cash, USD) and store it with `record_balance("hapi", value)`
  first, so the total and its history stay current. For positions, use Hapi directly.
- Categories: spending_summary(group_by="category"). To categorize, call
  `list_uncategorized`, then `add_category_rule` with a pattern that names the merchant
  (e.g. "EURO" for "EURO MURANO"). Classify businesses yourself when obvious; for people
  (Bre-B transfers) ask the user who they are (Familia, Amigos, Pareja...) instead of
  guessing. Incoming money from friends splitting a bill is "Reembolsos": it is netted out
  of spending. Rules apply to past and future transactions. Trips (`add_trip`) turn a date range's
  purchases into "Viajes" and answer "how much did the trip cost" (`list_trips`).
- Call `sync_now` if the user asks about something very recent.
- Monthly review: the `monthly_review` prompt walks through a closed month; `compare_month`
  compares any month with the average of the months before it.
"""

server = MCPServer(name="kipu", instructions=INSTRUCTIONS)


# Mistakes the model can fix (unknown category or account, bad argument) are shown to it;
# anything else stays masked as an internal error.
_USER_ERRORS = (accounts.AccountsError, categories.CategoryError, ValueError)


def tool(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except _USER_ERRORS as exc:
            raise ToolError(str(exc)) from exc

    return server.tool()(wrapper)


@contextmanager
def _db():
    db = store.connect(config.db_path())
    try:
        yield db
    finally:
        db.close()


def _period(month: str | None, start: str | None, end: str | None, default_days: int | None = None):
    if not (month or start or end) and default_days:
        start = (date.today() - timedelta(days=default_days)).isoformat()
    return queries.period(month, start, end)


@tool
def list_transactions(
    month: str | None = None,
    start: str | None = None,
    end: str | None = None,
    entity: str | None = None,
    kind: str | None = None,
    direction: str | None = None,
    search: str | None = None,
    category: str | None = None,
    trip: str | None = None,
    include_internal: bool = False,
    limit: int = 50,
) -> list[dict]:
    """List transactions, newest first.

    Period: `month` as YYYY-MM, or `start`/`end` as YYYY-MM-DD (inclusive). Default: last 30 days.
    entity: lulo | nequi | nu | bancolombia | pse.
    kind: purchase | transfer | payment | cash_withdrawal | card_payment | loan_payment | payroll | investment | interest.
    direction: in | out. search: substring of counterparty, description or Bre-B key.
    category: one from list_categories, or "Sin categoría". trip: a name from list_trips.
    include_internal: also show transfers between the user's own accounts.
    """
    s, e = _period(month, start, end, default_days=30)
    with _db() as db:
        return queries.list_transactions(
            db, start=s, end=e, entity=entity, kind=kind, direction=direction, search=search, category=category,
            trip=trip, include_internal=include_internal, limit=min(limit, 500),
        )


@tool
def spending_summary(
    month: str | None = None,
    start: str | None = None,
    end: str | None = None,
    group_by: str = "counterparty",
    direction: str = "out",
    entity: str | None = None,
    kind: str | None = None,
    category: str | None = None,
    include_internal: bool = False,
    top: int = 15,
) -> dict:
    """Totals for a period, grouped by category | counterparty | kind | entity | account | month | trip.

    direction "out" answers "where did my money go", "in" answers "where did money come from".
    Period as in list_transactions; default: current month.
    """
    if not (month or start or end):
        month = date.today().strftime("%Y-%m")
    s, e = queries.period(month, start, end)
    with _db() as db:
        return queries.summary(
            db, start=s, end=e, group_by=group_by, direction=direction, entity=entity, kind=kind,
            category=category, include_internal=include_internal, top=min(top, 100),
        )


@tool
def monthly_cashflow(start: str | None = None, end: str | None = None) -> dict:
    """Money in, money out and net per month (internal transfers excluded). Default: last 12 months."""
    s, e = _period(None, start, end, default_days=365)
    with _db() as db:
        return {"currency": "COP", "months": queries.cashflow(db, start=s, end=e), "blind_spots": queries.BLIND_SPOTS}


@tool
def data_status() -> dict:
    """How fresh and complete Kipu's data is: last sync, latest transaction per bank, parse coverage."""
    with _db() as db:
        return queries.coverage(db)


@tool
def get_net_worth() -> dict:
    """Net worth today in COP, with one position per account.

    Each position has a status: verified (recent statement/connector/manual balance),
    estimated (last balance + emailed movements since), stale (last balance too old) or
    unknown (never recorded). Report stale/unknown accounts instead of silently omitting
    them. USD accounts are converted at the latest TRM.
    """
    with _db() as db:
        return networth.net_worth(db, accounts.load())


@tool
def get_balance_history(account: str, limit: int = 24) -> list[dict]:
    """Recorded balances for one account (id from get_net_worth), newest first."""
    with _db() as db:
        return networth.history(db, accounts.find(accounts.load(), account), min(limit, 200))


@tool
def record_balance(account: str, amount: float, currency: str | None = None, source: str = "connector") -> dict:
    """Store a balance observed now, e.g. the Hapi portfolio value read from the Hapi connector.

    account: id from get_net_worth (e.g. "hapi"). amount: in the account's currency (USD for hapi;
    for Hapi use the total portfolio value including cash). source: "connector" when read from
    another tool, "manual" when the user typed it. This is Kipu's only write operation.
    """
    acct = accounts.find(accounts.load(), account)
    if currency and currency.upper() != acct.currency:
        raise ValueError(f"{acct.id} is held in {acct.currency}, not {currency}")
    with _db() as db:
        networth.record(
            db, acct, Decimal(str(amount)),
            origin="connector" if source == "connector" else "manual",
            source=f"mcp:{source}",
        )
        return networth.position(db, acct).to_dict()


@tool
def list_categories() -> dict:
    """The category taxonomy: 'out' categories for spending, 'in' for money received."""
    return categories.taxonomy()


@tool
def list_uncategorized(
    month: str | None = None, start: str | None = None, end: str | None = None, limit: int = 30
) -> list[dict]:
    """Counterparties with uncategorized transactions, biggest total first. Default: last 365 days."""
    s, e = _period(month, start, end, default_days=365)
    with _db() as db:
        return categories.uncategorized(db, s, e, min(limit, 200))


@tool
def add_category_rule(pattern: str, category: str, direction: str | None = None, kind: str | None = None) -> dict:
    """Categorize every transaction whose counterparty contains `pattern` (accents/case ignored; short
    patterns must be whole words). Applies to past and future transactions and overrides defaults.

    direction: "out" or "in" to limit the rule (e.g. the same person may be "Amigos" out and
    "Reembolsos" in). kind: optionally limit to purchase | transfer | payment | ...
    """
    with _db() as db:
        return categories.add_rule(db, pattern, category, direction=direction, kind=kind, source="claude")


@tool
def list_category_rules() -> list[dict]:
    """Rules added by the user or by Claude (defaults are not listed)."""
    with _db() as db:
        return [
            {"id": r.id, "pattern": r.pattern, "category": r.category, "direction": r.direction,
             "kind": r.kind, "source": r.source}
            for r in categories.user_rules(db)
        ]


@tool
def remove_category_rule(rule_id: int) -> dict:
    """Delete one rule by id (from list_category_rules)."""
    with _db() as db:
        return categories.remove_rule(db, rule_id)


@tool
def list_trips() -> list[dict]:
    """Trips the user declared, with what each cost (purchases, withdrawals and untagged payments in the dates)."""
    with _db() as db:
        return [{"id": t.id, **categories.trip_summary(db, t.name)} for t in categories.load_trips(db)]


@tool
def add_trip(name: str, start: str, end: str) -> dict:
    """Declare a trip (dates YYYY-MM-DD, inclusive). Purchases and cash withdrawals in those dates become
    "Viajes" tagged with the trip; transfers to people and bills that already have a category keep theirs.
    Spot trips by foreign merchants (Uber BR, eSIMs, currency exchange) and confirm the dates with the user."""
    with _db() as db:
        return categories.add_trip(db, name, start, end)


@tool
def add_to_trip(trip: str, search: str, on: str) -> dict:
    """Attach outgoing transactions made outside a trip's dates (flights, currency exchange) to it.
    search: text in the counterparty (e.g. "AVIANCA"); on: the transaction's day, YYYY-MM-DD."""
    with _db() as db:
        return categories.add_to_trip(db, trip, search, on)


@tool
def compare_month(month: str | None = None, months: int = 6) -> dict:
    """One month against the average of the `months` before it (default: last closed month vs the 6 before).

    Returns cashflow and savings rate (month vs average), spending per category with its change, new
    counterparties, and recurring ones that cost more than usual. Internal transfers excluded. Use it to
    answer "what was unusual this month".
    """
    with _db() as db:
        return queries.compare_month(db, month or queries.last_closed_month(), min(max(months, 1), 24))


REVIEW = """\
Run my monthly money review for {month}. Follow these steps in order, briefly, and answer in my language.

1. Catch up: call `sync_now`. If the Hapi connector is available, read the portfolio value and store it
   with `record_balance("hapi", value)`.
2. Cashflow: call `compare_month(month="{month}")`. Tell me income, spending (net of reimbursements), net
   and savings rate, each against the average of the previous months. If `complete` is false, say the
   month is not over yet.
3. What stood out: from the same result, the 3-5 categories that moved the most (in money, not only %),
   new counterparties worth a look, and recurring charges that went up (subscriptions, bills). Explain
   likely causes with `list_transactions` when it helps (a trip, a one-off purchase). Do not lecture.
4. Loose ends: `list_uncategorized(month="{month}")`. Classify businesses yourself with
   `add_category_rule`; ask me who people are. Mention blind spots that matter for this month.
5. Net worth: `get_net_worth`. Total, what changed since last month (`get_balance_history` for accounts
   that moved a lot), and any stale or unknown account I should update.

Close with three lines: the month in one sentence, the one thing worth watching, and anything I need to do.
"""


@server.prompt(title="Monthly review", description="Walk through a closed month: cashflow, what was unusual, "
               "loose ends and net worth.")
def monthly_review(month: str | None = None) -> str:
    """month: YYYY-MM; default the last closed month."""
    return REVIEW.format(month=month or queries.last_closed_month())


@tool
def sync_now() -> dict:
    """Download new bank emails and rebuild transactions. Takes a few seconds."""
    from kipu.pipeline import sync_and_parse

    return sync_and_parse()


def main() -> None:
    server.run()
