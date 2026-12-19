"""
Expiry-day engine. Builds a defined-risk structure chosen by scanner.expiry_regime.

Structures
  bear_call     sell a call above spot, buy one a few strikes higher
  bull_put      sell a put below spot, buy one a few strikes lower
  iron_condor   both of the above; only one side can lose at expiry, so risk is
                the wider wing less the total credit

Entry rules (every hard rule must pass; one failure means NO_TRADE)
  Window        entry between 10:00 and 14:30 IST
  VIX           India VIX below 20
  Expiry        nearest expiry only, one expiry trade per day
  Distance      each short strike at least 0.5% beyond spot on its side
  Pinning       call shorts at or above max pain; put shorts at or below it
  Liquidity     open interest >= 50,000 on every leg; bid-ask <= 5% of mid on every leg
  Premium       short premium >= 5; credit >= 20% of the widest wing
  Loss cap      maximum loss per lot <= 5,000
  Risk          daily loss lock not active; no high-impact event today or tomorrow

Exit rules (exit_decision)
  Take profit   50% of credit captured
  Stop loss     cost to close reaches the credit or 5,000 per lot, whichever is lower
  Exits are decided by exit_decision (see below). Nothing closes without your approval.

No broker calls here. The caller supplies chain rows, quotes and risk state.
"""
from __future__ import annotations

import math

ENTRY_START_MIN = 10 * 60
ENTRY_END_MIN = 14 * 60 + 30
MAX_VIX = 20.0
FINAL_REVIEW_MIN = 15 * 60 + 10   # one alert to close or hold; nothing is forced
PROXIMITY_PCT = 0.3                # spot this close to a short strike = proximity risk
HOLD_CAPTURE_FRACTION = 0.9        # hold to expiry once 90% of the credit is captured
MAX_LOSS_PER_LOT = 5000.0          # fallback only, if the plan's capital cannot be read
LOSS_CAP_PCT_OF_CAPITAL = 0.5      # per structure, as a share of capital_allocated in config/trading_plan.yaml


def _cap() -> float:
    """Maximum loss per structure: LOSS_CAP_PCT_OF_CAPITAL of the plan's capital (Rs 60L gives about Rs 30,000)."""
    try:
        from scanner import trade_quality as tq
        capital = float((tq.load_plan().get("account") or {}).get("capital_allocated") or 0)
    except Exception:
        capital = 0.0
    return capital * LOSS_CAP_PCT_OF_CAPITAL / 100 if capital > 0 else MAX_LOSS_PER_LOT
MIN_SHORT_DISTANCE_PCT = 0.5
MIN_LEG_OI = 50_000
MAX_LEG_SPREAD_PCT = 5.0
MIN_CREDIT_RATIO = 0.20
MIN_SHORT_PREMIUM = 5.0
WIDTH_STEPS = (1, 2, 3)
MAX_LOTS = 1
PROFIT_TARGET_FRACTION = 0.5

SINGLE_SIDE = {"bear_call": "CE", "bull_put": "PE"}
STRUCTURES = ("bear_call", "bull_put", "iron_condor")


def _hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _check(name: str, passed, value: str, hard: bool = True) -> dict:
    return {"name": name, "passed": passed, "value": value, "hard": hard}


def _side_candidates(side: str, rows: list[dict], spot: float, step: float, lot: int) -> list[dict]:
    """rows: [{"strike","ltp","oi"}] for one option type. Short = top-3 OI beyond the distance floor."""
    if not rows or not spot or step <= 0:
        return []
    by_strike = {r["strike"]: r for r in rows}
    if side == "CE":
        eligible = [r for r in rows if r["strike"] >= spot * (1 + MIN_SHORT_DISTANCE_PCT / 100)]
        sign = 1
    else:
        eligible = [r for r in rows if r["strike"] <= spot * (1 - MIN_SHORT_DISTANCE_PCT / 100)]
        sign = -1
    shorts = sorted(eligible, key=lambda r: r["oi"], reverse=True)[:3]
    out = []
    for s in shorts:
        for w in WIDTH_STEPS:
            long_k = s["strike"] + sign * w * step
            l = by_strike.get(long_k)
            if not l:
                continue
            credit = (s["ltp"] or 0) - (l["ltp"] or 0)
            width = abs(long_k - s["strike"])
            risk_lot = (width - credit) * lot
            if credit <= 0 or risk_lot <= 0:
                continue
            out.append({
                "side": side, "short_strike": s["strike"], "long_strike": long_k, "width": width,
                "short_ltp": s["ltp"], "long_ltp": l["ltp"], "credit": round(credit, 2),
                "credit_ratio": round(credit / width, 4), "short_oi": s["oi"], "long_oi": l["oi"],
                "risk_per_lot": round(risk_lot, 2), "lot": lot,
            })
    return out


