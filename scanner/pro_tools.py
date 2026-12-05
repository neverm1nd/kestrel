"""
Professional toolkit (Kestrel): expiry read, expected move, payoff grid,
portfolio Greeks, basket margin and journal statistics. Analysis only. Nothing
here places an order.
"""
from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime, timedelta

from scanner.options_chain import (
    EXPIRY_TIME, IST, RISK_FREE_RATE, _instruments, _norm_cdf, build_chain,
    get_spot, implied_vol, now_ist, today_ist,
)
from core.risk_manager import DB_PATH


def _pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def _nearest_expiry(kite, name: str):
    today = today_ist()
    rows = [r for r in _instruments(kite) if r["name"] == name
            and r["instrument_type"] in ("CE", "PE") and r["expiry"] >= today]
    return min((r["expiry"] for r in rows), default=None)


# ── Expiry read ───────────────────────────────────────────────────

def expiry_read(kite, name: str) -> dict:
    expiry = _nearest_expiry(kite, name)
    if not expiry:
        return {"error": f"No live {name} expiry"}
    c = build_chain(kite, name, expiry, window=10)
    if "error" in c:
        return c
    spot, rows = c["spot"], c["rows"]
    atm = next((r for r in rows if r["is_atm"]), None)
    straddle = None
    if atm and atm.get("call") and atm.get("put"):
        straddle = round((atm["call"]["ltp"] or 0) + (atm["put"]["ltp"] or 0), 2)
    em_up = round(spot + straddle, 2) if straddle else None
    em_dn = round(spot - straddle, 2) if straddle else None

    calls = [r for r in rows if r.get("call") and r["strike"] > spot]
    puts = [r for r in rows if r.get("put") and r["strike"] < spot]
    call_wall = max(calls, key=lambda r: r["call"]["oi"])["strike"] if calls else None
    put_wall = max(puts, key=lambda r: r["put"]["oi"])["strike"] if puts else None

    checks = [
        {"name": "Spot inside both OI walls", "passed": bool(call_wall and put_wall)},
        {"name": "Call wall beyond expected upper move",
         "passed": None if not (call_wall and em_up) else call_wall >= em_up},
        {"name": "Put wall beyond expected lower move",
         "passed": None if not (put_wall and em_dn) else put_wall <= em_dn},
        {"name": "Spot within half the expected move of max pain",
         "passed": None if not (straddle and c.get("max_pain")) else abs(spot - c["max_pain"]) <= straddle / 2},
        {"name": "PCR between 0.7 and 1.3 (no extreme positioning)",
         "passed": None if c.get("pcr") is None else 0.7 <= c["pcr"] <= 1.3},
        {"name": "Before 13:30 IST (gamma rises after this)",
         "passed": now_ist().hour * 60 + now_ist().minute < 13 * 60 + 30},
        {"name": "Expiry day", "passed": c["days_left"] == 0},
    ]
    applicable = [x for x in checks if x["passed"] is not None]
    good = sum(1 for x in applicable if x["passed"])

    near_call = call_wall and straddle and (call_wall - spot) < straddle * 0.5
    near_put = put_wall and straddle and (spot - put_wall) < straddle * 0.5
    if near_call or near_put:
        read = "TREND-RISK"
        family = ("Price is pressing into a wall. Avoid selling premium on the threatened side. "
                  "A directional debit spread fits only if you want the move.")
    elif call_wall and put_wall and straddle:
        read = "RANGE-LEANING"
        family = ("Spot sits well inside both walls. Defined-risk range structures outside the walls "
                  "(for example an iron condor) fit this read. Naked positions carry unlimited risk.")
    else:
        read = "UNCLEAR"
        family = "Walls or expected move are missing. Stay flat or use very small size."

    return {
        "underlying": name, "expiry": c["expiry"], "days_left": c["days_left"], "spot": spot,
        "as_of": c["as_of"], "expected_move": {
            "straddle": straddle, "upper": em_up, "lower": em_dn,
            "pct": round(straddle / spot * 100, 2) if straddle else None},
        "call_wall": call_wall, "put_wall": put_wall, "max_pain": c.get("max_pain"),
        "pcr": c.get("pcr"), "checks": checks, "checks_passed": good, "checks_applicable": len(applicable),
        "read": read, "structure_family": family,
        "note": "This is a read of the chain, not an order. Each trade is your decision.",
    }


# ── Payoff grid ───────────────────────────────────────────────────

def payoff(legs: list[dict], lot_size: int, spot_mid: float, step: float = 50, span: int = 12) -> dict:
    """Expiry payoff of a multi-leg position across spot levels. Legs: strike, type (CE/PE), side (BUY/SELL), premium, lots."""
    if not legs:
        return {"error": "Add at least one leg"}
    grid = []
    for i in range(-span, span + 1):
        s = round(spot_mid + i * step, 2)
        total = 0.0
        for leg in legs:
            k = float(leg["strike"])
            intrinsic = max(0.0, s - k) if leg["type"].upper() == "CE" else max(0.0, k - s)
            sign = 1 if leg["side"].upper() == "BUY" else -1
            total += sign * (intrinsic - float(leg["premium"])) * lot_size * int(leg["lots"])
        grid.append({"spot": s, "pnl": round(total, 0)})
    pnls = [g["pnl"] for g in grid]
    breakevens = []
    for a, b in zip(grid, grid[1:]):
        if (a["pnl"] < 0) != (b["pnl"] < 0):
            breakevens.append(round((a["spot"] + b["spot"]) / 2, 0))
    return {
        "grid": grid, "max_in_range": max(pnls), "min_in_range": min(pnls),
        "breakevens_approx": breakevens,
        "net_premium_inr": round(sum((-1 if l["side"].upper() == "BUY" else 1) * float(l["premium"]) * lot_size * int(l["lots"]) for l in legs), 0),
        "note": "Expiry payoff only (intrinsic value). Before expiry the P&L will differ.",
    }


