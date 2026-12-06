"""
Market context data for the probability model, downloaded on your PC.

Global indices (daily): S&P 500, Nasdaq Composite, Nikkei 225, Hang Seng, from stooq.com
(yfinance is used instead if stooq fails and yfinance is installed). Stored in data/macro/global_<name>.csv.

NSE participant-wise open interest (daily since 2016): long and short contracts held by FII, DII,
Pro and Client in index futures, index options and stock futures. This is the FII positioning
measure. NSE publishes it each evening, so a day's file is used only from the next session.
Stored in data/macro/participant_oi.csv, tracked in participant_status.csv.

Daily FII/DII cash flows have no clean free archive, so the model uses FII derivatives positioning;
the live cash-flow figures stay on the dashboard.
"""
from __future__ import annotations

import csv
import io
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

from levels.nse_fo import HEADERS, _get

ROOT = Path(__file__).resolve().parent.parent
MACRO_DIR = ROOT / "data" / "macro"
PART_FILE = MACRO_DIR / "participant_oi.csv"
PART_STATUS = MACRO_DIR / "participant_status.csv"
GLOBAL = {"SP500": ("^spx", "^GSPC"), "NASDAQ": ("^ndq", "^IXIC"), "NIKKEI": ("^nkx", "^N225"),
          "HANGSENG": ("^hsi", "^HSI")}
STOOQ_URL = "https://stooq.com/q/d/l/?s={sym}&i=d"
PART_URLS = ["https://nsearchives.nseindia.com/content/nsccl/fao_participant_oi_{d}.csv",
             "https://archives.nseindia.com/content/nsccl/fao_participant_oi_{d}.csv"]
PART_FIELDS = ["date", "client_type", "fut_idx_long", "fut_idx_short", "fut_stk_long", "fut_stk_short",
               "opt_idx_call_long", "opt_idx_put_long", "opt_idx_call_short", "opt_idx_put_short"]
_COLS = {"future index long": "fut_idx_long", "future index short": "fut_idx_short",
         "future stock long": "fut_stk_long", "future stock short": "fut_stk_short",
         "option index call long": "opt_idx_call_long", "option index put long": "opt_idx_put_long",
         "option index call short": "opt_idx_call_short", "option index put short": "opt_idx_put_short"}


# ── Global indices ──────────────────────────────────────────────

def parse_stooq(text: str) -> list:
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        try:
            rows.append({"date": r["Date"], "open": float(r["Open"]), "high": float(r["High"]),
                         "low": float(r["Low"]), "close": float(r["Close"])})
        except (KeyError, ValueError, TypeError):
            continue
    return rows


def _fetch_stooq(sym: str) -> list:
    req = urllib.request.Request(STOOQ_URL.format(sym=sym), headers={"User-Agent": HEADERS["User-Agent"]})
    with urllib.request.urlopen(req, timeout=30) as r:
        return parse_stooq(r.read().decode("utf-8", errors="replace"))


YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{t}?period1={p1}&period2={p2}&interval=1d"


def _fetch_yahoo(ticker: str, start: str = "2010-01-01") -> list:
    """Daily history from Yahoo's chart endpoint (no extra package). Dates are the exchange's own."""
    import json as _json
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    p1 = int(_dt.fromisoformat(start).replace(tzinfo=_tz.utc).timestamp())
    p2 = int(time.time()) + 86400
    url = YAHOO_CHART.format(t=urllib.parse.quote(ticker), p1=p1, p2=p2)
    req = urllib.request.Request(url, headers={"User-Agent": HEADERS["User-Agent"]})
    with urllib.request.urlopen(req, timeout=30) as r:
        res = _json.loads(r.read())["chart"]["result"][0]
    off = int(res["meta"].get("gmtoffset") or 0)
    q = res["indicators"]["quote"][0]
    rows = []
    for i, ts in enumerate(res.get("timestamp") or []):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if None in (o, h, l, c):
            continue
        d = (_dt.fromtimestamp(ts, _tz.utc) + _td(seconds=off)).date().isoformat()
        rows.append({"date": d, "open": float(o), "high": float(h), "low": float(l), "close": float(c)})
    return rows


def _fetch_yf(ticker: str) -> list:
    import yfinance as yf  # optional
    df = yf.Ticker(ticker).history(period="max", auto_adjust=False)
    return [{"date": d.date().isoformat(), "open": float(r.Open), "high": float(r.High), "low": float(r.Low),
             "close": float(r.Close)} for d, r in df.iterrows()]


