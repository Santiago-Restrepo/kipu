"""Categories: a fixed taxonomy, default merchant rules from the registry, and your own rules.

Your rules live in the database (`category_rules`), are added from the CLI or by
Claude through the MCP server, and always take precedence over the defaults.
Internal movements get the category "Interno" and never need a rule.
"""

from __future__ import annotations

import re
import sqlite3
import tomllib
from dataclasses import dataclass
from datetime import date
from functools import cache
from importlib import resources

from kipu import store
from kipu.parsing.values import normalize_name

INTERNAL = "Interno"
TRAVEL = "Viajes"
# Inside a trip these are travel spending whatever their merchant; other kinds only when no rule claims them
# (a utility bill paid from home during the trip keeps its category; transfers to people are never trip spending).
TRIP_KINDS = ("purchase", "cash_withdrawal")
LEDGER_SOURCES = ("cash_expense", "inferred")


class CategoryError(Exception):
    pass


@dataclass
class Rule:
    pattern: str
    category: str
    direction: str | None = None
    kind: str | None = None
    source: str = "default"
    id: int | None = None

    def __post_init__(self):
        norm = normalize_name(self.pattern)
        # Short patterns ("UNE", "D1") must be whole words; longer ones may prefix a word ("JETSMART" in "JETSMARTCO").
        end = r"(?![A-Z0-9])" if len(norm) <= 4 else ""
        self._re = re.compile(rf"(?<![A-Z0-9]){re.escape(norm)}{end}") if norm else None
        self._words = norm.split()

    def matches(self, row: dict, counterparty_norm: str) -> bool:
        # Default merchant rules don't apply to transfers: there the counterparty is usually a person.
        if self.source == "default" and not self.kind and row["kind"] == "transfer":
            return False
        if self.direction and row["direction"] != self.direction:
            return False
        if self.kind and row["kind"] != self.kind:
            return False
        if self._re is None or self._re.search(counterparty_norm):
            return True
        return "***" in (row.get("counterparty") or "") and self._matches_masked(row["counterparty"])

    def _matches_masked(self, counterparty: str) -> bool:
        """Statements mask Bre-B recipients ('ANA*** PER*** GOM***'). A name rule of two or more
        words matches when its words start with the masked prefixes, in order, from the first
        name on ('ANA PEREZ' or 'ANA GOMEZ', not 'PEREZ GOMEZ')."""
        prefixes = [normalize_name(w.replace("*", "")) for w in counterparty.split()]
        if len(self._words) < 2 or not prefixes or not prefixes[0] or not self._words[0].startswith(prefixes[0]):
            return False
        i = 1
        for prefix in prefixes[1:]:
            if i < len(self._words) and prefix and self._words[i].startswith(prefix):
                i += 1
        return i == len(self._words)


@cache
def _registry(country: str) -> dict:
    return tomllib.loads(resources.files("kipu.registry").joinpath(f"{country}_categories.toml").read_text())


def taxonomy(country: str = "co") -> dict[str, list[str]]:
    return _registry(country)["taxonomy"]


def default_rules(country: str = "co") -> list[Rule]:
    rules = [
        Rule(r.get("pattern", ""), r["category"], r.get("direction"), r.get("kind"), "default")
        for r in _registry(country).get("rule", [])
    ]
    return sorted(rules, key=lambda r: -len(r.pattern))


def user_rules(db: sqlite3.Connection) -> list[Rule]:
    rows = db.execute("SELECT * FROM category_rules ORDER BY LENGTH(pattern) DESC, id DESC").fetchall()
    return [Rule(r["pattern"], r["category"], r["direction"] or None, r["kind"] or None, r["source"], r["id"])
            for r in rows]


@dataclass(frozen=True)
class Trip:
    name: str
    start: str
    end: str
    id: int | None = None
    items: frozenset[str] = frozenset()   # '<gm_msgid>:<seq>' of transactions added outside the dates

    def covers(self, row: dict) -> bool:
        return self.start <= row["occurred_on"] <= self.end


def _key(row: dict) -> str:
    return row.get("key") or f"{row['gm_msgid']}:{row['seq']}"


