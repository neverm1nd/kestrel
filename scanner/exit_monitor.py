"""
WebSocket position monitor for open option positions.

Reads the live stream's quotes (no Kite polling for prices) every few seconds in market hours and works out,
per placed option position:
  - MTM from the latest LTP, and the profit lock (scanner/profit_lock.py, state in data/risk_exits.json)
  - hard stop (scanner/exit_rules.py)
  - net delta and the two-tier gamma guard for 0-1 DTE (Black-Scholes delta from the live price)
  - the kill switch: day loss at the configured limit closes every open option position

Action policy (config exits.auto_execute_exits):
  - false (default): hard stop, profit lock and gamma tier 2 send an alert with a one-tap "Exit now" button.
    Gamma tier 1 is always a warning only.
  - true: hard stop, profit lock and gamma tier 2 close the position automatically.
  - The kill switch always closes everything automatically.

Nothing is closed while the feed is stale (no tick for STALE_SEC). The monitor says so once.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import date

from scanner import exit_rules as xr
from scanner import options_chain as oc
from scanner import position_risk as prk
from scanner import profit_lock as pl

logger = logging.getLogger(__name__)

POLL_SEC = 5
STALE_SEC = 60
NET_REFRESH_SEC = 30
OPEN_MIN, CLOSE_MIN = 9 * 60 + 15, 15 * 60 + 30
MAX_ATTEMPTS = 3
INDEX_TOKEN = {"NIFTY": 256265, "BANKNIFTY": 260105, "SENSEX": 265}
EXIT_ON_AUTO = ("hardstop", "lock", "gamma2", "tech_st15", "tech_vwap5")   # tech_*: scanner/chart_gate.py

_lock = threading.Lock()
_status: dict = {"running": False, "positions": [], "feed": None, "updated": None, "day_pnl": None}
_net: dict = {"at": 0.0, "rows": {}}
_feed_seen: dict = {"at": 0.0, "fresh": False}
_day: dict = {"day": None, "alerted": set(), "kill_done": False, "stale_told": False, "attempts": {}}


def in_market_hours(now) -> bool:
    return now.weekday() < 5 and OPEN_MIN <= now.hour * 60 + now.minute < CLOSE_MIN


def _sign_qty(leg: dict) -> int:
    q = int(leg.get("quantity") or 0)
    return q if leg.get("transaction_type") == "BUY" else -q


def position_mtm(legs: list[dict]) -> float:
    """Rupee MTM from leg dicts with qty (signed), avg and ltp."""
    return round(sum((l["ltp"] - l["avg"]) * l["qty"] for l in legs), 2)


def evaluate(pos: dict, spot: float | None, dte: int, cfg: dict) -> dict:
    """Pure: the rule results for one position. pos: {legs: [{qty, avg, ltp, strike, is_call, delta}], max_profit,
    expiry, lock}. Returns the MTM, the hard stop, the gamma tier, and the next profit lock."""
    legs = pos["legs"]
    mtm = position_mtm(legs)
    entry = [{"quantity": l["qty"], "average_price": l["avg"]} for l in legs]
    c = xr.classify(entry)
    shorts = [{"strike": l["strike"], "delta": l.get("delta")} for l in legs if l["qty"] < 0]
    tier, why = xr.gamma_tier(spot, shorts, dte, cfg)
    lock = pl.next_lock(pos.get("lock"), mtm, pos.get("max_profit"))
    return {
        "mtm": mtm,
        "kind": c["kind"],
        "premium": c["premium"],
        "hard_stop": xr.hard_stop_breached(mtm, c["kind"], c["premium"], dte, cfg),
        "stop_at": -xr.hard_stop_loss(c["kind"], c["premium"], dte, cfg),
        "gamma_tier": tier,
        "gamma_why": why,
        "lock": lock,
        "lock_hit": lock is not None and mtm <= lock,
        "net_delta": round(sum((l.get("delta") or 0) * l["qty"] for l in legs), 2),
    }


def triggers(ev: dict) -> list[tuple[str, str]]:
    """(key, text) for each rule that has fired on this evaluation, most serious first."""
    out = []
    if ev["hard_stop"]:
        out.append(("hardstop", f"hard stop: MTM Rs {ev['mtm']:,.0f} is past Rs {ev['stop_at']:,.0f}"))
    if ev["lock_hit"]:
        out.append(("lock", f"profit lock: MTM Rs {ev['mtm']:,.0f} fell to the locked Rs {ev['lock']:,.0f}"))
    if ev["gamma_tier"] == 2:
        out.append(("gamma2", f"gamma guard tier 2: {ev['gamma_why']}"))
    elif ev["gamma_tier"] == 1:
        out.append(("gamma1", f"gamma warning: {ev['gamma_why']}"))
    return out


TECH_TTL_SEC = 60
_tech: dict = {}   # underlying -> (epoch seconds, chart facts): one candle read a minute, not every 5-second pass


def _technical(kite, under: str, direction, strategy, now) -> list:
    """Chart exit alerts for an open directional position (scanner/chart_gate.py). Credit spreads get none."""
    from scanner import chart_gate
    if not under or strategy not in chart_gate.DIRECTIONAL_STRATEGIES or direction not in ("bullish", "bearish"):
        return []
    hit = _tech.get(under)
    if hit is None or now.timestamp() - hit[0] >= TECH_TTL_SEC:
        hit = (now.timestamp(), chart_gate.facts_for(kite, under, now))
        _tech[under] = hit
    return chart_gate.exit_flags(hit[1], direction)


def plan_actions(keys: list[tuple[str, str]], alerted: set, auto_exit: bool) -> dict:
    """Which fired rules to alert on and whether to exit. Each rule alerts once per position per day."""
    new = [(k, t) for k, t in keys if k not in alerted]
    exit_now = auto_exit and any(k in EXIT_ON_AUTO for k, _ in new)
    return {"alert": new, "exit": exit_now and any(k in EXIT_ON_AUTO for k, _ in new)}


def kill_switch_action(day_pnl, cfg: dict, done: bool) -> bool:
    """True when the kill switch should close everything now (once per day)."""
    return (not done) and xr.kill_switch_breached(day_pnl, cfg=cfg)


# ── Live side ───────────────────────────────────────────────────

def _instrument_rows(kite) -> dict[str, dict]:
    from scanner import options_chain as oc
    return {r["tradingsymbol"]: r for r in oc._instruments(kite) if r.get("tradingsymbol")}


def _net_rows(kite) -> dict[str, dict]:
    now = time.time()
    if now - _net["at"] > NET_REFRESH_SEC or not _net["rows"]:
        rows = (kite.positions() or {}).get("net", []) or []
        _net.update(at=now, rows={r["tradingsymbol"]: r for r in rows})
    return _net["rows"]


def _open_props(om, today: date) -> list[dict]:
    out = []
    for p in om.get_proposals(status="placed") or []:
        exp = p.get("expiry")
        if not exp or any(not str(l.get("tradingsymbol", "")).endswith(("CE", "PE")) for l in p.get("legs", [])):
            continue
        if date.fromisoformat(str(exp)[:10]) >= today:
            out.append(p)
    return out


def tick_once(kite, om, stream, notify, now=None) -> dict:
    """One pass. Returns the status it recorded (also used by tests and the status endpoint)."""
    from scanner.options_chain import now_ist
    from scanner import risk_exit_monitor as rem
    from scanner import trail_stop
    from kite.safe_exit import close_legs
    now = now or now_ist()
    today = now.date()
    if _day["day"] != today:
        _day.update(day=today, alerted=set(), kill_done=False, stale_told=False, attempts={})
    with _lock:
        _status.update(updated=now.isoformat(timespec="seconds"))
    if kite is None or om is None or stream is None or not in_market_hours(now):
        return dict(_status, reason="outside market hours or not connected")
    cfg = xr.load_config()
    from core import automation_mode
    if not automation_mode.automated():
        cfg = dict(cfg, auto_execute_exits=False)   # manual mode: alerts only; kill switch and square-off unchanged
    props = _open_props(om, today)
    inst = _instrument_rows(kite)
    net = _net_rows(kite)

    # Live quotes: every option leg and the index spot.
    want = {}
    for p in props:
        for l in p["legs"]:
            row = inst.get(l["tradingsymbol"])
            if row and row.get("instrument_token"):
                want[int(row["instrument_token"])] = l["tradingsymbol"]
    for tok in INDEX_TOKEN.values():
        want.setdefault(tok, None)
    # Trailing-stop legs are subscribed too, so their prices come off the stream as well.
    trail_recs = trail_stop.open_positions()
    for rec in trail_recs.values():
        for l in rec.get("legs", []):
            row = inst.get(l["tradingsymbol"])
            if row and row.get("instrument_token"):
                want[int(row["instrument_token"])] = l["tradingsymbol"]
    stream.set_monitor_tokens(list(want))
    snap = stream.snapshot(list(want))
    fresh = {tok: v for tok, v in snap.items() if now.timestamp() - v.get("ts", 0) <= STALE_SEC}
    _feed_seen.update(at=now.timestamp(), fresh=bool(fresh))

    # Kill switch: intraday MTM across the account.
    day_pnl = None
    try:
        from core import kite_funds, risk_health
        day_pnl = kite_funds.intraday_mtm(kite)
        risk_health.record_ok(time.time())
    except Exception as e:
        from core import risk_health
        risk_health.record_fail(e)
        logger.warning(f"Kill switch P&L not read: {e}")
    if kill_switch_action(day_pnl, cfg, _day["kill_done"]):
        _day["kill_done"] = True
        closed = []
        for p in props:
            res = close_legs(kite, om, [dict(l) for l in p["legs"]], tag="KILL-SWITCH")
            closed.append(f"{p['proposal_id']}: {res['message']}")
        try:                                     # manual option positions too (owner decision)
            from scanner import manual_expiry as me
            kestrel_syms = {l["tradingsymbol"] for p in props for l in p["legs"]}
            manual = me.manual_option_rows(net, inst, kestrel_syms)
            if manual:
                res = close_legs(kite, om, me.close_legs_for(manual), tag="KILL-SWITCH")
                closed.append(f"manual positions ({len(manual)}): {res['message']}")
        except Exception as e:
            closed.append(f"manual positions: not closed ({e}). Close them in the Kite app.")
        notify(f"KILL SWITCH · day P&L Rs {day_pnl:,.0f} reached the -Rs {cfg['kill_switch_daily_loss_inr']:,.0f} "
               "limit. Closing every open option position.\n" + "\n".join(closed) if closed else
               f"KILL SWITCH · day P&L Rs {day_pnl:,.0f}. No open option positions.")
    rows_out = []
    state = rem._load()
    changed = False
    spot = None
    tok_spot = {}
    for name, tok in INDEX_TOKEN.items():
        if tok in fresh:
            tok_spot[name] = fresh[tok]["ltp"]
    for p in props:
        pid, under = p["proposal_id"], p.get("underlying", "")
        st = state.setdefault(pid, {"lock": None, "exited": False, "attempts": 0})
        if st.get("exited"):
            continue
        legs = []
        ok_feed = True
        done = {k for (q, k) in _day["alerted"] if q == pid}
        for l in p["legs"]:
            row = inst.get(l["tradingsymbol"]) or {}
            held = net.get(l["tradingsymbol"]) or {}
            qty = int(held.get("quantity") or 0) or _sign_qty(l)
            if qty == 0:
                continue
            tok = row.get("instrument_token")
            v = fresh.get(int(tok)) if tok else None
            if v is None:
                ok_feed = False
                break
            avg = float(held.get("average_price") or l.get("price") or 0)
            is_call = l["tradingsymbol"].endswith("CE")
            legs.append({"tradingsymbol": l["tradingsymbol"], "exchange": l.get("exchange", "NFO"),
                         "product": held.get("product") or "MIS", "qty": qty, "avg": avg,
                         "ltp": float(v["ltp"]), "strike": float(row.get("strike") or 0), "is_call": is_call})
        if not ok_feed:
            # Checked before "no legs left": a stale leg is not a closed position.
            if not _day["stale_told"]:
                _day["stale_told"] = True
                notify("Feed stale: no live price for an open leg in the last minute. Nothing is closed until the feed returns.")
            continue
        if not legs:
            st.update(exited=True)
            changed = True
            continue
        expiry = date.fromisoformat(str(p["expiry"])[:10])
        dte = (expiry - today).days
        spot = tok_spot.get(under)
        t = prk.years_to_expiry(expiry, now)
        for l in legs:
            iv = oc.implied_vol(l["ltp"], spot, l["strike"], t, l["is_call"]) if spot and l["strike"] else None
            l["delta"] = prk.delta_bs(spot, l["strike"], t, iv, l["is_call"]) if spot and l["strike"] else None
        # Positions on the trailing stop (scanner/trail_stop.py) keep its ladder: no second profit lock here.
        trailed = pid in trail_stop.open_positions()
        ev = evaluate({"legs": legs, "max_profit": None if trailed else p.get("max_profit_inr"),
                       "lock": st.get("lock")},
                      spot if dte <= 1 else None, dte, cfg)
        if ev["lock"] != st.get("lock"):
            st["lock"] = ev["lock"]
            changed = True
            notify(f"{pid} {under}: trailing stop moved. MTM Rs {ev['mtm']:,.0f}, locked Rs {ev['lock']:,.0f}.", silent=True)
        tech = _technical(kite, under, p.get("direction"), p.get("strategy"), now)
        plan = plan_actions(triggers(ev) + tech, done, cfg["auto_execute_exits"])
        for key, _ in plan["alert"]:
            _day["alerted"].add((pid, key))
        if plan["exit"]:
            att = _day["attempts"].get(pid, 0)
            if att < MAX_ATTEMPTS:
                _day["attempts"][pid] = att + 1
                reason = "; ".join(t for k, t in plan["alert"] if k in EXIT_ON_AUTO) or "rule fired"
                res = close_legs(kite, om, [{"tradingsymbol": l["tradingsymbol"], "exchange": l["exchange"],
                                             "transaction_type": "BUY" if l["qty"] > 0 else "SELL",
                                             "quantity": abs(l["qty"]), "product": l["product"]} for l in legs],
                                 tag="RISK-EXIT")
                if res["ok"]:
                    st["exited"] = True
                    changed = True
                    notify(f"EXIT {pid} {under} ({reason}). {res['message']}")
                else:
                    notify(f"Exit {pid} not complete, attempt {att + 1} of {MAX_ATTEMPTS}: {res['message']}")
                continue
        for key, text in plan["alert"]:
            if key in EXIT_ON_AUTO and not cfg["auto_execute_exits"]:
                notify(f"{pid} {under}: {text}. Exit alert only (auto_execute_exits is off).",
                       [[{"text": f"Exit {pid} now", "callback_data": f"exitpos:{pid}"}]])
            else:
                notify(f"{pid} {under}: {text}.")
        rows_out.append({"proposal_id": pid, "underlying": under, "dte": dte, "mtm": ev["mtm"],
                         "net_delta": ev["net_delta"], "gamma_tier": ev["gamma_tier"], "lock": ev["lock"],
                         "hard_stop": ev["hard_stop"]})
    if changed:
        rem._save(state)
    if trail_recs:
        # Trailing stop on the live feed: mark = mid of the top of book, last price when the book is empty.
        def feed(legs):
            out = {}
            for l in legs:
                row = inst.get(l["tradingsymbol"]) or {}
                tok = row.get("instrument_token")
                v = fresh.get(int(tok)) if tok else None
                if v is None:
                    return None
                bid, ask, ltp = v.get("bid"), v.get("ask"), v.get("ltp")
                mark = (bid + ask) / 2 if bid and ask and ask >= bid else ltp
                out[l["tradingsymbol"]] = {"mark": mark, "bid": bid, "ask": ask, "ltp": ltp}
            return out
        try:
            trail_stop.tick(kite, om, notify, now, today, feed=feed)
        except Exception as e:
            logger.warning(f"Trailing stop on the live feed failed: {e}")
    try:                                   # manual option positions: alert only, never an order
        from scanner import manual_expiry as me
        kestrel_syms = {l["tradingsymbol"] for p in props for l in p["legs"]}
        groups = me.manual_groups(net, inst, kestrel_syms, today)
        if groups:
            me.run(groups, tok_spot, today, notify, _day["alerted"], cfg)
    except Exception as e:
        logger.warning(f"Manual position alerts failed: {e}")
    with _lock:
        _status.update(positions=rows_out, feed="live" if fresh else "no ticks", day_pnl=day_pnl,
                       auto_execute_exits=cfg["auto_execute_exits"], reason=None)
    return dict(_status)


def feed_healthy(now_epoch: float | None = None) -> bool:
    """True when the last pass read fresh ticks. The Telegram REST fallback for the trailing stop waits for this to fail."""
    import time as _t
    now_epoch = _t.time() if now_epoch is None else now_epoch
    return bool(_feed_seen["fresh"]) and now_epoch - _feed_seen["at"] < 60


def status() -> dict:
    with _lock:
        return dict(_status)


def _loop(get_stream, get_kite, get_om, notify) -> None:
    from scanner.options_chain import now_ist
    with _lock:
        _status["running"] = True
    while True:
        try:
            tick_once(get_kite(), get_om(), get_stream(), notify, now_ist())
        except Exception as e:
            logger.warning(f"Exit monitor pass failed: {e}")
        time.sleep(POLL_SEC)


def start(get_stream, get_kite, get_om, notify) -> threading.Thread:
    t = threading.Thread(target=_loop, args=(get_stream, get_kite, get_om, notify), name="exit-monitor", daemon=True)
    t.start()
    return t
