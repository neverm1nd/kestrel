"""
Forward test of the 9:30 picks. Every idea Kestrel prices is recorded, whether it was picked, sent,
approved or skipped, with what the model predicted (EV, POP, score) and the real bid-ask spread at the
time. Each trading day at 15:25 the open ideas are marked at the live mid price; after expiry they are
settled at the index or stock close. The same exit rules as the option backtest are replayed on the daily
marks, so "held to expiry" and "Kestrel's stop and ladder" are both measured.

Nothing here places orders. The point: after a few weeks, real out-of-sample numbers on whether the
model's EV and POP mean anything, and what the spread really costs, with no money at risk.

Data: data/forward.db (SQLite). One row per idea per day; first_seen marks the first day an idea (same
id and expiry) appeared, and the report counts only those, so a setup repeated for 5 days counts once.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

from core import costs, exit_rules

logger = logging.getLogger(__name__)

DB_FILE = Path(__file__).resolve().parent.parent / "data" / "forward.db"
MARK_FROM_MIN = 15 * 60 + 10          # mark open ideas at the live mid, once a day, just before the
MARK_TO_MIN = 15 * 60 + 14            # 15:15 square-off: the entry day's mark is the same-day (MIS) exit
SETTLE_FROM_MIN = 20 * 60 + 30        # after the 19:45 data update has the day's closes
SETTLE_FALLBACK_DAYS = 3              # no official close by then: settle at the 15:25 spot of expiry day
_lock = threading.Lock()
# Big-gap days: the index opened 1%+ away from yesterday's close. Over 2016-26 such days swung 20-30% more
# than India VIX implied (research/global_cues.py), so picks on them are flagged to see if they do worse.
BIG_GAP_PCT = 1.0
SLIP_MIN = 5                          # real fills needed before measured slippage is applied to paper results

SCHEMA = """
CREATE TABLE IF NOT EXISTS ideas (
  uid TEXT PRIMARY KEY, day TEXT, idea_id TEXT, symbol TEXT, setup TEXT, strategy TEXT, direction TEXT,
  expiry TEXT, legs TEXT, spot REAL, spot_key TEXT, lot INTEGER, net REAL, max_profit REAL, max_loss REAL,
  pop REAL, ev REAL, ev_net REAL, score REAL, pop_market REAL, edge TEXT, iv_rv REAL,
  entry_half_spread REAL, selected INTEGER, sent INTEGER, pid TEXT, taken INTEGER DEFAULT 0,
  skip_reason TEXT, first_seen INTEGER, invalid_below REAL, invalid_above REAL,
  status TEXT, marks TEXT DEFAULT '[]', pnl_hold REAL, pnl_kestrel REAL, exit_kestrel TEXT,
  cost_hold REAL, cost_kestrel REAL, settle_spot REAL, settled_day TEXT, pnl_eod REAL, cost_eod REAL
);
CREATE TABLE IF NOT EXISTS fills (real_pid TEXT PRIMARY KEY, day TEXT, paper_pid TEXT, symbol TEXT, play TEXT,
  legs INTEGER, model_half REAL, actual REAL, max_loss REAL, at TEXT);
CREATE TABLE IF NOT EXISTS pick_runs (day TEXT, slot TEXT, origin TEXT, ideas INTEGER, selected INTEGER,
  sent INTEGER, errors INTEGER, at TEXT, PRIMARY KEY (day, slot));
