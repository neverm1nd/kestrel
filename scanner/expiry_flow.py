"""
Order-flow reader for expiry days: futures price action and volume, and option writing near ATM
and slightly out of the money. Pure logic. The caller supplies the chain rows and futures data.

Five signals, each +1 (bullish), -1 (bearish) or 0:
  1. Futures vs VWAP          price above today's VWAP = +1, below = -1
  2. Futures build-up         price up and OI up = long build-up (+1); price down and OI up = short build-up (-1)
  3. Futures volume           last 4 bars at least 1.2x the day's average volume, with the move's sign
  4. Writing near ATM         OI added at ATM to +3 calls vs ATM-3 to ATM puts. Put writing = support (+1),
                              call writing = resistance (-1). Needs one side at least 1.5x the other.
  5. Writing slightly OTM     same comparison at +4 to +6 calls and -4 to -6 puts

BULL needs a score of +2 or more, BEAR -2 or less, otherwise NEUTRAL.
Thresholds are reasoned starting points, not fitted to data. Test them before trusting them.
"""
from __future__ import annotations

UNKNOWN, BULL, BEAR, NEUTRAL = "UNKNOWN", "BULL", "BEAR", "NEUTRAL"
VOL_SURGE = 1.2
WRITING_DOMINANCE = 1.5
NEEDED = 2


def _added_oi(leg: dict | None) -> float:
    if not leg or leg.get("oi_change_pct") is None or not leg.get("oi"):
        return 0.0
    prev = leg["oi"] / (1 + leg["oi_change_pct"] / 100)
    return max(0.0, leg["oi"] - prev)


def _writing_signal(call_added: float, put_added: float) -> int:
    if put_added > 0 and put_added >= WRITING_DOMINANCE * call_added:
        return 1
    if call_added > 0 and call_added >= WRITING_DOMINANCE * put_added:
        return -1
    return 0


def classify_flow(rows: list[dict], spot: float | None, step: float, fut: dict | None) -> dict:
    if not rows or not spot or not step or not fut or fut.get("price") is None or not fut.get("vwap"):
        return {"regime": UNKNOWN, "score": 0, "signals": {}, "reasons": ["Flow data unavailable"]}
    rows = sorted(rows, key=lambda r: r["strike"])
    atm_k = min(rows, key=lambda r: abs(r["strike"] - spot))["strike"]

    def side_added(side: str, lo: float, hi: float) -> float:
        return sum(_added_oi(r.get(side)) for r in rows if lo <= r["strike"] <= hi)

    near_call = side_added("call", atm_k, atm_k + 3 * step)
    near_put = side_added("put", atm_k - 3 * step, atm_k)
    otm_call = side_added("call", atm_k + 4 * step, atm_k + 6 * step)
    otm_put = side_added("put", atm_k - 6 * step, atm_k - 4 * step)

    price, vwap = fut["price"], fut["vwap"]
    fut_oi, prev_oi = fut.get("oi") or 0, fut.get("prev_oi") or 0
    prev_close = fut.get("prev_close") or price
    move_up = price > prev_close
    move_down = price < prev_close
    oi_up = prev_oi and fut_oi > prev_oi

    signals = {
        "futures vs VWAP": 1 if price > vwap * 1.0005 else (-1 if price < vwap * 0.9995 else 0),
        "futures build-up": (1 if move_up and oi_up else -1 if move_down and oi_up else 0),
        "futures volume": ((1 if move_up else -1 if move_down else 0)
                           if fut.get("vol_ratio", 0) >= VOL_SURGE else 0),
        "writing near ATM": _writing_signal(near_call, near_put),
        "writing slightly OTM": _writing_signal(otm_call, otm_put),
    }
    score = sum(signals.values())
    if score >= NEEDED:
        regime = BULL
    elif score <= -NEEDED:
        regime = BEAR
    else:
        regime = NEUTRAL
    names = {1: "bullish", -1: "bearish", 0: "neutral"}
    reasons = [f"{k}: {names[v]}" for k, v in signals.items()]
    return {"regime": regime, "score": score, "signals": signals,
            "reasons": [f"Order flow {regime} (score {score:+d} of 5): " + "; ".join(reasons)],
            "facts": {"atm": atm_k, "near_call_added": round(near_call), "near_put_added": round(near_put),
                      "otm_call_added": round(otm_call), "otm_put_added": round(otm_put),
                      "vwap": round(vwap, 2)}}
