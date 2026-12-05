"""
Backtest for the level scanner's labels. It asks one question: after a label appeared, did price
behave differently from comparable days without it? It does not simulate trading.

Events
- A label fires on day t using data up to t's close. Outcomes start from day t+1's open.
- One event per label and timeframe per instrument within a 10-day cooldown, so one episode is
  not counted many times.

Outcomes (all in ATRs of day t; stocks measured against NIFTY over the same days)
- forward return at 5, 20 and 60 days
- first passage: +1 ATR before -1 ATR within 20 days (both on one day counts as neither)
- zone hold: price does not close back through the zone within 10 days
- largest favourable and adverse move within 20 days

Baselines
- For each event, up to 3 random days of the same stock and year with the same volatility tercile
  and the same NIFTY trend (above or below its 200-day average). Only the label's own event days
  are excluded: excluding a window around frequent events would leave mostly the periods without
  them (for breaks up, falling markets) and bias the baseline.
- Each baseline day gets a placebo zone at the same distance and width relative to price as the
  real zone. If real zones do no better than placebo ones, the zones add nothing.
- Simple alternatives are tested as labels too: near the 52-week high and low.
"""
from __future__ import annotations

import math
import zlib
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from levels.core import (TIMEFRAMES, Instrument, Params, Zone, in_expiry_window, nearest_zones,
                         relvol_at, tf_breaks)
from levels.stats import HORIZONS

DIRECTION = {"near_support": 1, "near_resistance": -1, "break_up": 1, "break_down": -1,
             "retest_up": 1, "retest_down": -1, "near_52w_low": 1, "near_52w_high": -1,
             "high_relvol": 0}
SUPPORT_LIKE = {"near_support", "break_up", "retest_up", "near_52w_low"}
RESIST_LIKE = {"near_resistance", "break_down", "retest_down", "near_52w_high"}
COOLDOWN = 10
FP_DAYS = 20
HOLD_DAYS = 10


def generate_events(inst: Instrument, start=None, end=None) -> list:
    """Label events using only data up to each day. The same function serves the replay test."""
    p, n = inst.p, len(inst.c)
    s64 = None if start is None else np.datetime64(pd.Timestamp(start), "ns")
    e64 = None if end is None else np.datetime64(pd.Timestamp(end), "ns")
    prev, last_fire, events = {}, {}, []
    for i in range(n):
        d64, c, atr_d = inst.dates[i], inst.c[i], inst.datr[i]
        found = []
        if np.isfinite(atr_d):
            near = p.near_atr * atr_d
            for tf in TIMEFRAMES:
                st = inst.states[tf]
                k = st.k_at(d64)
                zones, _ = inst.zones(tf, k)
                sup, res, _ = nearest_zones(zones, c)
                ns = sup is not None and c - sup.upper <= near
                nr = res is not None and res.lower - c <= near
                if ns and not prev.get((tf, "s")):
                    found.append(("near_support", tf, sup))
                if nr and not prev.get((tf, "r")):
                    found.append(("near_resistance", tf, res))
                prev[(tf, "s")], prev[(tf, "r")] = ns, nr
                if k >= 1 and st.avail[k] == d64:
                    for lab, j, z in tf_breaks(inst, tf, k - p.retest_bars[tf], k):
                        if j == k:
                            found.append((lab, tf, z))
            if i >= p.hi_lo_days - 1:
                lo52 = float(inst.l[i - p.hi_lo_days + 1:i + 1].min())
                hi52 = float(inst.h[i - p.hi_lo_days + 1:i + 1].max())
                nl, nh = c - lo52 <= near, hi52 - c <= near
                if nl and not prev.get("52l"):
                    found.append(("near_52w_low", "-", Zone(lo52, lo52, 0, None, None)))
                if nh and not prev.get("52h"):
                    found.append(("near_52w_high", "-", Zone(hi52, hi52, 0, None, None)))
                prev["52l"], prev["52h"] = nl, nh
        else:
            prev = {k: False for k in prev}
        rv = relvol_at(inst.v, i, p.relvol_lookback)
        if inst.kind == "index" and in_expiry_window(d64):
            rv = math.nan
        rvh = bool(np.isfinite(rv) and rv >= p.relvol_high)
        if rvh and not prev.get("rv"):
            found.append(("high_relvol", "-", None))
        prev["rv"] = rvh

        record = (s64 is None or d64 >= s64) and (e64 is None or d64 <= e64)
        for lab, tf, z in found:
            key = (lab, tf)
            if key in last_fire and i - last_fire[key] < COOLDOWN:
                continue
            last_fire[key] = i
            if record:
                events.append({
                    "event_id": f"{inst.symbol}|{lab}|{tf}|{i}", "symbol": inst.symbol, "kind": inst.kind,
                    "date": pd.Timestamp(d64), "i": i, "label": lab, "tf": tf, "direction": DIRECTION[lab],
                    "lower": z.lower if z is not None else math.nan,
                    "upper": z.upper if z is not None else math.nan,
                    "n_pivots": z.n_pivots if z is not None else 0, "close": float(c), "atr_d": float(atr_d)})
    return events


