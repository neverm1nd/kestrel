"""Manual Kite trades: round trips matched from the fills, recorded once, tagged source=manual, Kestrel's own
trades left alone."""
import os
import tempfile
import unittest
from datetime import datetime

from core import manual_journal as mj
from core.trade_journal import TradeJournal
from core.models import TradeEntry


def order(sym, side, qty, price, ts, status="COMPLETE", exchange="NFO"):
    return {"tradingsymbol": sym, "exchange": exchange, "transaction_type": side, "status": status,
            "filled_quantity": qty, "average_price": price, "order_timestamp": datetime.fromisoformat(ts)}


class FakeKite:
    def __init__(self, orders):
        self._orders = orders

    def orders(self):
        return self._orders


class RoundTrips(unittest.TestCase):
    def test_entry_and_exit_of_one_contract_is_one_trade(self):
        trips = mj.round_trips([order("A", "BUY", 75, 100, "2026-12-15 10:00:00"),
                                order("A", "SELL", 75, 120, "2026-12-15 13:00:00")])
        self.assertEqual(len(trips), 1)
        self.assertEqual(len(trips[0]), 2)

    def test_two_round_trips_on_the_same_contract_are_two_trades(self):
        trips = mj.round_trips([order("A", "BUY", 75, 100, "2026-12-15 10:00:00"),
                                order("A", "SELL", 75, 120, "2026-12-15 11:00:00"),
                                order("A", "BUY", 75, 90, "2026-12-15 13:00:00"),
                                order("A", "SELL", 75, 80, "2026-12-15 14:00:00")])
        self.assertEqual(len(trips), 2)

    def test_multi_leg_spread_placed_seconds_apart_is_one_trade(self):
        trips = mj.round_trips([order("S", "SELL", 75, 60, "2026-12-15 10:00:00"),
                                order("L", "BUY", 75, 30, "2026-12-15 10:02:00"),
                                order("S", "BUY", 75, 20, "2026-12-15 14:00:00"),
                                order("L", "SELL", 75, 10, "2026-12-15 14:01:00")])
        self.assertEqual(len(trips), 1)
        self.assertEqual(len(trips[0]), 4)

    def test_position_still_open_is_not_a_round_trip(self):
        self.assertEqual(mj.round_trips([order("A", "BUY", 75, 100, "2026-12-15 10:00:00")]), [])

    def test_incomplete_orders_are_ignored(self):
        self.assertEqual(mj.round_trips([order("A", "BUY", 75, 100, "2026-12-15 10:00:00", status="CANCELLED")]), [])


class Build(unittest.TestCase):
    def test_gross_from_fills_and_net_after_charges(self):
        t = mj.build_trade([order("A", "BUY", 75, 100, "2026-12-15 10:00:00"),
                            order("A", "SELL", 75, 120, "2026-12-15 13:00:00")])
        self.assertEqual(t["pnl_gross"], 1500.0)
        self.assertGreater(t["charges"], 0)
        self.assertAlmostEqual(t["pnl_net"], round(1500.0 - t["charges"], 2), places=2)

    def test_mcx_charges_say_they_use_the_nfo_rate(self):
        t = mj.build_trade([order("GOLD", "BUY", 1, 100, "2026-12-15 10:00:00", exchange="MCX"),
                            order("GOLD", "SELL", 1, 110, "2026-12-15 11:00:00", exchange="MCX")])
        self.assertIn("NFO rate", t["notes"])

    def test_mcx_gold_mini_pnl_is_multiplied_by_the_point_value(self):
        # 1 lot of GOLDM bought at 100,000 and sold at 100,500 per 10 g: 500 points x Rs 10 per point = Rs 5,000
        t = mj.build_trade([order("GOLDM25DECFUT", "BUY", 1, 100000, "2026-12-15 10:00:00", exchange="MCX"),
                            order("GOLDM25DECFUT", "SELL", 1, 100500, "2026-12-15 11:00:00", exchange="MCX")])
        self.assertEqual(t["pnl_gross"], 5000.0)
        self.assertNotIn("not in the MCX", t["notes"])

    def test_mcx_contract_outside_the_table_is_flagged_not_guessed(self):
        t = mj.build_trade([order("ZZZ25DECFUT", "BUY", 1, 100, "2026-12-15 10:00:00", exchange="MCX"),
                            order("ZZZ25DECFUT", "SELL", 1, 110, "2026-12-15 11:00:00", exchange="MCX")])
        self.assertEqual(t["pnl_gross"], 10.0)
        self.assertIn("not in the MCX", t["notes"])

    def test_repair_recomputes_saved_mcx_rows(self):
        import tempfile, os
        from core.trade_journal import TradeJournal
        tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False); tmp.close()
        try:
            journal = TradeJournal(tmp.name)
            wrong = mj.build_trade([order("GOLDM25DECFUT", "BUY", 1, 100000, "2026-12-15 10:00:00", exchange="MCX"),
                                    order("GOLDM25DECFUT", "SELL", 1, 100500, "2026-12-15 11:00:00", exchange="MCX")])
            journal.log_trade(TradeEntry(id=wrong["key"], trade_date="2026-12-15", underlying="GOLDM", strategy=mj.STRATEGY,
                direction="neutral", status="exited", timestamp_entry=wrong["entry_ts"], timestamp_exit=wrong["exit_ts"],
                legs=[{"tradingsymbol": "GOLDM25DECFUT", "exchange": "MCX", "transaction_type": "BUY", "quantity": 1,
                       "average_price": 100000.0},
                      {"tradingsymbol": "GOLDM25DECFUT", "exchange": "MCX", "transaction_type": "SELL", "quantity": 1,
                       "average_price": 100500.0}], pnl_gross=500.0, pnl_net=400.0))
            journal.update_trade(wrong["key"], source="manual")
            self.assertEqual(mj.repair_mcx(journal), 1)
            self.assertEqual(journal.get_trade(wrong["key"])["pnl_gross"], 5000.0)
        finally:
            os.unlink(tmp.name)

    def test_key_is_stable_for_the_same_trade(self):
        g = [order("A", "BUY", 75, 100, "2026-12-15 10:00:00"), order("A", "SELL", 75, 120, "2026-12-15 13:00:00")]
        self.assertEqual(mj.build_trade(g)["key"], mj.build_trade(list(g))["key"])


