"""Declarative registry of financial entities per country."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from functools import cache
from importlib import resources


@dataclass(frozen=True)
class Entity:
    key: str
    name: str
    kind: str
    senders: tuple[str, ...]
    domains: tuple[str, ...]
    aliases: tuple[str, ...] = ()

    def owns_domain(self, addr: str) -> bool:
        domain = addr.rsplit("@", 1)[-1].lower()
        return any(domain == d or domain.endswith("." + d) for d in self.domains)


@cache
def load(country: str = "co") -> tuple[Entity, ...]:
    text = resources.files(__package__).joinpath(f"{country}.toml").read_text()
    data = tomllib.loads(text)
    return tuple(
        Entity(
            key=key,
            name=spec["name"],
            kind=spec.get("kind", "other"),
            senders=tuple(s.lower() for s in spec.get("senders", [])),
            domains=tuple(d.lower() for d in spec.get("domains", [])),
            aliases=tuple(spec.get("aliases", [])),
        )
        for key, spec in data.items()
    )


def entity_for(addr: str, country: str = "co") -> Entity | None:
    """Exact sender match first, then domain match."""
    addr = addr.lower()
    entities = load(country)
    for e in entities:
        if addr in e.senders:
            return e
    for e in entities:
        if e.owns_domain(addr):
            return e
    return None


def is_tracked_sender(addr: str, country: str = "co") -> bool:
    addr = addr.lower()
    return any(addr in e.senders for e in load(country))


def tracked_senders(country: str = "co") -> list[str]:
    return [s for e in load(country) for s in e.senders]
