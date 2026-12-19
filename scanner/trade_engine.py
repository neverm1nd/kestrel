"""
Rules-based daily trade engine (Kestrel).

Scores two mirrored checklists from live data, one bearish and one bullish, with no
preference for either side. When one side clears every hard gate and enough checks,
it builds a defined-risk credit spread in that direction, sized to the per-trade risk cap:
  bearish: bear call spread (sell the call wall, buy a higher call)
  bullish: bull put spread (sell the put wall, buy a lower put)
If both sides qualify equally there is no clear direction and no trade. It only creates a
proposal for human approval (Trade tab). It never places an order itself.
"""
from __future__ import annotations

import logging
import math

from core import sizing
from core import kite_funds as kf
from core.charges import round_trip_fees
from scanner import risk_scaling as rs
from datetime import date, datetime, timedelta

from scanner import playbook
from scanner.fii_dii import fo_analyse, load_fo_records
from scanner.market_feed import fetch_global_markets, fetch_upcoming
from scanner.options_chain import _instruments, build_chain, now_ist, today_ist

logger = logging.getLogger(__name__)

MIN_CHECKS_PASSED = 5          # out of applicable checks
MIN_DIRECTIONAL = 2            # of the 3 directional checks (max pain, PCR, FII futures) for the chosen side
MIN_DIRECTIONAL_WITH_VWAP = 3  # of the 4 when the futures VWAP reading is available (adds Spot vs VWAP)
SHORT_DTE = (1, 2)              # 1-2 DTE: allowed at half size with wider wall buffers
WALL_BUFFER = 0.005             # spot must sit this far inside an OI wall
WALL_BUFFER_SHORT_DTE = 0.01    # 1-2 DTE
DEBIT_MAX_IVP = 60              # debit setups: options not overpriced below this IV percentile
CREDIT_MIN_IVP = 45             # credit / premium setups: IV percentile at or above this
EVENT_WINDOW_DAYS = 1          # high-impact events today or tomorrow block trading
PREMIUM_MIN_IV_PCTL = 50       # default checklist: IV percentile needed to sell premium
US_RALLY_LIMIT_PCT = 1.0       # S&P 500 overnight move against the trade beyond this fails the check
SPREAD_STEPS = 2               # protective leg sits this many strikes beyond the short strike
DEFAULT_MAX_RISK_INR = 10000
EXPIRY_MAX_RISK_PER_LOT = 5000   # expiry-day proposals: max loss per lot
EXPIRY_CUTOFF_MINUTES = 13 * 60 + 30   # no 0 DTE entries after 13:30 IST


def _item(name: str, passed, value: str, hard: bool = False) -> dict:
    return {"name": name, "passed": passed, "value": value, "hard": hard}


