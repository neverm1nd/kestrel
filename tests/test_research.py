"""Costs, exit rules, the option backtester's trade engine and the forward log."""
import json
import math
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from core import costs, exit_rules
from research import option_backtest as ob
from scanner import forward_log as fl


class Costs(unittest.TestCase):
    def test_charges_add_up(self):
        # ₹10,000 bought, ₹6,000 sold, 2 orders
        fees = costs.charges(10000, 6000, 2)
        brokerage, txn, sebi = 2 * min(20, 0.0003 * 8000), 0.0003503 * 16000, 16000 * 1e-6  # 0.03% per order, under Rs 20
        expect = brokerage + 9 + txn + sebi + 0.3 + 0.18 * (brokerage + txn + sebi)   # STT 0.15% of ₹6,000 sold
        self.assertAlmostEqual(fees, expect, places=6)

    def test_round_trip_settled_has_no_exit_orders(self):
        legs = [{"side": "B"}, {"side": "S"}]
        held = costs.round_trip("NIFTY", legs, [100, 50], [80, 0], 75, settled=True)
        closed = costs.round_trip("NIFTY", legs, [100, 50], [80, 30], 75, settled=False)
        self.assertLess(held["total"], closed["total"])
        self.assertAlmostEqual(held["spread"], (0.5 + 0.25) * 75)          # entry spread only
        self.assertGreater(costs.half_spread("MIDCPNIFTY", 10), costs.half_spread("NIFTY", 10))
        self.assertEqual(costs.half_spread("NIFTY", 1), costs.TICK)        # at least a tick


def P(*pnls, spots=None, final_last=True):
    n = len(pnls)
    return [{"pnl": v, "spot": (spots[i] if spots else 100), "days_left": n - 1 - i,
             "final": final_last and i == n - 1} for i, v in enumerate(pnls)]


class ExitRules(unittest.TestCase):
    def test_hold_goes_to_expiry(self):
        self.assertEqual(exit_rules.simulate(P(-80, 50, 30), 100, 100, "hold"), (2, 30, "expiry"))

    def test_kestrel_initial_stop(self):
        self.assertEqual(exit_rules.simulate(P(-20, -55, 90), 100, 100, "kestrel"), (1, -55, "stop"))

    def test_ladder_locks_profit(self):
        # peak 72 >= 70% of max profit -> stop at 50; falls to 45 -> trail exit
        self.assertEqual(exit_rules.simulate(P(30, 72, 45, 0), 100, 100, "ladder"), (2, 45, "trail"))

    def test_invalidation_only_in_kestrel(self):
        path = P(5, 6, 7, spots=[100, 94, 95])
        self.assertEqual(exit_rules.simulate(path, 100, 100, "kestrel", invalid_below=95)[2], "invalidated")
        self.assertEqual(exit_rules.simulate(path, 100, 100, "ladder", invalid_below=95)[2], "expiry")

    def test_targets_and_time(self):
        self.assertEqual(exit_rules.simulate(P(20, 55, 10), 100, 100, "tp50"), (1, 55, "target"))
        self.assertEqual(exit_rules.simulate(P(-60, 55, 10), 100, 100, "tp50_sl50"), (0, -60, "stop"))
        self.assertEqual(exit_rules.simulate(P(1, 2, 3, 4, 5), 100, 100, "exit_2d"), (2, 3, "time"))


class Pricing(unittest.TestCase):
    def test_implied_vol_round_trip(self):
        for call in (True, False):
            p = ob.black76(25000, 25300, 20 / 365, 0.15, call)
            self.assertAlmostEqual(ob.implied_vol(p, 25000, 25300, 20 / 365, call), 0.15, places=4)
        self.assertIsNone(ob.implied_vol(0.0, 25000, 25300, 0.05, True))


class FakeMarket:
    """Two strikes, four days (entry, two marks, expiry)."""

    def __init__(self, marks, spots):
        self.days = [100, 101, 102, 103]
        self.cal = {"NIFTY": __import__("numpy").array(self.days, dtype="int32")}
        self.spot = {"NIFTY": dict(zip(self.days, spots))}
        self.marks = marks                      # {(strike, day): price}
        self.data_end = 103

    def price(self, sym, e, k, call, day):
        p = self.marks.get((k, day))
        return (p, p is not None)


