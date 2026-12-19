"""One reader for Kite funds, intraday P&L and today's orders. Every screen (Today, Trade, Journal) and the
loss-limit check reads these numbers through here, so they agree.

Definitions:
- intraday_mtm: sum of each net position's m2m (today's mark-to-market; for carried positions it is measured
  from yesterday's close). Falls back to Kite's pnl only when m2m is missing.
- realised / unrealised: Kite's per-position fields. For carried positions these are measured from entry.
- used_margin: Kite's utilised debits, clamped at 0. Negative debits (span/intraday credit release) are not
  shown as negative margin.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

from scanner.position_risk import day_pnl


def inr_signed(v) -> str:
    """Rupee amount with an explicit sign in front of the rupee sign: +₹27,320, -₹51,491, ₹0."""
    v = float(v or 0)
    sign = "+" if v > 0 else "-" if v < 0 else ""
    return f"{sign}₹{abs(v):,.0f}"


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def build(margins: dict, positions: dict, orders: list) -> dict:
    """Pure: turns Kite's raw margins, positions and orders into the shared view."""
    eq = (margins or {}).get("equity") or {}
    avail = eq.get("available") or {}
    util = eq.get("utilised") or {}
    available = _num(avail.get("live_balance") or avail.get("cash"))
    used_raw = _num(util.get("debits"))
    used = max(0.0, used_raw)
    denom = used + available
    used_pct = round(used / denom * 100, 1) if denom > 0 else None

    net = (positions or {}).get("net", []) or []
    mtm = sum(day_pnl(p) for p in net)
    realised = sum(_num(p.get("realised")) for p in net)
    unrealised = sum(_num(p.get("unrealised")) for p in net)
    open_count = sum(1 for p in net if (p.get("quantity") or 0) != 0)

    rows = []
    for o in orders or []:
        rows.append({
            "time": str(o.get("order_timestamp") or o.get("exchange_timestamp") or "")[11:19],
            "tradingsymbol": o.get("tradingsymbol"),
            "transaction_type": o.get("transaction_type"),
            "quantity": o.get("quantity"),
            "price": o.get("average_price") or o.get("price"),
            "status": o.get("status"),
            "order_id": o.get("order_id"),
        })
    rows.sort(key=lambda r: r["time"] or "", reverse=True)
    return {
        "authenticated": True,
        "available": available,
        "used_margin_raw": used_raw,
        "used_margin": used,
        "used_pct": used_pct,
        "intraday_mtm": round(mtm, 2),
        "realised": round(realised, 2),
        "unrealised": round(unrealised, 2),
        "open_positions": open_count,
        "orders": rows,
        "orders_complete": sum(1 for r in rows if r["status"] == "COMPLETE"),
        "orders_rejected": sum(1 for r in rows if r["status"] == "REJECTED"),
    }


def spread_margin(kite, legs: list[dict], fallback: float) -> tuple[float, str]:
    """(required margin, source). The hedged SPAN + exposure margin Kite reports for the legs as one basket,
    with the existing positions taken into account. Falls back to the spread's max loss if that call fails."""
    basket = [{"exchange": l["exchange"], "tradingsymbol": l["tradingsymbol"],
               "transaction_type": l["transaction_type"], "variety": "regular",
               "product": l.get("product", "MIS"), "order_type": l.get("order_type", "LIMIT"),
               "quantity": int(l["quantity"]), "price": float(l.get("price") or 0), "trigger_price": 0}
              for l in legs]
    try:
        res = kite.basket_order_margins(basket, consider_positions=True) or {}
        total = (res.get("final") or {}).get("total") or (res.get("initial") or {}).get("total")
        if total and float(total) > 0:
            return float(total), "basket_order_margins"
        raise ValueError("no margin total in the response")
    except Exception as e:
        logger.warning(f"Basket margin not read, using the spread's max loss: {e}")
        return float(fallback), "max loss (basket margin unavailable)"


MARGIN_BUFFER = 1.15      # a proposal needs available cash of at least 1.15x the margin its spread requires


def margin_ok(available: float | None, required: float, buffer: float = MARGIN_BUFFER) -> tuple[bool, str]:
    """(ok, reason). Refused when cash cannot be read, or when it is under buffer x required."""
    if available is None:
        return False, "Kite's available margin could not be read, so the margin check cannot pass"
    need = required * buffer
    if available < need:
        return False, (f"Available margin Rs {available:,.0f} is under {buffer:.2f}x the Rs {required:,.0f} "
                       f"this spread needs (Rs {need:,.0f})")
    return True, ""


# Several callers (exit monitor every 5 s, risk checks, dashboard) ask for the same figure. Each fetch is three
# Kite calls, and Kite rate-limits them. A short cache lets them share one read.
FETCH_TTL_SEC = 10.0
_cache: dict = {"at": 0.0, "kite_id": None, "view": None}


def fetch(kite) -> dict:
    """Reads Kite and builds the shared view. Reuses a read from the last FETCH_TTL_SEC seconds."""
    import time
    now = time.monotonic()
    if (_cache["view"] is not None and _cache["kite_id"] == id(kite)
            and now - _cache["at"] < FETCH_TTL_SEC):
        return _cache["view"]
    view = build(kite.margins() or {}, kite.positions() or {}, kite.orders() or [])
    _cache.update(at=now, kite_id=id(kite), view=view)
    return view


def intraday_mtm(kite) -> float:
    """Today's MTM across net positions, the same figure the screens show."""
    return fetch(kite)["intraday_mtm"]
