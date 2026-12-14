"""
Option-level backtest on NSE daily index option prices (data/nse_fo/opt_*.csv.gz) and index closes
(data/ohlc/IDX_*.csv), November 2016 onward. It trades the actual option contracts, marks them every
day, applies the exit rules in core/exit_rules.py and charges the costs in core/charges.py.

Families tested
  levels      Kestrel's level picks, built exactly as the 9:30 picks build them (morning_picks._vertical,
              invalid_levels), from the level events the scanner would have seen (levels.backtest.
              generate_events, daily timeframe). Event on day t's close -> entry at day t+1's close.
  placebo     For every level trade, the same spread (same kind, width and anchor distance in ATRs) on two
              random days of the same index and year with no level event nearby. If levels add nothing,
              level trades and placebo trades earn the same.
  premium     Defined-risk premium selling, entered on the first trading day of every week: iron condors
              with short strikes 0.5 or 1.0 expected moves away and put credit spreads 1.0 expected move
              away, in a ~7-day and a ~28-day expiry. Results are split by implied vs realised volatility
              at entry, which is the test of "sell when options are rich".
  expiry_eve  Iron condor sold at the close of the day before an expiry, settled at expiry.

Sample split: the level backtest left out the last 730 days. Trades entered up to 2024-08-29 are
"in-sample", from 2024-11-27 "holdout" (untouched by any tuning), the gap between is an embargo.

Limits: daily closes only (no intraday stops, entries at the close); no bid/ask, so the spread paid is
the estimate in core/charges.py; index options only (the data has no stock options); strikes within 8% of
the index and expiries within 45 days are all that the data keeps.
"""
from __future__ import annotations

import argparse
import logging
import math
import time
import zlib
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from core import costs, exit_rules

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
FO_DIR = ROOT / "data" / "nse_fo"
OHLC_DIR = ROOT / "data" / "ohlc"
OUT_DIR = ROOT / "data" / "backtest"
SYMBOLS = ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY")
IN_SAMPLE_END = date(2024, 8, 29)
HOLDOUT_START = date(2024, 11, 27)
MIN_DAYS_TO_EXPIRY = 5                  # as the live picks
TENORS = {"weekly": (4, 12, 7), "monthly": (21, 38, 28)}   # min, max, target calendar days to expiry
EPOCH = np.datetime64("1970-01-01", "D")


def _d(day: int) -> date:
    return (EPOCH + np.timedelta64(int(day), "D")).astype(object)


def _n(d) -> int:
    return int((np.datetime64(pd.Timestamp(d).date(), "D") - EPOCH).astype(int))


# ── Data ──────────────────────────────────────────────────────────

