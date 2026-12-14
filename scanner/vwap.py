"""
Intraday VWAP for NIFTY and BANKNIFTY from Kite 1-minute bars of the nearest-month futures.

Index instruments carry no traded volume in Kite, so VWAP is taken from the futures contract, and the
live futures price is compared with that VWAP (the same instrument on both sides). The session starts at
09:15 IST. One historical call per refresh; cached for CACHE_SEC.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, time as dtime

logger = logging.getLogger(__name__)
CACHE_SEC = 60
FLAT_BAND_PCT = 0.05          # within this distance of VWAP counts as at VWAP
SESSION_START = dtime(9, 15)
_lock = threading.Lock()
_cache: dict = {}


def compute(bars: list[dict]) -> float | None:
    """Cumulative VWAP over the bars: sum(typical price x volume) / sum(volume). None without volume."""
    num = den = 0.0
    for b in bars:
        vol = float(b.get("volume") or 0)
        if vol <= 0:
            continue
        tp = (float(b["high"]) + float(b["low"]) + float(b["close"])) / 3.0
        num += tp * vol
        den += vol
    return round(num / den, 2) if den else None


def bias(ltp: float | None, vwap: float | None) -> dict:
    """Where the price sits against VWAP. pct is (ltp - vwap) / vwap in per cent."""
    if not ltp or not vwap:
        return {"pct": None, "side": None}
    pct = round((ltp - vwap) / vwap * 100.0, 3)
    if abs(pct) <= FLAT_BAND_PCT:
        side = "at VWAP"
    else:
        side = "above VWAP" if pct > 0 else "below VWAP"
    return {"pct": pct, "side": side}


def _futures_token(kite, underlying: str) -> tuple[int | None, str | None]:
    from scanner import breadth
    row = breadth._nearest_futures(kite).get(underlying)
    if not row:
        return None, None
    return row.get("instrument_token"), row.get("tradingsymbol")


def for_underlying(kite, underlying: str, now: datetime) -> dict:
    """{underlying, instrument, vwap, ltp, pct, side, bars, as_of} or {error} when it cannot be read."""
    underlying = underlying.upper()
    key = underlying
    with _lock:
        hit = _cache.get(key)
    if hit and (now.timestamp() - hit["_at"]) < CACHE_SEC:
        return {k: v for k, v in hit.items() if k != "_at"}
    if kite is None:
        return {"underlying": underlying, "error": "Kite is not connected."}
    token, sym = _futures_token(kite, underlying)
    if not token:
        return {"underlying": underlying, "error": f"No futures contract found for {underlying}."}
    start = datetime.combine(now.date(), SESSION_START, tzinfo=now.tzinfo)
    if now < start:
        return {"underlying": underlying, "instrument": sym, "error": "Session not started (VWAP from 09:15 IST)."}
    try:
        bars = kite.historical_data(token, start, now, "minute") or []
    except Exception as e:
        logger.warning(f"VWAP bars not read for {sym}: {e}")
        return {"underlying": underlying, "instrument": sym, "error": f"Bars not read: {e}"}
    if not bars:
        return {"underlying": underlying, "instrument": sym, "error": "No bars yet."}
    vwap = compute(bars)
    ltp = float(bars[-1]["close"])
    b = bias(ltp, vwap)
    out = {"underlying": underlying, "instrument": sym, "vwap": vwap, "ltp": ltp, "pct": b["pct"],
           "side": b["side"], "bars": len(bars), "as_of": now.isoformat(timespec="minutes")}
    if vwap is None:
        out["error"] = "No traded volume in the bars yet."
    with _lock:
        _cache[key] = {**out, "_at": now.timestamp()}
    return out