"""


def _db(path: Path | None = None) -> sqlite3.Connection:
    p = path or DB_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(p, timeout=10)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(ideas)")}
    for c, kind in (("pnl_eod", "REAL"), ("cost_eod", "REAL"), ("play", "TEXT"), ("slot", "TEXT"),
                    ("gap_pct", "REAL"), ("us_ret", "REAL"), ("day_band", "TEXT"), ("swing_mult", "REAL"),
                    ("events", "TEXT"), ("rotation", "TEXT"), ("blocked_by", "TEXT")):
        if c not in cols:
            con.execute(f"ALTER TABLE ideas ADD COLUMN {c} {kind}")
    return con


def _sign(leg) -> int:
    return 1 if leg["side"] == "B" else -1


def _intrinsic(leg, s: float) -> float:
    k = float(leg["strike"])
    return max(0.0, s - k) if leg["type"] == "C" else max(0.0, k - s)


# ── Recording ─────────────────────────────────────────────────────

def _flow(r) -> str:
    from core.rotation import flow_side
    return flow_side(r.get("rotation"), r.get("direction"))


def big_gap(gap) -> bool:
    return gap is not None and abs(gap) >= BIG_GAP_PCT


def open_gaps(kite, symbols) -> dict[str, float]:
    """Today's opening gap (%, open vs yesterday's close) of each index or stock, from one Kite quote."""
    from scanner.morning_picks import _spot_key
    keys = {s: _spot_key(s) for s in set(symbols)}
    try:
        q = kite.quote(list(keys.values())) or {}
    except Exception as e:
        logger.warning(f"Opening gaps not read: {e}")
        return {}
    out = {}
    for s, k in keys.items():
        o = (q.get(k) or {}).get("ohlc") or {}
        if (o.get("open") or 0) > 0 and (o.get("close") or 0) > 0:
            out[s] = round((o["open"] / o["close"] - 1) * 100, 2)
    return out


def us_move(day: date) -> float | None:
    """S&P 500 close-to-close move (%) of the last US session before `day` (it ends 01:30-02:30 IST)."""
    try:
        from levels import macro
        g = macro.load_global("SP500")
        c = g["close"][g.index < datetime(day.year, day.month, day.day)]
        return round((c.iloc[-1] / c.iloc[-2] - 1) * 100, 2) if len(c) >= 2 else None
    except Exception:
        return None


def gap_note(symbol: str, gap) -> str:
    """One line for a pick message on a big-gap day, else ''."""
    if not big_gap(gap):
        return ""
    return (f"big-gap day: {symbol} opened {gap:+.1f}% vs yesterday. Days like this swung 20-30% more than VIX "
            f"implied (2016-26); tracked separately in the report.")


def record(day: date, priced: dict, origin: str | None, sent: dict[str, str], post_skip: dict[str, str],
           db: Path | None = None, slot: str = "09:30", gaps: dict | None = None, us: float | None = None,
           days: dict | None = None, rotation: str | None = None, blocked: dict | None = None) -> int:
    """Store every priced idea of one pick run (slot = its time). sent: idea id -> paper or proposal id;
    post_skip: idea id -> why a selected idea was not sent; gaps: symbol -> opening gap %; us: last S&P move %.
    Returns the number of ideas stored."""
    gaps = gaps or {}
    days = days or {}            # symbol -> core.day_type classification
    from scanner.morning_picks import _spot_key, play_name
    ideas = priced.get("ideas", [])
    stored = errors = 0
    with _lock, _db(db) as con:
        for i in ideas:
            if i.get("error") or not i.get("max_loss") or i.get("max_profit") is None:
                errors += 1
                continue
            legs = [{"side": l["side"], "type": l["type"], "strike": float(l["strike"]),
                     "tradingsymbol": l.get("tradingsymbol"), "exchange": l.get("exchange"),
                     "entry": l.get("price"), "bid": l.get("bid"), "ask": l.get("ask")} for l in i["legs"]]
            half = sum(((l["ask"] - l["bid"]) / 2) if (l.get("bid") and l.get("ask")) else
                       costs.half_spread(i["symbol"], l.get("entry") or 0) for l in legs)
            uid = f"{day.isoformat()}|{slot}|{i.get('id')}"
            seen = con.execute("SELECT 1 FROM ideas WHERE idea_id=? AND expiry=? AND uid<>? LIMIT 1",
                               (i.get("id"), i.get("expiry"), uid)).fetchone()
            vol = i.get("vol") or {}
            con.execute(
                "INSERT OR REPLACE INTO ideas (uid, day, idea_id, symbol, setup, strategy, direction, expiry, legs,"
                " spot, spot_key, lot, net, max_profit, max_loss, pop, ev, ev_net, score, pop_market, edge, iv_rv,"
                " entry_half_spread, selected, sent, pid, skip_reason, first_seen, invalid_below, invalid_above,"
                " status, marks, play, slot, gap_pct, us_ret, day_band, swing_mult, events, rotation, blocked_by)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (uid, day.isoformat(), i.get("id"), i["symbol"], i.get("setup"),
                 i.get("strategy"), i.get("direction"), i.get("expiry"), json.dumps(legs), i.get("spot"),
                 _spot_key(i["symbol"]), i.get("lot"), i.get("net"), i.get("max_profit"), i.get("max_loss"),
                 i.get("pop"), i.get("ev"), i.get("ev_net"), i.get("score"), i.get("pop_market"),
                 (i.get("edge") or {}).get("grade"), vol.get("iv_rv"), round(half, 2),
                 int(bool(i.get("selected"))), int(i.get("id") in sent), sent.get(i.get("id")),
                 post_skip.get(i.get("id")) or i.get("skip_reason"), int(seen is None),
                 i.get("invalid_below"), i.get("invalid_above"), "open", "[]", i.get("play") or play_name(i), slot,
                 gaps.get(i["symbol"]), us, (days.get(i["symbol"]) or {}).get("band"),
                 (days.get(i["symbol"]) or {}).get("swing_mult"),
                 ",".join((days.get(i["symbol"]) or {}).get("events") or []) or None, rotation,
                 (blocked or {}).get(i.get("id"))))
            stored += 1
        con.execute("INSERT OR REPLACE INTO pick_runs VALUES (?,?,?,?,?,?,?,?)",
                    (day.isoformat(), slot, origin, len(ideas), sum(1 for i in ideas if i.get("selected")),
                     len(sent), errors, datetime.now().isoformat(timespec="seconds")))
    return stored


def entry_slippage(legs: list[dict], fills: list[float]) -> tuple[float, float]:
    """(spread the model assumed, spread actually paid) per unit at entry, both against the mid at placement.
    legs carry side, bid, ask (mid = halfway); fills are the average fill prices in the same order."""
    model = actual = 0.0
    for l, f in zip(legs, fills):
        mid = (l["bid"] + l["ask"]) / 2
        model += (l["ask"] - l["bid"]) / 2
        actual += (f - mid) if l["side"] == "B" else (mid - f)
    return round(model, 2), round(actual, 2)


def record_fill(real_pid: str, day: date, paper_pid: str, symbol: str, play: str | None, legs: list[dict],
                fills: list[float], max_loss: float, db: Path | None = None) -> dict | None:
    """Store a real entry's slippage against the paper model. Skipped if any leg has no fill or no book."""
    if not fills or len(fills) != len(legs) or any(not f for f in fills) or \
            any(not (l.get("bid") and l.get("ask")) for l in legs):
        return None
    model, actual = entry_slippage(legs, fills)
    with _lock, _db(db) as con:
        con.execute("INSERT OR REPLACE INTO fills VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (real_pid, day.isoformat(), paper_pid, symbol, play, len(legs), model, actual, max_loss,
                     datetime.now().isoformat(timespec="seconds")))
    return {"model": model, "actual": actual}


