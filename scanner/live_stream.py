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


class LiveStream:
    def __init__(self, api_key: str, access_token: str) -> None:
        self._lock = threading.Lock()
        self.ticks: dict[int, dict] = {}
        self.wanted: set[int] = set()
        self.connected = False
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
            toks = list(self.wanted)
        if toks:
            self._apply(toks)
        logger.info(f"Kite stream connected, {len(toks)} instruments")

    def _on_close(self, ws, code, reason) -> None:
        self.connected = False

    def _apply(self, toks: list[int]) -> None:
        self.kws.subscribe(toks)
        self.kws.set_mode(self.kws.MODE_QUOTE, toks)

    def set_tokens(self, toks) -> None:
        toks = list(toks)[:MAX_TOKENS]
        with self._lock:
            new = set(toks) - self.wanted
            gone = self.wanted - set(toks)
            self.wanted = set(toks)
        if gone and self.connected:
            self.kws.unsubscribe(list(gone))
        if new and self.connected:
            self._apply(list(new))

    def _on_ticks(self, ws, ticks) -> None:
        now = time.time()
        with self._lock:
            for t in ticks:
                tok = t.get("instrument_token")
                if tok is None:
                    continue
                # Quote mode sends no open interest. Leave out missing fields rather than send null,
                # so a null never overwrites a value fetched another way.
                tick = {
                    "ltp": t.get("last_price"),
                    "oi": t.get("oi"),
                    "volume": t.get("volume_traded"),
                    "close": (t.get("ohlc") or {}).get("close"),
                }
                self.ticks[tok] = {k: v for k, v in tick.items() if v is not None} | {"ts": now}

    def snapshot(self, toks) -> dict:
        with self._lock:
            return {tok: self.ticks[tok] for tok in toks if tok in self.ticks}

    def stop(self) -> None:
        try:
            self.kws.close()
        except Exception:
            pass
