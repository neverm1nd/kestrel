"""
Telegram link for Kestrel. Sends updates and trade proposals with Approve /
Reject buttons. Orders go out only after you tap Approve, and only for your
chat ID. At 9:30 on trading days it sends the morning picks (scanner/morning_picks.py);
approved picks are then trailed by scanner/trail_stop.py.
Commands: /health /status /positions /picks /trail /forward /review /stop /help. Unlocking stays on the dashboard.
"""
from __future__ import annotations

import json
import logging
from collections import deque
import os
import threading
import time
import urllib.request
from datetime import datetime, timedelta

from pathlib import Path

from scanner.options_chain import now_ist, today_ist

LOG_FILE = Path(__file__).resolve().parent.parent / "data" / "telegram_log.jsonl"
_log_lock = threading.Lock()


def _log(direction: str, kind: str, text: str, result: str = "") -> None:
    """Record what went to and came from Telegram. The token is never written here."""
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        line = {"at": datetime.now().isoformat(timespec="seconds"), "dir": direction,
                "kind": kind, "text": text[:600], "result": result[:200]}
        with _log_lock, open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except Exception as e:
        logger.warning(f"Telegram log write failed: {e}")


LOG_KEEP_DAYS = 30


def prune_log(days: int = LOG_KEEP_DAYS) -> int:
    """Remove Telegram log lines older than `days`. Returns how many were removed."""
    if not LOG_FILE.exists():
        return 0
    cutoff = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    with _log_lock:
        lines = LOG_FILE.read_text(encoding="utf-8").splitlines()
        keep = []
        for ln in lines:
            try:
                at = json.loads(ln).get("at", "")
            except Exception:
                at = ""  # keep anything unreadable rather than lose it
            if not at or at >= cutoff:
                keep.append(ln)
        if len(keep) != len(lines):
            LOG_FILE.write_text("".join(ln + "\n" for ln in keep), encoding="utf-8")
    return len(lines) - len(keep)


def read_log(limit: int = 100) -> list[dict]:
    if not LOG_FILE.exists():
        return []
    lines = LOG_FILE.read_text(encoding="utf-8").splitlines()[-limit:]
    return [json.loads(l) for l in reversed(lines) if l.strip()]

logger = logging.getLogger(__name__)
API = "https://api.telegram.org/bot{token}/{method}"
PROPOSAL_TTL_SEC = 300          # an approval older than this is refused
ENGINE_EVERY_SEC = 300
UNDERLYINGS = ["NIFTY", "BANKNIFTY"]


