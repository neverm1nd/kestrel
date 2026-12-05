"""
SQLite connection settings shared by the risk manager and the trade journal.
WAL mode lets the dashboard read while Kestrel writes, a busy timeout waits for
another writer instead of failing at once, and a lock or I/O error is retried a
few times before it is raised.
"""
from __future__ import annotations

import logging
import sqlite3
import time

logger = logging.getLogger(__name__)

BUSY_TIMEOUT_MS = 30000
RETRIES = 3


def connect(path) -> sqlite3.Connection:
    last: Exception | None = None
    for attempt in range(1, RETRIES + 1):
        try:
            conn = sqlite3.connect(str(path), timeout=BUSY_TIMEOUT_MS / 1000)
            conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
            conn.execute("PRAGMA journal_mode = WAL")
            return conn
        except sqlite3.OperationalError as e:
            last = e
            logger.warning(f"Database busy or unavailable (attempt {attempt}/{RETRIES}): {e}")
            time.sleep(attempt)
    raise last
