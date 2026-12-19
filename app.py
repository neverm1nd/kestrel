"""
Systematic Trading System — FastAPI Backend

API endpoints for:
- Kite authentication & live market data
- Pre-market report (manual or live)
- Risk state monitoring
- Entry checklist validation
- Trade proposals with approval workflow
- Order execution on Kite
- Position monitoring with auto-exit
- Trade journal CRUD
- Performance analytics
- Strategy engine
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from html import escape as html_escape
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

load_dotenv()

from core.risk_manager import RiskManager
from core.trade_journal import TradeJournal
from scanner.pre_market import PreMarketScanner
from scanner.regime_detector import RegimeDetector
from scanner.oi_scanner import OIScanner
from strategies.strategy_engine import StrategyEngine

from logging.handlers import TimedRotatingFileHandler  # noqa: E402
from pathlib import Path as _Path  # noqa: E402

_LOG_DIR = _Path(os.getenv("KESTREL_DATA_DIR") or (_Path(__file__).resolve().parent / "data"))  # tests point this at a temp dir
PROPOSALS_FILE = _LOG_DIR / "proposals.json"
_LOG_DIR.mkdir(exist_ok=True)
_file_log = TimedRotatingFileHandler(_LOG_DIR / "kestrel.log", when="midnight",
                                     backupCount=30, encoding="utf-8")  # one file per day, 30 kept
_file_log.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
logging.basicConfig(level=logging.INFO, handlers=[logging.StreamHandler(), _file_log])

from scanner.telegram_ops import prune_log as _prune_telegram_log  # noqa: E402
_prune_telegram_log(30)
logger = logging.getLogger(__name__)


# ── Kite integration (optional — works without it) ──────────────

kite_auth = None
market_data = None
order_mgr = None
position_monitor = None
oi_scanner = None
_kite_available = False

try:
    from kite.auth import KiteAuth
    from kite.market_data import MarketDataService
    from kite.order_manager import OrderManager
    from kite.position_monitor import PositionMonitor, MonitoredPosition
    _kite_available = True
    logger.info("Kite Connect modules loaded")
except ImportError as e:
    logger.warning(f"Kite Connect not available: {e}. Running in offline mode.")


# ── App Setup ────────────────────────────────────────────────────

def _restore_saved_session() -> bool:
    """Bring the Kite services up from today's saved token, without a login. True when ready."""
    global kite_auth, market_data, order_mgr, position_monitor, oi_scanner
    if not _kite_available:
        return False
    if market_data is not None:
        return True
    try:
        auth = KiteAuth()
    except FileNotFoundError:
        return False
    if not auth._access_token:      # no token saved for today: a fresh login is needed
        return False
    kite_auth = auth
    kite = auth._kite
    market_data = MarketDataService(kite)
    order_mgr = OrderManager(kite, risk_mgr, journal, state_file=PROPOSALS_FILE)
    position_monitor = PositionMonitor(kite, order_mgr, journal, risk_mgr)
    oi_scanner = OIScanner(kite)
    logger.info("Kite session restored from today's saved token")
    return True


def _resync_after_outage() -> None:
    """When the Kite link returns: re-read the order status of every proposal, so nothing acts on stale state."""
    if order_mgr is None:
        return
    for pid in list(getattr(order_mgr, "_proposals", {}).keys()):
        try:
            order_mgr.sync_order_status(pid)
        except Exception as e:
            logger.warning(f"Resync failed for {pid}: {e}")
    logger.info("Order status re-synced after the Kite connection returned")


async def _auto_connect_loop() -> None:
    """Restore the Kite session on startup and after any network drop, retrying every 30 seconds."""
    while True:
        try:
            if market_data is None:
                await asyncio.to_thread(_restore_saved_session)
        except Exception as e:
            logger.warning(f"Auto-connect: {e}")
        await asyncio.sleep(30)


async def _volatility_capture_loop() -> None:
    """Capture the ATM NIFTY straddle at 09:20 IST on each trading day, for the Volatility edge panel.
    Reads quotes only."""
    from scanner import volatility_edge as ve
    from scanner.options_chain import now_ist
    from scanner.pro_tools import _nearest_expiry
    last_day = None
    while True:
        try:
            n = now_ist()
            if last_day != n.date() and ve.capture_window(n) and kite_auth and kite_auth.is_authenticated:
                kite = kite_auth.get_kite()
                exp = await asyncio.to_thread(_nearest_expiry, kite, "NIFTY")
                if exp:
                    snap = await asyncio.to_thread(ve.capture, kite, exp, "0920")
                    if snap:
                        last_day = n.date()
                        logger.info(f"09:20 straddle captured: {snap['straddle']} for {snap['expiry']}")
        except Exception as e:
            logger.warning(f"09:20 straddle capture failed: {e}")
        await asyncio.sleep(30)


async def _post_market_loop() -> None:
    """At 15:45 IST on trading days, once per day: fetch the FII/DII and F&O participant data, sync closed
    Kite positions into the journal, and save the day's last Day Trend snapshot. Reads and records only."""
    from core import daytrend_store as dts
    from core import journal_sync
    from scanner import fii_dii as fd
    from scanner import trade_quality as tq
    from scanner.options_chain import now_ist
    last_day = None
    last_manual = None
    while True:
        try:
            n = now_ist()
            mins = n.hour * 60 + n.minute
            if last_manual != n.date() and tq.is_trading_day(n.date()) and 935 <= mins <= 950:
                # 15:35 IST: record the day's closed manual trades from Kite (core/manual_journal.py).
                from core import manual_journal
                if kite_auth and kite_auth.is_authenticated:
                    got = await asyncio.to_thread(manual_journal.sync_manual_trades, kite_auth.get_kite(), journal, n)
                    logger.info(f"15:35 post-market: {len(got)} manual trade(s) journaled")
                last_manual = n.date()
            if last_day != n.date() and tq.is_trading_day(n.date()) and 945 <= mins <= 960:
                day = n.strftime("%Y-%m-%d")
                fii = await asyncio.to_thread(fd.sync_all)
                closed = []
                if kite_auth and kite_auth.is_authenticated:
                    closed = await asyncio.to_thread(journal_sync.sync, kite_auth.get_kite(), journal, n)
                eod = await asyncio.to_thread(dts.save_eod, day)
                last_day = n.date()
                logger.info(f"15:45 post-market: FII/DII sync {fii.get('fo_fetched', '?')} F&O days, "
                            f"{len(closed)} trade(s) closed, EOD snapshot {'saved' if eod else 'not available'}")
        except Exception as e:
            logger.warning(f"Post-market job failed: {e}")
        await asyncio.sleep(60)


async def _market_history_loop() -> None:
    """Every 5 minutes from 09:15 to 15:30 IST on trading days, store NIFTY's PCR and ATM IV (with max pain and
    OI walls). The 15:30 reading is also kept as the closing levels. Reads quotes only."""
    from core import market_store as ms
    from scanner import volatility_edge as ve
    from scanner import trade_quality as tq
    from scanner.options_chain import build_chain, now_ist
    from scanner.pro_tools import _nearest_expiry
    done = set()
    while True:
        try:
            n = now_ist()
            mins = n.hour * 60 + n.minute
            if (tq.is_trading_day(n.date()) and 555 <= mins <= 930 and mins % 5 == 0
                    and (n.date(), mins) not in done and kite_auth and kite_auth.is_authenticated):
                kite = kite_auth.get_kite()
                exp = await asyncio.to_thread(_nearest_expiry, kite, "NIFTY")
                if exp:
                    chain = await asyncio.to_thread(build_chain, kite, "NIFTY", exp, 12)
                    walls = ve.snapshot_from_chain(chain, "5min") or {}
                    ts = n.isoformat(timespec="seconds")
                    day = n.strftime("%Y-%m-%d")
                    await asyncio.to_thread(ms.record, "NIFTY", ts, day, chain, walls)
                    if mins == 930:
                        await asyncio.to_thread(ms.record_close, "NIFTY", day, chain, walls, ts)
                    done.add((n.date(), mins))
                    logger.info(f"Market history saved {ts}: PCR {chain.get('pcr')}")
        except Exception as e:
            logger.warning(f"Market history capture failed: {e}")
        await asyncio.sleep(30)


async def _breadth_scan_loop() -> None:
    """Index heavyweight OI breadth at 09:20, 10:15, 11:30, 13:30 and 14:45 IST on trading days.
    Reads quotes only."""
    from scanner import breadth as br
    from scanner.options_chain import now_ist
    done = set()  # (date, slot) already scanned in this run
    while True:
        try:
            n = now_ist()
            slot = br.slot_due(n)
            if slot and (n.date(), slot) not in done and kite_auth and kite_auth.is_authenticated:
                kite = kite_auth.get_kite()
                res = await asyncio.to_thread(br.scan, kite, slot)
                br.save(res)
                done.add((n.date(), slot))
                logger.info(f"Breadth scan {slot}: breadth {res['breadth']} from {res['names_with_data']} names")
        except Exception as e:
            logger.warning(f"Breadth scan failed: {e}")
        await asyncio.sleep(30)


