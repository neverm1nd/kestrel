"""
Journal the trades placed in Kite outside Kestrel (manual trades).

A manual trade is a set of option contracts that was bought and sold today (the orders for that exact set of
symbols) and is now flat in Kite's net positions. It is recorded once, tagged source "manual" and strategy
"Unclassified / Manual", with its P&L from Kite and the estimated statutory charges (core/charges.py).

Not recorded: any contract Kestrel has traded (its own trades are recorded from their proposals); positions still
open; orders that did not complete. Entry and exit are the first and last completed order for the set.
Grouping is by the set of contracts, so two separate trades in the same contracts on one day are recorded as one.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from datetime import datetime

from core import charges as chg
from core.models import TradeEntry

logger = logging.getLogger(__name__)
STRATEGY = "Unclassified / Manual"
_UNDERLYING = re.compile(r"^([A-Z&]+)")


def underlying_of(symbol: str) -> str:
    m = _UNDERLYING.match(str(symbol or ""))
    return m.group(1) if m else str(symbol or "")


BATCH_GAP_SEC = 60
INGEST_EVERY_SEC = 300          # the orders call is not free: read Kite at most every 5 minutes
_last_run = [0.0]


def _ts(o: dict) -> str:
    return str(o.get("order_timestamp") or "")   # kiteconnect returns a datetime; compare as text


def group_orders(orders: list[dict]) -> dict[frozenset, list[dict]]:
    """Completed orders grouped into trades. Orders are cut into batches wherever the gap between them is over
    BATCH_GAP_SEC (a multi-leg order is placed within seconds). Batches that touch the same set of contracts are one
    trade, so the entry batch and the exit batch of the same contracts join up."""
    done = [o for o in orders or [] if o.get("status") == "COMPLETE" and int(o.get("filled_quantity") or 0) > 0]
    done.sort(key=_ts)
    batches: list[list[dict]] = []
    for o in done:
        if batches and _seconds_apart(_ts(batches[-1][-1]), _ts(o)) <= BATCH_GAP_SEC:
            batches[-1].append(o)
        else:
            batches.append([o])
    groups: dict[frozenset, list[dict]] = {}
    for b in batches:
        groups.setdefault(frozenset(o["tradingsymbol"] for o in b), []).extend(b)
    return groups


def _seconds_apart(a, b) -> float:
    try:
        return abs((datetime.fromisoformat(str(b)) - datetime.fromisoformat(str(a))).total_seconds())
    except (TypeError, ValueError):
        return float("inf")


def build_trade(symbols: frozenset, orders: list[dict], net: dict[str, dict]) -> dict | None:
    """The journal row for one group, or None if it is not a closed, complete manual trade."""
    rows = [net.get(s) for s in symbols]
    if any(r is None or int(r.get("quantity") or 0) != 0 for r in rows):
        return None                                        # still open (or not in the day's positions)
    pnl = round(sum(float(r.get("pnl") or 0) for r in rows), 2)
    buy_value = sum(float(r.get("buy_value") or 0) for r in rows)
    sell_value = sum(float(r.get("sell_value") or 0) for r in rows)
    n_orders = len(orders)
    fees = chg.breakdown(buy_value, sell_value, n_orders, _exchange(orders))
    times = sorted(_ts(o) for o in orders)
    legs = [{"tradingsymbol": o["tradingsymbol"], "exchange": o.get("exchange", "NFO"),
             "transaction_type": o["transaction_type"], "quantity": int(o.get("filled_quantity") or 0),
             "average_price": float(o.get("average_price") or 0)} for o in orders]
    return {
        "key": _key(symbols),
        "underlying": underlying_of(sorted(symbols)[0]),
        "pnl_gross": pnl,
        "charges": fees["total"],
        "pnl_net": round(pnl - fees["total"], 2),
        "entry_ts": times[0] if times else None,
        "exit_ts": times[-1] if times else None,
        "legs": legs,
        "orders": n_orders,
    }


def _exchange(orders: list[dict]) -> str:
    return "BFO" if any(o.get("exchange") == "BFO" for o in orders) else "NFO"


def _key(symbols) -> str:
    return "man-" + hashlib.sha1("|".join(sorted(symbols)).encode()).hexdigest()[:10]


def kestrel_symbols(journal) -> set[str]:
    """Every contract Kestrel has traded, from the legs of its journal trades."""
    syms: set[str] = set()
    conn = journal._conn()
    try:
        for (legs,) in conn.execute("SELECT legs FROM trades"):
            try:
                syms.update(l["tradingsymbol"] for l in json.loads(legs or "[]") if l.get("tradingsymbol"))
            except (json.JSONDecodeError, TypeError, AttributeError):
                continue
    finally:
        conn.close()
    return syms


def ingest(kite, journal, kestrel_syms: set[str], today: str, force: bool = False) -> list[str]:
    """Record today's closed manual trades. Returns the new trade ids. Never raises: a failed read records nothing.
    Runs at most every INGEST_EVERY_SEC unless force is set."""
    if not force and time.monotonic() - _last_run[0] < INGEST_EVERY_SEC:
        return []
    _last_run[0] = time.monotonic()
    try:
        orders = kite.orders() or []
        net = {p["tradingsymbol"]: p for p in (kite.positions() or {}).get("net", []) or []}
    except Exception as e:
        logger.warning(f"Manual trades not read from Kite: {e}")
        return []
    recorded = []
    for symbols, group in group_orders(orders).items():
        if symbols & kestrel_syms:
            continue                                       # Kestrel's trade, recorded from its proposal
        trade = build_trade(symbols, group, net)
        if trade is None or journal.get_trade(trade["key"]):
            continue
        entry = TradeEntry(
            id=trade["key"], trade_date=today, underlying=trade["underlying"], strategy=STRATEGY,
            direction="neutral", status="exited", timestamp_entry=trade["entry_ts"] or "",
            timestamp_exit=trade["exit_ts"] or "", legs=trade["legs"], pnl_gross=trade["pnl_gross"],
            pnl_net=trade["pnl_net"], brokerage=trade["charges"], exit_reason="closed (manual)",
            notes=f"Manual trade in Kite, not placed by Kestrel. {trade['orders']} order(s).",
        )
        journal.log_trade(entry)
        journal.update_trade(trade["key"], source="manual", charges_inr=trade["charges"],
                             exit_ts=trade["exit_ts"] or "")
        recorded.append(trade["key"])
        logger.info(f"Journal: manual trade {trade['key']} recorded, net {trade['pnl_net']:+,.0f}")
    return recorded
