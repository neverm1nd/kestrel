"""
One way to close option positions, used by every exit path (trailing stop, flatten, expiry exit, entry unwind).

Rules:
- Short legs are bought back first, and each buy-back must be confirmed FILLED before any long is sold.
  If a buy-back cannot be filled, the longs are kept, so the position stays hedged.
- Quantities come from Kite's net positions (what you actually hold), never more than the leg's own size,
  so two exit paths acting on the same spread cannot sell a long twice.
- Each closing order uses the product (MIS or NRML) of the position it closes. Kite keeps MIS and NRML
  positions apart: closing an MIS position with an NRML order would open a new position instead.
- Only one close runs at a time (a process-wide lock).
- No MARKET orders: Zerodha restricts them on stock options. Each order is a limit priced through the book,
  repriced further on each attempt; the last attempt is at the exchange's circuit limit, which fills like a
  market order where one is allowed.
"""
from __future__ import annotations

import logging
import math
import threading
import time

logger = logging.getLogger(__name__)

EXIT_LOCK = threading.RLock()
TICK = 0.05
STEPS = (0.05, 0.15, 0.35)          # fraction through the touch price, per attempt; then the circuit limit
WAIT_SEC = 8                         # per attempt
CANCEL_WAIT_SEC = 6
TERMINAL = ("COMPLETE", "REJECTED", "CANCELLED")
SLEEP = time.sleep                   # tests replace this
DEFAULT_PRODUCT = "NRML"             # when Kite does not say (older rows) or the caller gives none


def round_tick(x: float, up: bool) -> float:
    n = x / TICK
    return round((math.ceil(n - 1e-9) if up else math.floor(n + 1e-9)) * TICK, 2)


def remaining(legs: list[dict], net: dict[str, int]) -> dict[str, int]:
    """Quantity of each leg still held, from Kite net positions. Never more than the leg's own quantity."""
    out = {}
    for l in legs:
        q = net.get(l["tradingsymbol"], 0)
        held = q if l["transaction_type"] == "BUY" else -q
        out[l["tradingsymbol"]] = max(0, min(held, int(l["quantity"])))
    return out


def net_by_product(kite) -> dict[tuple[str, str], int] | None:
    """{(symbol, product): net quantity}. MIS and NRML of one symbol are separate positions in Kite."""
    try:
        out: dict[tuple[str, str], int] = {}
        for p in (kite.positions() or {}).get("net", []):
            key = (p["tradingsymbol"], p.get("product") or DEFAULT_PRODUCT)
            out[key] = out.get(key, 0) + int(p.get("quantity") or 0)
        return out
    except Exception as e:
        logger.warning(f"Could not read positions: {e}")
        return None


def net_positions(kite) -> dict[str, int] | None:
    """{symbol: net quantity}, all products added together."""
    by = net_by_product(kite)
    if by is None:
        return None
    out: dict[str, int] = {}
    for (sym, _), q in by.items():
        out[sym] = out.get(sym, 0) + q
    return out


def close_units(legs: list[dict], netp: dict[tuple[str, str], int]) -> list[tuple[dict, str, int]]:
    """(leg, product, quantity) to close: what is held in each product on the leg's side, at most the leg's size."""
    units, pool = [], dict(netp)              # pool is used up as legs claim it: no holding is closed twice
    for l in legs:
        need = int(l["quantity"])
        for (sym, prod) in sorted(pool):
            if sym != l["tradingsymbol"] or need <= 0:
                continue
            q = pool[(sym, prod)]
            held = q if l["transaction_type"] == "BUY" else -q
            if held > 0:
                take = min(held, need)
                units.append((l, prod, take))
                need -= take
                pool[(sym, prod)] = q - take if l["transaction_type"] == "BUY" else q + take
    return units


def limit_price(q: dict, side: str, step: int) -> float | None:
    """Price for attempt `step` (0-based). side is the exit order's side. None when there is no price at all."""
    depth = q.get("depth") or {}
    bid = ((depth.get("buy") or [{}])[0]).get("price") or 0
    ask = ((depth.get("sell") or [{}])[0]).get("price") or 0
    ltp = q.get("last_price") or 0
    upper, lower = q.get("upper_circuit_limit") or 0, q.get("lower_circuit_limit") or 0
    if side == "BUY":
        if step >= len(STEPS) and upper:
            return round_tick(upper, False)
        ref = ask or ltp
        if not ref:
            return round_tick(upper, False) if upper else None
        p = round_tick(ref * (1 + STEPS[min(step, len(STEPS) - 1)]), True)
        return min(p, round_tick(upper, False)) if upper else p
    if step >= len(STEPS) and lower:
        return max(TICK, round_tick(lower, True))
    ref = bid or ltp
    if not ref:
        return max(TICK, round_tick(lower, True)) if lower else None
    p = max(TICK, round_tick(ref * (1 - STEPS[min(step, len(STEPS) - 1)]), False))
    return max(p, round_tick(lower, True)) if lower else p


def order_state(kite, order_id: str) -> tuple[str, int, float]:
    try:
        h = kite.order_history(order_id) or []
        last = h[-1] if h else {}
        return (last.get("status") or "UNKNOWN", int(last.get("filled_quantity") or 0),
                float(last.get("average_price") or 0))
    except Exception:
        return "UNKNOWN", 0, 0.0


