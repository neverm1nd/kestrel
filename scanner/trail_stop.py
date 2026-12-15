"""
Trailing stop for spreads placed from the 9:30 picks (scanner/morning_picks.py).

The stop is on the spread's own P&L, per unit, and only ever moves up (a profit ladder):
    start                      stop at a loss of 50% of max loss
    peak P&L >= 30% of max profit   stop moves to breakeven (0)
    peak P&L >= 50% of max profit   stop locks in 25% of max profit
    peak P&L >= 70% of max profit   stop locks in 50% of max profit
When P&L is at or below the stop on 2 checks in a row (about a minute apart), the spread is closed
automatically through kite/safe_exit.py: short legs are bought back and confirmed filled before longs
are sold, with repriced limit orders. If a buy-back cannot fill, the longs are kept and the exit is retried
on the next checks. Each stop move and exit goes to Telegram.

The trade's "wrong if" level is also watched: from 15:20 IST, if the underlying is beyond the level the
idea named (e.g. below support), the spread is closed as invalidated, whatever the P&L.

Stock options are physically settled, so managed stock positions are also closed at 14:00 IST on expiry
day. Index spreads are cash settled and are left to expire.

State lives in data/trailing_stops.json so a restart never forgets an open position. A position whose
legs are no longer in Kite's net positions (closed by hand) is marked closed and you are told.
"""
from __future__ import annotations

import json
import logging
import math
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

logger = logging.getLogger("scanner.trail_stop")

STATE_FILE = Path(__file__).resolve().parent.parent / "data" / "trailing_stops.json"
HEARTBEAT_FILE = Path(__file__).resolve().parent.parent / "data" / "trail_heartbeat.json"
INITIAL_STOP_FRACTION = 0.5                  # of max loss
LADDER = ((0.70, 0.50), (0.50, 0.25), (0.30, 0.0))   # (peak as share of max profit, stop as share of max profit)
CONFIRMATIONS = 2
INVALIDATION_CHECK_MIN = 15 * 60 + 20       # "close beyond the level" is judged near the close
STOCK_EXPIRY_EXIT_MIN = 14 * 60              # 14:00 IST on expiry day
MARKET_OPEN_MIN, MARKET_CLOSE_MIN = 9 * 60 + 15, 15 * 60 + 30
TICK = 0.05

_lock = threading.Lock()
_hits: dict[str, int] = {}          # REST path: consecutive breach checks
_hit_since: dict[str, float] = {}   # stream path: when the current breach began (epoch seconds)
_held_at: dict[str, float] = {}     # stream path: last Kite net-position check per position
CONFIRM_GAP_SEC = 60                # stream path: a breach must hold this long before the stop closes
# Algorithm overhaul 4/4: the initial (-50%) stop is noisy on 5+ day spreads, so it needs longer confirmation.
INITIAL_CONFIRM_SEC = 300           # stream path: the initial stop must hold for 5 minutes
INITIAL_CONFIRMATIONS = 5           # REST path: five consecutive breach checks
WIDE_QUOTE_PCT = 5.0                # a leg whose bid-ask is wider than this share of mid is not a reliable price
INTRADAY_CHECK_SEC = 300            # how often the 15-minute candles are read for the intraday invalidation rule
INTRADAY_START_MIN = 9 * 60 + 30
_intraday_at: dict[str, float] = {}
HELD_CHECK_SEC = 30


# ── Pure rules (tested) ──────────────────────────────────────────

def ladder_stop(peak: float, max_profit: float, max_loss: float, current_stop: float | None) -> float:
    """New stop (P&L per unit) for a peak P&L. Never lower than the current stop."""
    stop = -INITIAL_STOP_FRACTION * max_loss
    if max_profit and max_profit > 0:
        for at, lock in LADDER:
            if peak >= at * max_profit:
                stop = lock * max_profit
                break
    return stop if current_stop is None else max(stop, current_stop)


def spread_value(legs: list[dict], prices: dict[str, float]) -> float:
    """Value per unit of holding the spread: longs minus shorts, per lot-quantity unit."""
    return sum((1 if l["transaction_type"] == "BUY" else -1) * prices[l["tradingsymbol"]] for l in legs)


from kite.safe_exit import close_legs, net_positions as _net, remaining, round_tick  # noqa: E402,F401


def stage_name(stop: float, max_profit: float, max_loss: float) -> str:
    if stop < 0:
        return f"initial (−{INITIAL_STOP_FRACTION:.0%} of max loss)"
    if stop == 0:
        return "breakeven"
    return f"locks {stop / max_profit:.0%} of max profit" if max_profit else "locked"


