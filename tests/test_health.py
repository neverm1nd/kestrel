"""Hourly Telegram health message and the /health command."""
import unittest
from datetime import datetime

from scanner import connection_watch as cw


def _reset(**state):
    cw._hourly_sent.clear()
    cw._state.update({"status": "unknown", "since": None, "last_ok": None, "last_error": "", "kind": "",
                      "login": "unknown"})
    cw._state.update(state)


class HourlyTests(unittest.TestCase):
    def setUp(self):
        _reset(status="online", login="ok", last_ok="2026-11-30T10:01:40")
        self.sent = []

    def send(self, text):
        self.sent.append(text)

    def test_once_per_hour_in_market_hours(self):
        self.assertTrue(cw._hourly(self.send, datetime(2026, 11, 30, 10, 2), mode="market"))   # Monday
        self.assertFalse(cw._hourly(self.send, datetime(2026, 11, 30, 10, 5), mode="market"))  # same hour
        self.assertFalse(cw._hourly(self.send, datetime(2026, 11, 30, 10, 30), mode="market")) # mid-hour
        self.assertTrue(cw._hourly(self.send, datetime(2026, 11, 30, 11, 0), mode="market"))
        self.assertEqual(len(self.sent), 2)
        self.assertIn("connected, login valid", self.sent[0])

    def test_market_window(self):
        self.assertTrue(cw._hourly(self.send, datetime(2026, 11, 30, 9, 0), mode="market"))
        self.assertTrue(cw._hourly(self.send, datetime(2026, 11, 30, 15, 1), mode="market"))
        self.assertFalse(cw._hourly(self.send, datetime(2026, 11, 30, 16, 0), mode="market"))
        self.assertFalse(cw._hourly(self.send, datetime(2026, 11, 30, 8, 0), mode="market"))
        self.assertFalse(cw._hourly(self.send, datetime(2026, 11, 28, 10, 0), mode="market"))  # Saturday

    def test_all_and_off(self):
        self.assertTrue(cw._hourly(self.send, datetime(2026, 11, 28, 23, 1), mode="all"))
        self.assertFalse(cw._hourly(self.send, datetime(2026, 11, 30, 12, 1), mode="off"))


class HealthTextTests(unittest.TestCase):
    def test_online(self):
        _reset(status="online", login="ok", last_ok="2026-11-30T10:00:40")
        t = cw.health_text(datetime(2026, 11, 30, 10, 1))
        self.assertIn("Kestrel: running", t)
        self.assertIn("connected, login valid (last check 20s ago)", t)

    def test_offline(self):
        _reset(status="offline", login="ok", since="2026-11-30T09:42:00", kind="dns")
        t = cw.health_text(datetime(2026, 11, 30, 10, 0))
        self.assertIn("NOT reachable since 09:42 (dns)", t)
        self.assertIn("paused", t)

    def test_login_states(self):
        _reset(login="none")
        self.assertIn("not logged in", cw.health_text())
        _reset(status="online", login="expired")
        self.assertIn("login expired", cw.health_text())


class CommandTests(unittest.TestCase):
    def test_health_command(self):
        try:
            from scanner import telegram_ops as tg
        except Exception:
            from tests.test_resilience import _ensure_kiteconnect
            _ensure_kiteconnect()
            from scanner import telegram_ops as tg
        _reset(status="online", login="ok", last_ok=datetime.now().isoformat(timespec="seconds"))
        out = tg._on_command("/health")
        self.assertIn("Kestrel health", out)
        self.assertIn("connected", out)
        self.assertIn("/health", tg._on_command("/help"))


if __name__ == "__main__":
    unittest.main()
