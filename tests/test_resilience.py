"""
Tests for the failures seen on 26 Nov: DNS drop, the connection banner logic,
expired sessions that must not raise a network alert, and the saved-token restore.
Offline: no Kite or Telegram calls.
"""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from scanner import connection_watch as cw


class TokenException(Exception):
    """Same name as kiteconnect's exception, so the classifier treats it as a session problem."""


def _ensure_kiteconnect() -> None:
    """Use the real kiteconnect when it imports; otherwise a stub, since these tests make no Kite calls."""
    try:
        import kiteconnect  # noqa: F401
        return
    except Exception:
        pass
    import sys
    import types
    kc = types.ModuleType("kiteconnect")
    exc = types.ModuleType("kiteconnect.exceptions")
    exc.TokenException = TokenException

    class KiteConnect:
        def __init__(self, api_key=None, **kwargs):
            self.api_key = api_key
            self.access_token = None

        def set_access_token(self, token):
            self.access_token = token

        def profile(self):
            raise RuntimeError("stub: no network in tests")

    kc.KiteConnect = KiteConnect
    kc.exceptions = exc
    sys.modules["kiteconnect"] = kc
    sys.modules["kiteconnect.exceptions"] = exc


_ensure_kiteconnect()


DNS_ERROR = ("HTTPSConnectionPool(host='api.kite.trade', port=443): Max retries exceeded "
             "(Caused by NameResolutionError(\"Failed to resolve 'api.kite.trade' "
             "([Errno 11001] getaddrinfo failed)\"))")


class ClassifyTests(unittest.TestCase):
    def test_dns_failure_is_dns(self):
        self.assertEqual(cw._classify(OSError(DNS_ERROR)), "dns")

    def test_other_network_failure_is_network(self):
        self.assertEqual(cw._classify(OSError("Max retries exceeded with url: /profile")), "network")
        self.assertEqual(cw._classify(TimeoutError("read timed out")), "network")

    def test_token_exception_is_session_not_network(self):
        self.assertEqual(cw._classify(TokenException("Incorrect api_key or access_token")), "session")

    def test_unknown_error_is_other(self):
        self.assertEqual(cw._classify(ValueError("boom")), "other")


class TransitionTests(unittest.TestCase):
    def setUp(self):
        cw._state.update(status="unknown", since=None, last_ok=None, last_error="", kind="")

    def test_first_success_sends_nothing(self):
        self.assertEqual(cw._record(True, "", ""), [])
        self.assertEqual(cw.status()["status"], "online")

    def test_drop_sends_one_lost_message_and_marks_offline(self):
        cw._record(True, "", "")
        msgs = cw._record(False, "dns", DNS_ERROR)
        self.assertEqual(len(msgs), 1)
        self.assertIn("lost its connection", msgs[0])
        self.assertIn("(dns)", msgs[0])
        self.assertIn("Check your positions", msgs[0])
        self.assertEqual(cw.status()["status"], "offline")
        self.assertIsNotNone(cw.status()["since"])

    def test_repeated_failures_do_not_repeat_the_alert(self):
        cw._record(True, "", "")
        cw._record(False, "dns", DNS_ERROR)
        for _ in range(5):
            self.assertEqual(cw._record(False, "dns", DNS_ERROR), [])

    def test_restore_sends_one_message_with_outage_length(self):
        cw._record(True, "", "")
        cw._record(False, "dns", DNS_ERROR)
        # pretend the outage started 30 minutes ago
        cw._state["since"] = (datetime.now() - timedelta(minutes=30)).isoformat(timespec="seconds")
        msgs = cw._record(True, "", "")
        self.assertEqual(len(msgs), 1)
        self.assertIn("reconnected", msgs[0])
        self.assertIn("after 30 min", msgs[0])
        self.assertIsNone(cw.status()["since"])
        self.assertEqual(cw._record(True, "", ""), [])

    def test_status_returns_a_copy(self):
        snap = cw.status()
        snap["status"] = "tampered"
        self.assertNotEqual(cw.status()["status"], "tampered")


