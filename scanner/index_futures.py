"""
Index futures board (Kestrel).

Near-month futures for the Indian indices, straight from Kite. When Indian
markets are open, US and European indices are closed, so the futures basis and
move are the live read. Needs a Kite login; returns an 'unavailable' payload
otherwise.
"""
from __future__ import annotations

import logging
from datetime import date

from scanner.options_chain import SPOT_SYMBOLS, _instruments, previous_oi, today_ist

logger = logging.getLogger(__name__)

FUTURES_UNDERLYINGS = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX"]


def _near_future(rows: list[dict], name: str, today: date) -> dict | None:
    futs = [r for r in rows if r["name"] == name and r["instrument_type"] == "FUT"
            and r["expiry"] and r["expiry"] >= today]
    return min(futs, key=lambda r: r["expiry"]) if futs else None


def _gift_nifty(kite, today, nifty_spot: float) -> tuple[dict | None, str]:
    """GIFT Nifty (NSE IX). Returns (row, note). Note explains why there's no row."""
    try:
        inst = kite.instruments("NSEIX")
    except Exception as e:
        return None, f"GIFT Nifty: Kite did not return NSE IX instruments ({e})"
    futs = [r for r in inst if r.get("instrument_type") == "FUT" and r.get("expiry") and r["expiry"] >= today
            and "NIFTY" in r.get("tradingsymbol", "").upper() and "BANK" not in r.get("tradingsymbol", "").upper()]
    if not futs:
        return None, "GIFT Nifty: no NIFTY futures in Kite's NSE IX list for this account"
    r = min(futs, key=lambda x: x["expiry"])
    key = f'NSEIX:{r["tradingsymbol"]}'
    q = (kite.quote([key]) or {}).get(key, {})
    last = q.get("last_price") or 0
    prev = (q.get("ohlc") or {}).get("close") or 0
    change = last - prev if prev else 0
    basis = round(last - nifty_spot, 2) if last and nifty_spot else None
    return {
        "name": "GIFT NIFTY (NSE IX)", "token": r["instrument_token"], "tradingsymbol": r["tradingsymbol"], "exchange": "NSEIX",
        "expiry": r["expiry"].isoformat(), "days_left": (r["expiry"] - today).days,
        "lot_size": r.get("lot_size"), "last_price": last, "change": round(change, 2),
        "change_pct": round(change / prev * 100, 2) if prev else None,
        "spot": nifty_spot, "spot_change_pct": None, "basis": basis,
        "basis_pct": round(basis / nifty_spot * 100, 2) if basis and nifty_spot else None,
        "volume": q.get("volume") or 0, "oi": q.get("oi") or 0, "oi_change_pct": None,
    }, ""


def fetch_index_futures(kite) -> dict:
    today = today_ist()
    rows = _instruments(kite)
    picks = {n: _near_future(rows, n, today) for n in FUTURES_UNDERLYINGS}
    picks = {n: r for n, r in picks.items() if r}
    if not picks:
        return {"available": False, "reason": "No index futures found in the instrument list", "rows": []}

    keys = [f'{r["exchange"]}:{r["tradingsymbol"]}' for r in picks.values()]
    spot_keys = {n: f"{SPOT_SYMBOLS[n][0]}:{SPOT_SYMBOLS[n][1]}" for n in picks if n in SPOT_SYMBOLS}
    quotes = kite.quote(keys + list(spot_keys.values()))

    out = []
    for name, r in picks.items():
        q = quotes.get(f'{r["exchange"]}:{r["tradingsymbol"]}', {})
        last = q.get("last_price") or 0
        prev_close = (q.get("ohlc") or {}).get("close") or 0
        change = last - prev_close if prev_close else 0
        spot_q = quotes.get(spot_keys.get(name, ""), {})
        spot = spot_q.get("last_price") or 0
        spot_prev = (spot_q.get("ohlc") or {}).get("close") or 0
        spot_chg_pct = round((spot - spot_prev) / spot_prev * 100, 2) if spot_prev else None
        fut_chg_pct = round(change / prev_close * 100, 2) if prev_close else None

        oi = q.get("oi") or 0
        try:
            prev_oi = previous_oi(kite, r["instrument_token"])
        except Exception as e:
            logger.warning(f"Previous OI failed for {r['tradingsymbol']}: {e}")
            prev_oi = None
        oi_chg_pct = round((oi - prev_oi) / prev_oi * 100, 2) if prev_oi else None

        basis = round(last - spot, 2) if last and spot else None
        out.append({
            "name": name,
            "token": r["instrument_token"],
            "tradingsymbol": r["tradingsymbol"],
            "exchange": r["exchange"],
            "expiry": r["expiry"].isoformat(),
            "days_left": (r["expiry"] - today).days,
            "lot_size": r.get("lot_size"),
            "last_price": last,
            "change": round(change, 2),
            "change_pct": fut_chg_pct,
            "spot": spot,
            "spot_change_pct": spot_chg_pct,
            "basis": basis,
            "basis_pct": round(basis / spot * 100, 2) if basis and spot else None,
            "volume": q.get("volume") or 0,
            "oi": oi,
            "oi_change_pct": oi_chg_pct,
        })
    nifty_spot = next((r["spot"] for r in out if r["name"] == "NIFTY"), 0) or 0
    gift, gift_note = _gift_nifty(kite, today, nifty_spot)
    if gift:
        out.insert(0, gift)
    return {"available": True, "as_of": today.isoformat(), "rows": out, "gift_note": gift_note}
