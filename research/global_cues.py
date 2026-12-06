"""Do overnight US moves and the Asian open predict the Indian session AFTER the open?

Everything used as a signal is known before 09:15 IST on day D:
  us     S&P 500 close-to-close return of the last US session before D (ends 01:30/02:30 IST)
  ndq    the same for the Nasdaq
  nk_gap Nikkei open vs its previous close (Tokyo opens 05:30 IST)
  hs_gap Hang Seng open vs its previous close (Hong Kong opens 07:00 IST)
Outcomes on day D for each Indian index:
  gap    open vs previous close (not tradable: priced in before any order)
  oc     close vs open (what an intraday position opened near the open earns)
  rng    (high - low) / open (intraday movement, matters for option sellers and stops)
Run: python -m research.global_cues
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from levels import macro

IDX = ["NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX"]
SPLIT = "2024-01-01"


def load_idx(name):
    df = pd.read_csv(f"data/ohlc/IDX_{name}.csv", parse_dates=["date"]).set_index("date").sort_index()
    return df[(df["open"] > 0) & (df["close"] > 0)]


def before(dates, s):
    """Value of series s on the last date strictly before each date (US: previous session)."""
    s = s.dropna().sort_index()
    pos = np.searchsorted(s.index.values, dates.values, side="left") - 1
    out = np.where(pos >= 0, s.values[np.clip(pos, 0, None)], np.nan)
    return out


def same_day(dates, s):
    return s.reindex(dates).values


def frame(name):
    d = load_idx(name)
    g = {n: macro.load_global(n) for n in ("SP500", "NASDAQ", "NIKKEI", "HANGSENG")}
    for k in g:
        g[k].index = pd.to_datetime(g[k].index)
    df = pd.DataFrame(index=d.index)
    df["gap"] = (d["open"] / d["close"].shift(1) - 1) * 100
    df["oc"] = (d["close"] / d["open"] - 1) * 100
    df["rng"] = (d["high"] - d["low"]) / d["open"] * 100
    df["prev_rng"] = df["rng"].shift(1)
    dates = df.index
    df["us"] = before(dates, g["SP500"]["close"].pct_change() * 100)
    df["ndq"] = before(dates, g["NASDAQ"]["close"].pct_change() * 100)
    for k, n in (("nk", "NIKKEI"), ("hs", "HANGSENG")):
        x = g[n]
        gap = (x["open"] / x["close"].shift(1) - 1) * 100
        gap[(x["open"] - x["close"].shift(1)).abs() < 1e-9] = np.nan      # stale opens copied from the close
        df[f"{k}_gap"] = same_day(dates, gap)
    df["asia"] = df[["nk_gap", "hs_gap"]].mean(axis=1, skipna=False)
    # what the open did NOT price in: the Indian gap minus what US + Asia "explain"
    return df.dropna(subset=["gap", "oc", "us"])


def nw_t(x, y, lags=5):
    """OLS slope and Newey-West t-stat."""
    m = np.isfinite(x) & np.isfinite(y)
    x, y = x[m], y[m]
    X = np.c_[np.ones(len(x)), x]
    b = np.linalg.lstsq(X, y, rcond=None)[0]
    e = y - X @ b
    S = (X * e[:, None]).T @ (X * e[:, None])
    for L in range(1, lags + 1):
        w = 1 - L / (lags + 1)
        G = (X[L:] * e[L:, None]).T @ (X[:-L] * e[:-L, None])
        S += w * (G + G.T)
    XtXi = np.linalg.inv(X.T @ X)
    V = XtXi @ S @ XtXi
    return b[1], b[1] / np.sqrt(V[1, 1]), np.corrcoef(x, y)[0, 1], len(x)


def resid_gap(df):
    m = df[["gap", "us", "asia"]].dropna()
    X = np.c_[np.ones(len(m)), m["us"], m["asia"]]
    b = np.linalg.lstsq(X, m["gap"].values, rcond=None)[0]
    r = pd.Series(np.nan, index=df.index)
    r[m.index] = m["gap"].values - X @ b
    return r


def rule_pnl(df, sig, thr, cost_pct=0.03):
    """Long at the open if signal > thr, short if < -thr, out at the close. Futures-like, minus costs."""
    s = np.where(sig > thr, 1, np.where(sig < -thr, -1, 0))
    t = s != 0
    pnl = s[t] * df["oc"].values[t] - cost_pct
    return int(t.sum()), (pnl.mean() if t.any() else np.nan), (np.mean(pnl > 0) if t.any() else np.nan)


def main():
    out = []
    for name in IDX:
        df = frame(name)
        df["gap_resid"] = resid_gap(df)
        print(f"\n=== {name}  {df.index[0].date()} to {df.index[-1].date()}  ({len(df)} days) ===")
        print(f"{'signal':10} {'outcome':6} {'period':8} {'slope':>7} {'t':>6} {'corr':>6} {'days':>5}")
        for sig, tgt in (("us", "gap"), ("asia", "gap"), ("us", "oc"), ("ndq", "oc"), ("nk_gap", "oc"),
                         ("hs_gap", "oc"), ("asia", "oc"), ("gap", "oc"), ("gap_resid", "oc")):
            for per, sub in (("2016-23", df[df.index < SPLIT]), ("2024-26", df[df.index >= SPLIT])):
                b, t, c, n = nw_t(sub[sig].values, sub[tgt].values)
                print(f"{sig:10} {tgt:6} {per:8} {b:7.3f} {t:6.2f} {c:6.3f} {n:5d}")
                out.append((name, sig, tgt, per, b, t, c, n))
        # movement: does a big overnight move mean a bigger intraday range?
        print("  intraday range (high-low, % of open) by size of the S&P move:")
        q = pd.cut(df["us"].abs(), [0, 0.5, 1, 1.5, 99], labels=["<0.5%", "0.5-1%", "1-1.5%", ">1.5%"])
        print("   ", df.groupby(q, observed=True)["rng"].agg(["mean", "count"]).round(2).to_dict("index"))
        qg = pd.cut(df["gap"].abs(), [0, 0.25, 0.5, 1, 99], labels=["<0.25%", "0.25-0.5%", "0.5-1%", ">1%"])
        print("  intraday range by size of the Indian gap:")
        print("   ", df.groupby(qg, observed=True)["rng"].agg(["mean", "count"]).round(2).to_dict("index"))
        # direction of the session after big cues
        for sig in ("us", "asia", "gap"):
            for thr in (0.5, 1.0):
                for per, sub in (("2016-23", df[df.index < SPLIT]), ("2024-26", df[df.index >= SPLIT])):
                    n, m, hit = rule_pnl(sub, sub[sig].values, thr)
                    print(f"  follow {sig:5} > {thr}%  {per}: {n:4d} trades, mean {m:+.3f}% per day after costs, "
                          f"right {hit:.0%}")
    pd.DataFrame(out, columns=["index", "signal", "outcome", "period", "slope", "t", "corr", "days"]).to_csv(
        "data/backtest/global_cues.csv", index=False)


if __name__ == "__main__":
    main()
