"""Trailing stop on the live feed: top-of-book marks, time-based confirmation, and the REST fallback handoff."""
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from scanner import exit_monitor as em
from scanner import trail_stop as ts
from scanner.live_stream import tick_record
from scanner.options_chain import IST


class TickRecord(unittest.TestCase):
    def test_full_mode_depth_gives_bid_and_ask(self):
        t = {"instrument_token": 1, "last_price": 101.0,
             "depth": {"buy": [{"price": 100.5, "quantity": 75}], "sell": [{"price": 101.5, "quantity": 75}]}}
        r = tick_record(t, 5.0)
        self.assertEqual((r["bid"], r["ask"], r["ltp"]), (100.5, 101.5, 101.0))

    def test_empty_depth_leaves_bid_ask_out(self):
        r = tick_record({"last_price": 50.0, "depth": {"buy": [], "sell": [{"price": 0}]}}, 5.0)
        self.assertNotIn("bid", r)
        self.assertNotIn("ask", r)
        self.assertEqual(r["ltp"], 50.0)

    def test_quote_mode_has_no_depth_and_no_oi(self):
        r = tick_record({"last_price": 20.0, "volume_traded": 9}, 5.0)
        self.assertNotIn("oi", r)
        self.assertEqual(r["volume"], 9)


class FeedHealth(unittest.TestCase):
    def test_healthy_only_with_fresh_ticks_in_the_last_minute(self):
        with mock.patch.dict(em._feed_seen, {"at": 1000.0, "fresh": True}):
            self.assertTrue(em.feed_healthy(1030.0))
            self.assertFalse(em.feed_healthy(1061.0))
        with mock.patch.dict(em._feed_seen, {"at": 1000.0, "fresh": False}):
            self.assertFalse(em.feed_healthy(1001.0))


class StreamTrail(unittest.TestCase):
    """A stop breached on the stream confirms after CONFIRM_GAP_SEC, not after two checks."""

    def setUp(self):
        self.pid = "P1"
        self.rec = {"symbol": "NIFTY", "strategy": "credit_spread", "kind": "index", "expiry": "2026-12-20",
                    "legs": [{"tradingsymbol": "X", "exchange": "NFO", "transaction_type": "SELL",
                              "quantity": 75, "entry_price": 100}],
                    "entry_value": 100.0, "max_profit": 100.0, "max_loss": 100.0, "peak": -100.0,
                    "stop": -50.0, "lot": 75, "lots": 1, "status": "open", "invalid_checked": None,
                    "spot_key": None}
        self.store = {self.pid: dict(self.rec)}
        self.patches = [
            mock.patch.object(ts, "open_positions", side_effect=lambda: {self.pid: self.store[self.pid]}),
            mock.patch.object(ts, "load", side_effect=lambda: self.store),
            mock.patch.object(ts, "save", lambda st: None),
            mock.patch.object(ts, "_beat", lambda now: None),
            mock.patch.object(ts, "_still_held", return_value=True),
            mock.patch.object(ts, "spread_value", return_value=0.0),   # pnl = 0 - 100 = -100: breaches -50
            mock.patch.object(ts, "close_position", return_value="closed") ,
        ]
        for p in self.patches:
            p.start()
        ts._hit_since.clear()
        ts._held_at.clear()
        self.closes = ts.close_position
        self.notes = []

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def feed(self, legs):
        return {l["tradingsymbol"]: {"mark": 10.0} for l in legs}

    def at(self, sec):
        return datetime(2026, 12, 15, 10, 0, tzinfo=IST) + timedelta(seconds=sec)

    def run_at(self, sec):
        return ts.tick(mock.Mock(), object(), self.notes.append, self.at(sec), date(2026, 12, 15), feed=self.feed)

    def test_no_close_until_the_initial_stop_breach_has_lasted_five_minutes(self):
        self.run_at(0)
        self.run_at(60)
        self.assertFalse(self.closes.called)          # one minute was enough before; the initial stop now needs five
        self.run_at(299)
        self.assertFalse(self.closes.called)
        self.run_at(300)
        self.assertTrue(self.closes.called)

    def test_a_missing_tick_pauses_the_check_without_acting(self):
        self.run_at(0)
        ts.tick(mock.Mock(), object(), self.notes.append, self.at(30), date(2026, 12, 15), feed=lambda legs: None)
        self.assertFalse(self.closes.called)
        self.run_at(300)
        self.assertTrue(self.closes.called)

    def test_recovery_clears_the_breach_clock(self):
        self.run_at(0)
        with mock.patch.object(ts, "spread_value", return_value=500.0):      # back in profit
            self.run_at(30)
        self.run_at(60)                                                      # new breach starts at 60
        self.assertFalse(self.closes.called)


if __name__ == "__main__":
    unittest.main()
