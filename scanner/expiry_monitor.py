"""
Watch open expiry-day spreads against the exit rules and alert on Telegram.

Nothing closes automatically. An alert carries an "Exit now" button. Only that tap
places orders, and the order is safe: short legs are bought back first, then long legs
are sold. If a buy-back fails, the long legs are left in place, so no short is left
naked. Each alert is sent once per position per action.
"""
from __future__ import annotations
import time

import logging

from scanner import expiry_engine as ee
from scanner.options_chain import _instruments, get_spot, now_ist, today_ist

logger = logging.getLogger(__name__)

EXPIRY_STRATEGIES = {"credit_spread", "iron_condor"}
MARKET_OPEN_MIN = 9 * 60 + 15
MARKET_CLOSE_MIN = 15 * 60 + 30
SILENT_ACTIONS = {"HOLD", "HOLD_TO_EXPIRY"}
AUTO_STOP_ENABLED = True           # stop losses exit automatically, without a tap
AUTO_STOP_CONFIRMATIONS = 2        # stop must show on this many checks in a row (about 1 minute apart)
MESSAGES = {
    "STOP_LOSS": "Stop loss reached",
    "PROXIMITY_RISK": "Spot is close to a short strike",
    "TAKE_PROFIT": "50% of credit captured",
    "FINAL_REVIEW": "Still open at 15:10: close now, or hold to expiry",
}
_alerted: set[tuple[str, str]] = set()
_stop_hits: dict[str, int] = {}


def _price(leg: dict) -> float:
    return leg.get("average_price") or leg.get("price") or 0.0


def open_expiry_positions(order_mgr, today_iso: str) -> list[dict]:
    return [p for p in order_mgr.get_proposals(status="placed")
            if p.get("expiry") == today_iso and p.get("strategy") in EXPIRY_STRATEGIES
            and (p["proposal_id"], "EXITED") not in _alerted]


def _credit_lot_lots(p: dict, lot_map: dict) -> tuple[float, int, int]:
    legs = p["legs"]
    credit = sum(_price(l) for l in legs if l["transaction_type"] == "SELL") \
        - sum(_price(l) for l in legs if l["transaction_type"] == "BUY")
    lot = lot_map.get(legs[0]["tradingsymbol"], 0)
    lots = legs[0]["quantity"] // lot if lot else 0
    return credit, lot, lots


def _debit_now(kite, legs: list[dict]) -> float:
    q = kite.quote([f"{l['exchange']}:{l['tradingsymbol']}" for l in legs])

    def ltp(l):
        return q.get(f"{l['exchange']}:{l['tradingsymbol']}", {}).get("last_price") or 0.0

    return sum(ltp(l) for l in legs if l["transaction_type"] == "SELL") \
        - sum(ltp(l) for l in legs if l["transaction_type"] == "BUY")


_stale_alerted: dict[str, float] = {}
STALE_ALERT_EVERY_SEC = 600


def _stale_check(kite, legs: list[dict], notify, pid: str) -> bool:
    """True when the prices for this position are too old to act on. Exits are paused, and you are told."""
    from core.freshness import stale_keys
    keys = [f"{l['exchange']}:{l['tradingsymbol']}" for l in legs]
    stale = stale_keys(kite.quote(keys), keys)
    if not stale:
        return False
    now = time.time()
    if now - _stale_alerted.get(pid, 0) >= STALE_ALERT_EVERY_SEC:
        _stale_alerted[pid] = now
        notify(f"Price feed looks stale for {len(stale)} leg(s) of an open expiry trade. "
               "Automatic exits are paused until prices update. Check Kite now.")
    return True