def wait_terminal(kite, order_id: str, timeout: float, sleep=None) -> tuple[str, int, float]:
    """Poll about once a second, `timeout` polls at most."""
    sleep = sleep or SLEEP
    st = ("UNKNOWN", 0, 0.0)
    for i in range(max(1, int(timeout))):
        st = order_state(kite, order_id)
        if st[0] in TERMINAL:
            return st
        if i < int(timeout) - 1:
            sleep(1)
    return st


def close_one(kite, order_mgr, sym: str, exch: str, side: str, qty: int, tag: str, sleep=None,
              product: str = DEFAULT_PRODUCT, worst: float | None = None) -> dict:
    """Fill `qty` of one contract with limits stepped through the book (a market order with protection).
    worst: never buy above / sell below this price (entries use it to cap slippage).
    Returns filled quantity, average price and the last order id."""
    sleep = sleep or SLEEP
    key = f"{exch}:{sym}"
    filled, value, last_err, last_oid = 0, 0.0, "", None
    for step in range(len(STEPS) + 1):
        left = qty - filled
        if left <= 0:
            break
        try:
            q = (kite.quote([key]) or {}).get(key) or {}
        except Exception as e:
            q, last_err = {}, f"quote failed: {e}"
        if step == 0:
            from core import exit_refs
            exit_refs.record(exch, sym, side, q)
        price = limit_price(q, side, step)
        if price is None:
            last_err = "no price in the order book"
            sleep(2)
            continue
        if worst is not None:
            price = min(price, round_tick(worst, False)) if side == "BUY" else max(price, round_tick(worst, True))
        res = order_mgr.place_exit_order(tradingsymbol=sym, transaction_type=side, quantity=left, price=price,
                                         order_type="LIMIT", exchange=exch, tag=tag, product=product)
        if not res.get("success"):
            last_err = res.get("error") or "order not accepted"
            continue
        oid = res["order_id"]
        last_oid = oid
        status, fq, avg = wait_terminal(kite, oid, WAIT_SEC, sleep)
        if status not in TERMINAL:
            try:
                kite.cancel_order(variety=kite.VARIETY_REGULAR, order_id=oid)
            except Exception as e:
                logger.warning(f"Cancel of {oid} failed: {e}")
            status, fq, avg = wait_terminal(kite, oid, CANCEL_WAIT_SEC, sleep)
            if status not in TERMINAL:
                # Still live: do not send another order on top of it.
                filled += fq
                value += fq * avg
                last_err = f"order {oid} still open after cancel ({status})"
                break
        if status == "REJECTED":
            last_err = f"order {oid} rejected"
        filled += fq
        value += fq * avg
    return {"filled": filled, "avg": round(value / filled, 2) if filled else 0.0, "error": last_err,
            "order_id": last_oid}


def close_legs(kite, order_mgr, legs: list[dict], tag: str, use_net: bool = True, sleep=None) -> dict:
    """
    legs: the position's legs as entered: tradingsymbol, exchange, transaction_type (BUY = long), quantity.
    use_net: size from Kite's net positions (normal); False closes exactly the given quantities (entry unwind,
    where positions may not have updated yet).
    Returns {"ok", "message", "fills": {symbol: (qty, avg)}}.
    """
    with EXIT_LOCK:
        if use_net:
            netp = net_by_product(kite)
            if netp is None:
                return {"ok": False, "fills": {}, "message": "Could not read positions from Kite, so nothing was sent."}
            units = close_units(legs, netp)
        else:
            units = [(l, l.get("product") or DEFAULT_PRODUCT, int(l["quantity"])) for l in legs if int(l["quantity"]) > 0]
        fills = {}

        def _add(sym, r):
            q0, a0 = fills.get(sym, (0, 0.0))
            q1 = q0 + r["filled"]
            fills[sym] = (q1, round((q0 * a0 + r["filled"] * r["avg"]) / q1, 2) if q1 else 0.0)

        shorts = [u for u in units if u[0]["transaction_type"] == "SELL"]
        longs = [u for u in units if u[0]["transaction_type"] == "BUY"]
        for l, prod, qty in shorts:
            r = close_one(kite, order_mgr, l["tradingsymbol"], l.get("exchange", "NFO"), "BUY", qty, tag, sleep, prod)
            _add(l["tradingsymbol"], r)
            if r["filled"] < qty:
                return {"ok": False, "fills": fills,
                        "message": (f"Buy-back of {l['tradingsymbol']} filled {r['filled']} of {qty} "
                                    f"({r['error'] or 'not filled'}). Long legs were NOT sold, so the position "
                                    "stays hedged. Check Kite now.")}
        for l, prod, qty in longs:
            r = close_one(kite, order_mgr, l["tradingsymbol"], l.get("exchange", "NFO"), "SELL", qty, tag, sleep, prod)
            _add(l["tradingsymbol"], r)
            if r["filled"] < qty:
                return {"ok": False, "fills": fills,
                        "message": (f"Shorts closed, but the sale of {l['tradingsymbol']} filled {r['filled']} "
                                    f"of {qty} ({r['error'] or 'not filled'}). The rest is a long option only "
                                    "(no extra risk). Check Kite.")}
        if not fills:
            return {"ok": True, "fills": {}, "message": "Nothing left to close."}
        n_s = len({u[0]["tradingsymbol"] for u in shorts})
        n_l = len({u[0]["tradingsymbol"] for u in longs})
        return {"ok": True, "fills": fills,
                "message": f"Closed: {n_s} short leg(s) bought back and confirmed, then {n_l} long leg(s) sold."}
