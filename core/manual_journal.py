"""
Journal the trades placed in Kite outside Kestrel (manual trades), from the day's completed orders.

Round trips are matched from the fills, not from Kite's day net:
  - An order joins the open trade it shares a contract with, or that it follows within SAME_TRADE_WINDOW_SEC.
    The legs of a multi-leg spread are placed seconds to minutes apart, so they land in one trade.
  - A trade closes when every contract it holds nets to zero. Two round trips on the same contract, separated by a
    flat position, are two trades.
  - Trades still holding a position are not recorded.
P&L is the sell value minus the buy value of the trade's fills. Charges come from core/charges.py.

Each trade is recorded once, tagged source "manual" and strategy "Unclassified / Manual". Trades that touch a
contract Kestrel has traded are skipped (Kestrel records those from its proposals).

Limits: Kite's order book holds today's orders only, so a trade opened on an earlier day cannot be matched and
is not recorded. Charges for exchanges outside the rate table (e.g. MCX) use the NFO rate and say so in the notes.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from datetime import datetime

from core import charges as chg
from core import daytrend_store
from core.sizing import MCX_POINT_VALUE
from core.models import TradeEntry

logger = logging.getLogger(__name__)
STRATEGY = "Unclassified / Manual"
SAME_TRADE_WINDOW_SEC = 300
INGEST_EVERY_SEC = 60           # one orders call a minute in market hours; a failed call retries next time
_last_run = [0.0]
_seen_orders: set[str] = set()   # order ids already written to the log this run
_UNDERLYING = re.compile(r"^([A-Z&]+)")


def underlying_of(symbol: str) -> str:
    m = _UNDERLYING.match(str(symbol or ""))
    return m.group(1) if m else str(symbol or "")


def _ts(o: dict) -> str:
    return str(o.get("order_timestamp") or "")       # kiteconnect returns a datetime; compare as text


def _seconds_apart(a: str, b: str) -> float:
    try:
        return abs((datetime.fromisoformat(str(b)) - datetime.fromisoformat(str(a))).total_seconds())
    except (TypeError, ValueError):
        return float("inf")


def _filled(orders: list[dict]) -> list[dict]:
    done = [o for o in orders or []
            if o.get("status") == "COMPLETE" and int(o.get("filled_quantity") or 0) > 0 and o.get("tradingsymbol")]
    return sorted(done, key=_ts)


def round_trips(orders: list[dict]) -> list[list[dict]]:
    """The day's completed orders split into closed round trips, in time order (see the module notes)."""
    trades: list[dict] = []
    closed: list[list[dict]] = []
    for o in _filled(orders):
        sym, ts = o["tradingsymbol"], _ts(o)
        qty = int(o["filled_quantity"]) * (1 if o.get("transaction_type") == "BUY" else -1)
        target = next((t for t in trades
                       if sym in t["net"] or _seconds_apart(t["last"], ts) <= SAME_TRADE_WINDOW_SEC), None)
        if target is None:
            target = {"orders": [], "net": {}, "last": ts}
            trades.append(target)
        target["orders"].append(o)
        target["net"][sym] = target["net"].get(sym, 0) + qty
        target["last"] = ts
        if all(v == 0 for v in target["net"].values()):
            closed.append(target["orders"])
            trades.remove(target)
    return closed


def point_value(exchange: str, symbol: str) -> float | None:
    """Rupees per 1-point move per lot. Kite reports MCX quantity in lots, so MCX turnover and P&L need this
    multiplier. Other exchanges report quantity in units already: 1.0. None for an MCX contract not in the table."""
    if exchange != "MCX":
        return 1.0
    value = MCX_POINT_VALUE.get(underlying_of(symbol).upper())
    return float(value) if value else None


def _totals(rows: list[dict]) -> tuple[float, float, list[str]]:
    """(buy turnover, sell turnover, contracts with no point value) in rupees. rows: price, qty, side, exchange, symbol."""
    buy = sell = 0.0
    unknown: list[str] = []
    for r in rows:
        pv = point_value(r["exchange"], r["symbol"])
        if pv is None:
            unknown.append(r["symbol"])
            pv = 1.0
        v = r["price"] * r["qty"] * pv
        if r["side"] == "BUY":
            buy += v
        else:
            sell += v
    return buy, sell, sorted(set(unknown))