def _side_checks(d: dict, side: str) -> list:
    """The checklist for one direction. The bullish list mirrors the bearish one item by item.
    The strategy tag picks the middle items: DEBIT / DIRECTIONAL checks bias alignment and IVP below 60;
    SELL PREMIUM / CREDIT SPREADS check IVP at or above 45 and spot inside the OI walls. With no tag, the
    default list runs (max pain and IVP at or above 50)."""
    spot, mp, pcr = d.get("spot"), d.get("max_pain"), d.get("pcr")
    fut5, ivp, us, dte = d.get("fii_fut_5d"), d.get("iv_percentile"), d.get("us_change_pct"), d.get("days_to_expiry")
    tag, bias = d.get("tag"), d.get("bias")
    buf = d.get("wall_buffer", WALL_BUFFER)
    debit = tag == playbook.DEBIT
    directional_credit = tag == playbook.DIRECTIONAL_CREDIT
    credit = tag in (playbook.SELL, playbook.CREDIT)
    call_w, put_w = d.get("call_wall"), d.get("put_wall")
    inside_walls = (None if not (spot and call_w and put_w)
                    else put_w < spot * (1 - buf) and call_w > spot * (1 + buf))

    if side == "bear":
        wall = call_w
        directional = [
            _item("Call wall above spot", None if not (spot and wall) else wall > spot * (1 + buf),
                  f"wall {wall} vs spot {spot}", hard=True),
        ]
        if debit or directional_credit:
            mid = _item("Bias aligned: bearish (score at or below -0.25)",
                        None if bias is None else bias <= -playbook.LEAN, f"bias {bias}")
        elif credit:
            mid = _item("Spot safely inside call and put OI walls", inside_walls,
                        f"call wall {call_w}, put wall {put_w}, spot {spot}")
        else:
            mid = _item("Spot at or above max pain", None if not (spot and mp) else spot >= mp,
                        f"spot {spot} vs max pain {mp}")
        directional += [
            mid,
            _item("PCR below 1.0 (call-heavy OI)", None if pcr is None else pcr < 1.0, f"PCR {pcr}"),
            _item("FII index futures 5-day change negative", None if fut5 is None else fut5 < 0,
                  f"5-day change {fut5} contracts"),
        ]
        us_item = _item("US overnight not rallying above +1%", None if us is None else us < US_RALLY_LIMIT_PCT,
                        f"S&P 500 {us}%" if us is not None else "unavailable")
    else:
        wall = put_w
        directional = [
            _item("Put wall below spot", None if not (spot and wall) else wall < spot * (1 - buf),
                  f"wall {wall} vs spot {spot}", hard=True),
        ]
        if debit or directional_credit:
            mid = _item("Bias aligned: bullish (score at or above +0.25)",
                        None if bias is None else bias >= playbook.LEAN, f"bias {bias}")
        elif credit:
            mid = _item("Spot safely inside call and put OI walls", inside_walls,
                        f"call wall {call_w}, put wall {put_w}, spot {spot}")
        else:
            mid = _item("Spot at or below max pain", None if not (spot and mp) else spot <= mp,
                        f"spot {spot} vs max pain {mp}")
        directional += [
            mid,
            _item("PCR above 1.0 (put-heavy OI)", None if pcr is None else pcr > 1.0, f"PCR {pcr}"),
            _item("FII index futures 5-day change positive", None if fut5 is None else fut5 > 0,
                  f"5-day change {fut5} contracts"),
        ]
        us_item = _item("US overnight not falling more than 1%", None if us is None else us > -US_RALLY_LIMIT_PCT,
                        f"S&P 500 {us}%" if us is not None else "unavailable")
    for c in directional[1:]:
        c["directional"] = True

    # Spot vs futures VWAP (scanner/vwap.py): the 4th directional check, when a reading exists.
    vwap_side = d.get("vwap_side")
    if vwap_side is not None:
        want = "below VWAP" if side == "bear" else "above VWAP"
        directional.append(_item(f"Futures {want.split()[0]} VWAP (confirms the bias)", vwap_side == want,
                                 f"futures {vwap_side}, {d.get('vwap_pct')}% from VWAP"))
        directional[-1]["directional"] = True

    if directional_credit:
        ivp_item = None   # the rich-IV requirement does not apply to a 0-1 DTE directional credit spread
    elif debit:
        ivp_item = _item(f"IV percentile below {DEBIT_MAX_IVP} (options not overpriced)",
                         None if ivp is None else ivp < DEBIT_MAX_IVP, f"IV percentile {ivp}")
    elif credit:
        ivp_item = _item(f"IV percentile at or above {CREDIT_MIN_IVP} (premium rich)",
                         None if ivp is None else ivp >= CREDIT_MIN_IVP, f"IV percentile {ivp}")
    else:
        ivp_item = _item("IV percentile at or above 50 (premium rich)",
                         None if ivp is None else ivp >= PREMIUM_MIN_IV_PCTL, f"IV percentile {ivp}")

    if d.get("expiry_mode"):
        dte_item = _item("Expiry day", None if dte is None else dte == 0, f"{dte} days left", hard=True)
    elif dte is None:
        dte_item = _item("Days to expiry known", None, "unknown", hard=True)
    elif dte in SHORT_DTE:
        dte_item = _item(f"{dte} days to expiry: half size, wider wall buffer", True, f"{dte} days left")
    else:
        dte_item = _item("Days to expiry: 3 or more", dte >= 3, f"{dte} days left")

    checks = directional + [
        ivp_item,
        _item("No high-impact event today or tomorrow",
              not d.get("event_risk", True),
              "event risk unknown" if d.get("event_risk") is None else
              ("event inside window" if d.get("event_risk") else "clear"),
              hard=True),
        us_item,
        dte_item,
        (_item("Entry before 13:30 IST", d.get("minutes_now", 0) < EXPIRY_CUTOFF_MINUTES,
               f"now {d.get('minutes_now', 0) // 60:02d}:{d.get('minutes_now', 0) % 60:02d}", hard=True)
         if d.get("expiry_mode") else None),
        _item("Daily loss limit not hit", d.get("risk_ok", False), d.get("risk_reason", ""), hard=True),
    ]
    return [c for c in checks if c is not None]


def _score(checks: list) -> dict:
    applicable = [c for c in checks if c["passed"] is not None]
    passed = sum(1 for c in applicable if c["passed"])
    hard_fail = [c["name"] for c in checks if c["hard"] and c["passed"] is not True]
    dir_passed = sum(1 for c in checks if c.get("directional") and c["passed"])
    dir_total = sum(1 for c in checks if c.get("directional"))
    needed = MIN_DIRECTIONAL_WITH_VWAP if dir_total >= 4 else MIN_DIRECTIONAL
    if hard_fail:
        verdict, reason = "NO_TRADE", "Hard gate failed: " + "; ".join(hard_fail)
    elif passed < MIN_CHECKS_PASSED:
        verdict, reason = "NO_TRADE", f"Only {passed} of {len(applicable)} checks passed (need {MIN_CHECKS_PASSED})"
    elif dir_passed < needed:
        verdict, reason = "NO_TRADE", f"Only {dir_passed} of {dir_total} directional checks passed (need {needed})"
    else:
        verdict, reason = "SUGGEST", f"{passed} of {len(applicable)} checks passed, all hard gates clear"
    return {"verdict": verdict, "reason": reason, "passed": passed, "directional_passed": dir_passed,
            "applicable": len(applicable), "checklist": checks}


