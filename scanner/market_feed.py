"""
Global markets, market news and upcoming events, ported from Apex Desk.

- Global indices: Yahoo Finance chart API (no login needed), cached 60s.
- News: market RSS feeds, filtered to India/macro relevance, impact-tagged, cached 5 min.
- Upcoming: ForexFactory high-impact USD/INR events plus RBI MPC dates, cached 1 hour.

Requests use the same User-Agent and timeouts as the Apex Desk backend.
"""

from __future__ import annotations

import logging
import re
import time
import urllib.request
import json
from pathlib import Path
from datetime import datetime, timedelta, timezone

logger = logging.getLogger("scanner.market_feed")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

# ── Global markets ───────────────────────────────────────────────

GLOBAL_MARKETS = [
    ("^GSPC", "S&P 500", "US", "Americas"), ("^DJI", "Dow Jones", "US", "Americas"),
    ("^IXIC", "NASDAQ", "US", "Americas"), ("^RUT", "Russell 2000", "US", "Americas"),
    ("^GSPTSE", "TSX", "CA", "Americas"), ("^BVSP", "IBOVESPA", "BR", "Americas"),
    ("^FTSE", "FTSE 100", "GB", "Europe"), ("^GDAXI", "DAX", "DE", "Europe"),
    ("^FCHI", "CAC 40", "FR", "Europe"), ("^STOXX50E", "Euro Stoxx 50", "EU", "Europe"),
    ("^SSMI", "SMI", "CH", "Europe"), ("^AEX", "AEX", "NL", "Europe"),
    ("^IBEX", "IBEX 35", "ES", "Europe"), ("FTSEMIB.MI", "FTSE MIB", "IT", "Europe"),
    ("^N225", "Nikkei 225", "JP", "Asia-Pacific"), ("^HSI", "Hang Seng", "HK", "Asia-Pacific"),
    ("000001.SS", "Shanghai Comp.", "CN", "Asia-Pacific"), ("000300.SS", "CSI 300", "CN", "Asia-Pacific"),
    ("^KS11", "KOSPI", "KR", "Asia-Pacific"), ("^AXJO", "ASX 200", "AU", "Asia-Pacific"),
    ("^TWII", "Taiwan Weighted", "TW", "Asia-Pacific"), ("^STI", "STI Singapore", "SG", "Asia-Pacific"),
    ("^NSEI", "Nifty 50", "IN", "Asia-Pacific"), ("^BSESN", "Sensex", "IN", "Asia-Pacific"),
    ("^JKSE", "Jakarta Comp.", "ID", "Asia-Pacific"), ("^TASI.SR", "Tadawul", "SA", "ME & Africa"),
    ("^DFMGI", "DFM Dubai", "AE", "ME & Africa"), ("^J203.JO", "JSE All Share", "ZA", "ME & Africa"),
    ("IMOEX.ME", "MOEX Russia", "RU", "ME & Africa"), ("^SET.BK", "SET Thailand", "TH", "Asia-Pacific"),
]

# Overseas index futures: these trade while India is open, so they are the live read on the Indian open.
GLOBAL_FUTURES_FILE = Path(__file__).resolve().parent.parent / "config" / "global_futures.json"


def _load_list(key: str) -> list[tuple]:
    try:
        data = json.loads(GLOBAL_FUTURES_FILE.read_text(encoding="utf-8"))
        return [(f["symbol"], f["name"], f["country"], f["region"]) for f in data[key]]
    except Exception:
        return []


GLOBAL_FUTURES = _load_list("futures")
COMMODITIES = _load_list("commodities")
ETF_PROXIES = _load_list("etf_proxies")
_etf_cache: dict = {"data": None, "ts": 0.0}
IST_TZ = timezone(timedelta(hours=5, minutes=30))


def fetch_etf_proxy(symbol: str, name: str, country: str, region: str) -> dict | None:
    """Latest price including pre-market and after-hours (Yahoo, 5-minute bars)."""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/"
           f"{urllib.request.quote(symbol, safe='')}?interval=5m&range=1d&includePrePost=true")
    try:
        js = _get_json(url)
    except Exception:
        return None
    res = (((js or {}).get("chart") or {}).get("result") or [None])[0]
    if not res:
        return None
    closes = (((res.get("indicators") or {}).get("quote") or [{}])[0].get("close")) or []
    stamps = res.get("timestamp") or []
    pairs = [(t, c) for t, c in zip(stamps, closes) if c is not None]
    prev = (res.get("meta") or {}).get("chartPreviousClose")
    if not pairs or not prev:
        return None
    t_last, last = pairs[-1]
    change = last - prev
    return {
        "symbol": symbol, "name": name, "country": country, "region": region,
        "price": round(last, 2), "change": round(change, 2),
        "change_pct": round(change / prev * 100, 2),
        "as_of": datetime.fromtimestamp(t_last, IST_TZ).strftime("%d %b %H:%M IST"),
    }


