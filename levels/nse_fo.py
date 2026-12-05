"""
NSE F&O bhavcopy: daily end-of-day data for every futures and options contract.

Only futures are kept, summed per symbol per day across all expiries:
- oi, chg_oi: open interest and its change (summing across expiries removes most of the rollover effect)
- turnover: traded value in rupees. Used as the volume measure because it has the same units in both
  file formats; contract and share counts do not.
- near_expiry, near_close: the nearest contract's expiry and close
NSE changed the file format in July 2024 (UDiFF). Both are read.

Files: data/nse_fo/fut_YYYY.csv, with data/nse_fo/status.csv recording each day fetched.
The membership list (data/fno_membership.csv) is built from which stocks had futures on each day.

Index options (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, NIFTYNXT50) are kept too, for option strategy
backtests, since Kite has no history for expired options. To keep the size reasonable, only strikes
within 8% of the index level, expiries up to 45 days out, and contracts that traded or had open interest
are kept. Stored gzip-compressed in data/nse_fo/opt_YYYY.csv.gz, tracked in status_opt.csv.
The index level is the near-month future's close from the same file (old files have no spot column).
Volume and OI units differ between the two file formats; the `fmt` column says which applies.
SENSEX options trade on BSE and are not in these files.
"""
from __future__ import annotations

import csv
import gzip
import io
import time
import urllib.error
import urllib.request
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FO_DIR = ROOT / "data" / "nse_fo"
STATUS_FILE = FO_DIR / "status.csv"
MEMBERSHIP_FILE = ROOT / "data" / "fno_membership.csv"
FIELDS = ["date", "symbol", "kind", "oi", "chg_oi", "turnover", "volume", "near_expiry", "near_close", "expiries", "fmt"]
OLD_URL = "https://archives.nseindia.com/content/historical/DERIVATIVES/{y}/{mon}/fo{d}{mon}{y}bhav.csv.zip"
NEW_URL = "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{ymd}_F_0000.csv.zip"
UDIFF_FROM = date(2024, 7, 1)
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/124.0 Safari/537.36",
           "Accept": "*/*", "Referer": "https://www.nseindia.com/"}
MEMBER_GAP_DAYS = 20  # absent longer than this (calendar days) starts a new membership period
OPT_STATUS_FILE = FO_DIR / "status_opt.csv"
OPT_SYMBOLS = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50"}
OPT_FIELDS = ["date", "symbol", "expiry", "strike", "type", "open", "high", "low", "close", "settle",
              "volume", "turnover", "oi", "chg_oi", "underlying", "fmt"]
OPT_MAX_DTE = 45
OPT_MONEYNESS = 0.08


def _f(x) -> float:
    try:
        return float(str(x).strip().replace(",", ""))
    except (TypeError, ValueError):
        return 0.0


def _d(text: str) -> date | None:
    text = (text or "").strip()
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y", "%d%b%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _records(csv_text: str) -> tuple[list, str]:
    reader = csv.DictReader(io.StringIO(csv_text))
    reader.fieldnames = [(h or "").strip() for h in (reader.fieldnames or [])]
    fmt = "old" if "INSTRUMENT" in reader.fieldnames else "udiff"
    return [{k: (v or "").strip() for k, v in r.items() if k} for r in reader], fmt


def parse_rows(csv_text: str) -> tuple[list, str]:
    """Futures rows from one bhavcopy CSV, normalised. Returns (rows, format name)."""
    recs, fmt = _records(csv_text)
    return _futures(recs, fmt), fmt


def parse_options(csv_text: str) -> tuple[list, str]:
    """Index option rows from one bhavcopy CSV, normalised (not yet filtered)."""
    recs, fmt = _records(csv_text)
    return _options(recs, fmt), fmt


