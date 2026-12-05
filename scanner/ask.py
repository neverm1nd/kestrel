"""
General-purpose market Q&A for Kestrel. Each question carries a live snapshot
(option chains, index futures, overseas futures, FII/DII, headlines, holidays)
so answers are grounded in current numbers. Uses the Anthropic key already in .env.
"""
from __future__ import annotations

import json
import logging

from scanner import holidays as hol
from scanner.options_chain import build_chain, _instruments, now_ist, today_ist

logger = logging.getLogger(__name__)
MODEL = "claude-haiku-5-5"

KNOWLEDGE = """
Reference notes for answering (use these definitions, do not restate them at length):
- Max pain: the expiry-day settlement price at which total option-writer payout is lowest. It is a weak magnet. It matters mostly in the last 1-2 sessions. Far from expiry, or in a strong trend, spot can sit well away from it for days.
- Call wall / put wall: strikes with the highest call / put open interest. Writers defend them, so they act as soft resistance / support until they break.
- PCR: put OI divided by call OI. Above 1 means more put writing (supportive). Below 1 means call-heavy.
- Basis: futures minus spot. Positive basis is normal carry; a jump or collapse signals positioning or stress.
- OI change with price: rising price + rising OI = fresh longs; rising price + falling OI = short covering; falling price + rising OI = fresh shorts; falling price + falling OI = long unwinding.
- Spot far above max pain with a call wall breached usually means trend/short covering. Call writers are losing money and cover, which pushes price further up. Max pain then carries little weight until expiry approaches.
- Holidays and expiry shifts change which day is expiry.
Rules for your answers:
- Use only numbers in the snapshot. If a number is missing or errored, say so. Never invent prices, levels or dates.
- Say how fresh the snapshot is (its as_of time).
- Give likely readings with reasons and what would change them. No certainty.
- You may describe what a setup would imply and its risks. Do not say "buy" or "sell" as an instruction, and do not size positions. The user makes the decision.
- Keep answers focused: short paragraphs or a few bullets. Plain text, no tables.
"""


def _safe(fn, *args):
    try:
        return fn(*args)
    except Exception as e:
        logger.warning(f"Snapshot part failed: {e}")
        return {"error": str(e)}


def _chain_summary(kite, name: str) -> dict:
    today = today_ist()
    rows = [r for r in _instruments(kite) if r["name"] == name
            and r["instrument_type"] in ("CE", "PE") and r["expiry"] >= today]
    if not rows:
        return {"name": name, "error": "no live expiry found"}
    expiry = min(r["expiry"] for r in rows)
    c = build_chain(kite, name, expiry, window=8)
    if "error" in c:
        return {"name": name, "error": c["error"]}
    spot = c["spot"]
    calls = [r for r in c["rows"] if r.get("call") and r["strike"] > spot]
    puts = [r for r in c["rows"] if r.get("put") and r["strike"] < spot]
    call_wall = max(calls, key=lambda r: r["call"]["oi"])["strike"] if calls else None
    put_wall = max(puts, key=lambda r: r["put"]["oi"])["strike"] if puts else None
    return {
        "name": name, "expiry": c["expiry"], "days_left": c["days_left"], "spot": spot,
        "max_pain": c["max_pain"], "spot_vs_max_pain": c["spot_vs_max_pain"],
        "pcr": c["pcr"], "call_wall_above_spot": call_wall, "put_wall_below_spot": put_wall,
        "atm_iv": c["atm_iv"], "iv_percentile": (c.get("iv_percentile") or {}).get("percentile"),
        "as_of": c["as_of"],
    }


def build_snapshot(kite) -> dict:
    from scanner import market_feed as mf
    from scanner import fii_dii as fd
    from scanner import index_futures as xf

    snap = {"as_of_ist": now_ist().strftime("%Y-%m-%d %H:%M:%S"), "kite_connected": kite is not None}
    if kite is not None:
        snap["options"] = [_safe(_chain_summary, kite, n) for n in ("NIFTY", "BANKNIFTY")]
        fut = _safe(xf.fetch_index_futures, kite)
        snap["india_index_futures"] = [
            {k: r[k] for k in ("name", "expiry", "last_price", "change_pct", "spot", "spot_change_pct", "basis", "oi_change_pct")}
            for r in fut.get("rows", [])] if isinstance(fut, dict) and fut.get("available") else fut
    gf = _safe(mf.fetch_global_futures)
    snap["overseas_futures"] = gf.get("rows", gf) if isinstance(gf, dict) else gf
    snap["fii_fo_latest"] = _safe(lambda: fd.fo_analyse(fd.load_fo_records()))
    snap["fii_dii_cash_latest"] = _safe(lambda: fd.analyse(fd.load_records()))
    news = _safe(mf.fetch_news)
    snap["high_impact_headlines"] = [
        {"title": n["title"], "source": n["source"], "pubDate": n["pubDate"]}
        for n in news if isinstance(news, list) and n.get("impact") == "high"][:6] if isinstance(news, list) else news
    events = _safe(mf.fetch_upcoming)
    snap["upcoming_events"] = events[:8] if isinstance(events, list) else events
    snap["upcoming_exchange_holidays"] = _safe(lambda: hol.upcoming(today_ist(), 60)[:5])
    return snap


def answer(api_key: str, question: str, history: list[dict], snapshot: dict) -> str:
    import anthropic
    client = anthropic.Anthropic(api_key=api_key)
    system = (
        "You are Kestrel's market analyst, answering Bhavin, an Indian F&O options trader "
        "(Zerodha, ₹5 lakh capital). Answer general market questions, grounded in the live snapshot.\n\n"
        + KNOWLEDGE
        + "\nLIVE SNAPSHOT (JSON):\n"
        + json.dumps(snapshot, default=str, ensure_ascii=False)
    )
    messages = history[-12:] + [{"role": "user", "content": question}]
    resp = client.messages.create(model=MODEL, max_tokens=1200, system=system, messages=messages)
    return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
