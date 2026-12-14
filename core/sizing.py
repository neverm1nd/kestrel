"""Position size from the account and the stop, and a 50/25/25 pyramid plan.

  budget       risk.max_position_risk_pct of the account value (Kite funds), e.g. 0.5%
  full lots    budget / (|entry - stop| x units per lot)
  pyramid      50% now; at +1R (R = entry-to-stop distance) move all stops to entry and add 25% with a stop at
               entry; at +2R move all stops to +1R and add the last 25% with a stop at +1R. Open risk is
               never above the budget and falls after each add. Never add to a losing position.
"""
from __future__ import annotations

import math

TRANCHES = (0.5, 0.25, 0.25)
# Rupees per 1-point move for ONE lot of MCX contracts (Kite quantity for MCX is in lots).
MCX_POINT_VALUE = {"GOLD": 100, "GOLDM": 10, "GOLDGUINEA": 1, "GOLDPETAL": 1, "SILVER": 30, "SILVERM": 5,
                   "SILVERMIC": 1, "CRUDEOIL": 100, "CRUDEOILM": 10, "NATURALGAS": 1250, "NATGASMINI": 250,
                   "COPPER": 2500, "ZINC": 5000, "ZINCMINI": 1000, "ALUMINIUM": 5000, "ALUMINI": 1000,
                   "LEAD": 5000, "LEADMINI": 1000}


def units_per_lot(inst: dict) -> float | None:
    """Rupees per 1-point move per lot; None if unknown (an MCX contract not in the table)."""
    if inst.get("exchange") == "MCX" or inst.get("segment", "").startswith("MCX"):
        return MCX_POINT_VALUE.get(str(inst.get("name") or "").upper())
    return float(inst.get("lot_size") or 0) or None


def budget(account_value: float, pct: float, event_multiplier: float = 1.0) -> float:
    """Rupee budget for a risk percentage. event_multiplier is 0.5 inside the event blackout (core/event_blackout)."""
    return account_value * pct / 100 * event_multiplier


def full_lots(entry: float, stop: float, per_lot: float, budget_inr: float) -> int:
    risk = abs(entry - stop) * per_lot
    return int(budget_inr // risk) if risk > 0 else 0


def split(n: int) -> list[int]:
    """Lots per tranche, 50/25/25, biggest first: 15 -> [8, 4, 3]; 1 -> [1]."""
    if n <= 1:
        return [n]
    a = math.ceil(n * TRANCHES[0])
    b = (n - a + 1) // 2
    return [x for x in (a, b, n - a - b) if x > 0]


def plan(side: str, entry: float, stop: float, per_lot: float, budget_inr: float, tick: float = 0.05) -> dict:
    """side BUY (stop below entry) or SELL (stop above). Prices are rounded to the tick."""
    sign = 1 if side == "BUY" else -1
    if (entry - stop) * sign <= 0:
        raise ValueError("the stop must be below the entry for a buy and above it for a sell")
    r = abs(entry - stop)
    n = full_lots(entry, stop, per_lot, budget_inr)
    lots = split(n)

    def px(x):
        return round(round(x / tick) * tick, 2)

    steps, held = [], 0
    for i, q in enumerate(lots):
        at = px(entry + sign * i * r)
        new_stop = px(stop if i == 0 else entry + sign * (i - 1) * r)
        steps.append({"step": i + 1, "at": at, "lots": q, "stop": new_stop,
                      "move_stops_to": None if i == 0 else new_stop, "held_before": held,
                      "open_risk": round(q * r * per_lot)})
        held += q
    return {"side": side, "entry": entry, "stop": stop, "r": round(r, 2), "per_lot": per_lot,
            "budget": round(budget_inr), "full_lots": n, "steps": steps}


def plan_text(name: str, p: dict, account_value: float, pct: float) -> str:
    unit = "lot" if p["full_lots"] == 1 else "lots"
    head = (f"{name} · {p['side']} · budget ₹{p['budget']:,.0f} ({pct:g}% of ₹{account_value:,.0f})\n"
            f"Stop {p['r']:g} points away = ₹{p['r'] * p['per_lot']:,.0f} a lot → full size {p['full_lots']} {unit}.")
    if not p["full_lots"]:
        return head + "\nToo big: even 1 lot risks more than the budget. Use a closer stop or a spread."
    lines = [head]
    for s in p["steps"]:
        if s["step"] == 1:
            lines.append(f"1) Now: {s['lots']} at {s['at']:g}, stop {s['stop']:g} · risk ₹{s['open_risk']:,.0f}")
        else:
            lines.append(f"{s['step']}) At {s['at']:g}: move all stops to {s['move_stops_to']:g}, add {s['lots']}, "
                         f"stop {s['stop']:g} · risk ₹{s['open_risk']:,.0f}")
    worse = "below" if p["side"] == "BUY" else "above"
    lines.append(f"Never add {worse} {p['entry']:g}. Kestrel alerts you at each level with a one-tap button "
                 "(NSE/BSE F&O) once the position and its stop-loss order are in Kite.")
    return "\n".join(lines)