def _options(recs: list, fmt: str) -> list:
    out = []
    for r in recs:
        if fmt == "old":
            if r.get("INSTRUMENT") != "OPTIDX" or r.get("SYMBOL") not in OPT_SYMBOLS:
                continue
            out.append({"symbol": r["SYMBOL"], "expiry": _d(r.get("EXPIRY_DT")), "strike": _f(r.get("STRIKE_PR")),
                        "type": r.get("OPTION_TYP", ""), "open": _f(r.get("OPEN")), "high": _f(r.get("HIGH")),
                        "low": _f(r.get("LOW")), "close": _f(r.get("CLOSE")), "settle": _f(r.get("SETTLE_PR")),
                        "volume": _f(r.get("CONTRACTS")), "turnover": _f(r.get("VAL_INLAKH")) * 1e5,
                        "oi": _f(r.get("OPEN_INT")), "chg_oi": _f(r.get("CHG_IN_OI")), "underlying": 0.0})
        else:
            if r.get("FinInstrmTp") != "IDO" or r.get("TckrSymb") not in OPT_SYMBOLS:
                continue
            out.append({"symbol": r["TckrSymb"], "expiry": _d(r.get("XpryDt") or r.get("FininstrmActlXpryDt")),
                        "strike": _f(r.get("StrkPric")), "type": r.get("OptnTp", ""), "open": _f(r.get("OpnPric")),
                        "high": _f(r.get("HghPric")), "low": _f(r.get("LwPric")), "close": _f(r.get("ClsPric")),
                        "settle": _f(r.get("SttlmPric")), "volume": _f(r.get("TtlTradgVol")),
                        "turnover": _f(r.get("TtlTrfVal")), "oi": _f(r.get("OpnIntrst")),
                        "chg_oi": _f(r.get("ChngInOpnIntrst")), "underlying": _f(r.get("UndrlygPric"))})
    return out


def filter_options(opts: list, fut_agg: list, day: date, fmt: str) -> list:
    """Keep near strikes and expiries that traded or had OI. Index level = near-month future close."""
    level = {r["symbol"]: r["near_close"] for r in fut_agg if r["kind"] == "IDX" and r["near_close"]}
    out = []
    for o in opts:
        und = level.get(o["symbol"]) or o["underlying"]
        if not und or not o["expiry"] or o["type"] not in ("CE", "PE"):
            continue
        dte = (o["expiry"] - day).days
        if dte < 0 or dte > OPT_MAX_DTE or abs(o["strike"] / und - 1) > OPT_MONEYNESS:
            continue
        if o["volume"] <= 0 and o["oi"] <= 0:
            continue
        out.append({"date": day.isoformat(), "symbol": o["symbol"], "expiry": o["expiry"].isoformat(),
                    "strike": o["strike"], "type": o["type"], "open": o["open"], "high": o["high"], "low": o["low"],
                    "close": o["close"], "settle": o["settle"], "volume": o["volume"],
                    "turnover": round(o["turnover"], 2), "oi": o["oi"], "chg_oi": o["chg_oi"],
                    "underlying": round(und, 2), "fmt": fmt})
    return out


def _futures(recs: list, fmt: str) -> list:
    rows = []
    for r in recs:
        if fmt == "old":
            inst = r.get("INSTRUMENT", "")
            if inst not in ("FUTSTK", "FUTIDX"):
                continue
            rows.append({"symbol": r["SYMBOL"], "kind": "STK" if inst == "FUTSTK" else "IDX",
                         "expiry": _d(r.get("EXPIRY_DT")), "close": _f(r.get("CLOSE")),
                         "oi": _f(r.get("OPEN_INT")), "chg_oi": _f(r.get("CHG_IN_OI")),
                         "turnover": _f(r.get("VAL_INLAKH")) * 1e5, "volume": _f(r.get("CONTRACTS")),
                         "trade_date": _d(r.get("TIMESTAMP"))})
        else:
            inst = r.get("FinInstrmTp", "")
            if inst not in ("STF", "IDF"):
                continue
            rows.append({"symbol": r["TckrSymb"], "kind": "STK" if inst == "STF" else "IDX",
                         "expiry": _d(r.get("XpryDt") or r.get("FininstrmActlXpryDt")), "close": _f(r.get("ClsPric")),
                         "oi": _f(r.get("OpnIntrst")), "chg_oi": _f(r.get("ChngInOpnIntrst")),
                         "turnover": _f(r.get("TtlTrfVal")), "volume": _f(r.get("TtlTradgVol")),
                         "trade_date": _d(r.get("TradDt"))})
    return rows


