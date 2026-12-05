"""
Weekly review: which setups, strategies, underlyings and habits actually make money.

Reads closed trades from the journal (data/journal.db, read-only). Tag a trade's setup by putting
"setup:<label>" in its setup_reason (for example "setup:break_up NIFTY reclaimed 26,098"); the label
should match the level backtest's names (break_up, break_down, retest_up, near_support, ...).
"""
from __future__ import annotations

import re
import sqlite3
from datetime import date, timedelta
from html import escape
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "journal.db"
_SETUP = re.compile(r"setup:([a-z0-9_]+)", re.I)


def closed_trades(db_path: Path = DB_PATH, since: date | None = None) -> list[dict]:
    if not Path(db_path).exists():
        return []
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    q = "SELECT * FROM trades WHERE lower(status) IN ('closed', 'exited', 'expired') OR pnl_net != 0"
    rows = [dict(r) for r in conn.execute(q).fetchall()]
    conn.close()
    if since:
        rows = [r for r in rows if (r.get("trade_date") or "") >= since.isoformat()]
    return rows


def setup_of(trade: dict) -> str:
    m = _SETUP.search(trade.get("setup_reason") or "")
    return m.group(1).lower() if m else "untagged"


def stats(pnls: list[float]) -> dict:
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    n = len(pnls)
    gross_loss = -sum(losses)
    return {"trades": n, "net": round(sum(pnls)), "win_rate": round(len(wins) / n * 100, 1) if n else None,
            "avg_win": round(sum(wins) / len(wins)) if wins else 0,
            "avg_loss": round(sum(losses) / len(losses)) if losses else 0,
            "expectancy": round(sum(pnls) / n) if n else None,
            "profit_factor": round(sum(wins) / gross_loss, 2) if gross_loss else None}


def group(trades: list[dict], key) -> list[dict]:
    buckets: dict[str, list[float]] = {}
    for t in trades:
        buckets.setdefault(key(t), []).append(float(t.get("pnl_net") or 0))
    out = [{"key": k, **stats(v)} for k, v in buckets.items()]
    return sorted(out, key=lambda r: r["net"], reverse=True)


def week_of(d: str) -> str:
    day = date.fromisoformat(d[:10])
    return (day - timedelta(days=day.weekday())).isoformat()


def build(weeks: int = 12, db_path: Path = DB_PATH, today: date | None = None) -> dict:
    today = today or date.today()
    since = today - timedelta(weeks=weeks)
    trades = closed_trades(db_path, since)
    cut = []
    for label, rows in (("Setup", group(trades, setup_of)),
                        ("Strategy", group(trades, lambda t: t.get("strategy") or "unknown")),
                        ("Underlying", group(trades, lambda t: t.get("underlying") or "unknown")),
                        ("Direction", group(trades, lambda t: t.get("direction") or "neutral")),
                        ("Weekday", group(trades, lambda t: date.fromisoformat(t["trade_date"][:10]).strftime("%a")
                                          if t.get("trade_date") else "?")),
                        ("Followed plan", group(trades, lambda t: "yes" if t.get("followed_plan") else "no")),
                        ("Emotion at entry", group(trades, lambda t: t.get("emotion_at_entry") or "unknown"))):
        cut.append({"by": label, "rows": rows})
    keep = [r["key"] for c in cut[:3] for r in c["rows"] if r["trades"] >= 5 and (r["expectancy"] or 0) > 0]
    cut_list = [r["key"] for c in cut[:3] for r in c["rows"] if r["trades"] >= 5 and (r["expectancy"] or 0) < 0]
    return {"since": since.isoformat(), "weeks": weeks, "overall": stats([float(t.get("pnl_net") or 0) for t in trades]),
            "by_week": sorted(group(trades, lambda t: week_of(t["trade_date"])), key=lambda r: r["key"]),
            "cuts": cut, "keep": keep, "drop": cut_list,
            "lessons": [t["lesson_learned"] for t in sorted(trades, key=lambda t: t.get("trade_date") or "",
                                                              reverse=True) if t.get("lesson_learned")][:8]}


