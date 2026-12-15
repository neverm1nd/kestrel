"""Discipline rules: cooldown after losses, drawdown pause and half size, event days, paper tags."""
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from core import risk_manager as r


class Discipline(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        d = Path(self.dir.name)
        self.db = d / "j.db"
        self.patches = [mock.patch.object(r, "DB_PATH", self.db), mock.patch.object(r, "PAUSE_FILE", d / "p.json"),
                        mock.patch.object(r, "LOCK_LOG", d / "l.log"), mock.patch.object(r, "LOCK_FILE", d / "lock.json"),
                        mock.patch("core.events.events_for", return_value=[])]
        for p in self.patches:
            p.start()
        rm = r.RiskManager.__new__(r.RiskManager)
        rm._capital = 500000
        rm._risk = {"max_weekly_loss_inr": 60000, "max_monthly_loss_inr": 100000, "cooldown_after_losses": 2,
                    "drawdown_pause_days": 3}
        rm._init_db()
        rm.live_pnl_provider = lambda: 0.0
        rm.ledger_path = d / "ledger.json"
        rm.value_path = d / "value.json"
        self.rm = rm
        self.n = 0

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.dir.cleanup()

    def add(self, pnl, when):
        self.n += 1
        c = sqlite3.connect(self.db)
        c.execute("INSERT INTO trades (id, trade_date, underlying, strategy, status, pnl_net, exit_ts) "
                  "VALUES (?, ?, 'NIFTY', 'x', 'exited', ?, ?)", (f"t{self.n}", when[:10], pnl, when))
        c.commit(); c.close()

    def today(self, hhmm):
        return datetime.now().strftime(f"%Y-%m-%dT{hhmm}")

    def test_cooldown_after_two_losses_in_a_row_today(self):
        self.add(-3000, self.today("10:00"))
        self.assertNotIn("cooldown", self.rm.discipline()["blocks"])
        self.add(-2000, self.today("11:00"))
        d = self.rm.discipline()
        self.assertIn("cooldown", d["blocks"])
        self.assertEqual(d["loss_streak"], 2)
        self.add(1500, self.today("12:00"))                       # a win ends the streak
        self.assertNotIn("cooldown", self.rm.discipline()["blocks"])

    def test_yesterdays_losses_do_not_count(self):
        y = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%dT1")
        self.add(-1000, y + "0:00")
        self.add(-1000, y + "1:00")
        self.assertNotIn("cooldown", self.rm.discipline()["blocks"])

    def test_drawdown_pause_once_per_drawdown(self):
        d = self.rm.discipline(weekly=0, monthly=0, dd=12.0)
        self.assertIn("drawdown_pause", d["blocks"])
        until = date.fromisoformat(d["blocks"]["drawdown_pause"].split("until ")[1].rstrip("."))
        self.assertGreaterEqual((until - date.today()).days, 3)
        with mock.patch.object(self.rm, "_today", return_value=until.isoformat()):
            self.assertNotIn("drawdown_pause", self.rm.discipline(0, 0, 12.0)["blocks"])   # pause over, same drawdown
        self.rm.discipline(0, 0, 4.0)                                                     # recovered: reset
        self.assertFalse(r.PAUSE_FILE.exists())
        self.assertIn("drawdown_pause", self.rm.discipline(0, 0, 11.0)["blocks"])          # a new drawdown

    def test_half_size_with_tighter_levels(self):
        self.rm._risk["drawdown_levels_pct"] = {"pause": 8, "half": 12, "stop": 15}
        self.assertEqual(self.rm.discipline(0, 0, 8.0)["size_factor"], 1.0)
        self.assertEqual(self.rm.discipline(0, 0, 10.0)["size_factor"], 0.75)
        self.assertEqual(self.rm.discipline(0, 0, 12.0)["size_factor"], 0.5)
        self.assertEqual(self.rm.discipline(0, 0, 14.5)["size_factor"], 0.25)
        self.assertIn("drawdown_pause", self.rm.discipline(0, 0, 8.5)["blocks"])

    def test_half_size(self):
        self.assertEqual(self.rm.discipline(0, 0, 10.0)["size_factor"], 1.0)
        self.assertEqual(self.rm.discipline(0, 0, 11.0)["size_factor"], 0.9)          # smooth from 10%
        self.assertEqual(self.rm.discipline(0, 0, 15.0)["size_factor"], 0.5)
        self.assertEqual(self.rm.discipline(0, 0, 19.5)["size_factor"], 0.25)         # floor near the stop
        self.assertEqual(self.rm.discipline(-30000, 0, 16.0)["size_factor"], 0.4)     # the smaller one wins
        self.assertEqual(self.rm.discipline(-30000, 0, 0)["size_factor"], 0.5)         # half the weekly limit
        self.assertEqual(self.rm.discipline(-29999, -49999, 0)["size_factor"], 1.0)
        with mock.patch.object(self.rm, "discipline", return_value={"size_factor": 0.5, "size_reason": "half size: x"}):
            self.assertEqual(self.rm.sized_lots(2), (1, "half size: x"))
            self.assertEqual(self.rm.sized_lots(1)[0], 0)

    def test_budget_day_blocks(self):
        with mock.patch("core.events.events_for", return_value=["budget", "fomc"]):
            d = self.rm.discipline(0, 0, 0)
        self.assertIn("Union Budget", d["blocks"]["event"])

    def test_can_trade_reports_discipline(self):
        self.rm._risk.update({"max_daily_loss_inr": 40000, "max_trades_per_day": 9, "max_open_positions": 9,
                              "entry_after": "09:30"})
        self.add(-1000, self.today("10:00"))
        self.add(-1000, self.today("10:30"))
        res = self.rm.can_trade()
        self.assertFalse(res["allowed"])
        self.assertIn("Cooldown after losses", [c["rule"] for c in res["checks"]])


class PlaceForRealSize(unittest.TestCase):
    def test_one_lot_cannot_be_halved(self):
        from scanner import morning_picks as mp
        from tests.test_paper import PlaceForReal
        t = PlaceForReal("test_places_at_live_prices_once")
        t.setUp()
        try:
            t.om._risk = SimpleNamespace(discipline=lambda: {"size_factor": 0.01,
                                                             "size_reason": "risk cut to 1%: 16.0% drawdown"})
            from tests.test_research import FakeKite
            res, ap = t.place(FakeKite({"NIFTY26D1525800CE": 245.0, "NIFTY26D1526100CE": 123.0}, 25700.0))
            self.assertFalse(res["ok"])
            self.assertIn("16.0% drawdown", res["message"])
            self.assertIn("Only narrower spreads", res["message"])
            ap.assert_not_called()
        finally:
            t.tearDown()


class PaperTags(unittest.TestCase):
    def test_paper_pick_tagged_and_logged(self):
        from tests.test_paper import LaterRuns
        from scanner import morning_picks as mp
        t = LaterRuns("test_schedule")
        t.setUp()
        try:
            sent = []
            om = SimpleNamespace(_risk=SimpleNamespace(discipline=lambda: {
                "blocks": {"event": "Union Budget today: such days swing 2-6x normal. Standing aside."},
                "size_factor": 1.0}))
            with mock.patch.object(mp, "report_ideas", return_value=([{"id": "x", "symbol": "NIFTY"}], "f")), \
                    mock.patch.object(mp.tq, "evaluate_ideas", return_value=t.priced("NIFTY")):
                mp.run(object(), om, lambda txt, b=None, silent=False: sent.append(txt), today=date(2026, 12, 7), slot="09:30")
            self.assertIn("FOR REAL THIS WOULD BE BLOCKED (Union Budget today", sent[0])
            con = sqlite3.connect(Path(t.dir.name) / "f.db")
            self.assertEqual(con.execute("SELECT blocked_by FROM ideas WHERE sent=1").fetchone()[0], "event")
        finally:
            t.tearDown()

    def test_direction_cap_tag(self):
        from tests.test_paper import LaterRuns, PLAN
        from scanner import morning_picks as mp
        t = LaterRuns("test_schedule")
        t.setUp()
        try:
            plan = {**PLAN, "risk": {**PLAN["risk"], "max_open_positions": 3, "max_same_direction_positions": 1},
                    "automation": {"picks_mode": "paper"}}
            sent = []
            with mock.patch.object(mp.tq, "load_plan", return_value=plan), \
                    mock.patch.object(mp, "report_ideas", return_value=([{"id": "x", "symbol": "NIFTY"}], "f")), \
                    mock.patch.object(mp.tq, "evaluate_ideas", return_value=t.priced("NIFTY", "BANKNIFTY")):
                mp.run(object(), SimpleNamespace(), lambda txt, b=None, silent=False: sent.append(txt),
                       today=date(2026, 12, 7), slot="09:30")
            self.assertEqual(len(sent), 2)
            self.assertNotIn("WOULD BE BLOCKED", sent[0])
            self.assertIn("WOULD BE BLOCKED (direction cap)", sent[1])
        finally:
            t.tearDown()


if __name__ == "__main__":
    unittest.main()


class WidthIsSize(unittest.TestCase):
    def test_budget_factor_turns_wide_spreads_to_zero_lots(self):
        from scanner import trade_quality as tq
        plan = {"account": {"capital_allocated": 1000000},
                "risk": {"max_risk_per_trade_inr": 10000, "max_risk_per_trade_pct": 5, "max_lots_per_position": 1}}
        self.assertEqual(tq.size_position(120, 65, plan)["lots"], 1)                  # ₹7,800 a lot: fits
        half = tq.size_position(120, 65, plan, factor=0.5)
        self.assertEqual((half["lots"], half["budget_inr"]), (0, 5000))                # too wide at half budget
        self.assertEqual(tq.size_position(60, 65, plan, factor=0.5)["lots"], 1)       # the narrow variant fits

    def test_run_prices_with_the_discipline_factor(self):
        from tests.test_paper import LaterRuns
        from scanner import morning_picks as mp
        t = LaterRuns("test_schedule")
        t.setUp()
        try:
            om = SimpleNamespace(_risk=SimpleNamespace(discipline=lambda: {"blocks": {}, "size_factor": 0.5,
                                                                            "size_reason": "x"}))
            with mock.patch.object(mp, "report_ideas", return_value=([{"id": "x", "symbol": "NIFTY"}], "f")), \
                    mock.patch.object(mp.tq, "evaluate_ideas", return_value=t.priced("NIFTY")) as ev:
                mp.run(object(), om, lambda txt, b=None, silent=False: None, today=date(2026, 12, 7), slot="09:30")
            self.assertEqual(ev.call_args.kwargs.get("budget_factor"), 0.5)
        finally:
            t.tearDown()


class DrawdownLevels(unittest.TestCase):
    def test_configured_levels(self):
        rm = r.RiskManager.__new__(r.RiskManager)
        rm._risk = {"drawdown_levels_pct": {"pause": 8, "half": 12, "stop": 15}}
        self.assertEqual(rm._dd_levels(), (8.0, 12.0, 15.0))
        rm._risk = {}
        self.assertEqual(rm._dd_levels(), (10.0, 15.0, 20.0))
