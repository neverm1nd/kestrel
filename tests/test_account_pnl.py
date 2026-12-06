"""Whole-account P&L ledger: Kite day P&L with estimated charges, source priority, and risk sums."""
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from core import account_pnl as ap
from core import risk_manager as r


class Ledger(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "a.json"

    def tearDown(self):
        self.dir.cleanup()

    def test_charges_estimate(self):
        trades = [{"exchange": "NFO", "tradingsymbol": "NIFTY26D0926000CE", "transaction_type": "SELL",
                   "quantity": 65, "average_price": 100.0, "order_id": "1"},
                  {"exchange": "NFO", "tradingsymbol": "NIFTY26D0926000CE", "transaction_type": "BUY",
                   "quantity": 65, "average_price": 80.0, "order_id": "2"}]
        sell, buy = 6500.0, 5200.0
        expect = 2 * 20 * 1.18 + sell * 0.0015 + buy * 0.00003 + (sell + buy) * (0.0003503 + 0.000001) * 1.18
        self.assertAlmostEqual(ap.estimate_charges(trades), round(expect, 2), places=2)
        self.assertEqual(ap.estimate_charges([]), 0)

    def test_from_kite_uses_day_m2m_and_splits_mcx(self):
        net = [{"exchange": "NFO", "m2m": -1500.0, "pnl": -4000.0}, {"exchange": "MCX", "m2m": 300.0}]
        row = ap.from_kite(net, [])
        self.assertEqual((row["fo"], row["mcx"], row["gross"], row["net"]), (-1500.0, 300.0, -1200.0, -1200.0))

    def test_source_priority(self):
        self.assertTrue(ap.put("2026-12-04", {"net": -100, "source": "kite"}, self.path))
        self.assertTrue(ap.put("2026-12-04", {"net": -120, "source": "contract_note"}, self.path))
        self.assertFalse(ap.put("2026-12-04", {"net": -90, "source": "kite"}, self.path))      # never downgraded
        self.assertFalse(ap.put("2026-12-04", {"net": -90, "source": "manual"}, self.path))
        self.assertEqual(ap.load(self.path)["2026-12-04"]["net"], -120)
        self.assertEqual(ap.between("2026-12-01", "2026-12-05", self.path), {"2026-12-04": -120.0})

    def test_record_from_kite(self):
        kite = mock.Mock()
        kite.positions.return_value = {"net": [{"exchange": "NFO", "m2m": -2000.0}]}
        kite.trades.side_effect = Exception("down")
        kite.margins.return_value = {"equity": {"net": 5000000.0}, "commodity": {"net": 100000.0}}
        v = Path(self.dir.name) / "v.json"
        self.assertEqual(ap.record(kite, "2026-12-07", self.path, v)["net"], -2000.0)
        self.assertEqual(ap.account_value(v), 5100000.0)


class RiskUsesLedger(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        d = Path(self.dir.name)
        self.p = [mock.patch.object(r, "DB_PATH", d / "j.db")]
        for x in self.p:
            x.start()
        rm = r.RiskManager.__new__(r.RiskManager)
        rm._capital = 500000
        rm._risk = {}
        rm._init_db()
        rm.live_pnl_provider = lambda: -1000.0
        rm.ledger_path = d / "a.json"
        rm.value_path = d / "v.json"
        self.rm = rm

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.dir.cleanup()

    def test_week_month_drawdown_include_manual_trades(self):
        now = datetime.now()
        monday = now - timedelta(days=now.weekday())
        if monday.date() == now.date():
            self.skipTest("needs an earlier day in the same week")
        d = monday.strftime("%Y-%m-%d")
        c = sqlite3.connect(r.DB_PATH)
        c.execute("INSERT INTO trades (id, trade_date, underlying, strategy, status, pnl_net, exit_ts) "
                  "VALUES (1, ?, 'NIFTY', 'x', 'exited', -500, ?)", (d, d + "T11:00:00"))
        c.commit()
        c.close()
        self.assertEqual(self.rm._get_weekly_pnl(), -1500.0)                  # journal only, no ledger
        ap.put(d, {"net": -30000.0, "source": "kite"}, self.rm.ledger_path)  # whole account that day
        self.assertEqual(self.rm._get_weekly_pnl(), -31000.0)                 # ledger replaces the journal day
        self.assertAlmostEqual(self.rm._get_drawdown_pct(), 6.0)


class AccountDrawdown(unittest.TestCase):
    def test_measured_against_account_value(self):
        s = {"2026-11-19": 357512.0, "2026-12-04": -480093.0}            # peak, then 4.8 lakh lower
        self.assertAlmostEqual(ap.drawdown_pct(s, 5876678.0), 7.55, places=2)
        self.assertIsNone(ap.drawdown_pct(s, None))
        self.assertEqual(ap.drawdown_pct({"d": 1000.0}, 100000.0), 0.0)

    def test_risk_manager_uses_account_value(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            with mock.patch.object(r, "DB_PATH", d / "j.db"):
                rm = r.RiskManager.__new__(r.RiskManager)
                rm._capital = 500000
                rm._risk = {}
                rm._init_db()
                rm.ledger_path, rm.value_path = d / "a.json", d / "v.json"
                ap.put("2026-11-19", {"net": 100000.0, "source": "contract_note"}, rm.ledger_path)
                ap.put("2026-11-20", {"net": -300000.0, "source": "contract_note"}, rm.ledger_path)
                self.assertAlmostEqual(rm._get_drawdown_pct(), 60.0)              # no account value: vs capital
                ap.save_value(2700000.0, "2026-12-06", rm.value_path)
                self.assertAlmostEqual(rm._get_drawdown_pct(), 10.0)              # 3 lakh below a 30 lakh best


class PercentLimits(unittest.TestCase):
    def test_limits_follow_account_value_at_period_start(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            v = d / "v.json"
            ap.save_value(5000000.0, "2026-11-27", v)          # Friday before the week
            ap.save_value(4000000.0, "2026-12-01", v)          # Tuesday
            self.assertEqual(ap.base_value("2026-11-30", v), 5000000.0)      # week of 30 Nov
            self.assertEqual(ap.base_value("2026-12-02", v), 4000000.0)      # day of 2 Dec
            self.assertEqual(ap.base_value("2026-01-01", v), 5000000.0)      # nothing earlier: earliest
            with mock.patch.object(r, "DB_PATH", d / "j.db"), mock.patch.object(r, "OVERRIDE_FILE", d / "o.json"):
                rm = r.RiskManager.__new__(r.RiskManager)
                rm._risk = {"max_daily_loss_inr": 40000, "max_weekly_loss_inr": 90000, "max_monthly_loss_inr": 200000}
                rm._pct = {"daily": 1.0, "weekly": 2.0, "monthly": 4.0}
                rm.limit_basis = {}
                rm.value_path = v
                with mock.patch.object(rm, "_period_starts", return_value={
                        "daily": "2026-12-02", "weekly": "2026-11-30", "monthly": "2026-12-01"}):
                    rm.refresh_limits()
                    self.assertEqual((rm._risk["max_daily_loss_inr"], rm._risk["max_weekly_loss_inr"],
                                      rm._risk["max_monthly_loss_inr"]), (40000, 100000, 200000))
                    rm._init_db()
                    rm.live_pnl_provider = lambda: 0.0
                    rm.set_daily_loss_limit(60000)                       # set in rupees, kept as a %
                    self.assertAlmostEqual(rm._pct["daily"], 1.5)
                    ap.save_value(3000000.0, "2026-12-02", v)
                with mock.patch.object(rm, "_period_starts", return_value={
                        "daily": "2026-12-03", "weekly": "2026-11-30", "monthly": "2026-12-01"}):
                    rm.refresh_limits()
                    self.assertEqual(rm._risk["max_daily_loss_inr"], 45000)   # 1.5% of the new 30 lakh

    def test_no_value_keeps_rupee_limits(self):
        with tempfile.TemporaryDirectory() as d:
            rm = r.RiskManager.__new__(r.RiskManager)
            rm._risk = {"max_daily_loss_inr": 40000}
            rm._pct = {"daily": 1.0}
            rm.limit_basis = {}
            rm.value_path = Path(d) / "none.json"
            rm.refresh_limits()
            self.assertEqual(rm._risk["max_daily_loss_inr"], 40000)
