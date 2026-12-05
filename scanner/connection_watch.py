"""
Watches Kestrel's link to Kite. Every 20 seconds it makes a light profile call.
When the link drops it records the time and tells you once on Telegram, then keeps
retrying every 10 seconds. When the link returns it sends one message and calls
on_restore so open orders are re-read from Kite. A Kite rate limit backs off for a
minute and is not treated as an outage. A heartbeat file shows the loop is alive.
It also sends an hourly health message on Telegram (KESTREL_HOURLY: "market" = weekdays 9:00-15:00,
the default; "all" = every hour; "off"). If an hourly message does not arrive, Kestrel, the PC or
its internet is down. Kestrel does not place or cancel anything from here.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

PROBE_SEC = 20          # normal check interval while online
RETRY_SEC = 10          # retry interval while offline
RATE_BACKOFF_SEC = 60   # pause after a Kite rate limit
HEARTBEAT_FILE = Path(__file__).resolve().parents[1] / "data" / "heartbeat.json"

_lock = threading.Lock()
_state = {"status": "unknown", "since": None, "last_ok": None, "last_error": "", "kind": "", "login": "unknown"}
_started = False
_hourly_sent: set[tuple] = set()    # (date, hour) already sent
EXTRA_TEXT = None                    # optional callable: more lines for the hourly message (P&L, limit)
SHOULD_SEND = None                   # optional callable(now) -> bool: hourly only when this says so
PREMARKET_EXTRA = None               # optional callable: more lines for the 9:00 pre-open message
HOURLY_MARKET_HOURS = range(9, 16)  # 9:00 to 15:00 on weekdays
_premarket_done: set[str] = set()   # weekdays already checked


def _classify(err: Exception) -> str:
    """Tell a network or DNS failure apart from an expired session and a rate limit."""
    name = type(err).__name__
    text = f"{name}: {err}".lower()
    if name == "TokenException":
        return "session"
    if "getaddrinfo" in text or "nameresolution" in text or "failed to resolve" in text:
        return "dns"
    if any(k in text for k in ("too many requests", "429", "rate limit")):
        return "rate"
    if any(k in text for k in ("max retries", "connection", "timed out", "timeout", "unreachable")):
        return "network"
    return "other"


def describe_error(err: Exception) -> tuple[int, str, str]:
    """HTTP status, kind and the plain message the dashboard shows for a failed call."""
    kind = _classify(err)
    if kind in ("dns", "network"):
        return 503, kind, ("Kestrel cannot reach Kite. Check your internet connection. "
                            "It keeps retrying automatically.")
    if kind == "rate":
        return 429, kind, "Kite is rate limiting requests. Kestrel is backing off and will retry."
    if kind == "session":
        return 401, kind, "Your Kite session has expired. Log in to Kite again."
    return 500, kind, f"Kestrel hit an unexpected error: {err}"


def _set_login(value: str) -> None:
    with _lock:
        _state["login"] = value


def health_text(now: datetime | None = None) -> str:
    """One plain message: can Kestrel reach Kite, is the login valid, when it last checked."""
    now = now or datetime.now()
    s = status()
    login = s.get("login")
    if login == "none":
        kite_line = "Kite: not logged in. Log in from the dashboard."
    elif login == "expired":
        kite_line = "Kite: login expired. Log in again from the dashboard."
    elif s["status"] == "online":
        last = s.get("last_ok")
        age = ""
        if last:
            secs = int((now - datetime.fromisoformat(last)).total_seconds())
            age = f" (last check {secs}s ago)" if secs < 120 else f" (last check {secs // 60} min ago)"
        kite_line = f"Kite: connected, login valid{age}."
    elif s["status"] == "offline":
        since = datetime.fromisoformat(s["since"]).strftime("%H:%M") if s.get("since") else "?"
        kite_line = (f"Kite: NOT reachable since {since} ({s.get('kind') or 'network'}). Retrying every "
                     f"{RETRY_SEC}s. Stop-loss exits and auto-flatten are paused. Check Kite on your phone.")
    else:
        kite_line = "Kite: not checked yet."
    return f"Kestrel health at {now:%H:%M}\nKestrel: running\n{kite_line}"


def _hourly(notify, now: datetime | None = None, mode: str | None = None) -> bool:
    """Send the health message once per hour inside the chosen window. Returns True if sent."""
    now = now or datetime.now()
    mode = (mode or os.getenv("KESTREL_HOURLY", "market")).lower()
    if mode == "off" or now.minute >= 10:  # only near the top of the hour, so a restart mid-hour waits
        return False
    if SHOULD_SEND is not None and mode != "all":
        # Gated by open positions; hours run to the MCX close when an MCX position is open.
        if now.weekday() >= 5 or not (9 <= now.hour <= 23):
            return False
        key = (now.date().isoformat(), now.hour)
        if key in _hourly_sent:
            return False
        try:
            due = SHOULD_SEND(now)
        except Exception as e:
            logger.warning(f"Hourly gate failed: {e}")
            due = False
        if not due:
            _hourly_sent.add(key)        # decided for this hour: no repeated position reads
            return False
    elif mode != "all" and (now.weekday() >= 5 or now.hour not in HOURLY_MARKET_HOURS):
        return False
    key = (now.date().isoformat(), now.hour)
    if key in _hourly_sent:
        return False
    _hourly_sent.add(key)
    text = health_text(now)
    if EXTRA_TEXT:
        try:
            text += "\n" + EXTRA_TEXT()
        except Exception as e:
            logger.warning(f"Hourly P&L lines not added: {e}")
    try:
        from scanner.sessions import quiet
        quiet(notify, text)
    except Exception as e:
        logger.warning(f"Hourly health message not sent: {e}")
    return True


def _stamp(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def _record(ok: bool, kind: str, msg: str) -> list[str]:
    """Update the state and return any Telegram messages this change should send."""
    now = datetime.now()
    messages: list[str] = []
    with _lock:
        prev = _state["status"]
        if ok:
            _state.update(status="online", kind="", last_error="", last_ok=now.isoformat(timespec="seconds"))
            if prev == "offline" and _state["since"]:
                since = datetime.fromisoformat(_state["since"])
                mins = max(1, round((now - since).total_seconds() / 60))
                messages.append(f"Kestrel reconnected to Kite at {_stamp(now)} after {mins} min. "
                                "Monitoring resumed. Check your positions in Kite.")
                _state["since"] = None
        else:
            _state.update(kind=kind, last_error=msg[:300])
            if prev != "offline":
                _state.update(status="offline", since=now.isoformat(timespec="seconds"))
                messages.append(f"Kestrel lost its connection to Kite at {_stamp(now)} ({kind}). "
                                "It is retrying every 10 seconds. Stop-loss exits and auto-flatten are "
                                "paused until it returns. Check your positions in the Kite app now.")
    return messages




def _premarket(kite, notify, now: datetime | None = None) -> str | None:
    """Weekdays, 09:00 to 09:14: confirm Kite is logged in and say so on Telegram. Once per day."""
    now = now or datetime.now()
    day = now.date().isoformat()
    if now.weekday() >= 5 or day in _premarket_done:
        return None
    if not (now.hour == 9 and now.minute < 15):
        return None
    _premarket_done.add(day)
    if kite is None:
        text = "Morning check: Kestrel is not logged in to Kite. Log in from the dashboard before 9:15 am."
    else:
        try:
            kite.profile()
            text = "Morning check: Kite connection is good and the session is valid."
        except Exception as e:
            if _classify(e) == "session":
                text = "Morning check: the Kite login has expired. Log in from the dashboard before 9:15 am."
            else:
                text = "Morning check: Kestrel cannot reach Kite. Check your internet connection now."
    if PREMARKET_EXTRA:
        try:
            text += "\n" + PREMARKET_EXTRA()
        except Exception as e:
            logger.warning(f"Pre-open lines not added: {e}")
    try:
        notify(text)
    except Exception as e:
        logger.warning(f"Morning check not sent: {e}")
    return text


def _heartbeat() -> None:
    """Write the time and status each pass so a watchdog can see the loop is still running."""
    try:
        HEARTBEAT_FILE.parent.mkdir(parents=True, exist_ok=True)
        HEARTBEAT_FILE.write_text(json.dumps({"at": datetime.now().isoformat(timespec="seconds"),
                                              "status": status()["status"]}), encoding="utf-8")
    except Exception as e:
        logger.warning(f"Heartbeat not written: {e}")


def _loop(get_kite, notify, on_restore=None) -> None:
    while True:
        try:
            kite = get_kite()
        except Exception:
            kite = None
        try:
            _premarket(kite, notify)
        except Exception as e:
            logger.warning(f"Morning check failed: {e}")
        _heartbeat()
        if kite is None:
            _set_login("none")
            _hourly(notify)
            time.sleep(PROBE_SEC)   # not logged in yet, nothing to check
            continue
        try:
            kite.profile()
            ok, kind, msg = True, "", ""
        except Exception as e:
            kind = _classify(e)
            ok, msg = False, str(e)
        if kind == "session":
            _set_login("expired")
            _hourly(notify)
            time.sleep(PROBE_SEC)   # login expired: the dashboard handles re-login, not a network alert
            continue
        if ok:
            _set_login("ok")
        if kind == "rate":
            logger.warning("Kite rate limit reached; pausing checks for a minute")
            time.sleep(RATE_BACKOFF_SEC)
            continue
        was_offline = status()["status"] == "offline"
        for text in _record(ok, kind, msg):
            logger.warning(text)
            try:
                notify(text)
            except Exception as e:
                logger.warning(f"Connection alert not sent: {e}")
        _hourly(notify)
        if ok and was_offline and on_restore is not None:
            try:
                on_restore()
            except Exception as e:
                logger.warning(f"Resync after outage failed: {e}")
        time.sleep(PROBE_SEC if ok else RETRY_SEC)


def start(get_kite, notify, on_restore=None) -> None:
    """Start the background watch once. notify(text) sends a Telegram message; on_restore re-syncs."""
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_loop, args=(get_kite, notify, on_restore), daemon=True).start()
    logger.info("Kite connection watch started")


def status() -> dict:
    with _lock:
        return dict(_state)
