"""Find which senders in the inbox look financial, reading headers only."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime

from email.parser import BytesHeaderParser
from email import policy

from kipu import registry
from kipu.mail.imap import Gmail
from kipu.mail.message import sender, sent_at, subject_template

# Words that make a sender address or display name look like a financial entity.
_ENTITY_WORDS = re.compile(
    r"banc|bank|banco|davivienda|bbva|colpatria|scotiabank|itau|occidente|bogota|popular|avvillas|"
    r"falabella|rappi|daviplata|nequi|lulo|movii|dale|\bnu\b|nubank|pse|achcolombia|fiduci|"
    r"proteccion|porvenir|colfondos|skandia|cesantias|pension|valores|broker|trade|invest|"
    r"binance|wise|payoneer|paypal|global66|tpaga|addi|sistecredito|credito|tarjeta|dian",
    re.IGNORECASE,
)
# Words in subjects that suggest a transaction or statement.
_TX_WORDS = re.compile(
    r"transacci|transferen|compra|pago|abono|retiro|dep[oó]sito|extracto|estado de cuenta|"
    r"movimiento|recibiste|enviaste|consignaci|d[eé]bito|cr[eé]dito|saldo|aporte|bre-?b|cdt",
    re.IGNORECASE,
)

_header_parser = BytesHeaderParser(policy=policy.default)


@dataclass
class SenderStat:
    addr: str
    name: str | None = None
    count: int = 0
    tx_subjects: int = 0
    last: datetime | None = None
    templates: Counter = field(default_factory=Counter)
    entity: str | None = None
    tracked: bool = False

    @property
    def looks_financial(self) -> bool:
        return bool(
            self.entity
            or _ENTITY_WORDS.search(self.addr)
            or (self.name and _ENTITY_WORDS.search(self.name))
        )


def discover(
    gmail: Gmail,
    since: date,
    on_progress: Callable[[int, int], None] | None = None,
) -> list[SenderStat]:
    uids = gmail.search(f"after:{since:%Y/%m/%d}")
    stats: dict[str, SenderStat] = {}
    seen = 0
    for batch in gmail.fetch_headers(uids):
        for h in batch:
            msg = _header_parser.parsebytes(h.headers)
            addr, name = sender(msg)
            if not addr:
                continue
            s = stats.get(addr)
            if s is None:
                ent = registry.entity_for(addr)
                s = stats[addr] = SenderStat(
                    addr=addr,
                    entity=ent.key if ent else None,
                    tracked=registry.is_tracked_sender(addr),
                )
            s.count += 1
            s.name = s.name or name
            subject = " ".join(str(msg.get("Subject", "")).split())
            if _TX_WORDS.search(subject):
                s.tx_subjects += 1
            s.templates[subject_template(subject)] += 1
            dt = sent_at(msg)
            if dt and (s.last is None or dt > s.last):
                s.last = dt
        seen += len(batch)
        if on_progress:
            on_progress(seen, len(uids))
    return sorted(stats.values(), key=lambda s: (not s.entity, -s.tx_subjects, -s.count))
