"""Profit-lock and gamma-guard rules for an open spread. Pure: they return what should happen.
The monitor decides whether to place anything; nothing here sends an order.

- Profit lock: once P&L reaches 35% of max profit the stop moves to breakeven; at 50% it trails and locks
  25% of max profit. The stop only ever moves in the trade's favour.
- Gamma guard: on 0 or 1 DTE after 13:00 IST, if spot is within 0.20% of any short strike, exit now.
"""
BE_AT = 0.35          # share of max profit that moves the stop to breakeven
TRAIL_AT = 0.50       # share of max profit that starts trailing
TRAIL_LOCK = 0.25     # share of max profit kept once trailing
GAMMA_DIST_PCT = 0.20
GAMMA_AFTER_MIN = 13 * 60


def locked_profit(pnl: float | None, max_profit: float | None) -> float | None:
    """Profit (INR) the stop should lock now, or None if no lock applies yet. 0.0 means breakeven."""
    if pnl is None or not max_profit or max_profit <= 0:
        return None
    share = pnl / max_profit
    if share >= TRAIL_AT:
        return TRAIL_LOCK * max_profit
    if share >= BE_AT:
        return 0.0
    return None


def next_lock(current: float | None, pnl: float | None, max_profit: float | None) -> float | None:
    """The lock to hold after this tick. Never lower than the current lock."""
    new = locked_profit(pnl, max_profit)
    if new is None:
        return current
    if current is None:
        return new
    return max(current, new)


def gamma_exit(spot: float | None, short_strikes: list[float], dte: int | None, now_min: int) -> bool:
    """True when the position should be closed now for gamma: 0-1 DTE, after 13:00, spot within 0.20%
    of a short strike."""
    if not spot or dte is None or dte > 1 or now_min < GAMMA_AFTER_MIN or not short_strikes:
        return False
    nearest = min(abs(spot - k) / spot * 100 for k in short_strikes)
    return nearest <= GAMMA_DIST_PCT
