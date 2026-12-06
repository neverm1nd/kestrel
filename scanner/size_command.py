"""/size in Telegram: how many lots, and the 50/25/25 pyramid plan, from the account and the stop.

  /size NIFTY26D0926000CE buy 120 stop 90      exact contract
  /size NIFTY 26000 CE buy stop 90             nearest expiry; price left out = live price
  /size GOLDM FUT buy 127800 stop 127500       nearest future
Read-only: looks up the contract and its price, never places an order.
"""
from __future__ import annotations

import re
from datetime import date

USAGE = ("Usage: /size SYMBOL [buy|sell] [price] stop PRICE\n"
         "e.g. /size NIFTY 26000 CE buy 120 stop 90 · /size NIFTY26D0926000CE buy stop 90 · "
         "/size GOLDM FUT buy stop 127500")


def parse(text: str) -> dict:
    t = text.strip().split()[1:]
    words = [w.upper() for w in t]
    if "STOP" not in words or words.index("STOP") == len(words) - 1:
        raise ValueError("give a stop: ... stop PRICE")
    i = words.index("STOP")
    stop = float(words[i + 1])
    head = words[:i]
    side = "BUY"
    if "SELL" in head:
        side, head = "SELL", [w for w in head if w != "SELL"]
    head = [w for w in head if w != "BUY"]
    # Forms: SYM [PRICE] · NAME FUT [PRICE] · NAME STRIKE CE|PE [PRICE]
    price = None
    num = bool(head) and re.fullmatch(r"\d+(\.\d+)?", head[-1]) is not None
    if num and (len(head) == 2 and head[0] not in ("CE", "PE") or len(head) == 3 and head[1] == "FUT"
                or len(head) == 4):
        price = float(head[-1])
        head = head[:-1]
    if not head:
        raise ValueError("give a contract")
    return {"symbol": head, "side": side, "price": price, "stop": stop}


def find(symbol: list[str], instruments: dict[str, dict], today: date | None = None) -> dict | None:
    today = today or date.today()
    if len(symbol) == 1 and symbol[0] in instruments:
        return instruments[symbol[0]]
    name = symbol[0]
    if len(symbol) == 2 and symbol[1] == "FUT":
        want = lambda r: r.get("instrument_type") == "FUT"
    elif len(symbol) == 3 and symbol[2] in ("CE", "PE"):
        k = float(symbol[1])
        want = lambda r: r.get("instrument_type") == symbol[2] and float(r.get("strike") or 0) == k
    else:
        return None
    rows = [r for r in instruments.values() if r.get("name") == name and want(r)
            and r.get("expiry") and r["expiry"] >= today]
    return min(rows, key=lambda r: r["expiry"]) if rows else None


def run(kite, text: str) -> str:
    from core import account_pnl, sizing
    from scanner import position_guard, trade_quality as tq
    try:
        req = parse(text)
    except Exception as e:
        return f"{e}.\n{USAGE}"
    if kite is None:
        return "Kite is not logged in: the contract and price cannot be looked up."
    value = account_pnl.account_value()
    pct = float((tq.load_plan().get("risk") or {}).get("max_position_risk_pct") or 0.5)
    if not value:
        return "No account value recorded yet (it is saved at each close)."
    inst = find(req["symbol"], position_guard._instrument_map(kite))
    if not inst:
        return f"Contract not found: {' '.join(req['symbol'])}.\n{USAGE}"
    per_lot = sizing.units_per_lot(inst)
    if not per_lot:
        return f"{inst['tradingsymbol']}: rupees per point per lot unknown for this MCX contract."
    price = req["price"]
    if price is None:
        key = f"{inst['exchange']}:{inst['tradingsymbol']}"
        price = float(((kite.ltp([key]) or {}).get(key) or {}).get("last_price") or 0)
        if not price:
            return f"No live price for {inst['tradingsymbol']}: give the price."
    tick = float(inst.get("tick_size") or 0.05)
    try:
        p = sizing.plan(req["side"], price, req["stop"], per_lot, sizing.budget(value, pct), tick)
    except ValueError as e:
        return f"{inst['tradingsymbol']} at {price:g}, stop {req['stop']:g}: {e}."
    return sizing.plan_text(inst["tradingsymbol"], p, value, pct)