def load_trips(db: sqlite3.Connection) -> list[Trip]:
    items: dict[int, set[str]] = {}
    for r in db.execute("SELECT trip_id, tx_key FROM trip_items"):
        items.setdefault(r["trip_id"], set()).add(r["tx_key"])
    return [Trip(r["name"], r["start_on"], r["end_on"], r["id"], frozenset(items.get(r["id"], ())))
            for r in db.execute("SELECT * FROM trips ORDER BY start_on")]


def add_to_trip(db: sqlite3.Connection, name: str, search: str, on: str) -> dict:
    """Attach the outgoing transactions on day `on` whose counterparty or description contains `search`."""
    trip = next((t for t in load_trips(db) if t.name == name), None)
    if trip is None:
        raise CategoryError(f"No trip {name!r}. Known: {', '.join(t.name for t in load_trips(db)) or 'none'}")
    found = db.execute(
        """SELECT gm_msgid, seq, counterparty, amount_minor FROM transactions
           WHERE duplicate_of IS NULL AND direction = 'out' AND occurred_on = ?
             AND (counterparty LIKE ? OR description LIKE ?)""",
        (on, f"%{search}%", f"%{search}%"),
    ).fetchall()
    if not found:
        raise CategoryError(f"No outgoing transaction on {on} matching {search!r}")
    with db:
        db.executemany("INSERT OR IGNORE INTO trip_items (trip_id, tx_key) VALUES (?, ?)",
                       [(trip.id, f"{r['gm_msgid']}:{r['seq']}") for r in found])
    recategorize(db)
    return {"added": [{"counterparty": r["counterparty"], "amount": r["amount_minor"] / 100} for r in found],
            **trip_summary(db, name)}


def add_trip(db: sqlite3.Connection, name: str, start: str, end: str) -> dict:
    try:
        s, e = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError as exc:
        raise CategoryError("Dates must be YYYY-MM-DD") from exc
    if e < s:
        raise CategoryError("The trip ends before it starts")
    with db:
        db.execute(
            """INSERT INTO trips (name, start_on, end_on, created_at) VALUES (?, ?, ?, ?)
               ON CONFLICT (name) DO UPDATE SET start_on = excluded.start_on, end_on = excluded.end_on""",
            (name.strip(), s.isoformat(), e.isoformat(), store.now()),
        )
    recategorize(db)
    return trip_summary(db, name.strip())


def remove_trip(db: sqlite3.Connection, trip_id: int) -> dict:
    with db:
        cur = db.execute("DELETE FROM trips WHERE id = ?", (trip_id,))
    if cur.rowcount == 0:
        raise CategoryError(f"No trip {trip_id}")
    return recategorize(db)


def trip_summary(db: sqlite3.Connection, name: str) -> dict:
    trip = next((t for t in load_trips(db) if t.name == name), None)
    if trip is None:
        raise CategoryError(f"No trip {name!r}")
    row = db.execute(
        "SELECT COUNT(*) n, COALESCE(SUM(amount_minor + fee_minor), 0) t FROM transactions "
        "WHERE duplicate_of IS NULL AND trip = ?", (name,)).fetchone()
    return {"trip": name, "start": trip.start, "end": trip.end, "transactions": row["n"], "total": row["t"] / 100}


def load_rules(db: sqlite3.Connection, country: str = "co") -> list[Rule]:
    return user_rules(db) + default_rules(country)


def categorize(rows: list[dict], rules: list[Rule], trips: list[Trip] = ()) -> None:
    for row in rows:
        row["trip"] = None
        if row["duplicate_of"]:
            row["category"], row["category_source"] = None, None
        elif row["internal"]:
            row["category"], row["category_source"] = INTERNAL, "internal"
        else:
            cp = normalize_name(row["counterparty"] or "")
            rule = next((r for r in rules if r.matches(row, cp)), None)
            listed = next((t for t in trips if t.items and _key(row) in t.items), None)
            trip = listed or (next((t for t in trips if t.covers(row)), None) if row["direction"] == "out" else None)
            if listed or (trip and (row["kind"] in TRIP_KINDS or (rule is None and row["kind"] != "transfer"))):
                row["category"], row["category_source"], row["trip"] = TRAVEL, "trip", trip.name
            else:
                row["category"], row["category_source"] = (rule.category, rule.source) if rule else (None, None)


