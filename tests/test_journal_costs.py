"""Journal costs: net P&L after estimated charges, entry and exit slippage, and the performance fields."""
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from core import charges as chg
from core import exit_refs
from core import journal_sync as js
from core.models import TradeEntry
from core.trade_journal import TradeJournal

DAY = date(2026, 12, 15)


def short_leg(price=100.0, fill=102.0, qty=75, sym="NIFTY26D1525000CE"):
    return {"tradingsymbol": sym, "exchange": "NFO", "transaction_type": "SELL", "quantity": qty,
            "price": price, "average_price": fill}


class TradeCosts(unittest.TestCase):
    def test_short_leg_entry_and_exit_slippage(self):
        # Sold at 102 against a proposal price of 100: selling above the proposal is a gain, so entry = -150.
        # Bought back at 95 against an exit reference of 97: buying below the reference is a gain, so exit = -150.
        net = {"NIFTY26D1525000CE": {"sell_value": 75 * 102, "sell_quantity": 75,
                                     "buy_value": 75 * 95, "buy_quantity": 75, "exchange": "NFO"}}
        with mock.patch.object(exit_refs, "get", return_value={"ref": 97.0, "side": "BUY"}):
            c = js.trade_costs([short_leg()], net, DAY)
        self.assertEqual(c["entry_slippage"], -150.0)
        self.assertEqual(c["exit_slippage"], -150.0)
        self.assertEqual(c["charges"], round(chg.estimate(75 * 95, 75 * 102, 1)["total"], 2))

    def test_exit_slippage_none_without_reference(self):
        net = {"NIFTY26D1525000CE": {"sell_value": 7650, "sell_quantity": 75, "buy_value": 7125,
                                     "buy_quantity": 75}}
        with mock.patch.object(exit_refs, "get", return_value=None):
            c = js.trade_costs([short_leg()], net, DAY)
        self.assertIsNone(c["exit_slippage"])

    def test_long_leg_buying_above_proposal_costs(self):
        leg = {"tradingsymbol": "NIFTY26D1525100CE", "exchange": "NFO", "transaction_type": "BUY",
               "quantity": 75, "price": 50.0, "average_price": 52.0}
        net = {"NIFTY26D1525100CE": {"buy_value": 75 * 52, "buy_quantity": 75, "sell_value": 75 * 55,
                                     "sell_quantity": 75}}
        with mock.patch.object(exit_refs, "get", return_value={"ref": 55.0, "side": "SELL"}):
            c = js.trade_costs([leg], net, DAY)
        self.assertEqual(c["entry_slippage"], 150.0)   # bought at 52 against 50: 2 x 75 cost
        self.assertEqual(c["exit_slippage"], 0.0)      # sold at the 55 reference


class ExitRefs(unittest.TestCase):
    def test_first_reference_is_kept(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(exit_refs, "FILE", Path(d) / "refs.json"):
                q1 = {"depth": {"buy": [{"price": 99}], "sell": [{"price": 101}]}}
                q2 = {"depth": {"buy": [{"price": 80}], "sell": [{"price": 90}]}}
                exit_refs.record("NFO", "X", "BUY", q1, DAY)
                exit_refs.record("NFO", "X", "BUY", q2, DAY)
                self.assertEqual(exit_refs.get("NFO", "X", DAY)["ref"], 100.0)

    def test_record_never_raises(self):
        with mock.patch.object(exit_refs, "FILE", Path("Z:/nope/refs.json")):
            exit_refs.record("NFO", "X", "BUY", {"last_price": 5}, DAY)   # must not raise


class Performance(unittest.TestCase):
    def test_fields_and_net_after_charges(self):
        with tempfile.TemporaryDirectory() as d:
            j = TradeJournal(db_path=str(Path(d) / "j.db"))
            tid = j.log_trade(TradeEntry(trade_date="2026-12-15", underlying="NIFTY", strategy="credit_spread",
                                         status="entered", timestamp_entry="2026-12-15T10:00:00"))
            j.update_trade(tid, status="exited", pnl_gross=1000, pnl_net=900, charges_inr=100,
                           entry_slippage_inr=50, exit_slippage_inr=20, max_risk_inr=5000,
                           exit_ts="2026-12-15T11:00:00")
            m = j.get_performance("all")
            self.assertEqual(m.total_pnl, 900)
            self.assertEqual(m.total_charges, 100)
            self.assertEqual(m.avg_entry_slippage_inr, 50)
            self.assertEqual(m.avg_exit_slippage_inr, 20)
            self.assertEqual(m.measured_exit_trades, 1)


if __name__ == "__main__":
    unittest.main()