class Market:
    """Option marks per contract and per day, index closes, VIX. Compact: about 50 MB for all years."""

    def __init__(self, symbols=SYMBOLS, start: date | None = None):
        cols = ["date", "symbol", "expiry", "strike", "type", "close", "settle", "volume"]
        frames = []
        for f in sorted(FO_DIR.glob("opt_*.csv.gz")):
            for ch in pd.read_csv(f, usecols=cols, chunksize=400_000):
                ch = ch[ch["symbol"].isin(symbols)]
                if ch.empty:
                    continue
                vol = ch["volume"].to_numpy(float)
                close, settle = ch["close"].to_numpy(float), ch["settle"].to_numpy(float)
                mark = np.where((vol > 0) & (close > 0), close, np.where(settle > 0, settle, close))
                frames.append(pd.DataFrame({
                    "sym": ch["symbol"].to_numpy(),
                    "d": (pd.to_datetime(ch["date"]).to_numpy().astype("datetime64[D]") - EPOCH).astype(np.int32),
                    "e": (pd.to_datetime(ch["expiry"]).to_numpy().astype("datetime64[D]") - EPOCH).astype(np.int32),
                    "k": ch["strike"].to_numpy(float),
                    "call": (ch["type"] == "CE").to_numpy(),
                    "mark": mark.astype(np.float32),
                    "traded": vol > 0}))
        df = pd.concat(frames, ignore_index=True)
        if start:
            df = df[df["d"] >= _n(start)]
        df = df.sort_values(["sym", "e", "k", "call", "d"], kind="mergesort").reset_index(drop=True)
        self.df = df
        self.D, self.E, self.K = df["d"].to_numpy(), df["e"].to_numpy(), df["k"].to_numpy()
        self.CALL, self.MARK, self.TRADED = df["call"].to_numpy(), df["mark"].to_numpy(float), df["traded"].to_numpy()
        self.contract = df.groupby(["sym", "e", "k", "call"], sort=False).indices
        self.day = df.groupby(["sym", "d"], sort=False).indices
        self.spot, self.cal = {}, {}
        for s in symbols:
            p = OHLC_DIR / f"IDX_{s}.csv"
            if not p.exists():
                continue
            sp = pd.read_csv(p, usecols=["date", "close"])
            days = (pd.to_datetime(sp["date"]).to_numpy().astype("datetime64[D]") - EPOCH).astype(np.int32)
            self.spot[s] = dict(zip(days.tolist(), sp["close"].astype(float).tolist()))
            self.cal[s] = np.array(sorted(self.spot[s]), dtype=np.int32)
        vx = OHLC_DIR / "IDX_INDIAVIX.csv"
        self.vix = {}
        if vx.exists():
            v = pd.read_csv(vx, usecols=["date", "close"])
            self.vix = dict(zip(((pd.to_datetime(v["date"]).to_numpy().astype("datetime64[D]") - EPOCH)
                                 .astype(np.int32)).tolist(), v["close"].astype(float).tolist()))
        self.data_end = int(self.D.max())
        logger.info(f"Loaded {len(df):,} option rows, {len(self.contract):,} contracts")

    def price(self, sym, e, k, call, day) -> tuple[float | None, bool]:
        idx = self.contract.get((sym, e, k, call))
        if idx is None:
            return None, False
        ds = self.D[idx]
        j = int(np.searchsorted(ds, day))
        if j < len(ds) and ds[j] == day:
            return float(self.MARK[idx[j]]), bool(self.TRADED[idx[j]])
        return None, False

    def chain(self, sym, day) -> pd.DataFrame | None:
        idx = self.day.get((sym, day))
        if idx is None:
            return None
        return pd.DataFrame({"e": self.E[idx], "k": self.K[idx], "call": self.CALL[idx],
                             "mark": self.MARK[idx], "traded": self.TRADED[idx]})

    def rv(self, sym, day, n=20) -> float | None:
        cal = self.cal.get(sym)
        if cal is None:
            return None
        j = int(np.searchsorted(cal, day, side="right"))
        if j < n + 1:
            return None
        c = np.array([self.spot[sym][int(x)] for x in cal[j - n - 1:j]])
        r = np.diff(np.log(c))
        return float(r.std(ddof=1) * math.sqrt(252) * 100)

    def realised(self, sym, d0, d1) -> float | None:
        cal = self.cal.get(sym)
        days = cal[(cal >= d0) & (cal <= d1)]
        if len(days) < 3:
            return None
        c = np.array([self.spot[sym][int(x)] for x in days])
        r = np.diff(np.log(c))
        return float(math.sqrt((r ** 2).mean() * 252) * 100)


# ── Pricing ───────────────────────────────────────────────────────

def _ncdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def black76(f, k, t, vol, call) -> float:
    if t <= 0 or vol <= 0:
        return max(0.0, (f - k) if call else (k - f))
    sd = vol * math.sqrt(t)
    d1 = (math.log(f / k) + sd * sd / 2) / sd
    d2 = d1 - sd
    return f * _ncdf(d1) - k * _ncdf(d2) if call else k * _ncdf(-d2) - f * _ncdf(-d1)


def implied_vol(price, f, k, t, call) -> float | None:
    intrinsic = max(0.0, (f - k) if call else (k - f))
    if price is None or t <= 0 or price <= intrinsic + 1e-9:
        return None
    lo, hi = 1e-4, 5.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if black76(f, k, t, mid, call) > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def atm(chain: pd.DataFrame, e: int, day: int, spot: float) -> tuple[float, float] | None:
    """(forward, ATM implied vol %) for one expiry, from the traded call and put nearest the money."""
    c = chain[(chain["e"] == e) & chain["traded"]]
    calls = c[c["call"]].set_index("k")["mark"]
    puts = c[~c["call"]].set_index("k")["mark"]
    both = sorted(set(calls.index) & set(puts.index), key=lambda k: abs(k - spot))
    if not both:
        return None
    k = both[0]
    f = k + float(calls[k]) - float(puts[k])
    t = (e - day) / 365
    ivs = [v for v in (implied_vol(float(calls[k]), f, k, t, True), implied_vol(float(puts[k]), f, k, t, False)) if v]
    if not ivs or f <= 0:
        return None
    return f, float(np.mean(ivs)) * 100


