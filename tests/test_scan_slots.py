"""Engine scans run at fixed IST slots, and a duplicate open exposure blocks a new proposal."""
import unittest
from datetime import datetime
from unittest import mock

from scanner import telegram_ops as tg
from scanner.options_chain import IST


def at(h, m):
    return datetime(2026, 12, 14, h, m, tzinfo=IST)


class SlotTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch("scanner.trade_quality.is_trading_day", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_slots(self):
        self.assertEqual(tg.engine_slot_due(at(9, 26)), "09:25")
        self.assertEqual(tg.engine_slot_due(at(10, 30)), "10:30")
        self.assertEqual(tg.engine_slot_due(at(12, 2)), "12:00")
        self.assertEqual(tg.engine_slot_due(at(13, 31)), "13:30")
        self.assertEqual(tg.engine_slot_due(at(14, 30)), "14:30")
        self.assertIsNone(tg.engine_slot_due(at(13, 0)))

    def test_outside_slot_windows(self):
        self.assertIsNone(tg.engine_slot_due(at(9, 31)))
        self.assertIsNone(tg.engine_slot_due(at(11, 0)))
        self.assertIsNone(tg.engine_slot_due(at(14, 36)))

    def test_non_trading_day(self):
        with mock.patch("scanner.trade_quality.is_trading_day", return_value=False):
            self.assertIsNone(tg.engine_slot_due(at(10, 30)))


class DuplicateTests(unittest.TestCase):
    def setUp(self):
        self.today = "2026-12-14"    # matches the pinned clock in this module
        self.journal = mock.Mock()
        self.journal.get_open_trades.return_value = []
        tg._ctx["journal"] = self.journal
        patcher = mock.patch("scanner.telegram_ops.now_ist", return_value=at(10, 30))
        patcher.start()
        self.addCleanup(patcher.stop)

    def om(self, proposals):
        m = mock.Mock()
        m.get_proposals.return_value = proposals
        return m

    def test_no_exposure(self):
        self.assertIsNone(tg.open_exposure(self.om([]), "NIFTY"))

    def test_pending_today_blocks_same_underlying_only(self):
        props = [{"proposal_id": "P1", "underlying": "NIFTY", "status": "pending",
                  "timestamp": self.today + "T09:25:00"}]
        self.assertIn("P1", tg.open_exposure(self.om(props), "NIFTY"))
        self.assertIsNone(tg.open_exposure(self.om(props), "BANKNIFTY"))

    def test_old_unapproved_proposal_does_not_block(self):
        props = [{"proposal_id": "P0", "underlying": "NIFTY", "status": "pending",
                  "timestamp": "2026-12-01T09:25:00"}]
        self.assertIsNone(tg.open_exposure(self.om(props), "NIFTY"))

    def test_rejected_does_not_block(self):
        props = [{"proposal_id": "P2", "underlying": "NIFTY", "status": "rejected",
                  "timestamp": self.today + "T09:25:00"}]
        self.assertIsNone(tg.open_exposure(self.om(props), "NIFTY"))

    def test_open_journal_trade_blocks(self):
        self.journal.get_open_trades.return_value = [{"id": "abc123", "underlying": "NIFTY"}]
        self.assertIn("abc123", tg.open_exposure(self.om([]), "NIFTY"))


if __name__ == "__main__":
    unittest.main()
