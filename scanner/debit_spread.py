"""
Debit spreads for the DEBIT tag: Bull Call Debit Spread on a bullish side, Bear Put Debit Spread on a bearish side.

  Long leg (buy):  the strike whose delta is nearest LONG_DELTA (0.575, inside the 0.55-0.60 band): at or slightly
                   in the money. Calls are searched at or below spot, puts at or above spot. With no delta, ATM.
  Short leg (sell): the out-of-the-money strike whose delta is nearest SHORT_DELTA (0.275, inside 0.25-0.30).
                   With no delta, the strike beyond 1 x 1-SD expected move.
                   It sits at least MIN_WIDTH_STEPS strikes from the long leg.

Net debit = long premium - short premium (per unit). Gates and sizing:
  reward-to-risk = (width - net debit) / net debit must be at least MIN_RR (1.3).
  max loss per lot = net debit x lot size; lots = max risk / max loss per lot, capped at max_lots.
Execution: the BUY leg is listed first (order_manager places longs first); the SELL leg lowers the net debit.
Exits (scanner/exit_monitor.py): hard stop at 40% of the debit paid, and the 15m Supertrend / 5m VWAP technical alerts.
"""
from __future__ import annotations

import math
from datetime import date, datetime

from scanner import directional_credit as dc
from scanner import options_chain as oc
from scanner import position_risk as prk

LONG_DELTA = 0.575
SHORT_DELTA = 0.275
MIN_WIDTH_STEPS = 2
MIN_RR = 1.3


def reward_risk(width: float, net_debit: float) -> float:
    return (width - net_debit) / net_debit if net_debit > 0 else 0.0


def size_lots(net_debit: float, lot: int, max_risk_inr: float, max_lots: int) -> tuple[int, str | None]:
    """Lots so that the max loss (net debit x lot) fits the per-trade risk. Returns (lots, error)."""
    per_lot = net_debit * lot
    if per_lot <= 0:
        return 0, "Net debit is not positive"
    lots = min(math.floor(max_risk_inr / per_lot), max_lots)
    if lots < 1:
        return 0, f"One lot risks Rs {per_lot:,.0f}, above the Rs {max_risk_inr:,.0f} per-trade cap"
    return lots, None


def _scored(pool: list[dict], delta_of, is_call: bool, target: float) -> list[tuple]:
    """(distance from target, row, delta) for each row whose delta can be computed. Each delta is computed once."""
    out = []
    for r in pool:
        d = delta_of(r, is_call)
        if d is not None:
            out.append((abs(d - target), r, d))
    return out


def pick_legs(rows: list[dict], spot: float, side: str, step: float, delta_of, sd_points: float | None = None) -> dict:
    """Strikes for the two legs. rows: chain rows with 'strike' and 'call' / 'put' legs. delta_of(row, is_call) gives
    the absolute delta, or None when it cannot be computed. Pure apart from delta_of."""
    bull = side == "bull"
    leg_key = "call" if bull else "put"
    priced = [r for r in rows if r.get(leg_key) and r[leg_key].get("ltp")]
    if not priced or not step:
        return {"error": f"No {leg_key} strikes in the chain window"}

    # Long leg: at or slightly ITM (calls at or below spot, puts at or above spot), delta nearest LONG_DELTA.
    if bull:
        long_pool = [r for r in priced if r["strike"] <= spot + step / 2]
    else:
        long_pool = [r for r in priced if r["strike"] >= spot - step / 2]
    long_basis = "delta"
    scored = _scored(long_pool, delta_of, bull, LONG_DELTA)
    if scored:
        _, long_row, long_delta = min(scored, key=lambda s: s[0])
    else:
        long_basis = "ATM"
        long_row = min(priced, key=lambda r: abs(r["strike"] - spot))
        long_delta = None
    long_k = long_row["strike"]

    # Short leg: out of the money, at least MIN_WIDTH_STEPS strikes beyond the long leg, delta nearest SHORT_DELTA.
    min_gap = MIN_WIDTH_STEPS * step
    if bull:
        short_pool = [r for r in priced if r["strike"] > spot and r["strike"] >= long_k + min_gap]
    else:
        short_pool = [r for r in priced if r["strike"] < spot and r["strike"] <= long_k - min_gap]
    scored = _scored(short_pool, delta_of, bull, SHORT_DELTA)
    short_basis = "delta"
    if scored:
        _, short_row, short_delta = min(scored, key=lambda s: s[0])
    else:
        short_basis = "1-SD expected move"
        short_delta = None
        if not sd_points:
            return {"error": "No delta or expected move for the short leg"}
        target = spot + sd_points if bull else spot - sd_points
        pool = [r for r in short_pool] or []
        if not pool:
            return {"error": "No out-of-the-money strike at least the minimum width from the long leg"}
        short_row = min(pool, key=lambda r: abs(r["strike"] - target))
    short_k = short_row["strike"]
    return {"long_k": long_k, "short_k": short_k, "long_row": long_row, "short_row": short_row,
            "long_delta": long_delta, "short_delta": short_delta,
            "basis": {"long": long_basis, "short": short_basis}}


