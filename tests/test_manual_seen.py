import unittest
from unittest import mock

from core import manual_journal


class FakeKite:
    def __init__(self, orders):
        self._orders = orders

    def orders(self):
        return self._orders


class ManualOrderSeen(unittest.TestCase):
    def setUp(self):
        manual_journal._seen_orders.clear()
        manual_journal._last_run[0] = 0.0

    def test_each_manual_order_is_logged_once(self):
        orders = [{"order_id": "123", "tradingsymbol": "SIEMENS26DEC", "transaction_type": "SELL",
                   "quantity": 1, "filled_quantity": 0, "status": "OPEN", "tag": None}]
        with self.assertLogs("core.manual_journal", level="INFO") as cm:
            with mock.patch.object(manual_journal, "round_trips", return_value=[]):
                manual_journal.ingest(FakeKite(orders), object(), "2026-12-18", force=True)
                manual_journal.ingest(FakeKite(orders), object(), "2026-12-18", force=True)
        seen = [l for l in cm.output if "Manual order seen" in l]
        self.assertEqual(len(seen), 1)
        self.assertIn("SIEMENS26DEC", seen[0])


if __name__ == "__main__":
    unittest.main()