class _Bot:
    def __init__(self, token: str, chat_id: str) -> None:
        self.token = token
        self.chat_id = str(chat_id)
        self.offset = 0

    def call(self, method: str, payload: dict | None = None, timeout: int = 35) -> dict:
        req = urllib.request.Request(API.format(token=self.token, method=method),
                                     data=json.dumps(payload or {}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())

    def send(self, text: str, buttons: list | None = None, silent: bool = False) -> bool:
        """silent: deliver without a notification sound (routine messages)."""
        if _pending:
            self._flush_pending()
        ok = self._post(text, buttons, silent)
        if not ok and not buttons:  # approval prompts are not queued: a late one would mislead
            _pending.append((datetime.now().strftime("%H:%M"), text))
        return ok

    def _flush_pending(self) -> None:
        """Send messages that failed while the internet was down, oldest first, marked as late."""
        while _pending:
            stamp, text = _pending[0]
            if not self._post(f"(Sent late, written at {stamp}) {text}"):
                return
            _pending.popleft()

    def _post(self, text: str, buttons: list | None = None, silent: bool = False) -> bool:
        payload = {"chat_id": self.chat_id, "text": text[:4000], "disable_web_page_preview": True}
        if silent:
            payload["disable_notification"] = True
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": buttons}
        try:
            self.call("sendMessage", payload, timeout=10)
            _log("out", "message", text, "sent")
            return True
        except Exception as e:
            _log("out", "message", text, f"failed: {e}")
            logger.warning(f"Telegram send failed: {e}")
            return False


_bot: _Bot | None = None
_pending: deque = deque(maxlen=50)  # (time, text) of messages Telegram could not send
_created: dict[str, float] = {}          # proposal_id -> time created
_ttl: dict[str, int] = {}                # proposal_id -> approval window, if not PROPOSAL_TTL_SEC
_engine_ran: set = set()                 # (underlying, date, slot) scans already run
ENGINE_SLOTS = [(9, 25), (10, 30), (12, 0), (13, 30), (14, 30)]   # IST, trading days
ENGINE_SLOT_MINUTES = 5                 # a slot's scan runs during its first 5 minutes
OPEN_PROPOSAL_STATUSES = {"pending", "approved", "placing", "placed", "partial"}
_sent_today: set[str] = set()            # one-off alerts per day
_ctx = {"kite": None, "order_mgr": None, "risk": None, "journal": None}


def configured() -> bool:
    return bool(os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_CHAT_ID"))


def configure(kite_getter, order_mgr_getter, risk, journal=None) -> None:
    _ctx.update(kite=kite_getter, order_mgr=order_mgr_getter, risk=risk, journal=journal)


def _kite():
    return _ctx["kite"]() if _ctx["kite"] else None


def _money(n) -> str:
    return ("+" if (n or 0) > 0 else "") + f"₹{(n or 0):,.0f}"


def _status_text() -> str:
    risk = _ctx["risk"]
    if risk is None:
        return "Kestrel is starting."
    daily = risk._get_daily_pnl()
    limit = risk._risk["max_daily_loss_inr"]
    lock = risk._lock_active()
    return (f"Today: {_money(daily)} · daily loss limit ₹{limit:,.0f}\n"
            f"Used: {abs(min(daily, 0)) / limit * 100:.0f}% of limit\n"
            f"Entries: {'LOCKED for today (exits allowed)' if lock else 'open'}")


def _positions_text() -> str:
    kite = _kite()
    if kite is None:
        return "Not connected to Kite."
    pos = (kite.positions() or {}).get("net", []) or []
    open_pos = [p for p in pos if p.get("quantity")]
    if not open_pos:
        return "No open positions."
    from scanner.position_risk import day_pnl
    lines = [f"{p['tradingsymbol']} qty {p['quantity']} · today {_money(day_pnl(p))} · since entry {_money(p.get('pnl'))}"
             for p in open_pos]
    return "\n".join(lines)


def _proposal_text(p: dict, reason: str, ttl_min: int = PROPOSAL_TTL_SEC // 60, dte: int | None = None) -> str:
    from scanner import order_rules as rules
    legs = "\n".join(f"  {l['transaction_type']} {l['quantity']} {l['tradingsymbol']} @ {l['price']}"
                     for l in p.get("legs", []))
    max_loss = p.get("max_risk_inr", p.get("max_risk", 0)) or 0
    warn = f"\n⚠ {p['error']}" if p.get("error") else ""
    econ = ""
    if p.get("est_fees"):
        econ = (f"Est. fees ₹{p['est_fees']:,.0f} · Net max profit ₹{p.get('net_max_profit', 0):,.0f}\n")
    tier = ""
    if p.get("conviction_tier"):
        tier = f"Conviction {p['conviction_tier']} · risk {p.get('risk_pct', 0):.2f}% of capital\n"
    return (f"NEW PROPOSAL {p['proposal_id']} · {p['underlying']} {p.get('expiry', '')}\n"
            f"{legs}\nMax loss ₹{max_loss:,.0f}\n{econ}{tier}{reason}{warn}\n"
            f"Tap Approve within {ttl_min} minutes or it expires. "
            f"Spot must stay within {rules.spot_limit_pct(dte):.2f}% of its level now.")


TEST_TEXT = ("TEST PROPOSAL · no real order\n"
             "SELL 1 lot NIFTY 23000 CE @ 100 (example)\n"
             "BUY 1 lot NIFTY 23200 CE @ 40 (example)\n"
             "Max loss ₹3,500 (example)\n"
             "Tap any Approve option to test the flow. Nothing will be placed.")
TEST_BUTTONS = [
    [{"text": "Approve: long LIMIT, then short MARKET", "callback_data": "test:mixed"}],
    [{"text": "Approve: both LIMIT", "callback_data": "test:limit"}],
    [{"text": "Approve: both MARKET", "callback_data": "test:market"}],
    [{"text": "Reject", "callback_data": "test:reject"}],
]


PUBLIC_URL = os.getenv("KESTREL_PUBLIC_URL", "https://ip-172-26-11-98.tail066935.ts.net").rstrip("/")
LOGIN_LINK_FROM_MIN = 8 * 60 + 45       # the one-tap login link goes out from 8:45 on trading days


def login_link() -> str:
    return f"{PUBLIC_URL}/auth/start"


def login_buttons() -> list:
    return [[{"text": "Log in to Kite", "url": login_link()}]]


def _session_alive(kite) -> bool:
    """A Kite object can exist with a token from yesterday or one Zerodha has revoked. A cheap profile call
    tells whether Kite actually answers."""
    try:
        kite.profile()
        return True
    except Exception as e:
        logger.info(f"Kite session check failed: {e}")
        return False


def _login_nudge(bot, now: datetime) -> None:
    """8:45-9:30 on trading days, if Kite is not logged in or its session no longer answers: one message with
    a one-tap login button, and a second one at 9:20 if still not logged in (the 9:30 picks need it)."""
    from scanner import trade_quality as tq
    m = now.hour * 60 + now.minute
    if not (LOGIN_LINK_FROM_MIN <= m < 9 * 60 + 30) or not tq.is_trading_day(now.date()):
        return
    kite = _kite()
    if kite is not None and _session_alive(kite):
        return
    day = now.date().isoformat()
    if f"{day}-loginlink" not in _sent_today:
        _sent_today.add(f"{day}-loginlink")
        bot.send("Good morning. Kite needs today's login. Tap below: Zerodha's login opens, and Kestrel "
                 "picks it up by itself when you finish.", login_buttons())
    elif m >= 9 * 60 + 20 and f"{day}-login" not in _sent_today and _automation("morning_picks", True):
        _sent_today.add(f"{day}-login")
        bot.send("Still not logged in to Kite. The 9:30 picks need it.", login_buttons())


def _in_background(fn, ack: str) -> str:
    """Exits can take a minute (each buy-back is confirmed before longs are sold): run them off the
    Telegram poll thread and send the result when done."""
    def run():
        try:
            msg = fn()
        except Exception as e:
            msg = f"Exit failed with an error: {e}. Check Kite now."
        if _bot:
            _bot.send(msg)
    threading.Thread(target=run, daemon=True).start()
    return ack


def _on_callback(action: str, arg: str) -> str:
    if action == "fbreject":                          # step 1 of 2: _poll asks "Really reject?" with buttons
        return f"Confirm the rejection of {arg}."
    if action == "fbrejectyes":                       # step 2: the owner confirmed
        from core import feedback_queue as fq
        fq.record_decision(arg, "rejected")
        return f"Rejected {arg}. Nothing was deployed."
    if action == "fbrejectno":
        return f"Kept {arg}. Approve or Reject when you're ready."
    if action == "fbapprove":                         # feedback change: Approve from the agent's message
        from core import feedback_queue as fq
        now = now_ist().replace(tzinfo=None)
        if not fq.deploy_allowed(now):
            return "Approved, but on weekdays changes go live only after midnight IST. Tap Approve again then; nothing was deployed."
        fq.record_decision(arg, "approved")
        try:
            fq.queue_approval(arg)   # the approve service (ubuntu) picks this up and runs the deploy
        except (ValueError, OSError) as e:
            return f"Approval not queued: {e}. Nothing was deployed."
        return f"Approved {arg}. Merging, testing and restarting within a minute. I'll message you when it's live."
    if action == "fbq":                               # tap an option on a feedback question
        from core import feedback_choice
        return feedback_choice.handle_tap(arg)
    if action == "test":
        return "Test only. Nothing was placed. Real proposals arrive with the same buttons."
    order_mgr = _ctx["order_mgr"]() if callable(_ctx["order_mgr"]) else _ctx["order_mgr"]
    if action == "exitpos":
        from scanner import expiry_monitor
        return _in_background(lambda: expiry_monitor.execute_exit(_kite(), order_mgr, arg),
                              f"Closing {arg} now: shorts first, each confirmed. The result follows.")
    if action == "pyr":
        from scanner import pyramid
        if arg.endswith(":skip"):
            return pyramid.on_button(_kite(), order_mgr, _ctx.get("risk"), arg)
        return _in_background(lambda: pyramid.on_button(_kite(), order_mgr, _ctx.get("risk"), arg),
                              "Pyramid step: checking, moving stops, then adding. The result follows.")
    if action == "flatten":
        from scanner import portfolio_watch
        return _in_background(lambda: portfolio_watch.flatten_now(_kite(), order_mgr),
                              "Flattening now: shorts first, each confirmed. The result follows.")
    if action == "real":
        from scanner import morning_picks
        return _in_background(lambda: morning_picks.place_real(_kite(), order_mgr, arg)["message"],
                              f"Placing {arg} for real at live prices (MIS). The result follows.")
    if action == "eodnow":
        from scanner import eod_squareoff
        return _in_background(lambda: eod_squareoff.close_now(_kite(), order_mgr, arg, today_ist()),
                              f"Closing {arg} options now: shorts first, each confirmed. The result follows.")
    if action == "cancelflat":
        from scanner import portfolio_watch
        return portfolio_watch.cancel_auto_flatten()
    if action == "keep":
        from scanner import expiry_monitor
        return expiry_monitor.keep_open(arg)
    if action == "reject":
        if order_mgr:
            order_mgr.reject_proposal(arg, "Rejected via Telegram")
        return f"Rejected {arg}. No orders placed."
    if action == "approve":
        from scanner import approval
        pid, _, style = arg.partition(":")
        return approval.approve(order_mgr, _kite(), pid, style or "limit", "calm")["message"]
    return "Unknown action."


def _kestrel_symbols() -> set:
    """Contracts in Kestrel's own open trades (the pyramid plans are for your manual positions only)."""
    out = set()
    try:
        for t in (_ctx.get("journal").get_open_trades() if _ctx.get("journal") else []):
            legs = t.get("legs") or []
            if isinstance(legs, str):
                legs = json.loads(legs)
            out |= {l.get("tradingsymbol") for l in legs if l.get("tradingsymbol")}
    except Exception as e:
        logger.warning(f"Kestrel's open trades not read: {e}")
    return out


def _idea_bg(bot: _Bot, msg: dict) -> None:
    """Shared posts and views: Claude takes 10-30 seconds, so off the poll thread."""
    from scanner import ideas
    try:
        bot.call("sendChatAction", {"chat_id": bot.chat_id, "action": "typing"}, timeout=10)
    except Exception:
        pass
    try:
        reply = ideas.on_message(bot, msg, _kite())
    except Exception as e:
        logger.warning(f"Idea reader: {e}")
        reply = f"Couldn't check that post: {e}"
    if reply:
        bot.send(reply)


def _on_command(text: str) -> str | None:
    if text.split()[:1] == ["/mode"]:           # automation switch: manual or automated
        from core import automation_mode
        parts = text.split()
        if len(parts) == 1:
            return automation_mode.status_text()
        try:
            automation_mode.set_mode(parts[1])
        except ValueError:
            return "Use /mode auto or /mode manual."
        return automation_mode.status_text()
    if text.startswith("/ideas ask"):
        from scanner import ideas
        q = text[len("/ideas ask"):].strip()
        if not q:
            return "Ask something, e.g. /ideas ask what have I said about banknifty this month?"
        return _in_background(lambda: ideas.ask(q), "Looking through your ideas. The answer follows.")
    if text.split()[0] == "/ideas":
        from scanner import ideas
        return ideas.command(text, today_ist())
    if text.split()[0] in ("/hold", "/unhold", "/holds"):
        from core import positional
        return positional.command(_kite(), text, today_ist())
    if text.startswith("/size"):
        from scanner import size_command
        return size_command.run(_kite(), text)
    if text.split()[0] == "/setup":
        from scanner import chart_indicators as ci
        names = [s.strip().upper() for s in text.split()[1:]][:5] or list(ci.INDEXES)
        kite = _kite()
        if kite is None:
            return "Kite is not connected. Log in on the dashboard first."

        def run():
            try:
                msg = "\n\n".join(ci.format_text(r) for r in ci.classify_many(kite, names, now_ist()))
            except Exception as e:
                msg = f"Chart setup check failed: {e}"
            if _bot:
                _bot.send(msg)
        threading.Thread(target=run, daemon=True).start()
        return "Checking the 5- and 15-minute charts. The setups follow."
    if text in ("/start", "/help"):
        return ("Commands: /health (is Kestrel connected to Kite), /status (today's P&L and limit), /positions, "
                "/picks (price ideas now and send picks), /trail (trailing stops), /forward (forward test of the picks), /review (this week's review), "
                "/size (lots and pyramid plan from your account and stop, e.g. /size NIFTY 26000 CE buy 120 stop 90), "
                "/hold SYMBOL (keep an NRML option through the square-off until expiry), /unhold, /holds, "
                "Ideas: share an X post or chart screenshot here with your view; /idea SYMBOL VIEW to check your own view; "
                "/ideas (recent), /ideas N, /ideas stats, /ideas cost, /ideas ask QUESTION. "
                "/setup [SYMBOL ...] (5/15-minute chart setup and stop; default NIFTY BANKNIFTY SENSEX), "
                "/stop (lock new entries for today), /test (sample proposal, no order), /help. Unlock on the dashboard.")
    if text == "/health":
        from scanner import connection_watch as cw
        try:
            extra = "\n" + _status_text()
        except Exception:
            extra = ""
        return cw.health_text() + extra
    if text == "/status":
        return _status_text()
    if text == "/positions":
        return _positions_text()
    if text == "/trail":
        from scanner import trail_stop
        return trail_stop.status_text()
    if text == "/forward":
        from scanner import forward_log
        return forward_log.report_text()
    if text == "/review":
        from scanner import weekly_review
        return weekly_review.build(today_ist(), _ctx.get("risk"))
    if text == "/picks":
        threading.Thread(target=_run_picks, kwargs={"force": True}, daemon=True).start()
        return "Pricing ideas now. Picks follow in a minute or two."
    if text == "/stop":
        risk = _ctx["risk"]
        if risk is None:
            return "Not ready."
        risk.manual_stop()
        return "Entries locked for today. Exits are still allowed."
    return None


def _poll(bot: _Bot) -> None:
    while True:
        try:
            res = bot.call("getUpdates", {"offset": bot.offset, "timeout": 25}, timeout=35)
            for up in res.get("result", []):
                bot.offset = up["update_id"] + 1
                if "callback_query" in up:
                    cq = up["callback_query"]
                    if str(cq["message"]["chat"]["id"]) != bot.chat_id:
                        continue  # only your chat can act
                    action, _, arg = (cq.get("data") or "").partition(":")
                    _log("in", "button", cq.get("data") or "")
                    reply = _on_callback(action, arg)
                    _log("out", "button_result", reply)
                    bot.call("answerCallbackQuery", {"callback_query_id": cq["id"], "text": reply[:180]}, timeout=10)
                    if action == "fbreject":          # ask before rejecting, so one stray tap cannot reject a change
                        bot.send(f"Really reject {arg}? Nothing will be deployed.",
                                 [[["Yes, reject", f"fbrejectyes:{arg}"], ["No, keep it", f"fbrejectno:{arg}"]]])
                    else:
                        bot.send(reply)
                elif "message" in up:
                    msg = up["message"]
                    if str(msg["chat"]["id"]) != bot.chat_id:
                        continue
                    text = (msg.get("text") or "").strip().lower()
                    _log("in", "message", msg.get("text") or msg.get("caption") or ("(photo)" if msg.get("photo") else ""))
                    from scanner import ideas
                    if ideas.wants(msg):
                        threading.Thread(target=_idea_bg, args=(bot, msg), daemon=True).start()
                        continue
                    from core import feedback
                    if msg.get("photo") and not feedback.is_feedback(msg):
                        bot.send("Photos are not saved. Send text starting with #feedback, or a voice note.", silent=True)
                        continue
                    if not text and not msg.get("voice"):   # stickers, files and other media without text: nothing to do
                        continue
                    if msg.get("text") and not msg["text"].startswith("/") and not feedback.is_feedback(msg):
                        from core import feedback_choice
                        typed = feedback_choice.take_typed(msg["text"])   # answer to "Type my own", if waiting
                        if typed:
                            bot.send(typed, silent=True)
                            continue
                    if feedback.is_feedback(msg):   # #feedback text or a voice note, saved for the feedback agent
                        threading.Thread(target=feedback.handle,
                                         args=(msg, bot.token, lambda t, silent: bot.send(t, silent=silent),
                                               _positions_text), daemon=True).start()
                        continue
                    if text == "/test":
                        bot.send(TEST_TEXT, TEST_BUTTONS)
                        continue
                    if text == "/login":          # on-demand Kite login button (same chat only, checked above)
                        bot.send("Kite login: tap below. Zerodha's login opens, and Kestrel picks it up when you finish.",
                                 login_buttons())
                        continue
                    reply = _on_command(text)
                    if reply:
                        bot.send(reply)
        except Exception as e:
            logger.warning(f"Telegram poll error: {e}")
            time.sleep(5)


def _automation(key: str, default):
    try:
        from scanner.trade_quality import load_plan
        return (load_plan().get("automation") or {}).get(key, default)
    except Exception:
        return default


def engine_slot_due(now: datetime) -> str | None:
    """The scan slot (09:25, 10:30, 13:00, 14:30) whose first 5 minutes we are in, on a trading day."""
    from scanner import trade_quality as tq
    if not tq.is_trading_day(now.date()):
        return None
    m = now.hour * 60 + now.minute
    for h, mi in ENGINE_SLOTS:
        start = h * 60 + mi
        if start <= m < start + ENGINE_SLOT_MINUTES:
            return f"{h:02d}:{mi:02d}"
    return None


def open_exposure(order_mgr, name: str, new_wing: str | None = None) -> str | None:
    """Why a new proposal for this underlying would duplicate open risk, or None.
    Counts open or in-flight proposals and open journal trades for the underlying."""
    today = now_ist().date().isoformat()
    # Only today's proposals count: an old unapproved one has expired, and placed positions from earlier
    # days are in the journal as open trades.
    for p in (order_mgr.get_proposals() if order_mgr is not None else []):
        if (p.get("underlying") == name and p.get("status") in OPEN_PROPOSAL_STATUSES
                and str(p.get("timestamp", ""))[:10] == today):
            if new_wing and _is_credit_spread(p, new_wing):
                continue    # the opposite credit wing turns this spread into an Iron Condor
            return f"proposal {p.get('proposal_id')} is {p.get('status')}"
    journal = _ctx.get("journal")
    if journal is not None:
        for t in journal.get_open_trades():
            if t.get("underlying") == name:
                return f"open trade {t.get('id')} is still on"
    return None


def _is_credit_spread(p: dict, new_wing: str) -> bool:
    """True if the existing proposal is a credit spread whose short leg is the opposite option type
    to the new wing (CE vs PE), so adding it makes an Iron Condor."""
    if p.get("strategy") != "credit_spread":
        return False
    kinds = {str(l.get("tradingsymbol", ""))[-2:] for l in p.get("legs", [])}
    existing = "PE" if "PE" in kinds else ("CE" if "CE" in kinds else None)
    return existing is not None and existing != new_wing

def _engine_check(bot: _Bot) -> None:
    if not _automation("engine_proposals", True):
        return          # one source of proposals: the 9:30 picks (trading_plan.yaml automation)
    slot = engine_slot_due(now_ist())
    if slot is None:
        return          # scans run only at 09:25, 10:30, 13:00 and 14:30 IST
    from scanner import trade_engine as te
    from scanner.pro_tools import _nearest_expiry
    kite, order_mgr, risk = _kite(), (_ctx["order_mgr"]() if callable(_ctx["order_mgr"]) else _ctx["order_mgr"]), _ctx["risk"]
    if kite is None or order_mgr is None or risk is None:
        return
    for name in UNDERLYINGS:
        key = (name, now_ist().date(), slot)
        if key in _engine_ran:
            continue
        _engine_ran.add(key)
        block = open_exposure(order_mgr, name)   # new_wing is set once the proposal's type is known
        if block:
            bot.send(f"{name} {slot} scan skipped: {block}. No new proposal.", silent=True)
            continue
        expiry = _nearest_expiry(kite, name)
        if not expiry:
            continue
        days = (expiry - today_ist()).days
        now_min = now_ist().hour * 60 + now_ist().minute
        if days == 0:
            if now_min >= te.EXPIRY_CUTOFF_MINUTES:
                continue  # no expiry-day entries after 14:30 IST
            res = te.suggest(kite, order_mgr, risk, name, expiry, create=True, expiry_mode=True)
        else:
            res = te.suggest(kite, order_mgr, risk, name, expiry, create=True)
        prop = res.get("proposal")
        if not prop:
            continue
        pid = prop["proposal_id"]
        if prop.get("status") != "pending":
            bot.send(f"Proposal {pid} for {prop.get('underlying')} was blocked and cannot be approved: "
                     f"{(prop.get('error') or prop.get('status'))}")
            continue
        _created[pid] = time.time()
        from scanner import order_rules as rules
        if prop.get("strategy") in rules.SHORT_PREMIUM:
            last, prev = te._india_vix_quote(kite)
            chg = rules.vix_change_pct(last, prev)
            if rules.short_premium_blocked(prop.get("strategy"), chg):
                order_mgr.reject_proposal(pid, "Short premium blocked: India VIX up 8% or more, or unknown")
                bot.send(f"{name}: {prop.get('strategy')} proposal blocked (VIX "
                         f"{'unknown' if chg is None else f'{chg:+.1f}%'} on the day).", silent=True)
                continue
        ttl_min = rules.ttl_minutes(days)
        _ttl[pid] = ttl_min * 60
        if res.get("expiry_mode"):
            buttons = [
                [{"text": "Approve: long LIMIT, then short MARKET", "callback_data": f"approve:{pid}:mixed"}],
                [{"text": "Approve: both LIMIT", "callback_data": f"approve:{pid}:limit"}],
                [{"text": "Approve: both MARKET", "callback_data": f"approve:{pid}:market"}],
                [{"text": "Reject", "callback_data": f"reject:{pid}"}],
            ]
        else:
            buttons = [[{"text": "Approve (limit)", "callback_data": f"approve:{pid}:limit"},
                         {"text": "Reject", "callback_data": f"reject:{pid}"}]]
        bot.send(_proposal_text(prop, res.get("reason", ""), ttl_min, days), buttons)


def _run_picks(force: bool = False) -> None:
    """Morning picks: due at 9:30-9:45 on trading days, or on /picks. Sends its own messages."""
    from scanner import morning_picks as mp
    om = _ctx["order_mgr"]() if callable(_ctx["order_mgr"]) else _ctx["order_mgr"]
    kite = _kite()
    if _bot is None:
        return
    if kite is None or om is None:
        if force:
            _bot.send("Not connected to Kite, so no picks. Log in from the dashboard first.")
        return
    try:
        res = mp.run(kite, om, _bot.send, force=force)
    except Exception as e:
        logger.warning(f"Morning picks failed: {e}")
        if not mp._last_run.get("sent"):
            mp._last_run.clear()          # nothing went out: allow a retry on the next check
        if force:
            _bot.send(f"Picks failed: {e}")
        return
    for pid in res.get("sent", []):
        _created[pid] = time.time()
        _ttl[pid] = mp.PICK_TTL_SEC


def _market_hours(now: datetime) -> bool:
    if now.weekday() >= 5:
        return False
    m = now.hour * 60 + now.minute
    return 9 * 60 + 20 <= m <= 14 * 60 + 30


def _watch(bot: _Bot) -> None:
    while True:
        time.sleep(60)
        try:
            from scanner import expiry_monitor
            om = _ctx["order_mgr"]() if callable(_ctx["order_mgr"]) else _ctx["order_mgr"]
            expiry_monitor.tick(_kite(), om, bot.send)
        except Exception as e:
            logger.warning(f"Expiry monitor: {e}")
        try:
            # The trailing stop runs on the live feed (scanner/exit_monitor.py). This minute REST pass is the
            # fallback, used only while the feed is not delivering fresh ticks, so the two never both act.
            from scanner import exit_monitor, trail_stop
            if not exit_monitor.feed_healthy():
                om = _ctx["order_mgr"]() if callable(_ctx["order_mgr"]) else _ctx["order_mgr"]
                trail_stop.tick(_kite(), om, bot.send)
        except Exception as e:
            logger.warning(f"Trailing stop: {e}")
        try:
            from scanner import morning_picks
            now = now_ist()
            day = today_ist().isoformat()
            _login_nudge(bot, now)
            if morning_picks.due(now) and _automation("morning_picks", True):
                if _kite() is None and now.minute >= 44 and f"{day}-nopicks" not in _sent_today:
                    _sent_today.add(f"{day}-nopicks")
                    bot.send("No picks today: Kite was not logged in by 9:45.")
                _run_picks()
        except Exception as e:
            logger.warning(f"Morning picks check: {e}")
        try:
            from core import outbox
            outbox.flush(lambda t, rows: bot.send(t, rows))   # messages the feedback agent and deploy script queued
        except Exception as e:
            logger.warning(f"Outbox: {e}")
        try:
            import time as _time
            from core import risk_health
            n = now_ist()
            in_hours = n.weekday() < 5 and 9 * 60 + 15 <= n.hour * 60 + n.minute <= 15 * 60 + 30
            risk_health.tick(_time.time(), in_hours, lambda t, silent: send_alert(t, silent=silent))
        except Exception as e:
            logger.warning(f"Risk health check: {e}")
        try:
            from core import journal_sync
            now = now_ist()
            jn = _ctx.get("journal")
            if jn is not None and _kite() is not None and now.weekday() < 5 and 9 * 60 + 15 <= now.hour * 60 + now.minute <= 16 * 60:
                for c in journal_sync.sync(_kite(), jn, now.replace(tzinfo=None)):
                    bot.send(f"Journal: trade {c['id']} closed, P&L "
                             + (f"₹{c['pnl']:,.0f}." if c["known"] else "unknown: enter it from Kite."),
                             silent=c["known"])
        except Exception as e:
            logger.warning(f"Journal sync: {e}")
        try:
            from scanner import eod_squareoff
            om = _ctx["order_mgr"]() if callable(_ctx["order_mgr"]) else _ctx["order_mgr"]
            eod_squareoff.tick(_kite(), om, bot.send)
        except Exception as e:
            logger.warning(f"Square-off: {e}")
        try:
            from scanner import forward_log
            now = now_ist()
            report = forward_log.tick(_kite(), now.replace(tzinfo=None), _sent_today)
            if report:
                bot.send(report)
            from scanner import weekly_review
            if weekly_review.due(now.replace(tzinfo=None), _sent_today):
                bot.send(weekly_review.build(now.date(), _ctx.get("risk")))
        except Exception as e:
            logger.warning(f"Forward log: {e}")
        try:
            from scanner import position_guard
            now = now_ist()
            if now.weekday() < 5 and 9 * 60 + 15 <= now.hour * 60 + now.minute <= 23 * 60 + 55:   # NSE and MCX hours
                position_guard.tick(_kite(), bot.send, now)
                from core import account_pnl
                from scanner import pyramid
                from scanner.trade_quality import load_plan
                pct = float((load_plan().get("risk") or {}).get("max_position_risk_pct") or 0)
                pyramid.tick(_kite(), bot.send, _kestrel_symbols(), account_pnl.account_value(), pct)
        except Exception as e:
            logger.warning(f"Position guard: {e}")
        try:
            from scanner import portfolio_watch
            rk = _ctx["risk"]
            limit = rk._risk["max_daily_loss_inr"] if rk is not None else 0
            om = _ctx["order_mgr"]() if callable(_ctx["order_mgr"]) else _ctx["order_mgr"]
            portfolio_watch.tick(_kite(), bot.send, limit, om)
        except Exception as e:
            logger.warning(f"Portfolio watch: {e}")
        try:
            now = now_ist()
            day = today_ist().isoformat()
            risk = _ctx["risk"]
            if risk is None or _kite() is None:
                continue
            # daily loss alerts, once per threshold per day
            daily = risk._get_daily_pnl()
            limit = risk._risk["max_daily_loss_inr"]
            used = abs(min(daily, 0)) / limit
            for pct in (50, 80):
                key = f"{day}-loss{pct}"
                if used * 100 >= pct and key not in _sent_today:
                    _sent_today.add(key)
                    bot.send(f"Loss alert: {used * 100:.0f}% of the daily limit used ({_money(daily)} of ₹{limit:,.0f}).")
            if risk._lock_active() and f"{day}-lock" not in _sent_today:
                _sent_today.add(f"{day}-lock")
                bot.send("Daily loss lock engaged. New entries blocked for today. Exits still allowed.")
            until = risk.streak_status() if hasattr(risk, "streak_status") else None
            if until and f"{day}-streak" not in _sent_today:
                _sent_today.add(f"{day}-streak")
                bot.send(f"Loss-streak pause: the last losing trades in a row hit the limit. New proposals are "
                         f"paused until {until:%d-%b %H:%M}. Exits still run.")
            # Profit lock, hard stop and gamma guard run on the live feed: scanner/exit_monitor.py.
            if _market_hours(now) or engine_slot_due(now):
                # The hourly P&L/limit lines now ride on the hourly health message (connection_watch).
                _engine_check(bot)
            # (The 9:00 morning brief is now part of the single pre-open message from connection_watch.)
            _day_summaries(bot, now)
        except Exception as e:
            logger.warning(f"Telegram watcher error: {e}")


ONLINE_STAMP = Path(__file__).resolve().parents[1] / "data" / "telegram_online.json"
ONLINE_GAP_SEC = 12 * 3600


def _should_announce_online() -> bool:
    """Announce at most once every 12 hours. Code reloads restart the server and used to repeat it."""
    try:
        last = json.loads(ONLINE_STAMP.read_text())["sent_at"]
        if time.time() - float(last) < ONLINE_GAP_SEC:
            return False
    except Exception:
        pass
    try:
        ONLINE_STAMP.parent.mkdir(parents=True, exist_ok=True)
        ONLINE_STAMP.write_text(json.dumps({"sent_at": time.time()}))
    except Exception as e:
        logger.warning(f"Could not save online stamp: {e}")
    return True


def send_alert(text: str, buttons: list | None = None, silent: bool = False) -> bool:
    """Send a plain message to your chat if the bot is running. Used by other watchers."""
    return bool(_bot and _bot.send(text, buttons, silent))


# ── Hourly gate, pre-open lines and day summaries ───────────────

def _net_rows() -> list[dict] | None:
    kite = _kite()
    if kite is None:
        return None
    try:
        return (kite.positions() or {}).get("net", []) or []
    except Exception:
        return None


def _hourly_due(now: datetime) -> bool:
    """Hourly message only while you hold a position, and only inside its market's hours."""
    from scanner import sessions
    net = _net_rows()
    if not net or not sessions.open_positions(net):
        return False
    _, end = sessions.window(now.date(), net)
    return now.hour * 60 < end


def _premarket_lines() -> str:
    lines = [_status_text()]
    if _kite() is None:
        lines.append(f"Log in to Kite: {login_link()}")
    if _automation("morning_picks", True):
        lines.append("9:30 picks: on (Kite login needed).")
    try:
        from core import day_type
        lines.append(day_type.text(day_type.live("NIFTY", today_ist()), "NIFTY") + " (before the open)")
    except Exception as e:
        logger.warning(f"Day type not computed: {e}")
    try:
        from core import rotation
        s = rotation.live(today_ist())
        lines.append(rotation.text(s, rotation.remember(s)))
    except Exception as e:
        logger.warning(f"Rotation not computed: {e}")
    net = _net_rows()
    if net:
        from scanner import sessions
        held = sessions.open_positions(net)
        if held:
            lines.append(f"Positions carried from before: {len(held)}.")
    return "\n".join(lines)


def summary_text(title: str, net: list[dict], risk, journal, today_iso: str) -> str:
    from scanner import sessions, trail_stop
    from scanner.position_risk import day_pnl
    eq = sum(day_pnl(p) for p in net if p.get("exchange") != "MCX")
    mcx = sum(day_pnl(p) for p in net if p.get("exchange") == "MCX")
    lines = [title, f"P&L today ₹{eq + mcx:,.0f}" + (f" (F&O ₹{eq:,.0f} · MCX ₹{mcx:,.0f})" if mcx else "")]
    held = sessions.open_positions(net)
    if held:
        lines.append(f"Open now: {len(held)} · " + ", ".join(
            f"{p['tradingsymbol']} {p['quantity']:+d}" for p in held[:6]) + (" …" if len(held) > 6 else ""))
    else:
        lines.append("No open positions.")
    if journal is not None:
        try:
            conn = journal._conn()
            opened = conn.execute("SELECT COUNT(*) FROM trades WHERE trade_date = ? AND status NOT IN "
                                  "('cancelled', 'planned')", (today_iso,)).fetchone()[0]
            closed, cpnl = conn.execute("SELECT COUNT(*), COALESCE(SUM(pnl_net), 0) FROM trades WHERE "
                                        "status IN ('exited', 'expired') AND substr(exit_ts, 1, 10) = ?",
                                        (today_iso,)).fetchone()
            conn.close()
            if opened or closed:
                lines.append(f"Kestrel trades: {opened} opened, {closed} closed (₹{cpnl:,.0f}).")
        except Exception as e:
            logger.warning(f"Summary journal read failed: {e}")
    trail = trail_stop.status_text()
    if not trail.startswith("No positions"):
        lines.append(trail)
    if risk is not None:
        try:
            r = risk._risk
            from datetime import datetime as _dt
            lines.append(f"Week ₹{risk._get_weekly_pnl():,.0f} of −₹{r['max_weekly_loss_inr']:,.0f} · "
                         f"Month ₹{risk._get_monthly_pnl():,.0f} of −₹{r['max_monthly_loss_inr']:,.0f} "
                         f"(as of {_dt.now().strftime('%H:%M')} IST)")
        except Exception as e:
            logger.warning(f"Summary limits read failed: {e}")
    return "\n".join(lines)


def _day_summaries(bot, now: datetime) -> None:
    """15:35: F&O day summary, if you traded or held F&O today. MCX close (+2 min): MCX summary with the
    final day P&L, if you traded or held MCX today. Both silent, both only on days with activity."""
    from scanner import sessions
    if now.weekday() >= 5:
        return
    day = now.date().isoformat()
    m = now.hour * 60 + now.minute
    mcx_at = sessions.mcx_close_min(now.date()) + 2
    due = []
    if m >= 15 * 60 + 35 and f"{day}-sum-fo" not in _sent_today:
        due.append(("fo", f"DAY SUMMARY · F&O close {now:%H:%M}"))
    if m >= mcx_at and f"{day}-sum-mcx" not in _sent_today:
        due.append(("mcx", f"DAY SUMMARY · MCX close {now:%H:%M}"))
    if not due:
        return
    net = _net_rows()
    if net is None:
        return
    try:                                 # whole-account P&L for the day (re-recorded after MCX closes)
        from core import account_pnl
        from scanner.trade_quality import is_trading_day
        if is_trading_day(now.date()):
            account_pnl.record(_kite(), day)
    except Exception as e:
        logger.warning(f"Account P&L not recorded: {e}")
    for key, title in due:
        _sent_today.add(f"{day}-sum-{key}")
        rows = [p for p in net if (p.get("exchange") == "MCX") == (key == "mcx")]
        if rows:                         # Kite lists today's closed positions too (quantity 0)
            bot.send(summary_text(title, net, _ctx["risk"], _ctx.get("journal"), day), silent=True)


def start() -> None:
    global _bot
    if not configured():
        logger.info("Telegram not configured (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID missing)")
        return
    _bot = _Bot(os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"])
    threading.Thread(target=_poll, args=(_bot,), daemon=True).start()
    threading.Thread(target=_watch, args=(_bot,), daemon=True).start()
    try:
        from scanner import connection_watch as cw
        cw.EXTRA_TEXT = _status_text            # one hourly message: Kite health plus P&L and limit
        cw.SHOULD_SEND = _hourly_due            # ... and only while a position is open, in its hours
        cw.PREMARKET_EXTRA = _premarket_lines   # one pre-open message at 9:00
    except Exception as e:
        logger.warning(f"Hourly message merge not set: {e}")
    if _should_announce_online():
        _bot.send("Kestrel is online. Send /help for commands.")
    logger.info("Telegram link started")
