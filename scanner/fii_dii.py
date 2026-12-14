"""
FII / DII flows: cash market (Rs crore) and F&O positioning (contracts).

Sources (NSE public endpoints, fetched with a browser-like session):
  - Cash FII/DII activity: NSE JSON API. Returns the latest session only.
  - F&O participant-wise OI: daily CSV per trade date.

Auto-fetch schedule (IST, weekdays):
  - NSE publishes cash figures in the evening after the close. PUBLISH_TIME is an
    assumption (18:30). The first attempt runs 30 minutes later, then retries
    every 15 minutes until RETRY_UNTIL.
  - On server start, and when sync_all() is called (the Sync button, or Kite login),
    everything missing is fetched.

Stored in data/fii_dii.json (cash) and data/fii_fo.json (F&O).
"""

from __future__ import annotations

import csv
import io
import json
import logging
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

logger = logging.getLogger("scanner.fii_dii")

IST = ZoneInfo("Asia/Kolkata")
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
CASH_FILE = DATA_DIR / "fii_dii.json"
FO_FILE = DATA_DIR / "fii_fo.json"

PUBLISH_TIME = time(18, 30)     # assumed evening publication time (IST)
FETCH_DELAY_MIN = 30            # first attempt this many minutes after PUBLISH_TIME
RETRY_UNTIL = time(23, 0)       # keep retrying until this time
RETRY_EVERY_MIN = 15
FO_LOOKBACK_WEEKDAYS = 10       # how far back sync_all looks for missing F&O days

