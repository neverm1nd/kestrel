"""
Point-in-time chart structure for the level scanner.

Everything here is computed from data up to an `asof` date and nothing after it:
- weekly and monthly bars count only once complete, and each bar carries the date it became available
- a swing point is dated to the bar that confirms it, N bars after the high or low
- ATR, zones, touches, breaks, relative volume and the volume profile use only completed data

tests/test_levels.py runs a replay test: scanning data cut off at date t must give exactly the
same result as scanning the full history as of t.
"""
from __future__ import annotations

import math
from collections import namedtuple
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

TIMEFRAMES = ("D", "W", "M")
Zone = namedtuple("Zone", "lower upper n_pivots first last")
_BAR_COLS = ["open", "high", "low", "close", "volume", "start", "end", "avail"]
_DAY = np.timedelta64(1, "D")


@dataclass
class Params:
    """Every rule setting in one place. Fix these before testing; do not tune per stock."""
    pivot_n: dict = field(default_factory=lambda: {"D": 5, "W": 3, "M": 2})
    atr_len: int = 14
    zone_pad_atr: float = 0.25          # padding on each side of a pivot cluster, in ATRs of that timeframe
    cluster_span_atr: float = 0.5       # widest pivot cluster; zone width <= span + 2 * pad = 1 ATR
    min_zone_pivots: int = 2            # a single swing point is not a level; a zone needs at least 2
    pivot_lookback_days: dict = field(default_factory=lambda: {"D": 365, "W": 5 * 365, "M": None})
    touch_reset_atr: float = 1.0        # price must move this far away before a new touch counts
    touch_half_life_days: float = 730.0
    touch_vol_lookback: dict = field(default_factory=lambda: {"D": 50, "W": 26, "M": 12})
    break_margin_atr: float = 0.25      # a close must clear the zone edge by this much
    retest_bars: dict = field(default_factory=lambda: {"D": 10, "W": 6, "M": 3})
    near_atr: float = 0.5               # "near a zone": within this many daily ATRs of its edge
    relvol_lookback: int = 20
    relvol_high: float = 2.0
    thin_session_ratio: float = 0.3
    profile_days: int = 252
    profile_bin_atr: float = 0.25
    hi_lo_days: int = 252


def _t64(t) -> np.datetime64:
    return np.datetime64(pd.Timestamp(t), "ns")


