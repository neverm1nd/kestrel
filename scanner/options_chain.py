"""
Expiry calendar and option-chain analytics for NSE/BSE derivatives.

All dates and times are IST. Instrument lists are cached per IST calendar day,
so the cache (and the expiry list built from it) resets at midnight IST.
Expired contracts are dropped automatically because the calendar only keeps
expiries on or after today.
"""

from __future__ import annotations

import calendar
import json
import logging
import time as _time
from datetime import date, datetime, time, timedelta
from math import erf, exp, log, sqrt
from pathlib import Path
from zoneinfo import ZoneInfo

from scanner import trade_quality as tq

logger = logging.getLogger("scanner.options_chain")

IST = ZoneInfo("Asia/Kolkata")
RISK_FREE_RATE = 0.065          # annual, used for implied volatility
EXPIRY_TIME = time(15, 30)      # options expire at market close on expiry day
IV_MIN_HISTORY = 20             # days of ATM IV needed before a percentile is shown
IV_HISTORY_FILE = Path(__file__).resolve().parent.parent / "data" / "iv_history.json"

INDEX_NAMES = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "SENSEX", "BANKEX"}

# Kite quote keys for the underlying index (spot price)
SPOT_SYMBOLS = {
    "NIFTY": ("NSE", "NIFTY 50"),
    "BANKNIFTY": ("NSE", "NIFTY BANK"),
    "FINNIFTY": ("NSE", "NIFTY FIN SERVICE"),
    "MIDCPNIFTY": ("NSE", "NIFTY MID SELECT"),
    "NIFTYNXT50": ("NSE", "NIFTY NEXT 50"),
    "SENSEX": ("BSE", "SENSEX"),
    "BANKEX": ("BSE", "BANKEX"),
}


def now_ist() -> datetime:
    return datetime.now(IST)


def today_ist() -> date:
    return now_ist().date()


# ── Instruments (cached per IST day) ─────────────────────────────

_instr_cache: dict = {"day": None, "rows": None}


def _instruments(kite) -> list[dict]:
    """Futures and options rows from NFO and BFO. Refreshed once per IST day."""
    today = today_ist()
    if _instr_cache["day"] == today and _instr_cache["rows"] is not None:
        return _instr_cache["rows"]

    rows = []
    for exch in ("NFO", "BFO"):
        for i in kite.instruments(exch):
            if i.get("instrument_type") in ("FUT", "CE", "PE") and i.get("expiry"):
                rows.append(i)

    _instr_cache.update(day=today, rows=rows)
    logger.info(f"Loaded {len(rows)} NFO/BFO derivative rows for {today}")
    return rows


# ── Expiry calendar ──────────────────────────────────────────────

def add_months(d: date, n: int) -> date:
    m = d.month - 1 + n
    y = d.year + m // 12
    m = m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def expiry_calendar(rows: list[dict], today: date | None = None, months: int = 3) -> dict:
    """
    Group derivative contracts by expiry date for the next `months` months.
    Only expiries on or after today are kept, sorted soonest first.
    """
    today = today or today_ist()
    horizon = add_months(today, months)
    groups: dict[date, dict] = {}

    for r in rows:
        exp_date = r["expiry"]
        if exp_date < today or exp_date > horizon:
            continue
        g = groups.setdefault(exp_date, {"index": {}, "stocks": set(), "contracts": 0})
        g["contracts"] += 1
        name = r["name"]
        if name in INDEX_NAMES:
            c = g["index"].setdefault(name, {"futures": 0, "options": 0})
            c["futures" if r["instrument_type"] == "FUT" else "options"] += 1
        else:
            g["stocks"].add(name)

    out = []
    for exp_date in sorted(groups):
        g = groups[exp_date]
        out.append({
            "expiry": exp_date.isoformat(),
            "weekday": exp_date.strftime("%a"),
            "days_left": (exp_date - today).days,
            "contracts": g["contracts"],
            "index_contracts": [{"name": n, **c} for n, c in sorted(g["index"].items())],
            "stock_count": len(g["stocks"]),
            "stocks": sorted(g["stocks"]),
        })

    return {"as_of": today.isoformat(), "horizon": horizon.isoformat(), "groups": out}


# ── Black-Scholes and implied volatility ─────────────────────────

def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + erf(x / sqrt(2.0)))


def bs_price(spot: float, strike: float, t: float, r: float, sigma: float, is_call: bool) -> float:
    if t <= 0 or sigma <= 0:
        return max(0.0, spot - strike) if is_call else max(0.0, strike - spot)
    vol_t = sigma * sqrt(t)
    d1 = (log(spot / strike) + (r + 0.5 * sigma * sigma) * t) / vol_t
    d2 = d1 - vol_t
    if is_call:
        return spot * _norm_cdf(d1) - strike * exp(-r * t) * _norm_cdf(d2)
    return strike * exp(-r * t) * _norm_cdf(-d2) - spot * _norm_cdf(-d1)


