"""Max-loss guard for ALL open positions (manual and Kestrel, F&O, MCX, stocks): a Telegram alert when an
underlying's positions can lose more than risk.max_position_risk_pct of the account, or have no defined
maximum loss. Alert only: it never places, changes or cancels an order.

Maximum loss per underlying = worst P&L at expiry over all prices, from each position's average price:
options at intrinsic value, futures and stocks at the price itself. A position fully covered by a pending
stop-loss order counts its loss to the trigger instead (a gap through the stop can lose more). Positions in
different expiries of one underlying are combined at expiry values: an approximation for calendars.
"""
from __future__ import annotations

import logging
from datetime import date, time

logger = logging.getLogger(__name__)
REALERT_GROWTH = 1.25          # alert again the same day if the maximum loss grows by 25%+
_alerted: dict[tuple, float] = {}
_mcx_cache: dict = {}


def _intrinsic(kind: str, strike: float, s: float) -> float:
    if kind == "CE":
        return max(s - strike, 0.0)
    if kind == "PE":
        return max(strike - s, 0.0)
    return s


def max_loss(legs: list[dict], stops: list[float] | None = None) -> float | None:
    """legs: {kind: CE/PE/FUT/EQ, strike, qty (signed units), avg}. stops: fixed P&L of stop-covered
    positions (negative = loss). Returns the maximum loss in rupees (>= 0), or None if unlimited."""
    stops = stops or []
    fixed = sum(min(x, 0.0) for x in stops)
    if not legs:
        return round(-fixed, 2)
    high_slope = sum(l["qty"] for l in legs if l["kind"] in ("CE", "FUT", "EQ"))
    if high_slope < 0:
        return None                                  # loses without limit as the price rises
    levels = [l["strike"] for l in legs if l["kind"] in ("CE", "PE")] + \
             [l["avg"] for l in legs if l["kind"] in ("FUT", "EQ")]
    top = 3 * max(levels) if levels else 0.0
    grid = sorted({0.0, top, *levels})

    def pnl(s):
        return sum(l["qty"] * (_intrinsic(l["kind"], l.get("strike") or 0.0, s) - l["avg"]) for l in legs)

    worst = min(pnl(s) for s in grid)
    return round(max(0.0, -worst) - fixed, 2)


def settled(inst: dict, now) -> bool:
    """True for an option or future past its expiry close (15:30 IST on expiry day). Its outcome is fixed by
    settlement, so it is no longer open risk, even while the broker still lists it as an open position."""
    if inst.get("instrument_type") not in ("CE", "PE", "FUT"):
        return False
    exp = inst.get("expiry")
    if not exp:
        return False
    if isinstance(exp, str):
        exp = date.fromisoformat(exp)
    return exp < now.date() or (exp == now.date() and now.time() >= time(15, 30))


def _instrument_map(kite) -> dict[str, dict]:
    from scanner import options_chain as oc
    m = {r["tradingsymbol"]: r for r in oc._instruments(kite)}
    today = date.today()
    if _mcx_cache.get("day") != today:
        try:
            _mcx_cache.update(day=today, rows={r["tradingsymbol"]: r for r in kite.instruments("MCX")})
        except Exception as e:
            logger.warning(f"MCX instruments not loaded: {e}")
            _mcx_cache.update(day=today, rows={})
    return {**m, **_mcx_cache["rows"]}


def groups(net: list[dict], orders: list[dict], instruments: dict[str, dict]) -> dict[str, dict]:
    """Underlying -> {legs, stops, symbols}."""
    pending = {}
    for o in orders or []:
        if o.get("order_type") in ("SL", "SL-M") and o.get("status") in ("TRIGGER PENDING", "OPEN"):
            k = (o["tradingsymbol"], o["transaction_type"])
            pending.setdefault(k, []).append(o)
    out: dict[str, dict] = {}
    for p in net:
        q = int(p.get("quantity") or 0)
        if not q:
            continue
        sym = p["tradingsymbol"]
        inst = instruments.get(sym) or {}
        kind = inst.get("instrument_type") or ("EQ" if p.get("exchange") in ("NSE", "BSE") else "FUT")
        kind = "EQ" if kind not in ("CE", "PE", "FUT") else kind
        name = f"{inst.get('name') or sym} ({p.get('exchange')})"
        units = q * float(p.get("multiplier") or 1)
        avg = float(p.get("average_price") or 0)
        g = out.setdefault(name, {"legs": [], "stops": [], "symbols": []})
        g["symbols"].append(sym)
        exit_side = "SELL" if q > 0 else "BUY"
        sl = pending.get((sym, exit_side), [])
        if sl and sum(int(o.get("pending_quantity") or o.get("quantity") or 0) for o in sl) >= abs(q):
            trig = min(float(o.get("trigger_price") or 0) for o in sl) if q > 0 else \
                max(float(o.get("trigger_price") or 0) for o in sl)
            g["stops"].append(units * (trig - avg))
        else:
            g["legs"].append({"kind": kind, "strike": float(inst.get("strike") or 0), "qty": units, "avg": avg})
    return out


def check(net: list[dict], orders: list[dict], instruments: dict[str, dict], account_value: float,
          pct: float) -> list[dict]:
    limit = account_value * pct / 100
    out = []
    for name, g in groups(net, orders, instruments).items():
        ml = max_loss(g["legs"], g["stops"])
        if ml is None or ml > limit:
            out.append({"name": name, "max_loss": ml, "limit": round(limit), "symbols": g["symbols"],
                        "pct": None if ml is None else round(ml / account_value * 100, 2)})
    return out


def message(b: dict, account_value: float, pct: float) -> str:
    syms = ", ".join(b["symbols"][:4]) + (" ..." if len(b["symbols"]) > 4 else "")
    if b["max_loss"] is None:
        head = f"RISK: {b['name']} has NO defined maximum loss ({syms})."
        tail = "It loses without limit if the price keeps rising. Add a stop-loss or buy a hedge."
    else:
        head = (f"RISK: {b['name']} can lose ₹{b['max_loss']:,.0f} = {b['pct']:.1f}% of the account "
                f"({syms}).")
        tail = "Add a stop-loss, buy a hedge or reduce size."
    return (f"{head} Your rule: at most {pct:g}% (₹{b['limit']:,.0f} of ₹{account_value:,.0f}). {tail} "
            "Alert only: Kestrel did not change any order.")


def tick(kite, send, now) -> int:
    """Run in the 60-second watcher during market hours. Returns the number of alerts sent."""
    from core import account_pnl
    from scanner import trade_quality as tq
    if kite is None:
        return 0
    pct = float((tq.load_plan().get("risk") or {}).get("max_position_risk_pct") or 0)
    value = account_pnl.account_value()
    if not pct or not value:
        return 0
    net = (kite.positions() or {}).get("net", []) or []
    instruments = _instrument_map(kite)
    net = [p for p in net if not settled(instruments.get(p.get("tradingsymbol")) or {}, now)]
    if not any(p.get("quantity") for p in net):
        return 0
    try:
        orders = kite.orders() or []
    except Exception:
        orders = []
    sent = 0
    day = now.date().isoformat()
    for b in check(net, orders, instruments, value, pct):
        key = (day, b["name"])
        size = float("inf") if b["max_loss"] is None else b["max_loss"]
        last = _alerted.get(key)
        if last is not None and size < last * REALERT_GROWTH and not (size == float("inf") and last != size):
            continue
        _alerted[key] = size
        send(message(b, value, pct))
        sent += 1
    return sent
