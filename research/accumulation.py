"""
ACCUMULATION: does a slow, steady build-up of stock futures OI with no news, while the price is still quiet,
come before a move (and before news) in the build-up's direction?

Rules, fixed on 2026-12-06 BEFORE looking at any result. Stock-day t (data up to t's close only):
  1  slow OI rise    10-day log change of futures OI (all expiries) minus that day's median over all F&O
                     stocks, z-scored against the stock's own previous 250 days: z >= 2
  2  steady          OI rose on at least 7 of the 10 days
  3  not one spike   no single day is more than 40% of the 10-day rise
  4  price quiet     10-day price move between 0.3 and 1.5 ATR(14); its sign is the direction of the bet
  5  no news         no day in the 10 with |return| > 3 x the stock's ATR% or volume > 3 x its 50-day median
  6  not arbitrage   futures basis (annualised, near month vs spot) not more than 2 SD above its 60-day mean
  7  options agree   10-day OTM call OI change minus OTM put OI change has the bet's sign; ATM implied vol up
                     over the 10 days while 10-day realised vol is not up more than 10%
  8  real buying     average delivery % over the 10 days above the 60 days before
  9  room            OI below 80% of MWPL and not in the ban
 10  clean data      no daily OI change over 80% in the window (splits, bonuses), not within 3 days of expiry
Cooldown: a stock signals at most once per 20 trading days.

Outcome: from the next day's OPEN to the close 5, 10 and 20 trading days later, in the bet's direction, minus
the same-period equal-weight average of all F&O stocks (market-adjusted). Also: is there a NEWS DAY (rule 5's
definition) within the next 20 days, and does it move the bet's way, compared with all stock-days?
Development period: up to 2023-12-31. The holdout (2024-01-01 on) is run once, with --holdout.
Reported: all rules (the signal), and diagnostics that drop one rule group at a time (rules 6-8).

  python -m research.accumulation [--holdout]
"""
from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from levels import data as ld, nse_extra, nse_fo  # noqa: E402

DEV_END, HOLD_START = "2023-12-31", "2024-01-01"
W, ZWIN, Z_MIN, UP_DAYS, MAX_SHARE = 10, 250, 2.0, 7, 0.40
MOVE_LO, MOVE_HI, NEWS_K, VOL_K = 0.3, 1.5, 3.0, 3.0
BASIS_Z, RV_UP, MWPL_MAX, SPLIT, COOLDOWN = 2.0, 1.10, 0.80, math.log(1.8), 20
HORIZONS = (5, 10, 20)
COST_PCT = 0.15                       # round trip in a stock future: charges + slippage, % of price
OUT = ROOT / "data" / "backtest" / "accumulation"


def _ncdf(x):
    """Standard normal CDF (Abramowitz-Stegun 7.1.26 erf, error < 1.5e-7)."""
    z = np.abs(x) / math.sqrt(2)
    t = 1 / (1 + 0.3275911 * z)
    erf = 1 - t * (0.254829592 + t * (-0.284496736 + t * (1.421413741 + t * (-1.453152027 + t * 1.061405429)))) * np.exp(-z * z)
    return 0.5 * (1 + np.sign(x) * erf)


def _bs_call(f, k, t, s):
    d1 = (np.log(f / k) + 0.5 * s * s * t) / (s * np.sqrt(t))
    return f * _ncdf(d1) - k * _ncdf(d1 - s * np.sqrt(t))


def implied_vol(price, f, k, t, call=True):
    """Black-76 with zero rate, vectorised bisection. NaN where the price is outside the no-arbitrage range."""
    price, f, k, t = (np.asarray(x, float) for x in (price, f, k, t))
    if not call:
        price = price + f - k                      # put-call parity on the future
    lo, hi = np.full(price.shape, 1e-3), np.full(price.shape, 5.0)
    ok = (t > 0) & (k > 0) & (price > np.maximum(f - k, 0) + 1e-9) & (price < f)
    f, k = np.where(ok, f, 1.0), np.where(ok, k, 1.0)
    for _ in range(60):
        mid = (lo + hi) / 2
        v = _bs_call(f, k, np.where(ok, t, 1.0), mid)
        hi = np.where(v > price, mid, hi)
        lo = np.where(v > price, lo, mid)
    return np.where(ok, (lo + hi) / 2, np.nan)


def stock_frame(sym: str, fut: pd.DataFrame, opt: pd.DataFrame | None, dl: pd.DataFrame | None,
                mw: pd.DataFrame | None) -> pd.DataFrame | None:
    px = ld.stock_daily(sym)
    if px is None or px.empty:
        return None
    px = px.copy()
    px.index = pd.to_datetime(px.index)
    f = fut.set_index("date")[["oi", "near_close", "near_expiry"]]
    d = px.join(f, how="inner")
    if len(d) < ZWIN + 60:
        return None
    if opt is not None:
        d = d.join(opt.set_index("date")[["ref", "otm_ce_chg", "otm_pe_chg", "near_expiry", "atm_strike", "atm_ce",
                                          "atm_pe"]].rename(columns={"near_expiry": "opt_exp"}), how="left")
    if dl is not None:
        d = d.join(dl.set_index("date")[["pct"]].rename(columns={"pct": "deliv"}), how="left")
    if mw is not None:
        d = d.join(mw.set_index("date")[["mwpl", "oi", "ban"]].rename(columns={"oi": "mw_oi"}), how="left")
    d["symbol"] = sym
    return d