DIRECTION_TEXT = {"bear": "bearish", "bull": "bullish"}


def evaluate(d: dict) -> dict:
    """
    Pure scoring of both directions. Returns the chosen side's result plus `side`, `direction`
    and a summary of both sides. Neither side is preferred: a side is chosen only if it qualifies,
    and if both qualify with the same score there is no trade.
    """
    res = {side: _score(_side_checks(d, side)) for side in ("bear", "bull")}
    ok = [side for side in res if res[side]["verdict"] == "SUGGEST"]
    if len(ok) == 1:
        side = ok[0]
    elif len(ok) == 2 and res["bear"]["passed"] != res["bull"]["passed"]:
        side = max(ok, key=lambda x: res[x]["passed"])
    else:
        side = max(res, key=lambda x: (res[x]["passed"], x == "bull"))  # shown for reference only
    out = dict(res[side])
    if len(ok) == 2 and res["bear"]["passed"] == res["bull"]["passed"]:
        out["verdict"] = "NO_TRADE"
        out["reason"] = "Both directions qualified equally, so there is no clear direction"
    elif not ok:
        out["reason"] = f"Neither direction qualified. Closest was the {DIRECTION_TEXT[side]} side: {out['reason']}"
    else:
        out["reason"] = f"{DIRECTION_TEXT[side].capitalize()} side: {out['reason']}"
    out["side"], out["direction"] = side, DIRECTION_TEXT[side]
    out["sides"] = {k: {kk: v[kk] for kk in ("verdict", "reason", "passed", "applicable")} for k, v in res.items()}
    return out


def _step(rows: list[dict]) -> float:
    strikes = sorted({r["strike"] for r in rows})
    diffs = [b - a for a, b in zip(strikes, strikes[1:]) if b > a]
    return min(diffs) if diffs else 0.0


def build_spread(kite, name: str, expiry: date, chain: dict, max_risk_inr: float, max_lots: int = 99,
                 side: str = "bear", short_strike: float | None = None) -> dict:
    """
    Credit spread at the open-interest wall. Bear: sell the call wall, buy SPREAD_STEPS strikes higher.
    Bull: sell the put wall, buy SPREAD_STEPS strikes lower.
    """
    spot = chain["spot"]
    rows = chain["rows"]
    leg_key, opt_type, sign = ("call", "CE", 1) if side == "bear" else ("put", "PE", -1)
    beyond = [r for r in rows if r.get(leg_key) and (r["strike"] > spot if side == "bear" else r["strike"] < spot)]
    if not beyond:
        return {"error": f"No {leg_key} strikes {'above' if side == 'bear' else 'below'} spot in the chain window"}
    if short_strike is not None:
        wall_row = next((r for r in rows if abs(r["strike"] - short_strike) < 0.01 and r.get(leg_key)), None)
        if not wall_row:
            return {"error": f"Short strike {short_strike} not in the chain window"}
    else:
        wall_row = max(beyond, key=lambda r: r[leg_key]["oi"])
    short_k = wall_row["strike"]
    step = _step(rows)
    long_k = short_k + sign * SPREAD_STEPS * step
    long_row = next((r for r in rows if abs(r["strike"] - long_k) < 0.01 and r.get(leg_key)), None)
    if not long_row:
        return {"error": f"Protective strike {long_k} not in chain window"}

    short_ltp = wall_row[leg_key]["ltp"] or 0
    long_ltp = long_row[leg_key]["ltp"] or 0
    credit = short_ltp - long_ltp
    width = abs(long_k - short_k)
    if credit <= 0:
        return {"error": "No net credit on this spread"}

    inst = [r for r in _instruments(kite) if r["name"] == name and r["expiry"] == expiry
            and r["instrument_type"] == opt_type]
    def find(k):
        return next((r for r in inst if abs(r["strike"] - k) < 0.01), None)
    s_inst, l_inst = find(short_k), find(long_k)
    if not s_inst or not l_inst:
        return {"error": "Could not match contracts in the instrument list"}

    lot = int(s_inst.get("lot_size") or 25)
    risk_per_lot = (width - credit) * lot
    if risk_per_lot <= 0:
        return {"error": "Spread risk not positive"}
    lots = min(math.floor(max_risk_inr / risk_per_lot), max_lots)
    if lots < 1:
        return {"error": f"One lot risks ₹{risk_per_lot:,.0f}, above the ₹{max_risk_inr:,.0f} per-trade cap"}

    legs = [
        {"tradingsymbol": s_inst["tradingsymbol"], "exchange": s_inst["exchange"],
         "transaction_type": "SELL", "quantity": lot * lots, "price": short_ltp},
        {"tradingsymbol": l_inst["tradingsymbol"], "exchange": l_inst["exchange"],
         "transaction_type": "BUY", "quantity": lot * lots, "price": long_ltp},
    ]
    return {
        "short_strike": short_k, "long_strike": long_k, "width": width,
        "credit_per_unit": round(credit, 2), "lot_size": lot, "lots": lots,
        "max_loss_inr": round(risk_per_lot * lots, 0),
        "max_profit_inr": round(credit * lot * lots, 0),
        "breakeven": round(short_k + sign * credit, 2), "side": side,
        "structure": "bear_call_spread" if side == "bear" else "bull_put_spread",
        "legs": legs, "lot": lot, "num_lots": lots,
    }