def basket_margin(kite, legs: list[dict], lot_size: int) -> dict:
    orders = []
    for leg in legs:
        orders.append({
            "exchange": leg.get("exchange", "NFO"), "tradingsymbol": leg["tradingsymbol"],
            "transaction_type": leg["transaction_type"], "variety": "regular", "product": "NRML",
            "order_type": "LIMIT", "quantity": int(leg["quantity"]), "price": float(leg["price"]),
        })
    try:
        res = kite.basket_order_margins(orders)
    except Exception as e:
        return {"error": f"Kite margin check failed: {e}"}
    return {"initial": res.get("initial"), "final": res.get("final"), "orders": res.get("orders")}


# ── Portfolio Greeks ──────────────────────────────────────────────

def portfolio_greeks(kite) -> dict:
    pos = (kite.positions() or {}).get("net", []) or []
    inst = {(r["tradingsymbol"], r["exchange"]): r for r in _instruments(kite)}
    spots: dict[str, float] = {}
    out, tot = [], {"delta": 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0}
    now = now_ist()
    for p in pos:
        if not p.get("quantity"):
            continue
        r = inst.get((p["tradingsymbol"], p["exchange"]))
        if not r or r["instrument_type"] not in ("CE", "PE"):
            out.append({"tradingsymbol": p["tradingsymbol"], "note": "not an option, skipped"})
            continue
        name = r["name"]
        if name not in spots:
            spots[name] = get_spot(kite, name) or 0
        S = spots[name]
        K = float(r["strike"])
        is_call = r["instrument_type"] == "CE"
        exp_dt = datetime.combine(r["expiry"], EXPIRY_TIME, IST)
        t = max((exp_dt - now).total_seconds(), 60) / (365 * 86400)
        ltp = p.get("last_price") or 0
        iv = implied_vol(ltp, S, K, t, is_call) if S and ltp else None
        qty = p["quantity"]
        if not iv or not S:
            out.append({"tradingsymbol": p["tradingsymbol"], "qty": qty, "note": "IV unavailable, Greeks skipped"})
            continue
        sig = iv / 100
        d1 = (math.log(S / K) + (RISK_FREE_RATE + 0.5 * sig * sig) * t) / (sig * math.sqrt(t))
        d2 = d1 - sig * math.sqrt(t)
        delta = _norm_cdf(d1) if is_call else _norm_cdf(d1) - 1
        gamma = _pdf(d1) / (S * sig * math.sqrt(t))
        vega = S * _pdf(d1) * math.sqrt(t) / 100
        theta_y = -(S * _pdf(d1) * sig) / (2 * math.sqrt(t))
        if is_call:
            theta_y -= RISK_FREE_RATE * K * math.exp(-RISK_FREE_RATE * t) * _norm_cdf(d2)
        else:
            theta_y += RISK_FREE_RATE * K * math.exp(-RISK_FREE_RATE * t) * _norm_cdf(-d2)
        row = {
            "tradingsymbol": p["tradingsymbol"], "qty": qty, "iv": round(iv, 2),
            "delta": round(delta * qty, 1), "gamma": round(gamma * qty, 5),
            "theta_per_day": round(theta_y / 365 * qty, 0), "vega_per_1pct": round(vega * qty, 0),
        }
        out.append(row)
        tot["delta"] += row["delta"]; tot["gamma"] += row["gamma"]
        tot["theta"] += row["theta_per_day"]; tot["vega"] += row["vega_per_1pct"]
    return {"positions": out, "total": {k: round(v, 2) for k, v in tot.items()},
            "delta_note": "Delta is in units of the underlying. Theta is per day, vega per 1% IV.",
            "as_of": now.strftime("%H:%M:%S")}


# ── Journal statistics ────────────────────────────────────────────

def journal_stats() -> dict:
    conn = sqlite3.connect(str(getattr(__import__("core.risk_manager", fromlist=["DB_PATH"]), "DB_PATH", DB_PATH)))
    rows = conn.execute("SELECT trade_date, strategy, pnl_net, followed_plan FROM trades WHERE status != 'OPEN' OR pnl_net != 0").fetchall()
    conn.close()
    if not rows:
        return {"trades": 0, "note": "No closed trades in the journal yet."}
    pnls = [r[2] or 0 for r in rows]
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x < 0]
    by_strategy: dict[str, list] = {}
    by_weekday: dict[str, list] = {}
    for d, strat, pnl, _ in rows:
        by_strategy.setdefault(strat or "unknown", []).append(pnl or 0)
        wd = datetime.fromisoformat(d).strftime("%a") if d else "?"
        by_weekday.setdefault(wd, []).append(pnl or 0)
    summarise = lambda xs: {"trades": len(xs), "net": round(sum(xs), 0), "avg": round(sum(xs) / len(xs), 0)}
    plan = [r[3] for r in rows if r[3] is not None]
    return {
        "trades": len(rows), "net": round(sum(pnls), 0),
        "win_rate": round(len(wins) / len(rows) * 100, 1),
        "avg_win": round(sum(wins) / len(wins), 0) if wins else 0,
        "avg_loss": round(sum(losses) / len(losses), 0) if losses else 0,
        "expectancy": round(sum(pnls) / len(pnls), 0),
        "followed_plan_pct": round(sum(1 for x in plan if x) / len(plan) * 100, 1) if plan else None,
        "by_strategy": {k: summarise(v) for k, v in by_strategy.items()},
        "by_weekday": {k: summarise(v) for k, v in by_weekday.items()},
    }