def slippage_summary(db: Path | None = None) -> dict:
    """Real entries measured so far: n, average modelled and paid spread per unit, and ratio paid/modelled
    (ratio is None until there are SLIP_MIN fills)."""
    with _lock, _db(db) as con:
        rows = con.execute("SELECT model_half, actual, max_loss FROM fills").fetchall()
    n = len(rows)
    model = sum(r[0] for r in rows)
    actual = sum(r[1] for r in rows)
    return {"n": n, "model": round(model / n, 2) if n else None, "actual": round(actual / n, 2) if n else None,
            "extra_r": round(sum((r[1] - r[0]) / r[2] for r in rows if r[2]) / n, 3) if n else None,
            "ratio": round(actual / model, 2) if n >= SLIP_MIN and model > 0 else None}


def mark_taken(pid: str, db: Path | None = None) -> None:
    with _lock, _db(db) as con:
        con.execute("UPDATE ideas SET taken=1 WHERE pid=?", (pid,))


# ── Daily marks ───────────────────────────────────────────────────

def _px(q: dict) -> float | None:
    d = q.get("depth") or {}
    bid = ((d.get("buy") or [{}])[0]).get("price") or 0
    ask = ((d.get("sell") or [{}])[0]).get("price") or 0
    if bid > 0 and ask >= bid:
        return (bid + ask) / 2
    return q.get("last_price") or None