def build_trade(orders: list[dict]) -> dict:
    """The journal row for one closed round trip: gross P&L from the fills, statutory charges, net P&L."""
    buy_value, sell_value, no_point = _totals([
        {"price": float(o.get("average_price") or 0), "qty": int(o.get("filled_quantity") or 0),
         "side": o.get("transaction_type"), "exchange": o.get("exchange", "NFO"), "symbol": o["tradingsymbol"]}
        for o in orders])
    gross = round(sell_value - buy_value, 2)
    exchanges = {o.get("exchange", "NFO") for o in orders}
    exchange = "BFO" if "BFO" in exchanges else "NFO"
    fees = chg.breakdown(buy_value, sell_value, len(orders), exchange)
    times = sorted(_ts(o) for o in orders)
    symbols = sorted({o["tradingsymbol"] for o in orders})
    notes = [f"Manual trade in Kite, not placed by Kestrel. {len(orders)} order(s)."]
    if no_point:
        notes.append(f"{', '.join(no_point)} is not in the MCX point-value table: P&L is per lot, check the contract note.")
    unknown = sorted(e for e in exchanges if e not in chg.EXCHANGE_PCT)
    if unknown:
        notes.append(f"{', '.join(unknown)} charges use the NFO rate: check the contract note.")
    return {
        "key": "man-" + hashlib.sha1(("|".join(symbols) + "@" + times[0]).encode()).hexdigest()[:10],
        "underlying": underlying_of(symbols[0]),
        "symbols": symbols,
        "pnl_gross": gross,
        "charges": fees["total"],
        "pnl_net": round(gross - fees["total"], 2),
        "entry_ts": times[0],
        "exit_ts": times[-1],
        "legs": [{"tradingsymbol": o["tradingsymbol"], "exchange": o.get("exchange", "NFO"),
                  "transaction_type": o["transaction_type"], "quantity": int(o["filled_quantity"]),
                  "average_price": float(o.get("average_price") or 0)} for o in orders],
        "orders": len(orders),
        "notes": " ".join(notes),
    }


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


def repair_mcx(journal) -> int:
    """Recompute saved manual MCX trades from their legs (before the point value was applied, their P&L was per lot).
    Returns the number of rows changed."""
    changed = 0
    conn = journal._conn()
    try:
        rows = conn.execute("SELECT id, legs FROM trades WHERE source = 'manual' AND legs LIKE '%MCX%'").fetchall()
    finally:
        conn.close()
    for trade_id, legs_json in rows:
        legs = json.loads(legs_json or "[]")
        if not any(l.get("exchange") == "MCX" for l in legs):
            continue
        buy, sell, _ = _totals([{"price": float(l.get("average_price") or 0), "qty": int(l.get("quantity") or 0),
                                 "side": l.get("transaction_type"), "exchange": l.get("exchange", "NFO"),
                                 "symbol": l["tradingsymbol"]} for l in legs])
        fees = chg.breakdown(buy, sell, len(legs), "NFO")["total"]
        gross = round(sell - buy, 2)
        journal.update_trade(trade_id, pnl_gross=gross, brokerage=fees, charges_inr=fees,
                             pnl_net=round(gross - fees, 2))
        changed += 1
    return changed


def ingest(kite, journal, today: str, force: bool = False) -> list[str]:
    """Record today's closed manual trades. Returns the new trade keys. Never raises. Runs at most every
    INGEST_EVERY_SEC unless force is set. Orders Kestrel placed carry a tag (STS-..., exit tags) and are left to
    the proposal sync. Untagged orders are manual, whatever contract they are on."""
    if not force and time.monotonic() - _last_run[0] < INGEST_EVERY_SEC:
        return []
    _last_run[0] = time.monotonic()
    try:
        orders = kite.orders() or []
    except Exception as e:
        logger.warning(f"Manual trades not read from Kite: {e}")
        return []
    manual = [o for o in orders if not (o.get("tag") or "")]
    for o in manual:   # every manual order shows in the log as soon as it is seen, open or closed
        oid = str(o.get("order_id") or "")
        if oid and oid not in _seen_orders:
            _seen_orders.add(oid)
            logger.info(f"Manual order seen: {o.get('tradingsymbol')} {o.get('transaction_type')} "
                        f"qty {o.get('quantity')} filled {o.get('filled_quantity')} status {o.get('status')}")
    recorded = []
    for group in round_trips(manual):
        t = build_trade(group)
        if journal.get_trade(t["key"]):
            continue
        entry = TradeEntry(
            # The trade's own day (its first fill), not the day it was synced: a Dec 14 trade synced on Dec 15 is Dec 14.
            id=t["key"], trade_date=(str(t["entry_ts"])[:10] or today), underlying=t["underlying"], strategy=STRATEGY,
            direction="neutral", status="exited", timestamp_entry=t["entry_ts"], timestamp_exit=t["exit_ts"],
            legs=t["legs"], pnl_gross=t["pnl_gross"], pnl_net=t["pnl_net"], brokerage=t["charges"],
            exit_reason="closed (manual)", notes=t["notes"],
        )
        journal.log_trade(entry)
        journal.update_trade(t["key"], source="manual", charges_inr=t["charges"], exit_ts=t["exit_ts"],
                             daytrend_snapshot=daytrend_store.at(t["entry_ts"]))
        recorded.append(t["key"])
        logger.info(f"Journal: manual trade {t['key']} recorded, net {t['pnl_net']:+,.0f}")
    return recorded


def sync_manual_trades(kite, journal, now: datetime | None = None) -> list[str]:
    """Record today's closed manual trades now, ignoring the sync throttle. Used by Sync all, the Journal button
    and the 15:35 post-market run."""
    now = now or datetime.now()
    return ingest(kite, journal, now.date().isoformat(), force=True)
