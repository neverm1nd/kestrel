"""
Trade quality: turn a list of trade ideas into ranked, sized, honest numbers.

1. Volatility context   realised vol, IV/RV ratio, IV percentile (India VIX proxy while ATM history is short)
2. Execution            bid/ask mid pricing, spread cost, liquidity grade, exchange lot sizes
3. Expected value       lognormal model: market view (IV, no drift) and Kestrel view (IV/RV blend + backtest drift)
4. Risk                 lots from max loss and the trading plan, correlation and direction caps
5. Edge                 each setup graded against the latest level backtest (data/backtest)

The maths below is pure and tested offline (tests/test_trade_quality.py). `evaluate_ideas` is the only
function that talks to Kite, and it only reads quotes and instruments. Nothing here places orders.
"""
from __future__ import annotations

import logging
import math
from datetime import date, datetime
from pathlib import Path

import numpy as np

logger = logging.getLogger("scanner.trade_quality")

ROOT = Path(__file__).resolve().parent.parent
TRADING_DAYS = 252
RV_DAYS = 20
MIN_IV_HISTORY = 20
RICH_RATIO, CHEAP_RATIO = 1.20, 0.85      # IV / realised vol
MAX_LEG_SPREAD_PCT = 3.0                  # widest acceptable bid-ask, % of mid, on any leg
MAX_LEG_SPREAD_PCT_STOCK = 1.5          # the same limit for stock options (tighter: they are thinner)

# Hard gates from day type, opening gap and VIX velocity (algorithm overhaul 3/4).
VIX_EXPAND_PCT = 15.0          # India VIX up this much over 5 days: half size
VIX_SEVERE_PCT = 25.0          # up this much: no new credit spreads (short premium)
VIX_SIZE_FACTOR = 0.5
BIG_GAP_PCT = 1.0              # an opening gap of this size or more (either way)
CREDIT_STRATEGIES = {"Bull put spread", "Bear call spread", "Iron condor"}
DEBIT_STRATEGIES = {"Bull call spread", "Bear put spread"}
MAX_SLIPPAGE_SHARE = 0.10                 # entry cost vs mid must stay under 10% of max profit
CORR_LIMIT = 0.70                         # same-direction ideas more correlated than this are one bet
CORR_DAYS = 60
MAX_Q = 0.10                              # backtest effect must survive the multiple-testing correction
RISK_FREE = 0.065
MIN_SCORE = 0.02                          # EV after costs must be at least 2% of the max loss

# Price direction each backtest label predicts (+1 up, -1 down). Others are direction-free.
SETUP_DIRECTION = {"break_up": 1, "retest_up": 1, "near_support": 1,
                   "break_down": -1, "retest_down": -1, "near_resistance": -1}
DIRECTION = {"bullish": 1, "bearish": -1, "neutral": 0}


# ── 1. Volatility ────────────────────────────────────────────────

def realised_vol(closes, n: int = RV_DAYS) -> float | None:
    """Annualised close-to-close volatility of the last n daily returns, in %."""
    c = np.asarray(closes, float)
    c = c[np.isfinite(c) & (c > 0)]
    if len(c) < n + 1:
        return None
    r = np.diff(np.log(c[-(n + 1):]))
    return round(float(r.std(ddof=1) * math.sqrt(TRADING_DAYS) * 100), 2)


def percentile_rank(value: float, history) -> float | None:
    h = [float(x) for x in history if x is not None and math.isfinite(float(x))]
    if value is None or not h:
        return None
    return round(sum(1 for x in h if x < value) / len(h) * 100, 1)


