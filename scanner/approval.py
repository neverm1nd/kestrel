"""
The one approval path, used by Telegram buttons and the dashboard's Approve button alike.

- A proposal older than its approval window is refused (prices move; a stale limit is a different trade).
- Order style (limit / mixed / market) is applied, then the order manager places it safely.
- A placed 9:30 pick gets its trailing stop. Other trades are not given per-leg stops: a stop on one leg
  of a spread can sell the hedge and leave a naked short.
"""
from __future__ import annotations

import logging
from datetime import date, datetime

logger = logging.getLogger(__name__)

DEFAULT_TTL_SEC = 900


def _has_listed_options(kite, underlying: str) -> bool:
    """True for a stock whose options are listed on NFO/BFO (the names the option chain uses)."""
    from scanner import options_chain as oc
    try:
        return any(r.get("name") == underlying and r.get("instrument_type") in ("CE", "PE")
                   for r in oc._instruments(kite))
    except Exception as e:
        logger.warning(f"Option listing check failed for {underlying}: {e}")
        return False


def _spot_now(kite, underlying: str):
    """Live index spot for the guard, or None if it cannot be read."""
    # The full index table (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, NIFTYNXT50, SENSEX). A narrower table here
    # made the guard refuse every MIDCPNIFTY order as "cannot read the spot".
    from scanner.options_chain import SPOT_SYMBOLS
    if kite is None:
        return None
    pair = SPOT_SYMBOLS.get(underlying)
    if not pair and _has_listed_options(kite, underlying):
        pair = ("NSE", underlying)          # a stock with listed options: its NSE price is the spot
    if not pair:
        return None
    sym = f"{pair[0]}:{pair[1]}"
    try:
        return next(iter(kite.quote([sym]).values()), {}).get("last_price") or None
    except Exception as e:
        logger.warning(f"Spot quote failed for the approval guard: {e}")
        return None


def _dte(expiry: str) -> int | None:
    from scanner.options_chain import today_ist
    try:
        return (date.fromisoformat(expiry) - today_ist()).days
    except (TypeError, ValueError):
        return None


def age_sec(prop) -> float:
    try:
        return (datetime.now() - datetime.fromisoformat(prop.timestamp)).total_seconds()
    except Exception:
        return float("inf")


def proposal_ttl_sec(prop) -> float:
    """Approval window by DTE: 10 min at 3+ DTE, 5 at 1-2, 2 at 0. The same for every approval path."""
    from scanner import order_rules
    from scanner.options_chain import today_ist
    try:
        dte = (date.fromisoformat(prop.expiry) - today_ist()).days
    except (TypeError, ValueError):
        dte = None
    return order_rules.ttl_minutes(dte) * 60


def entry_block(prop, kite, now=None) -> str | None:
    """Why a new entry may not be placed now, or None. Used by every approval path (dashboard, Trade tab,
    Telegram, morning picks). Exits never come through here."""
    from scanner import order_rules as rules
    from scanner import trade_engine as te
    from scanner.options_chain import now_ist
    now = now or now_ist()
    m = now.hour * 60 + now.minute
    if not rules.in_execution_window(m):
        return (f"entries run 09:25 to 15:15 IST, it is {now.strftime('%H:%M')} now.")
    if prop.strategy in rules.SHORT_PREMIUM:
        last, prev = te._india_vix_quote(kite)
        chg = rules.vix_change_pct(last, prev)
        if rules.short_premium_blocked(prop.strategy, chg):
            return (f"India VIX is up {chg:.1f}% on the day (short premium blocked at {rules.VIX_SPIKE_PCT:.0f}%)."
                    if chg is not None else "India VIX unavailable, so short premium is blocked.")
    return None