# ── Trades ────────────────────────────────────────────────────────

def _sign(leg) -> int:
    return 1 if leg["side"] == "B" else -1


def _intrinsic(leg, s) -> float:
    return max(0.0, s - leg["strike"]) if leg["type"] == "C" else max(0.0, leg["strike"] - s)


def run_trade(m: Market, sym: str, e: int, legs: list[dict], entry_day: int, meta: dict) -> list[dict] | None:
    """Enter at entry_day's close, mark daily, apply every exit rule. One output row per rule."""
    from scanner.trade_quality import profile
    entry = []
    for leg in legs:
        p, traded = m.price(sym, e, leg["strike"], leg["type"] == "C", entry_day)
        if p is None or not traded or p <= 0:
            return None                          # every leg must have traded on the entry day
        entry.append(p)
    prof = profile([{**leg, "price": p} for leg, p in zip(legs, entry)])
    if not prof["max_loss"] or prof["max_loss"] <= 0 or prof["max_profit"] is None or prof["max_profit"] <= 0:
        return None
    net = prof["net"]
    cal = m.cal[sym]
    days = cal[(cal > entry_day) & (cal <= e)]
    if e > m.data_end or len(days) == 0:
        return None                              # not expired inside the data
    path, leg_px, fallbacks, clamps = [], [], 0, 0
    for n_i, day in enumerate(days):
        day = int(day)
        s = m.spot[sym][day]
        final = n_i == len(days) - 1
        if final:
            px = [_intrinsic(leg, s) for leg in legs]
        else:
            px = []
            for leg in legs:
                p, _ = m.price(sym, e, leg["strike"], leg["type"] == "C", day)
                if p is None:
                    p, fallbacks = _intrinsic(leg, s), fallbacks + 1
                px.append(p)
        pnl = net + sum(_sign(leg) * p for leg, p in zip(legs, px))
        if not final:
            # Stale or untraded marks can price a spread outside what it can be worth; clamp to its range.
            clamped = min(max(pnl, -prof["max_loss"]), prof["max_profit"])
            clamps += clamped != pnl
            pnl = clamped
        path.append({"pnl": pnl, "spot": s, "days_left": len(days) - 1 - n_i, "final": final, "day": day})
        leg_px.append(px)
    lot = costs.LOT_SIZE.get(sym, 1)
    risk = prof["max_loss"] * lot
    rows = []
    for rule in exit_rules.RULES:
        i, pnl, reason = exit_rules.simulate(path, prof["max_profit"], prof["max_loss"], rule,
                                             meta.get("invalid_below"), meta.get("invalid_above"))
        settled = reason == "expiry"
        c1 = costs.round_trip(sym, legs, entry, leg_px[i], lot, settled)
        c2 = costs.round_trip(sym, legs, entry, leg_px[i], lot, settled, slip_mult=2.0)
        gross = pnl * lot
        rows.append({**meta, "symbol": sym, "entry": _d(entry_day), "expiry": _d(e), "dte": e - entry_day,
                     "legs": " ".join(f"{l['side']}{l['strike']:g}{l['type']}" for l in legs),
                     "net_entry": round(net, 2), "max_profit": round(prof["max_profit"], 2),
                     "max_loss": round(prof["max_loss"], 2), "rule": rule, "exit_reason": reason,
                     "exit": _d(path[i]["day"]), "days_held": i + 1, "pnl_unit": round(pnl, 2),
                     "cost": c1["total"], "cost_spread": c1["spread"], "cost_charges": c1["charges"],
                     "r_gross": gross / risk, "r_net": (gross - c1["total"]) / risk,
                     "r_net_2x": (gross - c2["total"]) / risk, "win": gross - c1["total"] > 0,
                     "fallback_marks": fallbacks, "clamped_marks": clamps})
    return rows


