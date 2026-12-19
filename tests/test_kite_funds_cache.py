import unittest
from unittest import mock

from core import kite_funds


class FakeKite:
    def __init__(self):
        self.calls = 0

    def margins(self):
        self.calls += 1
        return {}

    def positions(self):
        return {}

    def orders(self):
        return []


class FetchCache(unittest.TestCase):
    def setUp(self):
        kite_funds._cache.update(at=0.0, kite_id=None, view=None)

    def test_repeat_calls_within_ttl_read_kite_once(self):
        k = FakeKite()
        with mock.patch.object(kite_funds, "build", return_value={"intraday_mtm": 1.0}):
            a = kite_funds.intraday_mtm(k)
            b = kite_funds.intraday_mtm(k)
        self.assertEqual((a, b), (1.0, 1.0))
        self.assertEqual(k.calls, 1)

    def test_reads_again_after_ttl(self):
        k = FakeKite()
        with mock.patch.object(kite_funds, "build", return_value={"intraday_mtm": 1.0}), \
                mock.patch("time.monotonic", side_effect=[100.0, 100.0 + kite_funds.FETCH_TTL_SEC + 1]):
            kite_funds.intraday_mtm(k)
            kite_funds.intraday_mtm(k)
        self.assertEqual(k.calls, 2)


if __name__ == "__main__":
    unittest.main()