def _event_risk(today: date) -> bool | None:
    """True if a high-impact event falls today or tomorrow. None if the feed can't be read."""
    try:
        events = fetch_upcoming()
    except Exception as e:
        logger.warning(f"Event feed failed: {e}")
        return None
    window = {today + timedelta(days=i) for i in range(EVENT_WINDOW_DAYS + 1)}
    for e in events:
        try:
            d = date.fromisoformat(str(e.get("date", ""))[:10])
        except ValueError:
            return None
        if d in window and e.get("impact") == "high":
            return True
    return False


def _us_change() -> float | None:
    try:
        for g in fetch_global_markets():
            if "S&P 500" in g.get("name", ""):
                return g.get("change_pct")
    except Exception as e:
        logger.warning(f"Global feed failed: {e}")
    return None


INDEX_TOKENS = {"NIFTY": 256265, "BANKNIFTY": 260105}   # NSE index tokens; verify on first run
INDEX_SYMBOLS = {"NIFTY": "NSE:NIFTY 50", "BANKNIFTY": "NSE:NIFTY BANK"}


VIX_SYMBOL = "NSE:INDIA VIX"


def _available_cash(kite) -> float | None:
    """Kite's live cash available for trading (equity live_balance), or None if it cannot be read."""
    try:
        eq = (kite.margins() or {}).get("equity") or {}
        v = (eq.get("available") or {}).get("live_balance")
        return float(v) if v else None
    except Exception as e:
        logger.warning(f"Available cash not read: {e}")
        return None


# Profit gate (net of fees): every candidate spread must clear these before a proposal is made.
FEE_MULTIPLE = 4.0                      # gross target profit >= 4 x round-trip charges
MIN_NET_PROFIT = 2500.0                 # net profit after charges >= Rs 2,500
MIN_NET_RR = {"credit": 0.45, "debit": 1.40}


MIN_NET_PROFIT_PCT_OF_CAPITAL = 0.0005   # the floor grows with the account: 0.05% of allocated capital


def min_net_profit(capital: float) -> float:
    """The net-profit floor: Rs 2,500, or 0.05% of allocated capital when that is more (Rs 2,985 at Rs 59.7 lakh)."""
    return max(MIN_NET_PROFIT, (capital or 0.0) * MIN_NET_PROFIT_PCT_OF_CAPITAL)


def profit_gate(strategy: str, max_profit: float, max_loss: float, fees: float,
                min_net: float = MIN_NET_PROFIT) -> dict:
    """Economics of one spread after fees, and the reason it is refused (None when it passes)."""
    kind = "debit" if strategy == "debit_spread" else "credit"
    net = max_profit - fees
    denom = max_loss + fees
    net_rr = net / denom if denom > 0 else 0.0
    reason = None
    if max_profit < FEE_MULTIPLE * fees:
        reason = f"Gross target Rs {max_profit:,.0f} is under {FEE_MULTIPLE:.0f}x the Rs {fees:,.0f} round-trip charges"
    elif net < min_net:
        reason = f"Net profit after charges Rs {net:,.0f} is under Rs {min_net:,.0f}"
    elif net_rr < MIN_NET_RR[kind]:
        reason = f"Net reward-to-risk {net_rr:.2f} is under {MIN_NET_RR[kind]:.2f} for a {kind} spread"
    return {"gross_target": round(max_profit, 0), "est_fees": round(fees, 0), "net_max_profit": round(net, 0),
            "net_rr": round(net_rr, 2), "reason": reason}


def _exchange_for(name: str) -> str:
    return "BFO" if name.upper() in ("SENSEX", "BANKEX") else "NFO"


def _conviction_applies(risk) -> bool:
    """Tiered sizing applies in live capital mode, outside the drawdown throttle."""
    if not hasattr(risk, "effective_capital") or getattr(risk, "_risk", {}).get("capital_mode") != "live_kite_margin":
        return False
    base = float(risk._risk.get("base_risk_pct", rs.BASE_RISK_PCT))
    return risk.current_risk_pct() >= base


def _vwap_aligned(vwap_side: str | None, side: str) -> bool:
    return (side == "bull" and vwap_side == "above VWAP") or (side == "bear" and vwap_side == "below VWAP")


def _india_vix(kite) -> float | None:
    try:
        return next(iter(kite.quote([VIX_SYMBOL]).values()), {}).get("last_price")
    except Exception as e:
        logger.warning(f"VIX quote failed: {e}")
        return None


def _india_vix_quote(kite) -> tuple[float | None, float | None]:
    """(last, previous close) for India VIX, for the intraday change. (None, None) if unavailable."""
    try:
        q = next(iter(kite.quote([VIX_SYMBOL]).values()), {})
        return q.get("last_price"), (q.get("ohlc") or {}).get("close")
    except Exception as e:
        logger.warning(f"VIX quote failed: {e}")
        return None, None


