"""
Expiry-day regime: decides which defined-risk structure fits today, or none.

Evidence used
  Price trend and recent range drive the call. Index-level FII flows are weak and mixed:
  NSE/NYU research (Krishnan & Rangan) finds stock-level FII buying predicts lower later
  returns, and Acharya, Anshuman & Kumar (2014) report that daily FII-driven returns
  reverse within about two weeks. So FII flow is a veto, not a signal:
  it can stop a trade against heavy flows, but it never sets the direction on its own.

Map
  BULL      price above 20-day average, 5-day return >= +0.5%   -> bull put spread
  BEAR      price below 20-day average, 5-day return <= -0.5%   -> bear call spread
  RANGE     neither trend                                       -> iron condor
  VOLATILE  yesterday's range >= 1.8x the 10-day average, or a gap of 1% or more -> no trade

FII veto
  BULL with heavy FII selling (5-day change <= -FII_VETO_CONTRACTS)   -> RANGE
  BEAR with heavy FII buying  (5-day change >= +FII_VETO_CONTRACTS)   -> RANGE
  Calibrate FII_VETO_CONTRACTS from data/fii_fo.json before relying on it.

This module is pure logic. It takes daily bars and returns the regime with reasons.
"""
from __future__ import annotations

TREND_MIN_RET5_PCT = 0.5
RANGE_SHOCK_RATIO = 1.8
GAP_SHOCK_PCT = 1.0
FII_VETO_CONTRACTS = 20_000     # placeholder scale, calibrate on real data
MIN_BARS = 21

STRATEGY_FOR = {"BULL": "bull_put", "BEAR": "bear_call", "RANGE": "iron_condor", "VOLATILE": None,
                "UNKNOWN": None}


def classify(bars: list[dict], today_open: float | None, fii_5d: float | None) -> dict:
    """
    bars: completed daily bars, oldest first, each {"open","high","low","close"}.
    today_open: today's open price. fii_5d: 5-day FII index-futures change in contracts, or None.
    """
    if len(bars) < MIN_BARS or not today_open:
        return {"regime": "UNKNOWN", "strategy": None,
                "reasons": ["Not enough daily history or today's open"]}

    closes = [b["close"] for b in bars]
    last = bars[-1]
    ma20 = sum(closes[-20:]) / 20
    ret5 = (closes[-1] / closes[-6] - 1) * 100
    atr10 = sum(b["high"] - b["low"] for b in bars[-10:]) / 10
    range_ratio = (last["high"] - last["low"]) / atr10 if atr10 else 0.0
    gap = (today_open / closes[-1] - 1) * 100
    facts = {"ma20": round(ma20, 2), "ret5_pct": round(ret5, 2),
             "prev_range_x_avg": round(range_ratio, 2), "gap_pct": round(gap, 2),
             "fii_5d": fii_5d}

    if range_ratio >= RANGE_SHOCK_RATIO or abs(gap) >= GAP_SHOCK_PCT:
        return {"regime": "VOLATILE", "strategy": None, "facts": facts,
                "reasons": [f"Big-move risk: yesterday's range {range_ratio:.1f}x average, "
                            f"gap {gap:+.2f}%. No short-premium trade."]}

    reasons = []
    if closes[-1] > ma20 and ret5 >= TREND_MIN_RET5_PCT:
        regime = "BULL"
        reasons.append(f"Uptrend: spot above 20-day average, 5-day return {ret5:+.2f}%")
    elif closes[-1] < ma20 and ret5 <= -TREND_MIN_RET5_PCT:
        regime = "BEAR"
        reasons.append(f"Downtrend: spot below 20-day average, 5-day return {ret5:+.2f}%")
    else:
        regime = "RANGE"
        reasons.append(f"No clear trend: 5-day return {ret5:+.2f}%, spot vs 20-day average")

    if fii_5d is None:
        reasons.append("FII data unavailable: trend alone decides")
    elif regime == "BULL" and fii_5d <= -FII_VETO_CONTRACTS:
        regime = "RANGE"
        reasons.append(f"FII veto: heavy FII selling ({fii_5d:,.0f} contracts over 5 days) "
                       "against the uptrend, so no directional trade")
    elif regime == "BEAR" and fii_5d >= FII_VETO_CONTRACTS:
        regime = "RANGE"
        reasons.append(f"FII veto: heavy FII buying ({fii_5d:,.0f} contracts over 5 days) "
                       "against the downtrend, so no directional trade")
    else:
        reasons.append(f"FII 5-day change {fii_5d:,.0f} contracts: no veto")

    return {"regime": regime, "strategy": STRATEGY_FOR[regime], "facts": facts, "reasons": reasons}


def survived(strategy: str, bar: dict, open_px: float, buffer_pct: float = 0.5) -> bool:
    """
    Backtest proxy: did the short strikes stay out of the money for the day?
    bear_call survives if the high stays below open * (1 + buffer)
    bull_put survives if the low stays above open * (1 - buffer)
    iron_condor survives if both hold.
    """
    up = open_px * (1 + buffer_pct / 100)
    down = open_px * (1 - buffer_pct / 100)
    if strategy == "bear_call":
        return bar["high"] < up
    if strategy == "bull_put":
        return bar["low"] > down
    if strategy == "iron_condor":
        return bar["high"] < up and bar["low"] > down
    raise ValueError(f"unknown strategy {strategy}")


def combine(daily: dict, intraday: dict) -> dict:
    """
    A directional trade needs the daily and 15-minute readings to agree.
    Daily RANGE with 15-minute NEUTRAL gives an iron condor. Any other mix is CONFLICT: no trade.
    """
    d, i = daily["regime"], intraday["regime"]
    reasons = list(daily["reasons"]) + list(intraday["reasons"])
    if d in ("VOLATILE", "UNKNOWN"):
        return {"regime": d, "strategy": None, "reasons": reasons}
    if i == "UNKNOWN":
        return {"regime": "UNKNOWN", "strategy": None, "reasons": reasons}
    if d == "BULL" and i == "BULL":
        regime = "BULL"
    elif d == "BEAR" and i == "BEAR":
        regime = "BEAR"
    elif d == "RANGE" and i == "NEUTRAL":
        regime = "RANGE"
    else:
        return {"regime": "CONFLICT", "strategy": None,
                "reasons": reasons + [f"Daily {d} vs 15-minute {i}: they disagree, no trade"]}
    return {"regime": regime, "strategy": STRATEGY_FOR[regime], "reasons": reasons,
            "daily": d, "intraday": i}


def combine_intraday(chart: dict, flow: dict) -> dict:
    """15-minute chart and order flow must agree for a direction. Anything else is NEUTRAL or CONFLICT."""
    c, f = chart["regime"], flow["regime"]
    reasons = list(chart["reasons"]) + list(flow["reasons"])
    if c == "UNKNOWN" or f == "UNKNOWN":
        return {"regime": "UNKNOWN", "reasons": reasons}
    if c == f:
        return {"regime": c, "reasons": reasons}
    if {c, f} == {"BULL", "BEAR"}:
        return {"regime": "CONFLICT", "reasons": reasons + ["Chart and order flow point opposite ways"]}
    return {"regime": "CONFLICT", "reasons": reasons + [f"Chart {c}, order flow {f}: not in agreement"]}