async def _iv_record_loop() -> None:
    """Record each index's nearest-expiry ATM IV once per trading day, between 15:15 and 15:29 IST,
    so IV percentile builds its own history. Reads quotes only."""
    from scanner import trade_quality as tq
    from scanner.options_chain import now_ist
    last_day = None
    while True:
        try:
            n = now_ist()
            mins = n.hour * 60 + n.minute
            if (last_day != n.date() and 915 <= mins <= 929 and tq.is_trading_day(n.date())
                    and kite_auth and kite_auth.is_authenticated):
                done = await asyncio.to_thread(tq.record_daily_iv, kite_auth.get_kite())
                logger.info(f"Daily ATM IV recorded: {done}")
                if any(v is not None for v in done.values()):
                    last_day = n.date()
        except Exception as e:
            logger.warning(f"Daily IV record failed: {e}")
        await asyncio.sleep(120)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Systematic Trading System starting...")
    logger.info(f"Kite integration: {'available' if _kite_available else 'offline mode'}")
    # Catch up on anything missed while the server was down, then keep auto-fetching in the evening
    startup_task = asyncio.create_task(_fii_startup_sync())
    loop_task = asyncio.create_task(_fii_autofetch_loop())
    connect_task = asyncio.create_task(_auto_connect_loop())
    iv_task = asyncio.create_task(_iv_record_loop())
    vol_task = asyncio.create_task(_volatility_capture_loop())
    breadth_task = asyncio.create_task(_breadth_scan_loop())
    history_task = asyncio.create_task(_market_history_loop())
    postmarket_task = asyncio.create_task(_post_market_loop())
    try:
        from scanner import exit_monitor
        from scanner import telegram_ops as _tg_alert
        exit_monitor.start(lambda: _get_stream() if kite_auth and kite_auth.is_authenticated else None,
                           lambda: kite_auth.get_kite() if kite_auth and kite_auth.is_authenticated else None,
                           lambda: order_mgr, lambda text, buttons=None, silent=False: _tg_alert.send_alert(text, buttons, silent))
    except Exception as e:
        logger.warning(f"Exit monitor not started: {e}")
    try:
        from scanner import telegram_ops as tg
        tg.configure(lambda: kite_auth.get_kite() if kite_auth and kite_auth.is_authenticated else None,
                     lambda: order_mgr, risk_mgr, journal)
        tg.start()
    except Exception as e:
        logger.warning(f"Telegram link not started: {e}")
    try:
        from scanner import connection_watch as cw
        cw.start(lambda: kite_auth.get_kite() if kite_auth and kite_auth._access_token else None,
                 tg.send_alert, on_restore=_resync_after_outage)
    except Exception as e:
        logger.warning(f"Kite connection watch not started: {e}")
    yield
    loop_task.cancel()
    connect_task.cancel()
    iv_task.cancel()
    vol_task.cancel()
    breadth_task.cancel()
    history_task.cancel()
    postmarket_task.cancel()
    startup_task.cancel()
    # Stop background tasks on shutdown
    if position_monitor and position_monitor.is_running:
        position_monitor.stop()
    if oi_scanner and oi_scanner.is_running:
        oi_scanner.stop_hourly()
    logger.info("Shutting down.")


app = FastAPI(title="Kestrel Terminal", lifespan=lifespan)


from scanner import connection_watch as cw  # noqa: E402


@app.exception_handler(StarletteHTTPException)
async def _http_error(request: Request, exc: StarletteHTTPException):
    """Turn network failures inside HTTPException details into a clear message."""
    status, kind, msg = cw.describe_error(Exception(str(exc.detail)))
    if kind == "other":
        status, msg = exc.status_code, str(exc.detail)
    return JSONResponse({"detail": msg, "kind": kind}, status_code=status, headers=exc.headers)


@app.exception_handler(Exception)
async def _unhandled_error(request: Request, exc: Exception):
    """Every unexpected error returns JSON with a readable message, never a bare 500 page."""
    status, kind, msg = cw.describe_error(exc)
    if kind == "other":
        logger.error("Unhandled error on %s: %s", request.url.path, exc, exc_info=exc)
    return JSONResponse({"detail": msg, "kind": kind}, status_code=status)

# Who may call the API. Kestrel is reachable only on your tailnet (Tailscale serve), and it has no login of
# its own, so two guards stop other web pages from driving it through your browser:
#  1. CORS: only Kestrel's own address (and local) may read responses or send JSON from a browser.
#  2. Every request that changes something (POST/PUT/PATCH/DELETE on /api) must carry the header
#     X-Kestrel-Client. Browsers only send custom headers after a CORS check, which other sites now fail;
#     the dashboard adds it to every call. Scripts on the server (curl) can add it too.
# Optional: KESTREL_ALLOWED_USERS=you@example.com,... restricts the tailnet users Tailscale says are calling.
_ORIGINS = [o.strip() for o in os.getenv(
    "KESTREL_ORIGINS", "https://ip-172-26-11-98.tail066935.ts.net,http://127.0.0.1:8000,http://localhost:8000"
).split(",") if o.strip()]
_ALLOWED_USERS = {u.strip().lower() for u in os.getenv("KESTREL_ALLOWED_USERS", "").split(",") if u.strip()}
CLIENT_HEADER = "x-kestrel-client"


@app.middleware("http")
async def _guard(request: Request, call_next):
    path = request.url.path
    if _ALLOWED_USERS:
        who = (request.headers.get("tailscale-user-login") or "").lower()
        if who and who not in _ALLOWED_USERS:
            return JSONResponse({"detail": "Not allowed for this tailnet user."}, status_code=403)
    if (path.startswith("/api/") and request.method in ("POST", "PUT", "PATCH", "DELETE")
            and not request.headers.get(CLIENT_HEADER)):
        return JSONResponse({"detail": "Missing X-Kestrel-Client header (blocked as a possible cross-site "
                                       "request)."}, status_code=403)
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Core singletons (always available)
risk_mgr = RiskManager()
journal = TradeJournal()
engine = StrategyEngine()
scanner = PreMarketScanner()
detector = RegimeDetector()


# ── Pydantic Models ──────────────────────────────────────────────

class MarketData(BaseModel):
    india_vix: float
    nifty_spot: float
    banknifty_spot: float
    nifty_change_pct: float = 0.0
    sgx_nifty: float = 0.0
    us_futures_change_pct: float = 0.0
    asia_sentiment: str = "neutral"
    events_today: list[str] = []
    events_this_week: list[str] = []
    adx: float = 0.0
    rsi: float = 50.0
    pcr_oi: float = 1.0
    max_pain: float = 0.0


class TradeInput(BaseModel):
    underlying: str
    strategy: str
    direction: str = "neutral"
    regime_at_entry: str = ""
    vix_at_entry: float = 0.0
    spot_at_entry: float = 0.0
    setup_reason: str = ""
    max_risk_inr: float = 0.0
    planned_stop_loss: float = 0.0
    planned_target: float = 0.0
    premium_collected: float = 0.0
    premium_paid: float = 0.0
    margin_used: float = 0.0
    emotion_at_entry: str = "calm"
    legs: list[dict] = []
    notes: str = ""


class TradeUpdate(BaseModel):
    pnl_gross: float | None = None
    pnl_net: float | None = None
    exit_reason: str | None = None
    emotion_at_exit: str | None = None
    followed_plan: bool | None = None
    plan_violation: str | None = None
    lesson_learned: str | None = None
    execution_score: int | None = None
    status: str | None = None
    notes: str | None = None


class ChecklistInput(BaseModel):
    regime: str
    strategy: str
    vix: float
    risk_inr: float
    upcoming_events: list[str] = []
    bid_ask_spread_pct: float = 0.0


class TradeValidation(BaseModel):
    strategy: str
    risk_inr: float
    lots: int
    margin_required: float = 0
    direction: str = "neutral"


class ProposalInput(BaseModel):
    underlying: str = "NIFTY"
    strategy: str = "short_strangle"
    direction: str = "neutral"
    expiry: str | None = None
    num_lots: int = 1
    setup_reason: str = ""
    legs: list[dict] = []


class ApprovalInput(BaseModel):
    emotion: str = "calm"


# ══════════════════════════════════════════════════════════════════
# KITE CONNECT — Authentication & Live Data
# ══════════════════════════════════════════════════════════════════

@app.get("/api/kite/status")
async def kite_status():
    """Check Kite Connect authentication status."""
    if not _kite_available:
        return {"available": False, "reason": "kiteconnect package not installed"}
    if not kite_auth:
        return {"available": True, "authenticated": False, "reason": "Not initialized — call /api/kite/login first"}
    return {"available": True, **kite_auth.get_status()}


@app.get("/api/kite/login")
async def kite_login():
    """
    Step 1: Get the Kite login URL.
    Open this URL in your browser, log in, and copy the request_token
    from the redirect URL.
    """
    global kite_auth, market_data, order_mgr, position_monitor, oi_scanner
    if not _kite_available:
        raise HTTPException(400, "kiteconnect package not installed. Run: pip install kiteconnect")

    try:
        kite_auth = KiteAuth()
    except FileNotFoundError as e:
        raise HTTPException(400, str(e))

    # Check if already authenticated today
    if kite_auth.is_authenticated:
        # Initialize all Kite-dependent services from saved session
        kite = kite_auth.get_kite()
        if not market_data:
            market_data = MarketDataService(kite)
        if not order_mgr:
            order_mgr = OrderManager(kite, risk_mgr, journal, state_file=PROPOSALS_FILE)
        if not position_monitor:
            position_monitor = PositionMonitor(kite, order_mgr, journal, risk_mgr)
        if not oi_scanner:
            oi_scanner = OIScanner(kite)
        logger.info("All Kite services initialized from saved session")
        return {
            "status": "already_authenticated",
            "message": "You're already logged in for today!",
            **kite_auth.get_status(),
        }

    login_url = kite_auth.get_login_url()
    return {
        "status": "login_required",
        "login_url": login_url,
        "instructions": (
            "1. Open the login_url in your browser\n"
            "2. Log in with your Zerodha credentials\n"
            "3. After login, you'll be redirected to a URL like:\n"
            "   https://127.0.0.1/?request_token=XXXXX&action=login\n"
            "4. Copy the request_token value\n"
            "5. POST it to /api/kite/session"
        ),
    }


def _login_page(title: str, body: str, ok: bool) -> HTMLResponse:
    colour = "#22c55e" if ok else "#f59e0b"
    refresh = ""
    closer = ""
    if ok:
        # tell the dashboard tab that login finished, then close this tab
        closer = ('<script>if (window.opener) { try { window.opener.postMessage("kite-connected", window.location.origin); } catch (e) {} }'
                  'setTimeout(function () { window.close(); }, 1500);</script>')
    page = (
        '<!doctype html><html><head><meta charset="utf-8">' + refresh + '<title>Kestrel login</title>'
        '<style>body{font-family:system-ui,sans-serif;background:#0b1020;color:#e5e7eb;display:flex;'
        'min-height:100vh;align-items:center;justify-content:center;margin:0}'
        '.card{max-width:460px;padding:28px;border:1px solid #1f2937;border-radius:12px;background:#111827}'
        'h1{font-size:20px;margin:0 0 12px;color:' + colour + '}p{line-height:1.5;margin:0}</style></head>'
        '<body><div class="card"><h1>' + html_escape(title) + '</h1><p>' + html_escape(body) + '</p></div>' + closer + '</body></html>'
    )
    return HTMLResponse(page, status_code=200 if ok else 400)