def aggregate(rows: list, day: date, fmt: str) -> list:
    """One record per symbol: totals across expiries plus the nearest contract's expiry and close."""
    by: dict = {}
    for r in rows:
        by.setdefault((r["symbol"], r["kind"]), []).append(r)
    out = []
    for (sym, kind), rs in sorted(by.items()):
        dated = [x for x in rs if x["expiry"]]
        near = min(dated, key=lambda x: x["expiry"]) if dated else rs[0]
        out.append({"date": day.isoformat(), "symbol": sym, "kind": kind,
                    "oi": sum(x["oi"] for x in rs), "chg_oi": sum(x["chg_oi"] for x in rs),
                    "turnover": round(sum(x["turnover"] for x in rs), 2), "volume": sum(x["volume"] for x in rs),
                    "near_expiry": near["expiry"].isoformat() if near["expiry"] else "",
                    "near_close": near["close"], "expiries": len(rs), "fmt": fmt})
    return out


def urls_for(day: date) -> list:
    old = OLD_URL.format(y=day.year, mon=day.strftime("%b").upper(), d=day.strftime("%d"))
    new = NEW_URL.format(ymd=day.strftime("%Y%m%d"))
    return [new, old] if day >= UDIFF_FROM else [old, new]


def _get(url: str, timeout: int = 30) -> bytes | None:
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def fetch_day_all(day: date) -> tuple[list, list, str]:
    """(futures summary, filtered index options, status). Status is 'ok' or 'holiday' (no file)."""
    for url in urls_for(day):
        data = _get(url)
        if data is None:
            continue
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            name = next(n for n in z.namelist() if n.lower().endswith(".csv"))
            text = z.read(name).decode("utf-8", errors="replace")
        recs, fmt = _records(text)
        fut = _futures(recs, fmt)
        if fut:
            agg = aggregate(fut, day, fmt)
            return agg, filter_options(_options(recs, fmt), agg, day, fmt), "ok"
    return [], [], "holiday"


def fetch_day(day: date) -> tuple[list, str]:
    """(futures summary, status)."""
    fut, _, status = fetch_day_all(day)
    return fut, status


def read_status(path: Path | None = None) -> dict:
    path = path or STATUS_FILE
    if not path.exists():
        return {}
    with open(path, newline="", encoding="utf-8") as f:
        return {r["date"]: r["status"] for r in csv.DictReader(f)}


