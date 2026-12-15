"""Promote/retire plays and the weekly review."""
import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from core import plays
from scanner import forward_log as fl
from scanner import weekly_review as wr
from tests.test_research import FakeKite, idea


def ev(rs, spread=0.0):
    return [(r, spread) for r in rs]


class Judge(unittest.TestCase):
    def test_retire_and_watch(self):
        self.assertEqual(plays.judge(ev([-0.2] * 19), 5)["status"], "testing")        # too few to retire
        self.assertEqual(plays.judge(ev([-0.2] * 20), 5)["status"], "retired")
        self.assertEqual(plays.judge(ev([0.9, -1.1] * 50), 5)["status"], "watch")      # -0.1R, not yet sure
        self.assertEqual(plays.judge(ev([1.0, -0.8] * 30), 5)["status"], "testing")    # +0.1R, noisy

    def test_promote_at_checkpoints_after_cost_stress(self):
        self.assertEqual(plays.judge(ev([0.5, -0.1] * 24 + [0.5]), 5)["status"], "testing")   # 49: no checkpoint
        p = plays.judge(ev([0.5, -0.1] * 25, 0.1), 5)
        self.assertEqual(p["status"], "promoted")
        self.assertEqual(p["next_check"], 100)
        self.assertEqual(plays.judge(ev([0.5, -0.1] * 25, 0.4), 5)["status"], "testing")     # gone at 1.5x spread
        self.assertEqual(plays.judge(ev([0.5, -0.1] * 25, 0.1), 5, slip_ratio=3.0)["status"], "testing")
        self.assertEqual(plays.judge(ev([0.6, -0.1] * 50, 0.1), 5)["status"], "scale")
        self.assertEqual(plays.judge(ev([-0.5] * 200 + [0.2] * 100), 5)["status"], "testing")  # whole record < 0

    def test_hurdle_rises_with_plays_tested(self):
        self.assertAlmostEqual(plays.hurdles(1)[0], plays.hurdles(5)[0])                 # floor of 5 plays
        self.assertAlmostEqual(plays.hurdles(10)[0], 3.02, places=2)
        self.assertAlmostEqual(plays.hurdles(20)[0], 3.23, places=2)
        self.assertGreaterEqual(plays.hurdles(1)[1], 3.0)
        x = ev([0.5, -0.1] * 25, 0.1)                                                    # t about 3.5
        self.assertEqual(plays.judge(x, 5)["status"], "promoted")
        self.assertEqual(plays.judge(x, 10 ** 6)["status"], "testing")

    def test_label(self):
        self.assertEqual(plays.label({"status": "testing", "n": 0}), "TESTING (no results yet)")
        self.assertIn("RETIRED (20 ideas, -0.20R", plays.label(plays.judge(ev([-0.2] * 20), 5)))
        self.assertIn("next check at 50 ideas, needs t ≥", plays.label(plays.judge(ev([0.3, -0.2] * 10), 5)))


class Trials(unittest.TestCase):
    def test_register_count_seed(self):
        from core import trials
        with tempfile.TemporaryDirectory() as d, mock.patch.object(trials, "FILE", Path(d) / "t.json"):
            self.assertEqual(trials.register(["A", "B"], "plays"), 2)
            self.assertEqual(trials.register("A", "plays"), 0)
            self.assertEqual(trials.count("plays"), 2)
            bt = Path(d) / "bt" / "run1"
            bt.mkdir(parents=True)
            (bt / "trades.csv").write_text("family,strategy,setup,tenor,symbol,rule,r_net\n"
                                           "levels,bull_call,break_up,weekly,NIFTY,kestrel,0.1\n"
                                           "levels,bull_call,break_up,weekly,NIFTY,kestrel,0.2\n"
                                           "levels,bull_call,break_up,weekly,NIFTY,hold,0.2\n")
            self.assertEqual(len(trials.backtest_variants(Path(d) / "bt")), 2)
            with mock.patch.object(trials, "backtest_variants", return_value=["x", "y"]):
                n = trials.seed()
            self.assertEqual(n["backtest"], 2)
            self.assertEqual(trials.summary()["research"], len(trials.RESEARCH))


