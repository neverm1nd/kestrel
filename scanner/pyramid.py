"""Pyramid plans for your MANUAL positions, with one-tap buttons in Telegram.

A plan starts when an open position (not one of Kestrel's own trades) has a stop-loss order covering all of
it: entry = average price, stop = the trigger, R = their distance. Full size = risk.max_position_risk_pct of
the account / risk per lot; what you hold counts as the first tranche and the rest is split into two adds.
  at +1R   alert: "move all stops to entry and add N lots"   [Do it] [Skip]
  at +2R   alert: "move all stops to +1R and add the rest"   [Do it] [Skip]
Nothing is sent to Kite until you tap Do it. On a tap Kestrel re-checks (plan unchanged, position still
open, price not back below the level, risk limits allow new trades), moves the stops first, buys the add
with a protected limit, then places a stop-loss for what filled. If moving a stop fails, nothing is added.
One-tap orders: NSE/BSE F&O only; MCX positions get the same alerts with instructions (MCX ticks differ).
Also warns when a tracked position grows while it is losing (averaging down).
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
from pathlib import Path

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "data" / "pyramids.json"
TAG_ADD, TAG_SL = "KST-PYR", "KST-PYRSL"
SL_BUFFER = 0.03            # stop-loss limit price this far beyond the trigger (3%)
MAX_ADD_SLIP = 0.03         # never pay more than 3% above the level for an add
REVERSAL_R = 0.25           # a tap is refused if price fell back more than 0.25R below the level
ONE_TAP_EXCHANGES = ("NFO", "BFO")
_lock = threading.Lock()


def _load(path: Path | None = None) -> dict:
    try:
        return json.loads((path or STATE).read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(d: dict, path: Path | None = None) -> None:
    p = path or STATE
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
    tmp.replace(p)


def _tick_round(x: float, tick: float) -> float:
    return round(round(x / tick) * tick, 2)


def stop_orders(orders: list[dict], sym: str, exit_side: str) -> list[dict]:
    return [o for o in orders or [] if o.get("tradingsymbol") == sym and o.get("transaction_type") == exit_side
            and o.get("order_type") in ("SL", "SL-M") and o.get("status") in ("TRIGGER PENDING", "OPEN")]


def new_plan(pos: dict, inst: dict, sl: list[dict], account_value: float, pct: float) -> dict | None:
    from core import sizing
    q = int(pos["quantity"])
    sign = 1 if q > 0 else -1
    per_lot = sizing.units_per_lot(inst)
    lot_qty = 1 if pos.get("exchange") == "MCX" else int(inst.get("lot_size") or 1)
    if not per_lot or not sl:
        return None
    entry = float(pos.get("average_price") or 0)
    stop = min(float(o["trigger_price"]) for o in sl) if sign > 0 else max(float(o["trigger_price"]) for o in sl)
    r = (entry - stop) * sign
    if r <= 0:
        return None                     # stop already at or past entry: nothing to pyramid
    tick = float(inst.get("tick_size") or 0.05)
    full = sizing.full_lots(entry, stop, per_lot, sizing.budget(account_value, pct))
    held = abs(q) // lot_qty
    rest = full - held
    adds = [a for a in ((rest + 1) // 2, rest - (rest + 1) // 2) if a > 0] if rest > 0 else []
    pid = hashlib.sha1(f"{pos['tradingsymbol']}|{pos.get('product')}|{entry}".encode()).hexdigest()[:8]
    return {"id": pid, "symbol": pos["tradingsymbol"], "exchange": pos.get("exchange"), "product": pos.get("product"),
            "side": "BUY" if sign > 0 else "SELL", "entry": entry, "stop": stop, "r": round(r, 4), "tick": tick,
            "lot_qty": lot_qty, "full_lots": full, "held_lots": held,
            "steps": [{"at": _tick_round(entry + sign * (i + 1) * r, tick), "lots": a,
                       "stop": _tick_round(entry + sign * i * r, tick)} for i, a in enumerate(adds)],
            "done": 0, "alerted": 0, "qty_seen": abs(q), "warned_avg_down": False}


def _buttons(p: dict, step: int) -> list:
    return [[{"text": "Do it", "callback_data": f"pyr:{p['id']}:{step}:go"},
             {"text": "Skip", "callback_data": f"pyr:{p['id']}:{step}:skip"}]]


def alert_text(p: dict, step: int, ltp: float) -> str:
    s = p["steps"][step - 1]
    unit = "lot" if s["lots"] == 1 else "lots"
    one_tap = p["exchange"] in ONE_TAP_EXCHANGES
    return (f"PYRAMID {p['symbol']} at {ltp:g} (level {s['at']:g}, +{step}R): move all stops to {s['stop']:g} "
            f"and add {s['lots']} {unit} with a stop at {s['stop']:g}. Full size {p['full_lots']} lots.\n"
            + ("Tap Do it: Kestrel moves the stops first, then buys with a limit at most 3% above the level, then "
               "places the stop for the new lots." if one_tap else
               "MCX: do this in Kite yourself (one-tap orders are for NSE/BSE F&O)."))


def tick(kite, send, kestrel_symbols: set, account_value: float | None, pct: float, path: Path | None = None) -> int:
    """Every minute in market hours. Starts plans, sends level alerts and averaging-down warnings."""
    from scanner import position_guard
    if kite is None or not account_value or not pct:
        return 0
    net = [p for p in (kite.positions() or {}).get("net", []) or []
           if p.get("quantity") and p["tradingsymbol"] not in kestrel_symbols]
    with _lock:
        state = _load(path)
        live = {f"{p['tradingsymbol']}|{p.get('product')}": p for p in net}
        for k in [k for k in state if k not in live]:
            del state[k]                                    # position closed: plan ends
        if not net:
            _save(state, path)
            return 0
        orders = kite.orders() or []
        insts = position_guard._instrument_map(kite)
        keys = [f"{p['exchange']}:{p['tradingsymbol']}" for p in net]
        ltps = {k: (v or {}).get("last_price") for k, v in (kite.ltp(keys) or {}).items()}
        sent = 0
        for k, pos in live.items():
            sign = 1 if pos["quantity"] > 0 else -1
            exit_side = "SELL" if sign > 0 else "BUY"
            sl = stop_orders(orders, pos["tradingsymbol"], exit_side)
            covered = sum(int(o.get("pending_quantity") or o.get("quantity") or 0) for o in sl) >= abs(pos["quantity"])
            p = state.get(k)
            if p is None:
                if covered:
                    p = new_plan(pos, insts.get(pos["tradingsymbol"]) or {}, sl, account_value, pct)
                    if p:
                        state[k] = p
                continue
            ltp = ltps.get(f"{pos['exchange']}:{pos['tradingsymbol']}")
            if not ltp:
                continue
            if abs(pos["quantity"]) > p["qty_seen"]:
                if (ltp - p["entry"]) * sign < 0 and not p["warned_avg_down"]:
                    send(f"WARNING {p['symbol']}: you added to a LOSING position (price {ltp:g}, entry {p['entry']:g}). "
                         "That is averaging down, the opposite of the plan: add only at the levels, after moving stops.")
                    p["warned_avg_down"] = True
                p["qty_seen"] = abs(pos["quantity"])
            nxt = p["done"] + 1
            if nxt <= len(p["steps"]) and p["alerted"] < nxt and (ltp - p["steps"][nxt - 1]["at"]) * sign >= 0:
                send(alert_text(p, nxt, ltp), _buttons(p, nxt) if p["exchange"] in ONE_TAP_EXCHANGES else None)
                p["alerted"] = nxt
                sent += 1
        _save(state, path)
    return sent


def _find(state: dict, pid: str) -> tuple[str | None, dict | None]:
    for k, p in state.items():
        if p.get("id") == pid:
            return k, p
    return None, None


def on_button(kite, order_mgr, risk, arg: str, path: Path | None = None, sleep=None) -> str:
    """arg = '<plan id>:<step>:go|skip'. Places orders only for 'go', after every check passes."""
    from kite import safe_exit
    pid, step_s, what = (arg.split(":") + ["", "", ""])[:3]
    step = int(step_s or 0)
    with _lock:
        state = _load(path)
        key, p = _find(state, pid)
        if p is None:
            return "That pyramid plan has ended (position closed). Nothing was sent."
        if p["done"] + 1 != step:
            return f"Step {step} is not the next step of {p['symbol']} (done: {p['done']}). Nothing was sent."
        if what == "skip":
            p["done"] = step                               # skipped: the next level stays available
            _save(state, path)
            return f"{p['symbol']}: step {step} skipped. Nothing was sent."
        if what != "go":
            return "Unknown action."
        if p["exchange"] not in ONE_TAP_EXCHANGES:
            return f"{p['symbol']}: one-tap orders are for NSE/BSE F&O. Do this step in Kite. Nothing was sent."
        if kite is None or order_mgr is None:
            return "Kite is not connected. Nothing was sent."
        s = p["steps"][step - 1]
        sign = 1 if p["side"] == "BUY" else -1
        exit_side = "SELL" if sign > 0 else "BUY"
        pos = next((x for x in (kite.positions() or {}).get("net", [])
                    if x["tradingsymbol"] == p["symbol"] and x.get("product") == p["product"] and x.get("quantity")), None)
        if pos is None or (1 if pos["quantity"] > 0 else -1) != sign:
            return f"{p['symbol']}: the position is no longer open. Nothing was sent."
        key_q = f"{p['exchange']}:{p['symbol']}"
        ltp = float(((kite.ltp([key_q]) or {}).get(key_q) or {}).get("last_price") or 0)
        if not ltp or (ltp - s["at"]) * sign < -REVERSAL_R * p["r"]:
            return (f"{p['symbol']}: price {ltp:g} has fallen back from the level {s['at']:g}. Not added "
                    "(adds only into strength). Nothing was sent.")
        if risk is not None:
            ok = risk.can_trade()
            if not ok.get("allowed"):
                return f"{p['symbol']}: not added, risk rules block new trades ({ok.get('reason')}). Nothing was sent."
        # 1) Move every stop on what you hold. If any modify fails, stop here: never add without it.
        sl = stop_orders(kite.orders() or [], p["symbol"], exit_side)
        if not sl:
            return f"{p['symbol']}: no stop-loss order found to move. Not added. Nothing was sent."
        trig = s["stop"]
        limit = _tick_round(trig * (1 - SL_BUFFER) if exit_side == "SELL" else trig * (1 + SL_BUFFER), p["tick"])
        moved = []
        for o in sl:
            try:
                kw = {"trigger_price": trig}
                if o.get("order_type") == "SL":
                    kw["price"] = limit
                kite.modify_order(variety="regular", order_id=o["order_id"], **kw)
                moved.append(o["order_id"])
            except Exception as e:
                return (f"{p['symbol']}: moving stop {o['order_id']} failed ({e}). "
                        + (f"Stops already moved: {', '.join(moved)}. " if moved else "")
                        + "Nothing was added.")
        # 2) The add, with a protected limit
        qty = s["lots"] * p["lot_qty"]
        worst = s["at"] * (1 + MAX_ADD_SLIP) if sign > 0 else s["at"] * (1 - MAX_ADD_SLIP)
        res = safe_exit.close_one(kite, order_mgr, p["symbol"], p["exchange"], p["side"], qty, TAG_ADD,
                                  sleep=sleep, product=p["product"], worst=worst)
        filled = int(res.get("filled") or 0)
        msg = [f"{p['symbol']}: stops moved to {trig:g} ({len(moved)} order(s))."]
        if filled:
            try:
                kite.place_order(variety="regular", exchange=p["exchange"], tradingsymbol=p["symbol"],
                                 transaction_type=exit_side, quantity=filled, order_type="SL",
                                 trigger_price=trig, price=limit, product=p["product"], tag=TAG_SL)
                msg.append(f"Added {filled} at {res['avg']:g}, stop-loss placed at {trig:g}.")
            except Exception as e:
                msg.append(f"Added {filled} at {res['avg']:g} BUT its stop-loss failed ({e}): place it in Kite now.")
        else:
            msg.append(f"The add did not fill within 3% of the level ({res.get('error') or 'no fill'}). Nothing added.")
        p["done"] = step
        p["qty_seen"] = abs(int(pos["quantity"])) + filled
        _save(state, path)
        return " ".join(msg)