def _append_gz(path: Path, fields: list, rows: list) -> None:
    """Append to a gzip CSV. Each append adds a gzip member; readers handle several members."""
    new = not path.exists()
    with gzip.open(path, "at", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerows(rows)


def _append(path: Path, fields: list, rows: list) -> None:
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerows(rows)


def fetch_range(start: date, end: date, sleep_sec: float = 0.4, log=print, sleep=time.sleep,
                want: tuple = ("fut", "opt")) -> dict:
    """
    Fetch every weekday in [start, end] whose futures or options (as wanted) are not yet stored.
    Each file is downloaded once and both parts are written as needed. Safe to stop and re-run.
    """
    FO_DIR.mkdir(parents=True, exist_ok=True)
    status_files = {"fut": STATUS_FILE, "opt": FO_DIR / OPT_STATUS_FILE.name}
    done = {k: read_status(status_files[k]) for k in want}
    days = [start + timedelta(days=k) for k in range((end - start).days + 1)]

    def pending(d, k):
        return done[k].get(d.isoformat()) not in ("ok", "holiday")
    todo = [d for d in days if d.weekday() < 5 and any(pending(d, k) for k in want)]
    counts = {"ok": 0, "holiday": 0, "error": 0, "todo": len(todo)}
    log(f"{len(todo)} days to fetch for {' and '.join('futures' if k == 'fut' else 'options' for k in want)} "
        f"({len(days)} days in range)")
    blocked = 0
    for n, d in enumerate(todo, 1):
        for attempt in range(3):
            try:
                fut, opt, status = fetch_day_all(d)
                break
            except Exception as e:
                status, fut, opt = f"error: {e}", [], []
                if "403" in str(e) or "429" in str(e):
                    sleep(30 * (attempt + 1))
                else:
                    sleep(3)
        if status == "ok":
            if "fut" in want and pending(d, "fut"):
                _append(FO_DIR / f"fut_{d.year}.csv", FIELDS, fut)
            if "opt" in want and pending(d, "opt") and opt:
                _append_gz(FO_DIR / f"opt_{d.year}.csv.gz", OPT_FIELDS, opt)
            blocked = 0
        elif status.startswith("error"):
            blocked += 1
        if status == "ok" or d < date.today() - timedelta(days=3):  # recent days may not be published yet
            for k in want:
                if pending(d, k):
                    _append(status_files[k], ["date", "status"], [{"date": d.isoformat(), "status": status.split(":")[0]}])
        counts[status.split(":")[0]] = counts.get(status.split(":")[0], 0) + 1
        if blocked >= 5:
            log("NSE is refusing requests. Progress is saved; run the same command again later to continue.")
            break
        if n % 50 == 0:
            log(f"  {n}/{len(todo)} days ({d.isoformat()}): ok {counts['ok']}, holidays {counts['holiday']}, errors {counts['error']}")
        sleep(sleep_sec)
    return counts


def load_futures(kind: str | None = None):
    """All stored futures summaries as one DataFrame (needs pandas)."""
    import pandas as pd
    files = sorted(FO_DIR.glob("fut_*.csv"))
    if not files:
        return None
    df = pd.concat((pd.read_csv(f, keep_default_na=False, na_values=[""]) for f in files), ignore_index=True)
    df["date"] = pd.to_datetime(df["date"])
    df["near_expiry"] = pd.to_datetime(df["near_expiry"], errors="coerce")
    df["symbol"] = df["symbol"].astype(str).str.upper()
    df = df.drop_duplicates(["date", "symbol", "kind"], keep="last").sort_values(["symbol", "date"])
    return df[df["kind"] == kind] if kind else df


def load_options(symbol: str | None = None, start=None, end=None):
    """Stored index options as one DataFrame (needs pandas), optionally for one index and a date range."""
    import pandas as pd
    files = sorted(FO_DIR.glob("opt_*.csv.gz"))
    if start is not None:
        files = [f for f in files if int(f.name[4:8]) >= pd.Timestamp(start).year]
    if end is not None:
        files = [f for f in files if int(f.name[4:8]) <= pd.Timestamp(end).year]
    parts = []
    for f in files:
        df = pd.read_csv(f, compression="gzip")
        if symbol:
            df = df[df["symbol"] == symbol]
        parts.append(df)
    if not parts:
        return None
    df = pd.concat(parts, ignore_index=True)
    df["date"] = pd.to_datetime(df["date"])
    df["expiry"] = pd.to_datetime(df["expiry"])
    if start is not None:
        df = df[df["date"] >= pd.Timestamp(start)]
    if end is not None:
        df = df[df["date"] <= pd.Timestamp(end)]
    return df.drop_duplicates(["date", "symbol", "expiry", "strike", "type"], keep="last").sort_values(
        ["symbol", "date", "expiry", "strike", "type"]).reset_index(drop=True)


def build_membership(df=None, path: Path = MEMBERSHIP_FILE) -> int:
    """
    symbol,from,to: the periods each stock had futures. A gap longer than MEMBER_GAP_DAYS starts a new
    period. `to` is blank when the stock still had futures on the last day in the data.
    """
    import pandas as pd
    df = load_futures("STK") if df is None else df[df["kind"] == "STK"]
    if df is None or df.empty:
        return 0
    last_day = df["date"].max()
    rows = []
    for sym, g in df.groupby("symbol"):
        dates = g["date"].sort_values().to_list()
        start = prev = dates[0]
        for d in dates[1:]:
            if (d - prev).days > MEMBER_GAP_DAYS:
                rows.append({"symbol": sym, "from": start.date().isoformat(), "to": prev.date().isoformat()})
                start = d
            prev = d
        rows.append({"symbol": sym, "from": start.date().isoformat(),
                     "to": "" if prev == last_day else prev.date().isoformat()})
    pd.DataFrame(rows).to_csv(path, index=False)
    return len(rows)
