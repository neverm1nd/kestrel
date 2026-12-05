"""
Live risk for every open option position, including trades placed directly in Kite.
Pure calculations on Kite's position rows. Black-Scholes is used for delta and the chance of
finishing in the money, with implied volatility solved from the last traded price.
These are risk measures, not trade advice.
"""
from __future__ import annotations

from math import log, sqrt

from scanner.options_chain import RISK_FREE_RATE, _norm_cdf, get_spot, implied_vol

EXPIRY_CLOSE_MIN = 15 * 60 + 30


def years_to_expiry(expiry, now) -> float:
    days = (expiry - now.date()).days
    minutes = days * 1440 + EXPIRY_CLOSE_MIN - (now.hour * 60 + now.minute)
    return max(minutes, 1) / (365 * 1440)


def delta_bs(spot: float, strike: float, t: float, iv_pct: float | None, is_call: bool) -> float | None:
    if not spot or not strike or t <= 0 or not iv_pct or iv_pct <= 0:
        return None
    sigma = iv_pct / 100
    d1 = (log(spot / strike) + (RISK_FREE_RATE + 0.5 * sigma * sigma) * t) / (sigma * sqrt(t))
    return _norm_cdf(d1) if is_call else _norm_cdf(d1) - 1


def position_row(pos: dict, inst: dict, spot: float | None, now) -> dict:
    qty = pos.get("quantity", 0)
    ltp = pos.get("last_price") or 0.0
    avg = pos.get("average_price") or 0.0
    k = inst["strike"]
    is_call = inst["instrument_type"] == "CE"
    t = years_to_expiry(inst["expiry"], now)
    iv = implied_vol(ltp, spot, k, t, is_call) if spot and ltp else None
    delta = delta_bs(spot, k, t, iv, is_call) if spot else None
    return {
        "tradingsymbol": pos["tradingsymbol"],
        "underlying": inst["name"],
        "side": "SHORT" if qty < 0 else "LONG",
        "quantity": qty,
        "strike": k,
        "type": inst["instrument_type"],
        "average_price": avg,
        "ltp": ltp,
        "pnl": round(pos.get("pnl") or 0.0, 2),
        "day_pnl": round(day_pnl(pos), 2),
        "kind": "option",
        "exchange": pos.get("exchange", "NFO"),
        "spot": spot,
        "distance_pct": round((k - spot) / spot * 100, 2) if spot else None,
        "iv": round(iv, 1) if iv else None,
        "delta": round(delta, 3) if delta is not None else None,
        "itm_chance_pct": round(abs(delta) * 100, 1) if delta is not None else None,
        "delta_units": round(delta * qty, 1) if delta is not None else None,
    }


def day_pnl(pos: dict) -> float:
    """Today's P&L for one Kite position row: Kite's m2m (marked from yesterday's close for carried
    positions). Kite's "pnl" is since entry, which would count earlier days' losses as today's."""
    v = pos.get("m2m")
    return float(v if v is not None else (pos.get("pnl") or 0.0))


def other_row(pos: dict) -> dict:
    qty = pos.get("quantity", 0)
    return {"tradingsymbol": pos["tradingsymbol"], "exchange": pos.get("exchange", ""), "kind": "other",
            "side": "SHORT" if qty < 0 else "LONG", "quantity": qty,
            "pnl": round(pos.get("pnl") or 0.0, 2), "day_pnl": round(day_pnl(pos), 2),
            "delta_units": None, "itm_chance_pct": None}


def summary(rows: list[dict], total_pnl: float, limit: float) -> dict:
    used = round(-total_pnl / limit * 100, 1) if limit and total_pnl < 0 else 0.0
    net_delta = round(sum(r["delta_units"] or 0 for r in rows), 1)
    worst = min(rows, key=lambda r: r["pnl"], default=None)
    return {"total_pnl": round(total_pnl, 2), "limit": limit, "limit_used_pct": used,
            "breached": bool(limit) and total_pnl <= -limit,
            "net_delta_units": net_delta, "open_options": sum(1 for r in rows if r.get("kind") == "option"),
            "open_positions": len(rows),
            "worst_position": worst["tradingsymbol"] if worst else None}


def build_snapshot(kite, instruments: list[dict], net: list[dict], limit: float, now) -> dict:
    """net: Kite's net positions. instruments: NFO/BFO rows. Returns rows and summary."""
    by_symbol = {r["tradingsymbol"]: r for r in instruments}
    spots: dict[str, float | None] = {}
    rows = []
    total = 0.0
    for pos in net:
        total += day_pnl(pos)            # closed-today rows too: their m2m is today's realised P&L
        if not pos.get("quantity"):
            continue
        inst = by_symbol.get(pos["tradingsymbol"])
        if not inst or inst.get("instrument_type") not in ("CE", "PE"):
            rows.append(other_row(pos))     # MCX, futures, anything else: P&L only, no option maths
            continue
        name = inst["name"]
        if name not in spots:
            spots[name] = get_spot(kite, name)
        rows.append(position_row(pos, inst, spots[name], now))
    return {"rows": rows, "summary": summary(rows, total, limit)}
