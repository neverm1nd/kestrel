"""
Portfolio watch for all open positions, including trades placed in Kite directly and MCX.

Runs 09:15-15:30, and until the MCX close (23:30 or 23:55) while an MCX position is open.
Risk report (checked every 10 minutes): only with open positions, only when P&L got worse; sent silently.
On a loss at or beyond the daily limit: an alert with Flatten now / Cancel; auto-flatten of all open
OPTIONS (NFO, BFO and MCX) after the countdown unless cancelled. Futures are listed, not closed.
"""
from __future__ import annotations

import logging
import time
from datetime import date

from scanner import position_risk as pr
from scanner import sessions
from scanner.options_chain import _instruments, now_ist, today_ist

logger = logging.getLogger(__name__)

REPORT_EVERY_SEC = 600
FLATTEN_COUNTDOWN_SEC = 120        # time to tap Cancel after a breach alert
MARKET_OPEN_MIN = 9 * 60 + 15
MARKET_CLOSE_MIN = 15 * 60 + 30
_last_report = 0.0
# Risk report: checked every 10 minutes, but sent only while option positions are open and only when
# today's P&L is worse than at the last report sent (a bigger loss or a smaller profit), by at least
# REPORT_MIN_DROP_INR. Unchanged or improving P&L sends nothing. The first check with positions open
# sends one report as the starting point.
REPORT_MIN_DROP_INR = 500
_last_sent_pnl: float | None = None
_last_sent_day: date | None = None
_breach_day: date | None = None    # the breach alert has gone out for this day
_pending_deadline: float | None = None
_cancelled_day: date | None = None


def snapshot(kite, limit: float) -> dict:
    net = (kite.positions() or {}).get("net", []) or []
    now = now_ist()
    snap = pr.build_snapshot(kite, _instruments(kite), net, limit, now)
    snap["updated_at"] = now.isoformat(timespec="seconds")
    snap["has_mcx"] = sessions.has_mcx(net)
    return snap


def report_text(snap: dict) -> str:
    s = snap["summary"]
    lines = [f"RISK REPORT · {snap['updated_at'][11:16]}",
             f"P&L today ₹{s['total_pnl']:,.0f} · limit ₹{s['limit']:,.0f} · used {s['limit_used_pct']}%",
             f"Net delta {s['net_delta_units']:,.0f} units"]
    for r in snap["rows"]:
        if r.get("kind") == "other":
            lines.append(f"{r['side']} {r.get('exchange', '')}:{r['tradingsymbol']} qty {r['quantity']} · "
                         f"today ₹{r.get('day_pnl', 0):,.0f} · since entry ₹{r['pnl']:,.0f}")
            continue
        lines.append(f"{r['side']} {r['strike']:g}{r['type']} qty {r['quantity']} · "
                     f"P&L since entry ₹{r['pnl']:,.0f} · spot {r['distance_pct']}% away · "
                     f"ITM chance {r['itm_chance_pct']}%")
    if not snap["rows"]:
        lines.append("No open positions.")
    return "\n".join(lines)


def should_report(pnl: float, last_sent: float | None) -> bool:
    """Send only if today's P&L fell by at least REPORT_MIN_DROP_INR since the last report sent."""
    return last_sent is None or pnl <= last_sent - REPORT_MIN_DROP_INR


def tick(kite, notify, limit: float, order_mgr=None, now=None, clock=time.time) -> None:
    """
    Called once a minute.
      - Risk report, checked every 10 minutes: only with open positions and only if P&L got worse.
      - On a breach: alert on Telegram with Flatten now and Cancel. The auto-flatten is armed
        only if that alert was delivered. It runs after FLATTEN_COUNTDOWN_SEC unless cancelled.
    """
    global _last_report, _breach_day, _pending_deadline, _last_sent_pnl, _last_sent_day
    now = now or now_ist()
    m = now.hour * 60 + now.minute
    if kite is None or not limit or now.weekday() >= 5 or m < sessions.MCX_OPEN_MIN:
        return
    today = today_ist()
    if not (MARKET_OPEN_MIN <= m < MARKET_CLOSE_MIN) and m >= sessions.mcx_close_min(today):
        return
    snap = snapshot(kite, limit)
    if snap.get("has_mcx"):
        if m >= sessions.mcx_close_min(today):
            return
    elif not (MARKET_OPEN_MIN <= m < MARKET_CLOSE_MIN):
        return                                         # outside equity hours with no MCX position open
    if clock() - _last_report >= REPORT_EVERY_SEC:
        _last_report = clock()
        pnl = snap["summary"]["total_pnl"]
        if not snap["rows"]:
            _last_sent_pnl = None                      # flat: next position opened starts a new baseline
        elif should_report(pnl, _last_sent_pnl if _last_sent_day == today else None):
            prev = _last_sent_pnl if _last_sent_day == today else None
            text = report_text(snap)
            if prev is not None:
                text += f"\nWorse by ₹{prev - pnl:,.0f} since the last report (₹{prev:,.0f})."
            sessions.quiet(notify, text)
            _last_sent_pnl, _last_sent_day = pnl, today

    if snap["summary"]["breached"] and _breach_day != today and _cancelled_day != today:
        minutes = FLATTEN_COUNTDOWN_SEC // 60
        delivered = notify(
            f"LIMIT BREACHED · P&L ₹{snap['summary']['total_pnl']:,.0f} against limit ₹{limit:,.0f}.\n"
            f"Auto flatten of ALL open options incl. MCX (shorts bought back first) in {minutes} minutes, "
            "unless you tap Cancel. Futures are not closed automatically.\n"
            "Flatten now closes them straight away.",
            [[{"text": "Flatten now", "callback_data": "flatten:all"}],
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
    opts = [p for p in net if inst.get(p["tradingsymbol"], {}).get("instrument_type") in ("CE", "PE")
            or (p.get("exchange") == "MCX" and p["tradingsymbol"].endswith(("CE", "PE")))]
    others = [p["tradingsymbol"] for p in net if p not in opts]
    from kite.safe_exit import close_legs
    legs = [{"tradingsymbol": p["tradingsymbol"], "exchange": p.get("exchange", "NFO"),
             "transaction_type": "SELL" if p["quantity"] < 0 else "BUY", "quantity": abs(int(p["quantity"]))}
            for p in opts]
    res = close_legs(kite, order_mgr, legs, tag="STS-FLATTEN")
    if not res["ok"]:
        return f"Flatten stopped: {res['message']}"
    note = f" Not closed (not options): {', '.join(others)}." if others else ""
    return f"Flatten done. {res['message']}{note}"
