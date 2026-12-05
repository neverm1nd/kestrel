"""
Futures OI buildup backtest. It tests the usual reading of open interest (OI):

    long buildup     price up,   OI up    expected to go up
    short buildup    price down, OI up    expected to go down
    short covering   price up,   OI down  expected to go up
    long unwinding   price down, OI down  expected to go down

Each comes in two versions: `_bigvol` when futures turnover is exceptional (at least 2x its 20-day
median, the "big player" idea) and `_ordvol` otherwise. If exceptional volume matters, the _bigvol
version should beat both its baseline and the _ordvol version.

Thresholds are fixed here, before looking at results:
- OI change of at least 5% in a day, summed across all expiries
- price move of at least 0.5 daily ATR (stock or spot index close, split-adjusted)
- days within 3 calendar days of the near-month expiry, and the first day after a roll, are skipped,
  because OI moves between contracts there
- OI changes above 80% in a day are treated as data problems (splits, lot changes) and skipped

The signal uses the day's closing data; outcomes start at the next day's open, exactly as in the
level backtest, and use the same matched baselines and statistics.
"""
from __future__ import annotations

import math
import zlib
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from levels.backtest import COOLDOWN, Bench, baselines, compute_outcomes
from levels.core import Instrument, Params

OI_MOVE = 0.05
PRICE_ATR = 0.5
TURN_HIGH = 2.0
TURN_LOOKBACK = 20
OI_ANOMALY = 0.8
EXPIRY_DAYS = 3
BASE_DIRECTION = {"long_buildup": 1, "short_buildup": -1, "short_covering": 1, "long_unwinding": -1}
DIRECTION = {f"{b}_{v}": d for b, d in BASE_DIRECTION.items() for v in ("bigvol", "ordvol")}


def prepare_fo(fo: pd.DataFrame) -> pd.DataFrame:
    """Per-day OI change %, turnover ratio and expiry exclusion for one symbol. Point-in-time."""
    f = fo.sort_values("date").drop_duplicates("date", keep="last").set_index("date")
    oi, chg = f["oi"].to_numpy(float), f["chg_oi"].to_numpy(float)
    prev = oi - chg
    with np.errstate(divide="ignore", invalid="ignore"):
        oi_pct = np.where(prev > 0, chg / prev, np.nan)
    turn = f["turnover"].to_numpy(float)
    ratio = np.full(len(turn), np.nan)
    for i in range(TURN_LOOKBACK, len(turn)):
        med = np.median(turn[i - TURN_LOOKBACK:i])
        if med > 0:
            ratio[i] = turn[i] / med
    near = pd.to_datetime(f["near_expiry"])
    days_to = (near - f.index.to_series()).dt.days.to_numpy()
    prev_near = near.shift(1).to_numpy()
    after_roll = np.array([pn is not None and not pd.isna(pn) and pn < d
                           for pn, d in zip(prev_near, f.index.to_numpy())])
    excluded = np.isnan(days_to.astype(float)) | (days_to <= EXPIRY_DAYS) | after_roll
    return pd.DataFrame({"oi_pct": oi_pct, "turn_ratio": ratio, "excluded": excluded}, index=f.index)


def classify(move_atr: float, oi_pct: float, turn_ratio: float) -> str | None:
    if not (np.isfinite(move_atr) and np.isfinite(oi_pct) and np.isfinite(turn_ratio)):
        return None
    if abs(oi_pct) > OI_ANOMALY:
        return None
    if move_atr >= PRICE_ATR and oi_pct >= OI_MOVE:
        base = "long_buildup"
    elif move_atr <= -PRICE_ATR and oi_pct >= OI_MOVE:
        base = "short_buildup"
    elif move_atr >= PRICE_ATR and oi_pct <= -OI_MOVE:
        base = "short_covering"
    elif move_atr <= -PRICE_ATR and oi_pct <= -OI_MOVE:
        base = "long_unwinding"
    else:
        return None
    return f"{base}_{'bigvol' if turn_ratio >= TURN_HIGH else 'ordvol'}"


