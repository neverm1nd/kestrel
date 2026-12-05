"""
Exit rules, replayed on a daily P&L path. Shared by the option backtester and the forward log, so both
judge trades the same way, and "kestrel" uses the live trailing stop's own ladder.

A path is a list of days after entry: {"pnl": P&L per unit at the close, "spot": underlying close,
"days_left": trading days to expiry, "final": True on the expiry/settlement day}.

Daily closes only: a stop that live trading hits intraday is hit here at that day's close, and the
peak (which moves the ladder) is the best close, not the best intraday price. So stops look somewhat
worse here than live and trailing locks somewhat rarer.
"""
from __future__ import annotations

import math

RULES = ("hold", "kestrel", "ladder", "tp50_sl50", "tp50", "exit_2d")
DESCRIBE = {
    "hold": "hold to expiry",
    "kestrel": "Kestrel live: stop at -50% of max loss, profit ladder, exit when the level breaks",
    "ladder": "stop at -50% of max loss and profit ladder, no level exit",
    "tp50_sl50": "take profit at 50% of max profit, stop at -50% of max loss",
    "tp50": "take profit at 50% of max profit, no stop",
    "exit_2d": "close 2 trading days before expiry, no stops",
}


def _ladder(peak: float, max_profit: float, max_loss: float, current: float | None) -> float:
    from scanner.trail_stop import ladder_stop
    return ladder_stop(peak, max_profit, max_loss, current)


def simulate(path: list[dict], max_profit: float, max_loss: float, rule: str,
             invalid_below: float | None = None, invalid_above: float | None = None) -> tuple[int, float, str]:
    """(index of the exit day, P&L per unit at exit, reason)."""
    if not path:
        raise ValueError("empty path")
    stop, peak = None, -math.inf
    for i, p in enumerate(path):
        pnl = p["pnl"]
        if p.get("final"):
            return i, pnl, "expiry"
        if rule == "hold":
            continue
        if rule in ("kestrel", "ladder"):
            peak = max(peak, pnl)
            stop = _ladder(peak, max_profit, max_loss, stop)
            if pnl <= stop:
                return i, pnl, "stop" if stop < 0 else "trail"
            if rule == "kestrel":
                s = p.get("spot")
                if s is not None and ((invalid_below and s < invalid_below) or (invalid_above and s > invalid_above)):
                    return i, pnl, "invalidated"
        elif rule in ("tp50_sl50", "tp50"):
            if max_profit and pnl >= 0.5 * max_profit:
                return i, pnl, "target"
            if rule == "tp50_sl50" and pnl <= -0.5 * max_loss:
                return i, pnl, "stop"
        elif rule == "exit_2d":
            if p.get("days_left", 99) <= 2:
                return i, pnl, "time"
        else:
            raise ValueError(f"unknown rule {rule}")
    return len(path) - 1, path[-1]["pnl"], "end"
