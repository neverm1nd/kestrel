"""Automatic risk exits for open option spreads: the profit lock and the gamma guard.

Runs once a minute in market hours from the Telegram watcher. A position that breaches its profit lock
or trips the gamma guard is closed with close_legs (short legs bought back first, then the longs), the
same path as the expiry exit. A Telegram line goes out for each ratchet and each exit.

Lock state is kept in data/risk_exits.json so a restart does not lower a lock. Each proposal gets at most
MAX_ATTEMPTS exit attempts a day, so a failing exit cannot loop.
"""
from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path

import yaml

from kite.safe_exit import close_legs
from scanner import profit_lock as pl
from scanner.options_chain import now_ist

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "data" / "risk_exits.json"
CONFIG = ROOT / "config" / "trading_plan.yaml"
MAX_ATTEMPTS = 3
INDEX_SPOT = {"NIFTY": "NSE:NIFTY 50", "BANKNIFTY": "NSE:NIFTY BANK", "SENSEX": "BSE:SENSEX"}
_inst_cache: dict = {}


def enabled() -> bool:
    try:
        cfg = (yaml.safe_load(CONFIG.read_text(encoding="utf-8")) or {}).get("risk", {}).get("risk_exits", {})
        return bool(cfg.get("enabled", True))
    except Exception:
        return True


def _load() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def _save(state: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _option_legs(p: dict) -> bool:
    return any(str(l.get("tradingsymbol", "")).endswith(("CE", "PE")) for l in p.get("legs", []))


def _strike(kite, symbol: str, exchange: str, day: date) -> float | None:
    key = (day, exchange)
    if key not in _inst_cache:
        _inst_cache[key] = {r["tradingsymbol"]: r.get("strike") for r in kite.instruments(exchange)}
    k = _inst_cache[key].get(symbol)
    return float(k) if k else None


def _spot(kite, underlying: str) -> float | None:
    sym = INDEX_SPOT.get(underlying)
    if not sym:
        return None
    try:
        return float(next(iter(kite.quote([sym]).values()), {}).get("last_price") or 0) or None
    except Exception as e:
        logger.warning(f"Spot quote failed for the risk exit check: {e}")
        return None


def tick(kite, order_mgr, notify, now=None) -> None:
    """One pass over today's placed option spreads."""
    if kite is None or order_mgr is None or not enabled():
        return
    now = now or now_ist()
    today = now.date()
    props = [p for p in order_mgr.get_proposals(status="placed")
             if str(p.get("timestamp", ""))[:10] == today.isoformat() and _option_legs(p)]
    if not props:
        return
    state = _load()
    by_sym = {r["tradingsymbol"]: r for r in (kite.positions() or {}).get("net", []) or []}
    changed = False
    for p in props:
        pid = p["proposal_id"]
        st = state.setdefault(pid, {"lock": None, "exited": False, "attempts": 0})
        if st["exited"]:
            continue
        legs = p["legs"]
        held = [by_sym.get(l["tradingsymbol"]) for l in legs]
        if sum(abs(int(r.get("quantity") or 0)) for r in held if r) == 0:
            st["exited"] = True          # closed by hand or by a stop: nothing left for Kestrel to do
            changed = True
            continue
        pnl = sum(float((r or {}).get("pnl") or 0) for r in held)
        new_lock = pl.next_lock(st["lock"], pnl, float(p.get("max_profit_inr") or 0))
        if new_lock != st["lock"]:
            st["lock"] = new_lock
            changed = True
            kind = "breakeven" if new_lock == 0 else "25% of max profit"
            notify(f"{pid} {p['underlying']}: trailing stop moved. P&L Rs {pnl:,.0f}, locked Rs {new_lock:,.0f} ({kind}).")
        reason = None
        if st["lock"] is not None and pnl <= st["lock"]:
            reason = f"profit lock: P&L Rs {pnl:,.0f} fell to the locked Rs {st['lock']:,.0f}"
        else:
            spot = _spot(kite, p["underlying"])
            strikes = [s for s in (_strike(kite, l["tradingsymbol"], l.get("exchange", "NFO"), today)
                                   for l in legs if l["transaction_type"] == "SELL") if s]
            if pl.gamma_exit(spot, strikes, (date.fromisoformat(p["expiry"]) - today).days,
                             now.hour * 60 + now.minute):
                reason = f"gamma guard: spot {spot:,.0f} within 0.20% of a short strike on 0-1 DTE after 13:00"
        if reason and st["attempts"] < MAX_ATTEMPTS:
            st["attempts"] += 1
            changed = True
            res = close_legs(kite, order_mgr, [
                {"tradingsymbol": l["tradingsymbol"], "exchange": l.get("exchange", "NFO"),
                 "transaction_type": l["transaction_type"], "quantity": l["quantity"],
                 "product": l.get("product", "MIS")} for l in legs], tag="RISK-EXIT")
            if res["ok"]:
                st["exited"] = True
                notify(f"EXIT {pid} {p['underlying']} ({reason}). {res['message']}")
            else:
                notify(f"Exit {pid} ({reason}) not complete, attempt {st['attempts']} of {MAX_ATTEMPTS}: {res['message']}")
    if changed:
        _save(state)
