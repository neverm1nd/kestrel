"""
15-minute chart reading for expiry days. Pure logic: takes today's completed 15-minute index bars.

Five signals per side, a direction needs at least 4 of 5:
  Bull: last close above 9-bar average, above 21-bar average, 9-bar above 21-bar,
        above the opening-range high (first 15-minute bar), last two lows rising.
  Bear: the mirror image, using the opening-range low and falling highs.
Otherwise NEUTRAL. Fewer than 3 completed bars is UNKNOWN.
"""
from __future__ import annotations

UNKNOWN, BULL, BEAR, NEUTRAL = "UNKNOWN", "BULL", "BEAR", "NEUTRAL"
MIN_BARS = 3
NEEDED = 4


def _ema(values: list[float], span: int) -> float:
    k = 2 / (span + 1)
    e = values[0]
    for v in values[1:]:
        e = v * k + e * (1 - k)
    return e


def classify_intraday(bars: list[dict]) -> dict:
    """bars: today's completed 15-minute bars, oldest first, each {"open","high","low","close"}."""
    if len(bars) < MIN_BARS:
        return {"regime": UNKNOWN, "reasons": [f"Need {MIN_BARS} completed 15-minute bars"]}
    closes = [b["close"] for b in bars]
    last = closes[-1]
    ema9 = _ema(closes, min(9, len(closes)))
    ema21 = _ema(closes, min(21, len(closes)))
    or_hi, or_lo = bars[0]["high"], bars[0]["low"]
    higher_lows = bars[-1]["low"] > bars[-2]["low"] > bars[-3]["low"]
    lower_highs = bars[-1]["high"] < bars[-2]["high"] < bars[-3]["high"]

    bull = {"above 9-bar average": last > ema9, "above 21-bar average": last > ema21,
            "9-bar above 21-bar": ema9 > ema21, "above opening-range high": last > or_hi,
            "higher lows": higher_lows}
    bear = {"below 9-bar average": last < ema9, "below 21-bar average": last < ema21,
            "9-bar below 21-bar": ema9 < ema21, "below opening-range low": last < or_lo,
            "lower highs": lower_highs}
    nb, nr = sum(bull.values()), sum(bear.values())
    if nb >= NEEDED:
        regime = BULL
        detail = [k for k, v in bull.items() if v]
    elif nr >= NEEDED:
        regime = BEAR
        detail = [k for k, v in bear.items() if v]
    else:
        regime = NEUTRAL
        detail = [f"bull signals {nb}/5, bear signals {nr}/5"]
    return {"regime": regime,
            "reasons": [f"15-minute chart {regime}: " + "; ".join(detail)],
            "facts": {"last": last, "ema9": round(ema9, 2), "ema21": round(ema21, 2),
                      "opening_range": [or_lo, or_hi], "bars": len(bars)}}
