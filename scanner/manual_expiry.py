"""Expiry-day alerts for MANUAL option positions (opened in the Kite app, not by Kestrel).

Alert only. This module never places, changes or closes an order, and its messages carry no buttons. It applies the
same rules as for Kestrel's own positions (hard stop, gamma guard), from exit_monitor.evaluate and triggers. Profit
locks do not apply, since there is no planned profit for a manual position. Each alert is sent once per day per rule.
"""
from __future__ import annotations

from datetime import date


def manual_groups(net: dict, inst: dict, kestrel_symbols: set, today: date) -> dict[str, list[dict]]:
    """Open option positions that Kestrel did not place, grouped by underlying and expiry.
    net: tradingsymbol -> Kite net position row. inst: tradingsymbol -> instrument row."""
    groups: dict[str, list[dict]] = {}
    for sym, row in net.items():
        qty = int(row.get("quantity") or 0)
        if qty == 0 or sym in kestrel_symbols:
            continue
        meta = inst.get(sym) or {}
        kind = meta.get("instrument_type")
        if kind not in ("CE", "PE"):
            continue
        exp = meta.get("expiry")
        if not isinstance(exp, date) or exp < today:
            continue
        under = str(meta.get("name") or "")
        key = f"{under}|{exp.isoformat()}"
        groups.setdefault(key, []).append({
            "tradingsymbol": sym, "underlying": under, "expiry": exp, "qty": qty,
            "avg": float(row.get("average_price") or 0), "ltp": float(row.get("last_price") or 0),
            "strike": float(meta.get("strike") or 0), "is_call": kind == "CE", "delta": None,
        })
    return groups


def run(groups: dict[str, list[dict]], tok_spot: dict, today: date, notify, alerted: set, cfg: dict) -> list[str]:
    """Evaluate each manual group and send each new alert once. Returns the rule keys alerted on."""
    from scanner import exit_monitor as em   # imported here: exit_monitor imports this module in tick_once
    sent: list[str] = []
    for key, legs in groups.items():
        under, _ = key.split("|", 1)
        expiry = legs[0]["expiry"]
        dte = (expiry - today).days
        spot = tok_spot.get(under)
        ev = em.evaluate({"legs": legs, "max_profit": None, "lock": None}, spot if dte <= 1 else None, dte, cfg)
        for rule, text in em.triggers(ev):
            if rule == "lock":            # no planned profit for a manual position, so no profit lock
                continue
            akey = ("manual", key, rule)
            if akey in alerted:
                continue
            alerted.add(akey)
            sent.append(rule)
            notify(f"MANUAL {under} {expiry.isoformat()}: {text}. Alert only: Kestrel did not change any order. "
                   "Close or adjust it in the Kite app if you want.")
    return sent


def manual_option_rows(net: dict, inst: dict, kestrel_symbols: set) -> list[dict]:
    """Every open option position Kestrel did not place, any expiry. Used by the kill switch."""
    rows = []
    for sym, row in net.items():
        qty = int(row.get("quantity") or 0)
        if qty == 0 or sym in kestrel_symbols:
            continue
        if (inst.get(sym) or {}).get("instrument_type") not in ("CE", "PE"):
            continue
        rows.append({"tradingsymbol": sym, "exchange": row.get("exchange") or "NFO",
                     "product": row.get("product") or "NRML", "qty": qty})
    return rows


def close_legs_for(rows: list[dict]) -> list[dict]:
    """Legs in the form kite.safe_exit.close_legs takes: a long is sold, a short is bought back."""
    return [{"tradingsymbol": r["tradingsymbol"], "exchange": r["exchange"], "product": r["product"],
             "transaction_type": "SELL" if r["qty"] > 0 else "BUY", "quantity": abs(r["qty"])} for r in rows]