def vol_context(atm_iv: float | None, closes=None, iv_history: dict | None = None,
                vix_closes=None) -> dict:
    """IV vs realised vol, and where IV sits in its own past year (or India VIX's, as a labelled proxy)."""
    rv = realised_vol(closes) if closes is not None else None
    ratio = round(atm_iv / rv, 2) if atm_iv and rv else None
    signal = None if ratio is None else ("rich" if ratio >= RICH_RATIO else "cheap" if ratio <= CHEAP_RATIO else "fair")
    hist = [v for _, v in sorted((iv_history or {}).items())][-250:]
    pct = source = None
    samples = len(hist)
    if atm_iv is not None and len(hist) >= MIN_IV_HISTORY:
        pct, source = percentile_rank(atm_iv, hist), "atm_iv"
    elif vix_closes is not None:
        v = [x for x in np.asarray(vix_closes, float) if math.isfinite(x)][-251:]
        if len(v) > MIN_IV_HISTORY:
            pct, source, samples = percentile_rank(v[-1], v[:-1]), "india_vix_proxy", len(v) - 1
    return {"atm_iv": atm_iv, "rv20": rv, "iv_rv": ratio, "signal": signal,
            "iv_percentile": pct, "percentile_source": source, "samples": samples}


# ── 2. Quotes ────────────────────────────────────────────────────

def leg_quote(q: dict) -> dict:
    """Best bid/ask from a Kite quote. Falls back to LTP (flagged) when the book is empty, e.g. market closed."""
    d = q.get("depth") or {}
    bid = ((d.get("buy") or [{}])[0]).get("price") or 0
    ask = ((d.get("sell") or [{}])[0]).get("price") or 0
    ltp = q.get("last_price") or 0
    if bid > 0 and ask > 0 and ask >= bid:
        mid = (bid + ask) / 2
        return {"bid": bid, "ask": ask, "mid": round(mid, 2), "ltp": ltp,
                "spread_pct": round((ask - bid) / mid * 100, 2), "source": "mid"}
    return {"bid": bid or None, "ask": ask or None, "mid": ltp or None, "ltp": ltp,
            "spread_pct": None, "source": "ltp"}


# ── 3. Payoff and expected value ─────────────────────────────────

def _sign(leg) -> int:
    return 1 if leg["side"] == "B" else -1


def payoff(legs: list[dict], s) -> np.ndarray:
    """P&L per unit at expiry for underlying price(s) s. Each leg: side B/S, type C/P, strike, price."""
    s = np.asarray(s, float)
    out = np.zeros_like(s)
    for leg in legs:
        intrinsic = np.maximum(s - leg["strike"], 0) if leg["type"] == "C" else np.maximum(leg["strike"] - s, 0)
        out += _sign(leg) * (intrinsic - leg["price"])
    return out


def profile(legs: list[dict]) -> dict:
    """Exact max profit, max loss (None = unlimited) and breakevens of a piecewise-linear payoff."""
    ks = sorted({float(leg["strike"]) for leg in legs})
    pts = np.array([0.0, *ks])
    vals = payoff(legs, pts)
    slope = sum(_sign(leg) for leg in legs if leg["type"] == "C")   # slope above the top strike
    max_profit = None if slope > 0 else float(vals.max())
    max_loss = None if slope < 0 else float(-vals.min())
    bes = []
    for a, b, va, vb in zip(pts[:-1], pts[1:], vals[:-1], vals[1:]):
        if (va < 0 < vb) or (va > 0 > vb):
            bes.append(float(a + (b - a) * (-va) / (vb - va)))
    if slope and (vals[-1] < 0 < slope or vals[-1] > 0 > slope):
        bes.append(float(pts[-1] - vals[-1] / slope))
    net = sum(-_sign(leg) * leg["price"] for leg in legs)
    return {"net": round(net, 2), "max_profit": max_profit, "max_loss": max_loss,
            "breakevens": [round(b, 2) for b in bes]}


_Z = np.linspace(-6, 6, 2401)
_W = np.exp(-_Z ** 2 / 2)
_W /= _W.sum()