# ── State ────────────────────────────────────────────────────────

def load() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, default=str), encoding="utf-8")
    tmp.replace(STATE_FILE)


def open_positions() -> dict:
    return {k: v for k, v in load().items() if v.get("status") == "open"}


def _fill_price(kite, order_id: str, fallback: float) -> float:
    try:
        hist = kite.order_history(order_id)
        avg = hist[-1].get("average_price") if hist else None
        return float(avg) if avg else fallback
    except Exception:
        return fallback


def register(kite, proposal, meta: dict) -> dict:
    """Start trailing a placed proposal. meta: max_profit/max_loss per unit, lot, lots, kind, expiry, symbol."""
    legs = []
    for l in proposal.legs:
        legs.append({"tradingsymbol": l.tradingsymbol, "exchange": l.exchange,
                     "transaction_type": l.transaction_type, "quantity": l.quantity,
                     "entry_price": _fill_price(kite, l.order_id, l.price) if l.order_id else l.price})
    entry = spread_value(legs, {l["tradingsymbol"]: l["entry_price"] for l in legs})
    better = (-entry) - meta["entry_net"]     # net credit gained (or debit saved) by the actual fills
    max_profit = max(meta["max_profit"] + better, 0.0)
    max_loss = max(meta["max_loss"] - better, 0.0)
    rec = {"proposal_id": proposal.proposal_id, "symbol": meta["symbol"], "kind": meta["kind"],
           "strategy": proposal.strategy, "expiry": meta["expiry"], "lot": meta["lot"], "lots": meta["lots"],
           "legs": legs, "entry_value": round(entry, 2), "max_profit": round(max_profit, 2),
           "max_loss": round(max_loss, 2), "peak": 0.0,
           "stop": round(-INITIAL_STOP_FRACTION * max_loss, 2), "status": "open",
           "opened": datetime.now().isoformat(timespec="seconds"), "invalidation": meta.get("invalidation", ""),
           "spot_key": meta.get("spot_key"), "invalid_below": meta.get("invalid_below"),
           "invalid_above": meta.get("invalid_above"), "journal_trade_id": getattr(proposal, "journal_trade_id", "")}
    with _lock:
        st = load()
        st[proposal.proposal_id] = rec
        save(st)
    return rec


def status_text() -> str:
    pos = open_positions()
    if not pos:
        return "No positions on a trailing stop."
    lines = []
    for p in pos.values():
        q = p["lot"] * p["lots"]
        lines.append(f"{p['symbol']} {p['strategy']} ({p['proposal_id']}): peak ₹{p['peak'] * q:,.0f}, "
                     f"stop ₹{p['stop'] * q:,.0f} [{stage_name(p['stop'], p['max_profit'], p['max_loss'])}]")
    return "Trailing stops\n" + "\n".join(lines)


# ── Live loop (called about once a minute) ───────────────────────

def _book(kite, legs):
    keys = [f"{l['exchange']}:{l['tradingsymbol']}" for l in legs]
    q = kite.quote(keys)
    out = {}
    for l, k in zip(legs, keys):
        d = q.get(k, {}) or {}
        depth = d.get("depth") or {}
        bid = ((depth.get("buy") or [{}])[0]).get("price") or None
        ask = ((depth.get("sell") or [{}])[0]).get("price") or None
        ltp = d.get("last_price") or None
        mid = (bid + ask) / 2 if bid and ask else ltp
        out[l["tradingsymbol"]] = {"bid": bid, "ask": ask, "ltp": ltp, "mark": mid}
    return q, keys, out


def _still_held(kite, legs) -> bool:
    net = _net(kite)
    if net is None:
        return True                     # unknown: assume held, never act on a failed read
    return any(remaining(legs, net).values())


def close_position(kite, order_mgr, rec: dict, reason: str) -> str:
    """Close through kite/safe_exit.py. On success the record is closed; on failure it stays open and the
    exit is retried on the next confirmed stop check."""
    res = close_legs(kite, order_mgr, rec["legs"], tag="STS-TRAIL-EXIT")
    if res["ok"]:
        with _lock:
            st = load()
            if rec["proposal_id"] in st:
                st[rec["proposal_id"]].update(status="closed", exit_reason=reason,
                                              exit_fills={k: list(v) for k, v in res["fills"].items()},
                                              closed=datetime.now().isoformat(timespec="seconds"))
                save(st)
    return res["message"] + ("" if res["ok"] else " Will retry on the next checks.")


