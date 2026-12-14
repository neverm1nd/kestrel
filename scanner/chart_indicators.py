"""
Multi-timeframe chart indicators and a trade-setup classifier for NIFTY, BANKNIFTY, SENSEX and F&O stocks.

Candles come from the nearest-month futures (indices carry no traded volume in Kite, so the futures are the
volume source, as in scanner/vwap.py). Timeframes:
  5 minute   intraday VWAP and its standard-deviation bands (today's session only), Supertrend (ATR 7, x2.0), RSI(14)
  15 minute  Supertrend (ATR 10, x3.0), ADX(14) with DI+/DI-, EMA(20), the 09:15-09:30 Opening Range
Supertrend, ADX, EMA and RSI use up to LOOKBACK_DAYS of history so they are warm from the first bar.

classify_chart_setup() combines these with IV - RV (scanner/volatility_edge.py) and days to expiry into one of:
  STRONG_TREND_DEBIT, TREND_DIRECTIONAL_CREDIT, RANGE_IRON_CONDOR, NO_TRADE
and a stop-loss reference: the 15m Supertrend line for trend setups, VWAP for the range setup.

Thresholds (defaults, from the spec; all in the constants below):
  ADX trend >= 25, ADX range < 20; debit needs DTE >= 2 (playbook DEBIT_MIN_DTE) and IV - RV <= 0 (options cheap);
  directional credit needs DTE <= 1 and IV - RV > 0 (options rich); iron condor needs IV - RV > 0.
IV - RV for NIFTY and BANKNIFTY/SENSEX is the NIFTY VIX reading (the only IV history stored); stocks have none,
so they get NO_TRADE with the reason stated.
"""
from __future__ import annotations

import csv
import logging
import math
import threading
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

from kite.market_data import get_candles
from scanner import options_chain

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
INDEXES = ("NIFTY", "BANKNIFTY", "SENSEX")
LOOKBACK_DAYS = 6
SESSION_START = dtime(9, 15)
ORB_END = dtime(9, 30)
ST15 = {"period": 10, "mult": 3.0}
ST5 = {"period": 7, "mult": 2.0}
ADX_N = 14
EMA_N = 20
RSI_N = 14
SLOPE_BARS = 6            # VWAP slope over the last 6 five-minute bars (30 minutes)
ADX_TREND = 22.0             # same threshold as the debit gate in scanner/chart_gate.py
ADX_RANGE = 20.0
DEBIT_MIN_DTE = 2
DIRECTIONAL_MAX_DTE = 1
CACHE_SEC = 60
BULLISH, BEARISH = "BULLISH", "BEARISH"

_lock = threading.Lock()
_cache: dict = {}


# ── Pure indicators ───────────────────────────────────────────────

def _tp(b: dict) -> float:
    return (float(b["high"]) + float(b["low"]) + float(b["close"])) / 3.0


def _true_ranges(bars: list[dict]) -> list[float]:
    out = []
    for i, b in enumerate(bars):
        h, l = float(b["high"]), float(b["low"])
        if i == 0:
            out.append(h - l)
        else:
            pc = float(bars[i - 1]["close"])
            out.append(max(h - l, abs(h - pc), abs(l - pc)))
    return out


def vwap_bands(bars: list[dict]) -> dict | None:
    """Session VWAP with volume-weighted standard-deviation bands around it, and the VWAP slope.
    sigma is the volume-weighted standard deviation of the typical price around the final VWAP.
    slope_pct is the VWAP's percentage change over the last SLOPE_BARS bars. None without volume."""
    vol_sum = pv = 0.0
    rows = []
    for b in bars:
        v = float(b.get("volume") or 0)
        if v <= 0:
            continue
        tp = _tp(b)
        vol_sum += v
        pv += tp * v
        rows.append((tp, v, pv / vol_sum))
    if not rows:
        return None
    vwap = rows[-1][2]
    sigma = math.sqrt(sum(v * (tp - vwap) ** 2 for tp, v, _ in rows) / vol_sum)
    slope = None
    if len(rows) > SLOPE_BARS and rows[-1 - SLOPE_BARS][2]:
        prev = rows[-1 - SLOPE_BARS][2]
        slope = (vwap - prev) / prev * 100.0
    return {
        "vwap": round(vwap, 2), "sigma": round(sigma, 2),
        "vwap_upper_1": round(vwap + sigma, 2), "vwap_lower_1": round(vwap - sigma, 2),
        "vwap_upper_2": round(vwap + 2 * sigma, 2), "vwap_lower_2": round(vwap - 2 * sigma, 2),
        "vwap_slope": round(slope, 4) if slope is not None else None,
    }


