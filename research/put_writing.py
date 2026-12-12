"""
Does heavy put writing just below the price mark a floor? Research only; nothing is traded from it.

Rules, fixed before the run. Variants are shown separately and marked exploratory.
- Event: on a stock's day, one strike in its nearest expiry (at least 3 days out) gained at least 20% in OI
  from the previous stored day, had at least 1,000 contracts before, traded that day, and its premium fell.
  PUT arm: the strike is 0-3% below the cash close and the option is put-written. The strike with the
  largest OI gain is the event.
  CALL arm (placebo): the same for CALLS 0-3% above the close. A cap should not behave like a floor.
- Breach (put): the lowest close in the next 10 sessions is below the strike.
  Touch (call): the highest close in the next 10 sessions reaches the strike.
- Expected rate: the rate for ALL stocks on the SAME day at the SAME distance (0.5% bins). This removes
  market-wide days, which otherwise would look like floors.
- Returns: 10-session return minus the same-day average of all stocks ("excess"), to remove market moves.
- Events on the same stock within 14 days are merged into the first.
- Significance: t-statistic across days (each day's events averaged), so events on one day count once.
- Split: development up to 31 Dec 2025; holdout from 1 Jan 2026. The holdout was already printed once in the
  first run (before this fix), so it is no longer a clean out-of-sample test.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from levels import data as ld  # noqa: E402
from levels import nse_fo  # noqa: E402

HOLDOUT = pd.Timestamp("2026-01-01")
BAND, MIN_OI, MIN_BUILD, DEDUP_DAYS, BIN = 0.03, 1000, 0.20, 14, 0.005


def load_prices(symbols) -> pd.DataFrame:
    out = []
    for s in symbols:
        px = ld.stock_daily(s)
        if px is None or px.empty:
            continue
        c = px["close"].astype(float).sort_index()
        c = c[~c.index.duplicated(keep="last")]
        v = c.to_numpy()
        f = pd.DataFrame({"symbol": s, "date": c.index, "close": v})
        f["fwd10"] = c.shift(-10).to_numpy() / v - 1
        f["fmin10"] = c[::-1].rolling(10, min_periods=10).min()[::-1].shift(-1).to_numpy() / v
        f["fmax10"] = c[::-1].rolling(10, min_periods=10).max()[::-1].shift(-1).to_numpy() / v
        f["ret5"] = c.to_numpy() / c.shift(5).to_numpy() - 1
        out.append(f)
    return pd.concat(out, ignore_index=True)


def events(opt: pd.DataFrame, px: pd.DataFrame, side: str, band=BAND, min_build=MIN_BUILD) -> pd.DataFrame:
    """One row per stock-day: the qualifying strike with the largest OI gain."""
    typ = "PE" if side == "put" else "CE"
    o = opt.sort_values(["symbol", "expiry", "strike", "type", "date"]).copy()
    g = o.groupby(["symbol", "expiry", "strike", "type"])
    o["oi_prev"] = g["oi"].shift(1)
    o["close_prev"] = g["close"].shift(1)
    o["date_prev"] = g["date"].shift(1)
    o = o[(o["date"] - o["date_prev"]).dt.days.between(1, 5)]
    o = o.merge(px[["symbol", "date", "close"]].rename(columns={"close": "spot"}), on=["symbol", "date"])
    o["dte"] = (o["expiry"] - o["date"]).dt.days
    o = o[(o["dte"] >= 3) & (o["type"] == typ) & (o["oi_prev"] >= MIN_OI) & (o["volume"] > 0) & (o["close_prev"] > 0)]
    near = o.groupby(["symbol", "date"])["expiry"].transform("min")
    o = o[o["expiry"] == near]
    if side == "put":
        o = o[(o["strike"] < o["spot"]) & (o["strike"] >= o["spot"] * (1 - band))]
        dist = 1 - o["strike"] / o["spot"]
    else:
        o = o[(o["strike"] > o["spot"]) & (o["strike"] <= o["spot"] * (1 + band))]
        dist = o["strike"] / o["spot"] - 1
    o = o.assign(dist=dist, build=o["chg_oi"] / o["oi_prev"], prem=o["close"] / o["close_prev"] - 1)
    o = o[(o["build"] >= min_build) & (o["prem"] < 0) & (o["chg_oi"] > 0)]
    if o.empty:
        return o
    best = o.sort_values("chg_oi", ascending=False).drop_duplicates(["symbol", "date"])
    return best[["symbol", "date", "strike", "spot", "dist", "build", "prem", "chg_oi"]].reset_index(drop=True)


def dedupe(ev: pd.DataFrame) -> pd.DataFrame:
    ev = ev.sort_values(["symbol", "date"]).reset_index(drop=True)
    keep, last = [], {}
    for sym, d in zip(ev["symbol"], ev["date"]):
        ok = sym not in last or (d - last[sym]).days > DEDUP_DAYS
        keep.append(ok)
        if ok:
            last[sym] = d
    return ev[np.array(keep, dtype=bool)].reset_index(drop=True)


def centre(bin_idx):
    return (np.asarray(bin_idx) + 0.5) * BIN


def tstat_by_day(values: pd.Series, days: pd.Series) -> float:
    """Average within each day, then t-stat across days, so one day's events count once."""
    per_day = pd.Series(values.to_numpy()).groupby(days.to_numpy()).mean()
    if len(per_day) < 3 or per_day.std(ddof=1) == 0:
        return float("nan")
    return float(per_day.mean() / (per_day.std(ddof=1) / np.sqrt(len(per_day))))