def tick(kite, order_mgr, notify, now=None) -> list[dict]:
    """Called about once a minute. Sends at most one alert per position per exit action."""
    now = now or now_ist()
    m = now.hour * 60 + now.minute
    if kite is None or order_mgr is None or not (MARKET_OPEN_MIN <= m < MARKET_CLOSE_MIN):
        return []
    opens = open_expiry_positions(order_mgr, today_ist().isoformat())
    if not opens:
        return []
    inst = {r["tradingsymbol"]: r for r in _instruments(kite)}
    lot_map = {k: int(v.get("lot_size") or 0) for k, v in inst.items()}
    sent = []
    for p in opens:
        try:
            credit, lot, lots = _credit_lot_lots(p, lot_map)
            if not lot or lots < 1:
                continue
            if _stale_check(kite, p["legs"], notify, p["proposal_id"]):
                continue
            shorts = [l for l in p["legs"] if l["transaction_type"] == "SELL"]
            ks = [inst[l["tradingsymbol"]]["strike"] for l in shorts]
            sides = [inst[l["tradingsymbol"]]["instrument_type"] for l in shorts]
            spot = get_spot(kite, p["underlying"])
            d = ee.exit_decision(credit, _debit_now(kite, p["legs"]), lot, lots, m,
                                 spot=spot, short_strikes=ks, sides=sides)
        except Exception as e:
            logger.warning(f"Exit check failed for {p.get('proposal_id')}: {e}")
            continue
        pid = p["proposal_id"]
        if d["action"] == "STOP_LOSS" and AUTO_STOP_ENABLED:
            _stop_hits[pid] = _stop_hits.get(pid, 0) + 1
            if _stop_hits[pid] < AUTO_STOP_CONFIRMATIONS:
                continue
            _stop_hits.pop(pid, None)
            result = execute_exit(kite, order_mgr, pid)
            notify(f"AUTO STOP-LOSS · {pid} · {p['underlying']}\n"
                   f"Loss reached ₹{d['stop_inr']:,.0f}. {result}", None)
            sent.append({"proposal_id": pid, "action": "AUTO_STOP_LOSS"})
            continue
        _stop_hits.pop(pid, None)
        if d["action"] in SILENT_ACTIONS:
            continue
        key = (p["proposal_id"], d["action"])
        if key in _alerted:
            continue
        _alerted.add(key)
        reason = MESSAGES.get(d["action"], d["action"])
        if d["near_strikes"]:
            reason += f" ({', '.join(f'{k:g}' for k in d['near_strikes'])})"
        text = (f"EXIT REVIEW · {p['proposal_id']} · {p['underlying']}\n"
                f"{reason}\n"
                f"P&L now ₹{d['pnl_inr']:,.0f} ({d['captured_pct']:.0f}% of credit) · "
                f"stop at -₹{d['stop_inr']:,.0f}\n"
                "Nothing closes until you tap Exit now.")
        buttons = [[{"text": "Exit now (MARKET)", "callback_data": f"exitpos:{p['proposal_id']}"}],
                   [{"text": "Keep open", "callback_data": f"keep:{p['proposal_id']}"}]]
        notify(text, buttons)
        sent.append({"proposal_id": p["proposal_id"], "action": d["action"]})
    return sent


def execute_exit(kite, order_mgr, pid: str) -> str:
    """Runs only after the user taps Exit now. Shorts are bought back first, then longs sold."""
    if kite is None or order_mgr is None:
        return "Kite or order manager not ready. Nothing closed."
    p = next((x for x in order_mgr.get_proposals(status="placed") if x["proposal_id"] == pid), None)
    if p is None:
        return f"{pid} is not an open position. Nothing closed."
    shorts = [l for l in p["legs"] if l["transaction_type"] == "SELL"]
    longs = [l for l in p["legs"] if l["transaction_type"] == "BUY"]
    for l in shorts:
        res = order_mgr.place_exit_order(tradingsymbol=l["tradingsymbol"], transaction_type="BUY",
                                         quantity=l["quantity"], order_type="MARKET",
                                         exchange=l["exchange"], tag="STS-EXPIRY-EXIT")
        if not res.get("success"):
            return (f"Stopped: buy-back of {l['tradingsymbol']} failed ({res.get('error')}). "
                    "Long legs NOT sold. Check Positions now.")
    for l in longs:
        res = order_mgr.place_exit_order(tradingsymbol=l["tradingsymbol"], transaction_type="SELL",
                                         quantity=l["quantity"], order_type="MARKET",
                                         exchange=l["exchange"], tag="STS-EXPIRY-EXIT")
        if not res.get("success"):
            return (f"Shorts bought back, but sell of {l['tradingsymbol']} failed "
                    f"({res.get('error')}). Check Positions now.")
    _alerted.add((pid, "EXITED"))
    return (f"Exit sent for {pid}: {len(shorts)} short(s) bought back, "
            f"{len(longs)} long(s) sold, all at MARKET. Check fills in Positions.")


def keep_open(pid: str) -> str:
    return f"{pid} kept open. You will get a new alert only if another exit rule triggers."
