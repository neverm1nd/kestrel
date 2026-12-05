"""
Portfolio watch for all open option positions, including trades placed in Kite directly.

Every 10 minutes during market hours: a risk report to Telegram.
On a loss at or beyond the daily limit: one alert with a "Flatten all" button.
Nothing is closed automatically. Flatten runs only after you tap the button.
"""
from __future__ import annotations

import logging
import time
from datetime import date

from scanner import position_risk as pr
from scanner.options_chain import _instruments, now_ist, today_ist

logger = logging.getLogger(__name__)

REPORT_EVERY_SEC = 600
FLATTEN_COUNTDOWN_SEC = 120        # time to tap Cancel after a breach alert
MARKET_OPEN_MIN = 9 * 60 + 15
MARKET_CLOSE_MIN = 15 * 60 + 30
_last_report = 0.0
_breach_day: date | None = None    # the breach alert has gone out for this day
_pending_deadline: float | None = None
_cancelled_day: date | None = None


def snapshot(kite, limit: float) -> dict:
    net = (kite.positions() or {}).get("net", []) or []
    now = now_ist()
    snap = pr.build_snapshot(kite, _instruments(kite), net, limit, now)
    snap["updated_at"] = now.isoformat(timespec="seconds")
    return snap


def report_text(snap: dict) -> str:
    s = snap["summary"]
    lines = [f"RISK REPORT · {snap['updated_at'][11:16]}",
             f"P&L today ₹{s['total_pnl']:,.0f} · limit ₹{s['limit']:,.0f} · used {s['limit_used_pct']}%",
             f"Net delta {s['net_delta_units']:,.0f} units"]
    for r in snap["rows"]:
        lines.append(f"{r['side']} {r['strike']:g}{r['type']} qty {r['quantity']} · "
                     f"P&L ₹{r['pnl']:,.0f} · spot {r['distance_pct']}% away · "
                     f"ITM chance {r['itm_chance_pct']}%")
    if not snap["rows"]:
        lines.append("No open option positions.")
    return "\n".join(lines)


def tick(kite, notify, limit: float, order_mgr=None, now=None, clock=time.time) -> None:
    """
    Called once a minute.
      - Risk report every 10 minutes.
      - On a breach: alert on Telegram with Flatten now and Cancel. The auto-flatten is armed
        only if that alert was delivered. It runs after FLATTEN_COUNTDOWN_SEC unless cancelled.
    """
    global _last_report, _breach_day, _pending_deadline
    now = now or now_ist()
    m = now.hour * 60 + now.minute
    if kite is None or not limit or not (MARKET_OPEN_MIN <= m < MARKET_CLOSE_MIN):
        return
    today = today_ist()
    snap = snapshot(kite, limit)
    if clock() - _last_report >= REPORT_EVERY_SEC:
        _last_report = clock()
        notify(report_text(snap), None)

    if snap["summary"]["breached"] and _breach_day != today and _cancelled_day != today:
        minutes = FLATTEN_COUNTDOWN_SEC // 60
        delivered = notify(
            f"LIMIT BREACHED · P&L ₹{snap['summary']['total_pnl']:,.0f} against limit ₹{limit:,.0f}.\n"
            f"Auto flatten of ALL open options at MARKET in {minutes} minutes, unless you tap Cancel.\n"
            "Flatten now closes them straight away.",
            [[{"text": "Flatten now (MARKET)", "callback_data": "flatten:all"}],
             [{"text": "Cancel auto-flatten", "callback_data": "cancelflat:all"}]])
        if delivered:
            _breach_day = today
            _pending_deadline = clock() + FLATTEN_COUNTDOWN_SEC
        # If the alert didn't reach Telegram, nothing is armed and the next minute retries.

    if _pending_deadline is not None and clock() >= _pending_deadline:
        _pending_deadline = None
        if order_mgr is not None:
            msg = flatten(kite, order_mgr)
            notify(f"AUTO FLATTEN · {msg}", None)


def flatten_now(kite, order_mgr) -> str:
    """Flatten Now button. Clears any pending auto-flatten."""
    global _pending_deadline
    _pending_deadline = None
    return flatten(kite, order_mgr)


def cancel_auto_flatten() -> str:
    """Cancel button. No auto-flatten for the rest of today."""
    global _pending_deadline, _cancelled_day
    _pending_deadline = None
    _cancelled_day = today_ist()
    return "Auto-flatten cancelled for today. Nothing was closed."


def flatten(kite, order_mgr) -> str:
    """Runs only after you tap Flatten all. Shorts are bought back first, then longs sold."""
    if kite is None or order_mgr is None:
        return "Kite or order manager not ready. Nothing closed."
    net = [p for p in ((kite.positions() or {}).get("net", []) or []) if p.get("quantity")]
    inst = {r["tradingsymbol"]: r for r in _instruments(kite)}
    opts = [p for p in net if inst.get(p["tradingsymbol"], {}).get("instrument_type") in ("CE", "PE")]
    others = [p["tradingsymbol"] for p in net if p not in opts]
    shorts = [p for p in opts if p["quantity"] < 0]
    longs = [p for p in opts if p["quantity"] > 0]
    for p in shorts:
        res = order_mgr.place_exit_order(tradingsymbol=p["tradingsymbol"], transaction_type="BUY",
                                         quantity=abs(p["quantity"]), order_type="MARKET",
                                         exchange=p.get("exchange", "NFO"), tag="STS-FLATTEN")
        if not res.get("success"):
            return (f"Stopped: buy-back of {p['tradingsymbol']} failed ({res.get('error')}). "
                    "Longs NOT sold. Check Positions now.")
    for p in longs:
        res = order_mgr.place_exit_order(tradingsymbol=p["tradingsymbol"], transaction_type="SELL",
                                         quantity=p["quantity"], order_type="MARKET",
                                         exchange=p.get("exchange", "NFO"), tag="STS-FLATTEN")
        if not res.get("success"):
            return (f"Shorts closed, but sell of {p['tradingsymbol']} failed ({res.get('error')}). "
                    "Check Positions now.")
    note = f" Not closed (not options): {', '.join(others)}." if others else ""
    return f"Flatten sent: {len(shorts)} short(s) bought back, {len(longs)} long(s) sold at MARKET.{note}"