class Ingest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.journal = TradeJournal(self.tmp.name)
        self.trip = [order("A", "BUY", 75, 100, "2026-12-15 10:00:00"),
                     order("A", "SELL", 75, 120, "2026-12-15 13:00:00")]

    def tearDown(self):
        os.unlink(self.tmp.name)

    def test_manual_trade_recorded_tagged_and_unclassified(self):
        ids = mj.ingest(FakeKite(self.trip), self.journal, "2026-12-15", force=True)
        self.assertEqual(len(ids), 1)
        row = self.journal.get_trade(ids[0])
        self.assertEqual(row["source"], "manual")
        self.assertEqual(row["strategy"], mj.STRATEGY)
        self.assertEqual(row["status"], "exited")
        self.assertAlmostEqual(row["pnl_gross"], 1500.0)

    def test_kestrel_tagged_orders_are_skipped(self):
        tagged = [{**o, "tag": "STS-abc"} for o in self.trip]
        self.assertEqual(mj.ingest(FakeKite(tagged), self.journal, "2026-12-15", force=True), [])

    def test_same_contract_traded_by_hand_is_still_recorded(self):
        # A Kestrel trade on NIFTY does not hide a manual NIFTY trade: only the order's tag decides.
        kestrel = [{**o, "tag": "STS-abc"} for o in self.trip]
        manual = [{**o, "order_timestamp": o["order_timestamp"].replace(hour=o["order_timestamp"].hour + 2)} for o in self.trip]
        self.assertEqual(len(mj.ingest(FakeKite(kestrel + manual), self.journal, "2026-12-15", force=True)), 1)

    def test_a_trade_keeps_its_own_day_when_synced_later(self):
        # Dec 14 fills synced on Dec 15: the trade belongs to Dec 14 (it must not count toward Dec 15's trade limit)
        ids = mj.ingest(FakeKite(self.trip), self.journal, "2026-12-15", force=True)
        self.assertEqual(self.journal.get_trade(ids[0])["trade_date"], "2026-12-15")  # entries are Dec 15 here
        old = [{**o, "order_timestamp": o["order_timestamp"].replace(day=14)} for o in self.trip]
        ids = mj.ingest(FakeKite(old), self.journal, "2026-12-15", force=True)
        self.assertEqual(self.journal.get_trade(ids[0])["trade_date"], "2026-12-14")

    def test_attaches_the_day_trend_snapshot_at_entry(self):
        from unittest import mock
        with mock.patch.object(mj.daytrend_store, "at", return_value='{"score": 0.4}'):
            ids = mj.ingest(FakeKite(self.trip), self.journal, "2026-12-15", force=True)
        self.assertEqual(self.journal.get_trade(ids[0])["daytrend_snapshot"], '{"score": 0.4}')

    def test_same_trade_is_not_recorded_twice(self):
        self.assertEqual(len(mj.ingest(FakeKite(self.trip), self.journal, "2026-12-15", force=True)), 1)
        self.assertEqual(mj.ingest(FakeKite(self.trip), self.journal, "2026-12-15", force=True), [])

    def test_read_failure_records_nothing(self):
        class Broken:
            def orders(self):
                raise RuntimeError("Kite down")
        self.assertEqual(mj.ingest(Broken(), self.journal, "2026-12-15", force=True), [])

    def test_throttle_skips_kite_within_the_interval(self):
        called = []

        class Spy(FakeKite):
            def orders(self):
                called.append(1)
                return []
        mj._last_run[0] = 1e12                  # a run just now
        mj.ingest(Spy([]), self.journal, "2026-12-15")
        self.assertEqual(called, [])
        mj._last_run[0] = 0.0

    def test_sync_manual_trades_ignores_the_throttle(self):
        mj._last_run[0] = 1e12
        ids = mj.sync_manual_trades(FakeKite(self.trip), self.journal, datetime(2026, 12, 15, 15, 35))
        self.assertEqual(len(ids), 1)
        mj._last_run[0] = 0.0


if __name__ == "__main__":
    unittest.main()
