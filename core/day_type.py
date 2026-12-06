"""Day classifier: how much is today likely to swing, compared with what India VIX implies?

Inputs are all known by 09:15 (see research/day_type.py for the test). Over 2016-26 the prediction held up
on unseen 2024-26 days: the third of days it rated "wide" swung about 20% more than the "quiet" third.
It can NOT tell a trend day from a choppy day (no input predicted that), so it says nothing about direction.
Budget and election-result days swung 2-6x the VIX-implied move: always "event: stand aside".
"""
from __future__ import annotations

import math
from datetime import date

import numpy as np
import pandas as pd

FEATS = ["vix_pct", "vix_chg5", "rv_vix", "er10", "ma20_z", "prev_swing", "abs_gap_z", "event"]
STAND_ASIDE = ("budget", "election")      # swings of 2x+ the implied move: no new trades


def features(spot: pd.DataFrame, vix: pd.Series, impact: dict) -> pd.DataFrame:
    """One row per session: outcomes (swing, trend) and inputs. Rows are NOT dropped (today has no outcome)."""
    s = spot.sort_index()
    v = vix.reindex(s.index).ffill()
    vprev = v.shift(1)
    sigma = vprev / math.sqrt(252) / 100                    # implied daily move (fraction), as of yesterday
    c = s["close"]
    lr = np.log(c).diff()
    df = pd.DataFrame(index=s.index)
    df["swing"] = (s["high"] - s["low"]) / s["open"] / sigma
    df["trend"] = ((s["close"] - s["open"]).abs() / (s["high"] - s["low"])).where(s["high"] > s["low"])
    df["vix"] = vprev
    df["vix_pct"] = vprev.rolling(252, min_periods=120).rank(pct=True)
    df["vix_chg5"] = np.log(vprev / vprev.shift(5))
    df["rv_vix"] = (lr.rolling(10).std() * math.sqrt(252) * 100).shift(1) / vprev
    df["er10"] = ((c - c.shift(10)).abs() / c.diff().abs().rolling(10).sum()).shift(1)
    df["ma20_z"] = ((c - c.rolling(20).mean()) / c / (v / math.sqrt(252) / 100)).shift(1)
    df["prev_swing"] = df["swing"].shift(1)
    rng = s["high"] - s["low"]
    df["nr7"] = (rng == rng.rolling(7).min()).astype(float).shift(1)
    df["gap"] = (s["open"] / c.shift(1) - 1) * 100
    df["abs_gap_z"] = (s["open"] / c.shift(1) - 1).abs() / sigma
    kinds = [impact.get(d.date(), []) for d in df.index]
    df["event"] = [float(bool(k)) for k in kinds]
    df["event_kinds"] = [",".join(sorted(k)) for k in kinds]
    return df.replace([np.inf, -np.inf], np.nan)


def fit(df: pd.DataFrame) -> np.ndarray:
    m = df.dropna(subset=["swing"] + FEATS)
    m = m[m["swing"] > 0]
    X = np.c_[np.ones(len(m)), m[FEATS].values]
    return np.linalg.lstsq(X, np.log(m["swing"].values), rcond=None)[0]


def predict(b: np.ndarray, rows: pd.DataFrame) -> np.ndarray:
    return np.exp(np.c_[np.ones(len(rows)), rows[FEATS].values] @ b)