def sample_of(d: date) -> str:
    return "in_sample" if d <= IN_SAMPLE_END else ("holdout" if d >= HOLDOUT_START else "embargo")


def _expiry_for(chain: pd.DataFrame, day: int, lo: int, hi: int | None = None, target: int | None = None):
    es = sorted({int(x) for x in chain["e"].unique() if int(x) - day >= lo and (hi is None or int(x) - day <= hi)})
    if not es:
        return None
    return min(es, key=lambda x: abs((x - day) - target)) if target else es[0]


# ── Family: Kestrel level picks (+ placebo) ───────────────────────

SETUP_TRADES = {   # label -> [(kind, direction, anchor side)], as morning_picks.rule_ideas
    "break_up": [("bull_call", "bullish", None)],
    "break_down": [("bear_put", "bearish", None), ("bull_put", "bullish", "sup_upper")],
    "retest_up": [("bull_put", "bullish", "sup_upper")],
    "retest_down": [("bear_call", "bearish", "res_lower")],
    "near_support": [("bull_put", "bullish", "sup_upper")],
    "near_resistance": [("bear_call", "bearish", "res_lower")],
}


def _level_trade(m, sym, inst, i, label, kind, anchor_side, rng_tag, placebo_of=None):
    """Build and run one level-style spread entered the day after inst index i."""
    from levels.core import nearest_zones
    from scanner.morning_picks import _vertical, already_invalid, invalid_levels, widths
    if i + 1 >= len(inst.dates):
        return None
    d_evt = int((inst.dates[i].astype("datetime64[D]") - EPOCH).astype(int))
    entry_day = int((inst.dates[i + 1].astype("datetime64[D]") - EPOCH).astype(int))
    atr = float(inst.datr[i])
    spot = m.spot[sym].get(entry_day)
    ch = m.chain(sym, entry_day)
    if not np.isfinite(atr) or not spot or ch is None:
        return None
    e = _expiry_for(ch, entry_day, MIN_DAYS_TO_EXPIRY)
    if e is None:
        return None
    strikes = sorted({float(k) for k in ch.loc[ch["e"] == e, "k"]})
    if len(strikes) < 4:
        return None
    if placebo_of is None:
        st = inst.states["D"]
        zones, _ = inst.zones("D", st.k_at(inst.dates[i]))
        sup, res, _ = nearest_zones(zones, float(inst.c[i]))
        sup = (sup.lower, sup.upper) if sup is not None else None
        res = (res.lower, res.upper) if res is not None else None
        anchor = {"sup_upper": sup[1] if sup else None, "res_lower": res[0] if res else None}.get(anchor_side)
        if anchor_side and anchor is None:
            return None
        lv = invalid_levels(label, kind, sup, res)
        rel = {"anchor_atr": None if anchor is None else (anchor - spot) / atr,
               "below_atr": None if lv["invalid_below"] is None else (lv["invalid_below"] - spot) / atr,
               "above_atr": None if lv["invalid_above"] is None else (lv["invalid_above"] - spot) / atr}
    else:
        rel = placebo_of
        anchor = None if rel["anchor_atr"] is None else spot + rel["anchor_atr"] * atr
        lv = {"invalid_below": None if rel["below_atr"] is None else spot + rel["below_atr"] * atr,
              "invalid_above": None if rel["above_atr"] is None else spot + rel["above_atr"] * atr}
    if already_invalid(spot, lv):
        return None
    n = widths(strikes, atr)[0]                  # about one daily ATR wide
    legs = _vertical(kind, strikes, spot, atr, anchor, n)
    if not legs:
        return None
    meta = {"family": "placebo" if placebo_of is not None else "levels", "strategy": kind, "setup": label,
            "tenor": "", "event_day": _d(d_evt), "iv": None, "rv20": m.rv(sym, entry_day),
            "vix": m.vix.get(entry_day), **lv}
    rows = run_trade(m, sym, e, legs, entry_day, meta)
    return (rows, rel) if rows else None