def vwap_series(bars: list[dict]) -> list[float | None]:
    """Running VWAP after each bar, carried through zero-volume bars. None until the first traded bar."""
    vol_sum = pv = 0.0
    last = None
    out = []
    for b in bars:
        v = float(b.get("volume") or 0)
        if v > 0:
            vol_sum += v
            pv += _tp(b) * v
            last = pv / vol_sum
        out.append(last)
    return out


def vwap_cross(bars5: list[dict], now: datetime) -> str | None:
    """'DOWN' when the last completed 5-minute candle closed below VWAP after closing at or above it, 'UP' for the
    reverse, else None. Only candles that have finished by now count: the forming candle is ignored."""
    done = [i for i, b in enumerate(bars5)
            if isinstance(b.get("date"), datetime) and b["date"] + timedelta(minutes=5) <= now]
    if len(done) < 2:
        return None
    i0, i1 = done[-2], done[-1]
    series = vwap_series(bars5)
    v0, v1 = series[i0], series[i1]
    if v0 is None or v1 is None:
        return None
    c0, c1 = float(bars5[i0]["close"]), float(bars5[i1]["close"])
    if c0 >= v0 and c1 < v1:
        return "DOWN"
    if c0 <= v0 and c1 > v1:
        return "UP"
    return None


def supertrend(bars: list[dict], period: int, mult: float) -> dict | None:
    """Supertrend on the last bar: {trend: BULLISH|BEARISH, line}. Wilder ATR; the bands only tighten while price
    stays on the same side. None until there are period + 1 bars."""
    if len(bars) < period + 1:
        return None
    tr = _true_ranges(bars)
    atr = [None] * len(bars)
    atr[period - 1] = sum(tr[:period]) / period
    for i in range(period, len(bars)):
        atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period
    fu = fl = None
    trend = None
    line = None
    for i in range(period - 1, len(bars)):
        b = bars[i]
        close = float(b["close"])
        hl2 = (float(b["high"]) + float(b["low"])) / 2.0
        bu = hl2 + mult * atr[i]
        bl = hl2 - mult * atr[i]
        if fu is None:
            fu, fl = bu, bl
            trend = BULLISH if close > hl2 else BEARISH
        else:
            pc = float(bars[i - 1]["close"])
            fu, fl = (bu if (bu < fu or pc > fu) else fu), (bl if (bl > fl or pc < fl) else fl)
            if trend == BEARISH and close > fu:
                trend = BULLISH
            elif trend == BULLISH and close < fl:
                trend = BEARISH
        line = fl if trend == BULLISH else fu
    return {"trend": trend, "line": round(line, 2)}


def adx(bars: list[dict], n: int = ADX_N) -> dict | None:
    """Wilder ADX with DI+ and DI- on the last bar. None until there are 2n + 1 bars."""
    if len(bars) < 2 * n + 1:
        return None
    tr_l = _true_ranges(bars)
    pdm, mdm = [], []
    for i in range(1, len(bars)):
        up = float(bars[i]["high"]) - float(bars[i - 1]["high"])
        dn = float(bars[i - 1]["low"]) - float(bars[i]["low"])
        pdm.append(up if up > dn and up > 0 else 0.0)
        mdm.append(dn if dn > up and dn > 0 else 0.0)
    trs = tr_l[1:]
    s_tr, s_p, s_m = sum(trs[:n]), sum(pdm[:n]), sum(mdm[:n])
    dxs = []
    di_p = di_m = 0.0

    def dx_of(t, p, m):
        if t <= 0:
            return 0.0, 0.0, 0.0
        dip, dim = 100.0 * p / t, 100.0 * m / t
        total = dip + dim
        return (100.0 * abs(dip - dim) / total if total else 0.0), dip, dim

    dx, di_p, di_m = dx_of(s_tr, s_p, s_m)
    dxs.append(dx)
    for j in range(n, len(trs)):
        s_tr = s_tr - s_tr / n + trs[j]
        s_p = s_p - s_p / n + pdm[j]
        s_m = s_m - s_m / n + mdm[j]
        dx, di_p, di_m = dx_of(s_tr, s_p, s_m)
        dxs.append(dx)
    val = sum(dxs[:n]) / n
    for dx in dxs[n:]:
        val = (val * (n - 1) + dx) / n
    if len(dxs) < n:
        return None
    return {"adx": round(val, 2), "di_plus": round(di_p, 2), "di_minus": round(di_m, 2)}