class Bench:
    """NIFTY spot for excess returns and the trend regime; INDIA VIX for the volatility regime."""

    def __init__(self, nifty: pd.DataFrame | None, vix: pd.DataFrame | None = None):
        self.ok = nifty is not None and len(nifty) > 0
        if self.ok:
            self.dates = nifty.index.to_numpy("datetime64[ns]")
            self.open = nifty["open"].to_numpy(float)
            self.close = nifty["close"].to_numpy(float)
            sma = nifty["close"].rolling(200, min_periods=200).mean().to_numpy()
            self.above200 = np.where(np.isfinite(sma), self.close >= sma, np.nan)
        self.vix_ok = vix is not None and len(vix) > 0
        if self.vix_ok:
            self.vdates = vix.index.to_numpy("datetime64[ns]")
            med = vix["close"].rolling(252, min_periods=120).median().to_numpy()
            vc = vix["close"].to_numpy(float)
            self.vixhigh = np.where(np.isfinite(med), vc > med, np.nan)

    def ret(self, d_from, d_to) -> float:
        if not self.ok:
            return math.nan
        a = np.searchsorted(self.dates, d_from)
        b = np.searchsorted(self.dates, d_to)
        if a >= len(self.dates) or b >= len(self.dates) or self.dates[a] != d_from or self.dates[b] != d_to:
            return math.nan
        return float(self.close[b] / self.open[a] - 1)

    @staticmethod
    def _asof(dates, values, d64):
        k = int(np.searchsorted(dates, d64, side="right")) - 1
        return values[k] if k >= 0 else np.nan

    def trend(self, d64):
        return self._asof(self.dates, self.above200, d64) if self.ok else np.nan

    def vix_high(self, d64):
        return self._asof(self.vdates, self.vixhigh, d64) if self.vix_ok else np.nan


def compute_outcomes(inst: Instrument, i: int, direction: int, lower: float, upper: float,
                     label: str, bench: Bench | None) -> dict | None:
    n = len(inst.c)
    if i + 1 >= n:
        return None
    entry, atrp = inst.o[i + 1], inst.datr[i] / inst.c[i]
    if not (np.isfinite(atrp) and atrp > 0 and entry > 0):
        return None
    out = {}
    for h in HORIZONS:
        j = i + h
        if j < n:
            ret = inst.c[j] / entry - 1
            bret = bench.ret(inst.dates[i + 1], inst.dates[j]) if (bench and inst.kind == "stock") else 0.0
            ex = ret - bret if np.isfinite(bret) else math.nan
            out[f"ret{h}"], out[f"exret{h}"], out[f"norm{h}"] = ret, ex, ex / atrp
        else:
            out[f"ret{h}"] = out[f"exret{h}"] = out[f"norm{h}"] = math.nan
    up, dn, fp = entry * (1 + atrp), entry * (1 - atrp), math.nan
    for j in range(i + 1, min(n, i + FP_DAYS + 1)):
        hu, hd = inst.h[j] >= up, inst.l[j] <= dn
        if hu or hd:
            fp = 0 if (hu and hd) else (1 if hu else -1)
            break
    else:
        if i + FP_DAYS < n:
            fp = 0
    out["first_passage"] = fp
    out["hit"] = float(fp == direction) if (direction != 0 and np.isfinite(fp)) else math.nan
    if i + FP_DAYS < n:
        seg_h, seg_l = inst.h[i + 1:i + FP_DAYS + 1], inst.l[i + 1:i + FP_DAYS + 1]
        out["mfe20"] = (seg_h.max() / entry - 1) / atrp
        out["mae20"] = (seg_l.min() / entry - 1) / atrp
    else:
        out["mfe20"] = out["mae20"] = math.nan
    hold = math.nan
    if label in SUPPORT_LIKE or label in RESIST_LIKE:
        closes = inst.c[i + 1:min(n, i + HOLD_DAYS + 1)]
        failed = bool((closes < lower).any()) if label in SUPPORT_LIKE else bool((closes > upper).any())
        if failed:
            hold = 0.0
        elif i + HOLD_DAYS < n:
            hold = 1.0
    out["hold"] = hold
    return out