def classify(spot: pd.DataFrame, vix: pd.Series, today: date, open_price: float | None = None,
             kinds: list[str] | None = None, impact: dict | None = None) -> dict:
    """Today's expected swing (multiple of the VIX-implied move), its band, and events.
    spot/vix: daily history up to yesterday. open_price: today's open (None before 09:15: no gap assumed)."""
    hist = spot[spot.index < pd.Timestamp(today)]
    if len(hist) < 300:
        raise ValueError("not enough history")
    impact = dict(impact or {})
    kinds = sorted(kinds or [])
    impact[today] = kinds
    o = float(open_price) if open_price else float(hist["close"].iloc[-1])
    bar = pd.DataFrame({"open": [o], "high": [o], "low": [o], "close": [o]}, index=pd.DatetimeIndex([pd.Timestamp(today)]))
    df = features(pd.concat([hist[["open", "high", "low", "close"]], bar]), vix, impact)
    past, now = df.iloc[:-1], df.iloc[[-1]]
    if now[FEATS].isna().any(axis=1).iloc[0]:
        raise ValueError("inputs missing for today: " + ", ".join(f for f in FEATS if pd.isna(now[f].iloc[0])))
    b = fit(past)
    fitted = predict(b, past.dropna(subset=FEATS))
    lo, hi = np.quantile(fitted, [1 / 3, 2 / 3])
    mult = float(predict(b, now)[0])
    band = "quiet" if mult < lo else ("wide" if mult > hi else "normal")
    vix_now = float(now["vix"].iloc[0])
    implied = vix_now / math.sqrt(252)
    typical = float(np.median(past["swing"].dropna().tail(500)))     # usual high-low as a multiple of implied
    return {"day": today.isoformat(), "band": band, "swing_mult": round(mult, 2),
            "expected_range_pct": round(mult * implied, 2), "typical_range_pct": round(typical * implied, 2),
            "vix": round(vix_now, 2), "gap_pct": None if open_price is None else round(float(now["gap"].iloc[0]), 2),
            "events": kinds, "stand_aside": any(k in STAND_ASIDE for k in kinds)}


def live(symbol: str = "NIFTY", today: date | None = None, open_price: float | None = None,
         gap_pct: float | None = None) -> dict:
    """Classify today for an index from the cached daily data (data/ohlc) and the event calendar.
    Give today's open, or its gap % vs yesterday's close; neither = before the open (no gap)."""
    from core import events
    from levels import data as ld
    today = today or date.today()
    spot = ld.read_cache(f"IDX_{symbol}")
    vix = ld.vix_daily()
    if spot is None or vix is None:
        raise ValueError(f"no cached daily data for {symbol} or India VIX")
    sessions = [d.date() for d in spot.index]
    if open_price is None and gap_pct is not None:
        prev = spot[spot.index < pd.Timestamp(today)]["close"]
        open_price = float(prev.iloc[-1]) * (1 + gap_pct / 100) if len(prev) else None
    return classify(spot, vix["close"], today, open_price, events.events_for(today), events.impact_days(sessions))


def has_index(symbol: str) -> bool:
    from levels import data as ld
    return ld.cache_path(f"IDX_{symbol}").exists()


def for_symbol(symbol: str, today: date, gap_pct: float | None) -> dict | None:
    """Day type for a pick: its own index if Kestrel has its history, else NIFTY (the market). None on failure."""
    import logging
    idx = symbol if has_index(symbol) else "NIFTY"
    try:
        c = live(idx, today, gap_pct=gap_pct if idx == symbol else None)
        c["index"] = idx
        return c
    except Exception as e:
        logging.getLogger(__name__).warning(f"Day type for {symbol} not computed: {e}")
        return None


def note(c: dict | None) -> str:
    """Short note for a pick message when the day is not ordinary, else ''."""
    if not c:
        return ""
    from core import events
    parts = []
    if c["stand_aside"]:
        parts.append(f"{events.describe(c['events'])} today: such days swung 2-6x normal")
    elif c["events"]:
        parts.append(f"event day ({events.describe(c['events'])})")
    if c["band"] == "wide":
        parts.append(f"WIDE day expected for {c.get('index', 'the index')} (about {c['expected_range_pct']:.1f}% "
                     f"high-to-low vs typical {c['typical_range_pct']:.1f}%)")
    return "; ".join(parts)


def text(c: dict, symbol: str = "NIFTY") -> str:
    """One line for Telegram."""
    from core import events
    ev = f" · event: {events.describe(c['events'])}" if c["events"] else ""
    gap = f", opened {c['gap_pct']:+.1f}%" if c.get("gap_pct") is not None else ""
    head = {"quiet": "QUIET", "normal": "NORMAL", "wide": "WIDE"}[c["band"]]
    line = (f"Day type {symbol}: {head} swing expected · about {c['expected_range_pct']:.1f}% high-to-low "
            f"(typical {c['typical_range_pct']:.1f}%, VIX {c['vix']:.1f}{gap}){ev}")
    if c["stand_aside"]:
        line += ". Budget/election day: these swing 2-6x normal; stand aside."
    return line