def mark(kite, today: date, db: Path | None = None) -> int:
    """Mark every open idea at the live mid. Once per idea per day. Returns ideas marked."""
    with _lock, _db(db) as con:
        rows = con.execute("SELECT * FROM ideas WHERE status='open' AND expiry>=?", (today.isoformat(),)).fetchall()
        todo = [r for r in rows if not any(m["day"] == today.isoformat() for m in json.loads(r["marks"]))]
        if not todo:
            return 0
        keys = set()
        for r in todo:
            keys.update(f"{l['exchange']}:{l['tradingsymbol']}" for l in json.loads(r["legs"]) if l.get("tradingsymbol"))
            keys.add(r["spot_key"])
        keys = sorted(keys)
        quotes = {}
        for n in range(0, len(keys), 400):
            quotes.update(kite.quote(keys[n:n + 400]) or {})
        done = 0
        for r in todo:
            legs = json.loads(r["legs"])
            prices = [_px(quotes.get(f"{l['exchange']}:{l['tradingsymbol']}", {})) for l in legs]
            spot = (quotes.get(r["spot_key"]) or {}).get("last_price")
            if any(p is None for p in prices) or not spot:
                continue
            pnl = r["net"] + sum(_sign(l) * p for l, p in zip(legs, prices))
            pnl = min(max(pnl, -r["max_loss"]), r["max_profit"])
            marks = json.loads(r["marks"]) + [{"day": today.isoformat(), "pnl": round(pnl, 2), "spot": spot,
                                               "prices": [round(p, 2) for p in prices]}]
            con.execute("UPDATE ideas SET marks=? WHERE uid=?", (json.dumps(marks), r["uid"]))
            done += 1
    return done


# ── Settlement ────────────────────────────────────────────────────

def official_close(symbol: str, d: date) -> float | None:
    """The day's close from Kestrel's daily price cache (updated at 19:45)."""
    try:
        from levels import data as ld
        from scanner.options_chain import INDEX_NAMES
        df = ld.index_daily(symbol) if symbol in INDEX_NAMES else ld.stock_daily(symbol)
        if df is None:
            return None
        import pandas as pd
        ts = pd.Timestamp(d)
        return float(df.loc[ts, "close"]) if ts in df.index else None
    except Exception as e:
        logger.debug(f"No close for {symbol} {d}: {e}")
        return None


def _days_left(d: date, expiry: date) -> int:
    import numpy as np
    return int(np.busday_count(d, expiry))


def settle_row(r, close: float) -> dict:
    """Settlement P&L per unit (held to expiry) and the Kestrel exit replayed on the daily marks."""
    legs = json.loads(r["legs"])
    exp = date.fromisoformat(r["expiry"])
    hold = r["net"] + sum(_sign(l) * _intrinsic(l, close) for l in legs)
    path = [{"pnl": m["pnl"], "spot": m["spot"], "days_left": _days_left(date.fromisoformat(m["day"]), exp),
             "final": False, "prices": m.get("prices")} for m in json.loads(r["marks"])
            if date.fromisoformat(m["day"]) < exp]
    path.append({"pnl": hold, "spot": close, "days_left": 0, "final": True,
                 "prices": [_intrinsic(l, close) for l in legs]})
    i, pnl_k, why = exit_rules.simulate(path, r["max_profit"], r["max_loss"], "kestrel",
                                        r["invalid_below"], r["invalid_above"])
    entry = [l.get("entry") or 0 for l in legs]
    k_prices = path[i]["prices"] or entry
    eod = same_day_result(r)
    return {"pnl_hold": round(hold, 2), "pnl_kestrel": round(pnl_k, 2), "exit_kestrel": why,
            "cost_hold": _cost(r, path[-1]["prices"], True), "cost_kestrel": _cost(r, k_prices, why == "expiry"),
            "pnl_eod": eod[0] if eod else None, "cost_eod": eod[1] if eod else None}


def _cost(r, exit_prices, settled: bool) -> float:
    """Rupees for one lot: charges, plus the spread measured at entry (paid again on exit unless settled)."""
    legs = json.loads(r["legs"])
    lot = r["lot"] or 1
    entry = [l.get("entry") or 0 for l in legs]
    fees = costs.round_trip(r["symbol"], legs, entry, exit_prices, lot, settled)["charges"]
    spread = (r["entry_half_spread"] or 0) * lot * (1 if settled else 2)
    return round(fees + spread, 2)