@app.get("/auth/start")
async def kite_login_start():
    """One-tap login (the Telegram link): straight to Zerodha's login page. Zerodha then sends the browser
    to the redirect URL set in your Kite developer app, /api/kite/callback (or /auth/callback)."""
    global kite_auth
    if not _kite_available:
        return _login_page("Kite not available", "The kiteconnect package is not installed on the server.", ok=False)
    try:
        if kite_auth is None:
            kite_auth = KiteAuth()
        if kite_auth.is_authenticated:
            return _login_page("Already logged in", "Kestrel is already connected to Kite for today.", ok=True)
        return RedirectResponse(kite_auth.get_login_url(), status_code=302)
    except Exception as e:
        logger.warning(f"Login start failed: {e}")
        return _login_page("Could not start the login", "Check the Kestrel console for details.", ok=False)


def _announce_login(who: str) -> None:
    try:
        from scanner import telegram_ops as tg
        tg.send_alert(f"Logged in to Kite{who}. Kestrel is connected for today (until about 6:00 AM).",
                      silent=True)
    except Exception as e:
        logger.warning(f"Login confirmation not sent: {e}")


@app.get("/auth/callback")
async def kite_callback_alias(request_token: str = "", status: str = "", action: str = ""):
    """Same as /api/kite/callback, so either address works as the Kite redirect URL."""
    return await kite_callback(request_token, status, action)


@app.get("/api/kite/callback")
async def kite_callback(request_token: str = "", status: str = "", action: str = ""):
    """Kite sends the browser here after you log in. Exchanges the token and reconnects, with no copy-paste."""
    global kite_auth
    if not request_token or (status and status != "success"):
        return _login_page("Login not completed", "Go back to Kestrel and press Log in to Kite again.", ok=False)
    try:
        if kite_auth is None:
            kite_auth = KiteAuth()
        await kite_session(request_token)
    except HTTPException as e:
        return _login_page("Kite login failed", str(e.detail), ok=False)
    except Exception as e:
        logger.warning(f"Kite callback failed: {e}")
        return _login_page("Kite login failed", "Check the Kestrel console for details.", ok=False)
    name = ""
    try:
        name = (kite_auth.get_status() or {}).get("user_name", "") or ""
    except Exception:
        pass
    who = f" as {name}" if name else ""
    _announce_login(who)
    return _login_page("Connected to Kite", f"Logged in{who}. You can close this tab.", ok=True)


@app.post("/api/kite/session")
async def kite_session(request_token: str):
    """
    Step 2: Exchange request_token for access_token.
    This completes authentication for the day.
    """
    global kite_auth, market_data, order_mgr, position_monitor, oi_scanner

    if not kite_auth:
        raise HTTPException(400, "Call /api/kite/login first")

    result = kite_auth.generate_session(request_token)

    if result.get("success"):
        # Initialize all Kite-dependent services
        kite = kite_auth.get_kite()
        market_data = MarketDataService(kite)
        order_mgr = OrderManager(kite, risk_mgr, journal, state_file=PROPOSALS_FILE)
        position_monitor = PositionMonitor(kite, order_mgr, journal, risk_mgr)
        oi_scanner = OIScanner(kite)

        logger.info("All Kite services initialized")
        return {
            "status": "authenticated",
            **result,
            "services": {
                "market_data": True,
                "order_manager": True,
                "position_monitor": True,
                "oi_scanner": True,
            },
        }
    else:
        raise HTTPException(401, result.get("error", "Authentication failed"))


# ══════════════════════════════════════════════════════════════════
# LIVE MARKET DATA
# ══════════════════════════════════════════════════════════════════

@app.post("/api/kite/disconnect")
async def kite_disconnect():
    """Disconnect Kite session and reset all services."""
    global kite_auth, market_data, order_mgr, position_monitor, oi_scanner
    if position_monitor and position_monitor.is_running:
        position_monitor.stop()
    if oi_scanner and oi_scanner.is_running:
        oi_scanner.stop_hourly()
    kite_auth = None
    market_data = None
    order_mgr = None
    position_monitor = None
    oi_scanner = None
    logger.info("Kite disconnected — all services reset")
    try:
        from kite.auth import TOKEN_FILE
        TOKEN_FILE.unlink(missing_ok=True)   # so the auto-connect does not restore the saved login
        logger.info("Saved Kite token cleared")
    except Exception as e:
        logger.warning(f"Could not clear saved token: {e}")
    return {"status": "disconnected"}


@app.get("/api/live/health")
async def live_health():
    """Link to Kite: online or offline, when it dropped, and why."""
    from scanner import connection_watch as cw
    return cw.status()


@app.get("/api/live/snapshot")
async def live_market_snapshot():
    """Get live market snapshot (VIX, Nifty, BankNifty) from Kite."""
    if not market_data:
        return {"india_vix": 0, "nifty_spot": 0, "banknifty_spot": 0, "nifty_change_pct": 0, "banknifty_change_pct": 0, "authenticated": False}
    try:
        return market_data.get_market_snapshot()
    except Exception as e:
        raise HTTPException(500, f"Failed to fetch market data: {e}")


@app.get("/api/live/option-chain")
async def live_option_chain(underlying: str = "NIFTY", expiry: str | None = None):
    """Get live option chain with LTP, OI, and approximate delta."""
    if not market_data:
        return {"options": [], "authenticated": False}
    try:
        return market_data.get_option_chain(underlying, expiry)
    except Exception as e:
        raise HTTPException(500, f"Failed to fetch option chain: {e}")


@app.get("/api/live/positions")
async def live_positions():
    """Get current positions from Kite."""
    if not market_data:
        return {"net": [], "day": [], "authenticated": False}
    return market_data.get_positions()


@app.get("/api/live/orders")
async def live_orders():
    """Get today's orders from Kite."""
    if not market_data:
        return []
    return market_data.get_orders()


@app.get("/api/live/funds")
async def live_funds():
    """Funds, margin, intraday MTM, realised and unrealised P&L, and today's orders from one read of Kite.
    Trade, Today and Journal all use this, so they show the same numbers."""
    from core import kite_funds
    if not kite_auth or not kite_auth.is_authenticated:
        return {"authenticated": False}
    return await asyncio.to_thread(kite_funds.fetch, kite_auth.get_kite())


@app.get("/api/live/margins")
async def live_margins():
    """Get account margins."""
    if not market_data:
        return {"equity": {}, "commodity": {}, "authenticated": False}
    return market_data.get_margins()


@app.get("/api/live/pre-market")
async def live_pre_market():
    """
    Generate pre-market report using LIVE data from Kite.
    No manual input needed — fetches VIX, spot prices automatically.
    """
    if not market_data:
        raise HTTPException(400, "Not authenticated.")
    try:
        snapshot = market_data.get_market_snapshot()
        report = scanner.generate_report(
            india_vix=snapshot["india_vix"],
            nifty_spot=snapshot["nifty_spot"],
            banknifty_spot=snapshot["banknifty_spot"],
            nifty_change_pct=snapshot["nifty_change_pct"],
        )
        text_report = scanner.print_report(report)
        return {
            "source": "live",
            "market_snapshot": snapshot,
            "report": {
                "date": report.date,
                "regime": report.regime.regime.value,
                "vix": report.regime.india_vix,
                "nifty": report.regime.nifty_spot,
                "banknifty": report.regime.banknifty_spot,
                "bias": report.morning_bias,
                "suggested_strategies": report.suggested_strategies,
                "setups": report.suggested_setups,
                "risk_state": {
                    "daily_pnl": report.risk_state.daily_pnl,
                    "weekly_pnl": report.risk_state.weekly_pnl,
                    "monthly_pnl": report.risk_state.monthly_pnl,
                    "open_positions": report.risk_state.open_positions,
                    "drawdown_pct": report.risk_state.drawdown_pct,
                },
                "notes": report.regime.regime_notes,
            },
            "text": text_report,
        }
    except Exception as e:
        raise HTTPException(500, f"Failed to generate live report: {e}")


# ══════════════════════════════════════════════════════════════════
# TRADE PROPOSALS — Propose → Approve → Execute
# ══════════════════════════════════════════════════════════════════

@app.post("/api/trade/propose")
async def propose_trade(data: ProposalInput):
    """
    Create a trade proposal.

    The system will:
    1. Fetch live option chain (if authenticated)
    2. Select strikes based on strategy rules
    3. Run risk checklist
    4. Create a proposal for your approval

    You can also pass pre-built legs for manual proposals.
    """
    if not order_mgr:
        raise HTTPException(400, "Not authenticated. Call /api/kite/login first.")

    try:
        # Get current market data
        snapshot = market_data.get_market_snapshot()
        vix = snapshot["india_vix"]
        spot = snapshot["nifty_spot"] if data.underlying == "NIFTY" else snapshot["banknifty_spot"]
        regime = engine.classify_regime(vix)

        if data.legs:
            # Manual legs provided
            legs = data.legs
        else:
            # Auto-select strikes from option chain
            chain = market_data.get_option_chain(
                data.underlying,
                data.expiry,
            )
            # Automatic strike selection on this endpoint is disabled: it cannot read
            # the current option-chain format. Trade ideas come from the Engine (Telegram
            # or the Engine tab), which builds and checks the legs itself.
            raise HTTPException(
                400,
                "Automatic strike selection is disabled here. Use the Engine tab or Telegram "
                "to build and approve trades.",
            )
            setup = engine.select_strikes(
                strategy=data.strategy,
                underlying=data.underlying,
                spot=spot,
                option_chain=chain,
                vix=vix,
            )
            if not setup or "error" in setup:
                raise HTTPException(
                    400,
                    (setup or {}).get("error", "Could not find suitable strikes for this setup"),
                )
            legs = setup.get("legs", [])

        lot_size = market_data.get_lot_size(data.underlying)

        proposal = order_mgr.create_proposal(
            underlying=data.underlying,
            strategy=data.strategy,
            legs=legs,
            regime=regime.value,
            direction=data.direction,
            expiry=data.expiry or market_data.get_nearest_expiry(data.underlying),
            spot=spot,
            vix=vix,
            setup_reason=data.setup_reason,
            lot_size=lot_size,
            num_lots=data.num_lots,
        )

        return proposal.to_dict()

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Failed to create proposal: {e}")


