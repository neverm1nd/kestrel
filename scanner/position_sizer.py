"""Volatility-adjusted lot sizing. Advisory: it recommends a lot count and places nothing.

Risk budget = capital x risk %. The stop distance is the 1-SD expected move, so one lot's risk is the
expected move in points x lot size. Base lots = budget / risk per lot, rounded down. The lots are then
halved when India VIX is above 16 and again when the strategy regime is NO-TRADE / CHOP.
"""
import math

VIX_HALVE = 16.0
CHOP_TAG = "NO-TRADE / CHOP"


def vol_size(capital: float, risk_pct: float, lot_size: int, expected_move: float,
             vix: float | None, regime_tag: str | None) -> dict:
    if not (capital and capital > 0):
        return {"error": "Enter the account capital"}
    if risk_pct not in (1.0, 2.0):
        return {"error": "Risk per trade must be 1% or 2%"}
    if not (lot_size and lot_size > 0):
        return {"error": "Enter the lot size"}
    if not (expected_move and expected_move > 0):
        return {"error": "No 1-SD expected move yet. It is captured at 09:20 or on Sync all."}

    budget = capital * risk_pct / 100
    risk_per_lot = expected_move * lot_size
    base = math.floor(budget / risk_per_lot)
    scale, notes = 1.0, []
    if vix is not None and vix > VIX_HALVE:
        scale *= 0.5
        notes.append(f"India VIX {vix:.2f} is above {VIX_HALVE:g}: lots halved")
    if regime_tag == CHOP_TAG:
        scale *= 0.5
        notes.append("Regime is NO-TRADE / CHOP: lots halved")
    lots = math.floor(base * scale)
    return {
        "lots": lots,
        "base_lots": base,
        "scale": scale,
        "risk_budget": round(budget, 2),
        "risk_per_lot": round(risk_per_lot, 2),
        "expected_move": round(expected_move, 2),
        "lot_size": lot_size,
        "notes": notes,
    }