def same_day_result(r) -> tuple[float, float] | None:
    """(P&L per unit, cost in rupees per lot) if closed at the entry day's 15:10 mark, as an MIS trade is."""
    same = [m for m in json.loads(r["marks"]) if m["day"] == r["day"]]
    if not same:
        return None
    m = same[0]
    return m["pnl"], _cost(r, m.get("prices") or [l.get("entry") or 0 for l in json.loads(r["legs"])], False)


def settle(today: date, now_min: int = 24 * 60, db: Path | None = None) -> int:
    """Settle ideas whose expiry has passed (expiry day itself once the evening data is in)."""
    done = 0
    with _lock, _db(db) as con:
        rows = con.execute("SELECT * FROM ideas WHERE status='open' AND expiry<=?", (today.isoformat(),)).fetchall()
        closes: dict[tuple, float | None] = {}
        for r in rows:
            exp = date.fromisoformat(r["expiry"])
            if exp == today and now_min < SETTLE_FROM_MIN:
                continue
            key = (r["symbol"], exp)
            if key not in closes:
                closes[key] = official_close(r["symbol"], exp)
            close = closes[key]
            if close is None:
                if (today - exp).days < SETTLE_FALLBACK_DAYS:
                    continue
                last = [m for m in json.loads(r["marks"]) if m["day"] == exp.isoformat()]
                if not last:
                    con.execute("UPDATE ideas SET status='unsettled' WHERE uid=?", (r["uid"],))
                    continue
                close = last[-1]["spot"]
            res = settle_row(r, close)
            con.execute("UPDATE ideas SET status='settled', pnl_hold=?, pnl_kestrel=?, exit_kestrel=?, cost_hold=?,"
                        " cost_kestrel=?, settle_spot=?, settled_day=?, pnl_eod=?, cost_eod=? WHERE uid=?",
                        (res["pnl_hold"], res["pnl_kestrel"], res["exit_kestrel"], res["cost_hold"],
                         res["cost_kestrel"], close, today.isoformat(), res["pnl_eod"], res["cost_eod"], r["uid"]))
            done += 1
    return done


# ── Report ────────────────────────────────────────────────────────

def stats(db: Path | None = None, since: date | None = None) -> dict:
    with _lock, _db(db) as con:
        q = "SELECT * FROM ideas WHERE first_seen=1"
        args: tuple = ()
        if since:
            q += " AND day>=?"
            args = (since.isoformat(),)
        rows = [dict(r) for r in con.execute(q, args).fetchall()]
        runs = [dict(r) for r in con.execute("SELECT * FROM pick_runs").fetchall()]
    done = [r for r in rows if r["status"] == "settled"]

    def r_of(r, which):
        lot = r["lot"] or 1
        return (r[f"pnl_{which}"] * lot - r[f"cost_{which}"]) / (r["max_loss"] * lot)

    def group(rs):
        if not rs:
            return None
        n = len(rs)
        eods = [r for r in rs if r.get("pnl_eod") is not None]
        return {"n": n,
                "pred_score": round(sum((r["score"] or 0) for r in rs) / n, 3),
                "pred_pop": round(sum((r["pop"] or 0) for r in rs) / n, 1),
                "win_pct": round(100 * sum(r["pnl_hold"] > 0 for r in rs) / n, 1),
                "r_hold": round(sum(r_of(r, "hold") for r in rs) / n, 3),
                "r_kestrel": round(sum(r_of(r, "kestrel") for r in rs) / n, 3),
                "r_eod": (round(sum(r_of(r, "eod") for r in eods) / len(eods), 3) if eods else None),
                "n_eod": len(eods),
                "spread_r": round(sum((r["entry_half_spread"] or 0) / r["max_loss"] for r in rs) / n, 3)}

    buckets = {}
    for lo, hi, name in ((0, 40, "POP <40%"), (40, 55, "POP 40-55%"), (55, 70, "POP 55-70%"), (70, 101, "POP 70%+")):
        rs = [r for r in done if r["pop"] is not None and lo <= r["pop"] < hi]
        if rs:
            buckets[name] = group(rs)
    by_score = {}
    for lo, hi, name in ((-9, 0, "score <0"), (0, 0.02, "score 0-0.02"), (0.02, 9, "score 0.02+")):
        rs = [r for r in done if r["score"] is not None and lo <= r["score"] < hi]
        if rs:
            by_score[name] = group(rs)
    return {"ideas": len(rows), "settled": len(done), "open": sum(r["status"] == "open" for r in rows),
            "days": len({x["day"] for x in runs}), "days_sent": len({x["day"] for x in runs if x["sent"]}),
            "all": group(done), "selected": group([r for r in done if r["selected"]]),
            "taken": group([r for r in done if r["taken"]]),
            "sent": group([r for r in done if r["sent"]]),
            "not_selected": group([r for r in done if not r["selected"]]),
            "pop_buckets": buckets, "score_buckets": by_score}


