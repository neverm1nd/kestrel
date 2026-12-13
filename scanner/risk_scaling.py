"""Drawdown-adjusted risk and the loss-streak pause. Pure rules: the caller supplies the numbers.

- Risk per trade is BASE_RISK_PCT of capital, halved to SCALED_RISK_PCT while the month's drawdown
  is above DD_SCALE_AT.
- After STREAK consecutive losing trades, new proposals are paused for PAUSE_HOURS from the last loss.
"""
from datetime import datetime, timedelta

BASE_RISK_PCT = 1.0
SCALED_RISK_PCT = 0.5
DD_SCALE_AT = 2.0
STREAK = 3
PAUSE_HOURS = 24


def monthly_drawdown_pct(monthly_pnl: float, capital: float) -> float:
    """Loss this month as a percent of capital. Profit gives 0."""
    if not capital or capital <= 0:
        return 0.0
    return max(0.0, -monthly_pnl) / capital * 100


def risk_pct(monthly_dd_pct: float, base: float = BASE_RISK_PCT, scaled: float = SCALED_RISK_PCT,
             at: float = DD_SCALE_AT) -> float:
    """Risk per trade in percent: base, or scaled once the month's drawdown is above `at` percent."""
    return scaled if monthly_dd_pct > at else base


def streak_pause_until(closed: list[tuple[datetime, float]], now: datetime, streak: int = STREAK,
                       hours: int = PAUSE_HOURS) -> datetime | None:
    """closed: (exit time, realised P&L) for closed trades. Returns the time the pause ends, or None."""
    if len(closed) < streak:
        return None
    last = sorted(closed, key=lambda t: t[0])[-streak:]
    if all(pnl < 0 for _, pnl in last):
        until = last[-1][0] + timedelta(hours=hours)
        return until if now < until else None
    return None
