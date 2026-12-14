"""
Reference price for each exit: the mid of the order book at the first quote of a close, kept per contract per
day. The journal measures exit slippage against it, so a close is judged against the market when it was
started, not against a price the exit itself moved. Only the first quote of a contract's close is kept.
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import date
from pathlib import Path

logger = logging.getLogger(__name__)
FILE = Path(__file__).resolve().parent.parent / "data" / "exit_refs.json"
_lock = threading.Lock()


def mid_of(q: dict) -> float | None:
    d = q.get("depth") or {}
    bid = float(((d.get("buy") or [{}])[0]).get("price") or 0)
    ask = float(((d.get("sell") or [{}])[0]).get("price") or 0)
    if bid > 0 and ask >= bid:
        return round((bid + ask) / 2, 2)
    ltp = float(q.get("last_price") or 0)
    return ltp or None


def _load() -> dict:
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def record(exch: str, sym: str, side: str, q: dict, day: date | None = None) -> None:
    """Keep the first reference for this contract today. Never raises: an exit must not fail on bookkeeping."""
    try:
        ref = mid_of(q or {})
        if not ref:
            return
        day_key = (day or date.today()).isoformat()
        key = f"{exch}:{sym}"
        with _lock:
            data = _load()
            today = data.setdefault(day_key, {})
            if key in today:
                return
            today[key] = {"ref": ref, "side": side}
            FILE.parent.mkdir(parents=True, exist_ok=True)
            FILE.write_text(json.dumps(data, indent=1), encoding="utf-8")
    except Exception as e:
        logger.warning(f"Exit reference not recorded for {exch}:{sym}: {e}")


def get(exch: str, sym: str, day: date | str) -> dict | None:
    day_key = day if isinstance(day, str) else day.isoformat()
    return _load().get(day_key, {}).get(f"{exch}:{sym}")
