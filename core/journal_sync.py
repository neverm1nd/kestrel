"""
Keep the journal in step with Kite. Called about once a minute in market hours.

A journal trade that is open ("entered" or "partial") is marked "exited" once none of its filled legs is
still held in Kite's net positions, however it was closed: trailing stop, flatten, expiry exit, entry
unwind, or by hand in Kite. P&L is Kite's own figure for those contracts (realised, since entry), so it is
exact unless the same contract was also traded outside this trade. If the contracts have already dropped
out of Kite's positions (closed on an earlier day while Kestrel was off), the trade is closed with P&L
unknown and you are told to fill it in.

The risk limits read these rows: open-position count, same-direction count, weekly and monthly P&L and
drawdown all depend on exits being recorded.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime

from core import charges as chg
from core import exit_refs

logger = logging.getLogger(__name__)

OPEN_STATUSES = ("entered", "partial")


def _filled_legs(legs: list[dict]) -> list[dict]:
    out = []
    for l in legs or []:
        q = int(l.get("filled_quantity") or 0)
        if not q and l.get("kite_status") == "COMPLETE":
            q = int(l.get("quantity") or 0)
        if q > 0:
            out.append({**l, "quantity": q})
    return out


def trade_costs(legs: list[dict], net: dict[str, dict], exit_day: date) -> dict:
    """Charges and slippage for one closed trade. legs: filled legs (quantity, average_price, price, transaction_type,
    tradingsymbol, exchange). net: Kite net positions by symbol. Slippage is in Rs, positive = cost:
      entry: fill vs the proposal price (buys above it, sells below it cost money);
      exit: closing fill vs the exit reference mid recorded at the first quote of the close.
    exit_slippage is None when no reference was recorded for a contract."""
    per_sym: dict[str, dict] = {}
    for l in legs:
        sym = l["tradingsymbol"]
        row = net.get(sym) or {}
        agg = per_sym.setdefault(sym, {"exchange": l.get("exchange", "NFO"), "orders": 0,
                                        "buy_value": float(row.get("buy_value") or 0),
                                        "sell_value": float(row.get("sell_value") or 0)})
        agg["orders"] += 1
    charges_total = 0.0
    for sym, a in per_sym.items():
        charges_total += chg.estimate(a["buy_value"], a["sell_value"], a["orders"], a["exchange"])["total"]

    entry_cost = 0.0
    exit_cost = 0.0
    exit_measured = False
    for l in legs:
        qty = int(l.get("quantity") or 0)
        fill = float(l.get("average_price") or 0)
        ref_entry = float(l.get("price") or 0)
        if qty and fill and ref_entry:
            entry_cost += ((fill - ref_entry) if l["transaction_type"] == "BUY" else (ref_entry - fill)) * qty
        sym, exch = l["tradingsymbol"], l.get("exchange", "NFO")
        row = net.get(sym) or {}
        ref = exit_refs.get(exch, sym, exit_day)
        closing = "SELL" if l["transaction_type"] == "BUY" else "BUY"
        if closing == "SELL":
            qn, val = int(row.get("sell_quantity") or 0), float(row.get("sell_value") or 0)
        else:
            qn, val = int(row.get("buy_quantity") or 0), float(row.get("buy_value") or 0)
        if ref and qn:
            exit_fill = val / qn
            exit_measured = True
            exit_cost += ((exit_fill - ref["ref"]) if closing == "BUY" else (ref["ref"] - exit_fill)) * qty
    return {
        "charges": round(charges_total, 2),
        "entry_slippage": round(entry_cost, 2),
        "exit_slippage": round(exit_cost, 2) if exit_measured else None,
    }


def _exit_reason(notes: str) -> str:
    m = re.search(r"Proposal (\w+)", notes or "")
    if m:
        try:
            from scanner import trail_stop
            rec = trail_stop.load().get(m.group(1))
            if rec and rec.get("exit_reason"):
                return rec["exit_reason"]
        except Exception:
            pass
    return "closed (detected from Kite positions)"


def sync(kite, journal, now: datetime | None = None) -> list[dict]:
    """Returns the trades it closed: [{"id", "pnl", "known"}]."""
    now = now or datetime.now()
    try:
        net_rows = (kite.positions() or {}).get("net", []) or []
    except Exception as e:
        logger.warning(f"Journal sync: positions unavailable: {e}")
        _ingest_manual(kite, journal, now)
        return []
    net = {p["tradingsymbol"]: p for p in net_rows}
    conn = journal._conn()
    rows = conn.execute(
        f"SELECT id, legs, notes FROM trades WHERE status IN ({','.join('?' * len(OPEN_STATUSES))})", OPEN_STATUSES
    ).fetchall()
    conn.close()
    closed = []
    for tid, legs_json, notes in rows:
        try:
            d = {"legs": json.loads(legs_json or "[]"), "notes": notes or ""}
        except json.JSONDecodeError:
            continue
        legs = _filled_legs(d.get("legs") or [])
        if not legs:
            continue
        held = any(
            (int(net.get(l["tradingsymbol"], {}).get("quantity") or 0) > 0 if l["transaction_type"] == "BUY"
             else int(net.get(l["tradingsymbol"], {}).get("quantity") or 0) < 0)
            for l in legs)
        if held:
            continue
        present = [l for l in legs if l["tradingsymbol"] in net]
        known = len(present) == len(legs)
        pnl = round(sum(float(net[l["tradingsymbol"]].get("pnl") or 0) for l in present), 2) if known else 0.0
        reason = _exit_reason(d.get("notes", ""))
        note = (f"Closed {now:%Y-%m-%d %H:%M}: {reason}. P&L from Kite positions."
                if known else f"Closed {now:%Y-%m-%d %H:%M}: legs no longer in Kite positions; P&L unknown, "
                              "enter it from your Kite P&L statement.")
        journal.ensure_snapshot(tid)  # keeps the Day Trend read from entry, if the trade lacks one
        costs = trade_costs(legs, net, now.date()) if known else {"charges": 0.0, "entry_slippage": 0.0,
                                                                  "exit_slippage": None}
        net_pnl = round(pnl - costs["charges"], 2) if known else pnl
        journal.update_trade(tid, status="exited", pnl_gross=pnl, pnl_net=net_pnl, exit_reason=reason,
                             charges_inr=costs["charges"], brokerage=costs["charges"],
                             entry_slippage_inr=costs["entry_slippage"],
                             exit_slippage_inr=costs["exit_slippage"] or 0.0,
                             exit_ts=now.isoformat(timespec="seconds"),
                             notes=((d.get("notes") or "") + " | " + note).strip(" |"))
        closed.append({"id": tid, "pnl": net_pnl, "gross": pnl, "charges": costs["charges"], "known": known})
        logger.info(f"Journal: trade {tid} closed, P&L {pnl:+,.0f}{'' if known else ' (unknown)'}")
    _ingest_manual(kite, journal, now)
    return closed


def _ingest_manual(kite, journal, now: datetime) -> None:
    try:
        from core import manual_journal
        manual_journal.ingest(kite, journal, now.date().isoformat())
    except Exception as e:
        logger.warning(f"Manual trades not journaled: {e}")
