"""Index heavyweight OI breadth.

Polls current-month futures for the top NIFTY 50 names by index weight, plus NIFTY and BANKNIFTY futures.
Each name falls into one quadrant from its price and OI change. The breadth score is the index-weighted
average of the quadrant scores, from -1 (every heavyweight is bearish) to +1 (every heavyweight is bullish).

Price change is against the previous close, and OI change is against the previous saved session.
A small price move or a small OI move counts as flat, so a move from -0.1% to +0.1% does not flip a read.

Reads quotes only. Nothing is placed.
"""
import json
import logging
from datetime import date, timedelta
from pathlib import Path

from scanner.options_chain import now_ist

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
SNAP_DIR = ROOT / "data" / "breadth"
OI_SNAPSHOTS = ROOT / "data" / "oi_snapshots"

# Approximate index weights in percent, for the top 10 NIFTY 50 names.
# These are placeholders. Replace them with NSE's published weights from the NIFTY 50 factsheet.
HEAVYWEIGHTS = {
    "HDFCBANK": 12.5,
    "RELIANCE": 8.5,
    "ICICIBANK": 8.0,
    "INFY": 5.5,
    "LT": 3.5,
    "TCS": 3.5,
    "BHARTIARTL": 3.5,
    "ITC": 3.0,
    "AXISBANK": 3.0,
    "SBIN": 3.0,
}
INDEX_FUTS = ["NIFTY", "BANKNIFTY"]
PRICE_DEAD = 0.25    # % price move below this counts as flat
OI_DEAD = 1.0        # % OI move below this counts as flat
MIN_NAMES = 6        # heavyweights with data needed before a breadth score is given
SCAN_SLOTS = [(9, 20), (10, 15), (11, 30), (13, 30), (14, 45)]  # IST, trading days
SLOT_MINUTES = 4     # a slot runs during its first 4 minutes

QUAD_SCORE = {"long_buildup": 1, "short_covering": 1, "short_buildup": -1, "long_unwinding": -1, "flat": 0}
QUAD_LABEL = {
    "long_buildup": "Long buildup",
    "short_buildup": "Short buildup",
    "short_covering": "Short covering",
    "long_unwinding": "Long unwinding",
    "flat": "Flat",
}

_futures_cache: dict = {"date": None, "map": {}}


def quadrant(price_pct: float | None, oi_pct: float | None) -> str | None:
    if price_pct is None or oi_pct is None:
        return None
    if abs(price_pct) < PRICE_DEAD or abs(oi_pct) < OI_DEAD:
        return "flat"
    if price_pct > 0:
        return "long_buildup" if oi_pct > 0 else "short_covering"
    return "short_buildup" if oi_pct > 0 else "long_unwinding"


def breadth_score(rows: list[dict]) -> float | None:
    """Index-weighted average of quadrant scores over the heavyweights that have a reading."""
    used = [r for r in rows if r["symbol"] in HEAVYWEIGHTS and r["score"] is not None]
    if len(used) < MIN_NAMES:
        return None
    wsum = sum(HEAVYWEIGHTS[r["symbol"]] for r in used)
    return round(sum(HEAVYWEIGHTS[r["symbol"]] * r["score"] for r in used) / wsum, 3)


def _nearest_futures(kite) -> dict[str, dict]:
    """Nearest-expiry FUT contract for each heavyweight and index. Cached per day."""
    today = now_ist().date()
    if _futures_cache["date"] == today and _futures_cache["map"]:
        return _futures_cache["map"]
    wanted = set(HEAVYWEIGHTS) | set(INDEX_FUTS)
    best: dict[str, dict] = {}
    for i in kite.instruments("NFO"):
        if i.get("instrument_type") != "FUT" or i.get("name") not in wanted:
            continue
        exp = i.get("expiry")
        if exp is None or exp < today:
            continue
        cur = best.get(i["name"])
        if cur is None or exp < cur["expiry"]:
            best[i["name"]] = i
    _futures_cache.update({"date": today, "map": best})
    return best


def _previous_oi() -> dict[str, int]:
    """Open interest from the most recent saved session, keyed by name (same files as the OI scanner)."""
    today = now_ist().date()
    for back in range(1, 6):
        f = OI_SNAPSHOTS / f"oi_{(today - timedelta(days=back)).strftime('%Y%m%d')}_last.json"
        if f.exists():
            try:
                return {item["symbol"]: item["oi"] for item in json.loads(f.read_text(encoding="utf-8"))}
            except Exception:
                return {}
    return {}


def scan(kite, source: str) -> dict:
    """One breadth scan: quotes for the heavyweights and index futures, then quadrants and the score."""
    futs = _nearest_futures(kite)
    keys = [f"NFO:{i['tradingsymbol']}" for i in futs.values()]
    quotes = kite.quote(keys) if keys else {}
    prev = _previous_oi()

    rows = []
    for name in list(HEAVYWEIGHTS) + INDEX_FUTS:
        inst = futs.get(name)
        q = quotes.get(f"NFO:{inst['tradingsymbol']}") if inst else None
        if not q:
            rows.append({"symbol": name, "tradingsymbol": inst and inst["tradingsymbol"], "ltp": None,
                         "price_pct": None, "oi": None, "oi_pct": None, "quadrant": None, "score": None,
                         "weight": HEAVYWEIGHTS.get(name)})
            continue
        ltp = q.get("last_price") or None
        close = (q.get("ohlc") or {}).get("close") or None
        oi = q.get("oi")
        price_pct = (ltp - close) / close * 100 if ltp and close else None
        prev_oi = prev.get(name)
        oi_pct = (oi - prev_oi) / prev_oi * 100 if oi is not None and prev_oi else None
        quad = quadrant(price_pct, oi_pct)
        rows.append({
            "symbol": name,
            "tradingsymbol": inst["tradingsymbol"],
            "ltp": ltp,
            "price_pct": round(price_pct, 2) if price_pct is not None else None,
            "oi": oi,
            "oi_pct": round(oi_pct, 2) if oi_pct is not None else None,
            "quadrant": quad,
            "score": QUAD_SCORE.get(quad) if quad else None,
            "weight": HEAVYWEIGHTS.get(name),
        })

    return {
        "source": source,
        "captured_at": now_ist().isoformat(timespec="seconds"),
        "breadth": breadth_score(rows),
        "names_with_data": sum(1 for r in rows if r["symbol"] in HEAVYWEIGHTS and r["score"] is not None),
        "rows": rows,
    }


def _day_file(d: date):
    return SNAP_DIR / f"{d.isoformat()}.json"


def save(result: dict) -> None:
    """Append a scan to today's file."""
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    f = _day_file(now_ist().date())
    scans = []
    if f.exists():
        try:
            scans = json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            scans = []
    scans.append(result)
    f.write_text(json.dumps(scans, indent=1), encoding="utf-8")


def latest() -> dict | None:
    """Most recent scan today, or None."""
    try:
        scans = json.loads(_day_file(now_ist().date()).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    return scans[-1] if scans else None


def slot_due(n) -> str | None:
    """The scan slot whose 4-minute window we are in, if any, on a trading day."""
    from scanner import trade_quality as tq
    if not tq.is_trading_day(n.date()):
        return None
    mins = n.hour * 60 + n.minute
    for h, m in SCAN_SLOTS:
        start = h * 60 + m
        if start <= mins < start + SLOT_MINUTES:
            return f"{h:02d}:{m:02d}"
    return None