def implied_vol(price: float, spot: float, strike: float, t: float, is_call: bool,
                r: float = RISK_FREE_RATE) -> float | None:
    """Implied volatility in percent, or None if it can't be solved."""
    if not price or price <= 0 or t <= 0 or not spot or not strike:
        return None
    intrinsic = max(0.0, spot - strike) if is_call else max(0.0, strike - spot)
    if price <= intrinsic + 1e-9:
        return None
    lo, hi = 1e-4, 5.0
    if bs_price(spot, strike, t, r, hi, is_call) < price:
        return None
    # If even the lowest volatility prices above the market, the time value is too small to solve.
    # Bisection would then return the floor (0.01%), which is not a real IV.
    if bs_price(spot, strike, t, r, lo, is_call) >= price:
        return None
    for _ in range(80):
        mid = (lo + hi) / 2
        if bs_price(spot, strike, t, r, mid, is_call) < price:
            lo = mid
        else:
            hi = mid
    iv_pct = round((lo + hi) / 2 * 100, 2)
    return iv_pct if iv_pct >= 0.5 else None


# ── Chain metrics ────────────────────────────────────────────────

def pcr(total_call_oi: float, total_put_oi: float) -> float | None:
    """Put-call ratio by open interest: put OI divided by call OI."""
    if not total_call_oi:
        return None
    return round(total_put_oi / total_call_oi, 2)


def max_pain(points: list[tuple[float, float, float]]) -> float | None:
    """
    points: (strike, call_oi, put_oi) for every strike of one expiry.
    Max pain is the strike where total intrinsic payout to option holders at
    expiry is smallest, i.e. where option writers would lose the least.
    """
    best_strike, best_pain = None, None
    for s, _, _ in points:
        pain = sum(c * max(0.0, s - k) + p * max(0.0, k - s) for k, c, p in points)
        if best_pain is None or pain < best_pain:
            best_strike, best_pain = s, pain
    return best_strike


# ── Previous-session OI (for OI change %) ────────────────────────

_prev_oi_cache: dict = {}


def previous_oi(kite, token: int) -> int | None:
    """Open interest at the previous session's close. Cached per token per IST day."""
    today = today_ist()
    key = (token, today)
    if key in _prev_oi_cache:
        return _prev_oi_cache[key]

    candles = kite.historical_data(
        instrument_token=token,
        from_date=today - timedelta(days=7),
        to_date=today,
        interval="day",
        oi=True,
    )
    _time.sleep(0.35)  # stay under Kite's historical-data rate limit
    prev = None
    for c in candles:
        d = c["date"].date() if hasattr(c["date"], "date") else c["date"]
        if d < today:
            prev = c.get("oi")
    _prev_oi_cache[key] = prev
    return prev


# ── ATM IV history and percentile ────────────────────────────────

