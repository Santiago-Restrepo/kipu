"""Declarative email templates.

A template says which emails it claims (subject and/or body regex) and how
the regex's named groups become a transaction. Recognized group names:

    amount (required)  counterparty  account  key  ref  description
    date  time  fee  card

`account` and `counterparty` arguments are format strings over those groups
(e.g. "debit:{card}"), so a template is pure data and could later live in YAML.
"""

from __future__ import annotations

import re
import string
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from kipu.parsing.values import clean_counterparty, parse_amount, resolve_datetime

# Transaction kinds. Direction (in/out) is separate.
KINDS = {
    "purchase",         # card or QR purchase at a merchant
    "transfer",         # money sent/received to/from a person or account
    "payment",          # PSE / bill / button payment to a company
    "cash_withdrawal",
    "card_payment",     # paying a credit card
    "loan_payment",     # paying a loan
    "payroll",
    "investment",       # moving money into/out of an investment product
    "interest",         # yield earned
}


@dataclass
class Msg:
    gm_msgid: str
    entity: str
    from_addr: str
    subject: str
    text: str            # body as one whitespace-collapsed line
    sent_at: datetime


@dataclass
class Tx:
    kind: str
    direction: str       # "in" | "out"
    amount: Decimal
    occurred_at: datetime
    account_ref: str | None = None
    counterparty: str | None = None
    counterparty_key: str | None = None
    reference: str | None = None
    description: str | None = None
    fee: Decimal = Decimal(0)
    currency: str = "COP"
    internal_reason: str | None = None


class TemplateMismatch(Exception):
    """The template claimed the email but could not extract what it expected."""


@dataclass
class Template:
    entity: str
    name: str
    subject: re.Pattern | None = None
    body: re.Pattern | None = None
    ignore: str | None = None                     # set for templates that recognize non-transactions
    build: Callable[[Msg, dict], list[Tx]] | None = None

    @property
    def id(self) -> str:
        return f"{self.entity}.{self.name}"

    def claims(self, msg: Msg) -> bool:
        """True if this template is responsible for the email.

        With a subject pattern, a subject match is a claim even if the body
        then fails to parse (that is a template change we want to surface).
        Body-only templates claim only when the body matches.
        """
        if self.subject is not None:
            return bool(self.subject.search(msg.subject)) and (
                self.ignore is None or self.body is None or bool(self.body.search(msg.text))
            )
        return self.body is not None and bool(self.body.search(msg.text))

    def apply(self, msg: Msg) -> list[Tx]:
        if self.build is None:
            return []
        groups: dict = {}
        if self.body is not None:
            m = self.body.search(msg.text)
            if not m:
                raise TemplateMismatch(f"{self.id}: body pattern did not match")
            groups = {k: v for k, v in m.groupdict().items() if v is not None}
        return self.build(msg, groups)


TEMPLATES: list[Template] = []


def _compile(pattern: str | None) -> re.Pattern | None:
    return re.compile(pattern, re.IGNORECASE | re.DOTALL) if pattern else None


class _Missing(dict):
    def __missing__(self, key: str) -> str:
        return ""


def _fmt(template: str | None, groups: dict) -> str | None:
    if template is None:
        return None
    value = string.Formatter().vformat(template, (), _Missing(groups)).strip()
    return value or None


def rx(
    entity: str,
    name: str,
    *,
    kind: str,
    direction: str,
    body: str,
    subject: str | None = None,
    account: str | None = "{account}",
    counterparty: str | None = "{counterparty}",
    internal: str | None = None,
) -> Template:
    """Register a regex template that yields exactly one transaction."""
    assert kind in KINDS and direction in ("in", "out"), (kind, direction)

    def build(msg: Msg, g: dict) -> list[Tx]:
        if "amount" not in g:
            raise TemplateMismatch(f"{entity}.{name}: no amount")
        return [
            Tx(
                kind=kind,
                direction=direction,
                amount=parse_amount(g["amount"]),
                occurred_at=resolve_datetime(msg.text, msg.sent_at, g.get("date"), g.get("time")),
                account_ref=_fmt(account, g),
                counterparty=clean_counterparty(_fmt(counterparty, g)),
                counterparty_key=g.get("key"),
                reference=g.get("ref"),
                description=clean_counterparty(g.get("description")),
                fee=parse_amount(g["fee"]) if g.get("fee") else Decimal(0),
                internal_reason=internal,
            )
        ]

    t = Template(entity, name, _compile(subject), _compile(body), build=build)
    TEMPLATES.append(t)
    return t


def custom(entity: str, name: str, *, subject: str | None = None, body: str | None = None):
    """Register a template whose builder is a function (for multi-transaction emails)."""

    def decorator(fn: Callable[[Msg, dict], list[Tx]]) -> Template:
        t = Template(entity, name, _compile(subject), _compile(body), build=fn)
        TEMPLATES.append(t)
        return t

    return decorator


def ignore(entity: str, name: str, reason: str, *, subject: str | None = None, body: str | None = None) -> Template:
    """Register a pattern for emails that are known and carry no transaction."""
    t = Template(entity, name, _compile(subject), _compile(body), ignore=reason)
    TEMPLATES.append(t)
    return t


def money(pattern_name: str = "amount") -> str:
    """Regex for an amount with optional currency prefix."""
    return rf"(?P<{pattern_name}>(?:COP\s?|\$\s?)?\d[\d.,]*)"


AMOUNT = money()
FEE = money("fee")
