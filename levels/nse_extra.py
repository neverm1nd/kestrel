"""
More NSE end-of-day data for the ACCUMULATION research (all public archive files, one per trading day):

  stock options   from the F&O bhavcopy, one row per stock per day (data/nse_extra/stkopt_YYYY.csv.gz):
                  call and put OI, OI change and turnover over all expiries; the same for out-of-the-money
                  strikes (calls >= 5% above, puts <= 5% below the near future); the near-month ATM call and
                  put closes (for implied volatility). Units of OI differ between the old and UDiFF formats,
                  so use ratios (call share, OTM share) rather than levels across July 2024.
  delivery        MTO file: traded and deliverable quantity, EQ series (data/nse_extra/deliv_YYYY.csv.gz)
  mwpl            combineoi file: market-wide position limit, OI across F&O in shares, ban flag
                  (data/nse_extra/mwpl_YYYY.csv.gz)

    python -m levels.nse_extra [--start 2016-11-01] [--only stkopt deliv mwpl]
Safe to stop and re-run: each dataset keeps its own status file.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import time
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

from levels import nse_fo as fo

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "data" / "nse_extra"
OTM = 0.05
MTO_URLS = ("https://nsearchives.nseindia.com/archives/equities/mto/MTO_{dmy}.DAT",
            "https://archives.nseindia.com/archives/equities/mto/MTO_{dmy}.DAT")
MWPL_URLS = ("https://nsearchives.nseindia.com/archives/nsccl/mwpl/combineoi_{dmy}.zip",
             "https://archives.nseindia.com/archives/nsccl/mwpl/combineoi_{dmy}.zip")
FIELDS = {
    "stkopt": ["date", "symbol", "ref", "ce_oi", "pe_oi", "ce_chg", "pe_chg", "ce_turn", "pe_turn",
               "otm_ce_oi", "otm_pe_oi", "otm_ce_chg", "otm_pe_chg", "otm_ce_turn", "otm_pe_turn",
               "near_expiry", "atm_strike", "atm_ce", "atm_pe", "fmt"],
    "deliv": ["date", "symbol", "traded", "deliverable", "pct"],
    "mwpl": ["date", "symbol", "mwpl", "oi", "ban"],
}


# ── parsing (pure) ───────────────────────────────────────────────

def _stock_option_rows(recs: list, fmt: str) -> list:
    out = []
    for r in recs:
        if fmt == "old":
            if r.get("INSTRUMENT") != "OPTSTK":
                continue
            out.append({"symbol": r["SYMBOL"], "expiry": fo._d(r.get("EXPIRY_DT")), "strike": fo._f(r.get("STRIKE_PR")),
                        "type": r.get("OPTION_TYP", ""), "close": fo._f(r.get("CLOSE")), "oi": fo._f(r.get("OPEN_INT")),
                        "chg": fo._f(r.get("CHG_IN_OI")), "turn": fo._f(r.get("VAL_INLAKH")) * 1e5})
        else:
            if r.get("FinInstrmTp") != "STO":
                continue
            out.append({"symbol": r["TckrSymb"], "expiry": fo._d(r.get("XpryDt") or r.get("FininstrmActlXpryDt")),
                        "strike": fo._f(r.get("StrkPric")), "type": r.get("OptnTp", ""), "close": fo._f(r.get("ClsPric")),
                        "oi": fo._f(r.get("OpnIntrst")), "chg": fo._f(r.get("ChngInOpnIntrst")),
                        "turn": fo._f(r.get("TtlTrfVal"))})
    return out


def stock_options(csv_text: str, day: date) -> list:
    recs, fmt = fo._records(csv_text)
    ref = {r["symbol"]: r["near_close"] for r in fo.aggregate(fo._futures(recs, fmt), day, fmt) if r["kind"] == "STK"}
    by: dict = {}
    for o in _stock_option_rows(recs, fmt):
        if o["type"] in ("CE", "PE") and o["expiry"] and o["expiry"] >= day and ref.get(o["symbol"]):
            by.setdefault(o["symbol"], []).append(o)
    out = []
    for sym, rows in sorted(by.items()):
        s = ref[sym]
        row = {k: 0.0 for k in FIELDS["stkopt"][3:15]}
        for o in rows:
            t = "ce" if o["type"] == "CE" else "pe"
            row[f"{t}_oi"] += o["oi"]
            row[f"{t}_chg"] += o["chg"]
            row[f"{t}_turn"] += o["turn"]
            if (t == "ce" and o["strike"] >= s * (1 + OTM)) or (t == "pe" and o["strike"] <= s * (1 - OTM)):
                row[f"otm_{t}_oi"] += o["oi"]
                row[f"otm_{t}_chg"] += o["chg"]
                row[f"otm_{t}_turn"] += o["turn"]
        near = min(o["expiry"] for o in rows)
        nr = [o for o in rows if o["expiry"] == near]
        strikes = sorted({o["strike"] for o in nr})
        atm = min(strikes, key=lambda k: abs(k - s))
        px = {o["type"]: o["close"] for o in nr if o["strike"] == atm}
        out.append({"date": day.isoformat(), "symbol": sym, "ref": s, **{k: round(v, 2) for k, v in row.items()},
                    "near_expiry": near.isoformat(), "atm_strike": atm, "atm_ce": px.get("CE", 0.0),
                    "atm_pe": px.get("PE", 0.0), "fmt": fmt})
    return out


def delivery(text: str, day: date) -> list:
    out = []
    for line in text.splitlines():
        p = [x.strip() for x in line.split(",")]
        if len(p) >= 7 and p[0] == "20" and p[3] == "EQ":
            traded, deliv = fo._f(p[4]), fo._f(p[5])
            out.append({"date": day.isoformat(), "symbol": p[2], "traded": traded, "deliverable": deliv,
                        "pct": round(100 * deliv / traded, 2) if traded else 0.0})
    return out


def mwpl(csv_text: str, day: date) -> list:
    reader = csv.reader(io.StringIO(csv_text))
    head = [h.strip().lower() for h in next(reader, [])]
    try:
        i_sym, i_mw, i_oi = head.index("nse symbol"), head.index("mwpl"), head.index("open interest")
    except ValueError:
        return []
    out = []
    for p in reader:
        if len(p) <= max(i_sym, i_mw, i_oi):
            continue
        out.append({"date": day.isoformat(), "symbol": p[i_sym].strip(), "mwpl": fo._f(p[i_mw]), "oi": fo._f(p[i_oi]),
                    "ban": int("no fresh" in ",".join(p).lower())})
    return out


# ── downloading ──────────────────────────────────────────────────

def _first(urls) -> bytes | None:
    for u in urls:
        data = fo._get(u)
        if data is not None:
            return data
    return None


def _unzip_csv(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        name = next(n for n in z.namelist() if n.lower().endswith(".csv"))
        return z.read(name).decode("utf-8", errors="replace")


def fetch(kind: str, day: date) -> tuple[list, str]:
    dmy = day.strftime("%d%m%Y")
    if kind == "stkopt":
        data = _first(fo.urls_for(day))
        return (stock_options(_unzip_csv(data), day), "ok") if data else ([], "holiday")
    if kind == "deliv":
        data = _first(u.format(dmy=dmy) for u in MTO_URLS)
        return (delivery(data.decode("utf-8", errors="replace"), day), "ok") if data else ([], "holiday")
    data = _first(u.format(dmy=dmy) for u in MWPL_URLS)
    return (mwpl(_unzip_csv(data), day), "ok") if data else ([], "holiday")


def _status_path(kind: str) -> Path:
    return DIR / f"status_{kind}.csv"


def fetch_range(start: date, end: date, kinds=("stkopt", "deliv", "mwpl"), sleep_sec: float = 0.3, log=print,
                sleep=time.sleep) -> dict:
    DIR.mkdir(parents=True, exist_ok=True)
    counts = {}
    for kind in kinds:
        done = fo.read_status(_status_path(kind))
        days = [start + timedelta(days=k) for k in range((end - start).days + 1)]
        todo = [d for d in days if d.weekday() < 5 and done.get(d.isoformat()) not in ("ok", "holiday")]
        log(f"{kind}: {len(todo)} days to fetch")
        c = {"ok": 0, "holiday": 0, "error": 0}
        blocked = 0
        for n, d in enumerate(todo, 1):
            status, rows = "error", []
            for attempt in range(3):
                try:
                    rows, status = fetch(kind, d)
                    break
                except Exception as e:
                    status = f"error: {e}"
                    sleep(30 * (attempt + 1) if ("403" in str(e) or "429" in str(e)) else 3)
            if status == "ok" and rows:
                fo._append_gz(DIR / f"{kind}_{d.year}.csv.gz", FIELDS[kind], rows)
            key = status.split(":")[0]
            if key == "ok" or (key == "holiday" and d < date.today() - timedelta(days=3)):
                fo._append(_status_path(kind), ["date", "status"], [{"date": d.isoformat(), "status": key}])
            c[key] = c.get(key, 0) + 1
            blocked = blocked + 1 if key == "error" else 0
            if blocked >= 5:
                log(f"{kind}: NSE is refusing requests; progress saved, re-run later.")
                break
            if n % 100 == 0:
                log(f"  {kind} {n}/{len(todo)} ({d}): {c}")
            sleep(sleep_sec)
        counts[kind] = c
    return counts


def load(kind: str):
    import pandas as pd
    files = sorted(DIR.glob(f"{kind}_*.csv.gz"))
    if not files:
        return None
    df = pd.concat((pd.read_csv(f) for f in files), ignore_index=True)
    df["date"] = pd.to_datetime(df["date"])
    return df.drop_duplicates(["date", "symbol"], keep="last").sort_values(["symbol", "date"]).reset_index(drop=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="NSE stock options, delivery and MWPL history")
    ap.add_argument("--start", default="2016-11-01")
    ap.add_argument("--end", default=date.today().isoformat())
    ap.add_argument("--only", nargs="+", default=["stkopt", "deliv", "mwpl"])
    a = ap.parse_args()
    print(fetch_range(date.fromisoformat(a.start), date.fromisoformat(a.end), tuple(a.only)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
