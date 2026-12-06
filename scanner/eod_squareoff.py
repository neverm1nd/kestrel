"""
End-of-day square-off of OPTION positions, so nothing is carried overnight.

  NSE (NFO) and BSE (BFO) options: closed at 15:15 on trading days.
  MCX options: closed 15 minutes before the MCX close (23:15 during US daylight saving, 23:40 otherwise).

Every option position on those exchanges is closed, MIS or NRML, placed by Kestrel or by you in Kite,
EXCEPT NRML positions held on purpose (core/positional.py: ACCUMULATION trades, or /hold in Telegram) until
their expiry day; on expiry day they are closed like the rest.
Futures are not touched. There is no cancel: a warning comes 10 minutes before (with a "Close now"
button), and at the time the positions are closed with the same safe exit as everything else (shorts
bought back and confirmed before longs are sold, limit orders stepped through the book, then the
circuit limit, each order in the product of the position it closes). Anything still open is retried
every minute until the market closes; if it still is 5 minutes before the close, an URGENT alert asks
you to close it in Kite. If Kestrel is not logged in to Kite at square-off time it cannot see or close
anything, and it says so.
"""
from __future__ import annotations

import logging
from datetime import date, datetime

logger = logging.getLogger(__name__)

EQUITY_SQUAREOFF_MIN = 15 * 60 + 15
EQUITY_CLOSE_MIN = 15 * 60 + 30
MCX_LEAD_MIN = 15                     # minutes before the MCX close
WARN_BEFORE_MIN = 10
URGENT_BEFORE_CLOSE_MIN = 5
TAG = "STS-EOD"

_done: set[str] = set()               # once-per-day keys: warn, start, urgent, nologin, flat


def sessions_for(today: date) -> list[dict]:
    """The square-off windows that apply today."""
    from scanner import sessions
    from scanner import trade_quality as tq
    out = []
    if tq.is_trading_day(today):
        out.append({"name": "NSE/BSE", "exchanges": ("NFO", "BFO"), "at": EQUITY_SQUAREOFF_MIN,
                    "end": EQUITY_CLOSE_MIN, "day": today})
    if today.weekday() < 5:
        close = sessions.mcx_close_min(today)
        out.append({"name": "MCX", "exchanges": ("MCX",), "at": close - MCX_LEAD_MIN, "end": close, "day": today})
    return out


def _hhmm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def option_rows(kite, exchanges, today: date | None = None, held: bool = False) -> list[dict]:
    """Open option positions (any product) on these exchanges to close; held=True returns the ones kept instead."""
    from core import positional
    today = today or date.today()
    net = (kite.positions() or {}).get("net", []) or []
    rows = [p for p in net if p.get("exchange") in exchanges and int(p.get("quantity") or 0) != 0
            and str(p.get("tradingsymbol", "")).endswith(("CE", "PE"))]
    return [p for p in rows if positional.is_held(p, today) == held]


def legs_of(rows: list[dict]) -> list[dict]:
    """One leg per symbol, side and product (closed in that product, exactly that quantity)."""
    agg: dict[tuple, dict] = {}
    for p in rows:
        q = int(p["quantity"])
        side = "BUY" if q > 0 else "SELL"             # BUY = long, as the entry leg would be written
        key = (p["tradingsymbol"], side, p.get("product") or "NRML")
        leg = agg.setdefault(key, {"tradingsymbol": p["tradingsymbol"], "exchange": p["exchange"],
                                   "transaction_type": side, "quantity": 0, "product": key[2]})
        leg["quantity"] += abs(q)
    return list(agg.values())


def describe(rows: list[dict]) -> str:
    return "\n".join(f"  {'LONG ' if int(p['quantity']) > 0 else 'SHORT'} {p['exchange']}:{p['tradingsymbol']} "
                     f"qty {abs(int(p['quantity']))} ({p.get('product') or '?'})" for p in rows)


def close_session(kite, order_mgr, s: dict) -> tuple[bool, str]:
    """Close every option position of one session. (all closed, message)."""
    from kite.safe_exit import close_legs
    rows = option_rows(kite, s["exchanges"], s.get("day"))
    if not rows:
        return True, f"{s['name']}: no option positions open."
    res = close_legs(kite, order_mgr, legs_of(rows), tag=TAG, use_net=False)
    left = option_rows(kite, s["exchanges"], s.get("day"))
    if not left:
        return True, f"{s['name']} square-off done. {res['message']}"
    return False, (f"{s['name']} square-off incomplete: {res['message']}\nStill open:\n{describe(left)}\n"
                   "Retrying every minute.")


def close_now(kite, order_mgr, name: str, today: date) -> str:
    """The "Close now" button."""
    if kite is None or order_mgr is None:
        return "Kestrel is not connected to Kite, so nothing was closed. Close your positions in Kite."
    for s in sessions_for(today):
        if s["name"] == name:
            return close_session(kite, order_mgr, s)[1]
    return f"No {name} session today."


def tick(kite, order_mgr, notify, now: datetime | None = None) -> list[str]:
    """Called every minute. Returns the events, for tests."""
    from scanner.options_chain import now_ist
    now = now or now_ist()
    today = now.date()
    m = now.hour * 60 + now.minute
    events = []
    for s in sessions_for(today):
        key = f"{today}-{s['name']}"
        if not (s["at"] - WARN_BEFORE_MIN <= m < s["end"]):
            continue
        if kite is None or order_mgr is None:
            if m >= s["at"] and f"{key}-nologin" not in _done:
                _done.add(f"{key}-nologin")
                notify(f"SQUARE-OFF NOT POSSIBLE · {s['name']} {_hhmm(s['at'])}: Kestrel is not logged in to Kite, "
                       "so it cannot see or close your positions. Close any open options in Kite yourself.")
                events.append("nologin")
            continue
        try:
            rows = option_rows(kite, s["exchanges"], s.get("day"))
        except Exception as e:
            logger.warning(f"Square-off: positions not read: {e}")
            continue
        if m < s["at"]:
            if rows and f"{key}-warn" not in _done:
                _done.add(f"{key}-warn")
                kept = option_rows(kite, s["exchanges"], today, held=True)
                notify(f"SQUARE-OFF at {_hhmm(s['at'])} · {s['name']} options will be closed (no cancel):\n"
                       f"{describe(rows)}" + (f"\nKept overnight (positional hold):\n{describe(kept)}" if kept else ""),
                       [[{"text": f"Close {s['name']} now", "callback_data": f"eodnow:{s['name']}"}]])
                events.append("warn")
            continue
        if not rows:
            if f"{key}-start" in _done and f"{key}-flat" not in _done:
                _done.add(f"{key}-flat")
                notify(f"{s['name']}: all option positions are closed.")
                events.append("flat")
            continue
        first = f"{key}-start" not in _done
        _done.add(f"{key}-start")
        try:
            ok, msg = close_session(kite, order_mgr, s)
        except Exception as e:
            ok, msg = False, f"{s['name']} square-off error: {e}"
        events.append("closed" if ok else "retry")
        if ok:
            _done.add(f"{key}-flat")
            notify(f"SQUARE-OFF · {msg}")
        elif first:
            notify(f"SQUARE-OFF · {msg}")
        if not ok and m >= s["end"] - URGENT_BEFORE_CLOSE_MIN and f"{key}-urgent" not in _done:
            _done.add(f"{key}-urgent")
            notify(f"URGENT · {s['name']} options are still open {s['end'] - m} min before the close and Kestrel "
                   f"could not close them. Close them in Kite NOW.\n{describe(option_rows(kite, s['exchanges']))}")
            events.append("urgent")
    return events