def fetch_etf_proxies() -> dict:
    if _etf_cache["data"] is not None and time.time() - _etf_cache["ts"] < 8:
        return _etf_cache["data"]
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(lambda m: fetch_etf_proxy(*m), ETF_PROXIES))
    data = {"rows": [r for r in results if r],
            "missing": [m[1] for m, r in zip(ETF_PROXIES, results) if r is None]}
    _etf_cache.update(data=data, ts=time.time())
    return data
_comm_cache: dict = {"data": None, "ts": 0.0}


def fetch_commodities() -> list[dict]:
    """Gold, oil and USD/INR. These move Indian sectors and the rupee."""
    if _comm_cache["data"] is not None and time.time() - _comm_cache["ts"] < 8:
        return _comm_cache["data"]
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=6) as ex:
        results = list(ex.map(lambda m: fetch_one_index(*m), COMMODITIES))
    data = {"rows": [r for r in results if r],
            "missing": [m[1] for m, r in zip(COMMODITIES, results) if r is None]}
    _comm_cache.update(data=data, ts=time.time())
    return data

_global_cache: dict = {"data": None, "ts": 0.0}
_gfut_cache: dict = {"data": None, "ts": 0.0}


def _get_json(url: str, timeout: int = 8):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _get_text(url: str, timeout: int = 8) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


def fetch_one_index(symbol: str, name: str, country: str, region: str) -> dict | None:
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/"
           f"{urllib.request.quote(symbol, safe='')}?interval=1d&range=1d")
    try:
        js = _get_json(url)
    except Exception:
        return None
    meta = (((js or {}).get("chart") or {}).get("result") or [{}])[0].get("meta")
    if not meta:
        return None
    price = meta.get("regularMarketPrice")
    prev = meta.get("chartPreviousClose")
    if price is None or not prev:
        return None
    change = price - prev
    return {
        "symbol": symbol, "name": name, "country": country, "region": region,
        "price": round(price, 2), "change": round(change, 2),
        "change_pct": round(change / prev * 100, 2),
    }


def fetch_global_markets() -> list[dict]:
    if _global_cache["data"] and time.time() - _global_cache["ts"] < 60:
        return _global_cache["data"]
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=10) as ex:
        results = list(ex.map(lambda m: fetch_one_index(*m), GLOBAL_MARKETS))
    data = [r for r in results if r]
    _global_cache.update(data=data, ts=time.time())
    return data


def fetch_global_futures() -> list[dict]:
    """Overseas index futures. Symbols that Yahoo doesn't return are left out and listed in `missing`."""
    if _gfut_cache["data"] and time.time() - _gfut_cache["ts"] < 8:
        return _gfut_cache["data"]
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(lambda m: fetch_one_index(*m), GLOBAL_FUTURES))
    rows = [r for r in results if r]
    missing = [m[1] for m, r in zip(GLOBAL_FUTURES, results) if r is None]
    data = {"rows": rows, "missing": missing}
    _gfut_cache.update(data=data, ts=time.time())
    return data


# ── News ─────────────────────────────────────────────────────────

# Checked from the server: these return RSS with items. Removed: Reuters (public RSS retired, DNS fails),
# MoneyControl (403 to automated clients), Economic Times (serves an HTML page at its RSS address, so it
# never produced items without any error).
NEWS_SOURCES = [
    ("https://www.livemint.com/rss/markets", "LiveMint"),
    ("https://www.business-standard.com/rss/markets-106.rss", "Business Std"),
    ("https://feeds.feedburner.com/ndtvprofit-latest", "NDTV Profit"),
    ("https://www.thehindubusinessline.com/markets/feeder/default.rss", "BusinessLine"),
]