@app.get("/api/trade/proposals")
async def get_proposals(status: str | None = None):
    """Get all trade proposals. Filter by status: pending, placed, rejected, etc.
    Pending ones carry ttl_remaining_sec: seconds left before approval refuses them."""
    if not order_mgr:
        return []
    from scanner import approval
    out = order_mgr.get_proposals(status)
    for d in out:
        if d.get("status") == "pending":
            p = order_mgr.get_proposal(d["proposal_id"])
            if p is not None:
                d["ttl_remaining_sec"] = round(approval.proposal_ttl_sec(p) - approval.age_sec(p))
    return out


@app.post("/api/trade/approve/{proposal_id}")
async def approve_trade(proposal_id: str, data: ApprovalInput | None = None):
    """
    APPROVE a proposal — this places REAL orders on Kite.
    Only call this when you've reviewed and want to execute.
    """
    if not order_mgr:
        raise HTTPException(400, "Not authenticated.")

    emotion = data.emotion if data else "calm"
    from scanner import approval
    kite = kite_auth.get_kite() if kite_auth and kite_auth.is_authenticated else None
    # Same path as Telegram: approval window, safe placement, trailing stop for 9:30 picks. Runs in a
    # thread so the server keeps answering while fills are confirmed.
    out = await asyncio.to_thread(approval.approve, order_mgr, kite, proposal_id, "limit", emotion)
    if not out["ok"] and not (out["result"] or {}).get("placed"):
        raise HTTPException(400, out["message"])
    return {**(out["result"] or {}), "message": out["message"]}


@app.post("/api/trade/reject/{proposal_id}")
async def reject_trade(proposal_id: str, reason: str = ""):
    """Reject a proposal — no orders placed."""
    if not order_mgr:
        raise HTTPException(400, "Not authenticated.")
    return order_mgr.reject_proposal(proposal_id, reason)


@app.post("/api/trade/cancel/{proposal_id}")
async def cancel_trade(proposal_id: str):
    """Cancel all open orders for a placed proposal."""
    if not order_mgr:
        raise HTTPException(400, "Not authenticated.")
    return order_mgr.cancel_orders(proposal_id)


@app.get("/api/trade/sync/{proposal_id}")
async def sync_order_status(proposal_id: str):
    """Sync order fill status from Kite."""
    if not order_mgr:
        raise HTTPException(400, "Not authenticated.")
    return order_mgr.sync_order_status(proposal_id)


# ══════════════════════════════════════════════════════════════════
# POSITION MONITOR
# ══════════════════════════════════════════════════════════════════

@app.get("/api/monitor/positions")
async def monitored_positions():
    """Get all positions being monitored for SL/target."""
    if not position_monitor:
        return {"running": False, "positions": []}
    return {
        "running": position_monitor.is_running,
        "positions": position_monitor.get_monitored(),
    }


@app.post("/api/monitor/start")
async def start_monitor(interval: int = 10):
    """Start the position monitor (checks every N seconds)."""
    if not position_monitor:
        raise HTTPException(400, "Not authenticated.")
    # Retired: the legacy poller sent market-order stops. Exits now run from the live-tick monitor
    # (scanner/exit_monitor.py, status at /api/exit-monitor), which places limit orders only.
    return {"status": "retired", "message": "Exits run from the live-tick monitor (/api/exit-monitor). "
            "The old poller is no longer started."}


@app.post("/api/monitor/stop")
async def stop_monitor():
    """Stop the position monitor."""
    if position_monitor:
        position_monitor.stop()
    return {"status": "stopped"}


# ══════════════════════════════════════════════════════════════════
# ORIGINAL ENDPOINTS (always work, with or without Kite)
# ══════════════════════════════════════════════════════════════════

# ── Pre-Market & Regime (manual input) ──────────────────────────

@app.post("/api/pre-market")
async def pre_market_report(data: MarketData):
    """Generate the morning pre-market report (manual data input)."""
    report = scanner.generate_report(
        india_vix=data.india_vix,
        nifty_spot=data.nifty_spot,
        banknifty_spot=data.banknifty_spot,
        nifty_change_pct=data.nifty_change_pct,
        sgx_nifty=data.sgx_nifty,
        us_futures_change_pct=data.us_futures_change_pct,
        asia_sentiment=data.asia_sentiment,
        events_today=data.events_today,
        events_this_week=data.events_this_week,
        adx=data.adx,
        rsi=data.rsi,
        pcr_oi=data.pcr_oi,
        max_pain=data.max_pain,
    )
    text_report = scanner.print_report(report)
    return {
        "report": {
            "date": report.date,
            "regime": report.regime.regime.value,
            "vix": report.regime.india_vix,
            "nifty": report.regime.nifty_spot,
            "banknifty": report.regime.banknifty_spot,
            "bias": report.morning_bias,
            "suggested_strategies": report.suggested_strategies,
            "setups": report.suggested_setups,
            "events_today": report.events_today,
            "risk_state": {
                "daily_pnl": report.risk_state.daily_pnl,
                "weekly_pnl": report.risk_state.weekly_pnl,
                "monthly_pnl": report.risk_state.monthly_pnl,
                "open_positions": report.risk_state.open_positions,
                "drawdown_pct": report.risk_state.drawdown_pct,
            },
            "notes": report.regime.regime_notes,
        },
        "text": text_report,
    }


@app.post("/api/regime")
async def classify_regime(data: MarketData):
    """Classify market regime from current data."""
    snapshot = detector.analyze(
        india_vix=data.india_vix,
        nifty_spot=data.nifty_spot,
        banknifty_spot=data.banknifty_spot,
        nifty_change_pct=data.nifty_change_pct,
        adx_14=data.adx,
        rsi_14=data.rsi,
        pcr_oi=data.pcr_oi,
        max_pain=data.max_pain,
    )
    regime_filter = detector.get_strategy_filter(snapshot.regime)
    strategies = engine.get_strategies_for_regime(snapshot.regime)
    return {
        "regime": snapshot.regime.value,
        "vix": snapshot.india_vix,
        "notes": snapshot.regime_notes,
        "strategies": strategies,
        "dos_and_donts": regime_filter,
    }


# ── Risk Management ─────────────────────────────────────────────

def _kite_day_pnl():
    """Kite's intraday MTM across all positions, including manual trades (same figure as /api/live/funds)."""
    if not kite_auth or not kite_auth.is_authenticated:
        return None
    from core import kite_funds
    return kite_funds.intraday_mtm(kite_auth.get_kite())


risk_mgr.live_pnl_provider = _kite_day_pnl


def _kite_available_capital():
    """Kite's available cash for trading (live_balance), or None when Kite is not connected."""
    if not kite_auth or not kite_auth.is_authenticated:
        return None
    eq = (kite_auth.get_kite().margins() or {}).get("equity") or {}
    v = (eq.get("available") or {}).get("live_balance")
    return float(v) if v else None


risk_mgr.live_capital_provider = _kite_available_capital


class DailyLossLimit(BaseModel):
    max_daily_loss_inr: float


@app.post("/api/risk/limit")
async def set_daily_loss_limit(body: DailyLossLimit):
    try:
        return await asyncio.to_thread(risk_mgr.set_daily_loss_limit, body.max_daily_loss_inr)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/risk")
async def risk_state():
    """Get current risk state."""
    can = await asyncio.to_thread(risk_mgr.can_trade)
    state = risk_mgr.get_risk_state()
    return {
        "can_trade": can["allowed"],
        "reason": can["reason"],
        "checks": can["checks"],
        "state": state,
        "daily_loss_limit": risk_mgr._risk["max_daily_loss_inr"],
        "lock_active": risk_mgr._lock_active(),
    }


@app.post("/api/risk/validate")
async def validate_trade(data: TradeValidation):
    """Validate a specific trade against risk rules."""
    result = risk_mgr.validate_trade(
        strategy=data.strategy,
        risk_inr=data.risk_inr,
        lots=data.lots,
        margin_required=data.margin_required,
        direction=data.direction,
    )
    return result


@app.post("/api/risk/checklist")
async def run_checklist(data: ChecklistInput):
    """Run the full entry checklist."""
    result = risk_mgr.run_checklist(
        regime=data.regime,
        strategy=data.strategy,
        vix=data.vix,
        risk_inr=data.risk_inr,
        upcoming_events=data.upcoming_events,
        bid_ask_spread_pct=data.bid_ask_spread_pct,
    )
    return result


@app.post("/api/risk/position-size")
async def calc_position_size(
    premium_per_lot: float,
    lot_size: int = 25,
    strategy: str = "short_strangle",
    vix: float = 15.0,
):
    """Calculate position size based on risk rules."""
    return risk_mgr.calculate_position_size(premium_per_lot, lot_size, strategy, vix)


# ── Trade Journal ────────────────────────────────────────────────

@app.post("/api/journal/trade")
async def log_trade(data: TradeInput):
    """Log a new trade to the journal."""
    from core.models import TradeEntry

    entry = TradeEntry(
        trade_date=datetime.now().strftime("%Y-%m-%d"),
        timestamp_entry=datetime.now().isoformat(),
        underlying=data.underlying,
        strategy=data.strategy,
        direction=data.direction,
        regime_at_entry=data.regime_at_entry,
        vix_at_entry=data.vix_at_entry,
        spot_at_entry=data.spot_at_entry,
        setup_reason=data.setup_reason,
        max_risk_inr=data.max_risk_inr,
        planned_stop_loss=data.planned_stop_loss,
        planned_target=data.planned_target,
        premium_collected=data.premium_collected,
        premium_paid=data.premium_paid,
        margin_used=data.margin_used,
        emotion_at_entry=data.emotion_at_entry,
        legs=data.legs,
        notes=data.notes,
        status="entered",
    )

    if data.planned_stop_loss and data.planned_target:
        entry.risk_reward_ratio = data.planned_target / data.planned_stop_loss

    trade_id = journal.log_trade(entry)
    return {"id": trade_id, "status": "logged"}


