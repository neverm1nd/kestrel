"""Tells you on Telegram when the live risk checks stop reading Kite, and when they are back.

The kill switch and the risk limits read Kite's day P&L. When that read fails (rate limits, not logged in,
network), they fall back to the journal, which misses manual trades. Then stops and hedges are yours to manage.
Call record_ok() after a live read, record_fail() after a failed one, and tick() from the watch loop.
Alerts are sent only on a change of state, and only in market hours.
"""
from __future__ import annotations

import threading

STALE_SEC = 300            # no live read for this long counts as degraded
_lock = threading.Lock()
_state = {"last_ok": None, "reason": "", "alerted": False}


def record_ok(now: float) -> None:
    with _lock:
        _state["last_ok"] = now
        _state["reason"] = ""


def record_fail(reason: str) -> None:
    with _lock:
        _state["reason"] = str(reason)[:160] or "no reply from Kite"


def tick(now: float, in_market_hours: bool, send) -> str | None:
    """Send one alert when the state changes. Returns the text sent, or None."""
    with _lock:
        if not in_market_hours:
            return None
        last = _state["last_ok"]
        degraded = last is None or now - last > STALE_SEC
        if degraded and not _state["alerted"]:
            _state["alerted"] = True
            text = ("⚠️ Live risk checks are NOT working: Kite's P&L is not being read "
                    f"({_state['reason'] or 'no reply'}). The kill switch and risk limits use the journal, "
                    "which misses manual trades. Manage your stops and hedges yourself until this clears.")
        elif not degraded and _state["alerted"]:
            _state["alerted"] = False
            text = "✅ Live risk checks are back: Kite's P&L is being read again."
        else:
            return None
    send(text, False)
    return text