def _intraday_for(kite, name: str, today: date) -> dict:
    """Today's completed 15-minute bars from Kite, read by expiry_intraday."""
    from scanner import expiry_intraday as ei
    tok = INDEX_TOKENS.get(name)
    if tok is None:
        return ei.classify_intraday([])
    try:
        now = now_ist()
        start = now.replace(hour=9, minute=15, second=0, microsecond=0)
        raw = kite.historical_data(tok, start, now, "15minute")
        bars = []
        for r in raw:
            if r["date"] + timedelta(minutes=15) > now:
                continue  # bar still forming
            bars.append({"open": r["open"], "high": r["high"], "low": r["low"], "close": r["close"]})
    except Exception as e:
        logger.warning(f"15-minute data failed: {e}")
        return ei.classify_intraday([])
    return ei.classify_intraday(bars)


def _futures_inputs(kite, name: str, today: date) -> dict | None:
    """Nearest futures: price, OI, VWAP and volume surge from today's 15-minute bars, prior day's close and OI."""
    futs = [r for r in _instruments(kite) if r["name"] == name and r["instrument_type"] == "FUT"
            and r["expiry"] >= today]
    if not futs:
        return None
    fut = min(futs, key=lambda r: r["expiry"])
    token = fut["instrument_token"]
    sym = f"{fut['exchange']}:{fut['tradingsymbol']}"
    now = now_ist()
    q = kite.quote([sym]).get(sym, {})
    bars = kite.historical_data(token, now.replace(hour=9, minute=15, second=0, microsecond=0),
                                now, "15minute", oi=True)
    done = [b for b in bars if b["date"] + timedelta(minutes=15) <= now]
    if not done:
        return None
    vol = sum(b["volume"] for b in done)
    vwap = sum((b["high"] + b["low"] + b["close"]) / 3 * b["volume"] for b in done) / vol if vol else None
    avg_day = vol / len(done)
    recent = done[-4:]
    vol_ratio = (sum(b["volume"] for b in recent) / len(recent)) / avg_day if avg_day else 0.0
    daily = kite.historical_data(token, today - timedelta(days=7), today, "day", oi=True)
    prev = [d for d in daily if (d["date"].date() if isinstance(d["date"], datetime) else d["date"]) < today]
    if not prev:
        return None
    return {"price": q.get("last_price"), "oi": q.get("oi") or 0, "vwap": vwap,
            "vol_ratio": vol_ratio, "prev_close": prev[-1]["close"], "prev_oi": prev[-1].get("oi") or 0}


def _flow_for(kite, name: str, chain: dict, today: date) -> dict:
    from scanner import expiry_flow as fl
    try:
        fut = _futures_inputs(kite, name, today)
    except Exception as e:
        logger.warning(f"Futures data failed: {e}")
        fut = None
    return fl.classify_flow(chain["rows"], chain["spot"], _step(chain["rows"]), fut)


def _opt_instruments(kite, name: str, expiry: date) -> dict:
    return {(r["strike"], r["instrument_type"]): r for r in _instruments(kite)
            if r["name"] == name and r["expiry"] == expiry and r["instrument_type"] in ("CE", "PE")}


def _regime_for(kite, name: str, today: date) -> dict:
    """Daily bars and today's open from Kite, plus FII 5-day flow. Feeds expiry_regime.classify."""
    from scanner import expiry_regime as rg
    tok = INDEX_TOKENS.get(name)
    if tok is None:
        return rg.classify([], None, None)
    try:
        end = now_ist()
        raw = kite.historical_data(tok, end - timedelta(days=60), end, "day")
        bars = []
        for r in raw:
            d = r["date"]
            d = d.date() if isinstance(d, datetime) else d
            if d < today:
                bars.append({"open": r["open"], "high": r["high"], "low": r["low"], "close": r["close"]})
        q = kite.quote([INDEX_SYMBOLS[name]])
        today_open = next(iter(q.values()), {}).get("ohlc", {}).get("open")
    except Exception as e:
        logger.warning(f"Regime data failed: {e}")
        return rg.classify([], None, None)
    try:
        fii5 = fo_analyse(load_fo_records()).get("fut_change_5d")
    except Exception as e:
        logger.warning(f"FII data failed: {e}")
        fii5 = None
    return rg.classify(bars[-40:], today_open, fii5)


def _leg_spread_pct(kite, insts: list[dict]) -> float | None:
    """Worst bid-ask width as % of mid across the legs, from the live order book. None if no depth."""
    try:
        q = kite.quote([f"{i['exchange']}:{i['tradingsymbol']}" for i in insts])
    except Exception as e:
        logger.warning(f"Depth quote failed: {e}")
        return None
    worst = 0.0
    for i in insts:
        d = q.get(f"{i['exchange']}:{i['tradingsymbol']}", {}).get("depth", {})
        bid = ((d.get("buy") or [{}])[0]).get("price") or 0
        ask = ((d.get("sell") or [{}])[0]).get("price") or 0
        if bid <= 0 or ask <= 0:
            return None
        worst = max(worst, (ask - bid) / ((ask + bid) / 2) * 100)
    return round(worst, 2)