@app.patch("/api/journal/trade/{trade_id}")
async def update_trade(trade_id: str, data: TradeUpdate):
    """Update a trade (exit, add lesson, etc.)."""
    fields = data.model_dump(exclude_none=True)
    if "status" in fields and fields["status"] == "exited":
        fields["exit_ts"] = datetime.now().isoformat()
    ok = journal.update_trade(trade_id, **fields)
    if not ok:
        raise HTTPException(404, "Trade not found or no valid fields")
    return {"id": trade_id, "updated": True}


@app.get("/api/journal/trades")
async def get_trades(
    start_date: str | None = None,
    end_date: str | None = None,
    strategy: str | None = None,
    underlying: str | None = None,
    status: str | None = None,
    limit: int = 50,
):
    """Query trades with filters."""
    return journal.get_trades(
        start_date=start_date,
        end_date=end_date,
        strategy=strategy,
        underlying=underlying,
        status=status,
        limit=limit,
    )


@app.get("/api/journal/trade/{trade_id}")
async def get_trade(trade_id: str):
    """Get a single trade."""
    t = journal.get_trade(trade_id)
    if not t:
        raise HTTPException(404, "Trade not found")
    return t


@app.get("/api/journal/open")
async def get_open_trades():
    """Get all open positions."""
    return journal.get_open_trades()


@app.get("/api/journal/daily")
async def daily_summary(date: str | None = None):
    """Get daily trading summary."""
    return journal.get_daily_summary(date)


# ── Performance Analytics ────────────────────────────────────────

@app.get("/api/analytics/performance")
async def performance(period: str = "monthly"):
    """Get performance metrics."""
    from dataclasses import asdict
    metrics = journal.get_performance(period)
    return asdict(metrics)


@app.get("/api/analytics/emotions")
async def emotion_analysis(start_date: str | None = None):
    """Analyze emotional patterns in trading."""
    return journal.get_emotion_analysis(start_date)


@app.get("/api/analytics/export")
async def export_trades(start_date: str | None = None):
    """Export trades to CSV."""
    filepath = str(Path(__file__).parent / "data" / "trades_export.csv")
    result = journal.export_csv(filepath, start_date)
    return {"message": result, "file": filepath}


# ── Strategy Engine ──────────────────────────────────────────────

@app.get("/api/strategy/for-regime")
async def strategies_for_regime(vix: float):
    """Get strategies appropriate for current VIX level."""
    regime = engine.classify_regime(vix)
    info = engine.get_regime_info(regime)
    strategies = engine.get_strategies_for_regime(regime)
    return {
        "regime": info,
        "strategies": strategies,
    }


@app.get("/api/strategy/{name}")
async def strategy_rules(name: str):
    """Get full rules for a strategy."""
    rules = engine.get_strategy_rules(name)
    if not rules:
        raise HTTPException(404, f"Strategy '{name}' not found")
    return rules


# ══════════════════════════════════════════════════════════════════
# OI SCANNER — Open Interest Buildup Detection
# ══════════════════════════════════════════════════════════════════

@app.post("/api/scanner/oi/scan")
async def run_oi_scan():
    """Run a full OI scan on all F&O stock futures."""
    if not oi_scanner:
        raise HTTPException(400, "Not authenticated. Connect Kite first.")
    try:
        results = oi_scanner.scan()
        return {
            "status": "complete",
            "total": len(results),
            "summary": oi_scanner.get_summary(),
        }
    except Exception as e:
        raise HTTPException(500, f"OI scan failed: {e}")


@app.get("/api/scanner/oi/results")
async def oi_results(signal: str | None = None, min_strength: float = 0.0):
    """Get last OI scan results. Filter by signal type and minimum strength."""
    if not oi_scanner:
        return {"results": [], "count": 0, "summary": {"scanned": 0, "timestamp": None}}

    if signal == "long_buildup":
        data = oi_scanner.get_long_buildup(min_strength)
    elif signal == "short_buildup":
        data = oi_scanner.get_short_buildup(min_strength)
    elif signal == "short_covering":
        data = oi_scanner.get_short_covering()
    elif signal == "long_unwinding":
        data = oi_scanner.get_long_unwinding()
    else:
        data = oi_scanner.get_last_scan()
        if min_strength > 0:
            data = [d for d in data if d["signal_strength"] >= min_strength]

    return {
        "results": data,
        "count": len(data),
        "summary": oi_scanner.get_summary(),
    }


@app.get("/api/scanner/oi/summary")
async def oi_summary():
    """Get OI scan summary (counts by signal type)."""
    if not oi_scanner:
        return {"scanned": 0, "timestamp": None, "scanner_running": False}
    summary = oi_scanner.get_summary()
    summary["scanner_running"] = oi_scanner.is_running
    return summary


@app.post("/api/scanner/oi/start")
async def start_oi_scanner():
    """Start the hourly OI scanner (10:15 to 15:30 IST)."""
    if not oi_scanner:
        raise HTTPException(400, "Not authenticated.")
    if oi_scanner.is_running:
        return {"status": "already_running"}
    asyncio.create_task(oi_scanner.start_hourly())
    return {"status": "started", "schedule": "Every hour from 10:15 to 15:30 IST"}


@app.post("/api/scanner/oi/stop")
async def stop_oi_scanner():
    """Stop the hourly OI scanner."""
    if oi_scanner:
        oi_scanner.stop_hourly()
    return {"status": "stopped"}


@app.get("/api/scanner/oi/backtest")
async def oi_backtest(signal_date: str, trade_date: str):
    """
    Backtest OI signals.
    signal_date: Date to read OI signals from (e.g. 2026-11-20 = Thursday)
    trade_date: Date we would have traded (e.g. 2026-11-21 = Friday)
    """
    if not oi_scanner:
        raise HTTPException(400, "Not authenticated.")
    try:
        result = oi_scanner.backtest(signal_date, trade_date)
        if "error" in result:
            raise HTTPException(400, result["error"])
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Backtest failed: {e}")


@app.get("/api/scanner/oi/history")
async def oi_scan_history():
    """Get today's scan history (hourly snapshots)."""
    if not oi_scanner:
        return []
    return oi_scanner.get_scan_history()


# ── AI Assistant ──────────────────────────────────────────────

ai_assistant = None
_ai_api_key = os.getenv("ANTHROPIC_API_KEY")
if _ai_api_key:
    logger.info("Anthropic API key found — AI assistant available")
else:
    logger.warning("No ANTHROPIC_API_KEY in .env — AI assistant disabled")

# Store conversation histories per session (simple in-memory)
_ai_conversations: dict[str, list] = {}


class AIChatRequest(BaseModel):
    message: str
    session_id: str = "default"


@app.post("/api/ai/chat")
async def ai_chat(req: AIChatRequest):
    global ai_assistant
    if not _ai_api_key:
        raise HTTPException(400, "AI assistant not configured — add ANTHROPIC_API_KEY to .env")

    # Lazy-init assistant (needs oi_scanner which may not exist at import time)
    if not ai_assistant:
        from ai.assistant import TradingAssistant
        # Use the global oi_scanner if authenticated, otherwise create a bare one
        scanner = oi_scanner
        if not scanner:
            # Create a scanner without kite for backtesting (uses historical data files)
            raise HTTPException(400, "Connect to Kite first — the AI assistant needs market data access for backtesting.")
        ai_assistant = TradingAssistant(api_key=_ai_api_key, oi_scanner=scanner)

    # Get or create conversation history
    history = _ai_conversations.get(req.session_id, [])

    try:
        result = await asyncio.to_thread(
            _run_ai_chat_sync, ai_assistant, req.message, history
        )
        # Save conversation history
        _ai_conversations[req.session_id] = result.get("messages", [])
        return result
    except Exception as e:
        logger.error(f"AI chat error: {e}")
        raise HTTPException(500, f"AI assistant error: {str(e)}")


def _run_ai_chat_sync(assistant, message, history):
    """Run the synchronous Claude API call in a thread."""
    import anthropic
    # Need to call the sync version since anthropic SDK is sync
    result = {}
    # Build messages from history
    messages = list(history) if history else []
    messages.append({"role": "user", "content": message})

    # Keep last 20 messages
    if len(messages) > 20:
        messages = messages[-20:]

    backtest_results = []

    for _ in range(5):  # max tool-use iterations
        response = assistant.client.messages.create(
            model=assistant.model,
            max_tokens=4096,
            system=assistant._get_system_prompt(),
            tools=assistant._get_tools() if hasattr(assistant, '_get_tools') else TOOLS,
            messages=messages,
        )

        if response.stop_reason == "tool_use":
            assistant_content = response.content
            # Keep every block as returned (text, tool_use, thinking) so the API accepts it back
            messages.append({"role": "assistant", "content": [
                b.model_dump(exclude_none=True) for b in assistant_content
            ]})

            tool_results = []
            for block in assistant_content:
                if block.type == "tool_use":
                    logger.info(f"AI calling tool: {block.name}({json.dumps(block.input)})")
                    raw = assistant._execute_tool(block.name, block.input)
                    backtest_results.append({
                        "tool": block.name,
                        "input": block.input,
                        "result": json.loads(raw),
                    })
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": raw,
                    })

            messages.append({"role": "user", "content": tool_results})
        else:
            text = ""
            for block in response.content:
                if hasattr(block, "text"):
                    text += block.text

            messages.append({"role": "assistant", "content": text})
            chart_data = assistant._extract_chart_data(backtest_results)

            return {
                "response": text,
                "backtest_data": backtest_results if backtest_results else None,
                "chart_data": chart_data,
                "messages": messages,
            }

    return {"response": "Hit maximum iterations.", "backtest_data": None, "chart_data": None, "messages": messages}


