"""
Statistics for the level backtest.

- Each outcome is in ATR units, so quiet and volatile stocks are comparable.
- "Directional" values flip the sign for labels whose expected direction is down, so a positive
  number always means "moved the way the label's hypothesis says". Labels without a direction
  (high relative volume) use the size of the move.
- Confidence intervals come from a date-block bootstrap: events close in time move together
  (a market-wide fall puts many stocks on support at once), so they are resampled in 28-day blocks.
- Benjamini-Hochberg q-values correct for testing many label x timeframe x horizon combinations.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

HORIZONS = (5, 20, 60)
BLOCK_DAYS = 28
ZONE_LABELS = ("near_support", "near_resistance", "break_up", "break_down", "retest_up", "retest_down")


def dirval(df: pd.DataFrame, col: str) -> np.ndarray:
    v = df[col].to_numpy(float)
    d = df["direction"].to_numpy(float)
    return np.where(d != 0, v * d, np.abs(v))


def block_ids(dates) -> np.ndarray:
    days = pd.to_datetime(pd.Series(dates)).to_numpy("datetime64[D]").astype(np.int64)
    return days // BLOCK_DAYS


def bootstrap_diff(ev, ev_blk, bs, bs_blk, B: int = 1000, rng=None):
    """Mean(event) - mean(baseline), with a block-bootstrap 95% CI and two-sided p-value."""
    rng = rng or np.random.default_rng(7)
    ev, ev_blk = np.asarray(ev, float), np.asarray(ev_blk)
    bs, bs_blk = np.asarray(bs, float), np.asarray(bs_blk)
    ke, kb = np.isfinite(ev), np.isfinite(bs)
    ev, ev_blk, bs, bs_blk = ev[ke], ev_blk[ke], bs[kb], bs_blk[kb]
    if len(ev) < 5 or len(bs) < 5:
        return math.nan, math.nan, math.nan, math.nan
    blocks = np.union1d(ev_blk, bs_blk)
    nb = len(blocks)
    ie, ib = np.searchsorted(blocks, ev_blk), np.searchsorted(blocks, bs_blk)
    se, ne = np.bincount(ie, ev, nb), np.bincount(ie, minlength=nb).astype(float)
    sb, nbs = np.bincount(ib, bs, nb), np.bincount(ib, minlength=nb).astype(float)
    w = rng.multinomial(nb, np.full(nb, 1.0 / nb), size=B).astype(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        d = (w @ se) / (w @ ne) - (w @ sb) / (w @ nbs)
    d = d[np.isfinite(d)]
    point = float(ev.mean() - bs.mean())
    if len(d) < 50:
        return point, math.nan, math.nan, math.nan
    lo, hi = np.percentile(d, [2.5, 97.5])
    m = len(d)
    p = 2 * min(((d <= 0).sum() + 1) / (m + 1), ((d >= 0).sum() + 1) / (m + 1))
    return point, float(lo), float(hi), float(min(1.0, p))


def bh(pvals) -> np.ndarray:
    """Benjamini-Hochberg q-values; NaN stays NaN."""
    p = np.asarray(pvals, float)
    q = np.full(len(p), np.nan)
    ok = np.where(np.isfinite(p))[0]
    if len(ok) == 0:
        return q
    ps = p[ok]
    order = np.argsort(ps)
    ranked = ps[order] * len(ps) / np.arange(1, len(ps) + 1)
    ranked = np.minimum.accumulate(ranked[::-1])[::-1]
    q[ok[order]] = np.minimum(ranked, 1.0)
    return q


def _mean(x) -> float:
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    return float(x.mean()) if len(x) else math.nan


def summarize(ev: pd.DataFrame, bs: pd.DataFrame, B: int = 1000, seed: int = 7,
              cost_pct: float = 0.2) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rows = []
    if ev.empty:
        return pd.DataFrame()
    ev = ev.assign(_blk=block_ids(ev["date"]))
    blk_of = dict(zip(ev["event_id"], ev["_blk"]))
    bs = bs.assign(_blk=bs["event_id"].map(blk_of)) if len(bs) else bs
    for (label, tf), g in ev.groupby(["label", "tf"], sort=True):
        b = bs[bs["event_id"].isin(g["event_id"])] if len(bs) else bs
        for h in HORIZONS:
            col = f"norm{h}"
            e_vals = dirval(g, col)
            b_vals = dirval(b, col) if len(b) else np.array([])
            diff, lo, hi, p = bootstrap_diff(e_vals, g["_blk"], b_vals,
                                             b["_blk"] if len(b) else np.array([]), B, rng)
            ex = _mean(dirval(g, f"exret{h}")) * 100
            raw_e = _mean(g[f"exret{h}"]) * 100
            raw_b = _mean(b[f"exret{h}"]) * 100 if len(b) else math.nan
            rows.append({
                "label": label, "tf": tf, "horizon": h, "n_events": int(np.isfinite(e_vals).sum()),
                "n_instruments": g["symbol"].nunique(), "n_baseline": int(np.isfinite(b_vals).sum()),
                "mean_event": _mean(e_vals),
                "median_event": float(np.nanmedian(e_vals)) if np.isfinite(e_vals).any() else math.nan,
                "mean_baseline": _mean(b_vals), "diff": diff, "ci_lo": lo, "ci_hi": hi, "p": p,
                "hit_event": _mean(g["hit"]), "hit_baseline": _mean(b["hit"]) if len(b) else math.nan,
                "hold_event": _mean(g["hold"]), "hold_baseline": _mean(b["hold"]) if len(b) else math.nan,
                "exret_pct_event": ex, "exret_raw_event": raw_e, "exret_raw_baseline": raw_b,
                "exceeds_cost": bool(np.isfinite(ex) and ex > cost_pct)})
    out = pd.DataFrame(rows)
    out["q"] = bh(out["p"])
    return out


def _group_means(ev, bs, keys):
    rows = []
    if ev.empty:
        return pd.DataFrame()
    for key, g in ev.groupby(keys, sort=True):
        b = bs[bs["event_id"].isin(g["event_id"])] if len(bs) else bs
        rec = dict(zip(keys, key if isinstance(key, tuple) else (key,)))
        rec.update({"n_events": len(g), "mean_event_h20": _mean(dirval(g, "norm20")),
                    "mean_baseline_h20": _mean(dirval(b, "norm20")) if len(b) else math.nan,
                    "hit_event": _mean(g["hit"]), "hit_baseline": _mean(b["hit"]) if len(b) else math.nan})
        rows.append(rec)
    return pd.DataFrame(rows)


def by_year(ev, bs):
    return _group_means(ev.assign(year=pd.to_datetime(ev["date"]).dt.year), bs, ["label", "tf", "year"])


def by_regime(ev, bs):
    parts = []
    for col in ("nifty_above_200dma", "vix_high"):
        if col in ev.columns:
            t = _group_means(ev.assign(regime=col, value=ev[col].astype(str)), bs, ["label", "tf", "regime", "value"])
            parts.append(t)
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


def walk_forward(sets: dict, min_train_years: int = 3, embargo_days: int = 90) -> pd.DataFrame:
    """
    Yearly walk-forward. For each test year, the training window is every earlier year, ending
    `embargo_days` before the test year so 60-day outcomes cannot overlap it. With several rule
    sets, the one with the best pooled training score on zone labels is chosen, then judged only
    on the test year.
    """
    names = list(sets)
    first_ev = sets[names[0]][0]
    if first_ev.empty:
        return pd.DataFrame()
    years = sorted(pd.to_datetime(first_ev["date"]).dt.year.unique())
    rows = []
    for Y in years[min_train_years:]:
        test_start = pd.Timestamp(year=int(Y), month=1, day=1)
        train_end = test_start - pd.Timedelta(days=embargo_days)
        scores = {}
        for name in names:
            ev = sets[name][0]
            tr = ev[(pd.to_datetime(ev["date"]) < train_end) & ev["label"].isin(ZONE_LABELS)]
            scores[name] = _mean(dirval(tr, "norm20")) if len(tr) else -math.inf
        chosen = max(names, key=lambda n: (scores[n] if np.isfinite(scores[n]) else -math.inf))
        ev, bs = sets[chosen]
        dts = pd.to_datetime(ev["date"])
        tr_all = ev[dts < train_end]
        te_all = ev[(dts >= test_start) & (dts < test_start + pd.DateOffset(years=1))]
        for (label, tf), te in te_all.groupby(["label", "tf"], sort=True):
            tr = tr_all[(tr_all["label"] == label) & (tr_all["tf"] == tf)]
            b = bs[bs["event_id"].isin(te["event_id"])] if len(bs) else bs
            tm, bm = _mean(dirval(te, "norm20")), (_mean(dirval(b, "norm20")) if len(b) else math.nan)
            rows.append({"test_year": int(Y), "rule_set": chosen, "label": label, "tf": tf,
                         "n_train": len(tr), "train_mean_h20": _mean(dirval(tr, "norm20")) if len(tr) else math.nan,
                         "n_test": len(te), "test_mean_h20": tm, "test_baseline_h20": bm,
                         "test_diff_h20": tm - bm if np.isfinite(tm) and np.isfinite(bm) else math.nan})
    return pd.DataFrame(rows)
