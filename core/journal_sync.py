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
from datetime import datetime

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
        journal.update_trade(tid, status="exited", pnl_gross=pnl, pnl_net=pnl, exit_reason=reason,
                             exit_ts=now.isoformat(timespec="seconds"),
                             notes=((d.get("notes") or "") + " | " + note).strip(" |"))
        closed.append({"id": tid, "pnl": pnl, "known": known})
        logger.info(f"Journal: trade {tid} closed, P&L {pnl:+,.0f}{'' if known else ' (unknown)'}")
    return closed