# Import TOOLS from assistant module at module level
try:
    from ai.assistant import TOOLS
except ImportError:
    TOOLS = []


@app.get("/api/scanner/oi/spikes")
async def oi_spike_scan(start: str, end: str, min_oi_chg: float = 2.0, multiple: float = 3.0):
    """Sudden OI spikes on 30-minute bars between start and end (YYYY-MM-DD)."""
    if not oi_scanner:
        raise HTTPException(400, "Connect to Kite first")
    return await asyncio.to_thread(oi_scanner.spike_scan, start, end, min_oi_chg, multiple)


def _require_kite():
    if not kite_auth or not kite_auth.is_authenticated:
        raise HTTPException(400, "Connect to Kite first")
    return kite_auth.get_kite()


@app.get("/api/expiries")
async def expiry_list(months: int = 3):
    """Upcoming F&O expiries grouped by date, soonest first. Expired dates drop off automatically."""
    from scanner import options_chain as oc
    kite = _require_kite()
    rows = await asyncio.to_thread(oc._instruments, kite)
    return oc.expiry_calendar(rows, months=months)


@app.get("/api/option-chain")
async def option_chain(underlying: str, expiry: str, window: int = 12):
    """Option chain for one underlying and expiry (YYYY-MM-DD), with PCR, max pain, ATM IV."""
    from scanner import options_chain as oc
    kite = _require_kite()
    exp = datetime.strptime(expiry, "%Y-%m-%d").date()
    return await asyncio.to_thread(oc.build_chain, kite, underlying.upper(), exp, window)


class IdeasRequest(BaseModel):
    ideas: list[dict]


@app.post("/api/ideas/evaluate")
async def ideas_evaluate(req: IdeasRequest):
    """
    Price trade ideas at bid/ask mid and rank them: expected value, probability of profit, liquidity,
    backtest edge, lots from the risk plan, and a correlation-aware pick. Reads quotes only; nothing is placed.
    Each idea: {symbol, expiry (YYYY-MM-DD), direction (bullish|bearish|neutral), setup (backtest label),
    strategy, legs: [{side: B|S, type: C|P, strike}], plus any notes you want carried through}.
    """
    from scanner import trade_quality as tq
    if not req.ideas or len(req.ideas) > 40:
        raise HTTPException(400, "Send between 1 and 40 ideas")
    for i in req.ideas:
        legs = i.get("legs") or []
        if not i.get("symbol") or not i.get("expiry") or not legs or len(legs) > 4 or any(
                l.get("side") not in ("B", "S") or l.get("type") not in ("C", "P") or not l.get("strike") for l in legs):
            raise HTTPException(400, f"Bad idea: {str(i)[:120]}")
    kite = _require_kite()
    return await asyncio.to_thread(tq.evaluate_ideas, kite, req.ideas)


@app.get("/api/review/weekly")
async def review_weekly(weeks: int = 12):
    from core import review
    return await asyncio.to_thread(review.build, max(1, min(weeks, 104)))


@app.get("/reviews/weekly", response_class=HTMLResponse)
async def review_weekly_page(weeks: int = 12):
    from core import review
    r = await asyncio.to_thread(review.build, max(1, min(weeks, 104)))
    return review.render_html(r)


@app.get("/api/live/risk")
async def live_risk():
    """Risk for every open option position, including trades placed directly in Kite."""
    from scanner import portfolio_watch as pw
    kite = _require_kite()
    limit = risk_mgr._risk["max_daily_loss_inr"] if risk_mgr else 0
    return await asyncio.to_thread(pw.snapshot, kite, limit)


@app.get("/api/engine/auto-index")
async def auto_index(bias: float | None = None):
    """Which index a proposal should use. Bullish: strongest intraday move. Bearish: weakest.
    Neutral: highest IV - RV. Only NIFTY has an IV - RV reading today, so neutral falls back to NIFTY
    until the other indices' own IV is computed."""
    from scanner import index_select as ix
    if bias is None or abs(bias) < 0.25:
        direction = "neutral"
    else:
        direction = "bullish" if bias > 0 else "bearish"
    fut = await market_futures()
    by_name = {r.get("name"): r for r in (fut or {}).get("rows", [])}
    vol = await volatility_edge()
    rows = []
    for name in ("NIFTY", "BANKNIFTY", "SENSEX"):
        r = by_name.get(name) or {}
        rows.append({"name": name, "intraday_pct": r.get("spot_change_pct"),
                     "iv_rv": (vol or {}).get("iv_rv_spread") if name == "NIFTY" else None})
    chosen = ix.pick_index(rows, direction)
    note = ""
    if chosen is None:
        chosen, note = "NIFTY", "no index reading yet, using NIFTY"
    elif direction == "neutral":
        note = "neutral: NIFTY is the only index with an IV - RV reading"
    return {"index": chosen, "direction": direction, "rows": rows, "note": note}


@app.get("/api/engine/nearest-expiry")
async def engine_nearest_expiry(underlying: str = "NIFTY"):
    """Nearest live expiry for an underlying (used by the Trade tab)."""
    from scanner.pro_tools import _nearest_expiry
    kite = _require_kite()
    exp = await asyncio.to_thread(_nearest_expiry, kite, underlying.upper())
    return {"expiry": exp.isoformat() if exp else None}


@app.get("/api/engine/suggest")
async def engine_suggest(underlying: str, expiry: str, bias: float | None = None):
    """Score the daily checklist and show the suggested spread (nothing is placed)."""
    from scanner import trade_engine as te
    from scanner.options_chain import today_ist
    kite = _require_kite()
    exp = datetime.strptime(expiry, "%Y-%m-%d").date()
    return await asyncio.to_thread(te.suggest, kite, order_mgr, risk_mgr, underlying.upper(), exp, False,
                                   expiry_mode=(exp == today_ist()), bias=bias)


@app.post("/api/engine/propose")
async def engine_propose(underlying: str, expiry: str, bias: float | None = None):
    """Same checklist; if it says SUGGEST, create a proposal for your approval in the Trade tab."""
    from scanner import trade_engine as te
    from scanner.options_chain import today_ist
    kite = _require_kite()
    if not order_mgr:
        raise HTTPException(503, "Order manager not ready. Log in to Kite first.")
    exp = datetime.strptime(expiry, "%Y-%m-%d").date()
    return await asyncio.to_thread(te.suggest, kite, order_mgr, risk_mgr, underlying.upper(), exp, True,
                                   expiry_mode=(exp == today_ist()), bias=bias)


@app.get("/api/fii-dii")
async def fii_dii_board():
    from scanner import fii_dii as fd
    return fd.board()


@app.post("/api/fii-dii/sync")
async def fii_dii_sync():
    """Fetch everything that's missing (cash FII/DII, F&O positions) and return the updated board."""
    from scanner import fii_dii as fd
    result = await asyncio.to_thread(fd.sync_all)
    # Also refresh the ATM straddle for the Volatility edge panel, when Kite is logged in.
    try:
        if kite_auth and kite_auth.is_authenticated:
            from scanner import volatility_edge as ve
            from scanner.pro_tools import _nearest_expiry
            kite = kite_auth.get_kite()
            exp = await asyncio.to_thread(_nearest_expiry, kite, "NIFTY")
            if exp:
                await asyncio.to_thread(ve.capture, kite, exp, "sync")
    except Exception as e:
        logger.warning(f"Straddle capture on sync failed: {e}")
    return {"sync": result, **fd.board()}


@app.get("/api/breadth/latest")
async def breadth_latest():
    """Latest index heavyweight OI breadth scan today (None if none yet)."""
    from scanner import breadth as br
    return {"latest": await asyncio.to_thread(br.latest)}


@app.post("/api/breadth/scan")
async def breadth_scan_now():
    """Run a breadth scan now (manual trigger). Reads quotes only."""
    from scanner import breadth as br
    kite = _require_kite()
    res = await asyncio.to_thread(br.scan, kite, "manual")
    await asyncio.to_thread(br.save, res)
    return {"latest": res}


@app.post("/api/daytrend/snapshot")
async def daytrend_snapshot(data: dict):
    """Store the Day Trend read the dashboard just computed. Trades logged later copy the read in effect at entry."""
    from core import daytrend_store as dts
    return await asyncio.to_thread(dts.save, data)


@app.get("/api/day-trend")
async def day_trend_cached():
    """The last saved Day Trend view and its last_updated time. Returns at once, without calling any feed."""
    from core import daytrend_store as dts
    rec = await asyncio.to_thread(dts.load_view)
    if rec is None:
        return {"view": None, "last_updated": None}
    return {"view": rec["view"], "last_updated": rec["last_updated"]}


@app.post("/api/day-trend/view")
async def day_trend_save_view(data: dict):
    """Store the view the dashboard just computed from live feeds."""
    from core import daytrend_store as dts
    return await asyncio.to_thread(dts.save_view, data)


@app.get("/api/daytrend/latest")
async def daytrend_latest():
    """Latest Day Trend snapshot today (for the Trade tab banner)."""
    from core import daytrend_store as dts
    return {"latest": await asyncio.to_thread(dts.latest)}


@app.post("/api/journal/sync-kite")
async def journal_sync_kite():
    """Close out Kestrel trades whose legs are gone from Kite, and record today's closed manual trades from the
    Kite order book (core/manual_journal.py). Used by Sync all and the Journal's Sync Kite Trades button."""
    from core import journal_sync, manual_journal
    from scanner.options_chain import now_ist
    if not (kite_auth and kite_auth.is_authenticated):
        return {"error": "Kite is not connected.", "closed": 0, "manual": []}
    kite = kite_auth.get_kite()
    now = now_ist()
    closed = await asyncio.to_thread(journal_sync.sync, kite, journal, now)
    manual = await asyncio.to_thread(manual_journal.sync_manual_trades, kite, journal, now)
    return {"closed": len(closed), "manual": manual}


@app.get("/api/journal/attribution")
async def journal_attribution():
    """Closed trades with a Day Trend snapshot, grouped by bias bucket and factor vote."""
    return await asyncio.to_thread(journal.attribution)