def _beat(now: datetime) -> None:
    """Shows the stop loop is alive. deploy/healthcheck.sh alerts if it goes quiet with stops open."""
    try:
        HEARTBEAT_FILE.write_text(json.dumps({"at": now.replace(tzinfo=None).isoformat(timespec="seconds"),
                                              "open": len(open_positions())}), encoding="utf-8")
    except Exception as e:
        logger.warning(f"Trail heartbeat not written: {e}")


def invalidated(rec: dict, spot: float | None) -> str | None:
    """The idea's numeric "wrong if" level, if the underlying is beyond it."""
    if not spot:
        return None
    if rec.get("invalid_below") and spot < rec["invalid_below"]:
        return f"{spot:,.2f} is below {rec['invalid_below']:,.2f}"
    if rec.get("invalid_above") and spot > rec["invalid_above"]:
        return f"{spot:,.2f} is above {rec['invalid_above']:,.2f}"
    return None


def two_closes_beyond(candles: list[dict], rec: dict) -> str | None:
    """Intraday invalidation: the last two completed 15-minute closes both beyond the "wrong if" level."""
    if len(candles) < 2:
        return None
    last_two = [c["close"] for c in candles[-2:]]
    if rec.get("invalid_below") and all(c < rec["invalid_below"] for c in last_two):
        return f"two 15-minute closes below {rec['invalid_below']:,.2f}"
    if rec.get("invalid_above") and all(c > rec["invalid_above"] for c in last_two):
        return f"two 15-minute closes above {rec['invalid_above']:,.2f}"
    return None


def wide_quote(book: dict, limit_pct: float = WIDE_QUOTE_PCT) -> bool:
    """True when any leg with both a bid and an ask has a spread wider than limit_pct of its mid."""
    for row in book.values():
        bid, ask = row.get("bid"), row.get("ask")
        if bid and ask and ask >= bid:
            mid = (bid + ask) / 2
            if mid and (ask - bid) / mid * 100 > limit_pct:
                return True
    return False


def _candles15(kite, key: str | None, now: datetime) -> list[dict]:
    """Completed 15-minute candles of the underlying today, oldest first. Empty if they cannot be read."""
    if not key:
        return []
    try:
        token = (kite.ltp([key]) or {}).get(key, {}).get("instrument_token")
        if not token:
            return []
        start = now.replace(hour=9, minute=15, second=0, microsecond=0)
        n = now.replace(tzinfo=None)
        rows = kite.historical_data(token, start.replace(tzinfo=None), n, "15minute") or []
        # A candle starting at or before now minus 15 minutes has closed.
        return [r for r in rows if r.get("date") and r["date"].replace(tzinfo=None) <= n - timedelta(minutes=15)]
    except Exception as e:
        logger.warning(f"15-minute candles not read for {key}: {e}")
        return []


def _spot(kite, key: str | None) -> float | None:
    if not key:
        return None
    try:
        return ((kite.quote([key]) or {}).get(key) or {}).get("last_price")
    except Exception:
        return None