def features(d: pd.DataFrame) -> pd.DataFrame:
    c, h, l, v = d["close"], d["high"], d["low"], d["volume"]
    prev = c.shift(1)
    tr = pd.concat([h - l, (h - prev).abs(), (l - prev).abs()], axis=1).max(axis=1)
    atr = tr.rolling(14).mean()
    ret = np.log(c / prev)
    loi = np.log(d["oi"].where(d["oi"] > 0))
    doi = loi.diff()
    out = pd.DataFrame(index=d.index)
    out["symbol"] = d["symbol"]
    out["oi10"] = loi - loi.shift(W)
    out["up_days"] = (doi > 0).astype(float).rolling(W).sum()
    out["max_share"] = doi.clip(lower=0).rolling(W).max() / out["oi10"].where(out["oi10"] > 0)
    out["move_atr"] = (c - c.shift(W)) / atr
    atr_pct = atr / c
    news = (ret.abs() > NEWS_K * atr_pct.shift(1)) | (v > VOL_K * v.rolling(50).median().shift(1))
    out["news_day"] = news
    out["news_in_window"] = news.astype(float).rolling(W).max()
    out["split_in_window"] = (doi.abs() > SPLIT).astype(float).rolling(W + 1).max()
    exp = pd.to_datetime(d["near_expiry"], errors="coerce")
    out["days_to_exp"] = (exp - d.index.to_series()).dt.days
    dte = out["days_to_exp"].clip(lower=1)
    basis = (d["near_close"] / c - 1) * 365 / dte
    out["basis_z"] = (basis - basis.rolling(60).mean().shift(1)) / basis.rolling(60).std().shift(1)
    if "otm_ce_chg" in d:
        out["opt_skew"] = d["otm_ce_chg"].rolling(W).sum() - d["otm_pe_chg"].rolling(W).sum()
        t = (pd.to_datetime(d["opt_exp"], errors="coerce") - d.index.to_series()).dt.days.clip(lower=1) / 365
        ivc = implied_vol(d["atm_ce"].fillna(0), d["ref"].fillna(0), d["atm_strike"].fillna(0), t.fillna(0), True)
        ivp = implied_vol(d["atm_pe"].fillna(0), d["ref"].fillna(0), d["atm_strike"].fillna(0), t.fillna(0), False)
        iv = pd.Series(np.nanmean(np.vstack([ivc, ivp]), axis=0), index=d.index)
        out["iv_chg"] = iv - iv.shift(W)
    rv = ret.rolling(W).std()
    out["rv_ratio"] = rv / rv.shift(W)
    if "deliv" in d:
        out["deliv_up"] = d["deliv"].rolling(W).mean() - d["deliv"].shift(W).rolling(60).mean()
    if "mwpl" in d:
        out["mwpl_use"] = d["mw_oi"] / d["mwpl"]
        out["ban"] = d["ban"]
    out["open_next"] = d["open"].shift(-1)
    for hz in HORIZONS:
        out[f"close_{hz}"] = c.shift(-hz)
    out["news_next20"] = news.astype(float)[::-1].rolling(20, min_periods=1).max()[::-1].shift(-1)
    out["jump_dir_next20"] = (ret.where(news)).shift(-1)[::-1].rolling(20, min_periods=1).apply(
        lambda x: np.nan if np.all(np.isnan(x)) else np.sign(x[~np.isnan(x)][-1]), raw=True)[::-1]
    return out


def add_cross_section(f: pd.DataFrame) -> pd.DataFrame:
    f = f.copy()
    f["oi10_rel"] = f["oi10"] - f.groupby(level=0)["oi10"].transform("median")
    g = f.groupby("symbol")["oi10_rel"]
    mu = g.transform(lambda s: s.rolling(ZWIN, min_periods=120).mean().shift(1))
    sd = g.transform(lambda s: s.rolling(ZWIN, min_periods=120).std().shift(1))
    f["oi_z"] = (f["oi10_rel"] - mu) / sd
    for hz in HORIZONS:
        r = f[f"close_{hz}"] / f["open_next"] - 1
        f[f"r{hz}"] = r
        f[f"mkt{hz}"] = r.groupby(level=0).transform("mean")
    return f


GROUPS = {"basis": ["basis"], "options": ["opt_skew", "iv"], "delivery": ["deliv"]}