def _feasible(c: dict) -> bool:
    return (c["risk_per_lot"] <= _cap() and c["credit_ratio"] >= MIN_CREDIT_RATIO
            and (c["short_ltp"] or 0) >= MIN_SHORT_PREMIUM)


def _as_structure(kind: str, parts: list[dict], lot: int) -> dict:
    legs = []
    for c in parts:
        legs.append({"side": c["side"], "action": "SELL", "strike": c["short_strike"],
                     "ltp": c["short_ltp"], "oi": c["short_oi"]})
        legs.append({"side": c["side"], "action": "BUY", "strike": c["long_strike"],
                     "ltp": c["long_ltp"], "oi": c["long_oi"]})
    credit = sum(c["credit"] for c in parts)
    width = max(c["width"] for c in parts)
    risk = (width - credit) * lot
    return {
        "kind": kind, "legs": legs, "credit": round(credit, 2), "width": width,
        "risk_per_lot": round(risk, 2), "credit_ratio": round(credit / width, 4), "lot": lot,
        "short_strikes": [c["short_strike"] for c in parts],
        "short_ltps": [c["short_ltp"] for c in parts],
        "short_oi_min": min(c["short_oi"] for c in parts),
        "long_oi_min": min(c["long_oi"] for c in parts),
    }


def pick_structure(kind: str, call_rows: list[dict], put_rows: list[dict],
                   spot: float, step: float, lot: int) -> dict | None:
    """Best structure of the requested kind that fits the loss cap and premium rules."""
    if kind not in STRUCTURES:
        return None
    calls = [c for c in _side_candidates("CE", call_rows, spot, step, lot) if _feasible(c)]
    puts = [c for c in _side_candidates("PE", put_rows, spot, step, lot) if _feasible(c)]
    if kind == "bear_call":
        if not calls:
            return None
        best = max(calls, key=lambda c: (c["credit_ratio"], c["short_oi"]))
        return _as_structure(kind, [best], lot)
    if kind == "bull_put":
        if not puts:
            return None
        best = max(puts, key=lambda c: (c["credit_ratio"], c["short_oi"]))
        return _as_structure(kind, [best], lot)
    # iron condor
    if not calls or not puts:
        return None
    bc = max(calls, key=lambda c: (c["credit_ratio"], c["short_oi"]))
    bp = max(puts, key=lambda c: (c["credit_ratio"], c["short_oi"]))
    st = _as_structure(kind, [bc, bp], lot)
    if st["risk_per_lot"] > _cap() or st["credit_ratio"] < MIN_CREDIT_RATIO:
        return None
    return st


def entry_checks(ctx: dict) -> list[dict]:
    checks = [
        _check("Entry window 10:00 to 14:30 IST",
               ENTRY_START_MIN <= ctx["minutes_now"] < ENTRY_END_MIN, _hhmm(ctx["minutes_now"])),
        _check(f"India VIX below {MAX_VIX:g}",
               ctx.get("vix") is not None and ctx["vix"] < MAX_VIX,
               "unavailable" if ctx.get("vix") is None else f"{ctx['vix']:.2f}"),
        _check("Expiry day (nearest expiry)", ctx["dte"] == 0, f"{ctx['dte']} days left"),
        _check("No other expiry trade today", ctx["expiry_trades_today"] == 0,
               f"{ctx['expiry_trades_today']} today"),
        _check("Daily loss limit not hit", bool(ctx["risk_ok"]), ctx.get("risk_reason", "")),
        _check("No high-impact event today or tomorrow", ctx["event_risk"] is False,
               "feed unavailable" if ctx["event_risk"] is None else
               ("event in window" if ctx["event_risk"] else "clear")),
    ]
    st = ctx.get("structure")
    if st is None:
        checks.append(_check("A structure fits the regime, 5,000 loss cap and 20% credit rule", False,
                             ctx["regime"]["regime"]))
        return checks

    spot, mp = ctx["spot"], ctx.get("max_pain")
    for leg_k, side in zip(st["short_strikes"], [l["side"] for l in st["legs"][::2]]):
        if side == "CE":
            ok = leg_k >= spot * (1 + MIN_SHORT_DISTANCE_PCT / 100)
            checks.append(_check(f"Call short at least {MIN_SHORT_DISTANCE_PCT}% above spot", ok,
                                 f"strike {leg_k} vs spot {spot}"))
            checks.append(_check("Call short at or above max pain",
                                 mp is not None and leg_k >= mp, f"strike {leg_k} vs max pain {mp}"))
        else:
            ok = leg_k <= spot * (1 - MIN_SHORT_DISTANCE_PCT / 100)
            checks.append(_check(f"Put short at least {MIN_SHORT_DISTANCE_PCT}% below spot", ok,
                                 f"strike {leg_k} vs spot {spot}"))
            checks.append(_check("Put short at or below max pain",
                                 mp is not None and leg_k <= mp, f"strike {leg_k} vs max pain {mp}"))

    spr = ctx.get("spread_pct")
    checks += [
        _check(f"Open interest at least {MIN_LEG_OI:,} on every leg",
               min(st["short_oi_min"], st["long_oi_min"]) >= MIN_LEG_OI,
               f"min short {st['short_oi_min']:,} / min long {st['long_oi_min']:,}"),
        _check(f"Bid-ask at most {MAX_LEG_SPREAD_PCT}% of mid on every leg",
               spr is not None and spr <= MAX_LEG_SPREAD_PCT,
               "no order book" if spr is None else f"worst leg {spr:.1f}%"),
        _check(f"Short premium at least {MIN_SHORT_PREMIUM:g}",
               min(st["short_ltps"]) >= MIN_SHORT_PREMIUM, f"min {min(st['short_ltps'])}"),
        _check(f"Credit at least {MIN_CREDIT_RATIO * 100:.0f}% of widest wing",
               st["credit_ratio"] >= MIN_CREDIT_RATIO, f"{st['credit_ratio'] * 100:.0f}%"),
        _check(f"Max loss per structure at most {_cap():,.0f}",
               st["risk_per_lot"] <= _cap(), f"{st['risk_per_lot']:,.0f}"),
    ]
    return checks