def evaluate(ev: pd.DataFrame, universe: pd.DataFrame, side: str) -> dict:
    """Breach (put) or touch (call) against the same-day, same-distance expectation, plus excess returns."""
    if ev.empty:
        return {"n": 0}
    ev = dedupe(ev)
    u = universe.dropna(subset=["fmin10", "fmax10", "fwd10"]).copy()
    u["dbin"] = np.nan
    # indicator table for every distance bin, by day
    bins = np.arange(0, int(round(BAND / BIN)) + 1)
    ind = {}
    for b in bins:
        c = centre(b)
        ind[b] = (u["fmin10"] < 1 - c) if side == "put" else (u["fmax10"] > 1 + c)
    day_rate = pd.DataFrame({b: pd.Series(ind[b].astype(float).to_numpy()).groupby(u["date"].to_numpy()).mean()
                             for b in bins})
    day_mean_ret = u.groupby("date")["fwd10"].mean()
    ev["dbin"] = np.floor(ev["dist"] / BIN).astype(int).clip(upper=bins.max())
    ev["expected"] = [day_rate.at[d, b] if d in day_rate.index else np.nan for d, b in zip(ev["date"], ev["dbin"])]
    fwd = universe.set_index(["symbol", "date"])
    ev = ev.join(fwd[["fmin10", "fmax10", "fwd10", "ret5"]], on=["symbol", "date"])
    ev = ev.dropna(subset=["expected", "fwd10"])
    if side == "put":
        hit = (ev["fmin10"] < 1 - ev["dist"]).astype(float)
    else:
        hit = (ev["fmax10"] > 1 + ev["dist"]).astype(float)
    ev["hit"] = hit
    ev["excess"] = ev["fwd10"] - ev["date"].map(day_mean_ret)
    ev["resid"] = ev["hit"] - ev["expected"]
    n = len(ev)
    z = tstat_by_day(ev["resid"], ev["date"])
    t = tstat_by_day(ev["excess"], ev["date"])
    return {"n": n, "days": int(ev["date"].nunique()),
            "hit%": round(100 * ev["hit"].mean(), 1), "expected%": round(100 * ev["expected"].mean(), 1),
            "diff_pp": round(100 * ev["resid"].mean(), 1), "t_hit": round(z, 2),
            "excess10%": round(100 * ev["excess"].mean(), 2), "t_excess": round(t, 2),
            "ret5_at_event%": round(100 * ev["ret5"].mean(), 2)}


def split(df: pd.DataFrame, name: str) -> pd.DataFrame:
    if name == "development":
        return df[df["date"] < HOLDOUT]
    return df[df["date"] >= HOLDOUT]


def main() -> int:
    pd.set_option("display.width", 220)
    pd.set_option("display.max_columns", 30)
    opt = nse_fo.load_options(prefix="stkopt_")
    opt["date"] = pd.to_datetime(opt["date"])
    px = load_prices(sorted(opt["symbol"].unique()))
    px = px[(px["date"] >= opt["date"].min()) & (px["date"] <= opt["date"].max())]
    print(f"Stock-days with prices: {len(px):,}; option rows: {len(opt):,}")

    def table(band, min_build, arms):
        rows = []
        for side in arms:
            ev = events(opt, px, side, band=band, min_build=min_build)
            for name in ("development", "holdout"):
                r = evaluate(split(ev, name), split(px, name), side)
                rows.append({"arm": f"{side} {name}", **r})
        return pd.DataFrame(rows)

    print("\nPRIMARY RULE (band 3%, build 20%):")
    print(table(BAND, MIN_BUILD, ("put", "call")).to_string(index=False))
    print("\nEXPLORATORY (not the test): put arm, development only, other settings:")
    rows = []
    for band in (0.02, 0.04):
        for mb in (0.10, 0.30):
            r = table(band, mb, ("put",)).iloc[0].to_dict()
            rows.append({"band%": int(band * 100), "build%": int(mb * 100), **r})
    print(pd.DataFrame(rows).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
