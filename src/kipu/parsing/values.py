"""Amounts, dates and names as Colombian banks write them in emails."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

BOGOTA = timezone(timedelta(hours=-5), "America/Bogota")

MONTHS = {
    "ene": 1, "enero": 1, "feb": 2, "febrero": 2, "mar": 3, "marzo": 3, "abr": 4, "abril": 4,
    "may": 5, "mayo": 5, "jun": 6, "junio": 6, "jul": 7, "julio": 7, "ago": 8, "agosto": 8,
    "sep": 9, "sept": 9, "set": 9, "septiembre": 9, "oct": 10, "octubre": 10,
    "nov": 11, "noviembre": 11, "dic": 12, "diciembre": 12,
}

_SEPARATORS = re.compile(r"[.,]")


def parse_amount(raw: str) -> Decimal:
    """'$1.507.013', '$69,500.00', 'COP4.280.686,00', '$ 1.500.000,00', '$11.721.201.' -> Decimal.

    Banks mix both conventions, so the rule is positional: a final separator
    followed by one or two digits is the decimal point; every other separator
    groups thousands.
    """
    s = re.sub(r"(?i)cop|usd|\$|\s", "", raw)
    negative = s.startswith("-")
    s = s.lstrip("-+")
    if re.fullmatch(r"[.,]\d{1,2}", s):  # '$ .00' in Bancolombia statements
        s = "0" + s
    s = s.rstrip(".,")
    if not re.fullmatch(r"\d[\d.,]*", s):
        raise ValueError(f"Not an amount: {raw!r}")
    m = re.search(r"[.,](\d{1,2})$", s)
    if m:
        value = Decimal(f"{_SEPARATORS.sub('', s[: m.start()])}.{m.group(1)}")
    else:
        value = Decimal(_SEPARATORS.sub("", s))
    return -value if negative else value


def to_minor(amount: Decimal) -> int:
    return int((amount * 100).to_integral_value())


_YMD = re.compile(r"\b(\d{4})/(\d{1,2})/(\d{1,2})\b")
_DMY = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})\b")
_D_MON_Y = re.compile(r"\b(\d{1,2})/([A-Za-z]{3,4})/(\d{4})\b")
_LONG = re.compile(r"\b(\d{1,2})\s+(?:de\s+)?([a-záéíóú]{3,10})\.?\s+(?:del?\s+)?(\d{4})\b", re.IGNORECASE)
_TIME = re.compile(r"\b(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\s*([ap])\W{0,3}m\b)?", re.IGNORECASE)


def _safe_date(y: int, m: int, d: int) -> date | None:
    if y < 100:
        y += 2000
    try:
        return date(y, m, d)
    except ValueError:
        return None


def parse_date(text: str) -> date | None:
    """First recognizable date in the text."""
    candidates: list[tuple[int, date]] = []
    for m in _YMD.finditer(text):
        if d := _safe_date(int(m[1]), int(m[2]), int(m[3])):
            candidates.append((m.start(), d))
    for m in _DMY.finditer(text):
        if d := _safe_date(int(m[3]), int(m[2]), int(m[1])):
            candidates.append((m.start(), d))
    for m in _D_MON_Y.finditer(text):
        month = MONTHS.get(m[2].lower())
        if month and (d := _safe_date(int(m[3]), month, int(m[1]))):
            candidates.append((m.start(), d))
    for m in _LONG.finditer(text):
        month = MONTHS.get(m[2].lower().rstrip("."))
        if month and (d := _safe_date(int(m[3]), month, int(m[1]))):
            candidates.append((m.start(), d))
    return min(candidates)[1] if candidates else None


def parse_time(text: str) -> time | None:
    m = _TIME.search(text)
    if not m:
        return None
    hour, minute, second = int(m[1]), int(m[2]), int(m[3] or 0)
    meridiem = (m[4] or "").lower()
    if meridiem == "p" and hour < 12:
        hour += 12
    elif meridiem == "a" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59 or second > 59:
        return None
    return time(hour, minute, second)


def resolve_datetime(
    text: str, sent_at: datetime, date_hint: str | None = None, time_hint: str | None = None
) -> datetime:
    """When the transaction happened, in Bogotá time.

    Prefer what the email says; fall back to when it was sent. A stated date
    far from the send date means we misread something, so the send time wins.
    """
    sent_local = sent_at.astimezone(BOGOTA)
    d = (parse_date(date_hint) if date_hint else None) or parse_date(text)
    if d is None or abs((d - sent_local.date()).days) > 45:
        return sent_local
    t = (parse_time(time_hint) if time_hint else None) or parse_time(text)
    if t is None:
        t = sent_local.time().replace(microsecond=0) if d == sent_local.date() else time(0, 0)
    return datetime.combine(d, t, BOGOTA)


def normalize_name(name: str) -> str:
    """'Ana Pérez Gómez' -> 'ANA PEREZ GOMEZ'."""
    decomposed = unicodedata.normalize("NFKD", name)
    ascii_only = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^A-Za-z0-9 ]", " ", ascii_only).upper().split())


def clean_counterparty(name: str | None) -> str | None:
    if not name:
        return None
    return " ".join(name.strip(" .,:;-").split()) or None