def tick(kite, order_mgr, notify, now: datetime | None = None, today: date | None = None,
         feed=None) -> list[dict]:
    """One pass over the open positions. feed (live stream): legs -> {symbol: {"mark": price}}, or None when a leg
    has no fresh tick. With a feed, the stop confirms after a breach lasting CONFIRM_GAP_SEC; without one (REST),
    after CONFIRMATIONS consecutive checks, as before."""
    from scanner.options_chain import now_ist, today_ist
    from core.freshness import stale_keys
    now = now or now_ist()
    today = today or today_ist()
    m = now.hour * 60 + now.minute
    if kite is None or order_mgr is None or not (MARKET_OPEN_MIN <= m < MARKET_CLOSE_MIN):
        return []
    _beat(now)
    events = []
    for pid, rec in open_positions().items():
        try:
            q = rec["lot"] * rec["lots"]
            due = feed is None or now.timestamp() - _held_at.get(pid, 0) >= HELD_CHECK_SEC
            if due:
                _held_at[pid] = now.timestamp()
            if due and not _still_held(kite, rec["legs"]):
                with _lock:
                    st = load()
                    st[pid].update(status="closed_outside", closed=now.isoformat(timespec="seconds"))
                    save(st)
                notify(f"{rec['symbol']} {rec['strategy']} ({pid}) is no longer in your Kite positions. "
                       "Stopped trailing it.")
                events.append({"pid": pid, "event": "closed_outside"})
                continue
            if (rec["kind"] == "stock" and rec["expiry"] == today.isoformat() and m >= STOCK_EXPIRY_EXIT_MIN):
                res = close_position(kite, order_mgr, rec, "stock expiry day")
                notify(f"EXPIRY EXIT · {rec['symbol']} ({pid}): stock options settle by delivery, so the spread "
                       f"was closed at 14:00. {res}")
                events.append({"pid": pid, "event": "expiry_exit"})
                continue
            if m >= INVALIDATION_CHECK_MIN and not rec.get("invalid_checked") == today.isoformat():
                spot = _spot(kite, rec.get("spot_key"))
                why = invalidated(rec, spot)
                if spot and not why:
                    with _lock:              # judged once a day; an invalidated one retries until closed
                        st = load()
                        st[pid]["invalid_checked"] = today.isoformat()
                        save(st)
                if why:
                    res = close_position(kite, order_mgr, rec, "thesis invalidated")
                    notify(f"INVALIDATED · {rec['symbol']} {rec['strategy']} ({pid}): {why} near the close, "
                           f"which is what the idea said would prove it wrong. {res}")
                    events.append({"pid": pid, "event": "invalidated"})
                    continue
            if (m >= INTRADAY_START_MIN and (rec.get("invalid_below") or rec.get("invalid_above"))
                    and now.timestamp() - _intraday_at.get(pid, 0) >= INTRADAY_CHECK_SEC):
                _intraday_at[pid] = now.timestamp()
                why = two_closes_beyond(_candles15(kite, rec.get("spot_key"), now), rec)
                if why:
                    res = close_position(kite, order_mgr, rec, "thesis invalidated (intraday)")
                    notify(f"INVALIDATED INTRADAY · {rec['symbol']} {rec['strategy']} ({pid}): {why}. "
                           f"That is the idea's wrong-if level, so the spread was closed. {res}")
                    events.append({"pid": pid, "event": "invalidated_intraday"})
                    continue
            if feed is not None:
                book = feed(rec["legs"])
                if book is None:
                    continue             # a leg has no fresh tick: no action on this pass
            else:
                quotes, keys, book = _book(kite, rec["legs"])
                if stale_keys(quotes, keys):
                    continue             # never act on stale prices
            if any(b["mark"] is None for b in book.values()):
                continue
            pnl = spread_value(rec["legs"], {s: b["mark"] for s, b in book.items()}) - rec["entry_value"]
            peak = max(rec["peak"], pnl)
            stop = ladder_stop(peak, rec["max_profit"], rec["max_loss"], rec["stop"])
            if stop > rec["stop"] + 1e-9:
                from scanner.sessions import quiet
                quiet(notify, f"STOP MOVED · {rec['symbol']} {rec['strategy']} ({pid})\n"
                       f"P&L ₹{pnl * q:,.0f}, peak ₹{peak * q:,.0f}. New stop ₹{stop * q:,.0f} "
                       f"({stage_name(stop, rec['max_profit'], rec['max_loss'])}).")
                events.append({"pid": pid, "event": "stop_moved", "stop": stop})
            if peak != rec["peak"] or stop != rec["stop"]:
                with _lock:
                    st = load()
                    st[pid].update(peak=round(peak, 2), stop=round(stop, 2))
                    save(st)
            if pnl <= stop:
                if wide_quote(book):
                    continue             # a wide book is not a reliable price: neither a hit nor a reset
                initial = stop < 0       # the -50% initial stop needs longer confirmation than the ladder stops
                if feed is None:
                    _hits[pid] = _hits.get(pid, 0) + 1
                    confirmed = _hits[pid] >= (INITIAL_CONFIRMATIONS if initial else CONFIRMATIONS)
                else:
                    since = _hit_since.setdefault(pid, now.timestamp())
                    confirmed = now.timestamp() - since >= (INITIAL_CONFIRM_SEC if initial else CONFIRM_GAP_SEC)
                if confirmed:
                    _hits.pop(pid, None)
                    _hit_since.pop(pid, None)
                    res = close_position(kite, order_mgr, {**rec, "stop": stop}, "trailing stop")
                    notify(f"STOP HIT · {rec['symbol']} {rec['strategy']} ({pid})\n"
                           f"P&L ₹{pnl * q:,.0f} reached the stop ₹{stop * q:,.0f} "
                           f"({stage_name(stop, rec['max_profit'], rec['max_loss'])}). {res}")
                    events.append({"pid": pid, "event": "stop_hit"})
            else:
                _hits.pop(pid, None)
                _hit_since.pop(pid, None)
        except Exception as e:
            logger.warning(f"Trailing stop check failed for {pid}: {e}")
    return events