@app.get("/api/market/option-context")
async def option_context(underlying: str = "NIFTY"):
    """Stored PCR with 15-minute and 1-hour change, and the previous close's option chain levels.
    Works before Kite login, because it reads the database only."""
    from core import market_store as ms
    from scanner.options_chain import now_ist
    return await asyncio.to_thread(ms.context, underlying.upper(), now_ist())


@app.get("/api/risk/vol-size")
async def vol_size(capital: float, risk_pct: float = 1.0, lot_size: int = 75, expected_move: float = 0,
                   vix: float | None = None, regime_tag: str | None = None):
    """Volatility-adjusted lot size. Advisory only: it places nothing."""
    from scanner.position_sizer import vol_size as size
    return await asyncio.to_thread(size, capital, risk_pct, lot_size, expected_move, vix, regime_tag)


@app.get("/api/expiry/status")
async def expiry_status():
    """Nearest expiry and days to expiry for NIFTY, BANKNIFTY and SENSEX, plus the NIFTY gamma / expiry alert.
    DTE needs Kite logged in. The alert uses the latest stored NIFTY reading."""
    from core import market_store as ms
    from scanner import expiry_watch as ew
    from scanner.options_chain import now_ist
    kite = kite_auth.get_kite() if kite_auth and kite_auth.is_authenticated else None
    expiries = await asyncio.to_thread(ew.dte_status, kite)
    ctx = await asyncio.to_thread(ms.context, ew.ALERT_UNDERLYING, now_ist())
    return {"expiries": expiries, "alert": ew.gamma_alert(ctx.get("live"))}


@app.get("/api/volatility/edge")
async def volatility_edge():
    """IV (India VIX) against 30-day NIFTY realised vol, IV percentile, and today's 1-SD straddle range."""
    from scanner import volatility_edge as ve
    return await asyncio.to_thread(ve.vol_edge)


async def _fii_startup_sync():
    from scanner import fii_dii as fd
    try:
        logger.info("FII/DII startup catch-up")
        await asyncio.to_thread(fd.sync_all)
    except Exception as e:
        logger.warning(f"FII/DII startup sync failed: {e}")


async def _fii_autofetch_loop():
    from scanner import fii_dii as fd
    while True:
        try:
            if fd.due_for_autofetch(fd.now_ist()):
                logger.info("FII/DII scheduled auto-fetch")
                await asyncio.to_thread(fd.sync_all)
        except Exception as e:
            logger.warning(f"FII/DII auto-fetch failed: {e}")
        await asyncio.sleep(fd.RETRY_EVERY_MIN * 60)


@app.get("/api/market/global")
async def market_global():
    from scanner import market_feed as mf
    return await asyncio.to_thread(mf.fetch_global_markets)


@app.get("/api/market/futures")
async def market_futures():
    """Near-month index futures (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, SENSEX) with basis vs spot."""
    from scanner import index_futures as xf
    if not kite_auth or not kite_auth.is_authenticated:
        return {"available": False, "reason": "Connect to Kite to see index futures", "rows": []}
    kite = kite_auth.get_kite()
    return await asyncio.to_thread(xf.fetch_index_futures, kite)


_stream = None
_stream_key = None


def _get_stream():
    """Start (or restart after a fresh login) the Kite live feed. None when not logged in."""
    global _stream, _stream_key
    if not kite_auth or not kite_auth.is_authenticated:
        return None
    kite = kite_auth.get_kite()
    key = (kite.api_key, kite.access_token)
    if _stream is None or _stream_key != key:
        if _stream is not None:
            _stream.stop()
        from scanner.live_stream import LiveStream
        _stream = LiveStream(kite.api_key, kite.access_token)
        _stream_key = key
    return _stream


@app.get("/api/market/vwap")
async def market_vwap(underlying: str = "NIFTY"):
    """Intraday VWAP of the nearest futures (1-minute bars from 09:15) and the futures price against it."""
    from scanner import vwap as vw
    from scanner.options_chain import now_ist
    kite = kite_auth.get_kite() if kite_auth and kite_auth.is_authenticated else None
    return await asyncio.to_thread(vw.for_underlying, kite, underlying, now_ist())


@app.get("/api/market/chart-setup")
async def market_chart_setup(symbols: str = "NIFTY,BANKNIFTY,SENSEX"):
    """Trade setup per symbol from the 5- and 15-minute charts, with IV - RV and DTE (scanner/chart_indicators.py).
    Up to 10 comma-separated symbols."""
    from scanner import chart_indicators as ci
    from scanner.options_chain import now_ist
    names = [s.strip().upper() for s in symbols.split(",") if s.strip()]
    kite = kite_auth.get_kite() if kite_auth and kite_auth.is_authenticated else None
    if kite is None:
        return {"error": "Kite is not connected.", "results": []}
    results = await asyncio.to_thread(ci.classify_many, kite, names, now_ist())
    return {"results": results}


@app.get("/api/market/chart-scanner")
async def market_chart_scanner(stocks: int = 7):
    """Chart readings for NIFTY, BANKNIFTY and SENSEX plus the strongest OI-scanner stock buildups (long or short).
    stocks caps how many stocks are added (the call reads at most 10 symbols in all)."""
    from scanner import chart_indicators as ci
    from scanner.options_chain import now_ist
    kite = kite_auth.get_kite() if kite_auth and kite_auth.is_authenticated else None
    if kite is None:
        return {"error": "Kite is not connected.", "results": []}
    names = list(ci.INDEXES)
    if oi_scanner:
        cap = max(0, min(stocks, ci.MAX_SYMBOLS - len(names)))
        buildups = [r for r in oi_scanner.get_last_scan()
                    if r.get("signal") in ("long_buildup", "short_buildup") and r.get("symbol")]
        buildups.sort(key=lambda r: -float(r.get("signal_strength") or 0))
        for r in buildups:
            sym = str(r["symbol"]).upper()
            if sym not in names and len(names) < len(ci.INDEXES) + cap:
                names.append(sym)
    now = now_ist()
    results = await asyncio.to_thread(ci.classify_many, kite, names, now)
    return {"as_of": now.isoformat(timespec="seconds"), "symbols": names, "results": results}


@app.get("/api/exit-monitor")
async def exit_monitor_status():
    """Latest readings from the position monitor: per position MTM, net delta, gamma tier, profit lock."""
    from scanner import exit_monitor
    return exit_monitor.status()


@app.websocket("/ws/ticks")
async def ws_ticks(ws: WebSocket):
    """Client sends {"tokens": [...]}; server pushes changed quotes about once a second."""
    await ws.accept()
    tokens: set[int] = set()
    last_sent: dict = {}
    last_status = None
    try:
        while True:
            try:
                msg = await asyncio.wait_for(ws.receive_text(), timeout=1.0)
                data = json.loads(msg)
                tokens = {int(t) for t in data.get("tokens", []) if t is not None}
                stream = _get_stream()
                if stream:
                    stream.set_tokens(tokens)
                last_sent = {}
            except asyncio.TimeoutError:
                pass
            stream = _get_stream()
            if stream is None:
                if last_status != "offline":
                    await ws.send_json({"status": "offline", "ticks": {}})
                    last_status = "offline"
                continue
            status = "live" if stream.connected else "connecting"
            snap = stream.snapshot(tokens)
            changed = {str(k): v for k, v in snap.items() if last_sent.get(k) != v}
            if changed or status != last_status:
                await ws.send_json({"status": status, "ticks": changed})
                last_status = status
                last_sent.update(snap)
    except WebSocketDisconnect:
        return
    except Exception as e:
        logger.warning(f"Tick socket closed: {e}")


@app.get("/api/account")
async def account_summary():
    """Account value from Kite, plus realised P&L for week, month and year from the Kestrel journal."""
    import sqlite3
    from datetime import date as _date, timedelta as _td
    from core import risk_manager as _rm
    kite = _require_kite()

    def build():
        margins = kite.margins("equity") or {}
        avail = margins.get("available") or {}
        holdings = kite.holdings() or []
        hold_value = sum((h.get("last_price") or 0) * (h.get("quantity") or 0) for h in holdings)
        from core import kite_funds
        shared = kite_funds.fetch(kite)
        today_pnl = shared["intraday_mtm"]
        unrealised = shared["unrealised"]
        realised_today = shared["realised"]

        today = _date.today()
        periods = {
            "week": (today - _td(days=today.weekday())).isoformat(),
            "month": today.replace(day=1).isoformat(),
            "ytd": today.replace(month=1, day=1).isoformat(),
        }
        db = getattr(_rm, "DB_PATH", "data/journal.db")
        conn = sqlite3.connect(str(db))
        pnl = {}
        for k, start in periods.items():
            row = conn.execute("SELECT COALESCE(SUM(pnl_net),0), COUNT(*) FROM trades WHERE trade_date >= ?", (start,)).fetchone()
            pnl[k] = {"pnl": round(row[0] or 0, 2), "trades": row[1] or 0, "since": start}
        first = conn.execute("SELECT MIN(trade_date) FROM trades").fetchone()[0]
        conn.close()
        return {
            "as_of": datetime.now().strftime("%H:%M:%S"),
            "account_value": round(margins.get("net") or 0, 2),
            "cash_available": round(avail.get("live_balance") or avail.get("cash") or 0, 2),
            "holdings_value": round(hold_value, 2),
            "unrealised_pnl": round(unrealised, 2),
            "realised_pnl_today": round(realised_today, 2),
            "today_pnl": round(today_pnl, 2),
            "pnl": pnl,
            "journal_first_trade": first,
        }
    return await asyncio.to_thread(build)


class PayoffRequest(BaseModel):
    legs: list[dict]
    lot_size: int = 25
    spot_mid: float


class MarginRequest(BaseModel):
    legs: list[dict]


@app.get("/api/pro/expiry-read")
async def pro_expiry_read(underlying: str = "NIFTY"):
    from scanner import pro_tools as pt
    kite = _require_kite()
    return await asyncio.to_thread(pt.expiry_read, kite, underlying.upper())


@app.post("/api/pro/payoff")
async def pro_payoff(req: PayoffRequest):
    from scanner import pro_tools as pt
    return pt.payoff(req.legs, req.lot_size, req.spot_mid)


