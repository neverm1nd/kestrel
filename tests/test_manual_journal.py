"""Manual Kite trades are journaled once, tagged source=manual, and Kestrel's own trades are left alone."""
import os
import tempfile
import unittest
from datetime import datetime

from core import manual_journal as mj
from core.trade_journal import TradeJournal


def order(sym, side, qty, price, ts, status="COMPLETE"):
    return {"tradingsymbol": sym, "exchange": "NFO", "transaction_type": side, "status": status,
            "filled_quantity": qty, "average_price": price, "order_timestamp": datetime.fromisoformat(ts)}


def net(sym, qty, pnl, buy, sell):
    return {"tradingsymbol": sym, "quantity": qty, "pnl": pnl, "buy_value": buy, "sell_value": sell}


class FakeKite:
    def __init__(self, orders, positions):
        self._orders, self._positions = orders, positions

    def orders(self):
        return self._orders

    def positions(self):
        return {"net": self._positions}


class Grouping(unittest.TestCase):
    def test_entry_and_exit_of_the_same_contracts_join_into_one_trade(self):
        os_ = [order("A", "BUY", 75, 100, "2026-12-15 10:00:00"),
               order("A", "SELL", 75, 120, "2026-12-15 13:00:00")]
        groups = mj.group_orders(os_)
        self.assertEqual(list(groups.keys()), [frozenset({"A"})])
        self.assertEqual(len(groups[frozenset({"A"})]), 2)

    def test_incomplete_orders_are_ignored(self):
        os_ = [order("A", "BUY", 75, 100, "2026-12-15 10:00:00", status="CANCELLED")]
        self.assertEqual(mj.group_orders(os_), {})

    def test_orders_a_long_time_apart_on_different_contracts_stay_separate(self):
        os_ = [order("A", "BUY", 75, 100, "2026-12-15 10:00:00"),
               order("B", "BUY", 35, 50, "2026-12-15 14:00:00")]
        self.assertEqual(len(mj.group_orders(os_)), 2)


class Build(unittest.TestCase):
    def test_closed_trade_has_net_pnl_after_charges(self):
        g = [order("A", "BUY", 75, 100, "2026-12-15 10:00:00"),
             order("A", "SELL", 75, 120, "2026-12-15 13:00:00")]
        t = mj.build_trade(frozenset({"A"}), g, {"A": net("A", 0, 1500.0, 7500.0, 9000.0)})
        self.assertEqual(t["pnl_gross"], 1500.0)
        self.assertGreater(t["charges"], 0)
        self.assertAlmostEqual(t["pnl_net"], 1500.0 - t["charges"], places=2)

    def test_open_position_is_not_a_closed_trade(self):
        g = [order("A", "BUY", 75, 100, "2026-12-15 10:00:00")]
        self.assertIsNone(mj.build_trade(frozenset({"A"}), g, {"A": net("A", 75, 0.0, 7500.0, 0.0)}))


class Ingest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.journal = TradeJournal(self.tmp.name)

    def tearDown(self):
        os.unlink(self.tmp.name)

    def test_manual_trade_recorded_tagged_and_unclassified(self):
        kite = FakeKite([order("A", "BUY", 75, 100, "2026-12-15 10:00:00"),
                         order("A", "SELL", 75, 120, "2026-12-15 13:00:00")],
                        [net("A", 0, 1500.0, 7500.0, 9000.0)])
        ids = mj.ingest(kite, self.journal, set(), "2026-12-15", force=True)
        self.assertEqual(len(ids), 1)
        row = self.journal.get_trade(ids[0])
        self.assertEqual(row["source"], "manual")
        self.assertEqual(row["strategy"], mj.STRATEGY)
        self.assertEqual(row["status"], "exited")
        self.assertAlmostEqual(row["pnl_gross"], 1500.0)

    def test_kestrel_trade_is_skipped(self):
        kite = FakeKite([order("A", "BUY", 75, 100, "2026-12-15 10:00:00"),
                         order("A", "SELL", 75, 120, "2026-12-15 13:00:00")],
                        [net("A", 0, 1500.0, 7500.0, 9000.0)])
        self.assertEqual(mj.ingest(kite, self.journal, {"A"}, "2026-12-15", force=True), [])

    def test_same_trade_is_not_recorded_twice(self):
        kite = FakeKite([order("A", "BUY", 75, 100, "2026-12-15 10:00:00"),
                         order("A", "SELL", 75, 120, "2026-12-15 13:00:00")],
                        [net("A", 0, 1500.0, 7500.0, 9000.0)])
        self.assertEqual(len(mj.ingest(kite, self.journal, set(), "2026-12-15", force=True)), 1)
        self.assertEqual(mj.ingest(kite, self.journal, set(), "2026-12-15", force=True), [])

    def test_read_failure_records_nothing(self):
        class Broken:
            def orders(self):
                raise RuntimeError("Kite down")
        self.assertEqual(mj.ingest(Broken(), self.journal, set(), "2026-12-15", force=True), [])

    def test_repeat_within_the_interval_skips_kite(self):
        mj._last_run[0] = 0.0
        self.assertEqual(mj.ingest(FakeKite([], []), self.journal, set(), "2026-12-15"), [])
        mj._last_run[0] = 1e12   # far in the future: a call within the window
        called = []
        class Spy(FakeKite):
            def orders(self):
                called.append(1)
                return []
        mj.ingest(Spy([], []), self.journal, set(), "2026-12-15")
        self.assertEqual(called, [])
        mj._last_run[0] = 0.0


if __name__ == "__main__":
    unittest.main()
