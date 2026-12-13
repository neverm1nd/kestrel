"""Volatility edge: India VIX (implied) against NIFTY realised vol, plus the ATM straddle's
1-SD expected move, and where that range sits against max pain and the highest call/put OI strikes.

Read-only: quotes and history only. Nothing is placed.

The straddle is captured once at 09:20 IST each trading day, and again on Sync all. The latest
capture for the day is saved in data/volatility/straddle_YYYY-MM-DD.json.
"""
import json
import logging
import math
from datetime import date
from pathlib import Path

import numpy as np

from scanner import trade_quality as tq
from scanner.options_chain import build_chain, now_ist

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
SNAP_DIR = ROOT / "data" / "volatility"
RV_DAYS = 30                 # realised vol window, trading days
EM_FACTOR = 0.8              # ATM straddle ~= 0.8 x the 1-SD move to expiry
CAPTURE_START = (9, 20)      # 09:20 IST capture window: 09:20 to 09:24
CAPTURE_MINS = 4
IVP_DAYS = 250               # VIX history used for the IV percentile


def snap_path(d: date) -> Path:
    return SNAP_DIR / f"straddle_{d.isoformat()}.json"


def _mid(leg: dict) -> float:
    return float(leg.get("mid") or leg.get("ltp") or 0)


def snapshot_from_chain(chain: dict, source: str) -> dict | None:
    """ATM straddle, expected move and walls from one option chain response."""
    rows = chain.get("rows") or []
    atm = next((r for r in rows if r.get("is_atm")), None)
    if not atm or not atm.get("call") or not atm.get("put"):
        return None
    call_px, put_px = _mid(atm["call"]), _mid(atm["put"])
    if call_px <= 0 or put_px <= 0:
        return None
    call_rows = [r for r in rows if r.get("call")]
    put_rows = [r for r in rows if r.get("put")]
    call_wall = max(call_rows, key=lambda r: r["call"]["oi"], default=None)
    put_wall = max(put_rows, key=lambda r: r["put"]["oi"], default=None)
    straddle = round(call_px + put_px, 2)
    return {
        "source": source,
        "captured_at": now_ist().isoformat(timespec="seconds"),
        "expiry": chain.get("expiry"),
        "spot": chain.get("spot"),
        "atm_strike": atm["strike"],
        "call_px": round(call_px, 2),
        "put_px": round(put_px, 2),
        "straddle": straddle,
        "max_pain": chain.get("max_pain"),
        "call_wall": call_wall["strike"] if call_wall and call_wall["call"]["oi"] > 0 else None,
        "put_wall": put_wall["strike"] if put_wall and put_wall["put"]["oi"] > 0 else None,
    }


def capture(kite, expiry: date, source: str) -> dict | None:
    """Fetch the chain and save today's straddle snapshot. Returns the snapshot or None."""
    chain = build_chain(kite, "NIFTY", expiry, window=12)
    snap = snapshot_from_chain(chain, source)
    if snap is None:
        logger.info("Straddle capture skipped: no ATM quotes yet")
        return None
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    snap_path(now_ist().date()).write_text(json.dumps(snap, indent=1), encoding="utf-8")
    return snap


def load_today() -> dict | None:
    try:
        return json.loads(snap_path(now_ist().date()).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _range_of(snap: dict) -> dict | None:
    spot, straddle = snap.get("spot"), snap.get("straddle")
    if not spot or not straddle:
        return None
    em = round(straddle * EM_FACTOR, 2)
    upper, lower = round(spot + em, 2), round(spot - em, 2)

    def inside(x):
        return None if x is None else lower <= x <= upper

    return {
        "expected_move": em,
        "upper": upper,
        "lower": lower,
        "max_pain_inside": inside(snap.get("max_pain")),
        "call_wall_inside": inside(snap.get("call_wall")),
        "put_wall_inside": inside(snap.get("put_wall")),
    }


def vol_edge() -> dict:
    """IV (India VIX) against 30-day NIFTY realised vol, IV percentile, and today's straddle range."""
    from levels import data as ld

    nifty = ld.index_daily("NIFTY")
    vix = ld.vix_daily()
    closes = nifty["close"].to_numpy() if nifty is not None else None
    vix_closes = [float(x) for x in vix["close"].to_numpy() if math.isfinite(float(x))] if vix is not None else []

    iv = round(vix_closes[-1], 2) if vix_closes else None
    rv = tq.realised_vol(closes, n=RV_DAYS) if closes is not None else None
    spread = round(iv - rv, 2) if iv is not None and rv is not None else None

    past = vix_closes[-(IVP_DAYS + 1):-1]
    ivp = tq.percentile_rank(iv, past) if iv is not None and len(past) >= tq.MIN_IV_HISTORY else None

    snap = load_today()
    rng = _range_of(snap) if snap else None
    return {
        "iv": iv,
        "rv30": rv,
        "iv_rv_spread": spread,
        "ivp": round(ivp, 1) if ivp is not None else None,
        "ivp_samples": len(past),
        "straddle": {**snap, **(rng or {})} if snap else None,
    }


def capture_window(n) -> bool:
    """True during the 09:20 capture window on a trading day."""
    mins = n.hour * 60 + n.minute
    start = CAPTURE_START[0] * 60 + CAPTURE_START[1]
    return start <= mins < start + CAPTURE_MINS and tq.is_trading_day(n.date())
