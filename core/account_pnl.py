"""Account P&L ledger: one row per trading day for the WHOLE Zerodha account (manual and Kestrel trades,
F&O and MCX), so week/month limits and drawdown see everything, not only Kestrel's own journal.

data/account_pnl.json: {"YYYY-MM-DD": {"net", "gross", "charges", "fo", "mcx", "source", "at"}}
Sources, most trusted first (a lower one never overwrites a higher one):
  contract_note  from Zerodha's contract notes (exact charges)
  manual         entered by you (scripts/account_pnl.py set DAY AMOUNT)
  kite           recorded by Kestrel at the F&O close and again after MCX closes: Kite's day P&L (m2m) for
                 every position, minus charges ESTIMATED from the day's trades
"""
from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEDGER = ROOT / "data" / "account_pnl.json"
VALUE_FILE = ROOT / "data" / "account_value.json"     # latest account value (Kite funds, equity + commodity)
RANK = {"kite": 0, "manual": 1, "contract_note": 2}
_lock = threading.Lock()


def load(path: Path | None = None) -> dict[str, dict]:
    try:
        return json.loads((path or LEDGER).read_text(encoding="utf-8"))
    except Exception:
        return {}


def put(day: str, row: dict, path: Path | None = None) -> bool:
    """Store a day unless a more trusted source already has it. Returns True if stored."""
    p = path or LEDGER
    with _lock:
        d = load(p)
        old = d.get(day)
        if old and RANK.get(old.get("source"), 0) > RANK.get(row.get("source"), 0):
            return False
        d[day] = {**row, "at": datetime.now().isoformat(timespec="seconds")}
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(sorted(d.items())), indent=1), encoding="utf-8")
        tmp.replace(p)
    return True


def _segment(t: dict) -> str:
    if t.get("exchange") == "MCX":
        return "mcx_opt" if str(t.get("tradingsymbol", "")).endswith(("CE", "PE")) else "mcx_fut"
    return "opt" if str(t.get("tradingsymbol", "")).endswith(("CE", "PE")) else "fut"


# Per-segment rates (Zerodha, late 2026): sell-side tax, exchange charge, buy-side stamp duty.
RATES = {
    "opt": (0.0015, 0.0003503, 0.00003),       # STT 0.15% of premium sold
    "fut": (0.0005, 0.0000173, 0.00002),       # STT 0.05% sold
    "mcx_opt": (0.0005, 0.000418, 0.00003),    # CTT 0.05% sold
    "mcx_fut": (0.0001, 0.000021, 0.00002),    # CTT 0.01% sold
}


def estimate_charges(trades: list[dict]) -> float:
    """Charges for a day's fills (Kite trades()): ₹20 an order, taxes, exchange fees, stamp, GST."""
    total, orders = 0.0, {}
    for t in trades:
        seg = _segment(t)
        tax, txn, stamp = RATES[seg]
        value = float(t.get("quantity") or 0) * float(t.get("average_price") or 0)
        orders[t.get("order_id")] = seg
        exch = value * txn
        total += exch * 1.18 + value * 0.000001 * 1.18          # exchange fee and SEBI ₹10/crore, with GST
        total += value * tax if t.get("transaction_type") == "SELL" else value * stamp
    total += len(orders) * 20 * 1.18
    return round(total, 2)


def from_kite(net_positions: list[dict], trades: list[dict]) -> dict:
    from scanner.position_risk import day_pnl
    fo = sum(day_pnl(p) for p in net_positions if p.get("exchange") != "MCX")
    mcx = sum(day_pnl(p) for p in net_positions if p.get("exchange") == "MCX")
    charges = estimate_charges(trades)
    gross = fo + mcx
    return {"net": round(gross - charges, 2), "gross": round(gross, 2), "charges": charges,
            "fo": round(fo, 2), "mcx": round(mcx, 2), "source": "kite"}


def account_value_from_kite(kite) -> float | None:
    """Funds in the account (Kite margins: equity + commodity 'net')."""
    m = kite.margins() or {}
    v = sum(float((m.get(s) or {}).get("net") or 0) for s in ("equity", "commodity"))
    return round(v, 2) if v > 0 else None


def save_value(value: float, day: str, path: Path | None = None) -> None:
    """Latest account value, plus one value per day (the base for percentage loss limits)."""
    p = path or VALUE_FILE
    try:
        hist = json.loads(p.read_text(encoding="utf-8")).get("history") or {}
    except Exception:
        hist = {}
    hist[day] = value
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"day": day, "value": value, "history": dict(sorted(hist.items()))}, indent=1),
                 encoding="utf-8")


def base_value(period_start: str, path: Path | None = None) -> float | None:
    """Account value when a period began: the last value recorded before period_start (YYYY-MM-DD).
    If none was recorded that early, the earliest value known."""
    try:
        d = json.loads((path or VALUE_FILE).read_text(encoding="utf-8"))
    except Exception:
        return None
    hist = d.get("history") or ({d["day"]: d["value"]} if d.get("value") else {})
    if not hist:
        return None
    before = [v for k, v in sorted(hist.items()) if k < period_start]
    return float(before[-1] if before else sorted(hist.items())[0][1])


def account_value(path: Path | None = None) -> float | None:
    try:
        return float(json.loads((path or VALUE_FILE).read_text(encoding="utf-8"))["value"])
    except Exception:
        return None


def drawdown_pct(series: dict[str, float], value_now: float | None) -> float | None:
    """How far the account is below its best level, as a % of that best level. The best level is
    rebuilt from today's value: value_now + (peak cumulative P&L - current cumulative P&L)."""
    if not series or not value_now:
        return None
    cum = peak = 0.0
    for v in series.values():
        cum += v
        peak = max(peak, cum)
    below = peak - cum
    return round(below / (value_now + below) * 100, 2)


def record(kite, day: str, path: Path | None = None, value_path: Path | None = None) -> dict | None:
    try:
        v = account_value_from_kite(kite)
        if v:
            save_value(v, day, value_path)
    except Exception:
        pass
    net = (kite.positions() or {}).get("net", []) or []
    try:
        trades = kite.trades() or []
    except Exception:
        trades = []
    row = from_kite(net, trades)
    return row if put(day, row, path) else None


def between(start: str, end: str, path: Path | None = None) -> dict[str, float]:
    """day -> net for days in [start, end)."""
    return {d: float(r.get("net") or 0) for d, r in load(path).items() if start <= d < end}


def history(path: Path | None = None) -> dict[str, float]:
    return {d: float(r.get("net") or 0) for d, r in load(path).items()}