def level_family(m: Market, sym: str, placebos: int = 2, seed: int = 7) -> list[dict]:
    from levels import data as ld
    from levels.backtest import generate_events
    from levels.core import Instrument
    daily = ld.index_daily(sym)
    if daily is None or sym not in m.spot:
        return []
    inst = Instrument(sym, daily, kind="index")
    events = [ev for ev in generate_events(inst) if ev["tf"] == "D" and ev["label"] in SETUP_TRADES]
    first_opt = int(m.D[m.df["sym"].to_numpy() == sym].min()) if (m.df["sym"] == sym).any() else None
    if first_opt is None:
        return []
    near_event = set()
    for ev in events:
        near_event.update(range(ev["i"] - 5, ev["i"] + 6))
    by_year: dict[int, list[int]] = {}
    for i, d64 in enumerate(inst.dates):
        if i not in near_event and np.isfinite(inst.datr[i]):
            by_year.setdefault(pd.Timestamp(d64).year, []).append(i)
    rng = np.random.default_rng(seed + zlib.crc32(sym.encode()))
    out = []
    for ev in events:
        if _n(ev["date"]) < first_opt:
            continue
        for kind, _direction, anchor_side in SETUP_TRADES[ev["label"]]:
            got = _level_trade(m, sym, inst, ev["i"], ev["label"], kind, anchor_side, "evt")
            if not got:
                continue
            rows, rel = got
            out += rows
            pool = by_year.get(ev["date"].year, [])
            for j in (rng.choice(pool, size=min(placebos, len(pool)), replace=False) if pool else []):
                pg = _level_trade(m, sym, inst, int(j), ev["label"], kind, anchor_side, "plc", placebo_of=rel)
                if pg:
                    out += pg[0]
    return out


# ── Family: premium selling ───────────────────────────────────────

def _credit_legs(strikes, f, em, dist, side):
    step = min(b - a for a, b in zip(strikes, strikes[1:]))
    w = max(step, round(0.5 * em / step) * step)
    legs = []
    if side in ("both", "put"):
        sp = max([k for k in strikes if k <= f - dist * em], default=None)
        if sp is None or (sp - w) not in strikes:
            return None
        legs += [{"side": "S", "type": "P", "strike": sp}, {"side": "B", "type": "P", "strike": sp - w}]
    if side in ("both", "call"):
        sc = min([k for k in strikes if k >= f + dist * em], default=None)
        if sc is None or (sc + w) not in strikes:
            return None
        legs += [{"side": "S", "type": "C", "strike": sc}, {"side": "B", "type": "C", "strike": sc + w}]
    return legs


PREMIUM_VARIANTS = (("condor_0.5em", 0.5, "both"), ("condor_1em", 1.0, "both"), ("putspread_1em", 1.0, "put"))


def premium_family(m: Market, sym: str) -> list[dict]:
    cal = m.cal.get(sym)
    if cal is None:
        return []
    weeks: dict[tuple, int] = {}
    for d in cal:
        iso = _d(int(d)).isocalendar()
        weeks.setdefault((iso[0], iso[1]), int(d))
    out = []
    for day in sorted(weeks.values()):
        ch, spot = m.chain(sym, day), m.spot[sym].get(day)
        if ch is None or not spot:
            continue
        rv = m.rv(sym, day)
        for tenor, (lo, hi, target) in TENORS.items():
            e = _expiry_for(ch, day, lo, hi, target)
            if e is None:
                continue
            fa = atm(ch, e, day, spot)
            if not fa:
                continue
            f, iv = fa
            em = f * iv / 100 * math.sqrt((e - day) / 365)
            strikes = sorted({float(k) for k in ch.loc[ch["e"] == e, "k"]})
            if len(strikes) < 6:
                continue
            real = m.realised(sym, day, e)
            for name, dist, side in PREMIUM_VARIANTS:
                legs = _credit_legs(strikes, f, em, dist, side)
                if not legs:
                    continue
                meta = {"family": "premium", "strategy": name, "setup": "", "tenor": tenor, "event_day": None,
                        "iv": round(iv, 2), "rv20": rv, "vix": m.vix.get(day), "rv_life": real,
                        "invalid_below": None, "invalid_above": None}
                rows = run_trade(m, sym, e, legs, day, meta)
                if rows:
                    out += rows
    return out