def _breakeven(st: dict) -> float | None:
    """Single-side only: call spreads break even above the short strike, put spreads below it."""
    if st["kind"] == "iron_condor":
        return None
    side = st["legs"][0]["side"]
    k = st["short_strikes"][0]
    return round(k + st["credit"], 2) if side == "CE" else round(k - st["credit"], 2)


def decide(ctx: dict) -> dict:
    checks = entry_checks(ctx)
    failed = [c["name"] for c in checks if c["hard"] and c["passed"] is not True]
    st = ctx.get("structure")
    result = {"checklist": checks, "structure": st, "regime": ctx["regime"]}
    if failed:
        result.update(verdict="NO_TRADE", reason="Failed: " + "; ".join(failed))
        return result
    lots = max(1, min(MAX_LOTS, math.floor(_cap() / st["risk_per_lot"])))
    qty = st["lot"] * lots
    result.update(
        verdict="SUGGEST",
        reason=f"{st['kind']} in {ctx['regime']['regime']} regime; all {len(checks)} rules pass",
        lots=lots,
        max_loss_inr=round(st["risk_per_lot"] * lots, 0),
        max_profit_inr=round(st["credit"] * qty, 0),
        breakeven=_breakeven(st),
        quantity=qty,
    )
    return result


def exit_decision(credit: float, debit_now: float, lot: int, lots: int, minutes_now: int,
                  spot: float | None = None, short_strikes: list[float] | None = None,
                  sides: list[str] | None = None) -> dict:
    """
    credit: credit per unit at entry (sum of short premiums minus sum of long premiums).
    debit_now: cost per unit to close now (same formula, current prices).
    spot, short_strikes, sides ("CE"/"PE"): used for the proximity check.

    Actions
      STOP_LOSS        loss reached the stop. Alert.
      PROXIMITY_RISK   spot within PROXIMITY_PCT of a short strike. Alert.
      TAKE_PROFIT      50% of credit captured. Alert, so you can close or keep it open.
      HOLD_TO_EXPIRY   90%+ of credit captured and no proximity risk. No alert. Index options
                       cash-settle at the close; out-of-the-money shorts lapse.
      FINAL_REVIEW     still open at 15:10. Alert once, you decide. Nothing is forced.
      HOLD             nothing to report.
    """
    qty = lot * lots
    pnl = (credit - debit_now) * qty
    target = PROFIT_TARGET_FRACTION * credit * qty
    stop = min(credit * qty, _cap() * lots)
    captured = pnl / (credit * qty) if credit * qty else 0.0

    near = []
    if spot and short_strikes and sides:
        for k, side in zip(short_strikes, sides):
            dist = (k - spot) / spot * 100 if side == "CE" else (spot - k) / spot * 100
            if dist <= PROXIMITY_PCT:
                near.append(k)

    if -pnl >= stop:
        action = "STOP_LOSS"
    elif near:
        action = "PROXIMITY_RISK"
    elif pnl >= target and captured >= HOLD_CAPTURE_FRACTION:
        action = "HOLD_TO_EXPIRY"
    elif pnl >= target:
        action = "TAKE_PROFIT"
    elif minutes_now >= FINAL_REVIEW_MIN:
        action = "FINAL_REVIEW"
    else:
        action = "HOLD"
    return {"action": action, "pnl_inr": round(pnl, 0), "target_inr": round(target, 0),
            "stop_inr": round(stop, 0), "captured_pct": round(captured * 100, 1),
            "near_strikes": near}
