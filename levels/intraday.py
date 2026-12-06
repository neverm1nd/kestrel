"""Minute candles for the indices (data/intraday/<KEY>_1m.csv.gz), downloaded from Kite's historical API.

Kite returns at most 60 days of minute candles per request, so history is fetched in 60-day chunks, newest
first, until Kite returns nothing for several chunks in a row (the start of its archive) or --start is reached.
Re-running fetches only new days, and continues backwards if an earlier run stopped part-way.
Read-only: candles only, never orders.
"""
from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "data" / "intraday"
CHUNK_DAYS = 59
REQUEST_GAP_SEC = 0.4          # under Kite's 3 historical requests per second
EMPTY_CHUNKS_STOP = 3          # this many empty 60-day chunks in a row: the archive has ended
# key -> (exchange, tradingsymbol)
INDICES = {"NIFTY": ("NSE", "NIFTY 50"), "BANKNIFTY": ("NSE", "NIFTY BANK"), "SENSEX": ("BSE", "SENSEX"),
           "FINNIFTY": ("NSE", "NIFTY FIN SERVICE"), "INDIAVIX": ("NSE", "INDIA VIX")}


def path(key: str) -> Path:
    return DIR / f"IDX_{key}_1m.csv.gz"


def _status_file() -> Path:
    return DIR / "status.json"


def _status() -> dict:
    try:
        return json.loads(_status_file().read_text())
    except Exception:
        return {}


def _save_status(s: dict) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    _status_file().write_text(json.dumps(s, indent=1))


def load(key: str) -> pd.DataFrame | None:
    """Minute bars indexed by IST timestamp (naive), columns open/high/low/close."""
    p = path(key)
    if not p.exists():
        return None
    df = pd.read_csv(p, parse_dates=["date"]).set_index("date").sort_index()
    return df[~df.index.duplicated(keep="last")]


def _frame(rows: list) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(columns=["open", "high", "low", "close"])
    df = pd.DataFrame(rows)
    ts = pd.to_datetime(df["date"])
    if ts.dt.tz is not None:
        ts = ts.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    df = df.assign(date=ts).set_index("date")[["open", "high", "low", "close"]].astype(float)
    return df[~df.index.duplicated(keep="last")].sort_index()


def _get(kite, token: int, a: date, b: date, sleep) -> list:
    from core.retry import retry_call
    rows = retry_call(kite.historical_data, token, datetime.combine(a, datetime.min.time()),
                      datetime.combine(b, datetime.max.time().replace(microsecond=0)), "minute")
    sleep(REQUEST_GAP_SEC)
    return rows or []


def update(kite, key: str, token: int, start: date, today: date | None = None, sleep=time.sleep, log=print) -> str:
    today = today or date.today()
    old = load(key)
    st = _status()
    parts = [] if old is None else [old]
    # 1. new days
    if old is not None and len(old):
        a = old.index[-1].date() - timedelta(days=1)
        while a <= today:
            b = min(today, a + timedelta(days=CHUNK_DAYS))
            parts.append(_frame(_get(kite, token, a, b, sleep)))
            a = b + timedelta(days=1)
        back_from = old.index[0].date() - timedelta(days=1)
    else:
        back_from = today
    # 2. older history, newest first, unless an earlier run already reached the start of the archive
    if not st.get(key, {}).get("complete"):
        b, empty, n = back_from, 0, 0
        while b >= start and empty < EMPTY_CHUNKS_STOP:
            a = max(start, b - timedelta(days=CHUNK_DAYS))
            f = _frame(_get(kite, token, a, b, sleep))
            empty = 0 if len(f) else empty + 1
            parts.append(f)
            n += 1
            if n % 10 == 0:
                log(f"  {key}: back to {a}")
            b = a - timedelta(days=1)
        st[key] = {"complete": True, "reason": "start reached" if b < start else "archive ended",
                   "checked": today.isoformat()}
    df = pd.concat([p for p in parts if len(p)]) if any(len(p) for p in parts) else None
    if df is None:
        _save_status(st)
        return "no data returned"
    df = df[~df.index.duplicated(keep="last")].sort_index()
    DIR.mkdir(parents=True, exist_ok=True)
    tmp = path(key).with_suffix(".tmp")
    df.reset_index().to_csv(tmp, index=False, compression="gzip", date_format="%Y-%m-%d %H:%M:%S")
    tmp.replace(path(key))
    _save_status(st)
    return f"ok: {len(df)} bars, {df.index[0].date()} to {df.index[-1].date()}"