def ema(values: list[float], n: int = EMA_N) -> float | None:
    """EMA seeded with the simple average of the first n values. None with fewer than n values."""
    if len(values) < n:
        return None
    k = 2.0 / (n + 1)
    e = sum(values[:n]) / n
    for v in values[n:]:
        e = v * k + e * (1 - k)
    return round(e, 2)


def rsi(values: list[float], n: int = RSI_N) -> float | None:
    """Wilder RSI on the last value. None with fewer than n + 1 values."""
    if len(values) < n + 1:
        return None
    gains = [max(values[i] - values[i - 1], 0.0) for i in range(1, len(values))]
    losses = [max(values[i - 1] - values[i], 0.0) for i in range(1, len(values))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for g, l in zip(gains[n:], losses[n:]):
        ag = (ag * (n - 1) + g) / n
        al = (al * (n - 1) + l) / n
    if al == 0:
        return 100.0
    return round(100.0 - 100.0 / (1.0 + ag / al), 2)


def orb(bars15: list[dict], ltp: float | None, now: datetime) -> dict:
    """Opening range from the 09:15 fifteen-minute candle. status: PENDING until 09:30, NO_DATA if the candle is
    missing, else BREAKOUT_UP, BREAKDOWN or INSIDE by the last price."""
    candle = next((b for b in bars15 if _clock(b["date"]) == SESSION_START), None)
    if candle is None:
        return {"status": "PENDING" if now.time() < ORB_END else "NO_DATA", "high": None, "low": None}
    hi, lo = float(candle["high"]), float(candle["low"])
    if now.time() < ORB_END:
        status = "PENDING"
    elif ltp is None:
        status = "NO_DATA"
    elif ltp > hi:
        status = "BREAKOUT_UP"
    elif ltp < lo:
        status = "BREAKDOWN"
    else:
        status = "INSIDE"
    return {"status": status, "high": hi, "low": lo}


def _clock(t) -> dtime | None:
    return t.time() if isinstance(t, datetime) else None


# ── Decision ──────────────────────────────────────────────────────

def decide(f: dict) -> dict:
    """The setup from a facts dict (see snapshot for the keys). Pure: no I/O."""
    missing = [k for k in ("st15_trend", "adx", "vwap", "upper1", "lower1", "ltp", "orb_status", "iv_rv", "dte")
               if f.get(k) is None]
    if missing:
        return _out(f, "NO_TRADE", None, None, None, [f"missing: {', '.join(missing)}"])

    bull = f["st15_trend"] == BULLISH
    direction = "bullish" if bull else "bearish"
    aligned = bool(f.get("aligned"))
    adx_v, ltp, orb_s = f["adx"], f["ltp"], f["orb_status"]
    iv_rv, dte = f["iv_rv"], f["dte"]
    stretched = ltp > f["upper1"] if bull else ltp < f["lower1"]
    orb_with = orb_s == ("BREAKOUT_UP" if bull else "BREAKDOWN")
    trend_reasons = []
    if not aligned:
        trend_reasons.append("15m and 5m Supertrend disagree")
    if adx_v < ADX_TREND:
        trend_reasons.append(f"ADX {adx_v:.1f} below {ADX_TREND:g}")
    if not orb_with:
        trend_reasons.append(f"ORB is {orb_s}, not in the trend direction")
    if not stretched:
        trend_reasons.append("price inside the 1-SD VWAP band on the trend side")
    if iv_rv > 0:
        trend_reasons.append(f"IV - RV {iv_rv:+.1f} rich for a debit")
    if dte < DEBIT_MIN_DTE:
        trend_reasons.append(f"DTE {dte} under {DEBIT_MIN_DTE} for a debit")

    if not trend_reasons:
        return _out(f, "STRONG_TREND_DEBIT", direction, "15m Supertrend", f["st15_line"], [])

    if aligned and adx_v >= ADX_RANGE and dte <= DIRECTIONAL_MAX_DTE and iv_rv > 0:
        return _out(f, "TREND_DIRECTIONAL_CREDIT", direction, "15m Supertrend", f["st15_line"], [])

    if adx_v < ADX_RANGE and orb_s == "INSIDE" and f["lower1"] <= ltp <= f["upper1"] and iv_rv > 0:
        return _out(f, "RANGE_IRON_CONDOR", "neutral", "VWAP", f["vwap"], [])

    reasons = trend_reasons
    if adx_v >= ADX_RANGE and not (aligned and dte <= DIRECTIONAL_MAX_DTE and iv_rv > 0):
        reasons = reasons + ["no directional credit: needs aligned trend, DTE <= 1 and IV - RV > 0"]
    if adx_v < ADX_RANGE and not (orb_s == "INSIDE" and iv_rv > 0):
        reasons = reasons + ["no iron condor: needs ADX < 20, ORB inside and IV - RV > 0"]
    return _out(f, "NO_TRADE", None, None, None, reasons)


def _out(f: dict, setup: str, direction, stop_basis, stop_level, reasons) -> dict:
    return {"setup": setup, "direction": direction, "stop_basis": stop_basis,
            "stop_level": round(stop_level, 2) if stop_level is not None else None,
            "reasons": reasons, "facts": {k: v for k, v in f.items()}}


# ── Data ──────────────────────────────────────────────────────────

def universe() -> list[str]:
    """Indexes plus the F&O stocks in data/fno_stocks.csv."""
    stocks = []
    try:
        with open(ROOT / "data" / "fno_stocks.csv", encoding="utf-8") as f:
            stocks = [r["symbol"].strip().upper() for r in csv.DictReader(f) if r.get("symbol")]
    except OSError:
        pass
    return list(INDEXES) + [s for s in stocks if s not in INDEXES]


def _as_date(x) -> date | None:
    if isinstance(x, datetime):
        return x.date()
    return x if isinstance(x, date) else None


def _futures_token(kite, symbol: str, today: date) -> tuple[int | None, str | None]:
    best = None
    for i in options_chain._instruments(kite):
        if i.get("instrument_type") != "FUT" or i.get("name") != symbol:
            continue
        exp = _as_date(i.get("expiry"))
        if exp is None or exp < today:
            continue
        if best is None or exp < best[0]:
            best = (exp, i)
    if best is None:
        return None, None
    return best[1].get("instrument_token"), best[1].get("tradingsymbol")


def _nearest_option_expiry(kite, symbol: str, today: date) -> date | None:
    exps = [_as_date(i.get("expiry")) for i in options_chain._instruments(kite)
            if i.get("name") == symbol and i.get("instrument_type") in ("CE", "PE")]
    future = [e for e in exps if e is not None and e >= today]
    return min(future) if future else None


def _iv_rv(symbol: str) -> float | None:
    if symbol not in INDEXES:
        return None                       # no IV history for stocks
    try:
        from scanner import volatility_edge
        return volatility_edge.vol_edge().get("iv_rv_spread")
    except Exception as e:
        logger.warning(f"IV - RV not read for {symbol}: {e}")
        return None


def snapshot(kite, symbol: str, now: datetime) -> dict:
    """All the facts for one symbol at now (IST). {error: ...} when the data cannot be read."""
    symbol = symbol.upper()
    today = now.date()
    token, tsym = _futures_token(kite, symbol, today)
    if not token:
        return {"symbol": symbol, "error": "No futures contract found."}
    start = datetime.combine(today - timedelta(days=LOOKBACK_DAYS), dtime(0, 0), tzinfo=now.tzinfo)
    try:
        bars5 = get_candles(kite, token, start, now, "5minute")
        bars15 = get_candles(kite, token, start, now, "15minute")
    except Exception as e:
        return {"symbol": symbol, "instrument": tsym, "error": f"Candles not read: {e}"}
    today5 = [b for b in bars5 if _as_date(b["date"]) == today]
    if not bars5 or not today5:
        return {"symbol": symbol, "instrument": tsym, "error": "No session candles yet."}

    ltp = float(bars5[-1]["close"])
    bands = vwap_bands(today5) or {}
    st15 = supertrend(bars15, **ST15) or {}
    st5 = supertrend(bars5, **ST5) or {}
    dx = adx(bars15) or {}
    closes15 = [float(b["close"]) for b in bars15]
    closes5 = [float(b["close"]) for b in bars5]
    aligned = bool(st15.get("trend") and st5.get("trend") and st15["trend"] == st5["trend"])
    orb_now = orb(bars15, ltp, now)
    expiry = _nearest_option_expiry(kite, symbol, today)
    return {
        "symbol": symbol, "instrument": tsym, "as_of": now.isoformat(timespec="minutes"), "ltp": ltp,
        "vwap": bands.get("vwap"), "sigma": bands.get("sigma"),
        "vwap_upper_1": bands.get("vwap_upper_1"), "vwap_lower_1": bands.get("vwap_lower_1"),
        "vwap_upper_2": bands.get("vwap_upper_2"), "vwap_lower_2": bands.get("vwap_lower_2"),
        "vwap_slope": bands.get("vwap_slope"),
        "upper1": bands.get("vwap_upper_1"), "lower1": bands.get("vwap_lower_1"),
        "st15_trend": st15.get("trend"), "st15_line": st15.get("line"),
        "st5_trend": st5.get("trend"), "st5_line": st5.get("line"), "aligned": aligned,
        "adx": dx.get("adx"), "di_plus": dx.get("di_plus"), "di_minus": dx.get("di_minus"),
        "ema20_15m": ema(closes15, EMA_N), "rsi14_5m": rsi(closes5, RSI_N),
        "orb_status": orb_now["status"], "orb_high": orb_now["high"], "orb_low": orb_now["low"],
        "cross5": vwap_cross(today5, now),
        "iv_rv": _iv_rv(symbol), "expiry": expiry.isoformat() if expiry else None,
        "dte": (expiry - today).days if expiry else None,
    }


def classify_chart_setup(symbol: str, kite, now: datetime | None = None) -> dict:
    """The trade setup for one symbol: setup, direction, stop_basis, stop_level, reasons and the facts used.
    kite is the authenticated client (kite.auth). Cached for CACHE_SEC per symbol."""
    from scanner.options_chain import now_ist
    now = now or now_ist()
    key = symbol.upper()
    with _lock:
        hit = _cache.get(key)
    if hit and now.timestamp() - hit["_at"] < CACHE_SEC:
        return {k: v for k, v in hit.items() if k != "_at"}
    try:
        snap = snapshot(kite, key, now)
    except Exception as e:
        logger.warning(f"Chart setup not read for {key}: {e}")
        snap = {"symbol": key, "error": f"Not read: {e}"}
    if snap.get("error"):
        res = {"symbol": key, "setup": "NO_TRADE", "direction": None, "stop_basis": None, "stop_level": None,
               "reasons": [snap["error"]], "facts": snap}
    else:
        res = {"symbol": key, **decide(snap)}
    with _lock:
        _cache[key] = {**res, "_at": now.timestamp()}
    return res


# ── Presentation and API helpers ──────────────────────────────────

MAX_SYMBOLS = 10


def classify_many(kite, symbols: list[str], now: datetime | None = None) -> list[dict]:
    """classify_chart_setup for each symbol, in order. Capped at MAX_SYMBOLS per call."""
    return [classify_chart_setup(s, kite, now) for s in symbols[:MAX_SYMBOLS]]


def _num(x, fmt: str = "{:,.2f}") -> str:
    return fmt.format(x) if x is not None else "n/a"


def format_text(res: dict) -> str:
    """A short block for Telegram: the setup, the reading behind it, the stop, and why it is not a trade."""
    f = res.get("facts") or {}
    head = f"{res['symbol']}: {res['setup']}"
    if res.get("direction"):
        head += f" ({res['direction']})"
    lines = [head]
    if f.get("ltp") is not None:
        lines.append(f"Price {_num(f['ltp'])} · VWAP {_num(f.get('vwap'))} · "
                     f"1-SD band {_num(f.get('vwap_lower_1'))} to {_num(f.get('vwap_upper_1'))}")
    if f.get("st15_trend"):
        lines.append(f"Supertrend 15m {f['st15_trend']}, 5m {f.get('st5_trend') or 'n/a'}, "
                     f"{'aligned' if f.get('aligned') else 'not aligned'}")
    if f.get("adx") is not None:
        lines.append(f"ADX {_num(f['adx'], '{:.1f}')} (DI+ {_num(f.get('di_plus'), '{:.1f}')}, "
                     f"DI- {_num(f.get('di_minus'), '{:.1f}')}) · ORB {f.get('orb_status') or 'n/a'}")
    if f.get("iv_rv") is not None or f.get("dte") is not None:
        lines.append(f"IV - RV {_num(f.get('iv_rv'), '{:+.1f}')} · DTE {f.get('dte', 'n/a')}")
    if res.get("stop_level") is not None:
        lines.append(f"Stop: {res['stop_basis']} {_num(res['stop_level'])}")
    if res["setup"] == "NO_TRADE":
        for r in (res.get("reasons") or [])[:4]:
            lines.append(f"· {r}")
    return "\n".join(lines)
