"""
Price freshness. A quote whose timestamp is older than the limit is stale: exits
are paused and new entries are blocked until prices update. A quote with no
timestamp is treated as unknown, not stale, so a missing field never blocks an exit.
"""
from __future__ import annotations

from datetime import datetime

MAX_QUOTE_AGE_SEC = 60


def quote_age_sec(q: dict, now: datetime | None = None) -> float | None:
    ts = q.get("timestamp") or q.get("last_trade_time")
    if isinstance(ts, str):
        try:
            ts = datetime.fromisoformat(ts)
        except ValueError:
            return None
    if not isinstance(ts, datetime):
        return None
    now = now or datetime.now()
    return (now - ts.replace(tzinfo=None)).total_seconds()


def is_stale(q: dict, max_age: float = MAX_QUOTE_AGE_SEC, now: datetime | None = None) -> bool:
    age = quote_age_sec(q, now)
    return age is not None and age > max_age


def stale_keys(quotes: dict, keys: list[str], max_age: float = MAX_QUOTE_AGE_SEC,
               now: datetime | None = None) -> list[str]:
    return [k for k in keys if is_stale(quotes.get(k, {}) or {}, max_age, now)]
