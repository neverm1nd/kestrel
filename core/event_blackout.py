"""
Event blackout: the 24-hour window around high-impact macro events (config/events.yaml, all five categories).

Window, at session level: an event hits its Indian session (India events on their date, US events on the
next session). The blackout is active on a day when an event session is that day or the next trading day,
which covers the 24 hours before any event.

While active:
  - short-gamma structures are blocked (SHORT_GAMMA below);
  - every other new position is sized at SIZE_MULTIPLIER (50%).
"""
from __future__ import annotations

from datetime import date, timedelta

from core import events

SIZE_MULTIPLIER = 0.5
SHORT_GAMMA = frozenset({"short_strangle", "iron_condor", "credit_spread", "ratio_spread", "directional_credit"})


def status(today: date, is_open=None, path: str | None = None) -> dict:
    """{active, kinds, labels, size_multiplier, block_short_gamma, window_days}."""
    hits = events.impact_days(None, is_open, path)
    window = [today, _next_session(today, is_open)]
    kinds = sorted({k for d in window for k in hits.get(d, [])})
    active = bool(kinds)
    return {
        "active": active,
        "kinds": kinds,
        "labels": events.describe(kinds) if kinds else "",
        "size_multiplier": SIZE_MULTIPLIER if active else 1.0,
        "block_short_gamma": active,
        "window_days": [d.isoformat() for d in window],
    }


def _next_session(today: date, is_open=None) -> date:
    """The first trading day after today: by the NSE calendar when given, else by weekday."""
    x = today + timedelta(days=1)
    while not (is_open(x) if is_open else x.weekday() < 5):
        x += timedelta(days=1)
    return x


def strategy_blocked(strategy: str, st: dict) -> str | None:
    """A reason when this structure may not be opened under the blackout, else None."""
    if st.get("block_short_gamma") and strategy in SHORT_GAMMA:
        return f"event blackout ({st.get('labels') or 'high-impact event'}): short-gamma entries are blocked"
    return None


def today_status(path: str | None = None) -> dict:
    from scanner.options_chain import today_ist
    from scanner.trade_quality import is_trading_day
    return status(today_ist(), is_open=is_trading_day, path=path)