class Slippage(unittest.TestCase):
    def test_entry_slippage_and_ratio(self):
        legs = [{"side": "B", "bid": 100.0, "ask": 102.0}, {"side": "S", "bid": 50.0, "ask": 51.0}]
        self.assertEqual(fl.entry_slippage(legs, [101.5, 50.0]), (1.5, 1.0))     # paid 0.5 + 0.5 vs model 1.5
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "f.db"
            self.assertIsNone(fl.record_fill("r0", date(2026, 12, 7), "p", "NIFTY", "X", legs, [0, 50.0], 50, db))
            for k in range(4):
                fl.record_fill(f"r{k}", date(2026, 12, 7), "p", "NIFTY", "X", legs, [102.0, 49.5], 50.0, db)
            s = fl.slippage_summary(db)
            self.assertEqual((s["n"], s["model"], s["actual"], s["ratio"]), (4, 1.5, 2.0, None))   # too few
            fl.record_fill("r9", date(2026, 12, 8), "p", "NIFTY", "X", legs, [102.0, 49.5], 50.0, db)
            s = fl.slippage_summary(db)
            self.assertEqual(s["ratio"], round(2.0 / 1.5, 2))
            self.assertAlmostEqual(s["extra_r"], 0.01)


class Evidence(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = Path(self.dir.name) / "f.db"
        self.snap = mock.patch.object(plays, "SNAPSHOT", Path(self.dir.name) / "s.json")
        self.snap.start()
        from core import trials
        self.tr = mock.patch.object(trials, "FILE", Path(self.dir.name) / "trials.json")
        self.tr.start()

    def tearDown(self):
        self.tr.stop()
        self.snap.stop()
        self.dir.cleanup()

    def day(self, d, price, slot="09:30", sent=True):
        fl.record(d, {"ideas": [idea()]}, "rules", {"nifty-bull_call-break_up-w6": "p"} if sent else {}, {},
                  db=self.db, slot=slot)
        fl.mark(FakeKite({"NIFTY26D1525800CE": price, "NIFTY26D1526100CE": 123.0}, 25700.0), d, db=self.db)

    def test_selected_ideas_once_per_day_sent_or_not(self):
        self.day(date(2026, 12, 7), 263.0)
        self.day(date(2026, 12, 7), 263.0, slot="11:00")                 # same idea again: counted once
        self.day(date(2026, 12, 8), 230.0, sent=False)                   # selected but not sent: still evidence
        ev = plays.evidence(self.db)
        self.assertEqual(list(ev), ["CHARTDESK·Breakout"])
        self.assertEqual(len(ev["CHARTDESK·Breakout"]), 2)
        self.assertGreater(ev["CHARTDESK·Breakout"][0][0], 0)
        self.assertLess(ev["CHARTDESK·Breakout"][1][0], 0)
        self.assertGreater(ev["CHARTDESK·Breakout"][0][1], 0)                       # spread paid, in R
        from core import trials
        self.assertEqual(trials.count("plays"), 0)
        plays.statuses(self.db)
        self.assertEqual(trials.count("plays"), 1)                                 # play registered as a trial

    def test_override_and_changes(self):
        self.day(date(2026, 12, 7), 263.0)
        with mock.patch.object(plays, "_rules", return_value={"overrides": {"LEVELS·Support": "retired"}}):
            t = plays.statuses(self.db)
        self.assertEqual(t["LEVELS·Support"]["status"], "retired")
        self.assertTrue(t["LEVELS·Support"]["override"])
        self.assertEqual(plays.changes(t), ["LEVELS·Support: NEW → RETIRED"])
        self.assertEqual(plays.changes(t), [])
        t["CHARTDESK·Breakout"]["status"] = "promoted"
        self.assertEqual(plays.changes(t), ["CHARTDESK·Breakout: TESTING → PROMOTED"])


class RetiredNotSent(unittest.TestCase):
    def test_retired_play_skipped_but_recorded(self):
        from scanner import morning_picks as mp
        from tests.test_paper import LaterRuns
        t = LaterRuns("test_schedule")
        t.setUp()
        try:
            sent = []
            table = {"LEVELS·Breakout": {"status": "retired", "n": 40, "avg_r": -0.2, "lower_r": -0.3}}
            with mock.patch.object(plays, "statuses", return_value=table), \
                    mock.patch.object(mp, "report_ideas", return_value=([{"id": "x", "symbol": "NIFTY"}], "f")), \
                    mock.patch.object(mp.tq, "evaluate_ideas", return_value=t.priced("NIFTY")):
                res = mp.run(object(), SimpleNamespace(), lambda txt, b=None, silent=False: sent.append(txt),
                             today=date(2026, 12, 7), slot="09:30")
            self.assertEqual(res["sent"], [])
            self.assertIn("play retired", res["skipped"][0][2])
            import sqlite3
            row = sqlite3.connect(Path(t.dir.name) / "f.db").execute("SELECT selected, sent, skip_reason FROM ideas").fetchone()
            self.assertEqual(row[:2], (1, 0))
            self.assertIn("play retired", row[2])
        finally:
            t.tearDown()


class Review(unittest.TestCase):
    def test_due_on_last_session_of_week(self):
        open_ = lambda d: d.weekday() < 5 and d != date(2026, 12, 25)
        done = set()
        self.assertFalse(wr.due(datetime(2026, 12, 11, 15, 44), done, open_))
        self.assertTrue(wr.due(datetime(2026, 12, 11, 15, 45), done, open_))
        self.assertFalse(wr.due(datetime(2026, 12, 11, 16, 0), done, open_))             # once
        self.assertFalse(wr.due(datetime(2026, 12, 24, 15, 50), set(), lambda d: d.weekday() < 5))
        self.assertTrue(wr.due(datetime(2026, 12, 24, 15, 50), set(), open_))             # Friday is a holiday

    def test_build(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "f.db"
            with mock.patch.object(plays, "SNAPSHOT", Path(d) / "s.json"):
                fl.record(date(2026, 12, 7), {"ideas": [idea(), idea(id="other", selected=False)]}, "rules",
                          {"nifty-bull_call-break_up-w6": "p1"}, {}, db=db, gaps={"NIFTY": 1.2},
                          days={"NIFTY": {"band": "wide", "swing_mult": 1.3, "events": []}},
                          rotation="ON:into India", blocked={"nifty-bull_call-break_up-w6": "event"})
                fl.mark(FakeKite({"NIFTY26D1525800CE": 263.0, "NIFTY26D1526100CE": 128.0}, 25750.0), date(2026, 12, 7), db=db)
                risk = SimpleNamespace(
                    _risk={"max_weekly_loss_inr": 60000, "max_monthly_loss_inr": 100000},
                    get_risk_state=lambda: {"weekly_pnl": -2000.0, "monthly_pnl": 5000.0, "drawdown_pct": 1.0},
                    discipline=lambda w, m, dd: {"size_reason": ""})
                text = wr.build(date(2026, 12, 11), risk, db=db, journal_db=Path(d) / "none.db",
                                events_log=Path(d) / "none.log", ledger=Path(d) / "none.json")
        self.assertIn("WEEKLY REVIEW · 07 Dec to 11 Dec", text)
        self.assertIn("Kestrel's own real trades closed: none.", text)
        self.assertIn("Week ₹-2,000 (limit -₹60,000)", text)
        self.assertIn("Paper trades: 1 ·", text)
        self.assertIn("By play: CHARTDESK·Breakout 1", text)
        self.assertIn("By day type: wide 1", text)
        self.assertIn("Big gap: gap 1%+ 1", text)
        self.assertIn("Rotation: with the flow 1", text)
        self.assertIn("Discipline: would be blocked 1", text)
        self.assertIn("All ideas priced: picked 1", text)
        self.assertIn("CHARTDESK·Breakout: TESTING (1 ideas", text)


if __name__ == "__main__":
    unittest.main()