class TradeEngine(unittest.TestCase):
    legs = [{"side": "B", "type": "C", "strike": 25000.0}, {"side": "S", "type": "C", "strike": 25200.0}]

    def test_bull_call_settles_at_intrinsic_after_costs(self):
        marks = {(25000.0, 100): 150, (25200.0, 100): 60, (25000.0, 101): 170, (25200.0, 101): 70,
                 (25000.0, 102): 200, (25200.0, 102): 80}
        m = FakeMarket(marks, [25000, 25050, 25100, 25300])
        rows = ob.run_trade(m, "NIFTY", 103, self.legs, 100, {"family": "t"})
        hold = next(r for r in rows if r["rule"] == "hold")
        self.assertEqual(hold["net_entry"], -90)
        self.assertEqual(hold["pnl_unit"], 110)                 # 200 wide - 90 paid
        self.assertAlmostEqual(hold["r_gross"], 110 / 90)
        self.assertLess(hold["r_net"], hold["r_gross"])
        self.assertEqual(hold["exit_reason"], "expiry")
        self.assertEqual({r["rule"] for r in rows}, set(exit_rules.RULES))

    def test_needs_traded_legs_and_clamps_bad_marks(self):
        m = FakeMarket({(25000.0, 100): 150}, [25000] * 4)
        self.assertIsNone(ob.run_trade(m, "NIFTY", 103, self.legs, 100, {}))
        marks = {(25000.0, 100): 150, (25200.0, 100): 60, (25000.0, 101): 10, (25200.0, 101): 400,
                 (25000.0, 102): 150, (25200.0, 102): 60}
        m = FakeMarket(marks, [25000, 25000, 25000, 25100])
        rows = ob.run_trade(m, "NIFTY", 103, self.legs, 100, {})
        k = next(r for r in rows if r["rule"] == "kestrel")
        self.assertEqual((k["pnl_unit"], k["exit_reason"], k["clamped_marks"]), (-90, "stop", 1))

    def test_sample_split_and_bootstrap(self):
        self.assertEqual(ob.sample_of(date(2024, 8, 29)), "in_sample")
        self.assertEqual(ob.sample_of(date(2024, 10, 1)), "embargo")
        self.assertEqual(ob.sample_of(date(2025, 1, 2)), "holdout")
        import numpy as np
        lo, hi = ob.boot_ci(np.array([1.0] * 10), np.array(list("aabbccddee")))
        self.assertEqual((lo, hi), (1.0, 1.0))


def idea(**kw):
    legs = [{"side": "B", "type": "C", "strike": 25800.0, "tradingsymbol": "NIFTY26D1525800CE", "exchange": "NFO",
             "price": 243.0, "bid": 240.0, "ask": 246.0},
            {"side": "S", "type": "C", "strike": 26100.0, "tradingsymbol": "NIFTY26D1526100CE", "exchange": "NFO",
             "price": 123.0, "bid": 122.0, "ask": 124.0}]
    base = {"id": "nifty-bull_call-break_up-w6", "symbol": "NIFTY", "expiry": "2026-12-15", "setup": "break_up",
            "strategy": "Bull call spread", "direction": "bullish", "legs": legs, "spot": 25699.0, "lot": 65,
            "net": -120.0, "max_profit": 180.0, "max_loss": 120.0, "pop": 40.0, "ev": 5.0, "ev_net": 2.0,
            "score": 0.017, "pop_market": 41.0, "edge": {"grade": "unproven"}, "vol": {"iv_rv": 0.95},
            "selected": True, "invalid_below": 25500.0, "invalid_above": None}
    base.update(kw)
    return base


class FakeKite:
    def __init__(self, prices, spot):
        self.prices, self.spot = prices, spot

    def quote(self, keys):
        out = {}
        for k in keys:
            if k == "NSE:NIFTY 50":
                out[k] = {"last_price": self.spot}
            elif k.split(":")[1] in self.prices:
                p = self.prices[k.split(":")[1]]
                out[k] = {"last_price": p, "depth": {"buy": [{"price": p - 1}], "sell": [{"price": p + 1}]}}
        return out


