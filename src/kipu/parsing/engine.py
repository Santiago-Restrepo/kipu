"""Rebuild `transactions` and `parse_log` from `raw_messages`.

Both tables are derived data: every run deletes and recomputes them, so a
parser fix applies to the whole history at once.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone

from kipu import registry, store
from kipu.mail import message
from kipu.parsing import co  # noqa: F401  (registers templates)
from kipu.parsing.templates import TEMPLATES, Msg, TemplateMismatch, Tx
from kipu.parsing.values import normalize_name, to_minor

# Kinds where the counterparty being you (or one of your banks) means money just moved between your accounts.
_MOVEMENT_KINDS = {"transfer", "payment", "card_payment", "loan_payment", "investment"}


@dataclass
class Outcome:
    status: str                 # parsed | ignored | unmatched | failed
    template: str | None = None
    detail: str | None = None
    txs: list[Tx] = field(default_factory=list)


def parse_message(msg: Msg) -> Outcome:
    failure: Outcome | None = None
    for t in TEMPLATES:
        if t.entity != msg.entity or not t.claims(msg):
            continue
        if t.ignore:
            return Outcome("ignored", t.id, t.ignore)
        try:
            txs = t.apply(msg)
        except (TemplateMismatch, ValueError) as e:
            failure = failure or Outcome("failed", t.id, str(e))
            continue
        return Outcome("parsed", t.id, txs=txs)
    return failure or Outcome("unmatched")


class InternalRules:
    """Decides whether a transaction only moves money between your own accounts."""

    def __init__(self, owner_names: list[str], country: str, receivables: list | None = None):
        self.owner = [normalize_name(n) for n in owner_names if n.strip()]
        # (reason, directions, pattern) for people who owe you money: see accounts.toml receivables.
        self.loans = [
            (a.loan_reason, ("in", "out") if a.flows == "both" else ("in",),
             re.compile(rf"(?<![A-Z0-9]){re.escape(normalize_name(p))}"))
            for a in (receivables or []) for p in a.counterparty
        ]
        self.aliases = [
            (e.key, re.compile(rf"\b{re.escape(normalize_name(a))}\b"))
            for e in registry.load(country)
            for a in e.aliases
        ]

    def reason(self, tx: Tx) -> str | None:
        if tx.internal_reason:
            return tx.internal_reason
        if tx.kind not in _MOVEMENT_KINDS or not tx.counterparty:
            return None
        if self._masked_owner(tx.counterparty):
            return "self"
        name = normalize_name(tx.counterparty)
        # "ANA PEREZ" matches owner "ANA PEREZ GOMEZ"; a lone first name does not.
        if len(name.split()) >= 2 and any(
            name == o or name.startswith(o + " ") or o.startswith(name + " ") for o in self.owner
        ):
            return "self"
        for key, pattern in self.aliases:
            if pattern.search(name):
                return f"own:{key}"
        if tx.kind == "transfer":
            for reason, directions, pattern in self.loans:
                if tx.direction in directions and pattern.search(name):
                    return reason
        return None

    def _masked_owner(self, counterparty: str) -> bool:
        """'ANA*** PER*** GOM***' (a Bre-B recipient as statements mask it) is you when every
        word is the start of the matching word of your full name."""
        if "***" not in counterparty:
            return False
        prefixes = [normalize_name(w.replace("*", "")) for w in counterparty.split()]
        return len(prefixes) >= 2 and any(
            len(o.split()) == len(prefixes) and all(w.startswith(p) for w, p in zip(o.split(), prefixes))
            for o in self.owner
        )


def _dedupe_pse(rows: list[dict]) -> int:
    """Point PSE confirmations at the bank email describing the same payment."""
    bank_out = [r for r in rows if r["entity"] != "pse" and r["direction"] == "out" and r["duplicate_of"] is None]
    by_ref = {r["reference"]: r for r in bank_out if r["reference"]}
    used: set[str] = set()
    count = 0
    for r in rows:
        if r["entity"] != "pse":
            continue
        match = by_ref.get(r["reference"])
        if match is None:
            day = datetime.fromisoformat(r["occurred_at"]).date()
            match = next(
                (
                    b for b in bank_out
                    if b["key"] not in used
                    and b["amount_minor"] == r["amount_minor"]
                    and abs((datetime.fromisoformat(b["occurred_at"]).date() - day).days) <= 1
                ),
                None,
            )
        if match is not None:
            used.add(match["key"])
            r["duplicate_of"] = match["key"]
            count += 1
    return count


def _message_texts(db: sqlite3.Connection) -> dict[str, str]:
    """Flattened body text per message, cached in `message_text` (HTML parsing is the slow part)."""
    cached = dict(db.execute("SELECT gm_msgid, text FROM message_text"))
    missing = db.execute(
        "SELECT gm_msgid, raw FROM raw_messages WHERE gm_msgid NOT IN (SELECT gm_msgid FROM message_text)"
    ).fetchall()
    with db:
        for row in missing:
            text = " ".join(message.body_text(message.parse_bytes(row["raw"])).split())
            text = re.sub(r"\[https?://[^\]]*\]|<https?://[^>]*>", "", text)
            text = " ".join(text.split())
            db.execute("INSERT INTO message_text (gm_msgid, text) VALUES (?, ?)", (row["gm_msgid"], text))
            cached[row["gm_msgid"]] = text
    return cached


def tx_row(gm_msgid: str, seq: int, entity: str, template: str, tx: Tx, rules: InternalRules) -> dict:
    internal = rules.reason(tx)
    return {
        "key": f"{gm_msgid}:{seq}",
        "gm_msgid": gm_msgid,
        "seq": seq,
        "entity": entity,
        "account_ref": tx.account_ref,
        "template": template,
        "occurred_at": tx.occurred_at.isoformat(timespec="seconds"),
        "occurred_on": tx.occurred_at.date().isoformat(),
        "direction": tx.direction,
        "amount_minor": to_minor(tx.amount),
        "fee_minor": to_minor(tx.fee),
        "currency": tx.currency,
        "kind": tx.kind,
        "counterparty": tx.counterparty,
        "counterparty_key": tx.counterparty_key,
        "reference": tx.reference,
        "description": tx.description,
        "internal": 1 if internal else 0,
        "internal_reason": internal,
        "duplicate_of": None,
        "category": None,
        "category_source": None,
        "trip": None,
    }


@dataclass
class EmailOutput:
    rows: list[dict]
    log: list[tuple]
    status: Counter
    messages: int


def parse_emails(db: sqlite3.Connection, rules: InternalRules, country: str = "co") -> EmailOutput:
    texts = _message_texts(db)
    out = EmailOutput([], [], Counter(), 0)
    for r in db.execute("SELECT gm_msgid, from_addr, subject, sent_at, received_at FROM raw_messages"):
        out.messages += 1
        entity = registry.entity_for(r["from_addr"], country)
        when = r["sent_at"] or r["received_at"]
        msg = Msg(
            gm_msgid=r["gm_msgid"],
            entity=entity.key if entity else "",
            from_addr=r["from_addr"],
            subject=r["subject"],
            text=texts.get(r["gm_msgid"], ""),
            sent_at=datetime.fromisoformat(when) if when else datetime.now(timezone.utc),
        )
        outcome = parse_message(msg)
        out.status[outcome.status] += 1
        out.log.append((msg.gm_msgid, outcome.status, outcome.template, outcome.detail, store.now()))
        for seq, tx in enumerate(outcome.txs):
            out.rows.append(tx_row(msg.gm_msgid, seq, msg.entity, outcome.template, tx, rules))
    return out


def rebuild(db: sqlite3.Connection, owner_names: list[str], country: str = "co", passwords: list[str] | None = None):
    """Rebuild every derived table (transactions, statements, categories). See kipu.ledger."""
    from kipu.ledger import rebuild_all

    return rebuild_all(db, owner_names, country, passwords)