def lognormal_stats(legs: list[dict], spot: float, sigma_pct: float, days: float,
                    drift_pct: float = 0.0, rate: float = 0.0) -> dict:
    """Expected P&L and probability of profit at expiry, price lognormal with the given vol and drift."""
    t = max(days, 0.25) / 365
    s = sigma_pct / 100
    mu = math.log(1 + drift_pct / 100) + (rate - s * s / 2) * t
    st = spot * np.exp(mu + s * math.sqrt(t) * _Z)
    pnl = payoff(legs, st)
    return {"ev": round(float((pnl * _W).sum()), 2), "pop": round(float(_W[pnl > 0].sum()) * 100, 1)}


def _ncdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def leg_value(leg: dict, forward: float, sigma_pct: float, t: float, rate: float) -> float:
    """Black-76 value today of one option on the forward."""
    k = float(leg["strike"])
    s = sigma_pct / 100
    disc = math.exp(-rate * t)
    if s <= 0 or t <= 0:
        intrinsic = max(forward - k, 0) if leg["type"] == "C" else max(k - forward, 0)
        return disc * intrinsic
    d1 = (math.log(forward / k) + s * s * t / 2) / (s * math.sqrt(t))
    d2 = d1 - s * math.sqrt(t)
    if leg["type"] == "C":
        return disc * (forward * _ncdf(d1) - k * _ncdf(d2))
    return disc * (k * _ncdf(-d2) - forward * _ncdf(-d1))


def model_ev(legs: list[dict], spot: float, days: float, vol_scale: float, drift_pct: float = 0.0,
             rate: float = RISK_FREE, fallback_iv: float | None = None) -> float:
    """
    Expected value per unit, in today's rupees, of buying/selling the legs at their prices.
    Each leg is valued at its OWN implied vol (so the skew the market charges is kept) times vol_scale
    (model vol / market vol, e.g. when realised vol says options are rich or cheap), on the forward
    price (interest carry included, as the market prices it) shifted by the backtest's drift.
    With vol_scale 1 and no drift this is about zero: no view, no edge.
    """
    t = max(days, 0.25) / 365
    fwd = spot * math.exp(rate * t) * (1 + drift_pct / 100)
    ev = 0.0
    for leg in legs:
        iv = leg.get("iv") or fallback_iv
        if not iv:
            return float("nan")
        v = leg_value(leg, fwd, iv * vol_scale, t, rate)
        ev += (v - leg["price"]) if leg["side"] == "B" else (leg["price"] - v)
    return ev


def has_edge(idea: dict) -> tuple[bool, str]:
    """A reason to expect profit beyond the market's own price: a backtest-supported setup, or options
    clearly mispriced against realised vol in the direction the spread benefits from (debit when cheap,
    credit when rich)."""
    if (idea.get("edge") or {}).get("grade") == "supported":
        return True, "supported setup"
    sig = (idea.get("vol") or {}).get("signal")
    credit = (idea.get("net") or 0) > 0
    if credit and sig == "rich":
        return True, "selling rich options"
    if not credit and sig == "cheap":
        return True, "buying cheap options"
    return False, (f"no proven edge: setup {(idea.get('edge') or {}).get('grade', 'unknown')} and options "
                   f"{sig or 'not measured'} for a {'credit' if credit else 'debit'} spread")


# ── 4. Risk: sizing and correlation ──────────────────────────────

def regime_multiplier(plan: dict, vix: float | None) -> tuple[str, float]:
    for name, r in (plan.get("regimes") or {}).items():
        lo, hi = r.get("india_vix_range", [0, 0])
        if vix is not None and lo <= vix < hi:
            return name, float(r.get("position_size_multiplier", 1.0))
    return "unknown", 1.0


