"""Retry a Kite read on rate limits and brief network errors, waiting longer each time."""
from __future__ import annotations

import logging
import time

logger = logging.getLogger(__name__)

TRANSIENT = ("too many requests", "429", "rate limit", "timed out", "temporarily unavailable",
             "connection reset")


def is_transient(err: Exception) -> bool:
    text = str(err).lower()
    return any(k in text for k in TRANSIENT)


def retry_call(fn, *args, tries: int = 3, base_sec: float = 1.0, sleep=time.sleep, **kwargs):
    for attempt in range(1, tries + 1):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            if attempt == tries or not is_transient(e):
                raise
            wait = base_sec * (2 ** (attempt - 1))
            logger.warning(f"Transient Kite error (attempt {attempt}/{tries}), retrying in {wait:.0f}s: {e}")
            sleep(wait)
