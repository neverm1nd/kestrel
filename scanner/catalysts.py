"""Macro catalysts: the Tier-1 event risk flag, and rule-based headline sentiment with sector tags.

Tier-1 events are RBI MPC, the US Fed (FOMC), CPI / inflation, and the Union Budget. They come from the
economic calendar and the RBI schedule in scanner/market_feed.py. Index constituent earnings are not in
that feed, so they are not flagged here.

Headline sentiment is rule-based keyword matching, not a model. It is a first pass for a quick read,
not a forecast.
"""
import re
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
WINDOW_HOURS = 24

TIER1 = [
    ("RBI MPC", re.compile(r"\brbi\b|\bmpc\b|monetary policy|repo rate", re.I)),
    ("FOMC", re.compile(r"\bfomc\b|federal funds|fed (rate|interest|decision|chair)|\bfed\b.*(rate|decision)", re.I)),
    ("CPI", re.compile(r"\bcpi\b|consumer price|inflation", re.I)),
    ("Budget", re.compile(r"union budget|\bbudget\b", re.I)),
]

BULLISH = [r"rally", r"surge", r"jump", r"\brise", r"\bgain", r"record high", r"beat", r"upgrade",
           r"rate cut", r"cut rates", r"inflow", r"\bbuy", r"strong", r"soar", r"higher", r"boost", r"recover"]
BEARISH = [r"\bfall", r"slump", r"plunge", r"\bdrop", r"declin", r"\bmiss", r"downgrade", r"rate hike",
           r"outflow", r"\bsell", r"weak", r"crash", r"tumbl", r"\blower\b", r"\bwar\b", r"tariff",
           r"sanction", r"slide", r"loss"]
BULL_RE = [re.compile(p, re.I) for p in BULLISH]
BEAR_RE = [re.compile(p, re.I) for p in BEARISH]

SECTORS = {
    "Banks": r"\bbank|\brbi\b|lending|loan|\bnpa|credit growth|deposit",
    "IT": r"\bit (stock|sector|index)|infosys|\btcs\b|wipro|hcl tech|software|outsourc|nasdaq|h-1b",
    "Auto": r"\bauto\b|maruti|tata motors|two-wheeler|\bev\b|car sales",
    "Oil & Gas": r"crude|\boil\b|opec|brent|\bongc\b|natural gas",
    "Metals": r"\bmetal|steel|hindalco|copper|aluminium|\bzinc",
    "Pharma": r"pharma|usfda|\bdrug|sun pharma|healthcare",
    "FMCG": r"\bfmcg\b|\bhul\b|consumer goods|\bitc\b",
    "Realty": r"realty|real estate|housing",
    "Telecom": r"telecom|airtel|\bjio\b",
    "Power": r"\bpower\b|\bntpc\b|renewable",
    "Rupee / exporters": r"rupee|dollar",
}
SECTOR_RE = {k: re.compile(v, re.I) for k, v in SECTORS.items()}


def tag_headline(text: str) -> dict:
    """Sentiment from keyword hits (bullish minus bearish), and the sectors the headline touches."""
    bull = sum(1 for r in BULL_RE if r.search(text))
    bear = sum(1 for r in BEAR_RE if r.search(text))
    score = bull - bear
    sentiment = "Bullish" if score > 0 else "Bearish" if score < 0 else "Neutral"
    sectors = [name for name, r in SECTOR_RE.items() if r.search(text)]
    return {"sentiment": sentiment, "sentiment_score": score, "sectors": sectors}


def _tier1_kind(title: str) -> str | None:
    for kind, rx in TIER1:
        if rx.search(title or ""):
            return kind
    return None


def _event_time(e: dict) -> datetime | None:
    """Event start as an aware datetime. Calendar items carry an ISO timestamp with an offset.
    Date-only items (the RBI schedule) are taken as 10:00 IST."""
    raw = str(e.get("date") or "")
    try:
        if "T" in raw:
            t = datetime.fromisoformat(raw)
            return t if t.tzinfo else t.replace(tzinfo=IST)
        return datetime.fromisoformat(raw[:10]).replace(hour=10, minute=0, tzinfo=IST)
    except ValueError:
        return None


def flag(events: list[dict], now: datetime) -> dict:
    """HIGH EVENT RISK when a Tier-1 macro event starts within the next 24 hours."""
    hits = []
    for e in events or []:
        kind = _tier1_kind(e.get("title", ""))
        t = _event_time(e)
        if not kind or t is None:
            continue
        if now <= t <= now + timedelta(hours=WINDOW_HOURS):
            hits.append({"kind": kind, "title": e.get("title", ""), "at": t.isoformat(timespec="minutes"),
                         "hours_away": round((t - now).total_seconds() / 3600, 1)})
    hits.sort(key=lambda h: h["hours_away"])
    return {"high_event_risk": bool(hits), "events": hits, "window_hours": WINDOW_HOURS}
