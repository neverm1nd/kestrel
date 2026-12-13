"""Strategy tag from the Day Bias score and IV - RV. Same rules as the Day Trend card (DayTrend.jsx regimeTag).

The engine uses the tag to pick its checklist: DEBIT / DIRECTIONAL and the credit-side tags each get their own.
"""
LEAN = 0.25          # |bias| at or above this is a lean
TAG_BAND = 0.25      # |bias| at or above this is a directional call (same as LEAN: no dead zone)
SPREAD_SELL = 1.5    # IV - RV above this sells premium with no bias

DEBIT = "DEBIT / DIRECTIONAL"
SELL = "SELL PREMIUM"
CREDIT = "CREDIT SPREADS"
CHOP = "NO-TRADE / CHOP"


def strategy_tag(score: float | None, spread: float | None) -> str | None:
    if score is None or spread is None:
        return None
    a = abs(score)
    if a < LEAN and spread > SPREAD_SELL:
        return SELL
    if a >= LEAN and spread > 0:
        return CREDIT
    if a >= TAG_BAND and spread <= 0:
        return DEBIT
    if a < LEAN and spread <= 0:
        return CHOP
    return None   # between the rules: no tag, default checklist