RELEVANT_PATTERNS = [re.compile(p, re.I) for p in [
    r"\bnifty\b", r"\bsensex\b", r"bank.?nifty", r"\bnse\b", r"\bbse\b",
    r"stock market", r"equity", r"equities", r"share market", r"\bindex\b", r"\bindices\b",
    r"\brbi\b", r"reserve bank", r"repo rate", r"monetary policy", r"\bsebi\b",
    r"federal reserve", r"\bfomc\b", r"\bfed\b", r"rate cut", r"rate hike", r"interest rate",
    r"\binflation\b", r"\bcpi\b", r"\bwpi\b", r"\bgdp\b", r"\bpmi\b",
    r"\bbudget\b", r"fiscal (deficit|policy)", r"\bgst\b",
    r"\bimf\b", r"world bank", r"\bopec\b",
    r"\brupee\b", r"\bforex\b", r"dollar index", r"usd.?inr",
    r"crude oil", r"\bbrent\b", r"\bwti\b", r"gold price", r"\bsilver\b",
    r"bond yield", r"\btreasury\b", r"10.year yield",
    r"quarterly result", r"q[1-4] result", r"net profit", r"\bearnings\b",
    r"\bipo\b", r"\bfpo\b", r"\bmerger\b", r"\bacquisition\b", r"\bdividend\b",
    r"\bfii\b", r"\bdii\b", r"foreign (invest|portfolio|instit)",
    r"trade war", r"\btariff", r"\bsanction", r"\bwar\b", r"geopolit",
    r"\brecession\b", r"economic slowdown",
    r"non.?farm payroll", r"\bnfp\b", r"jobless claims", r"unemployment rate",
    r"retail sales", r"\bpce\b", r"producer price",
]]

IRRELEVANT_PATTERNS = [re.compile(p, re.I) for p in [
    r"\bcricket\b", r"\bipl\b", r"\bt20\b", r"world cup.*cricket",
    r"\bfootball\b", r"\bsoccer\b", r"\bhockey\b", r"\btennis\b",
    r"\bfilm\b", r"\bmovie\b", r"\bbollywood\b", r"\bactor\b", r"\bactress\b",
    r"\bcelebrity\b", r"\bwedding\b",
    r"hospital (launch|open|inaugurat)", r"inaugurates? hospital",
    r"opens? (new )?(hospital|clinic|school|mall)",
    r"\baward (ceremony|show|night)", r"\bfilmfare\b",
]]

HIGH_PATTERNS = [re.compile(p, re.I) for p in [
    r"\brbi\b", r"reserve bank", r"repo rate", r"monetary policy",
    r"federal reserve", r"\bfomc\b", r"\bfed\b", r"rate cut", r"rate hike", r"interest rate",
    r"\binflation\b", r"\bcpi\b", r"\bwpi\b", r"\bgdp\b",
    r"\bbudget\b", r"\bsebi\b",
    r"\bwar\b", r"\bsanction", r"\btariff", r"trade war", r"geopolit",
    r"\brecession\b", r"\bcrash\b", r"circuit breaker",
    r"crude oil.*price", r"oil price", r"\bopec\b",
    r"rupee.*fall", r"rupee.*drop", r"rupee.*low", r"dollar.*high",
    r"\bimf\b", r"world bank", r"non.?farm payroll", r"\bnfp\b",
]]
MEDIUM_PATTERNS = [re.compile(p, re.I) for p in [
    r"\bfii\b", r"\bdii\b", r"foreign invest",
    r"quarterly result", r"\bearnings\b", r"net profit", r"revenue",
    r"\bipo\b", r"\bmerger\b", r"\bacquisition\b", r"\bdividend\b",
    r"\bnifty\b", r"\bsensex\b", r"bank.?nifty",
    r"crude oil", r"\brupee\b", r"\bdollar\b",
    r"\bgold\b", r"\bbond\b", r"\byield\b",
    r"\binsider\b", r"\bfraud\b", r"\bscam\b",
]]


def is_relevant(text: str) -> bool:
    if any(r.search(text) for r in IRRELEVANT_PATTERNS):
        return False
    return any(r.search(text) for r in RELEVANT_PATTERNS)


def classify_impact(text: str) -> str:
    if any(r.search(text) for r in HIGH_PATTERNS):
        return "high"
    if any(r.search(text) for r in MEDIUM_PATTERNS):
        return "medium"
    return "low"