def clean_daily(df: pd.DataFrame) -> pd.DataFrame:
    """Daily OHLCV indexed by date, sorted, one row per day."""
    d = df.copy()
    if "date" in d.columns:
        d = d.set_index("date")
    idx = pd.to_datetime(d.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    d.index = idx.normalize()
    d = d[~d.index.duplicated(keep="last")].sort_index()
    for col in ("open", "high", "low", "close", "volume"):
        d[col] = pd.to_numeric(d[col], errors="coerce").astype(float)
    d = d.dropna(subset=["open", "high", "low", "close"])
    return d[["open", "high", "low", "close", "volume"]]


def _official_end(period: pd.Period, tf: str) -> pd.Timestamp:
    """Friday for a week; the last weekday of the month for a month."""
    end = period.end_time.normalize()
    if tf == "M":
        while end.weekday() >= 5:
            end -= pd.Timedelta(days=1)
    return end


def resample_completed(daily: pd.DataFrame, tf: str, asof=None) -> pd.DataFrame:
    """
    Completed bars only, each with `avail`: the trading day on which the bar was known to be final.
    A week is final on its Friday; a month on its last weekday. If that day was a holiday, the bar
    becomes final on the next trading day, which costs a day but never looks ahead.
    """
    d = daily if asof is None else daily.loc[: pd.Timestamp(asof)]
    if d.empty:
        return pd.DataFrame(columns=_BAR_COLS)
    if tf == "D":
        bars = d.copy()
        bars["start"] = bars.index
        bars["end"] = bars.index
        bars["avail"] = bars.index
        return bars.reset_index(drop=True)
    freq = "W-FRI" if tf == "W" else "M"
    dd = d.assign(_dt=d.index)
    g = dd.groupby(d.index.to_period(freq), sort=True)
    bars = pd.DataFrame({
        "open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
        "close": g["close"].last(), "volume": g["volume"].sum(min_count=1),
        "start": g["_dt"].first(), "end": g["_dt"].last()})
    dates = d.index.to_numpy("datetime64[ns]")
    avail = []
    for period, end in zip(bars.index, bars["end"]):
        if end >= _official_end(period, tf):
            avail.append(end)
        else:
            pos = int(np.searchsorted(dates, _t64(end), side="right"))
            avail.append(pd.Timestamp(dates[pos]) if pos < len(dates) else pd.NaT)
    bars["avail"] = pd.to_datetime(avail)
    bars = bars[bars["avail"].notna()]
    return bars.reset_index(drop=True)


def atr_series(high, low, close, n: int) -> np.ndarray:
    """Wilder ATR. Recursive, so the value at bar i uses bars up to i only."""
    if len(close) == 0:
        return np.array([])
    prev = np.r_[np.nan, close[:-1]]
    tr = np.fmax(high - low, np.fmax(np.abs(high - prev), np.abs(low - prev)))
    return pd.Series(tr).ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean().to_numpy()


def find_pivots(high, low, end, avail, n: int) -> dict:
    """
    Swing highs and lows. A high at bar i needs a strictly higher high than the n bars before it and
    at least as high as the n bars after it. It is confirmed when bar i+n becomes available.
    """
    kind, price, pend, conf = [], [], [], []
    for i in range(n, len(high) - n):
        if high[i] > high[i - n:i].max() and high[i] >= high[i + 1:i + n + 1].max():
            kind.append("H"); price.append(high[i]); pend.append(end[i]); conf.append(avail[i + n])
        if low[i] < low[i - n:i].min() and low[i] <= low[i + 1:i + n + 1].min():
            kind.append("L"); price.append(low[i]); pend.append(end[i]); conf.append(avail[i + n])
    return {"kind": np.array(kind, dtype="<U1"), "price": np.array(price, dtype=float),
            "end": np.array(pend, dtype="datetime64[ns]"), "confirm": np.array(conf, dtype="datetime64[ns]")}


def build_zones(prices: np.ndarray, ends: np.ndarray, atr_value: float, p: Params) -> list:
    """
    Group swing prices into zones. A cluster may span at most `cluster_span_atr` ATRs, measured
    from its lowest price, so groups cannot chain into a wide band. Each side gets `zone_pad_atr`.
    """
    if len(prices) == 0 or not np.isfinite(atr_value) or atr_value <= 0:
        return []
    order = np.argsort(prices, kind="mergesort")
    px, dts = prices[order], ends[order]
    span, pad = p.cluster_span_atr * atr_value, p.zone_pad_atr * atr_value
    zones, start = [], 0
    for k in range(1, len(px) + 1):
        if k == len(px) or px[k] - px[start] > span:
            seg = dts[start:k]
            zones.append(Zone(float(px[start] - pad), float(px[k - 1] + pad), k - start, seg.min(), seg.max()))
            start = k
    return zones


def nearest_zones(zones: list, price: float):
    """
    (support, resistance, inside). Support: the nearest zone wholly below price. Resistance: the
    nearest zone wholly above. Inside: a zone containing price (the one with most swing points).
    """
    sup = res = inside = None
    for z in zones:
        if z.upper < price:
            if sup is None or z.upper > sup.upper:
                sup = z
        elif z.lower > price:
            if res is None or z.lower < res.lower:
                res = z
        elif inside is None or z.n_pivots > inside.n_pivots:
            inside = z
    return sup, res, inside


def relvol_at(vol: np.ndarray, i: int, n: int) -> float:
    """Volume on day i divided by the median of the n days before it. Day i is not in the median."""
    if i < n or not np.isfinite(vol[i]):
        return math.nan
    prior = vol[i - n:i]
    prior = prior[np.isfinite(prior)]
    if len(prior) < n // 2:
        return math.nan
    med = float(np.median(prior))
    return float(vol[i] / med) if med > 0 else math.nan


def in_expiry_window(day) -> bool:
    """Last 7 calendar days of a month and its first 2: where monthly futures expire and roll."""
    ts = pd.Timestamp(day)
    return ts.day >= ts.days_in_month - 6 or ts.day <= 2


class TFState:
    """Completed bars for one timeframe, with ATR and swing points."""

    def __init__(self, bars: pd.DataFrame, tf: str, p: Params):
        self.tf = tf
        self.n = len(bars)
        self.open = bars["open"].to_numpy(float)
        self.high = bars["high"].to_numpy(float)
        self.low = bars["low"].to_numpy(float)
        self.close = bars["close"].to_numpy(float)
        self.volume = bars["volume"].to_numpy(float)
        self.end = bars["end"].to_numpy("datetime64[ns]")
        self.avail = bars["avail"].to_numpy("datetime64[ns]")
        self.atr = atr_series(self.high, self.low, self.close, p.atr_len)
        piv = find_pivots(self.high, self.low, self.end, self.avail, p.pivot_n[tf])
        self.piv_kind, self.piv_price = piv["kind"], piv["price"]
        self.piv_end, self.piv_confirm = piv["end"], piv["confirm"]

    def k_at(self, t64: np.datetime64) -> int:
        """Index of the last bar available on or before t64, or -1."""
        return int(np.searchsorted(self.avail, t64, side="right")) - 1


class Instrument:
    """One stock or index: daily arrays plus the three timeframe states."""

    def __init__(self, symbol: str, daily: pd.DataFrame, p: Params | None = None,
                 kind: str = "stock", asof=None):
        self.p = p or Params()
        d = daily if asof is None else daily.loc[: pd.Timestamp(asof)]
        self.symbol, self.kind, self.daily = symbol, kind, d
        self.dates = d.index.to_numpy("datetime64[ns]")
        self.o = d["open"].to_numpy(float)
        self.h = d["high"].to_numpy(float)
        self.l = d["low"].to_numpy(float)
        self.c = d["close"].to_numpy(float)
        self.v = d["volume"].to_numpy(float)
        self.states = {tf: TFState(resample_completed(d, tf), tf, self.p) for tf in TIMEFRAMES}
        self.datr = self.states["D"].atr
        self._zcache: dict = {}

    def idx_at(self, t) -> int:
        return int(np.searchsorted(self.dates, _t64(t), side="right")) - 1

    def zones(self, tf: str, k: int):
        """Zones as of timeframe bar k: pivots confirmed by then, within the lookback, sized by ATR at k."""
        key = (tf, k)
        if key not in self._zcache:
            st = self.states[tf]
            if k < 0:
                self._zcache[key] = ([], math.nan)
            else:
                atr_v, ref = float(st.atr[k]), st.avail[k]
                mask = st.piv_confirm <= ref
                lb = self.p.pivot_lookback_days[tf]
                if lb:
                    mask &= st.piv_end >= ref - lb * _DAY
                zones = build_zones(st.piv_price[mask], st.piv_end[mask], atr_v, self.p)
                self._zcache[key] = ([z for z in zones if z.n_pivots >= self.p.min_zone_pivots], atr_v)
        return self._zcache[key]


def zone_touches(inst: Instrument, tf: str, k: int, zone: Zone, asof64: np.datetime64) -> dict:
    """
    A touch is a bar that enters the zone after price has been at least `touch_reset_atr` ATRs away.
    Sideways bars inside the zone count once. Older touches weigh less (2-year half-life).
    Volume at a touch is that bar's volume over the median of the previous bars of the same timeframe.
    """
    st, p = inst.states[tf], inst.p
    atr_v = st.atr[k]
    empty = {"touches": 0, "wtouches": 0.0, "last_touch": None, "touch_relvol": math.nan}
    if not np.isfinite(atr_v):
        return empty
    lb = p.pivot_lookback_days[tf]
    start = 0 if not lb else int(np.searchsorted(st.end[:k + 1], st.avail[k] - lb * _DAY, side="left"))
    reset, away, hits = p.touch_reset_atr * atr_v, True, []
    for i in range(start, k + 1):
        lo, hi = st.low[i], st.high[i]
        if lo <= zone.upper and hi >= zone.lower:
            if away:
                hits.append(i)
                away = False
        else:
            dist = lo - zone.upper if lo > zone.upper else zone.lower - hi
            if dist >= reset:
                away = True
    if not hits:
        return empty
    L = p.touch_vol_lookback[tf]
    w, rv = 0.0, []
    for i in hits:
        age = (asof64 - st.end[i]) / _DAY
        w += 0.5 ** (age / p.touch_half_life_days)
        if i >= L:
            prior = st.volume[i - L:i]
            prior = prior[np.isfinite(prior)]
            med = float(np.median(prior)) if len(prior) else 0.0
            if med > 0 and np.isfinite(st.volume[i]):
                rv.append(st.volume[i] / med)
    return {"touches": len(hits), "wtouches": round(w, 3),
            "last_touch": pd.Timestamp(st.end[hits[-1]]).date().isoformat(),
            "touch_relvol": round(float(np.mean(rv)), 3) if rv else math.nan}


def tf_breaks(inst: Instrument, tf: str, k_from: int, k_to: int) -> list:
    """
    Breaks and retests on completed bars k_from..k_to.
    Break up at bar i: the previous close was at or below a zone's top (zones as of bar i-1) and
    this close is above the top by `break_margin_atr`. Break down is the mirror.
    Retest: the first bar within `retest_bars` after a break that comes back into the zone.
    Returns (label, bar index, zone).
    """
    st, p = inst.states[tf], inst.p
    M = p.retest_bars[tf]
    breaks = []
    for i in range(max(k_from, 1), k_to + 1):
        zones, atr_prev = inst.zones(tf, i - 1)
        if not zones or not np.isfinite(atr_prev):
            continue
        m, c0, c1 = p.break_margin_atr * atr_prev, st.close[i - 1], st.close[i]
        for z in zones:
            if c0 <= z.upper and c1 > z.upper + m:
                breaks.append(("break_up", i, z))
            elif c0 >= z.lower and c1 < z.lower - m:
                breaks.append(("break_down", i, z))
    out = list(breaks)
    for label, i, z in breaks:
        for j in range(i + 1, min(i + M, k_to) + 1):
            if label == "break_up" and st.low[j] <= z.upper:
                out.append(("retest_up", j, z))
                break
            if label == "break_down" and st.high[j] >= z.lower:
                out.append(("retest_down", j, z))
                break
    return out


def volume_profile_poc(inst: Instrument, i: int) -> float:
    """
    Approximate price of most traded volume over the last `profile_days` days. Daily bars do not
    say where in the range volume traded, so each day's volume is spread evenly across its range.
    """
    p = inst.p
    atr_v = inst.datr[i] if i < len(inst.datr) else math.nan
    lo_i = max(0, i - p.profile_days + 1)
    h, l, v = inst.h[lo_i:i + 1], inst.l[lo_i:i + 1], np.nan_to_num(inst.v[lo_i:i + 1])
    if not np.isfinite(atr_v) or atr_v <= 0 or v.sum() <= 0:
        return math.nan
    step = p.profile_bin_atr * atr_v
    edges = np.arange(l.min(), h.max() + step, step)
    if len(edges) < 2:
        return math.nan
    lo_e, hi_e = edges[:-1], edges[1:]
    hist = np.zeros(len(lo_e))
    for hh, ll, vv in zip(h, l, v):
        if vv <= 0:
            continue
        if hh <= ll:
            hist[min(int((ll - edges[0]) // step), len(hist) - 1)] += vv
            continue
        hist += np.clip(np.minimum(hh, hi_e) - np.maximum(ll, lo_e), 0, None) / (hh - ll) * vv
    b = int(np.argmax(hist))
    return float((lo_e[b] + hi_e[b]) / 2)


def _fmt_zone(z: Zone | None) -> str:
    return "" if z is None else f"{z.lower:.2f}-{z.upper:.2f}"


def _r(x, nd=2):
    return round(float(x), nd) if x is not None and np.isfinite(x) else math.nan


def scan_at(inst: Instrument, t=None) -> dict:
    """One descriptive row for this instrument as of day t (default: its last day)."""
    p = inst.p
    i = len(inst.dates) - 1 if t is None else inst.idx_at(t)
    if i < 0:
        return {"symbol": inst.symbol, "kind": inst.kind}
    day64 = inst.dates[i]
    day = pd.Timestamp(day64)
    c, atr_d = inst.c[i], inst.datr[i]
    row = {"symbol": inst.symbol, "kind": inst.kind, "asof": day.date().isoformat(),
           "close": _r(c), "atr_d": _r(atr_d), "atr_pct": _r(atr_d / c * 100 if c else math.nan)}

    rv = relvol_at(inst.v, i, p.relvol_lookback)
    if inst.kind == "index" and in_expiry_window(day):
        rv = math.nan  # futures roll distorts volume around expiry
    row["relvol"] = _r(rv)
    row["relvol_high"] = bool(np.isfinite(rv) and rv >= p.relvol_high)
    tags = []
    if inst.h[i] == inst.l[i]:
        tags.append("locked_day")
    med = relvol_at(inst.v, i, p.relvol_lookback)
    if np.isfinite(med) and med < p.thin_session_ratio:
        tags.append("thin_session")
    if in_expiry_window(day):
        tags.append("expiry_window")
    row["tags"] = ";".join(tags)

    for tf in TIMEFRAMES:
        st = inst.states[tf]
        k = st.k_at(day64)
        zones, atr_tf = inst.zones(tf, k)
        sup, res, inside = nearest_zones(zones, c)
        row[f"{tf}_atr"] = _r(atr_tf)
        row[f"{tf}_zones"] = len(zones)
        for side, z in (("sup", sup), ("res", res)):
            row[f"{tf}_{side}_zone"] = _fmt_zone(z)
            if z is None:
                for col in ("dist_pct", "dist_atr", "pivots", "touches", "wtouches", "last_touch", "touch_relvol"):
                    row[f"{tf}_{side}_{col}"] = math.nan if col != "last_touch" else ""
                continue
            gap = c - z.upper if side == "sup" else z.lower - c
            row[f"{tf}_{side}_dist_pct"] = _r(gap / c * 100)
            row[f"{tf}_{side}_dist_atr"] = _r(gap / atr_d if atr_d else math.nan)
            row[f"{tf}_{side}_pivots"] = z.n_pivots
            tch = zone_touches(inst, tf, k, z, day64)
            row[f"{tf}_{side}_touches"] = tch["touches"]
            row[f"{tf}_{side}_wtouches"] = tch["wtouches"]
            row[f"{tf}_{side}_last_touch"] = tch["last_touch"] or ""
            row[f"{tf}_{side}_touch_relvol"] = tch["touch_relvol"]
        row[f"{tf}_inside_zone"] = inside is not None
        row[f"{tf}_in_zone"] = _fmt_zone(inside)
        row[f"{tf}_in_zone_pivots"] = inside.n_pivots if inside is not None else math.nan
        near = p.near_atr * atr_d if np.isfinite(atr_d) else math.nan
        row[f"{tf}_near_support"] = bool(sup is not None and np.isfinite(near) and c - sup.upper <= near)
        row[f"{tf}_near_resistance"] = bool(res is not None and np.isfinite(near) and res.lower - c <= near)

        last_break = last_retest = ""
        if k >= 1:
            evs = tf_breaks(inst, tf, k - p.retest_bars[tf], k)
            brk = [e for e in evs if e[0].startswith("break")]
            rts = [e for e in evs if e[0].startswith("retest")]
            if brk:
                lab, j, z = max(brk, key=lambda e: (e[1], e[2].lower))
                last_break = f"{lab} {pd.Timestamp(st.avail[j]).date()} {_fmt_zone(z)}"
            if rts:
                lab, j, z = max(rts, key=lambda e: (e[1], e[2].lower))
                last_retest = f"{lab} {pd.Timestamp(st.avail[j]).date()} {_fmt_zone(z)}"
        row[f"{tf}_last_break"] = last_break
        row[f"{tf}_last_retest"] = last_retest

        prov = ""
        if tf != "D" and k >= 0 and st.avail[k] < day64 and np.isfinite(atr_tf):
            m = p.break_margin_atr * atr_tf
            for z in zones:
                if st.close[k] <= z.upper and c > z.upper + m:
                    prov = f"provisional_break_up {_fmt_zone(z)}"
                elif st.close[k] >= z.lower and c < z.lower - m:
                    prov = f"provisional_break_down {_fmt_zone(z)}"
        row[f"{tf}_provisional"] = prov

    lo_i = max(0, i - p.hi_lo_days + 1)
    hi52, lo52 = float(inst.h[lo_i:i + 1].max()), float(inst.l[lo_i:i + 1].min())
    full = i - lo_i + 1 >= p.hi_lo_days
    row["high_52w"], row["low_52w"] = _r(hi52), _r(lo52)
    near = p.near_atr * atr_d if np.isfinite(atr_d) else math.nan
    row["near_52w_high"] = bool(full and np.isfinite(near) and hi52 - c <= near)
    row["near_52w_low"] = bool(full and np.isfinite(near) and c - lo52 <= near)
    poc = volume_profile_poc(inst, i)
    row["profile_poc_approx"] = _r(poc)
    row["profile_poc_dist_pct"] = _r((poc - c) / c * 100 if np.isfinite(poc) else math.nan)
    return row
