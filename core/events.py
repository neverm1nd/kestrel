"""Event calendar (config/events.yaml): which market-moving events hit a given Indian session.

India events (RBI, Budget, election counting) hit the session of their own date. US events (FOMC, CPI) are
released after the Indian close, so they hit the NEXT Indian session.
"""
from __future__ import annotations

import bisect
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

import yaml

FILE = Path(__file__).resolve().parent.parent / "config" / "events.yaml"
INDIA = ("rbi", "budget", "election")
US = ("fomc", "us_cpi")
LABEL = {"rbi": "RBI policy", "budget": "Union Budget", "election": "election results", "fomc": "US Fed decision",
         "us_cpi": "US inflation (CPI)"}


@lru_cache(maxsize=4)
def load(path: str | None = None) -> dict[str, list[date]]:
    raw = yaml.safe_load(Path(path or FILE).read_text(encoding="utf-8")) or {}
    return {k: sorted(date.fromisoformat(str(d)) for d in (v or [])) for k, v in raw.items()}


def _next_session(d: date, sessions: list[date] | None, is_open) -> date:
    """First Indian session strictly after d: from a list of known sessions, else by the calendar."""
    if sessions:
        i = bisect.bisect_right(sessions, d)
        return sessions[i] if i < len(sessions) else d + timedelta(days=1)
    x = d + timedelta(days=1)
    while not is_open(x):
        x += timedelta(days=1)
    return x


def impact_days(sessions: list[date] | None = None, is_open=None, path: str | None = None) -> dict[date, list[str]]:
    """Indian session -> event kinds that hit it. sessions: sorted trading days (history); else is_open(day)."""
    if is_open is None:
        from scanner.trade_quality import is_trading_day
        is_open = is_trading_day
    out: dict[date, list[str]] = {}
    for kind, days in load(path).items():
        for d in days:
            hit = d if kind in INDIA else _next_session(d, sessions, is_open)
            out.setdefault(hit, []).append(kind)
    return out


def events_for(day: date, is_open=None, path: str | None = None) -> list[str]:
    """Event kinds that hit the Indian session on `day` (live use)."""
    return sorted(impact_days(None, is_open, path).get(day, []))


def describe(kinds: list[str]) -> str:
    return ", ".join(LABEL.get(k, k) for k in kinds)
