"""Strategy tag from the Day Bias score and IV - RV. Same rules as the Day Trend card (DayTrend.jsx regimeTag).

The engine uses the tag to pick its checklist: DEBIT / DIRECTIONAL and the credit-side tags each get their own.
"""
LEAN = 0.25          # |bias| at or above this is a lean
TAG_BAND = 0.25      # |bias| at or above this is a directional call (same as LEAN: no dead zone)
SPREAD_SELL = 1.5    # IV - RV above this sells premium with no bias

DEBIT = "DEBIT / DIRECTIONAL"
DIRECTIONAL_CREDIT = "DIRECTIONAL CREDIT"   # 0-1 DTE bias: a defined-risk credit spread on the bias side
SELL = "SELL PREMIUM"
CREDIT = "CREDIT SPREADS"
CHOP = "NO-TRADE / CHOP"
DEBIT_MIN_SCORE = 0.55    # DEBIT only on a strong bias ...
DEBIT_MIN_DTE = 2         # ... and with 2 or more days to expiry


def strategy_tag(score: float | None, spread: float | None, dte: int | None = None) -> str | None:
    """Tag for the checklist. dte (days to expiry) gates the debit: DEBIT needs |score| >= 0.55 and dte >= 2.
    On 0-1 DTE with a bias, a directional credit spread takes its place (a mild bias, 0.25 to 0.54, always
    takes it there). An unknown dte gets no debit or directional tag."""
    if score is None or spread is None:
        return None
    a = abs(score)
    if a < LEAN and spread > SPREAD_SELL:
        return SELL
    if a >= LEAN and spread > 0:
        return CREDIT
    if a >= TAG_BAND and spread <= 0:
        if dte is None:
            return None
        if dte >= DEBIT_MIN_DTE and a >= DEBIT_MIN_SCORE:
            return DEBIT
        if dte <= 1:
            return DIRECTIONAL_CREDIT
        return None
    if a < LEAN and spread <= 0:
        return CHOP
    return None   # between the rules: no tag, default checklist