def _load_iv_history() -> dict:
    try:
        return json.loads(IV_HISTORY_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def record_atm_iv(name: str, iv_pct: float | None) -> None:
    """Store one ATM IV per trading day, only during market hours on weekdays."""
    if iv_pct is None:
        return
    n = now_ist()
    minutes = n.hour * 60 + n.minute
    if n.weekday() >= 5 or not (555 <= minutes <= 930):  # 09:15 to 15:30
        return
    hist = _load_iv_history()
    hist.setdefault(name, {})[today_ist().isoformat()] = iv_pct
    IV_HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    IV_HISTORY_FILE.write_text(json.dumps(hist, indent=1), encoding="utf-8")


def iv_percentile(name: str, iv_pct: float | None) -> dict:
    """Share of past daily ATM IV readings below the current one (last 250 days)."""
    if iv_pct is None:
        return {"percentile": None, "samples": 0}
    vals = sorted(_load_iv_history().get(name, {}).items())[-250:]
    samples = len(vals)
    if samples < IV_MIN_HISTORY:
        return {"percentile": None, "samples": samples, "needed": IV_MIN_HISTORY}
    below = sum(1 for _, v in vals if v < iv_pct)
    return {"percentile": round(below / samples * 100, 1), "samples": samples}


# ── Option chain ─────────────────────────────────────────────────

def _vol_context(name: str, atm_iv: float | None) -> dict | None:
    """Realised vol, IV/RV and an IV percentile (India VIX proxy until ATM history has 20 days)."""
    try:
        from levels import data as ld
        d = ld.index_daily(name) if name in INDEX_NAMES else ld.stock_daily(name)
        vix = ld.vix_daily()
        return tq.vol_context(atm_iv, d["close"].to_numpy() if d is not None else None,
                              _load_iv_history().get(name), vix["close"].to_numpy() if vix is not None else None)
    except Exception as e:
        logger.warning(f"Vol context failed for {name}: {e}")
        return None


def get_spot(kite, name: str) -> float | None:
    """Index spot from SPOT_SYMBOLS; any other name is read as an NSE stock (for stock options)."""
    if name in INDEX_NAMES and name not in SPOT_SYMBOLS:
        return None
    ex, sym = SPOT_SYMBOLS.get(name, ("NSE", name))
    q = kite.quote([f"{ex}:{sym}"])
    return q.get(f"{ex}:{sym}", {}).get("last_price")


def build_chain(kite, name: str, expiry: date, window: int = 12) -> dict:
    """
    Full chain for one underlying and expiry.
    PCR and max pain use every strike. The table shows `window` strikes each side of ATM.
    """
    window = max(3, min(window, 25))
    all_rows = [r for r in _instruments(kite) if r["name"] == name]
    rows = [r for r in all_rows if r["expiry"] == expiry and r["instrument_type"] in ("CE", "PE")]
    if not rows:
        return {"error": f"No {name} options expiring {expiry.isoformat()}"}

    keys = [f'{r["exchange"]}:{r["tradingsymbol"]}' for r in rows]
    quotes: dict = {}
    for i in range(0, len(keys), 400):
        quotes.update(kite.quote(keys[i:i + 400]))

    strikes: dict[float, dict] = {}
    for r, key in zip(rows, keys):
        q = quotes.get(key, {})
        s = strikes.setdefault(r["strike"], {"strike": r["strike"], "call": None, "put": None})
        book = tq.leg_quote(q)
        leg = {
            "token": r["instrument_token"],
            "ltp": q.get("last_price", 0),
            "bid": book["bid"], "ask": book["ask"], "mid": book["mid"],
            "spread_pct": book["spread_pct"], "price_source": book["source"],
            "oi": q.get("oi", 0) or 0,
            "volume": q.get("volume", 0) or 0,
        }
        s["call" if r["instrument_type"] == "CE" else "put"] = leg

    all_strikes = sorted(strikes)
    spot = get_spot(kite, name)
    atm = min(all_strikes, key=lambda k: abs(k - spot)) if spot else all_strikes[len(all_strikes) // 2]

    total_call_oi = sum(s["call"]["oi"] for s in strikes.values() if s["call"])
    total_put_oi = sum(s["put"]["oi"] for s in strikes.values() if s["put"])
    mp = max_pain([
        (k, strikes[k]["call"]["oi"] if strikes[k]["call"] else 0,
            strikes[k]["put"]["oi"] if strikes[k]["put"] else 0)
        for k in all_strikes
    ])

    idx = all_strikes.index(atm)
    win = all_strikes[max(0, idx - window): idx + window + 1]

    exp_dt = datetime.combine(expiry, EXPIRY_TIME, IST)
    t_years = max((exp_dt - now_ist()).total_seconds(), 60) / (365 * 86400)

    table = []
    for k in win:
        row = {"strike": k, "is_atm": k == atm}
        for side in ("call", "put"):
            leg = strikes[k][side]
            if not leg:
                row[side] = None
                continue
            prev = None
            try:
                prev = previous_oi(kite, leg["token"])
            except Exception as e:
                logger.warning(f"Previous OI failed for {k} {side}: {e}")
            change_pct = round((leg["oi"] - prev) / prev * 100, 2) if prev else None
            row[side] = {
                "token": leg["token"],
                "ltp": leg["ltp"],
                "oi": leg["oi"],
                "oi_change_pct": change_pct,
                "volume": leg["volume"],
                "bid": leg["bid"], "ask": leg["ask"], "mid": leg["mid"],
                "spread_pct": leg["spread_pct"], "price_source": leg["price_source"],
                "iv": implied_vol(leg["mid"] or leg["ltp"], spot, k, t_years, side == "call") if spot else None,
            }
        table.append(row)

    atm_row = next((r for r in table if r["is_atm"]), None)
    atm_ivs = [atm_row[s]["iv"] for s in ("call", "put") if atm_row and atm_row[s] and atm_row[s]["iv"]] if atm_row else []
    atm_iv = round(sum(atm_ivs) / len(atm_ivs), 2) if atm_ivs else None

    nearest = min(r["expiry"] for r in all_rows)
    if expiry == nearest:
        record_atm_iv(name, atm_iv)

    spot_vs_mp = None
    if spot and mp:
        spot_vs_mp = {"points": round(spot - mp, 2), "pct": round((spot - mp) / mp * 100, 2)}

    max_call_oi = max((r["call"]["oi"] for r in table if r["call"]), default=1) or 1
    max_put_oi = max((r["put"]["oi"] for r in table if r["put"]), default=1) or 1

    return {
        "type": "option_chain",
        "underlying": name,
        "expiry": expiry.isoformat(),
        "days_left": (expiry - today_ist()).days,
        "as_of": now_ist().strftime("%H:%M:%S"),
        "spot": spot,
        "atm": atm,
        "pcr": pcr(total_call_oi, total_put_oi),
        "total_call_oi": total_call_oi,
        "total_put_oi": total_put_oi,
        "max_pain": mp,
        "spot_vs_max_pain": spot_vs_mp,
        "atm_iv": atm_iv,
        "iv_percentile": iv_percentile(name, atm_iv),
        "vol": _vol_context(name, atm_iv),
        "lot_size": rows[0].get("lot_size"),
        "max_call_oi": max_call_oi,
        "max_put_oi": max_put_oi,
        "rows": table,
    }