def approve(order_mgr, kite, pid: str, style: str = "limit", emotion: str = "calm",
            ttl_sec: float | None = None) -> dict:
    """The one shared approval path: dashboard Approve, Trade tab Approve, Telegram OK and morning picks.
    Checks, in order: execution window and VIX guard, approval window (by DTE), spot guard.
    Returns {"ok": bool, "message": str, "result": dict | None}."""
    if order_mgr is None:
        return {"ok": False, "message": "Order manager not ready. Log in to Kite first.", "result": None}
    prop = order_mgr.get_proposal(pid)
    if prop is None:
        return {"ok": False, "message": f"{pid} not found. Nothing was placed.", "result": None}
    block = entry_block(prop, kite)
    if block:
        return {"ok": False, "message": f"{pid} not placed: {block} Nothing was placed.", "result": None}
    if ttl_sec is None:
        ttl_sec = proposal_ttl_sec(prop)
    if prop.status.value == "pending" and age_sec(prop) > ttl_sec:
        order_mgr.reject_proposal(pid, f"Expired: not approved within {ttl_sec / 60:.0f} minutes")
        return {"ok": False, "result": None,
                "message": f"{pid} has expired ({ttl_sec / 60:.0f}-minute window). Nothing was placed."}
    if prop.status.value == "pending":
        from scanner import order_rules as rules
        dte = _dte(prop.expiry)
        ref = prop.spot_at_entry
        now_spot = _spot_now(kite, prop.underlying)
        if now_spot is None:
            return {"ok": False, "stale": False, "result": None,
                    "message": f"{pid}: cannot read the {prop.underlying} spot to check the price. Nothing was placed."}
        if rules.spot_blocked(ref, now_spot, dte):
            moved = (now_spot - ref) / ref * 100 if ref else 0.0
            order_mgr.refresh_proposal(pid, now_spot)
            mins = rules.ttl_minutes(dte)
            return {"ok": False, "stale": True, "result": None,
                    "message": (f"{pid}: {prop.underlying} spot moved {moved:+.2f}% since the proposal "
                                f"(limit {rules.spot_limit_pct(dte):.2f}%). Nothing was placed. "
                                f"Fresh spot {now_spot:,.2f}. Confirm again within {mins} minutes.")}
        spread_block = _spread_block(kite, prop)
        if spread_block:
            return {"ok": False, "stale": False, "result": None,
                    "message": f"{pid} not placed: {spread_block} Nothing was placed. Try again when the book tightens."}
        if style == "market":
            for leg in prop.legs:
                leg.order_type = "MARKET"
        elif style in ("mixed", "limit"):
            for leg in prop.legs:
                if leg.transaction_type == "SELL":
                    leg.order_type = "MARKET" if style == "mixed" else "LIMIT"
    res = order_mgr.execute_proposal(pid, emotion=emotion)
    placed = len(res.get("placed") or [])
    if res.get("status") == "placed":
        extra = ""
        try:
            from scanner import morning_picks
            if morning_picks.is_pick(pid):
                extra = " " + (morning_picks.on_placed(kite, order_mgr, pid) or "")
        except Exception as e:
            logger.error(f"Trailing stop NOT started for {pid}: {e}")
            extra = " WARNING: the trailing stop could not be started. Set a stop in Kite yourself."
        warn = f" Note: {res['error']}" if res.get("error") else ""
        return {"ok": True, "result": res,
                "message": f"Placed {pid}: {placed} order(s) filled in Kite.{extra}{warn}"}
    if res.get("status") == "partial":
        return {"ok": False, "result": res,
                "message": (f"PARTLY placed {pid}: {res.get('error', '')}. Anything that filled was unwound "
                            "(see the unwind note). Check your positions in Kite now.")}
    return {"ok": False, "result": res,
            "message": f"NOT placed {pid}: {res.get('error') or 'unknown reason'}."}


def _spread_block(kite, prop) -> str | None:
    """The max-spread guard: the first leg whose book is too wide or one-sided, or None when all pass.
    Then the cost gate: the round-trip spread (entry and exit, all legs) must stay within
    max_spread.cost_pct_of_profit of the planned profit."""
    from scanner import exit_rules, order_rules
    from scanner import trade_quality as tq
    if kite is None:
        return "Kite is not connected, so the order book cannot be checked."
    spread_cost = 0.0
    priced = []
    for leg in prop.legs:
        key = f"{leg.exchange}:{leg.tradingsymbol}"
        try:
            q = (kite.quote([key]) or {}).get(key) or {}
        except Exception as e:
            return f"cannot read the order book for {key} ({e})."
        d = q.get("depth") or {}
        bid = float(((d.get("buy") or [{}])[0]).get("price") or 0)
        ask = float(((d.get("sell") or [{}])[0]).get("price") or 0)
        ok, why = exit_rules.spread_guard(bid, ask, float(q.get("last_price") or 0) or None)
        if not ok:
            return f"{key}: {why}."
        if ask > bid > 0:
            spread_cost += (ask - bid) * float(leg.quantity)     # half paid entering, half exiting
        mid = (bid + ask) / 2 if ask > bid > 0 else float(q.get("last_price") or 0)
        priced.append({"transaction_type": leg.transaction_type, "quantity": leg.quantity, "price": mid})
    from core import charges as statutory
    fees = statutory.round_trip_fees(priced, exchange=prop.legs[0].exchange if prop.legs else "NFO") if priced else 0.0
    cost = spread_cost + fees                                    # spread and statutory charges, round trip
    budget = float(((tq.load_plan().get("max_spread") or {}).get("cost_pct_of_profit", 20)))
    ok, why = order_rules.spread_cost_ok(cost, float(getattr(prop, "max_profit_inr", 0) or 0), budget)
    if not ok:
        return why + ". Nothing was placed."
    return None