def expiry_eve_family(m: Market, sym: str) -> list[dict]:
    cal = m.cal.get(sym)
    if cal is None:
        return []
    exps = sorted({int(x) for x in m.E[m.df["sym"].to_numpy() == sym]})
    out = []
    calset = set(cal.tolist())
    for e in exps:
        if e not in calset:
            continue
        j = int(np.searchsorted(cal, e))
        if j == 0:
            continue
        day = int(cal[j - 1])
        if e - day > 4:
            continue
        ch, spot = m.chain(sym, day), m.spot[sym].get(day)
        if ch is None or not spot:
            continue
        fa = atm(ch, e, day, spot)
        if not fa:
            continue
        f, iv = fa
        em = f * iv / 100 * math.sqrt((e - day) / 365)
        strikes = sorted({float(k) for k in ch.loc[ch["e"] == e, "k"]})
        for name, dist in (("eve_condor_0.5em", 0.5), ("eve_condor_1em", 1.0)):
            legs = _credit_legs(strikes, f, em, dist, "both")
            if not legs:
                continue
            meta = {"family": "expiry_eve", "strategy": name, "setup": "", "tenor": "1-day", "event_day": None,
                    "iv": round(iv, 2), "rv20": m.rv(sym, day), "vix": m.vix.get(day),
                    "invalid_below": None, "invalid_above": None}
            rows = run_trade(m, sym, e, legs, day, meta)
            if rows:
                out += [r for r in rows if r["rule"] == "hold"]
    return out


# ── Summaries ─────────────────────────────────────────────────────