def _table(rows: list[dict], label: str) -> str:
    if not rows:
        return ""
    body = "".join(
        f"<tr><td>{escape(str(r['key']))}</td><td class=n>{r['trades']}</td>"
        f"<td class=n>{'' if r['win_rate'] is None else r['win_rate']}%</td>"
        f"<td class=n>₹{r['expectancy']:,}</td><td class=n>{r['profit_factor'] if r['profit_factor'] is not None else '–'}</td>"
        f"<td class='n {'up' if r['net'] >= 0 else 'dn'}'>₹{r['net']:,}</td></tr>" for r in rows)
    return (f"<h3>By {escape(label.lower())}</h3><div class=scroll><table><thead><tr><th>{escape(label)}</th>"
            "<th class=n>Trades</th><th class=n>Win rate</th><th class=n>Expectancy</th><th class=n>Profit factor</th>"
            f"<th class=n>Net</th></tr></thead><tbody>{body}</tbody></table></div>")


def render_html(r: dict) -> str:
    o = r["overall"]
    if not o["trades"]:
        main = ("<p class=empty>No closed trades in the journal for this period yet. Log trades from the Journal "
                "tab (or POST /api/journal/trade), and put <code>setup:&lt;label&gt;</code> in the setup reason "
                "so results can be split by setup, for example <code>setup:break_up</code>.</p>")
    else:
        tiles = "".join(f"<div class=kpi><span>{a}</span><b>{b}</b></div>" for a, b in (
            ("Trades", o["trades"]), ("Net", f"₹{o['net']:,}"), ("Win rate", f"{o['win_rate']}%"),
            ("Expectancy / trade", f"₹{o['expectancy']:,}"),
            ("Profit factor", o["profit_factor"] if o["profit_factor"] is not None else "–"),
            ("Avg win / loss", f"₹{o['avg_win']:,} / ₹{o['avg_loss']:,}")))
        verdict = ""
        if r["keep"] or r["drop"]:
            verdict = ("<div class=verdict>"
                       + (f"<p><b>Keep doing:</b> {escape(', '.join(r['keep']))}</p>" if r["keep"] else "")
                       + (f"<p><b>Cut or fix:</b> {escape(', '.join(r['drop']))}</p>" if r["drop"] else "")
                       + "<p class=meta>Only groups with at least 5 trades are judged.</p></div>")
        weeks = _table(r["by_week"], "Week starting")
        cuts = "".join(_table(c["rows"], c["by"]) for c in r["cuts"])
        lessons = ("<h3>Recent lessons</h3><ul>" + "".join(f"<li>{escape(x)}</li>" for x in r["lessons"]) + "</ul>"
                   if r["lessons"] else "")
        main = f"<div class=kpis>{tiles}</div>{verdict}{weeks}{cuts}{lessons}"
    return (
        "<!DOCTYPE html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
        "<title>Kestrel weekly review</title><style>"
        ":root{color-scheme:light dark;--bg:light-dark(#e7e4df,#171513);--panel:light-dark(#fff,#211e1b);"
        "--ink:light-dark(#141210,#efebe6);--mute:light-dark(#5f5a54,#a39c94);--rule:light-dark(#d3cec7,#38332e);"
        "--up:light-dark(#0a7d24,#3cc25a);--dn:light-dark(#c8371e,#ec6a50)}*{box-sizing:border-box}"
        "body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 system-ui,sans-serif}"
        "main{max-width:1000px;margin:0 auto;padding:clamp(20px,4vw,48px) 16px}h1{font-size:clamp(28px,4vw,40px);line-height:1.1;margin:0 0 .3em}"
        "h3{margin:1.6em 0 .4em}.meta{color:var(--mute);font-size:13px}.scroll{overflow-x:auto;background:var(--panel);border:1px solid var(--rule)}"
        "table{border-collapse:collapse;width:100%;font-size:14px}th,td{padding:8px 10px;border-bottom:1px solid var(--rule);text-align:left}"
        "th{color:var(--mute);font-weight:500}.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}"
        ".up{color:var(--up)}.dn{color:var(--dn)}.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:2px;"
        "background:var(--rule);border:1px solid var(--rule);margin:20px 0}.kpi{background:var(--panel);padding:12px 14px}"
        ".kpi span{display:block;font-size:13px;color:var(--mute)}.kpi b{font-size:22px}.verdict{background:var(--panel);"
        "border-left:3px solid var(--dn);padding:10px 16px}.empty{background:var(--panel);padding:20px;border:1px solid var(--rule)}"
        "a{color:inherit}</style></head><body><main>"
        f"<p class=meta><a href='/reports'>Daily reports</a> · last {r['weeks']} weeks, since {escape(r['since'])}</p>"
        "<h1>Weekly review: what is actually making money</h1>"
        "<p class=meta>Expectancy is average net P&amp;L per trade. Profit factor is gross wins ÷ gross losses; above 1.5 is healthy.</p>"
        f"{main}</main></body></html>")