def size_position(max_loss_unit: float | None, lot: int | None, plan: dict, vix: float | None = None,
                  factor: float = 1.0) -> dict:
    """Lots so that max loss stays inside the plan's per-trade risk, scaled by the VIX regime and by `factor`
    (discipline: 0.5 = half the rupee risk). With one lot, a smaller budget means a NARROWER spread, not
    fewer lots: wider variants of the same idea get 0 lots and the selector takes the narrow one."""
    risk = plan.get("risk", {})
    capital = float(plan.get("account", {}).get("capital_allocated", 0))
    regime, mult = regime_multiplier(plan, vix)
    base = min(float(risk.get("max_risk_per_trade_inr", 0)), capital * float(risk.get("max_risk_per_trade_pct", 0)) / 100)
    pos_pct = float(risk.get("max_position_risk_pct") or 0)
    if pos_pct:
        try:
            from core import account_pnl
            value = account_pnl.account_value()
        except Exception:
            value = None
        if value:
            base = value * pos_pct / 100          # sized from the whole account (0.5% = about ₹29k today)
    budget = base * mult * factor
    out = {"budget_inr": round(budget), "regime": regime, "multiplier": mult, "factor": factor, "lots": 0,
           "risk_inr": 0}
    if not max_loss_unit or not lot:
        out["reason"] = "unlimited loss" if max_loss_unit is None else "no lot size"
        return out
    per_lot = max_loss_unit * lot
    lots = min(int(budget // per_lot), int(risk.get("max_lots_per_position", 1)))
    out.update(lots=lots, risk_inr=round(lots * per_lot), per_lot_inr=round(per_lot),
               risk_pct=round(lots * per_lot / capital * 100, 2) if capital else None)
    if lots == 0:
        out["reason"] = f"one lot risks ₹{per_lot:,.0f}, over the ₹{budget:,.0f} budget"
    return out


def returns_corr(a, b, n: int = CORR_DAYS) -> float | None:
    """Correlation of daily returns of two close series (pandas Series indexed by date)."""
    import pandas as pd
    if a is None or b is None:
        return None
    df = pd.concat([a.rename("a"), b.rename("b")], axis=1).dropna().tail(n + 1)
    if len(df) < n // 2:
        return None
    r = np.log(df).diff().dropna()
    c = r["a"].corr(r["b"])
    return None if pd.isna(c) else round(float(c), 2)


def select_portfolio(ideas: list[dict], corr, max_positions: int, max_same_direction: int,
                     corr_limit: float = CORR_LIMIT, require_edge: bool = False) -> list[dict]:
    """
    Greedy pick by EV per ₹ risked. An idea must have positive net EV, acceptable liquidity, a setup
    the backtest does not contradict, and at least one lot inside the risk budget. Same-direction ideas
    correlated above corr_limit with one already picked are the same bet and are skipped.
    `corr(sym_a, sym_b)` returns a correlation or None.
    """
    picked: list[dict] = []
    for idea in sorted(ideas, key=lambda i: i.get("score") if i.get("score") is not None else -1e9, reverse=True):
        reason = None
        if idea.get("error"):
            reason = idea["error"]
        elif idea["ev_net"] is None or idea["ev_net"] <= 0:
            reason = "expected value is not positive after costs"
        elif (idea.get("score") or 0) < MIN_SCORE:
            reason = f"expected value too small ({(idea.get('score') or 0) * 100:.1f}% of risk, needs {MIN_SCORE:.0%})"
        elif (gate := day_gate(idea)) is not None:
            reason = gate
        elif idea["liquidity"] == "wide":
            reason = "bid-ask too wide"
        elif idea["edge"]["grade"] == "against":
            reason = "backtest says this setup tends to reverse"
        elif idea["size"]["lots"] < 1:
            reason = idea["size"].get("reason", "too large for the risk budget")
        elif require_edge and not has_edge(idea)[0]:
            reason = has_edge(idea)[1]
        elif len(picked) >= max_positions:
            reason = f"already {max_positions} positions (plan limit)"
        else:
            same = [p for p in picked if p["dir"] == idea["dir"] and idea["dir"] != 0]
            if len(same) >= max_same_direction:
                reason = f"already {max_same_direction} {idea['direction']} positions (plan limit)"
            for p in picked if reason is None else []:
                if p["dir"] == 0 or idea["dir"] == 0:
                    continue
                c = 1.0 if p["symbol"] == idea["symbol"] else corr(p["symbol"], idea["symbol"])
                if c is not None and c > corr_limit:
                    reason = (f"same bet as {p['symbol']} (correlation {c:.2f})" if p["dir"] == idea["dir"]
                              else f"opposite bet to {p['symbol']} (correlation {c:.2f}): the two would cancel")
                    break
        idea["selected"] = reason is None
        idea["skip_reason"] = reason
        if reason is None:
            picked.append(idea)
    return ideas


# ── 5. Backtest edge ─────────────────────────────────────────────

def vix_roc_5d(vix_closes) -> float | None:
    """India VIX change over the last 5 sessions, in percent. None when there is not enough history."""
    if vix_closes is None or len(vix_closes) < 6 or not vix_closes[-6]:
        return None
    return (float(vix_closes[-1]) / float(vix_closes[-6]) - 1) * 100


def day_gate(idea: dict) -> str | None:
    """Why a new entry is blocked by today's day type, opening gap or VIX, or None. Gates run on fields that
    the picks set before pricing: day_band ("quiet"/"normal"/"wide"), gap_pct, vix_roc_5d."""
    strategy, band = idea.get("strategy"), idea.get("day_band")
    gap, roc = idea.get("gap_pct"), idea.get("vix_roc_5d")
    if strategy in CREDIT_STRATEGIES:
        if band == "wide":
            return "WIDE day expected: no new credit spreads"
        if gap is not None and abs(gap) >= BIG_GAP_PCT:
            return f"opening gap of {gap:+.1f}%: no new credit spreads"
        if roc is not None and roc >= VIX_SEVERE_PCT:
            return f"India VIX up {roc:.0f}% in 5 days: no new credit spreads"
    if strategy in DEBIT_STRATEGIES and band == "quiet":
        return "QUIET day expected: no new debit spreads"
    return None


def _leg_spread_limit(idea: dict) -> float:
    """Widest bid-ask allowed on a leg: MAX_LEG_SPREAD_PCT for indices, MAX_LEG_SPREAD_PCT_STOCK for stocks."""
    from scanner.options_chain import INDEX_NAMES
    return MAX_LEG_SPREAD_PCT if str(idea.get("symbol", "")).upper() in INDEX_NAMES else MAX_LEG_SPREAD_PCT_STOCK


def setup_edge(setup: str | None, direction: int, backtest: dict | None, trading_days: float) -> dict:
    """
    Grade a setup against the level backtest (daily timeframe). The backtest's numbers are measured in
    the setup's own direction, so they flip when the trade bets the other way.
    Only a statistically clear effect produces drift for the EV model; anything else counts as zero.
    """
    base = {"setup": setup, "grade": "untested", "drift_pct": 0.0}
    if not setup or setup not in SETUP_DIRECTION or not direction or not backtest or not backtest.get("available"):
        return base
    rows = [r for r in backtest.get("summary", []) if r.get("label") == setup and r.get("tf") == "D"]
    if not rows:
        return base
    row = min(rows, key=lambda r: abs(float(r["horizon"]) - trading_days))
    h = float(row["horizon"])
    aligned = SETUP_DIRECTION[setup] * direction           # +1: trade bets the way the setup points
    diff, lo, hi = (float(row[k]) for k in ("diff", "ci_lo", "ci_hi"))
    if aligned < 0:
        diff, lo, hi = -diff, -hi, -lo
    wf = next((w for w in backtest.get("walkforward", []) if w.get("label") == setup and w.get("tf") == "D"), {})
    yrs, tests = int(wf.get("years_positive") or 0), int(wf.get("test_years") or 0)
    yrs_al = yrs if aligned > 0 else tests - yrs
    q = float(row["q"]) if row.get("q") not in (None, "") else None
    significant = q is None or q <= MAX_Q
    if significant and lo > 0 and tests and yrs_al >= math.ceil(tests * 2 / 3):
        grade = "supported"
    elif significant and hi < 0:
        grade = "against"
    else:
        grade = "unproven"
    # Price drift the event implies (in %), scaled from the backtest horizon to the trade's horizon.
    price_drift = float(row.get("exret_pct_event") or 0) * SETUP_DIRECTION[setup]
    drift = price_drift * min(trading_days / h, 3) if grade in ("supported", "against") else 0.0
    return {"setup": setup, "grade": grade, "horizon": int(h), "n_events": int(row.get("n_events") or 0),
            "edge_atr": round(diff, 3), "ci": [round(lo, 3), round(hi, 3)],
            "walkforward": f"{yrs_al}/{tests} years" if tests else None,
            "q": round(q, 3) if q is not None else None,
            "drift_pct": round(drift, 3)}


# ── Putting it together ──────────────────────────────────────────

def evaluate_idea(idea: dict, legs: list[dict], spot: float, lot: int | None, days: float,
                  vol: dict, edge: dict, plan: dict, vix: float | None, budget_factor: float = 1.0) -> dict:
    """Numbers for one idea. `legs` carry price (mid or LTP), spread info and source."""
    prof = profile(legs)
    ivs = [leg["iv"] for leg in legs if leg.get("iv")]
    sigma_iv = float(np.mean(ivs)) if ivs else vol.get("atm_iv")
    rv = vol.get("rv20")
    sigma_model = float(np.mean([x for x in (sigma_iv, rv) if x])) if (sigma_iv or rv) else None
    market = lognormal_stats(legs, spot, sigma_iv, days, 0.0, RISK_FREE) if sigma_iv else None
    # POP from the model's distribution; EV from per-leg pricing (skew kept, forward carry included).
    model = lognormal_stats(legs, spot, sigma_model, days, edge["drift_pct"], RISK_FREE) if sigma_model else None
    if model and sigma_iv:
        ev = model_ev(legs, spot, days, sigma_model / sigma_iv, edge["drift_pct"], RISK_FREE, sigma_iv)
        if math.isfinite(ev):
            model = {**model, "ev": round(ev, 2)}
    slippage = sum((leg["ask"] - leg["bid"]) / 2 for leg in legs if leg.get("source") == "mid")
    if any(leg.get("source") != "mid" for leg in legs):
        liquidity = "no_quote"
    elif (max((leg.get("spread_pct") or 0) for leg in legs) > _leg_spread_limit(idea)
          or (prof["max_profit"] and slippage > MAX_SLIPPAGE_SHARE * prof["max_profit"])):
        liquidity = "wide"
    else:
        liquidity = "ok"
    ev_net = round(model["ev"] - slippage, 2) if model else None
    score = round(ev_net / prof["max_loss"], 3) if ev_net is not None and prof["max_loss"] else None
    d = DIRECTION.get(idea.get("direction", "neutral"), 0)
    return {**idea, **prof, "dir": d, "spot": spot, "lot": lot, "days": round(days, 1), "legs": legs,
            "sigma_iv": round(sigma_iv, 2) if sigma_iv else None,
            "sigma_model": round(sigma_model, 2) if sigma_model else None,
            "pop_market": market["pop"] if market else None, "ev_market": market["ev"] if market else None,
            "pop": model["pop"] if model else None, "ev": model["ev"] if model else None,
            "slippage": round(slippage, 2), "liquidity": liquidity, "ev_net": ev_net, "score": score,
            "vol": vol, "edge": edge, "size": size_position(prof["max_loss"], lot, plan, vix, budget_factor)}


def load_plan() -> dict:
    import yaml
    with open(ROOT / "config" / "trading_plan.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_backtest() -> dict | None:
    try:
        from levels import views
        return views.backtest("")
    except Exception as e:
        logger.warning(f"Backtest not available: {e}")
        return None


def daily_closes(symbol: str):
    from levels import data as ld
    from scanner.options_chain import INDEX_NAMES
    d = ld.index_daily(symbol) if symbol in INDEX_NAMES else ld.stock_daily(symbol)
    return None if d is None or d.empty else d["close"]


def trading_days_between(start: date, end: date) -> float:
    return max(np.busday_count(start, end), 0) + 0.5      # + the expiry session itself, roughly


def evaluate_ideas(kite, ideas: list[dict], today: date | None = None, budget_factor: float = 1.0) -> dict:
    """Quote every leg, evaluate each idea, then choose the portfolio. Reads Kite only."""
    from scanner import options_chain as oc
    today = today or oc.today_ist()
    plan, backtest = load_plan(), load_backtest()
    vix_df = None
    try:
        from levels import data as ld
        vix_df = ld.vix_daily()
    except Exception:
        pass
    vix_closes = vix_df["close"].to_numpy() if vix_df is not None else None
    vix = float(vix_closes[-1]) if vix_closes is not None and len(vix_closes) else None
    roc = vix_roc_5d(vix_closes)
    ideas = [{**i, "vix_roc_5d": roc, "vix_expanding": roc is not None and roc >= VIX_EXPAND_PCT} for i in ideas]
    iv_hist = oc._load_iv_history()
    instruments = oc._instruments(kite)
    closes_cache: dict = {}

    def closes(sym):
        if sym not in closes_cache:
            closes_cache[sym] = daily_closes(sym)
        return closes_cache[sym]

    # One quote call for every leg and every spot.
    resolved = []
    keys: set[str] = set()
    for idea in ideas:
        sym = idea["symbol"].upper()
        exp = date.fromisoformat(idea["expiry"])
        rows = []
        for leg in idea["legs"]:
            inst = next((r for r in instruments if r["name"] == sym and r["expiry"] == exp
                         and float(r["strike"]) == float(leg["strike"])
                         and r["instrument_type"] == ("CE" if leg["type"] == "C" else "PE")), None)
            rows.append(inst)
            if inst:
                keys.add(f'{inst["exchange"]}:{inst["tradingsymbol"]}')
        spot_key = ":".join(oc.SPOT_SYMBOLS.get(sym, ("NSE", sym)))
        keys.add(spot_key)
        resolved.append((idea, sym, exp, rows, spot_key))
    quotes: dict = {}
    klist = sorted(keys)
    for i in range(0, len(klist), 400):
        quotes.update(kite.quote(klist[i:i + 400]))

    out = []
    for idea, sym, exp, rows, spot_key in resolved:
        idea = {**idea, "symbol": sym}
        missing = [leg for leg, r in zip(idea["legs"], rows) if r is None]
        spot = (quotes.get(spot_key) or {}).get("last_price")
        if missing or not spot:
            out.append({**idea, "error": "contract not found" if missing else "no spot price",
                        "dir": DIRECTION.get(idea.get("direction"), 0)})
            continue
        exp_dt = datetime.combine(exp, oc.EXPIRY_TIME, oc.IST)
        t_years = max((exp_dt - oc.now_ist()).total_seconds(), 60) / (365 * 86400)
        legs = []
        for leg, r in zip(idea["legs"], rows):
            q = leg_quote(quotes.get(f'{r["exchange"]}:{r["tradingsymbol"]}', {}))
            price = q["mid"] or 0
            legs.append({"side": leg["side"], "type": leg["type"], "strike": float(leg["strike"]),
                         "price": price, "tradingsymbol": r["tradingsymbol"], "exchange": r["exchange"], **q,
                         "iv": oc.implied_vol(price, spot, float(leg["strike"]), t_years, leg["type"] == "C")
                         if price else None})
        c = closes(sym)
        ivs = [leg["iv"] for leg in legs if leg["iv"]]
        leg_iv = round(float(np.mean(ivs)), 2) if ivs else None
        vol = vol_context(leg_iv, c.to_numpy() if c is not None else None, iv_hist.get(sym), vix_closes)
        tdays = trading_days_between(today, exp)
        edge = setup_edge(idea.get("setup"), DIRECTION.get(idea.get("direction"), 0), backtest, tdays)
        factor = budget_factor * (VIX_SIZE_FACTOR if idea.get("vix_expanding") else 1.0)
        out.append(evaluate_idea(idea, legs, spot, rows[0].get("lot_size"), t_years * 365, vol, edge, plan, vix,
                                 factor))

    risk = plan.get("risk", {})
    select_portfolio([o for o in out], lambda a, b: returns_corr(closes(a), closes(b)),
                     int(risk.get("max_open_positions", 3)), int(risk.get("max_same_direction_positions", 2)),
                     require_edge=bool((plan.get("automation") or {}).get("require_edge", True)))
    for o in out:
        o.setdefault("selected", False)
    market_open = any(leg.get("source") == "mid" for o in out for leg in o.get("legs", []) if isinstance(leg, dict))
    regime, mult = regime_multiplier(plan, vix)
    return {"asof": oc.now_ist().isoformat(timespec="seconds"), "quotes": "live book" if market_open else
            "last traded prices (order book empty: market closed)", "vix": vix, "regime": regime,
            "size_multiplier": mult, "budget_factor": budget_factor, "plan": {k: risk.get(k) for k in (
                "max_risk_per_trade_pct", "max_risk_per_trade_inr", "max_open_positions",
                "max_same_direction_positions", "max_lots_per_position")},
            "capital": plan.get("account", {}).get("capital_allocated"),
            "backtest_run": backtest.get("run") if backtest else None, "ideas": out}


# ── Daily ATM IV recording ───────────────────────────────────────

IV_RECORD_NAMES = ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX")


def is_trading_day(d: date) -> bool:
    if d.weekday() >= 5:
        return False
    try:
        from scanner import holidays
        for h in holidays.load().get("holidays", []):
            if h.get("date") == d.isoformat() and "closed" in str(h.get("nse_bse", "")).lower():
                return False
    except Exception:
        pass
    return True


def atm_iv_now(kite, name: str) -> float | None:
    """ATM IV of the nearest expiry from two quotes (ATM call and put at mid). Cheap enough to run daily."""
    from scanner import options_chain as oc
    today = oc.today_ist()
    rows = [r for r in oc._instruments(kite) if r["name"] == name and r["instrument_type"] in ("CE", "PE")
            and r["expiry"] >= today]
    spot = oc.get_spot(kite, name)
    if not rows or not spot:
        return None
    exp = min(r["expiry"] for r in rows)
    rows = [r for r in rows if r["expiry"] == exp]
    atm = min({r["strike"] for r in rows}, key=lambda k: abs(k - spot))
    pair = [r for r in rows if r["strike"] == atm]
    keys = [f'{r["exchange"]}:{r["tradingsymbol"]}' for r in pair]
    q = kite.quote(keys)
    t = max((datetime.combine(exp, oc.EXPIRY_TIME, oc.IST) - oc.now_ist()).total_seconds(), 60) / (365 * 86400)
    ivs = []
    for r, k in zip(pair, keys):
        price = leg_quote(q.get(k, {}))["mid"]
        iv = oc.implied_vol(price, spot, atm, t, r["instrument_type"] == "CE") if price else None
        if iv:
            ivs.append(iv)
    return round(sum(ivs) / len(ivs), 2) if ivs else None


def record_daily_iv(kite) -> dict:
    from scanner import options_chain as oc
    done = {}
    for name in IV_RECORD_NAMES:
        try:
            iv = atm_iv_now(kite, name)
            oc.record_atm_iv(name, iv)
            done[name] = iv
        except Exception as e:
            logger.warning(f"ATM IV record failed for {name}: {e}")
    return done