class LoopSessionTests(unittest.TestCase):
    """An expired login must not send a network-loss alert."""

    def setUp(self):
        cw._state.update(status="online", since=None, last_ok=None, last_error="", kind="")

    def test_expired_session_is_skipped_by_loop(self):
        kite = mock.Mock()
        kite.profile.side_effect = TokenException("token expired")
        notify = mock.Mock()
        calls = {"n": 0}

        def fake_sleep(_s):
            calls["n"] += 1
            if calls["n"] >= 2:
                raise SystemExit   # stop the loop after two passes

        with mock.patch.object(cw.time, "sleep", side_effect=fake_sleep):
            with self.assertRaises(SystemExit):
                cw._loop(lambda: kite, notify)
        notify.assert_not_called()
        self.assertEqual(cw.status()["status"], "online")


class SavedTokenTests(unittest.TestCase):
    """The 26 Nov restart: today's saved token must load, yesterday's must not."""

    def setUp(self):
        from kite import auth as ka
        self.ka = ka
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "APIKey.txt").write_text("key123", encoding="utf-8")
        (self.tmp / "APISecret.txt").write_text("secret456", encoding="utf-8")
        self.token_file = self.tmp / "kite_token.json"
        self._orig = ka.TOKEN_FILE
        ka.TOKEN_FILE = self.token_file

    def tearDown(self):
        self.ka.TOKEN_FILE = self._orig

    def _write(self, date_str, token="tok_abc"):
        self.token_file.write_text(json.dumps({"date": date_str, "access_token": token,
                                               "timestamp": "x"}), encoding="utf-8")

    def test_todays_token_is_loaded(self):
        self._write(datetime.now().strftime("%Y-%m-%d"))
        auth = self.ka.KiteAuth(key_dir=str(self.tmp))
        self.assertEqual(auth._access_token, "tok_abc")

    def test_yesterdays_token_is_not_loaded(self):
        self._write((datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d"))
        auth = self.ka.KiteAuth(key_dir=str(self.tmp))
        self.assertIsNone(auth._access_token)

    def test_corrupt_token_file_does_not_crash(self):
        self.token_file.write_text("{not json", encoding="utf-8")
        auth = self.ka.KiteAuth(key_dir=str(self.tmp))
        self.assertIsNone(auth._access_token)


from types import SimpleNamespace


class DatabaseTests(unittest.TestCase):
    def test_connect_sets_wal_and_busy_timeout(self):
        from core import db
        with tempfile.TemporaryDirectory() as d:
            conn = db.connect(Path(d) / "t.db")
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            busy = conn.execute("PRAGMA busy_timeout").fetchone()[0]
            conn.close()
        self.assertEqual(str(mode).lower(), "wal")
        self.assertEqual(busy, db.BUSY_TIMEOUT_MS)


class OrderGuardTests(unittest.TestCase):
    """A timeout after the order landed must not place it twice; a real rejection must still fail."""

    def _om(self, kite):
        from kite.order_manager import OrderManager
        om = OrderManager.__new__(OrderManager)
        om._kite = kite
        return om

    def _leg(self):
        return SimpleNamespace(tradingsymbol="NIFTY25500CE", transaction_type="SELL", quantity=65,
                               exchange="NFO", order_type="MARKET", price=0, product="NRML",
                               tag="KESTREL", order_id=None, kite_status="")

    def _kite(self, orders=None, place_error=None):
        k = mock.Mock()
        k.VARIETY_REGULAR = "regular"
        k.orders.return_value = orders or []
        if place_error is not None:
            k.place_order.side_effect = place_error
        else:
            k.place_order.return_value = "NEW1"
        return k

    def _order(self, status="OPEN", seconds_ago=10):
        return {"order_id": "OLD9", "tradingsymbol": "NIFTY25500CE", "transaction_type": "SELL",
                "quantity": 65, "tag": "KESTREL", "status": status,
                "order_timestamp": datetime.now() - timedelta(seconds=seconds_ago)}

    def test_timeout_after_order_landed_is_not_doubled(self):
        k = self._kite(orders=[self._order()], place_error=TimeoutError("read timed out"))
        leg = self._leg()
        self.assertTrue(self._om(k)._place_one(leg))
        self.assertEqual(leg.order_id, "OLD9")
        self.assertEqual(k.place_order.call_count, 1)

    def test_real_rejection_is_still_a_failure(self):
        k = self._kite(orders=[self._order(status="REJECTED")], place_error=ValueError("Insufficient funds"))
        leg = self._leg()
        self.assertFalse(self._om(k)._place_one(leg))
        self.assertEqual(leg.kite_status, "FAILED")

    def test_old_identical_order_does_not_block_a_new_one(self):
        k = self._kite(orders=[self._order(seconds_ago=600)], place_error=TimeoutError("timed out"))
        self.assertFalse(self._om(k)._place_one(self._leg()))

    def test_duplicate_exit_is_blocked(self):
        k = self._kite(orders=[self._order()])
        r = self._om(k).place_exit_order("NIFTY25500CE", "SELL", 65, tag="KESTREL")
        self.assertTrue(r["success"])
        self.assertTrue(r.get("duplicate"))
        k.place_order.assert_not_called()

    def test_exit_goes_through_when_no_match(self):
        k = self._kite(orders=[])
        r = self._om(k).place_exit_order("NIFTY25500CE", "BUY", 65, tag="KESTREL")
        self.assertTrue(r["success"])
        self.assertEqual(r["order_id"], "NEW1")
        k.place_order.assert_called_once()


class MorningCheckTests(unittest.TestCase):
    def setUp(self):
        cw._premarket_done.clear()

    def test_weekend_is_skipped(self):
        self.assertIsNone(cw._premarket(None, mock.Mock(), now=datetime(2026, 11, 28, 9, 5)))

    def test_not_logged_in_is_reported_once(self):
        notify = mock.Mock()
        msg = cw._premarket(None, notify, now=datetime(2026, 11, 30, 9, 5))
        self.assertIn("not logged in", msg)
        notify.assert_called_once()
        self.assertIsNone(cw._premarket(None, notify, now=datetime(2026, 11, 30, 9, 6)))

    def test_outside_window_is_skipped(self):
        self.assertIsNone(cw._premarket(None, mock.Mock(), now=datetime(2026, 11, 30, 10, 0)))

    def test_expired_login_is_reported(self):
        kite = mock.Mock()
        kite.profile.side_effect = TokenException("token expired")
        self.assertIn("login has expired", cw._premarket(kite, mock.Mock(), now=datetime(2026, 11, 30, 9, 1)))

    def test_no_network_is_reported(self):
        kite = mock.Mock()
        kite.profile.side_effect = OSError(DNS_ERROR)
        self.assertIn("cannot reach Kite", cw._premarket(kite, mock.Mock(), now=datetime(2026, 11, 30, 9, 2)))

    def test_healthy_session_is_confirmed(self):
        kite = mock.Mock()
        kite.profile.return_value = {"user_id": "X"}
        self.assertIn("connection is good", cw._premarket(kite, mock.Mock(), now=datetime(2026, 11, 30, 9, 3)))


class FreshnessTests(unittest.TestCase):
    def test_old_quote_is_stale(self):
        from core.freshness import is_stale
        now = datetime(2026, 11, 30, 10, 0, 0)
        self.assertTrue(is_stale({"timestamp": now - timedelta(seconds=300)}, now=now))

    def test_recent_quote_is_fresh(self):
        from core.freshness import is_stale
        now = datetime(2026, 11, 30, 10, 0, 0)
        self.assertFalse(is_stale({"timestamp": now - timedelta(seconds=5)}, now=now))

    def test_missing_timestamp_is_unknown_not_stale(self):
        from core.freshness import is_stale
        self.assertFalse(is_stale({}))

    def test_stale_keys_lists_only_old_legs(self):
        from core.freshness import stale_keys
        now = datetime(2026, 11, 30, 10, 0, 0)
        quotes = {"NFO:A": {"timestamp": now - timedelta(seconds=300)},
                  "NFO:B": {"timestamp": now - timedelta(seconds=3)}}
        self.assertEqual(stale_keys(quotes, ["NFO:A", "NFO:B", "NFO:C"], now=now), ["NFO:A"])


class RetryTests(unittest.TestCase):
    def test_rate_limit_is_retried_with_growing_waits(self):
        from core.retry import retry_call
        fn = mock.Mock(side_effect=[OSError("429 Too many requests"), OSError("429 Too many requests"), "ok"])
        waits = []
        self.assertEqual(retry_call(fn, tries=3, sleep=waits.append), "ok")
        self.assertEqual(waits, [1.0, 2.0])

    def test_non_transient_error_is_raised_at_once(self):
        from core.retry import retry_call
        fn = mock.Mock(side_effect=ValueError("bad symbol"))
        with self.assertRaises(ValueError):
            retry_call(fn, tries=3, sleep=mock.Mock())
        self.assertEqual(fn.call_count, 1)


class RateLimitAndResyncTests(unittest.TestCase):
    def setUp(self):
        cw._state.update(status="online", since=None, last_ok=None, last_error="", kind="")

    def test_rate_limit_is_not_an_outage(self):
        self.assertEqual(cw._classify(OSError("429 Too many requests")), "rate")
        kite = mock.Mock()
        kite.profile.side_effect = OSError("429 Too many requests")
        notify = mock.Mock()
        sleeps = []

        def fake_sleep(s):
            sleeps.append(s)
            raise SystemExit

        with mock.patch.object(cw.time, "sleep", side_effect=fake_sleep), \
             mock.patch.object(cw, "HEARTBEAT_FILE", Path(tempfile.mkdtemp()) / "hb.json"):
            with self.assertRaises(SystemExit):
                cw._loop(lambda: kite, notify)
        notify.assert_not_called()
        self.assertEqual(sleeps, [cw.RATE_BACKOFF_SEC])
        self.assertEqual(cw.status()["status"], "online")

    def test_resync_runs_once_when_link_returns(self):
        cw._record(False, "dns", DNS_ERROR)   # we are offline
        kite = mock.Mock()
        kite.profile.return_value = {"user_id": "X"}
        on_restore = mock.Mock()

        def fake_sleep(_s):
            raise SystemExit

        with mock.patch.object(cw.time, "sleep", side_effect=fake_sleep), \
             mock.patch.object(cw, "HEARTBEAT_FILE", Path(tempfile.mkdtemp()) / "hb.json"):
            with self.assertRaises(SystemExit):
                cw._loop(lambda: kite, mock.Mock(), on_restore)
        on_restore.assert_called_once()

    def test_heartbeat_is_written(self):
        hb = Path(tempfile.mkdtemp()) / "hb.json"
        with mock.patch.object(cw, "HEARTBEAT_FILE", hb):
            cw._heartbeat()
        data = json.loads(hb.read_text(encoding="utf-8"))
        self.assertIn("at", data)
        self.assertIn("status", data)


class StalePriceExitTests(unittest.TestCase):
    def test_stale_legs_pause_exits_and_alert_once(self):
        from scanner import expiry_monitor as em
        em._stale_alerted.clear()
        kite = mock.Mock()
        kite.quote.return_value = {"NFO:NIFTY25500CE": {"timestamp": datetime.now() - timedelta(seconds=300)}}
        notify = mock.Mock()
        legs = [{"exchange": "NFO", "tradingsymbol": "NIFTY25500CE", "transaction_type": "SELL"}]
        self.assertTrue(em._stale_check(kite, legs, notify, "P1"))
        self.assertTrue(em._stale_check(kite, legs, notify, "P1"))
        notify.assert_called_once()
        self.assertIn("stale", notify.call_args[0][0])

    def test_fresh_legs_do_not_pause_exits(self):
        from scanner import expiry_monitor as em
        kite = mock.Mock()
        kite.quote.return_value = {"NFO:NIFTY25500CE": {"timestamp": datetime.now()}}
        legs = [{"exchange": "NFO", "tradingsymbol": "NIFTY25500CE", "transaction_type": "SELL"}]
        self.assertFalse(em._stale_check(kite, legs, mock.Mock(), "P2"))


class DescribeErrorTests(unittest.TestCase):
    def test_dns_drop_is_503_with_plain_message(self):
        status, kind, msg = cw.describe_error(OSError(DNS_ERROR))
        self.assertEqual((status, kind), (503, "dns"))
        self.assertIn("internet", msg)
        self.assertNotIn("Internal Server Error", msg)

    def test_other_network_failure_is_503(self):
        status, kind, _ = cw.describe_error(OSError("Max retries exceeded with url: /quote"))
        self.assertEqual((status, kind), (503, "network"))

    def test_rate_limit_is_429(self):
        status, kind, _ = cw.describe_error(OSError("429 Too many requests"))
        self.assertEqual((status, kind), (429, "rate"))

    def test_expired_session_is_401(self):
        status, kind, msg = cw.describe_error(TokenException("Incorrect api_key or access_token"))
        self.assertEqual((status, kind), (401, "session"))
        self.assertIn("Log in", msg)

    def test_unknown_error_keeps_its_text(self):
        status, kind, msg = cw.describe_error(ValueError("boom"))
        self.assertEqual((status, kind), (500, "other"))
        self.assertIn("boom", msg)


if __name__ == "__main__":
    unittest.main()
