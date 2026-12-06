"""Weekly review on Telegram (last trading day of the week, 15:45): what worked, what did not, and what
changed. Paper results are same-day (closed at the 15:10 mark, as MIS), 1 lot, after costs."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

REVIEW_MIN = 15 * 60 + 45


def week_bounds(day: date) -> tuple[date, date]:
    monday = day - timedelta(days=day.weekday())
    return monday, monday + timedelta(days=4)


def last_session_of_week(day: date, is_open=None) -> bool:
    if is_open is None:
        from scanner.trade_quality import is_trading_day
        is_open = is_trading_day
    if not is_open(day):
        return False
    d = day + timedelta(days=1)
    while d.weekday() < 5:
        if is_open(d):
            return False
        d += timedelta(days=1)
    return True


def due(now: datetime, done: set, is_open=None) -> bool:
    key = f"{now.date()}-weekly-review"
    if key in done or now.hour * 60 + now.minute < REVIEW_MIN or not last_session_of_week(now.date(), is_open):
        return False
    done.add(key)
    return True


def _avg(rows: list) -> str:
    """rows: (idea row, (rupees, R)) pairs."""
    vs = [v for _, v in rows]
    if not vs:
        return "none"
    return (f"{len(vs)} · ₹{sum(v[0] for v in vs):+,.0f} · {sum(v[1] for v in vs) / len(vs):+.2f}R · "
            f"won {sum(v[0] > 0 for v in vs)}")


def _split(rows, key, order=None) -> str:
    groups: dict[str, list] = {}
    for r, v in rows:
        k = key(r)
        if k:
            groups.setdefault(k, []).append(v)
    if not groups:
        return ""
    keys = [k for k in (order or sorted(groups)) if k in groups]
    return ", ".join(f"{k} {len(groups[k])} ({sum(v[1] for v in groups[k]) / len(groups[k]):+.2f}R)" for k in keys)


def _real_week(journal_db: Path, start: date, end: date) -> list[dict]:
    import sqlite3
    if not journal_db.exists():
        return []
    con = sqlite3.connect(f"file:{journal_db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    rows = [dict(r) for r in con.execute(
        "SELECT * FROM trades WHERE status IN ('exited', 'expired') AND substr(exit_ts, 1, 10) BETWEEN ? AND ?",
        (start.isoformat(), end.isoformat())).fetchall()]
    con.close()
    return rows


def _risk_events(path: Path, start: date, end: date) -> list[str]:
    out = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            e = json.loads(line)
            if start.isoformat() <= e.get("at", "")[:10] <= end.isoformat():
                out.append(f"{e['at'][:10]} {e['event'].replace('_', ' ')}")
    except Exception:
        pass
    return out


def build(day: date, risk=None, db: Path | None = None, journal_db: Path | None = None,
          events_log: Path | None = None, ledger: Path | None = None) -> str:
    from core import plays
    from core.rotation import flow_side
    from scanner import forward_log as fl
    root = Path(__file__).resolve().parent.parent
    start, end = week_bounds(day)
    with fl._lock, fl._db(db) as con:
        rows = [dict(r) for r in con.execute("SELECT * FROM ideas WHERE day BETWEEN ? AND ? ORDER BY day, slot",
                                             (start.isoformat(), end.isoformat())).fetchall()]
    lines = [f"WEEKLY REVIEW · {start:%d %b} to {min(end, day):%d %b}"]

    # Real money
    real = _real_week(journal_db or root / "data" / "journal.db", start, end)
    if real:
        pnl = sum(float(t.get("pnl_net") or 0) for t in real)
        lines.append(f"Kestrel's own real trades closed: {len(real)}, P&L ₹{pnl:+,.0f}, won {sum((t.get('pnl_net') or 0) > 0 for t in real)}.")
    else:
        lines.append("Kestrel's own real trades closed: none.")
    from core import account_pnl
    acct = {d: r for d, r in account_pnl.load(ledger).items() if start.isoformat() <= d <= end.isoformat()}
    if acct:
        src = {"kite": "Kite, charges estimated", "contract_note": "contract note", "manual": "entered by you"}
        days = " · ".join(f"{date.fromisoformat(d):%a} ₹{r['net']:+,.0f}" for d, r in acct.items())
        kinds = sorted({src.get(r.get("source"), r.get("source")) for r in acct.values()})
        lines.append(f"Whole account (all your trades): ₹{sum(r['net'] for r in acct.values()):+,.0f} · {days} "
                     f"({', '.join(kinds)})")
    else:
        lines.append("Whole account: no days recorded this week (recorded from 7 Dec at each close; earlier "
                     "weeks come from contract notes).")
    if risk is not None:
        try:
            st = risk.get_risk_state()
            d = risk.discipline(st["weekly_pnl"], st["monthly_pnl"], st["drawdown_pct"])
            lines.append(f"Week ₹{st['weekly_pnl']:+,.0f} (limit -₹{risk._risk.get('max_weekly_loss_inr', 0):,.0f}) · "
                         f"month ₹{st['monthly_pnl']:+,.0f} (limit -₹{risk._risk.get('max_monthly_loss_inr', 0):,.0f}) · "
                         f"drawdown {st['drawdown_pct']:.1f}%" + (f" · {d['size_reason']}" if d["size_reason"] else ""))
        except Exception as e:
            lines.append(f"Risk state not read ({e}).")
    ev = _risk_events(events_log or root / "data" / "risk_events.log", start, end)
    if ev:
        lines.append("Risk events: " + "; ".join(ev[-6:]))

    # Paper trades (what was sent) and every idea (selection quality)
    sent = [(r, v) for r in rows if r["sent"] for v in [fl._same_day_rupees(r)] if v]
    firsts: dict[tuple, dict] = {}
    for r in rows:
        firsts.setdefault((r["day"], r["idea_id"]), r)
    allv = [(r, v) for r in firsts.values() for v in [fl._same_day_rupees(r)] if v]
    lines.append(f"Paper trades: {_avg(sent)}.")
    if sent:
        lines.append("  By play: " + _split(sent, lambda r: r.get("play")))
        lines.append("  By pick time: " + _split(sent, lambda r: r.get("slot") or "09:30"))
        for label, fn, order in (
                ("By day type", lambda r: r.get("day_band"), ["quiet", "normal", "wide"]),
                ("Big gap", lambda r: None if r.get("gap_pct") is None else ("gap 1%+" if fl.big_gap(r["gap_pct"]) else "no big gap"), None),
                ("Rotation", lambda r: flow_side(r.get("rotation"), r.get("direction")) if r.get("rotation") else None, None),
                ("Discipline", lambda r: "would be blocked" if r.get("blocked_by") else "allowed", None)):
            s = _split(sent, fn, order)
            if s:
                lines.append(f"  {label}: {s}")
    picked = [(r, v) for r, v in allv if r["selected"]]
    unpicked = [(r, v) for r, v in allv if not r["selected"]]
    if allv:
        lines.append(f"All ideas priced: picked {_avg(picked)} | not picked {_avg(unpicked)}"
                     + (" → the selection added value" if picked and unpicked and
                        sum(v[1] for _, v in picked) / len(picked) > sum(v[1] for _, v in unpicked) / len(unpicked)
                        else ""))
    unvalued = sum(1 for r in rows if r["sent"] and fl._same_day_rupees(r) is None)
    if unvalued:
        lines.append(f"{unvalued} paper trade(s) not valued (Kite not logged in at 15:10).")

    # Plays: promote / retire
    table = plays.statuses(db)
    if table:
        lines.append("Plays (same-day results, all selected ideas):")
        for p, st in sorted(table.items(), key=lambda kv: -kv[1].get("n", 0)):
            lines.append(f"  {p}: {plays.label(st)}")
        ch = plays.changes(table)
        if ch:
            lines.append("Changed this week: " + "; ".join(ch))
    slip = fl.slippage_summary(db)
    if slip["n"]:
        lines.append(f"Real entry slippage: {slip['n']} spread(s), paid {slip['actual']:.2f}/unit vs mid against "
                     f"{slip['model']:.2f} modelled ({slip['extra_r']:+.3f}R per trade)"
                     + (f"; paper results now judged at {slip['ratio']:.2f}x the modelled spread"
                        if slip["ratio"] and slip["ratio"] > 1 else
                        f"; applied to paper results from {fl.SLIP_MIN} spreads" if not slip["ratio"] else ""))
    try:
        from core import trials
        tested = trials.summary()
    except Exception:
        tested = {}
    t_start, t_scale = plays.hurdles(max(tested.get("plays", 0), len(table)))
    lines.append(f"Rules: retire when the latest {plays.RECENT} ideas average below 0 by {plays.RETIRE_K} standard "
                 f"errors (from {plays.RETIRE_MIN}); promote at {', '.join(map(str, plays.CHECKPOINTS))} ideas with "
                 f"t ≥ {t_start:.2f} after {plays.START_COST}x the spread (scale: t ≥ {t_scale:.2f} after "
                 f"{plays.SCALE_COST}x). Variants tested so far: "
                 + (", ".join(f"{k} {v}" for k, v in sorted(tested.items())) or "none registered")
                 + ". Totals since the start: /forward.")
    return "\n".join(lines)