def _expiry_trades_today(order_mgr, expiry: date) -> int:
    if order_mgr is None:
        return 0
    try:
        day = today_ist().isoformat()
        return sum(1 for p in order_mgr.get_proposals()
                   if p.get("expiry") == expiry.isoformat()
                   and str(p.get("timestamp", "")).startswith(day)
                   and p.get("status") not in ("rejected", "failed", "cancelled"))
    except Exception:
        return 0


def _suggest_expiry(kite, order_mgr, risk, name: str, expiry: date, chain: dict,
                    create: bool, order_style: str) -> dict:
    """Expiry-day path: regime picks the structure, expiry_engine checks the rules, live order book confirms."""
    from scanner import expiry_engine as ee
    from core.freshness import is_stale
    now = now_ist()
    idx_sym = INDEX_SYMBOLS[name]
    if is_stale(kite.quote([idx_sym]).get(idx_sym, {}) or {}):
        return {"verdict": "NO_TRADE", "reason": "The index price is stale. No new expiry trade until prices update."}
    insts = _opt_instruments(kite, name, expiry)
    if not insts:
        return {"verdict": "NO_TRADE", "reason": f"No {name} contracts for {expiry}"}
    lot = int(next(iter(insts.values())).get("lot_size") or 25)

    from scanner import expiry_regime as rg
    today = today_ist()
    intraday = rg.combine_intraday(_intraday_for(kite, name, today), _flow_for(kite, name, chain, today))
    regime = rg.combine(_regime_for(kite, name, today), intraday)
    vix = _india_vix(kite)
    call_rows = [{"strike": r["strike"], "ltp": r["call"]["ltp"] or 0, "oi": r["call"]["oi"] or 0}
                 for r in chain["rows"] if r.get("call")]
    put_rows = [{"strike": r["strike"], "ltp": r["put"]["ltp"] or 0, "oi": r["put"]["oi"] or 0}
                for r in chain["rows"] if r.get("put")]
    step = _step(chain["rows"])
    structure = (ee.pick_structure(regime["strategy"], call_rows, put_rows, chain["spot"], step, lot)
                 if regime["strategy"] else None)

    leg_insts, spread_pct = None, None
    if structure:
        found = [insts.get((leg["strike"], "CE" if leg["side"] == "CE" else "PE"))
                 for leg in structure["legs"]]
        if all(found):
            leg_insts = found
            spread_pct = _leg_spread_pct(kite, leg_insts)

    rc = risk.can_trade() if risk else {"allowed": False, "reason": "risk manager not ready"}
    ctx = {
        "regime": regime,
        "vix": vix,
        "dte": (expiry - today_ist()).days,
        "minutes_now": now.hour * 60 + now.minute,
        "expiry_trades_today": _expiry_trades_today(order_mgr, expiry),
        "risk_ok": rc.get("allowed", False), "risk_reason": rc.get("reason", ""),
        "event_risk": _event_risk(today_ist()),
        "spot": chain["spot"], "max_pain": chain.get("max_pain"),
        "structure": structure, "spread_pct": spread_pct,
    }
    result = ee.decide(ctx)
    result.update(underlying=name, expiry=expiry.isoformat(), expiry_mode=True,
                  order_style=order_style,
                  inputs={k: v for k, v in ctx.items() if k not in ("structure", "regime")})
    # Shadow check only: records whether the delta and move rules would pass. It never changes the verdict.
    try:
        from scanner import expiry_strike_rules as ss
        if structure:
            shorts = []
            for leg in structure["legs"]:
                if leg["action"] != "SELL":
                    continue
                row = next((r for r in chain["rows"] if r["strike"] == leg["strike"]), None) or {}
                side_key = "call" if leg["side"] == "CE" else "put"
                shorts.append({"strike": leg["strike"], "is_call": leg["side"] == "CE",
                               "iv": (row.get(side_key) or {}).get("iv")})
            mins_left = (expiry - today_ist()).days * 1440 + (ee.ENTRY_END_MIN - (now.hour * 60 + now.minute))
            result["delta_rule_shadow"] = ss.shadow_report(shorts, chain["spot"], vix, max(mins_left, 0))
    except Exception as e:  # never let the shadow check break the decision
        logger.warning(f"delta rule shadow check failed: {e}")
    if result["verdict"] != "SUGGEST":
        return result

    qty = result["quantity"]
    legs = []
    for leg, i in zip(structure["legs"], leg_insts):
        if leg["action"] == "SELL":
            ot = "MARKET" if order_style == "mixed" else "LIMIT"
        else:
            ot = "LIMIT"
        legs.append({"tradingsymbol": i["tradingsymbol"], "exchange": i["exchange"],
                     "transaction_type": leg["action"], "quantity": qty,
                     "order_type": ot, "price": leg["ltp"]})
    result["trade"] = {
        "kind": structure["kind"], "short_strikes": structure["short_strikes"],
        "width": structure["width"], "credit_per_unit": structure["credit"], "lot_size": lot,
        "lots": result["lots"], "max_loss_inr": result["max_loss_inr"],
        "max_profit_inr": result["max_profit_inr"], "breakeven": result["breakeven"],
        "regime": regime["regime"],
    }
    result["legs"] = legs

    if create and order_mgr is not None:
        strategy = "iron_condor" if structure["kind"] == "iron_condor" else "credit_spread"
        direction = {"BULL": "bullish", "BEAR": "bearish"}.get(regime["regime"], "neutral")
        proposal = order_mgr.create_proposal(
            underlying=name, strategy=strategy, legs=legs,
            regime=regime["regime"], direction=direction, expiry=expiry.isoformat(),
            spot=chain["spot"], vix=0.0, setup_reason=result["reason"],
            lot_size=lot, num_lots=result["lots"],
            max_risk_inr=result["max_loss_inr"],
        )
        result["proposal"] = proposal.to_dict()
    return result