def baselines(inst: Instrument, events: list, bench: Bench | None, per_event: int = 3,
              gap: int = 0, seed: int = 0) -> list:
    if not events:
        return []
    n = len(inst.c)
    rng = np.random.default_rng(seed)
    atrp = inst.datr / inst.c
    years = pd.DatetimeIndex(inst.dates).year.to_numpy()
    terc = np.full(n, -1)
    for y in np.unique(years):
        m = (years == y) & np.isfinite(atrp)
        if m.sum() >= 3:
            ranks = pd.Series(atrp[m]).rank(pct=True).to_numpy()
            terc[m] = np.minimum((ranks * 3).astype(int), 2)
    trend = np.array([bench.trend(d) if bench else np.nan for d in inst.dates], dtype=float)
    trend_key = np.where(np.isfinite(trend), trend, -1)
    excluded = {}
    for e in events:
        excluded.setdefault(e["label"], np.zeros(n, bool))[max(0, e["i"] - gap):e["i"] + gap + 1] = True
    valid = np.isfinite(atrp) & (np.arange(n) + 1 < n)
    out = []
    for e in events:
        i = e["i"]
        cand = np.where(valid & ~excluded[e["label"]] & (years == years[i]) & (terc == terc[i])
                        & (trend_key == trend_key[i]))[0]
        if len(cand) == 0:
            continue
        for j in rng.choice(cand, size=min(per_event, len(cand)), replace=False):
            j = int(j)
            lo = inst.c[j] * e["lower"] / e["close"] if np.isfinite(e["lower"]) else math.nan
            hi = inst.c[j] * e["upper"] / e["close"] if np.isfinite(e["upper"]) else math.nan
            o = compute_outcomes(inst, j, e["direction"], lo, hi, e["label"], bench)
            if o is None:
                continue
            out.append({"event_id": e["event_id"], "symbol": inst.symbol, "label": e["label"], "tf": e["tf"],
                        "direction": e["direction"], "date": pd.Timestamp(inst.dates[j]),
                        "event_date": e["date"], **o})
    return out


def run_symbol(symbol: str, kind: str, daily: pd.DataFrame, params: Params, start, end,
               nifty: pd.DataFrame | None, vix: pd.DataFrame | None, per_event: int = 3):
    """Events with outcomes and their baselines for one instrument."""
    inst = Instrument(symbol, daily, params, kind)
    bench = Bench(nifty, vix)
    evs = generate_events(inst, start, end)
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
        return args[0], run_symbol(*args), ""
    except Exception as e:  # one bad instrument should not stop the run
        return args[0], ([], []), f"{type(e).__name__}: {e}"


def run_backtest(items: list, params: Params, start, end, nifty, vix, per_event: int = 3,
                 jobs: int = 1, log=print):
    """items: (symbol, kind, daily). Returns (events DataFrame, baselines DataFrame, errors)."""
    args = [(s, k, d, params, start, end, nifty, vix, per_event) for s, k, d in items]
    ev, bs, errors = [], [], {}
    if jobs > 1:
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            results = pool.map(_worker, args, chunksize=4)
            for n, (sym, (r, b), err) in enumerate(results, 1):
                ev += r; bs += b
                if err:
                    errors[sym] = err
                if n % 25 == 0:
                    log(f"  processed {n}/{len(args)}")
    else:
        for n, a in enumerate(args, 1):
            sym, (r, b), err = _worker(a)
            ev += r; bs += b
            if err:
                errors[sym] = err
            if n % 25 == 0:
                log(f"  processed {n}/{len(args)}")
    return pd.DataFrame(ev), pd.DataFrame(bs), errors
