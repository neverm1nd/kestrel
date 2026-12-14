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


# Conviction tiers (per-trade risk, percent of capital). Applied only when the drawdown throttle is off.
TIER_PCT = {"LOW": 0.40, "STANDARD": 1.00, "HIGH": 1.50}


def conviction_tier(bias: float | None, dte: int | None, iv_rv: float | None, aligned_factors: int,
                    vwap_aligned: bool) -> dict:
    """HIGH: |bias| >= 0.55, 5+ factors aligned, 3+ DTE, IV-RV >= 2.0.
    STANDARD: 0.35 <= |bias| < 0.55, 2+ DTE, IV-RV >= 1.0, VWAP aligned.
    LOW: everything else (borderline bias, 0-1 DTE, weak IV-RV, or no VWAP alignment)."""
    b = abs(bias) if bias is not None else 0.0
    have_iv = iv_rv is not None and dte is not None
    high = have_iv and b >= 0.55 and aligned_factors >= 5 and dte >= 3 and iv_rv >= 2.0
    standard = have_iv and 0.35 <= b < 0.55 and dte >= 2 and iv_rv >= 1.0 and vwap_aligned
    tier = "HIGH" if high else "STANDARD" if standard else "LOW"
    return {"tier": tier, "risk_pct": TIER_PCT[tier], "bias": round(b, 3), "dte": dte,
            "iv_rv": iv_rv, "aligned_factors": aligned_factors, "vwap_aligned": vwap_aligned}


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
