"""Strike selection for expiry defined-risk trades (docs/expiry-defined-risk.md, section 1 and 8).

Pure functions only. Nothing here places, changes or closes an order. The expiry engine decides
whether to use these rules; until it does, they are a paper-mode check only.
"""
from __future__ import annotations

import math

DELTA_MIN = 0.12        # owner decision 8.1
DELTA_MAX = 0.15
MOVE_MIN_SIGMA = 1.0    # short strike at 1.0 to 1.5 one-sigma moves from spot (section 1)
MOVE_MAX_SIGMA = 1.5
MINUTES_PER_YEAR = 365 * 24 * 60


def expected_move(spot: float, vix_pct: float, minutes_to_expiry: float) -> float | None:
    """One-standard-deviation move in index points, from India VIX (annualised %) and time left."""
    if spot <= 0 or vix_pct is None or vix_pct <= 0 or minutes_to_expiry <= 0:
        return None
    t_years = minutes_to_expiry / MINUTES_PER_YEAR
    return spot * (vix_pct / 100.0) * math.sqrt(t_years)


def in_delta_band(abs_delta: float | None) -> bool:
    return abs_delta is not None and DELTA_MIN <= abs_delta <= DELTA_MAX


def in_move_band(strike: float, spot: float, sigma_move: float | None, is_call: bool) -> bool:
    """True when the strike sits 1.0 to 1.5 sigma away from spot on the correct side."""
    if sigma_move is None or sigma_move <= 0:
        return False
    distance = (strike - spot) if is_call else (spot - strike)
    if distance <= 0:
        return False
    sigmas = distance / sigma_move
    return MOVE_MIN_SIGMA <= sigmas <= MOVE_MAX_SIGMA


def select_short(rows: list[dict], spot: float, vix_pct: float, minutes_to_expiry: float,
                 is_call: bool) -> dict | None:
    """Pick the short strike that passes both the delta band and the expected-move band.

    rows: dicts with keys strike (float) and abs_delta (float). The caller computes delta
    (scanner/position_risk.delta_bs) so this function stays pure.
    Returns the candidate with the highest abs_delta that passes both bands, or None.
    """
    sigma_move = expected_move(spot, vix_pct, minutes_to_expiry)
    passing = [
        r for r in rows
        if in_delta_band(r.get("abs_delta"))
        and in_move_band(r["strike"], spot, sigma_move, is_call)
    ]
    if not passing:
        return None
    return max(passing, key=lambda r: r["abs_delta"])


def explain_rejection(rows: list[dict], spot: float, vix_pct: float, minutes_to_expiry: float,
                      is_call: bool) -> str:
    """Plain reason for the forward log when no strike qualifies (section 7 logs every block)."""
    sigma_move = expected_move(spot, vix_pct, minutes_to_expiry)
    if sigma_move is None:
        return "no expected move (VIX or time to expiry missing)"
    if not any(in_delta_band(r.get("abs_delta")) for r in rows):
        return f"no strike with delta {DELTA_MIN:.2f} to {DELTA_MAX:.2f}"
    if not any(in_move_band(r["strike"], spot, sigma_move, is_call) for r in rows):
        return (f"no strike {MOVE_MIN_SIGMA:.1f} to {MOVE_MAX_SIGMA:.1f} sigma from spot "
                f"(one sigma is {sigma_move:.0f} points)")
    return "no strike passes both bands together"


def shadow_report(short_legs: list[dict], spot: float, vix_pct: float | None,
                  minutes_to_expiry: float) -> dict:
    """Would the new delta and move rules pass for each short leg? Record only; never blocks a trade.

    short_legs: dicts with strike, is_call, and iv (percent, from the option chain) for each SHORT leg.
    """
    from scanner.position_risk import delta_bs

    sigma_move = expected_move(spot, vix_pct, minutes_to_expiry) if vix_pct else None
    t_years = minutes_to_expiry / MINUTES_PER_YEAR if minutes_to_expiry > 0 else 0.0
    legs = []
    for leg in short_legs:
        d = delta_bs(spot, leg["strike"], t_years, leg.get("iv"), leg["is_call"])
        abs_d = abs(d) if d is not None else None
        legs.append({
            "strike": leg["strike"],
            "abs_delta": round(abs_d, 4) if abs_d is not None else None,
            "delta_ok": in_delta_band(abs_d),
            "move_ok": in_move_band(leg["strike"], spot, sigma_move, leg["is_call"]),
        })
    would_pass = bool(legs) and all(l["delta_ok"] and l["move_ok"] for l in legs)
    return {"would_pass": would_pass, "one_sigma_points": round(sigma_move, 1) if sigma_move else None,
            "legs": legs}