def parse_rss(xml: str, source: str) -> list[dict]:
    """Lightweight RSS item parser (no dependencies), same approach as the Apex Desk backend."""
    items = []
    for m in re.finditer(r"<item[^>]*>([\s\S]*?)</item>", xml, re.I):
        block = m.group(1)

        def get(tag: str) -> str:
            cdata = re.search(rf"<{tag}[^>]*><!\[CDATA\[([\s\S]*?)\]\]></{tag}>", block, re.I)
            if cdata:
                return cdata.group(1).strip()
            plain = re.search(rf"<{tag}[^>]*>([\s\S]*?)</{tag}>", block, re.I)
            return re.sub(r"<[^>]+>", "", plain.group(1)).strip() if plain else ""

        title = get("title")
        link = get("link")
        pub = get("pubDate")
        desc = get("description")[:250]
        if title:
            items.append({"title": title, "link": link, "pubDate": pub, "description": desc, "source": source})
    return items


_news_cache: dict = {"data": None, "ts": 0.0}


def _parse_pubdate(s: str) -> float:
    try:
        from email.utils import parsedate_to_datetime
        return parsedate_to_datetime(s).timestamp()
    except Exception:
        return 0.0


from scanner.catalysts import tag_headline  # noqa: E402


def fetch_news() -> list[dict]:
    if _news_cache["data"] is not None and time.time() - _news_cache["ts"] < 300:
        return _news_cache["data"]
    from concurrent.futures import ThreadPoolExecutor

    def one(src):
        url, name = src
        try:
            return parse_rss(_get_text(url), name)
        except Exception as e:
            logger.warning(f"News feed failed: {name}: {e}")
            return []

    with ThreadPoolExecutor(max_workers=5) as ex:
        feeds = list(ex.map(one, NEWS_SOURCES))
    items = []
    for item in (i for f in feeds for i in f):
        text = item["title"] + " " + item["description"]
        if not is_relevant(text):
            continue
        item["impact"] = classify_impact(text)
        item.update(tag_headline(text))
        ts = _parse_pubdate(item["pubDate"])  # seconds since epoch, 0.0 when the date can't be read
        item["ts"] = ts
        item["published_at"] = datetime.fromtimestamp(ts, IST_TZ).isoformat(timespec="minutes") if ts else None
        items.append(item)
    items.sort(key=lambda x: x["ts"], reverse=True)
    items = items[:40]
    _news_cache.update(data=items, ts=time.time())
    return items


# ── Upcoming events ──────────────────────────────────────────────

RBI_MPC_DATES = ["2026-04-07", "2026-06-05", "2026-08-06", "2026-10-07", "2026-12-04"]
RELEVANT_COUNTRIES = {"USD", "INR", "EUR", "GBP", "JPY", "CNY"}

_upcoming_cache: dict = {"data": None, "ts": 0.0, "ttl": 3600}
# The ForexFactory weekly file answers 429 (rate limit) at times. A failed fetch is retried after 5 minutes,
# not kept for an hour. (ff_calendar_nextweek.json returns 404 from this server, so it is not requested.)
CALENDAR_RETRY_SEC = 300


def fetch_upcoming() -> list[dict]:
    if _upcoming_cache["data"] is not None and time.time() - _upcoming_cache["ts"] < _upcoming_cache["ttl"]:
        return _upcoming_cache["data"]
    events = []
    fetched_ok = False
    for url in ("https://nfs.faireconomy.media/ff_calendar_thisweek.json",):
        try:
            rows = _get_json(url)
            fetched_ok = True
            for e in rows:
                if e.get("impact") == "High" and e.get("country") in RELEVANT_COUNTRIES:
                    events.append({
                        "title": e.get("title"), "date": e.get("date"), "time": e.get("time"),
                        "country": e.get("country"), "impact": "high",
                        "forecast": e.get("forecast") or None, "previous": e.get("previous") or None,
                        "source": "ForexFactory",
                    })
        except Exception as ex:
            logger.warning(f"Economic calendar failed: {url}: {ex}")

    now = time.time()
    for d in RBI_MPC_DATES:
        t = datetime.fromisoformat(d).replace(tzinfo=timezone.utc).timestamp()
        if now <= t <= now + 90 * 86400:
            events.append({
                "title": "RBI MPC Decision", "date": d, "time": "10:00am", "country": "INR",
                "impact": "high", "forecast": None, "previous": None,
                "note": "Monetary Policy Committee rate decision", "source": "RBI",
            })

    def sort_key(e):
        try:
            return datetime.fromisoformat(str(e["date"])[:19]).timestamp()
        except Exception:
            return 0.0

    events.sort(key=sort_key)
    events = events[:30]
    _upcoming_cache.update(data=events, ts=time.time(), ttl=3600 if fetched_ok else CALENDAR_RETRY_SEC)
    return events
