"""USD/COP official rate (TRM) from Colombia's open data portal, cached per day."""

from __future__ import annotations

import json
import sqlite3
import urllib.request
from datetime import date
from decimal import Decimal

TRM_URL = "https://www.datos.gov.co/resource/32sa-8pi3.json?$limit=1&$order=vigenciadesde%20DESC"
PAIR = "USD/COP"


def _fetch_latest() -> tuple[date, Decimal]:
    req = urllib.request.Request(TRM_URL, headers={"User-Agent": "kipu"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        row = json.load(resp)[0]
    return date.fromisoformat(row["vigenciadesde"][:10]), Decimal(row["valor"])


def usd_cop(db: sqlite3.Connection, refresh: bool = True) -> tuple[Decimal, str] | None:
    """(rate, day) of the most recent TRM; fetched at most once per day, cached otherwise."""
    today = date.today().isoformat()
    cached = db.execute(
        "SELECT rate, day FROM fx_rates WHERE pair = ? ORDER BY day DESC LIMIT 1", (PAIR,)
    ).fetchone()
    fetched_today = db.execute(
        "SELECT 1 FROM fx_rates WHERE pair = ? AND source LIKE ?", (PAIR, f"%fetched {today}%")
    ).fetchone()
    if refresh and not fetched_today:
        try:
            day, rate = _fetch_latest()
            with db:
                db.execute(
                    "INSERT OR REPLACE INTO fx_rates (day, pair, rate, source) VALUES (?, ?, ?, ?)",
                    (day.isoformat(), PAIR, str(rate), f"datos.gov.co TRM, fetched {today}"),
                )
            return rate, day.isoformat()
        except Exception:
            pass  # offline: fall back to the cache
    return (Decimal(cached["rate"]), cached["day"]) if cached else None