class ForwardLog(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = Path(self.dir.name) / "f.db"

    def tearDown(self):
        self.dir.cleanup()

    def test_record_mark_settle_report(self):
        priced = {"ideas": [idea(), idea(id="x-bear", selected=False, skip_reason="EV not positive", score=-0.05),
                            {"symbol": "TCS", "error": "contract not found"}]}
        n = fl.record(date(2026, 12, 7), priced, "rules", {"nifty-bull_call-break_up-w6": "pp1"}, {}, db=self.db)
        self.assertEqual(n, 2)
        fl.mark_taken("pp1", db=self.db)
        # the same idea next day is stored but not counted again
        fl.record(date(2026, 12, 8), {"ideas": [idea()]}, "rules", {}, {}, db=self.db)
        s = fl.stats(self.db)
        self.assertEqual((s["ideas"], s["open"], s["days"], s["days_sent"]), (2, 2, 2, 1))

        kite = FakeKite({"NIFTY26D1525800CE": 300.0, "NIFTY26D1526100CE": 150.0}, 25900.0)
        self.assertEqual(fl.mark(kite, date(2026, 12, 9), db=self.db), 3)
        self.assertEqual(fl.mark(kite, date(2026, 12, 9), db=self.db), 0)          # once a day

        with mock.patch.object(fl, "official_close", return_value=26200.0):
            self.assertEqual(fl.settle(date(2026, 12, 15), 15 * 60, db=self.db), 0)   # expiry day, before 20:30
            self.assertEqual(fl.settle(date(2026, 12, 15), 21 * 60, db=self.db), 3)
        s = fl.stats(self.db)
        self.assertEqual(s["settled"], 2)
        self.assertEqual(s["all"]["win_pct"], 100.0)                 # 300 wide - 120 paid = +180 at expiry
        self.assertEqual(s["taken"]["n"], 1)
        r_hold = s["selected"]["r_hold"]
        self.assertLess(r_hold, 1.5)                                 # 180/120 before costs
        self.assertGreater(r_hold, 1.4)
        text = fl.report_text(self.db)
        self.assertIn("Approved by you: 1", text)
        self.assertIn("too few to conclude", text)

    def test_settles_from_expiry_spot_when_no_close(self):
        fl.record(date(2026, 12, 14), {"ideas": [idea()]}, "rules", {}, {}, db=self.db)
        kite = FakeKite({"NIFTY26D1525800CE": 100.0, "NIFTY26D1526100CE": 5.0}, 25850.0)
        fl.mark(kite, date(2026, 12, 15), db=self.db)
        with mock.patch.object(fl, "official_close", return_value=None):
            self.assertEqual(fl.settle(date(2026, 12, 16), db=self.db), 0)          # waits for the close
            self.assertEqual(fl.settle(date(2026, 12, 18), db=self.db), 1)          # then uses the 15:25 spot
        import sqlite3
        con = sqlite3.connect(self.db)
        pnl, spot = con.execute("SELECT pnl_hold, settle_spot FROM ideas").fetchone()
        self.assertEqual((pnl, spot), (-70.0, 25850.0))              # 50 intrinsic - 120 paid

    def test_kestrel_exit_replayed_on_marks(self):
        fl.record(date(2026, 12, 7), {"ideas": [idea()]}, "rules", {}, {}, db=self.db)
        fl.mark(FakeKite({"NIFTY26D1525800CE": 160.0, "NIFTY26D1526100CE": 100.0}, 25600.0), date(2026, 12, 8), db=self.db)
        with mock.patch.object(fl, "official_close", return_value=26200.0):
            fl.settle(date(2026, 12, 16), db=self.db)
        import sqlite3
        con = sqlite3.connect(self.db)
        hold, kes, why = con.execute("SELECT pnl_hold, pnl_kestrel, exit_kestrel FROM ideas").fetchone()
        self.assertEqual((hold, kes, why), (180.0, -60.0, "stop"))   # value 60 - 120 paid = -60 = half max loss

    def test_same_day_mis_result(self):
        fl.record(date(2026, 12, 7), {"ideas": [idea()]}, "rules", {}, {}, db=self.db)
        fl.mark(FakeKite({"NIFTY26D1525800CE": 263.0, "NIFTY26D1526100CE": 128.0}, 25750.0), date(2026, 12, 7), db=self.db)
        with mock.patch.object(fl, "official_close", return_value=26200.0):
            fl.settle(date(2026, 12, 16), db=self.db)
        import sqlite3
        pnl_eod, cost_eod = sqlite3.connect(self.db).execute("SELECT pnl_eod, cost_eod FROM ideas").fetchone()
        self.assertEqual(pnl_eod, 15.0)                              # -120 + 263 - 128
        self.assertGreater(cost_eod, 4 * 65)                         # spread in and out + charges
        self.assertIn("closed same day (MIS)", fl.report_text(self.db))

    def test_tick_marks_once_and_settles_in_evening(self):
        done = set()
        with mock.patch.object(fl, "mark", return_value=0) as mk, mock.patch.object(fl, "settle", return_value=0) as st, \
                mock.patch("scanner.trade_quality.is_trading_day", return_value=True):
            fl.tick(object(), datetime(2026, 12, 7, 15, 9), done, db=self.db)           # too early
            fl.tick(object(), datetime(2026, 12, 7, 15, 12), done, db=self.db)
            fl.tick(object(), datetime(2026, 12, 7, 15, 13), done, db=self.db)
            fl.tick(object(), datetime(2026, 12, 7, 20, 31), done, db=self.db)
            fl.tick(None, datetime(2026, 12, 8, 15, 12), done, db=self.db)          # not logged in: no mark
        self.assertEqual((mk.call_count, st.call_count), (1, 1))


class PicksWriteForwardLog(unittest.TestCase):
    def test_run_records_every_priced_idea(self):
        from scanner import morning_picks as mp
        with tempfile.TemporaryDirectory() as d, mock.patch.object(fl, "DB_FILE", Path(d) / "f.db"), \
                mock.patch.object(mp, "META_FILE", Path(d) / "meta.json"):
            priced = {"ideas": [idea(selected=False, skip_reason="EV not positive")]}
            with mock.patch.object(mp, "report_ideas", return_value=([{"id": "x", "symbol": "NIFTY"}], "f")), \
                    mock.patch.object(mp.tq, "evaluate_ideas", return_value=priced):
                mp.run(object(), SimpleNamespace(), lambda t, b=None: None, today=date(2026, 12, 7), force=True)
            s = fl.stats()
            self.assertEqual((s["ideas"], s["days"], s["days_sent"]), (1, 1, 0))


if __name__ == "__main__":
    unittest.main()
