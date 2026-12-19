"""Pure order rules: approval window, spot guard, limit-chase prices and partial-fill decisions.

Nothing here talks to Kite. The approval path and the executor call these functions, so they can be tested
on their own.
"""
TICK = 0.05                  # Kite tick for these prices
MIN_STEP = 0.10              # smallest price step per retry
SPREAD_STEP = 0.25           # retry step as a share of the bid-ask spread
FINAL_CROSS = 0.75           # final retry may move this share of the spread past mid
MAX_SLIPPAGE_PCT = 1.5       # never pay or receive more than this from mid
RETRY_SECONDS = 5            # a new price every 5 seconds: 4 attempts over 15 seconds


def ttl_minutes(dte: int | None) -> int:
    """Approval window: 10 minutes at 3 or more DTE, 5 at 1 to 2 DTE, 2 at 0 DTE. Unknown DTE gets 5."""
    if dte is None:
        return 5
    if dte >= 3:
        return 10
    if dte >= 1:
        return 5
    return 2


def spot_limit_pct(dte: int | None) -> float:
    """Largest spot move allowed before approval: 0.25%, or 0.15% on 0 DTE."""
    return 0.15 if dte == 0 else 0.25


def spot_blocked(reference: float, now: float | None, dte: int | None) -> bool:
    """True when the underlying has moved too far since the proposal was made, or cannot be checked."""
    if not reference or reference <= 0:
        return True
    if now is None or now <= 0:
        return True
    return abs(now - reference) / reference * 100 > spot_limit_pct(dte)


def round_tick(x: float) -> float:
    return round(round(x / TICK) * TICK, 2)


def chase_prices(bid: float, ask: float, side: str) -> list[float]:
    """Four limit prices for one leg, at t = 0, 5, 10 and 15 seconds.
    The first is the mid. Retries step by 25% of the spread (at least 0.10). The final retry may move
    75% of the spread past mid, and no attempt may be more than 1.5% from mid."""
    if side not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL")
    if bid <= 0 or ask <= 0 or ask < bid:
        raise ValueError("need a valid bid and ask")
    mid = (bid + ask) / 2
    spread = ask - bid
    step = max(MIN_STEP, SPREAD_STEP * spread)
    cap = mid * MAX_SLIPPAGE_PCT / 100
    offsets = [0.0, step, 2 * step, FINAL_CROSS * spread]
    sign = 1 if side == "BUY" else -1
    prices = []
    for o in offsets:
        off = min(o, cap)
        prices.append(round_tick(mid + sign * off))
    return prices


def leg_order(legs: list[dict]) -> list[dict]:
    """Buy legs first (the hedge), then sell legs (the short leg). The order inside each group is kept."""
    return ([l for l in legs if l.get("transaction_type") == "BUY"]
            + [l for l in legs if l.get("transaction_type") == "SELL"])


def partial_action(hedge_filled: bool, short_filled: bool) -> str | None:
    """A spread with the hedge filled and the short leg unfilled needs a decision now, not a retry."""
    if hedge_filled and not short_filled:
        return "alert_force_or_square_hedge"
    return None


# ---- Execution window, VIX spike guard, freeze-quantity slicing -------------------------------------

EXEC_START_MIN = 9 * 60 + 25     # 09:25 IST: no Telegram OK before this
EXEC_END_MIN = 15 * 60 + 15      # 15:15 IST: no Telegram OK after this
VIX_SPIKE_PCT = 8.0              # intraday India VIX up this much blocks new short premium
SHORT_PREMIUM = {"credit_spread", "iron_condor", "directional_credit"}
FREEZE_QTY = {"NIFTY": 1800, "BANKNIFTY": 600}   # NSE freeze quantity per order, in units


def in_execution_window(minutes: int) -> bool:
    """True from 09:25 to 15:15 IST inclusive, given minutes since midnight."""
    return EXEC_START_MIN <= minutes <= EXEC_END_MIN


def vix_change_pct(last: float | None, prev_close: float | None) -> float | None:
    """India VIX change on the day, in percent. None if either price is missing."""
    if not last or not prev_close or prev_close <= 0:
        return None
    return (last - prev_close) / prev_close * 100


def short_premium_blocked(strategy: str, vix_chg: float | None) -> bool:
    """A new short-premium proposal is blocked when VIX is up 8% or more on the day. Unknown VIX blocks too."""
    if strategy not in SHORT_PREMIUM:
        return False
    return vix_chg is None or vix_chg >= VIX_SPIKE_PCT


def freeze_qty(underlying: str) -> int | None:
    return FREEZE_QTY.get(underlying.upper())


def slice_batches(qty: int, freeze: int | None) -> list[int]:
    """Split an order quantity into chunks no bigger than the freeze quantity. Whole lots are kept intact
    only if the freeze is a multiple of the lot size (it is for these indices)."""
    if qty <= 0:
        return []
    if not freeze or qty <= freeze:
        return [qty]
    full, rest = divmod(qty, freeze)
    return [freeze] * full + ([rest] if rest else [])


def spread_cost_ok(spread_cost_inr: float, max_profit_inr: float, budget_pct: float) -> tuple[bool, str]:
    """Round-trip spread cost (entry and exit, all legs) against the planned profit. Blocks the trade when the
    cost takes more than budget_pct of the profit. Statutory charges are reported separately, not counted here."""
    if max_profit_inr <= 0:
        return False, "no planned profit to measure the spread cost against"
    cap = max_profit_inr * budget_pct / 100.0
    if spread_cost_inr > cap:
        return False, (f"spread cost Rs {spread_cost_inr:,.0f} is over {budget_pct:g}% of the planned profit "
                       f"(Rs {max_profit_inr:,.0f}, limit Rs {cap:,.0f})")
    return True, ""