def report_text(db: Path | None = None) -> str:
    s = stats(db)
    lines = [f"FORWARD TEST · {s['days']} mornings logged ({s['days_sent']} with picks sent)",
             f"Ideas: {s['ideas']} unique, {s['settled']} settled, {s['open']} still open."]
    if not s["settled"]:
        lines.append("Nothing settled yet: ideas settle after their expiry. Check back in a week or two.")
        return "\n".join(lines)
    lines.append("R = result as a share of max loss, after costs. Predicted = the model's score at 9:30.")

    def row(name, g):
        if g:
            eod = f" · closed same day (MIS) {g['r_eod']:+.3f}R" if g.get("r_eod") is not None else ""
            lines.append(f"{name}: {g['n']} · predicted {g['pred_score']:+.3f}R · held {g['r_hold']:+.3f}R · "
                         f"Kestrel exits {g['r_kestrel']:+.3f}R{eod} · won {g['win_pct']}% (model said {g['pred_pop']}%)")

    row("All ideas", s["all"])
    row("Picked", s["selected"])
    row("Paper picks sent", s["sent"])
    row("Not picked", s["not_selected"])
    row("Approved by you", s["taken"])
    if s["pop_buckets"]:
        lines.append("POP check (model vs actual wins at expiry):")
        for k, g in s["pop_buckets"].items():
            lines.append(f"  {k}: {g['n']} ideas, model {g['pred_pop']}%, actual {g['win_pct']}%")
    if s["score_buckets"]:
        lines.append("Does a higher score earn more?")
        for k, g in s["score_buckets"].items():
            lines.append(f"  {k}: {g['n']} ideas, held {g['r_hold']:+.3f}R")
    by: dict[str, list] = {}
    with _lock, _db(db) as con:
        for r in con.execute("SELECT * FROM ideas WHERE first_seen=1 AND status='settled'").fetchall():
            r = dict(r)
            lot = r["lot"] or 1
            by.setdefault(r.get("play") or r["strategy"] or "?", []).append(
                (r["pnl_hold"] * lot - r["cost_hold"]) / (r["max_loss"] * lot))
    if by:
        lines.append("By strategy (held to expiry):")
        for k, vs in sorted(by.items(), key=lambda kv: -len(kv[1])):
            lines.append(f"  {k}: {len(vs)} ideas, {sum(vs) / len(vs):+.3f}R")
    split = {"Big-gap days": [], "Other days": []}
    with _lock, _db(db) as con:
        for r in con.execute("SELECT * FROM ideas WHERE first_seen=1 AND status='settled' AND gap_pct IS NOT NULL"):
            r = dict(r)
            lot = r["lot"] or 1
            split["Big-gap days" if big_gap(r["gap_pct"]) else "Other days"].append(
                (r["pnl_hold"] * lot - r["cost_hold"]) / (r["max_loss"] * lot))
    with _lock, _db(db) as con:
        bands: dict[str, list] = {}
        for r in con.execute("SELECT * FROM ideas WHERE first_seen=1 AND status='settled' AND day_band IS NOT NULL"):
            r = dict(r)
            lot = r["lot"] or 1
            bands.setdefault(r["day_band"], []).append((r["pnl_hold"] * lot - r["cost_hold"]) / (r["max_loss"] * lot))
    with _lock, _db(db) as con:
        flows: dict[str, list] = {}
        for r in con.execute("SELECT * FROM ideas WHERE first_seen=1 AND status='settled' AND rotation IS NOT NULL"):
            r = dict(r)
            lot = r["lot"] or 1
            flows.setdefault(_flow(r), []).append((r["pnl_hold"] * lot - r["cost_hold"]) / (r["max_loss"] * lot))
    if flows:
        lines.append("By rotation (held to expiry): " + ", ".join(
            f"{k} {len(vs)} ({sum(vs) / len(vs):+.3f}R)" for k, vs in sorted(flows.items())))
    if bands:
        lines.append("By day type (held to expiry): " + ", ".join(
            f"{b} {len(bands[b])} ({sum(bands[b]) / len(bands[b]):+.3f}R)" for b in ("quiet", "normal", "wide") if b in bands))
    if any(split.values()):
        lines.append(f"Opening gap of {BIG_GAP_PCT:.0f}%+ vs not (held to expiry):")
        for k, vs in split.items():
            lines.append(f"  {k}: {len(vs)} ideas" + (f", {sum(vs) / len(vs):+.3f}R" if vs else ""))
    if s["all"]:
        lines.append(f"Real spread paid at entry: {s['all']['spread_r']:.3f}R per trade on average.")
    if s["settled"] < 50:
        lines.append(f"Only {s['settled']} settled ideas: too few to conclude anything yet (aim for 50-100).")
    return "\n".join(lines)


