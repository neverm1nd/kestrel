"""
Market sessions Kestrel watches, in IST.

Equity F&O (NSE/BSE): 09:15-15:30. MCX: 09:00 to 23:30 while the US is on daylight saving time
(about mid-March to early November), 23:55 otherwise. Watchers that guard positions (loss limit,
risk report, hourly message) keep running until the MCX close whenever an MCX position is open.
"""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

EQUITY_OPEN_MIN = 9 * 60 + 15
EQUITY_CLOSE_MIN = 15 * 60 + 30
MCX_OPEN_MIN = 9 * 60


def mcx_close_min(d: date) -> int:
    noon_ny = datetime(d.year, d.month, d.day, 12, tzinfo=ZoneInfo("America/New_York"))
    return 23 * 60 + 30 if noon_ny.dst() else 23 * 60 + 55


def open_positions(net: list[dict]) -> list[dict]:
    return [p for p in net or [] if p.get("quantity")]


def has_mcx(net: list[dict]) -> bool:
    return any(p.get("exchange") == "MCX" for p in open_positions(net))


def window(d: date, net: list[dict]) -> tuple[int, int]:
    """(start, end) minutes of the day to watch, given the open positions."""
    if has_mcx(net):
        return MCX_OPEN_MIN, mcx_close_min(d)
    return EQUITY_OPEN_MIN, EQUITY_CLOSE_MIN


def watching(now: datetime, net: list[dict]) -> bool:
    if now.weekday() >= 5:
        return False
    start, end = window(now.date(), net)
    return start <= now.hour * 60 + now.minute < end


def quiet(notify, text: str, buttons=None):
    """Send without a notification sound where the sender supports it (Telegram disable_notification)."""
    try:
        return notify(text, buttons, silent=True)
    except TypeError:
        return notify(text, buttons) if buttons is not None else _plain(notify, text)


def _plain(notify, text):
    try:
        return notify(text, None)
    except TypeError:
        return notify(text)
