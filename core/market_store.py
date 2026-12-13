"""Market history in SQLite: NIFTY PCR and ATM IV every 5 minutes, and the closing option chain levels.

Kept in its own file (data/market_history.db) so the trade journal is not touched.
Timestamps are IST ISO strings with a fixed +05:30 offset, so they sort as text.
"""
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "market_history.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS pcr_snapshots (
    underlying TEXT NOT NULL,
    ts TEXT NOT NULL,
    day TEXT NOT NULL,
    expiry TEXT,
    spot REAL,
    pcr REAL,
    atm_iv REAL,
    max_pain REAL,
    call_wall REAL,
    put_wall REAL,
    straddle REAL,
    PRIMARY KEY (underlying, ts)
);
CREATE TABLE IF NOT EXISTS close_chain (
    underlying TEXT NOT NULL,
    day TEXT NOT NULL,
    expiry TEXT,
    spot REAL,
    pcr REAL,
    max_pain REAL,
    call_wall REAL,
    put_wall REAL,
    captured_at TEXT,
    PRIMARY KEY (underlying, day)
);
"""


def _conn() -> sqlite3.Connection:
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


def _write(sql: str, params: tuple) -> None:
    c = _conn()
    try:
        c.execute(sql, params)
        c.commit()
    finally:
        c.close()


def _fetch(sql: str, params: tuple) -> list[dict]:
    c = _conn()
    try:
        return [dict(r) for r in c.execute(sql, params).fetchall()]
    finally:
        c.close()


def _num(x):
    return float(x) if isinstance(x, (int, float)) else None


def record(underlying: str, ts: str, day: str, chain: dict, walls: dict | None) -> None:
    """Store one reading from a live option chain. walls comes from volatility_edge.snapshot_from_chain."""
    walls = walls or {}
    _write(
        "INSERT OR REPLACE INTO pcr_snapshots VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (underlying, ts, day, chain.get("expiry"), _num(chain.get("spot")), _num(chain.get("pcr")),
         _num(chain.get("atm_iv")), _num(chain.get("max_pain")), _num(walls.get("call_wall")),
         _num(walls.get("put_wall")), _num(walls.get("straddle"))),
    )


def record_close(underlying: str, day: str, chain: dict, walls: dict | None, captured_at: str) -> None:
    walls = walls or {}
    _write(
        "INSERT OR REPLACE INTO close_chain VALUES (?,?,?,?,?,?,?,?,?)",
        (underlying, day, chain.get("expiry"), _num(chain.get("spot")), _num(chain.get("pcr")),
         _num(chain.get("max_pain")), _num(walls.get("call_wall")), _num(walls.get("put_wall")), captured_at),
    )


def _latest_today(underlying: str, day: str):
    rows = _fetch("SELECT * FROM pcr_snapshots WHERE underlying = ? AND day = ? ORDER BY ts DESC LIMIT 1",
                  (underlying, day))
    return rows[0] if rows else None


def _pcr_at_or_before(underlying: str, day: str, ts: str):
    rows = _fetch("SELECT pcr, ts FROM pcr_snapshots WHERE underlying = ? AND day = ? AND ts <= ? "
                  "AND pcr IS NOT NULL ORDER BY ts DESC LIMIT 1", (underlying, day, ts))
    return rows[0] if rows else None


def delta(underlying: str, now: datetime, minutes: int, latest: dict | None) -> float | None:
    """Change in PCR over the last `minutes`, against the latest reading. None if there is no earlier reading."""
    if not latest or latest.get("pcr") is None:
        return None
    base = _pcr_at_or_before(underlying, latest["day"], (now - timedelta(minutes=minutes)).isoformat(timespec="seconds"))
    if not base or base["ts"] == latest["ts"]:
        return None
    return round(latest["pcr"] - base["pcr"], 3)


def last_close(underlying: str, today: str):
    """Most recent closing levels from an earlier day."""
    rows = _fetch("SELECT * FROM close_chain WHERE underlying = ? AND day < ? ORDER BY day DESC LIMIT 1",
                  (underlying, today))
    return rows[0] if rows else None


def context(underlying: str, now: datetime) -> dict:
    """Live PCR (today's latest reading) with 15-minute and 1-hour changes, and the previous close levels."""
    day = now.strftime("%Y-%m-%d")
    latest = _latest_today(underlying, day)
    live = None
    if latest:
        live = {k: latest[k] for k in ("ts", "pcr", "atm_iv", "spot", "max_pain", "call_wall", "put_wall")}
    return {
        "live": live,
        "delta_15m": delta(underlying, now, 15, latest),
        "delta_60m": delta(underlying, now, 60, latest),
        "prev_close": last_close(underlying, day),
    }