def boot_ci(r: np.ndarray, groups: np.ndarray, reps: int = 1000, seed: int = 1) -> tuple[float, float]:
    """95% interval of the mean, resampling whole months (trades in one month are not independent)."""
    if len(r) < 5:
        return (math.nan, math.nan)
    s = pd.DataFrame({"r": r, "g": groups}).groupby("g")["r"].agg(["sum", "count"])
    sums, cnts = s["sum"].to_numpy(), s["count"].to_numpy()
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(sums), (reps, len(sums)))
    means = sums[idx].sum(1) / cnts[idx].sum(1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def summarize(df: pd.DataFrame, by: list[str]) -> pd.DataFrame:
    rows = []
    for key, g in df.groupby(by, dropna=False):
        key = key if isinstance(key, tuple) else (key,)
        lo, hi = boot_ci(g["r_net"].to_numpy(), pd.to_datetime(g["entry"]).dt.to_period("M").astype(str).to_numpy())
        rows.append({**dict(zip(by, key)), "trades": len(g), "win_pct": round(100 * g["win"].mean(), 1),
                     "r_gross": round(g["r_gross"].mean(), 3), "r_net": round(g["r_net"].mean(), 3),
                     "ci_lo": round(lo, 3), "ci_hi": round(hi, 3), "r_net_2x": round(g["r_net_2x"].mean(), 3),
                     "cost_r": round((g["r_gross"] - g["r_net"]).mean(), 3),
                     "worst_r": round(g["r_net"].min(), 2)})
    return pd.DataFrame(rows)


def _table(df: pd.DataFrame) -> str:
    if df.empty:
        return "_no trades_\n"
    cols = list(df.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for _, r in df.iterrows():
        lines.append("| " + " | ".join("" if (isinstance(v, float) and math.isnan(v)) else str(v) for v in r) + " |")
    return "\n".join(lines) + "\n"


def report(t: pd.DataFrame, meta: list[str]) -> str:
    out = ["# Option backtest", "", *[f"- {x}" for x in meta], "",
           "R = profit or loss as a share of the trade's maximum loss, after costs (r_net). r_gross is before costs, "
           "r_net_2x with double the assumed spread. ci = 95% interval of the mean r_net, resampling months. "
           "An edge needs r_net above zero with ci_lo above zero, in-sample AND holdout.", ""]
    lv = t[t["family"].isin(["levels", "placebo"])]
    if not lv.empty:
        out += ["## 1. Kestrel level picks vs the same trades on random days", "",
                "Exit rule: Kestrel live (stop, profit ladder, level break).", ""]
        k = lv[lv["rule"] == "kestrel"]
        out += [_table(summarize(k, ["family", "sample"])), ""]
        out += ["By setup (all years):", "", _table(summarize(k, ["setup", "strategy", "family"])), ""]
        out += ["## 2. Exit rules on the level picks (all years)", "",
                _table(summarize(lv[lv["family"] == "levels"], ["rule"])), ""]
    pr = t[t["family"] == "premium"]
    if not pr.empty:
        h = pr[pr["rule"] == "hold"]
        out += ["## 3. Premium selling (hold to expiry)", "", _table(summarize(h, ["strategy", "tenor", "sample"])), ""]
        hb = h.assign(iv_rv=pd.cut(h["iv"] / h["rv20"], [0, 0.85, 1.0, 1.2, 99],
                                   labels=["<0.85 cheap", "0.85-1.0", "1.0-1.2", ">1.2 rich"]))
        out += ["### By implied / realised vol at entry (all years, all premium strategies)", "",
                _table(summarize(hb, ["iv_rv", "tenor"])), ""]
        out += ["### By symbol (condor 1 EM)", "",
                _table(summarize(h[h["strategy"] == "condor_1em"], ["symbol", "tenor"])), ""]
        out += ["### Exit rules (premium, all years)", "", _table(summarize(pr, ["rule", "tenor"])), ""]
        vrp = h.drop_duplicates(["symbol", "entry", "tenor"]).dropna(subset=["iv", "rv_life"])
        if not vrp.empty:
            g = vrp.groupby(["symbol", "tenor"]).apply(lambda x: pd.Series({
                "entries": len(x), "avg_iv": round(x["iv"].mean(), 1), "avg_realised": round(x["rv_life"].mean(), 1),
                "iv_above_realised_pct": round(100 * (x["iv"] > x["rv_life"]).mean(), 1)}), include_groups=False).reset_index()
            out += ["### The volatility risk premium itself: implied vol at entry vs vol realised to expiry", "", _table(g), ""]
        yr = h[h["strategy"] == "condor_1em"].assign(year=pd.to_datetime(h["entry"]).dt.year)
        out += ["### Condor 1 EM by year", "", _table(summarize(yr, ["year", "tenor"])), ""]
    ee = t[t["family"] == "expiry_eve"]
    if not ee.empty:
        out += ["## 4. Expiry-eve condors (sold at the prior close, settled at expiry)", "",
                _table(summarize(ee, ["strategy", "symbol", "sample"])), ""]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Option-level backtest on NSE index options")
    ap.add_argument("--symbols", default=",".join(SYMBOLS))
    ap.add_argument("--families", default="levels,premium,expiry_eve")
    ap.add_argument("--start", default=None, help="YYYY-MM-DD")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    t0 = time.time()
    syms = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    fams = {f.strip() for f in a.families.split(",")}
    m = Market(syms, date.fromisoformat(a.start) if a.start else None)
    rows = []
    for s in syms:
        if "levels" in fams:
            r = level_family(m, s)
            logger.info(f"{s}: levels {len(r) // len(exit_rules.RULES)} trades")
            rows += r
        if "premium" in fams:
            r = premium_family(m, s)
            logger.info(f"{s}: premium {len(r) // len(exit_rules.RULES)} trades")
            rows += r
        if "expiry_eve" in fams:
            r = expiry_eve_family(m, s)
            logger.info(f"{s}: expiry-eve {len(r)} trades")
            rows += r
    t = pd.DataFrame(rows)
    if t.empty:
        print("No trades.")
        return None
    t["sample"] = [sample_of(d) for d in t["entry"]]
    out = Path(a.out) if a.out else OUT_DIR / f"options_{datetime.now():%Y%m%d_%H%M}"
    out.mkdir(parents=True, exist_ok=True)
    t.to_csv(out / "trades.csv", index=False)
    meta = [f"Run {datetime.now():%Y-%m-%d %H:%M}, {time.time() - t0:.0f}s",
            f"Symbols: {', '.join(syms)}; option data {_d(int(m.D.min()))} to {_d(m.data_end)}",
            f"In-sample: entries to {IN_SAMPLE_END}; holdout: from {HOLDOUT_START}",
            "Costs: Zerodha charges at today's rates + half the estimated bid-ask spread per order "
            f"({', '.join(f'{k} {v * 100:g}%' for k, v in costs.HALF_SPREAD_PCT.items())} of premium)",
            "Lot sizes: " + ", ".join(f"{k} {v}" for k, v in costs.LOT_SIZE.items())]
    text = report(t, meta)
    (out / "report.md").write_text(text, encoding="utf-8")
    print(text)
    print(f"\nSaved to {out}")
    return out


if __name__ == "__main__":
    main()