@app.post("/api/pro/margin")
async def pro_margin(req: MarginRequest):
    from scanner import pro_tools as pt
    kite = _require_kite()
    return await asyncio.to_thread(pt.basket_margin, kite, req.legs, 0)


@app.get("/api/pro/greeks")
async def pro_greeks():
    from scanner import pro_tools as pt
    kite = _require_kite()
    return await asyncio.to_thread(pt.portfolio_greeks, kite)


@app.get("/api/levels/scan")
async def levels_scan():
    """Latest level scan (data/level_scan_*.csv). Read-only."""
    from levels import views
    return await asyncio.to_thread(views.latest_scan)


@app.get("/api/prob/latest")
async def prob_latest():
    """Strike probabilities from the last model run (data/prob_model/latest.json). Read-only."""
    from levels import prob_live
    return await asyncio.to_thread(prob_live.latest)


PROB_QUOTE = {"NIFTY": "NSE:NIFTY 50", "SENSEX": "BSE:SENSEX"}


@app.get("/api/prob/live")
async def prob_live_now(symbol: str = "NIFTY", entry: str = "open"):
    """Recompute strike probabilities with the live index price (the open for expiry morning). Read-only."""
    from levels import prob_live
    symbol, entry = symbol.upper(), entry.lower()
    if symbol not in PROB_QUOTE or entry not in ("open", "close"):
        raise HTTPException(400, "symbol must be NIFTY or SENSEX; entry must be open or close")
    if not kite_auth or not kite_auth.is_authenticated:
        raise HTTPException(401, "Log in to Kite to use live prices")
    q = await asyncio.to_thread(kite_auth.get_kite().quote, [PROB_QUOTE[symbol]])
    data = q.get(PROB_QUOTE[symbol]) or {}
    price = (data.get("ohlc") or {}).get("open") if entry == "open" else data.get("last_price")
    if not price:
        raise HTTPException(503, "No live price from Kite yet")
    return await asyncio.to_thread(prob_live.live, symbol, entry, float(price))


@app.get("/api/levels/insights")
async def levels_insights():
    """Plain-language findings from the latest level and OI backtests. Read-only."""
    from levels import views
    return await asyncio.to_thread(views.insights)


@app.get("/api/levels/backtest")
async def levels_backtest(run: str = ""):
    """Latest (or a named) level backtest run from data/backtest/. Read-only."""
    from levels import views
    try:
        return await asyncio.to_thread(views.backtest, run)
    except ValueError as e:
        raise HTTPException(404, str(e))


@app.get("/api/telegram/log")
async def telegram_log(limit: int = 100):
    from scanner import telegram_ops as tg
    return {"configured": tg.configured(), "running": tg._bot is not None, "entries": tg.read_log(min(limit, 500))}


@app.get("/api/pro/journal")
async def pro_journal():
    from scanner import pro_tools as pt
    return await asyncio.to_thread(pt.journal_stats)


@app.get("/api/market/etf-proxies")
async def market_etf_proxies():
    from scanner import market_feed as mf
    return await asyncio.to_thread(mf.fetch_etf_proxies)


@app.get("/api/market/commodities")
async def market_commodities():
    from scanner import market_feed as mf
    return await asyncio.to_thread(mf.fetch_commodities)


@app.get("/api/market/global-futures")
async def market_global_futures():
    from scanner import market_feed as mf
    return await asyncio.to_thread(mf.fetch_global_futures)


class AskRequest(BaseModel):
    question: str
    session_id: str = "default"


_ask_history: dict[str, list[dict]] = {}


@app.post("/api/ask")
async def ask_kestrel(req: AskRequest):
    """General-purpose market question. Attaches a live snapshot; answers via the Anthropic key in .env."""
    from scanner import ask as ak
    if not _ai_api_key:
        raise HTTPException(400, "Add ANTHROPIC_API_KEY to .env to use Ask Kestrel")
    question = (req.question or "").strip()
    if not question:
        raise HTTPException(400, "Type a question first")
    kite = kite_auth.get_kite() if kite_auth and kite_auth.is_authenticated else None
    snapshot = await asyncio.to_thread(ak.build_snapshot, kite)
    history = _ask_history.get(req.session_id, [])
    try:
        text = await asyncio.to_thread(ak.answer, _ai_api_key, question, history, snapshot)
    except Exception as e:
        logger.error(f"Ask Kestrel failed: {e}")
        raise HTTPException(502, f"Claude call failed: {e}")
    _ask_history[req.session_id] = (history + [
        {"role": "user", "content": question},
        {"role": "assistant", "content": text}])[-12:]
    return {"answer": text, "as_of_ist": snapshot.get("as_of_ist"), "kite_connected": snapshot.get("kite_connected")}


@app.post("/api/ask/reset")
async def ask_reset(session_id: str = "default"):
    _ask_history.pop(session_id, None)
    return {"ok": True}


@app.get("/api/holidays")
async def holidays_calendar():
    from scanner import holidays as hol
    from scanner.options_chain import today_ist
    data = hol.load()
    return {**data, "upcoming": hol.upcoming(today_ist(), 400)}


@app.get("/api/market/news")
async def market_news():
    from scanner import market_feed as mf
    return await asyncio.to_thread(mf.fetch_news)


@app.get("/api/market/upcoming")
async def market_upcoming():
    from scanner import market_feed as mf
    return await asyncio.to_thread(mf.fetch_upcoming)


@app.get("/api/catalysts/flag")
async def catalyst_flag():
    """HIGH EVENT RISK when a Tier-1 macro event (RBI MPC, FOMC, CPI, Budget) starts within 24 hours."""
    from scanner import market_feed as mf
    from scanner import catalysts as cat
    from scanner.options_chain import now_ist
    events = await asyncio.to_thread(mf.fetch_upcoming)
    return cat.flag(events, now_ist())


@app.post("/api/ai/reset")
async def ai_reset_conversation(session_id: str = "default"):
    """Reset conversation history for a session."""
    _ai_conversations.pop(session_id, None)
    return {"status": "cleared"}


@app.get("/api/ai/status")
async def ai_status():
    """Check if AI assistant is available."""
    return {
        "available": bool(_ai_api_key),
        "kite_connected": bool(oi_scanner),
        "ready": bool(_ai_api_key and oi_scanner),
    }


# ── Daily chart reports (read-only) ─────────────────────────────

REPORTS_DIR = Path(__file__).parent / "reports" / "daily"
_REPORT_NAME = re.compile(r"^(?:[A-Za-z0-9_\-]+\.(?:md|html)|charts/[0-9\-]+/[A-Za-z0-9_\-]+\.png)$")
_REPORT_TYPES = {".png": "image/png", ".md": "text/markdown; charset=utf-8", ".html": "text/html; charset=utf-8"}
# HTML reports run inline scripts on this origin: allow only what the page needs and block
# all network calls (connect-src 'none'), so a report can never reach the trading API.
_REPORT_HTML_CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src https://fonts.gstatic.com; img-src 'self' data:; connect-src 'none'; form-action 'none'; "
    "base-uri 'none'; frame-ancestors 'self'"
)


def _report_path(name: str) -> Path:
    """Resolve a report file under reports/daily, refusing anything else."""
    if not _REPORT_NAME.match(name):
        raise HTTPException(status_code=404, detail="Not found")
    path = (REPORTS_DIR / name).resolve()
    if REPORTS_DIR.resolve() not in path.parents or not path.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return path


@app.get("/reports/file/{name:path}")
async def report_file(name: str):
    path = _report_path(name)
    headers = {"Content-Security-Policy": _REPORT_HTML_CSP, "X-Content-Type-Options": "nosniff"} \
        if path.suffix == ".html" else None
    return FileResponse(path, media_type=_REPORT_TYPES[path.suffix], headers=headers)


@app.get("/reports", response_class=HTMLResponse)
async def reports_index():
    """List the daily reports, newest first, with links to the markdown and charts."""
    items = []
    reports = [p for p in REPORTS_DIR.glob("*.md") if not p.stem.endswith("_data")] if REPORTS_DIR.exists() else []
    for md in sorted(reports, reverse=True):
        day = md.stem
        html_report = REPORTS_DIR / f"{day}.html"
        html_link = (f'<a href="/reports/file/{html_escape(html_report.name)}" target="_blank" rel="noopener">'
                     f'<b>View report (HTML)</b></a> · ') if html_report.exists() else ""
        charts = sorted((REPORTS_DIR / "charts" / day).glob("*.png")) if (REPORTS_DIR / "charts" / day).exists() else []
        chart_links = " ".join(
            f'<a href="/reports/file/charts/{html_escape(day)}/{html_escape(c.name)}">{html_escape(c.stem)}</a>'
            for c in charts)
        data = REPORTS_DIR / f"{day}_data.md"
        data_link = f'<a href="/reports/file/{html_escape(data.name)}">data pack</a> · ' if data.exists() else ""
        items.append(f'<section><h2>{html_escape(day)}</h2>'
                     f'<p>{html_link}<a href="/reports/file/{html_escape(md.name)}" download>Download report (.md)</a> · '
                     f'{data_link}charts: {chart_links or "none yet"}</p></section>')
    body = "\n".join(items) or "<p>No reports yet. Run /chart-trader-daily in Claude Code.</p>"
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'><title>Kestrel daily reports</title>"
        "<style>body{font-family:Inter,system-ui,sans-serif;max-width:900px;margin:2rem auto;padding:0 1rem;"
        "color:#222}a{color:#1565c0}section{border-bottom:1px solid #ddd;padding-bottom:1rem;margin-bottom:1rem}"
        "</style></head><body><h1>Daily chart reports</h1>"
        "<p><a href='/reviews/weekly'>Weekly review: which setups make money</a></p>" + body + "</body></html>"
    )


# ── Dashboard (serve static files) ──────────────────────────────

dashboard_dir = Path(__file__).parent / "dashboard" / "dist"
if dashboard_dir.exists():
    app.mount("/", StaticFiles(directory=str(dashboard_dir), html=True))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=True)