def generate_oi_events(inst: Instrument, fo: pd.DataFrame, start=None, end=None) -> list:
    s64 = None if start is None else np.datetime64(pd.Timestamp(start), "ns")
    e64 = None if end is None else np.datetime64(pd.Timestamp(end), "ns")
    fdates = fo.index.to_numpy("datetime64[ns]")
    pos = np.searchsorted(inst.dates, fdates)
    oi_pct, ratio, excl = fo["oi_pct"].to_numpy(), fo["turn_ratio"].to_numpy(), fo["excluded"].to_numpy()
    last_fire, events = {}, []
    for k in range(len(fdates)):
        i = int(pos[k])
        if i < 1 or i >= len(inst.dates) or inst.dates[i] != fdates[k] or excl[k]:
            continue
        c, c0, atr_d = inst.c[i], inst.c[i - 1], inst.datr[i]
        if not (np.isfinite(atr_d) and c > 0 and c0 > 0):
            continue
        move = (c / c0 - 1) / (atr_d / c)
        label = classify(move, oi_pct[k], ratio[k])
        if label is None:
            continue
        if label in last_fire and i - last_fire[label] < COOLDOWN:
            continue
        last_fire[label] = i
        if (s64 is not None and fdates[k] < s64) or (e64 is not None and fdates[k] > e64):
            continue
        events.append({"event_id": f"{inst.symbol}|{label}|-|{i}", "symbol": inst.symbol, "kind": inst.kind,
                       "date": pd.Timestamp(fdates[k]), "i": i, "label": label, "tf": "-",
                       "direction": DIRECTION[label], "lower": math.nan, "upper": math.nan, "n_pivots": 0,
                       "close": float(c), "atr_d": float(atr_d), "move_atr": float(move),
                       "oi_pct": float(oi_pct[k]), "turn_ratio": float(ratio[k])})
    return events


def run_oi_symbol(symbol, kind, daily, fo_raw, params, start, end, nifty, vix, per_event=3):
    inst = Instrument(symbol, daily, params, kind)
    bench = Bench(nifty, vix)
    evs = generate_oi_events(inst, prepare_fo(fo_raw), start, end)
    rows = []
    for e in evs:
        o = compute_outcomes(inst, e["i"], e["direction"], e["lower"], e["upper"], e["label"], bench)
        if o is None:
            continue
        d64 = np.datetime64(e["date"], "ns")
        rows.append({**e, **o, "nifty_above_200dma": bench.trend(d64), "vix_high": bench.vix_high(d64)})
    base = baselines(inst, rows, bench, per_event=per_event, seed=zlib.crc32(symbol.encode()))
    return rows, base


def _worker(args):
    try:
        return args[0], run_oi_symbol(*args), ""
    except Exception as e:
        return args[0], ([], []), f"{type(e).__name__}: {e}"


def run_oi_backtest(items: list, params: Params, start, end, nifty, vix, per_event: int = 3,
                    jobs: int = 1, log=print):
    """items: (symbol, kind, daily, futures rows). Returns (events, baselines, errors)."""
    args = [(s, k, d, f, params, start, end, nifty, vix, per_event) for s, k, d, f in items]
    ev, bs, errors = [], [], {}
    def collect(results):
        for n, (sym, (r, b), err) in enumerate(results, 1):
            ev.extend(r)
            bs.extend(b)
            if err:
                errors[sym] = err
            if n % 25 == 0:
                log(f"  processed {n}/{len(args)}")
    if jobs > 1:
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            collect(pool.map(_worker, args, chunksize=4))
    else:
        collect(map(_worker, args))
    return pd.DataFrame(ev), pd.DataFrame(bs), errors


def volume_effect(ev: pd.DataFrame, B: int = 1000, seed: int = 11) -> pd.DataFrame:
    """For each pattern: does the big-volume version beat the ordinary-volume version?"""
    from levels import stats
    rng, rows = np.random.default_rng(seed), []
    if ev.empty:
        return pd.DataFrame()
    blk = stats.block_ids(ev["date"])
    ev = ev.assign(_blk=blk)
    for base in BASE_DIRECTION:
        big, ordv = ev[ev["label"] == f"{base}_bigvol"], ev[ev["label"] == f"{base}_ordvol"]
        for h in stats.HORIZONS:
            col = f"norm{h}"
            d, lo, hi, p = stats.bootstrap_diff(stats.dirval(big, col) if len(big) else [], big["_blk"],
                                                stats.dirval(ordv, col) if len(ordv) else [], ordv["_blk"], B, rng)
            rows.append({"pattern": base, "horizon": h, "n_bigvol": len(big), "n_ordvol": len(ordv),
                         "mean_bigvol": stats._mean(stats.dirval(big, col)) if len(big) else math.nan,
                         "mean_ordvol": stats._mean(stats.dirval(ordv, col)) if len(ordv) else math.nan,
                         "diff": d, "ci_lo": lo, "ci_hi": hi, "p": p})
    out = pd.DataFrame(rows)
    out["q"] = stats.bh(out["p"])
    return out