NSE_HOME = "https://www.nseindia.com"
NSE_CASH_API = "https://www.nseindia.com/api/fiidiiTradeReact"
NSE_FO_URL = "https://nsearchives.nseindia.com/content/nsccl/fao_participant_oi_{ddmmyyyy}.csv"
NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json, text/csv, text/plain, */*",
    "Referer": "https://www.nseindia.com/reports/fii-dii",
}


def now_ist() -> datetime:
    return datetime.now(IST)


# ── Storage ──────────────────────────────────────────────────────

def _read_json(path: Path) -> list[dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def _write_json(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sorted(rows, key=lambda r: r["date"]), indent=1), encoding="utf-8")


def load_records() -> list[dict]:
    return sorted(_read_json(CASH_FILE), key=lambda r: r["date"])


def load_fo_records() -> list[dict]:
    return sorted(_read_json(FO_FILE), key=lambda r: r["date"])


def upsert_cash(rec: dict) -> None:
    recs = {r["date"]: r for r in load_records()}
    clean = {
        "date": rec["date"],
        "fii_buy": round(float(rec["fii_buy"]), 2),
        "fii_sell": round(float(rec["fii_sell"]), 2),
        "dii_buy": round(float(rec["dii_buy"]), 2),
        "dii_sell": round(float(rec["dii_sell"]), 2),
    }
    clean["fii_net"] = round(clean["fii_buy"] - clean["fii_sell"], 2)
    clean["dii_net"] = round(clean["dii_buy"] - clean["dii_sell"], 2)
    recs[clean["date"]] = clean
    _write_json(CASH_FILE, list(recs.values()))


def upsert_fo(rec: dict) -> None:
    recs = {r["date"]: r for r in load_fo_records()}
    recs[rec["date"]] = rec
    _write_json(FO_FILE, list(recs.values()))


# ── Parsing ──────────────────────────────────────────────────────

def parse_nse_cash_payload(payload: list[dict]) -> list[dict]:
    """Pair the FII/FPI and DII rows for each date into one record."""
    by_date: dict[str, dict] = {}
    for row in payload:
        cat = str(row.get("category", "")).upper()
        d = datetime.strptime(row["date"], "%d-%b-%Y").date().isoformat()
        entry = by_date.setdefault(d, {"date": d})
        prefix = "fii" if cat.startswith("FII") else "dii" if cat.startswith("DII") else None
        if prefix is None:
            continue
        entry[f"{prefix}_buy"] = float(str(row["buyValue"]).replace(",", ""))
        entry[f"{prefix}_sell"] = float(str(row["sellValue"]).replace(",", ""))
    return [e for e in by_date.values() if "fii_buy" in e and "dii_buy" in e]


def _num(v) -> float:
    s = str(v).replace(",", "").strip()
    return float(s) if s not in ("", "-") else 0.0


def parse_fo_csv(text: str, d: date) -> dict:
    """
    Pull FII and DII index-futures and index-options positions from the NSE
    participant-wise OI CSV. Columns are matched by name; a clear error lists
    the headers found if the format differs.
    """
    lines = [l for l in text.splitlines() if l.strip()]
    start = next((i for i, l in enumerate(lines) if "client type" in l.lower()), None)
    if start is None:
        raise ValueError("F&O file has no 'Client Type' header")
    reader = csv.reader(io.StringIO("\n".join(lines[start:])))
    header = [h.strip() for h in next(reader)]
    rows = {}
    for row in reader:
        if row and row[0].strip():
            rows[row[0].strip().upper()] = {h: _num(v) for h, v in zip(header[1:], row[1:])}

    def pos(client: str) -> dict:
        r = rows.get(client)
        if r is None:
            raise ValueError(f"F&O file has no '{client}' row. Rows found: {list(rows)}")
        need = ["Future Index Long", "Future Index Short", "Option Index Call Long",
                "Option Index Call Short", "Option Index Put Long", "Option Index Put Short"]
        missing = [k for k in need if k not in r]
        if missing:
            raise ValueError(f"F&O file missing columns {missing}. Headers: {header}")
        return {
            "fut_net": r["Future Index Long"] - r["Future Index Short"],
            "call_net": r["Option Index Call Long"] - r["Option Index Call Short"],
            "put_net": r["Option Index Put Long"] - r["Option Index Put Short"],
        }

    fii = pos("FII")
    dii = pos("DII") if "DII" in rows else {"fut_net": None, "call_net": None, "put_net": None}
    return {
        "date": d.isoformat(),
        "fii_fut_net": fii["fut_net"],
        "fii_call_net": fii["call_net"],
        "fii_put_net": fii["put_net"],
        "dii_fut_net": dii["fut_net"],
    }


# ── Fetch ────────────────────────────────────────────────────────

def _nse_session():
    import requests
    s = requests.Session()
    s.headers.update(NSE_HEADERS)
    s.get(NSE_HOME, timeout=15)   # NSE needs the home-page cookies first
    return s


def fetch_cash() -> dict:
    """Latest cash-market FII/DII session from NSE."""
    s = _nse_session()
    r = s.get(NSE_CASH_API, timeout=15)
    r.raise_for_status()
    records = parse_nse_cash_payload(r.json())
    for rec in records:
        upsert_cash(rec)
    logger.info(f"FII/DII cash fetched: {[r['date'] for r in records]}")
    return {"fetched": [r["date"] for r in records]}


def fetch_fo(d: date) -> dict:
    """F&O participant positions for one trade date. Raises on HTTP errors (404 = no file, e.g. a holiday)."""
    s = _nse_session()
    url = NSE_FO_URL.format(ddmmyyyy=d.strftime("%d%m%Y"))
    r = s.get(url, timeout=20)
    r.raise_for_status()
    rec = parse_fo_csv(r.text, d)
    upsert_fo(rec)
    return rec


def last_weekdays(end: date, n: int) -> list[date]:
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out


def sync_all() -> dict:
    """
    Fetch everything that's missing: the latest cash session, and F&O files for
    recent weekdays not yet stored. Safe to run any time. Holidays are skipped.
    """
    import requests
    now = now_ist()
    result = {"cash": None, "fo_fetched": [], "errors": []}

    try:
        result["cash"] = fetch_cash()
    except Exception as e:
        result["errors"].append(f"cash: {e}")

    have_fo = {r["date"] for r in load_fo_records()}
    for d in last_weekdays(now.date(), FO_LOOKBACK_WEEKDAYS):
        if d.isoformat() in have_fo:
            continue
        if d == now.date() and now.time() < PUBLISH_TIME:
            continue  # today's file isn't out yet
        try:
            fetch_fo(d)
            result["fo_fetched"].append(d.isoformat())
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                continue  # holiday or not published
            result["errors"].append(f"fo {d}: {e}")
        except Exception as e:
            result["errors"].append(f"fo {d}: {e}")

    logger.info(f"FII/DII sync: {result}")
    return result


def due_for_autofetch(now: datetime) -> bool:
    """True when today's cash figure is still missing and we're inside the retry window."""
    if now.weekday() >= 5:
        return False
    first = datetime.combine(now.date(), PUBLISH_TIME, IST) + timedelta(minutes=FETCH_DELAY_MIN)
    last = datetime.combine(now.date(), RETRY_UNTIL, IST)
    if not (first <= now <= last):
        return False
    return now.date().isoformat() not in {r["date"] for r in load_records()}


def next_autofetch(now: datetime) -> str:
    """Next scheduled first attempt, shown on the dashboard."""
    day = now.date()
    if now.weekday() >= 5 or now.time() >= RETRY_UNTIL:
        day += timedelta(days=1)
        while day.weekday() >= 5:
            day += timedelta(days=1)
    first = datetime.combine(day, PUBLISH_TIME, IST) + timedelta(minutes=FETCH_DELAY_MIN)
    return first.strftime("%d %b %H:%M IST")


# ── Aggregates ───────────────────────────────────────────────────

def _group(records: list[dict], keyfn) -> list[dict]:
    buckets: dict[str, dict] = {}
    for r in records:
        k = keyfn(r["date"])
        b = buckets.setdefault(k, {"key": k, "days": 0, "fii_net": 0.0, "dii_net": 0.0, "last_date": r["date"]})
        b["days"] += 1
        b["fii_net"] += r["fii_net"]
        b["dii_net"] += r["dii_net"]
        b["last_date"] = r["date"]
    rows = sorted(buckets.values(), key=lambda b: b["key"])
    prev = None
    for b in rows:
        b["fii_net"] = round(b["fii_net"], 2)
        b["dii_net"] = round(b["dii_net"], 2)
        b["combined"] = round(b["fii_net"] + b["dii_net"], 2)
        b["fii_avg"] = round(b["fii_net"] / b["days"], 2)
        b["dii_avg"] = round(b["dii_net"] / b["days"], 2)
        b["fii_change"] = round(b["fii_net"] - prev["fii_net"], 2) if prev else None
        b["dii_change"] = round(b["dii_net"] - prev["dii_net"], 2) if prev else None
        prev = b
    return rows


def day_on_day(records):
    return _group(records, lambda d: d)[-20:]


def week_on_week(records):
    return _group(records, lambda d: "%d-W%02d" % date.fromisoformat(d).isocalendar()[:2])[-12:]


def month_on_month(records):
    return _group(records, lambda d: d[:7])[-12:]


# ── Trend analytics ──────────────────────────────────────────────

def _sum_last(values: list[float], n: int) -> tuple[float, int]:
    tail = values[-n:]
    return round(sum(tail), 2), len(tail)


def _streak(values: list[float]) -> dict:
    if not values or values[-1] == 0:
        return {"direction": "flat", "days": 0}
    sign = 1 if values[-1] > 0 else -1
    days = 0
    for v in reversed(values):
        if (v > 0 and sign > 0) or (v < 0 and sign < 0):
            days += 1
        else:
            break
    return {"direction": "buying" if sign > 0 else "selling", "days": days}


def _trend_label(avg5: float, avg20: float, who: str) -> str:
    if abs(avg5) < 1 and abs(avg20) < 1:
        return f"{who} flat"
    if avg5 < 0 and avg20 < 0:
        return f"{who} selling, {'accelerating' if avg5 < avg20 else 'easing'}"
    if avg5 > 0 and avg20 > 0:
        return f"{who} buying, {'accelerating' if avg5 > avg20 else 'slowing'}"
    if avg5 < 0 < avg20:
        return f"{who} turning to sellers"
    if avg5 > 0 > avg20:
        return f"{who} turning to buyers"
    return f"{who} mixed"


def _streak_phrase(who: str, s: dict) -> str:
    """Latest-session streak, worded so it cannot be read as the 5-day trend."""
    n = s["days"]
    if n == 0:
        return f"{who} flat on the last session"
    verb = "bought" if s["direction"] == "buying" else "sold"
    return f"{who} {verb} for the last {n} session{'s' if n != 1 else ''}"


# Outflows smaller than this (crore) are too small for a coverage percentage to mean anything.
MIN_ABSORB_CR = 100


def _absorb_text(pct: float) -> str:
    """Coverage of the opposite flow, in words. Ratios above 100% are not clamped to a number."""
    if pct >= 300:
        return "DII buying is far larger than the FII outflow"
    if pct >= 100:
        return "DII more than covers the FII outflow"
    return f"covering about {pct:.0f}% of the outflow"


def _strength(avg5: float, mean_abs20: float) -> str:
    """Compare the 5-day average with the typical daily size over 20 days."""
    if not mean_abs20:
        return "light"
    ratio = abs(avg5) / mean_abs20
    return "heavy" if ratio >= 1.2 else "moderate" if ratio >= 0.5 else "light"


def _fmt(n: float) -> str:
    return f"{'+' if n > 0 else ''}{n:,.0f} cr"


def analyse(records: list[dict]) -> dict:
    if not records:
        return {"days": 0}

    fii = [r["fii_net"] for r in records]
    dii = [r["dii_net"] for r in records]
    latest = records[-1]
    out = {"days": len(records), "latest_date": latest["date"], "latest": latest, "windows": {}}
    for n in (1, 5, 10, 20):
        f_sum, cnt = _sum_last(fii, n)
        d_sum, _ = _sum_last(dii, n)
        out["windows"][f"{n}d"] = {
            "days": cnt, "fii_net": f_sum, "dii_net": d_sum,
            "fii_avg": round(f_sum / cnt, 2) if cnt else 0,
            "dii_avg": round(d_sum / cnt, 2) if cnt else 0,
        }
    w5, w20 = out["windows"]["5d"], out["windows"]["20d"]
    out["streak"] = {"fii": _streak(fii), "dii": _streak(dii)}
    out["trend"] = {
        "fii": _trend_label(w5["fii_avg"], w20["fii_avg"], "FII"),
        "dii": _trend_label(w5["dii_avg"], w20["dii_avg"], "DII"),
    }
    out["combined_5d"] = round(w5["fii_net"] + w5["dii_net"], 2)
    out["absorption_pct"], out["absorption_text"] = None, None
    if w5["fii_net"] < 0 < w5["dii_net"] and -w5["fii_net"] >= MIN_ABSORB_CR:
        out["absorption_pct"] = round(w5["dii_net"] / -w5["fii_net"] * 100, 1)
    elif w5["fii_net"] > 0 > w5["dii_net"] and w5["fii_net"] >= MIN_ABSORB_CR:
        out["absorption_pct"] = round(-w5["dii_net"] / w5["fii_net"] * 100, 1)
    if out["absorption_pct"] is not None:
        out["absorption_text"] = _absorb_text(out["absorption_pct"])
    return out


def fo_analyse(fo: list[dict]) -> dict:
    """FII F&O positioning: index futures net contracts and index options call/put net."""
    if not fo:
        return {"days": 0}
    latest = fo[-1]
    prev = fo[-2] if len(fo) > 1 else None
    last5 = fo[-5:]
    chg_1d = round(latest["fii_fut_net"] - prev["fii_fut_net"], 0) if prev else None
    chg_5d = round(latest["fii_fut_net"] - fo[-min(len(fo), 6)]["fii_fut_net"], 0) if len(fo) > 1 else None
    avg5 = round(sum(r["fii_fut_net"] for r in last5) / len(last5), 0)
    return {
        "days": len(fo),
        "latest_date": latest["date"],
        "fut_net": latest["fii_fut_net"],
        "fut_change_1d": chg_1d,
        "fut_change_5d": chg_5d,
        "fut_avg_5d": avg5,
        "call_net": latest["fii_call_net"],
        "put_net": latest["fii_put_net"],
        "fut_bias": "net long" if latest["fii_fut_net"] > 0 else "net short",
    }


def narrative(records: list[dict], fo: list[dict]) -> dict:
    """Plain-English read of the flows, plus the cash vs F&O agreement check."""
    if not records:
        return {"sentences": ["No FII/DII data yet. Use Sync all to fetch it."], "pattern": None}

    a = analyse(records)
    w5, w20 = a["windows"]["5d"], a["windows"]["20d"]
    last20 = records[-20:]
    f_abs = sum(abs(r["fii_net"]) for r in last20) / len(last20)
    d_abs = sum(abs(r["dii_net"]) for r in last20) / len(last20)
    fs = _strength(w5["fii_avg"], f_abs)
    ds = _strength(w5["dii_avg"], d_abs)
    adv = {"heavy": "heavily", "moderate": "moderately", "light": "lightly"}
    fa = adv[fs]
    f5, d5 = w5["fii_net"], w5["dii_net"]

    sentences = []
    if f5 > 0 and d5 < 0:
        pattern = "dii_booking_fii_buying"
        sentences.append(f"DII is booking profit while FII is buying {fa} "
                         f"({_fmt(f5)} over 5 days) and DII is selling ({_fmt(d5)}).")
    elif f5 > 0 and d5 > 0:
        pattern = "both_buying"
        sentences.append(f"Both FII and DII are buying: FII {_fmt(f5)} and DII {_fmt(d5)} over 5 days. "
                         "That is the strongest support combination.")
    elif f5 < 0 and d5 > 0:
        pattern = "dii_absorbing_fii"
        note = a["absorption_text"]
        sentences.append(f"FII is selling {fa} ({_fmt(f5)} over 5 days) and DII is absorbing it "
                         f"({_fmt(d5)})" + (f", {note}." if note else "."))
    elif f5 < 0 and d5 < 0:
        pattern = "both_selling"
        sentences.append(f"Both FII ({_fmt(f5)}) and DII ({_fmt(d5)}) are selling over 5 days. "
                         "This is the broadest institutional pressure.")
    else:
        pattern = "mixed"
        sentences.append("No clear institutional direction over the last 5 days.")

    sentences.append(f"5-day trend: {a['trend']['fii']}; {a['trend']['dii']}. "
                     f"Latest session: {_streak_phrase('FII', a['streak']['fii'])}; "
                     f"{_streak_phrase('DII', a['streak']['dii']).lower()}.")

    f = fo_analyse(fo)
    if f.get("days"):
        cash_dir = 1 if f5 > 0 else -1 if f5 < 0 else 0
        fut_dir = 1 if (f["fut_avg_5d"] or 0) > 0 else -1 if (f["fut_avg_5d"] or 0) < 0 else 0
        sentences.append(
            f"FII index futures: {f['fut_net']:+,.0f} contracts ({f['fut_bias']}), "
            f"net position {'up' if (f['fut_change_1d'] or 0) > 0 else 'down'} {abs(f['fut_change_1d'] or 0):,.0f} contracts vs the previous session. "
            f"FII index options net: calls {f['call_net']:+,.0f}, puts {f['put_net']:+,.0f}."
        )
        if cash_dir and fut_dir and cash_dir == fut_dir:
            agree = "Cash and futures agree: the flow is confirmed."
        elif cash_dir and fut_dir:
            agree = "Cash and futures disagree. Treat the cash flow with caution until futures catch up."
        else:
            agree = "Futures positioning is flat, so there is no confirmation either way."
        sentences.append(agree)

    return {"sentences": sentences, "pattern": pattern, "strength": {"fii": fs, "dii": ds}}


def board() -> dict:
    records = load_records()
    fo = load_fo_records()
    now = now_ist()
    return {
        "as_of": now.strftime("%d %b %Y %H:%M IST"),
        "next_autofetch": next_autofetch(now),
        "records": records[-60:],
        "analytics": analyse(records),
        "narrative": narrative(records, fo),
        "day_on_day": day_on_day(records),
        "week_on_week": week_on_week(records),
        "month_on_month": month_on_month(records),
        "fo": fo_analyse(fo),
        "fo_records": fo[-30:],
    }
