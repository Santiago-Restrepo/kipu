"""Your accounts, declared in KIPU_HOME/accounts.toml.

An account ties together the different names banks use for it: the
`account_ref` values transactions carry ('1234', 'debit:5678') and the refs
statements produce ('nu:cuenta', 'bancolombia:fic:4321').

    [[account]]
    id = "lulo"
    entity = "lulo"
    name = "Lulo cuenta"
    type = "savings"
    refs = ["1234", "debit:5678"]
    track_flows = true      # every movement is emailed: balance = last snapshot + flows since
    max_age_days = 45       # a snapshot older than this is stale

    [[account]]
    id = "proteccion-fpv"
    ...
    receives_from = ["own:proteccion"]   # money other accounts send here counts until the next statement

    [[account]]
    id = "prestamo-ana"
    entity = "personal"
    name = "Préstamo a Ana"
    type = "receivable"                  # money someone owes you: an asset
    counterparty = ["ANA PEREZ"]         # transfers with this person move the balance instead of being spending
    flows = "both"                       # "both": lending more raises it; "in": only repayments count
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from kipu import config

LIABILITY_TYPES = {"credit_card", "loan"}
TYPES = {"savings", "checking", "fund", "cdt", "pension_voluntary", "severance", "brokerage", "cash",
         "receivable"} | LIABILITY_TYPES


class AccountsError(Exception):
    pass


@dataclass(frozen=True)
class Account:
    id: str
    entity: str
    name: str
    type: str
    currency: str = "COP"
    refs: tuple[str, ...] = field(default_factory=tuple)
    track_flows: bool = False
    max_age_days: int = 45
    receives_from: tuple[str, ...] = field(default_factory=tuple)
    counterparty: tuple[str, ...] = field(default_factory=tuple)   # receivables: who owes you
    flows: str = "both"                                            # receivables: "both" | "in"
    untracked_outflows: bool = False                               # money leaves without email (see untracked.py)

    @property
    def loan_reason(self) -> str:
        return f"loan:{self.id}"

    @property
    def liability(self) -> bool:
        return self.type in LIABILITY_TYPES

    @property
    def all_refs(self) -> tuple[str, ...]:
        return (self.id, *self.refs)


def path() -> Path:
    return config.home() / "accounts.toml"


def load(p: Path | None = None) -> list[Account]:
    p = p or path()
    if not p.exists():
        raise AccountsError(f"No accounts declared. Create {p} (see `kipu accounts --help`).")
    data = tomllib.loads(p.read_text())
    out = []
    for spec in data.get("account", []):
        if spec.get("type") not in TYPES:
            raise AccountsError(f"Account {spec.get('id')!r}: type must be one of {sorted(TYPES)}")
        out.append(
            Account(
                id=spec["id"],
                entity=spec["entity"],
                name=spec.get("name", spec["id"]),
                type=spec["type"],
                currency=spec.get("currency", "COP"),
                refs=tuple(spec.get("refs", [])),
                track_flows=bool(spec.get("track_flows", False)),
                max_age_days=int(spec.get("max_age_days", 45)),
                receives_from=tuple(spec.get("receives_from", [])),
                counterparty=tuple(spec.get("counterparty", [])),
                flows=spec.get("flows", "both"),
                untracked_outflows=bool(spec.get("untracked_outflows", False)),
            )
        )
    for a in out:
        if a.type == "receivable" and (not a.counterparty or a.flows not in ("both", "in")):
            raise AccountsError(f"Receivable {a.id!r} needs counterparty = [...] and flows = 'both' | 'in'")
    ids = [a.id for a in out]
    if len(ids) != len(set(ids)):
        raise AccountsError("Duplicate account ids in accounts.toml")
    return out


def find(accounts: list[Account], key: str) -> Account:
    for a in accounts:
        if key == a.id or key in a.refs:
            return a
    raise AccountsError(f"Unknown account {key!r}. Known: {', '.join(a.id for a in accounts)}")


def load_optional() -> list[Account]:
    """Accounts if declared; an empty list otherwise (parsing works without them)."""
    try:
        return load()
    except AccountsError:
        return []