REPORT_MIN = 15 * 60 + 16             # end-of-day paper report, after the 15:15 square-off


def _same_day_rupees(r) -> tuple[float, float] | None:
    """(rupees per lot after costs, R) for a same-day close, or None if it was not valued."""
    x = same_day_result(r)
    if x is None:
        return None
    lot = r["lot"] or 1
    rupees = x[0] * lot - x[1]
    return rupees, rupees / (r["max_loss"] * lot)


def day_report(day: date, db: Path | None = None) -> str | None:
    """Today's paper trades closed at 15:10-15:14 (as MIS would be), every idea priced today, and running totals."""
    with _lock, _db(db) as con:
        run = con.execute("SELECT * FROM pick_runs WHERE day=? LIMIT 1", (day.isoformat(),)).fetchone()
        rows = [dict(r) for r in con.execute("SELECT * FROM ideas WHERE day=?", (day.isoformat(),)).fetchall()]
        hist = [dict(r) for r in con.execute("SELECT * FROM ideas WHERE sent=1 AND day<=?",
                                             (day.isoformat(),)).fetchall()]
    if run is None:
        return None
    lines = [f"END OF DAY · paper trades {day:%d %b} (closed at 15:10-15:14 prices, 1 lot, after costs)"]
    picks = [r for r in rows if r["sent"]]
    if not picks:
        lines.append(f"No paper trade today: {len({r['idea_id'] for r in rows})} ideas priced, none worth taking.")
    for r in picks:
        x = _same_day_rupees(r)
        real = " · placed for real" if r["taken"] else ""
        name = f"{r.get('play') or '?'} · {r['symbol']} {r['strategy']} ({r.get('slot') or '09:30'})"
        if big_gap(r.get("gap_pct")):
            name += f" [big gap {r['gap_pct']:+.1f}%]"
        if r.get("day_band") and r["day_band"] != "normal":
            name += f" [{r['day_band']} day]"
        if r.get("events"):
            name += f" [event: {r['events']}]"
        side = _flow(r)
        if side in ("against the flow", "unwind risk"):
            name += f" [{side}]"
        if r.get("blocked_by"):
            name += f" [would be blocked: {r['blocked_by']}]"
        if x is None:
            lines.append(f"{name}: not valued (Kite was not logged in at 15:10){real}")
        else:
            lines.append(f"{'WIN ' if x[0] > 0 else 'LOSS'} {name}: ₹{x[0]:+,.0f} ({x[1]:+.2f}R), "
                         f"max risk ₹{r['max_loss'] * (r['lot'] or 1):,.0f}{real}")
    firsts: dict[str, dict] = {}
    for r in sorted(rows, key=lambda r: r.get("slot") or ""):
        firsts.setdefault(r["idea_id"], r)                 # an idea priced at 9:30 and 11:00 counts once
    vals = [v for v in (_same_day_rupees(r) for r in firsts.values()) if v]
    if vals:
        lines.append(f"All {len(vals)} ideas priced today, had each been taken: average "
                     f"{sum(v[1] for v in vals) / len(vals):+.3f}R, {sum(v[0] > 0 for v in vals)} profitable.")
    hv = [(r, v) for r, v in ((r, _same_day_rupees(r)) for r in hist) if v]
    if hv:
        lines.append(f"Since the start: {len(hv)} paper trades, total ₹{sum(v[0] for _, v in hv):+,.0f}, "
                     f"won {sum(v[0] > 0 for _, v in hv)}, average {sum(v[1] for _, v in hv) / len(hv):+.3f}R.")
        by: dict[str, list] = {}
        for r, v in hv:
            by.setdefault(r.get("play") or r["strategy"] or "?", []).append(v)
        for k, vs in sorted(by.items(), key=lambda kv: -len(kv[1])):
            lines.append(f"  {k}: {len(vs)} trades, ₹{sum(v[0] for v in vs):+,.0f}, "
                         f"average {sum(v[1] for v in vs) / len(vs):+.3f}R")
        gapped = [(r, v) for r, v in hv if r.get("gap_pct") is not None]
        if gapped:
            for label, part in ((f"Big-gap days ({BIG_GAP_PCT:.0f}%+ open)", [v for r, v in gapped if big_gap(r["gap_pct"])]),
                                ("Other days", [v for r, v in gapped if not big_gap(r["gap_pct"])])):
                lines.append(f"  {label}: {len(part)} trades" + (
                    f", ₹{sum(v[0] for v in part):+,.0f}, average {sum(v[1] for v in part) / len(part):+.3f}R"
                    if part else ""))
        rule_parts = {"would be blocked": [v for r, v in hv if r.get("blocked_by")],
                      "allowed": [v for r, v in hv if not r.get("blocked_by")]}
        if rule_parts["would be blocked"]:
            lines.append("  Discipline rules: " + ", ".join(
                f"{k} {len(vs)} ({sum(v[1] for v in vs) / len(vs):+.2f}R)" for k, vs in rule_parts.items() if vs))
        flows: dict[str, list] = {}
        for r, v in hv:
            if r.get("rotation"):
                flows.setdefault(_flow(r), []).append(v)
        if flows:
            lines.append("  By rotation: " + ", ".join(
                f"{k} {len(vs)} ({sum(v[1] for v in vs) / len(vs):+.2f}R)" for k, vs in sorted(flows.items())))
        banded = [(r, v) for r, v in hv if r.get("day_band")]
        if banded:
            parts = [f"{b} {len(vs)} ({sum(v[1] for v in vs) / len(vs):+.2f}R)"
                     for b in ("quiet", "normal", "wide") for vs in [[v for r, v in banded if r["day_band"] == b]] if vs]
            lines.append("  By day type: " + ", ".join(parts))
    lines.append("Held-to-expiry results and the model check: /forward.")
    return "\n".join(lines)


def tick(kite, now: datetime, done: set, db: Path | None = None) -> str | None:
    """Called every minute by the Telegram watcher: mark at 15:10, the day report at 15:16, settle after 20:30.
    done: keys already run today. Returns the day report text when it is due."""
    from scanner import trade_quality as tq
    m = now.hour * 60 + now.minute
    today = now.date()
    report = None
    if MARK_FROM_MIN <= m <= MARK_TO_MIN and kite is not None and tq.is_trading_day(today) \
            and f"{today}-fwdmark" not in done:
        done.add(f"{today}-fwdmark")
        n = mark(kite, today, db)
        logger.info(f"Forward log: {n} ideas marked")
    if REPORT_MIN <= m < SETTLE_FROM_MIN and f"{today}-fwdreport" not in done and tq.is_trading_day(today):
        done.add(f"{today}-fwdreport")
        report = day_report(today, db)
    if m >= SETTLE_FROM_MIN and f"{today}-fwdsettle" not in done:
        done.add(f"{today}-fwdsettle")
        n = settle(today, m, db)
        logger.info(f"Forward log: {n} ideas settled")
    return report
