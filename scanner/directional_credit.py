"""
Short strike for a DIRECTIONAL CREDIT spread (0-1 DTE with a bias): a defined-risk credit spread on the bias side.

The short strike sits outside whichever of two levels is further from spot:
  - the 1-SD expected move (ATM implied vol over the time to expiry), and
  - the 15% touch strike from the probability model (levels/prob_live.py): the first distance at which the
    chance of touching the strike falls to 15% or less on that side.
If the probability model is unavailable, the 1-SD level is used and the basis says so.
"""
from __future__ import annotations

import logging
import math
from datetime import date, datetime

logger = logging.getLogger(__name__)
TOUCH_PROB = 0.15


def expected_move(spot: float, iv_pct: float | None, expiry: date, now: datetime) -> float | None:
    """One standard deviation over the time to expiry, in points."""
    from scanner import position_risk as prk
    if not spot or not iv_pct or iv_pct <= 0:
        return None
    t = prk.years_to_expiry(expiry, now)
    return spot * iv_pct / 100.0 * math.sqrt(t)


def touch_strike(records: list[dict], side: str, p: float = TOUCH_PROB) -> float | None:
    """Strike at the first distance where the touch probability on this side is at or below p.
    records: prob_model.live_table rows (distance_pct, call_strike, put_strike, p_touch_up, p_touch_down)."""
    key, strike = ("p_touch_up", "call_strike") if side == "bear" else ("p_touch_down", "put_strike")
    for r in sorted(records, key=lambda r: r["distance_pct"]):
        if float(r[key]) <= p:
            return float(r[strike])
    return None


def _round_out(x: float, step: float, side: str) -> float:
    """Round to a listed strike, away from spot: up for a call, down for a put."""
    q = x / step
    return math.ceil(q) * step if side == "bear" else math.floor(q) * step


def plan(spot: float, sd_points: float | None, touch: float | None, side: str, step: float,
         st_line: float | None = None) -> dict:
    """Short strike for the spread. Basis is whichever level is further from spot: the 1-SD expected move, the 15%
    touch strike, or the 15m Supertrend line (when it lies on the short side of spot)."""
    sd_level = None
    if sd_points:
        sd_level = spot + sd_points if side == "bear" else spot - sd_points
    st_ok = st_line is not None and ((st_line > spot) if side == "bear" else (st_line < spot))
    candidates = [(lvl, basis) for lvl, basis in ((sd_level, "1-SD expected move"), (touch, "15% touch strike"),
                                                  (st_line if st_ok else None, "15m Supertrend"))
                  if lvl is not None]
    if not candidates:
        return {"error": "No expected move or touch level for the directional credit spread"}
    if side == "bear":
        level, basis = max(candidates, key=lambda c: c[0])
    else:
        level, basis = min(candidates, key=lambda c: c[0])
    short = _round_out(level, step, side)
    return {"short_strike": short, "basis": basis, "sd_level": sd_level, "touch_level": touch,
            "sd_points": round(sd_points, 1) if sd_points else None}


def touch_records(symbol: str, spot: float, dte: int, today: date) -> tuple[list[dict] | None, str]:
    """Probability rows for this symbol from the live model. (records, note). Records None when unavailable."""
    try:
        from levels import prob_live
        entry = "open" if dte == 0 else "close"
        out = prob_live.live(symbol, entry, spot, today)
        return out.get("table") or None, f"touch model {entry} entry, for {out.get('for_date')}"
    except Exception as e:
        logger.warning(f"Touch probabilities unavailable for {symbol}: {e}")
        return None, f"touch model unavailable ({e})"
