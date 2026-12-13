"""Pick the index for a proposal from the three candidates. Pure: the caller supplies the readings.

- Bullish: the strongest intraday move. Bearish: the weakest.
- Neutral (iron condor): the highest IV - RV spread.
A candidate with no reading for the metric is skipped.
"""

def pick_index(rows: list[dict], direction: str) -> str | None:
    """rows: [{"name": str, "intraday_pct": float|None, "iv_rv": float|None}]. direction: bullish/bearish/neutral."""
    if direction == "neutral":
        key, pick = "iv_rv", max
    elif direction == "bullish":
        key, pick = "intraday_pct", max
    elif direction == "bearish":
        key, pick = "intraday_pct", min
    else:
        return None
    usable = [r for r in rows if isinstance(r.get(key), (int, float))]
    if not usable:
        return None
    return pick(usable, key=lambda r: r[key])["name"]