def recategorize(db: sqlite3.Connection, country: str = "co") -> dict:
    """Re-apply rules to stored transactions (fast; no re-parsing)."""
    # Cash expenses and estimated rows are categorized by the ledger, not by rules.
    rows = [dict(r) for r in db.execute(
        "SELECT id, gm_msgid, seq, direction, kind, counterparty, internal, duplicate_of, occurred_on FROM transactions "
        f"WHERE COALESCE(category_source, '') NOT IN ({', '.join(repr(s) for s in LEDGER_SOURCES)})"
    )]
    categorize(rows, load_rules(db, country), load_trips(db))
    with db:
        db.executemany(
            "UPDATE transactions SET category = ?, category_source = ?, trip = ? WHERE id = ?",
            [(r["category"], r["category_source"], r["trip"], r["id"]) for r in rows],
        )
    live = db.execute("SELECT COUNT(*) n, SUM(category IS NULL) u FROM transactions WHERE duplicate_of IS NULL").fetchone()
    return {"transactions": live["n"], "uncategorized": live["u"] or 0}


def add_rule(
    db: sqlite3.Connection, pattern: str, category: str, *, direction: str | None = None,
    kind: str | None = None, source: str = "user", country: str = "co",
) -> dict:
    tax = taxonomy(country)
    allowed = set(tax["out"]) | set(tax["in"]) if direction is None else set(tax[direction])
    if category not in allowed:
        raise CategoryError(f"Unknown category {category!r} for direction {direction or 'any'}. "
                            f"Use one of: {', '.join(sorted(allowed))}")
    if not normalize_name(pattern) and not kind:
        raise CategoryError("A rule needs a pattern or a kind.")
    with db:
        db.execute(
            """INSERT INTO category_rules (pattern, category, direction, kind, source, created_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT (pattern, direction, kind) DO UPDATE SET category = excluded.category,
                   source = excluded.source, created_at = excluded.created_at""",
            (pattern.strip(), category, direction or "", kind or "", source, store.now()),
        )
    result = recategorize(db, country)
    matched = db.execute(
        "SELECT COUNT(*) FROM transactions WHERE category = ? AND duplicate_of IS NULL AND category_source = ?",
        (category, source),
    ).fetchone()[0]
    return {"rule": {"pattern": pattern, "category": category, "direction": direction, "kind": kind},
            "transactions_in_category_from_your_rules": matched, **result}


def remove_rule(db: sqlite3.Connection, rule_id: int, country: str = "co") -> dict:
    with db:
        cur = db.execute("DELETE FROM category_rules WHERE id = ?", (rule_id,))
    if cur.rowcount == 0:
        raise CategoryError(f"No rule {rule_id}")
    return recategorize(db, country)


def uncategorized(db: sqlite3.Connection, start: str, end: str, limit: int = 30) -> list[dict]:
    """Uncategorized counterparties, biggest first, with enough context to classify them."""
    rows = db.execute(
        """
        SELECT MAX(counterparty) counterparty, direction, MAX(kind) kind, COUNT(*) n, SUM(amount_minor) total,
               MIN(occurred_on) first, MAX(occurred_on) last, GROUP_CONCAT(DISTINCT entity) banks
        FROM transactions
        WHERE duplicate_of IS NULL AND category IS NULL AND occurred_on BETWEEN ? AND ?
        GROUP BY UPPER(COALESCE(counterparty, '?')), direction
        ORDER BY total DESC LIMIT ?
        """,
        (start, end, limit),
    )
    return [
        {"counterparty": r["counterparty"], "direction": r["direction"], "kind": r["kind"], "count": r["n"],
         "total": r["total"] / 100, "first": r["first"], "last": r["last"], "banks": r["banks"]}
        for r in rows
    ]