def signal(f: pd.DataFrame, drop: tuple = ()) -> pd.Series:
    d = np.sign(f["move_atr"])
    ok = (f["oi_z"] >= Z_MIN) & (f["up_days"] >= UP_DAYS) & (f["max_share"] <= MAX_SHARE)
    ok &= f["move_atr"].abs().between(MOVE_LO, MOVE_HI) & (f["news_in_window"] == 0)
    ok &= (f["split_in_window"] == 0) & (f["days_to_exp"] > 3)
    if "basis" not in drop:
        ok &= ~(f["basis_z"] > BASIS_Z)
    if "opt_skew" not in drop:
        ok &= np.sign(f["opt_skew"]) == d
    if "iv" not in drop:
        ok &= (f["iv_chg"] > 0) & (f["rv_ratio"] <= RV_UP)
    if "deliv" not in drop:
        ok &= f["deliv_up"] > 0
    ok &= (f["mwpl_use"].fillna(0) < MWPL_MAX) & (f["ban"].fillna(0) == 0)
    return ok.fillna(False)


def cooldown(f: pd.DataFrame, mask: pd.Series) -> pd.Series:
    """At most one signal per stock per COOLDOWN of that stock's trading days."""
    pos = f.groupby("symbol").cumcount()
    keep = np.zeros(len(f), bool)
    idx = np.flatnonzero(mask.to_numpy())
    syms, p = f["symbol"].to_numpy(), pos.to_numpy()
    last: dict = {}
    for i in sorted(idx, key=lambda i: (syms[i], p[i])):
        if syms[i] not in last or p[i] - last[syms[i]] >= COOLDOWN:
            keep[i] = True
            last[syms[i]] = p[i]
    return pd.Series(keep, index=f.index)


def evaluate(f: pd.DataFrame, mask: pd.Series, name: str) -> list[dict]:
    s = f[mask].copy()
    d = np.sign(s["move_atr"])
    out = []
    base_news = f["news_next20"].mean()
    for side, sel in (("both", d != 0), ("long", d > 0), ("short", d < 0)):
        x = s[sel]
        dd = d[sel]
        row = {"test": name, "side": side, "n": len(x)}
        for hz in HORIZONS:
            ex = (x[f"r{hz}"] - x[f"mkt{hz}"]) * dd * 100
            m = ex.groupby(x.index.to_period("M")).mean().dropna()
            row[f"ex{hz}_pct"] = round(ex.mean(), 3) if len(ex) else None
            row[f"t{hz}_months"] = round(m.mean() / (m.std(ddof=1) / math.sqrt(len(m))), 2) if len(m) > 2 and m.std() else None
            row[f"win{hz}"] = round(100 * (ex > 0).mean(), 1) if len(ex) else None
            if hz == 20:
                row["net20_pct"] = round(ex.mean() - COST_PCT, 3) if len(ex) else None
                yr = ex.groupby(x.index.year).mean()
                row["years_positive"] = f"{int((yr > 0).sum())}/{len(yr)}"
        row["news_next20_pct"] = round(100 * x["news_next20"].mean(), 1) if len(x) else None
        row["news_base_pct"] = round(100 * base_news, 1)
        jv, dv = x["jump_dir_next20"].to_numpy(dtype=float), dd.to_numpy(dtype=float)
        jd = (jv * dv)[~np.isnan(jv)]                 # index is the date (repeats across stocks): align by position
        row["news_our_way_pct"] = round(100 * (jd > 0).mean(), 1) if len(jd) else None
        out.append(row)
    return out


def build() -> pd.DataFrame:
    fut = nse_fo.load_futures("STK")
    opt, dl, mw = nse_extra.load("stkopt"), nse_extra.load("deliv"), nse_extra.load("mwpl")
    frames = []
    for sym, g in fut.groupby("symbol"):
        d = stock_frame(sym, g, None if opt is None else opt[opt.symbol == sym],
                        None if dl is None else dl[dl.symbol == sym], None if mw is None else mw[mw.symbol == sym])
        if d is not None:
            frames.append(features(d))
    return add_cross_section(pd.concat(frames).sort_index())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--holdout", action="store_true", help="run the untouched 2024+ period (once)")
    a = ap.parse_args()
    f = build()
    f = f[f.index >= HOLD_START] if a.holdout else f[f.index <= DEV_END]
    rows = []
    tests = [("ACCUMULATION (all rules)", ())] + [(f"without {k}", tuple(v)) for k, v in GROUPS.items()] + \
            [("OI rules only (1-5, 9-10)", ("basis", "opt_skew", "iv", "deliv"))]
    for name, drop in tests:
        m = signal(f, drop)
        rows += evaluate(f, cooldown(f, m), name)
    t = pd.DataFrame(rows)
    OUT.mkdir(parents=True, exist_ok=True)
    t.to_csv(OUT / ("holdout.csv" if a.holdout else "dev.csv"), index=False)
    pd.set_option("display.width", 250, "display.max_columns", 30)
    print(f"Period: {'2024-01-01 on (HOLDOUT)' if a.holdout else 'to 2023-12-31 (development)'}; stock-days {len(f):,}")
    print(t.to_string(index=False))
    try:
        from core import trials
        trials.register([n for n, _ in tests], "accumulation", "research/accumulation.py")
    except Exception as e:
        print(f"(trial registry not updated: {e})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
