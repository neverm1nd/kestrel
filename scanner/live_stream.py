"""
Kite live feed (KiteTicker websocket). Keeps the latest quote per instrument
token in memory; the dashboard reads it through the server's /ws/ticks endpoint.
"""
from __future__ import annotations

import logging
import threading
import time

from kiteconnect import KiteTicker

logger = logging.getLogger(__name__)
MAX_TOKENS = 3000  # Kite's limit per websocket connection


def tick_record(t: dict, now: float) -> dict:
    """The stored form of one tick. Quote mode sends no open interest; full mode adds the top of the book
    (bid, ask). Missing fields are left out rather than sent as null, so a null never overwrites a value."""
    depth = t.get("depth") or {}
    buy = depth.get("buy") or [{}]
    sell = depth.get("sell") or [{}]
    rec = {
        "ltp": t.get("last_price"),
        "oi": t.get("oi"),
        "volume": t.get("volume_traded"),
        "close": (t.get("ohlc") or {}).get("close"),
        "bid": (buy[0] or {}).get("price") or None,
        "ask": (sell[0] or {}).get("price") or None,
    }
    return {k: v for k, v in rec.items() if v is not None} | {"ts": now}


class LiveStream:
    def __init__(self, api_key: str, access_token: str) -> None:
        self._lock = threading.Lock()
        self.ticks: dict[int, dict] = {}
        self.wanted: set[int] = set()        # dashboard tokens (set by the /ws/ticks client)
        self.monitor: set[int] = set()       # position monitor tokens (option legs and index spots)
        self.connected = False
        self._subscribed: set[int] = set()
        self.kws = KiteTicker(api_key, access_token)
        self.kws.on_ticks = self._on_ticks
        self.kws.on_connect = self._on_connect
        self.kws.on_close = self._on_close
        self.kws.on_error = lambda ws, code, reason: logger.warning(f"Kite stream error {code}: {reason}")
        self.kws.on_noreconnect = lambda ws: logger.error("Kite stream gave up reconnecting")
        self.kws.connect(threaded=True)

    def _on_connect(self, ws, response) -> None:
        self.connected = True
        with self._lock:
            toks = list(self.wanted | self.monitor)
            self._subscribed = set(toks)
        if toks:
            self._apply(toks)
        logger.info(f"Kite stream connected, {len(toks)} instruments")

    def _on_close(self, ws, code, reason) -> None:
        self.connected = False

    def _apply(self, toks: list[int]) -> None:
        self.kws.subscribe(toks)
        self._set_modes(toks)

    def _set_modes(self, toks) -> None:
        """Position-monitor tokens in full mode (top-of-book depth for the trailing stop); the rest in quote mode."""
        with self._lock:
            monitor = self.monitor & set(toks)
        full = sorted(monitor)
        quote = sorted(set(toks) - monitor)
        if quote:
            self.kws.set_mode(self.kws.MODE_QUOTE, quote)
        if full:
            self.kws.set_mode(self.kws.MODE_FULL, full)

    def set_tokens(self, toks) -> None:
        self._resubscribe(dashboard=set(toks))

    def set_monitor_tokens(self, toks) -> None:
        self._resubscribe(monitor=set(toks))

    def _resubscribe(self, dashboard=None, monitor=None) -> None:
        with self._lock:
            if dashboard is not None:
                self.wanted = dashboard
            if monitor is not None:
                self.monitor = monitor
            before = self._subscribed
            after = (self.wanted | self.monitor)
            if len(after) > MAX_TOKENS:
                logger.warning(f"Kite stream: {len(after)} tokens asked for, limit {MAX_TOKENS}")
                after = set(sorted(after)[:MAX_TOKENS])
            self._subscribed = after
        new, gone = after - before, before - after
        if gone and self.connected:
            self.kws.unsubscribe(list(gone))
        if new and self.connected:
            self._apply(list(new))
        elif monitor is not None and self.connected and after:
            self._set_modes(list(after))   # monitor set changed: upgrade or downgrade modes

    def _on_ticks(self, ws, ticks) -> None:
        now = time.time()
        with self._lock:
            for t in ticks:
                tok = t.get("instrument_token")
                if tok is None:
                    continue
                self.ticks[tok] = tick_record(t, now)

    def snapshot(self, toks) -> dict:
        with self._lock:
            return {tok: self.ticks[tok] for tok in toks if tok in self.ticks}

    def stop(self) -> None:
        try:
            self.kws.close()
        except Exception:
            pass
