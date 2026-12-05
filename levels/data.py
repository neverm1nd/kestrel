"""
Daily history from the Kite historical API, cached in data/ohlc/.

- Stocks: NSE equity daily candles.
- Indices: price from the spot index, volume from the continuous front-month future, since spot
  index volume is empty. Levels therefore come from spot, so futures basis does not move them.
- INDIA VIX for the volatility regime breakdown in the backtest.

Read-only: it downloads candles and never places orders. First run is slow (about 450 requests at
3 per second); later runs fetch only recent days.
"""
from __future__ import annotations

import csv
import logging
import re
import time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from levels.core import clean_daily

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent
OHLC_DIR = ROOT / "data" / "ohlc"
FNO_FILE = ROOT / "data" / "fno_stocks.csv"
MEMBERSHIP_FILE = ROOT / "data" / "fno_membership.csv"
CHUNK_DAYS = 1900          # Kite allows up to 2000 days of daily candles per request
REQUEST_GAP_SEC = 0.35     # stays under 3 historical requests per second

# name -> (spot exchange, spot tradingsymbol, futures exchange)
INDICES = {
    "NIFTY": ("NSE", "NIFTY 50", "NFO"),
    "BANKNIFTY": ("NSE", "NIFTY BANK", "NFO"),
    "FINNIFTY": ("NSE", "NIFTY FIN SERVICE", "NFO"),
    "MIDCPNIFTY": ("NSE", "NIFTY MID SELECT", "NFO"),
    "NIFTYNXT50": ("NSE", "NIFTY NEXT 50", "NFO"),
    "SENSEX": ("BSE", "SENSEX", "BFO"),
}
VIX = ("NSE", "INDIA VIX")


def safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_")


def cache_path(key: str) -> Path:
    return OHLC_DIR / f"{safe(key)}.csv"


def read_cache(key: str) -> pd.DataFrame | None:
    path = cache_path(key)
    if not path.exists():
        return None
    df = pd.read_csv(path, parse_dates=["date"])
    return clean_daily(df) if len(df) else None


def write_cache(key: str, df: pd.DataFrame) -> None:
    OHLC_DIR.mkdir(parents=True, exist_ok=True)
    out = df.copy()
    out.index.name = "date"
    out.reset_index().to_csv(cache_path(key), index=False, date_format="%Y-%m-%d")


def load_universe() -> list[str]:
    with open(FNO_FILE, encoding="utf-8") as f:
        return [r["symbol"].strip().upper() for r in csv.DictReader(f) if r.get("symbol", "").strip()]


def load_membership() -> pd.DataFrame | None:
    """Optional point-in-time F&O membership: symbol,from,to. Without it the backtest is optimistic."""
    if not MEMBERSHIP_FILE.exists():
        return None
    m = pd.read_csv(MEMBERSHIP_FILE)
    m["symbol"] = m["symbol"].astype(str).str.upper()
    m["from"] = pd.to_datetime(m["from"])
    m["to"] = pd.to_datetime(m["to"]).fillna(pd.Timestamp("2100-01-01"))
    return m


def stock_daily(symbol: str) -> pd.DataFrame | None:
    return read_cache(f"EQ_{symbol}")


def index_daily(name: str) -> pd.DataFrame | None:
    """Spot prices with futures volume. Missing futures days stay empty, not zero."""
    spot = read_cache(f"IDX_{name}")
    if spot is None:
        return None
    fut = read_cache(f"FUT_{name}")
    spot = spot.copy()
    spot["volume"] = fut["volume"].reindex(spot.index) if fut is not None else float("nan")
    return spot


def vix_daily() -> pd.DataFrame | None:
    return read_cache("IDX_INDIAVIX")


class KiteHistory:
    def __init__(self, kite, years: int = 10, sleep=time.sleep):
        self.kite, self.years, self.sleep = kite, years, sleep
        self._inst: dict[str, list] = {}

    def _instruments(self, exchange: str) -> list:
        if exchange not in self._inst:
            self._inst[exchange] = self.kite.instruments(exchange)
        return self._inst[exchange]

    def equity_token(self, symbol: str) -> int | None:
        for r in self._instruments("NSE"):
            if r.get("tradingsymbol") == symbol and r.get("segment") == "NSE" and r.get("instrument_type") == "EQ":
                return r["instrument_token"]
        return None

    def index_token(self, exchange: str, tradingsymbol: str) -> int | None:
        for r in self._instruments(exchange):
            if r.get("tradingsymbol") == tradingsymbol and r.get("segment") == "INDICES":
                return r["instrument_token"]
        return None

    def front_future_token(self, name: str, exchange: str) -> int | None:
        today = date.today()
        futs = [r for r in self._instruments(exchange)
                if r.get("name") == name and r.get("instrument_type") == "FUT" and r.get("expiry")
                and r["expiry"] >= today]
        return min(futs, key=lambda r: r["expiry"])["instrument_token"] if futs else None

    def _fetch(self, token: int, start: date, end: date, continuous: bool = False) -> pd.DataFrame:
        from core.retry import retry_call
        rows, cur = [], start
        while cur <= end:
            stop = min(end, cur + timedelta(days=CHUNK_DAYS))
            rows += retry_call(self.kite.historical_data, token, cur, stop, "day", continuous=continuous)
            self.sleep(REQUEST_GAP_SEC)
            cur = stop + timedelta(days=1)
        if not rows:
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        return clean_daily(pd.DataFrame(rows))

    def update(self, key: str, token: int | None, continuous: bool = False, refresh: bool = False) -> str:
        """Fetch new days into the cache. Returns 'ok', 'cached' or a reason it was skipped."""
        if token is None:
            return "no instrument token"
        end = date.today()
        old = None if refresh else read_cache(key)
        if old is not None and len(old):
            start = (old.index[-1] - pd.Timedelta(days=10)).date()
        else:
            start = end - timedelta(days=365 * self.years + 30)
        new = self._fetch(token, start, end, continuous=continuous)
        if old is not None and len(old):
            new = pd.concat([old[old.index < pd.Timestamp(start)], new])
            new = new[~new.index.duplicated(keep="last")].sort_index()
        if new is None or not len(new):
            return "no data returned"
        write_cache(key, new)
        return "ok"

    def update_all(self, symbols: list[str], refresh: bool = False, log=print) -> dict:
        status = {}
        jobs = [("IDX_INDIAVIX", self.index_token(*VIX), False)]
        for name, (sx, sts, fx) in INDICES.items():
            jobs.append((f"IDX_{name}", self.index_token(sx, sts), False))
            if fx == "BFO":
                status[f"FUT_{name}"] = "skipped: Kite has no continuous BSE futures data; volume left blank"
            else:
                jobs.append((f"FUT_{name}", self.front_future_token(name, fx), True))
        for s in symbols:
            jobs.append((f"EQ_{s}", self.equity_token(s), False))
        for n, (key, token, cont) in enumerate(jobs, 1):
            try:
                status[key] = self.update(key, token, continuous=cont, refresh=refresh)
            except Exception as e:
                status[key] = f"failed: {e}"
            if n % 25 == 0:
                log(f"  fetched {n}/{len(jobs)}")
        return status