def suggest(kite, order_mgr, risk, name: str, expiry: date, create: bool = False,
            expiry_mode: bool = False, order_style: str = "mixed", bias: float | None = None) -> dict:
    """Gather live inputs, score the checklist, and optionally create a proposal."""
    chain = build_chain(kite, name, expiry, window=12)
    if "error" in chain:
        return {"verdict": "NO_TRADE", "reason": chain["error"]}
    if expiry_mode:
        from scanner import chart_gate
        chart = chart_gate.facts_for(kite, name, now_ist())
        chop = chart_gate.chop_reason(chart)
        if chop:
            return {"verdict": "NO_TRADE", "reason": chop, "underlying": name, "expiry": expiry.isoformat(),
                    "chart": chart}
        return _suggest_expiry(kite, order_mgr, risk, name, expiry, chain, create, order_style)

    spot = chain["spot"]
    above = [r for r in chain["rows"] if spot and r["strike"] > spot and r.get("call")]
    wall = max(above, key=lambda r: r["call"]["oi"])["strike"] if above else None
    below = [r for r in chain["rows"] if spot and r["strike"] < spot and r.get("put")]
    put_wall = max(below, key=lambda r: r["put"]["oi"])["strike"] if below else None

    fo = fo_analyse(load_fo_records())
    rc = risk.can_trade()
    today = today_ist()

    # IV percentile and VIX come from the same source as Day Trend, so the engine never sees None.
    from scanner.volatility_edge import vol_edge
    try:
        vol = vol_edge()
    except Exception as e:
        logger.warning(f"Volatility edge unavailable for the checklist: {e}")
        vol = {}
    chain_ivp = (chain.get("iv_percentile") or {}).get("percentile")
    ivp = vol.get("ivp") if vol.get("ivp") is not None else chain_ivp
    ivp_source = "live" if ivp is not None else None
    if ivp is None:
        # Pre-open: no live chain or IV history reading yet. Use the IV percentile on the last saved Day Trend view.
        from core import daytrend_store as dts
        saved = dts.saved_ivp()
        if saved:
            ivp, ivp_source = saved["ivp"], f"saved Day Trend {saved['as_of']}"
    live_vix = _india_vix(kite)
    vix = live_vix if live_vix and live_vix > 0 else vol.get("iv")
    dte = chain.get("days_left")
    tag = playbook.strategy_tag(bias, vol.get("iv_rv_spread"), dte)
    buf = WALL_BUFFER_SHORT_DTE if dte in SHORT_DTE else WALL_BUFFER

    # Futures VWAP from 1-minute bars: the 4th directional check (scanner/vwap.py). None when not readable.
    from scanner import vwap as vw
    vw_now = now_ist()
    vwap_row = vw.for_underlying(kite, name, vw_now)
    data = {
        "vwap_side": vwap_row.get("side"), "vwap_pct": vwap_row.get("pct"),
        "spot": spot, "call_wall": wall, "put_wall": put_wall, "max_pain": chain.get("max_pain"),
        "pcr": chain.get("pcr"), "fii_fut_5d": fo.get("fut_change_5d"),
        "iv_percentile": ivp, "iv_rv_spread": vol.get("iv_rv_spread"), "vix": vix,
        "bias": bias, "tag": tag, "wall_buffer": buf,
        "event_risk": _event_risk(today), "us_change_pct": _us_change(),
        "days_to_expiry": dte,
        "expiry_mode": expiry_mode,
        "minutes_now": now_ist().hour * 60 + now_ist().minute,
        "risk_ok": rc.get("allowed", False), "risk_reason": rc.get("reason", ""),
    }
    result = evaluate(data)
    result["inputs"] = data
    result["underlying"] = name
    result["expiry"] = expiry.isoformat()
    result["ivp_source"] = ivp_source

    if result["verdict"] != "SUGGEST":
        return result

    # Chart gate (scanner/chart_gate.py): DEBIT and DIRECTIONAL CREDIT need the 5- and 15-minute charts to agree
    # with the side; no entry at all in low-IV chop.
    from scanner import chart_gate
    chart = chart_gate.facts_for(kite, name, now_ist())
    result["chart"] = chart
    block = chart_gate.tag_reason(tag, chart, result["side"]) or chart_gate.chop_reason(chart, ivp)
    if block:
        result["verdict"], result["reason"] = "NO_TRADE", block
        return result

    if hasattr(risk, "max_risk_per_trade_inr"):
        max_risk = risk.max_risk_per_trade_inr()      # capital mode and drawdown scaling (core/risk_manager.py)
    else:
        max_risk = getattr(risk, "_risk", {}).get("max_risk_per_trade_inr", DEFAULT_MAX_RISK_INR)
    conviction = None
    if not expiry_mode and _conviction_applies(risk):
        conviction = rs.conviction_tier(data.get("bias"), dte, vol.get("iv_rv_spread"), result["passed"],
                                        _vwap_aligned(data.get("vwap_side"), result["side"]))
        max_risk = sizing.budget(risk.effective_capital(), conviction["risk_pct"])
    result["conviction"] = conviction
    if expiry_mode:
        max_risk = EXPIRY_MAX_RISK_PER_LOT
    elif dte in SHORT_DTE and conviction is None:
        max_risk = max_risk * 0.5   # 1-2 DTE: half size (the conviction tiers already set the size)
    strategy = "credit_spread"
    short_strike = None
    if tag == playbook.DIRECTIONAL_CREDIT and not expiry_mode:
        # Short strike outside the further of the 1-SD move and the 15% touch strike (scanner/directional_credit.py)
        from scanner import directional_credit as dc
        from scanner.options_chain import now_ist as _now
        iv = chain.get("atm_iv") or vol.get("iv")
        records, note = dc.touch_records(name, spot, dte or 0, today)
        step = _step(chain["rows"])
        pick = dc.plan(spot, dc.expected_move(spot, iv, expiry, _now()), dc.touch_strike(records, result["side"])
                       if records else None, result["side"], step,
                       st_line=(result.get("chart") or {}).get("st15_line"))
        if "error" in pick:
            result["verdict"], result["reason"] = "NO_TRADE", pick["error"]
            return result
        short_strike = pick["short_strike"]
        strategy = "directional_credit"
        result["strike_basis"] = {**pick, "touch_note": note}
    if tag == playbook.DEBIT and not expiry_mode:
        # Debit spread (scanner/debit_spread.py): bull call or bear put, long leg near 0.575 delta, short leg near 0.275.
        from scanner import debit_spread as ds
        cash = _available_cash(kite)
        if cash is None:
            spread = {"error": "Kite's available cash could not be read, so the debit spread's cash cap cannot be checked."}
        else:
            spread = ds.build(kite, name, expiry, chain, max_risk, max_lots=99, side=result["side"], now=now_ist(),
                              available_margin=cash / kf.MARGIN_BUFFER)   # the spread must leave the 1.15x buffer
        strategy = "debit_spread"
    else:
        spread = build_spread(kite, name, expiry, chain, max_risk, max_lots=1 if expiry_mode else 99,
                              side=result["side"], short_strike=short_strike)
    if "error" in spread:
        result["verdict"] = "NO_TRADE"
        result["reason"] = spread["error"]
        return result
    # Profit gate after fees, then the margin buffer, before anything is proposed or sent to Telegram.
    fees = round_trip_fees(spread["legs"], _exchange_for(name))
    capital = risk.effective_capital() if hasattr(risk, "effective_capital") else 0.0
    econ = profit_gate(strategy, spread.get("max_profit_inr", spread.get("max_profit", 0)), spread["max_loss_inr"], fees,
                       min_net=min_net_profit(capital))
    result["economics"] = econ
    if econ["reason"]:
        result["verdict"], result["reason"] = "NO_TRADE", econ["reason"]
        return result
    required, margin_src = kf.spread_margin(kite, spread["legs"], spread["max_loss_inr"])
    result["margin"] = {"required": round(required, 0), "source": margin_src}
    ok, msg = kf.margin_ok(_available_cash(kite), required)
    if not ok:
        result["verdict"], result["reason"] = "NO_TRADE", msg
        return result
    result["trade"] = {k: v for k, v in spread.items() if k not in ("legs", "lot", "num_lots")}
    result["expiry_mode"] = expiry_mode
    result["order_style"] = order_style if expiry_mode else "limit"
    if expiry_mode and order_style == "mixed":
        # Long leg at limit; short leg at market, sent only after the long fills
        for leg in spread["legs"]:
            if leg["transaction_type"] == "SELL":
                leg["order_type"] = "MARKET"

    if create:
        proposal = order_mgr.create_proposal(
            underlying=name, strategy=strategy, legs=spread["legs"],
            regime="engine", direction=result["direction"], expiry=expiry.isoformat(),
            spot=spot, vix=float(vix or 0.0), setup_reason=result["reason"],
            lot_size=spread["lot"], num_lots=spread["num_lots"],
            max_risk_inr=spread["max_loss_inr"],
            est_fees=econ["est_fees"], net_max_profit=econ["net_max_profit"],
            conviction_tier=(conviction or {}).get("tier", ""), risk_pct=(conviction or {}).get("risk_pct", 0.0),
        )
        result["proposal"] = proposal.to_dict()
    return result