def fetch_global(log=print) -> dict:
    MACRO_DIR.mkdir(parents=True, exist_ok=True)
    status = {}
    for name, (stooq_sym, yf_ticker) in GLOBAL.items():
        rows, err = [], ""
        try:
            rows = _fetch_stooq(stooq_sym)
        except Exception as e:
            err = f"stooq: {e}"
        if len(rows) < 100:
            try:
                rows = _fetch_yahoo(yf_ticker)
            except Exception as e:
                err += f"; yahoo: {e}"
        if len(rows) < 100:
            try:
                rows = _fetch_yf(yf_ticker)
            except Exception as e:
                err += f"; yfinance: {e}"
        if len(rows) >= 100:
            with open(MACRO_DIR / f"global_{name}.csv", "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=["date", "open", "high", "low", "close"])
                w.writeheader()
                w.writerows(rows)
            status[name] = f"ok ({len(rows)} days to {rows[-1]['date']})"
        else:
            status[name] = "failed: " + (err or "too little data")
        log(f"  {name}: {status[name]}")
    return status


def load_global(name: str):
    import pandas as pd
    path = MACRO_DIR / f"global_{name}.csv"
    if not path.exists():
        return None
    df = pd.read_csv(path, parse_dates=["date"]).drop_duplicates("date").sort_values("date").set_index("date")
    return df


# ── NSE participant-wise OI ─────────────────────────────────────

def parse_participant(text: str, day: date) -> list:
    lines = [l for l in text.splitlines() if l.strip()]
    start = next((i for i, l in enumerate(lines) if "client type" in l.lower()), None)
    if start is None:
        return []
    reader = csv.reader(lines[start:])
    header = [h.replace("\t", " ").strip().lower() for h in next(reader)]
    idx = {_COLS[h]: i for i, h in enumerate(header) if h in _COLS}
    out = []
    for r in reader:
        if not r or not r[0].strip():
            continue
        ct = r[0].replace("\t", " ").strip().upper()
        if ct not in ("CLIENT", "DII", "FII", "PRO", "TOTAL"):
            continue
        row = {"date": day.isoformat(), "client_type": ct}
        for key in PART_FIELDS[2:]:
            try:
                row[key] = float(r[idx[key]].replace(",", "").strip()) if key in idx else ""
            except (ValueError, IndexError):
                row[key] = ""
        out.append(row)
    return out


def fetch_participant_day(day: date) -> tuple[list, str]:
    d = day.strftime("%d%m%Y")
    for url in PART_URLS:
        data = _get(url.format(d=d))
        if data is None:
            continue
        rows = parse_participant(data.decode("utf-8", errors="replace"), day)
        if rows:
            return rows, "ok"
    return [], "holiday"


def _status() -> dict:
    if not PART_STATUS.exists():
        return {}
    with open(PART_STATUS, newline="", encoding="utf-8") as f:
        return {r["date"]: r["status"] for r in csv.DictReader(f)}


def _append(path: Path, fields: list, rows: list) -> None:
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerows(rows)


def fetch_participant(start: date, end: date, sleep_sec: float = 0.3, log=print, sleep=time.sleep,
                      fetch=None) -> dict:
    """Resumable daily download of participant-wise OI."""
    fetch = fetch or fetch_participant_day
    MACRO_DIR.mkdir(parents=True, exist_ok=True)
    done = _status()
    days = [start + timedelta(days=k) for k in range((end - start).days + 1)]
    todo = [d for d in days if d.weekday() < 5 and done.get(d.isoformat()) not in ("ok", "holiday")]
    counts = {"ok": 0, "holiday": 0, "error": 0}
    log(f"Participant OI: {len(todo)} days to fetch")
    blocked = 0
    for n, d in enumerate(todo, 1):
        try:
            rows, status = fetch(d)
            blocked = 0
        except Exception as e:
            rows, status = [], "error"
            blocked += 1
            sleep(30 if ("403" in str(e) or "429" in str(e)) else 3)
        if status == "ok":
            _append(PART_FILE, PART_FIELDS, rows)
        if status == "ok" or (status == "holiday" and d < date.today() - timedelta(days=3)):
            _append(PART_STATUS, ["date", "status"], [{"date": d.isoformat(), "status": status}])
        counts[status] = counts.get(status, 0) + 1
        if blocked >= 5:
            log("NSE is refusing requests. Progress is saved; run again later to continue.")
            break
        if n % 100 == 0:
            log(f"  {n}/{len(todo)} ({d.isoformat()}): ok {counts['ok']}, holidays {counts['holiday']}, errors {counts['error']}")
        sleep(sleep_sec)
    return counts


def load_participant(client_type: str = "FII"):
    import pandas as pd
    if not PART_FILE.exists():
        return None
    df = pd.read_csv(PART_FILE, parse_dates=["date"])
    df = df[df["client_type"] == client_type].drop_duplicates("date", keep="last").sort_values("date")
    return df.set_index("date")