def build(kite, name: str, expiry: date, chain: dict, max_risk_inr: float, max_lots: int, side: str,
          now: datetime, available_margin: float | None = None) -> dict:
    """The debit spread for this side, ready for a proposal, or {error}. available_margin (Kite's live cash) caps
    the lots so that net debit x lot x lots never exceeds it. None means no cap."""
    spot = chain.get("spot")
    rows = chain.get("rows") or []
    if not spot or not rows:
        return {"error": "No spot or chain"}
    step = _step(rows)
    t = prk.years_to_expiry(expiry, now)
    bull = side == "bull"

    def delta_of(row, is_call):
        leg = row.get("call" if is_call else "put") or {}
        if not leg.get("ltp"):
            return None
        iv = oc.implied_vol(leg["ltp"], spot, row["strike"], t, is_call)
        d = prk.delta_bs(spot, row["strike"], t, iv, is_call)
        return abs(d) if d is not None else None

    sd = dc.expected_move(spot, chain.get("atm_iv"), expiry, now)
    pick = pick_legs(rows, spot, side, step, delta_of, sd_points=sd)
    if "error" in pick:
        return pick
    long_k, short_k = pick["long_k"], pick["short_k"]
    long_ltp = float(pick["long_row"]["call" if bull else "put"]["ltp"])
    short_ltp = float(pick["short_row"]["call" if bull else "put"]["ltp"])
    net_debit = round(long_ltp - short_ltp, 2)
    if net_debit <= 0:
        return {"error": "No net debit on this spread"}
    width = abs(short_k - long_k)
    rr = reward_risk(width, net_debit)
    if rr < MIN_RR:
        return {"error": f"Reward-to-risk {rr:.2f} is under {MIN_RR}: the debit {net_debit:.2f} is too high for a "
                         f"{width:g}-point spread"}

    opt_type = "CE" if bull else "PE"
    inst = [r for r in oc._instruments(kite) if r["name"] == name and r["expiry"] == expiry
            and r["instrument_type"] == opt_type]

    def find(k):
        return next((r for r in inst if abs(r["strike"] - k) < 0.01), None)
    l_inst, s_inst = find(long_k), find(short_k)
    if not l_inst or not s_inst:
        return {"error": "Could not match contracts in the instrument list"}
    lot = int(s_inst.get("lot_size") or 25)
    lots, err = size_lots(net_debit, lot, max_risk_inr, max_lots)
    if err:
        return {"error": err}
    if available_margin is not None:
        per_lot = net_debit * lot
        cash_lots = math.floor(available_margin / per_lot)
        if cash_lots < 1:
            return {"error": f"Available margin Rs {available_margin:,.0f} does not cover one lot "
                             f"(Rs {per_lot:,.0f} of debit)"}
        lots = min(lots, cash_lots)
    legs = [
        {"tradingsymbol": l_inst["tradingsymbol"], "exchange": l_inst["exchange"],
         "transaction_type": "BUY", "quantity": lot * lots, "price": long_ltp},
        {"tradingsymbol": s_inst["tradingsymbol"], "exchange": s_inst["exchange"],
         "transaction_type": "SELL", "quantity": lot * lots, "price": short_ltp},
    ]
    max_loss = net_debit * lot * lots
    return {
        "structure": "bull_call_debit" if bull else "bear_put_debit", "side": side,
        "long_strike": long_k, "short_strike": short_k, "width": width,
        "net_debit_per_unit": net_debit, "reward_risk": round(rr, 2),
        "long_delta": pick["long_delta"] and round(pick["long_delta"], 3),
        "short_delta": pick["short_delta"] and round(pick["short_delta"], 3),
        "strike_basis": pick["basis"],
        "lot_size": lot, "lots": lots, "lot": lot, "num_lots": lots,
        "max_loss_inr": round(max_loss, 0),
        "max_profit_inr": round((width - net_debit) * lot * lots, 0),
        "breakeven": round(long_k + net_debit, 2) if bull else round(long_k - net_debit, 2),
        "legs": legs,
    }


def _step(rows: list[dict]) -> float:
    strikes = sorted({r["strike"] for r in rows})
    diffs = [b - a for a, b in zip(strikes, strikes[1:]) if b > a]
    return min(diffs) if diffs else 0.0
