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


class Judge(unittest.TestCase):
    def test_thresholds(self):
        self.assertEqual(plays.judge([-0.2] * 29)["status"], "testing")          # too few to retire
        self.assertEqual(plays.judge([-0.2] * 30)["status"], "retired")
        self.assertEqual(plays.judge([0.1, 0.12] * 24)["status"], "testing")     # 48: too few to promote
        p = plays.judge([0.1, 0.12] * 25)
        self.assertEqual(p["status"], "promoted")
        self.assertGreater(p["lower_r"], 0)
        self.assertEqual(plays.judge([1.0, -0.8] * 30)["status"], "testing")      # +0.1 but too noisy
        self.assertEqual(plays.judge([-0.5] * 200 + [0.2] * 100)["status"], "promoted")   # latest 100 only

    def test_label(self):
        self.assertEqual(plays.label({"status": "testing", "n": 0}), "TESTING (no results yet)")
        self.assertIn("RETIRED (30 ideas, -0.20R", plays.label(plays.judge([-0.2] * 30)))


class Evidence(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = Path(self.dir.name) / "f.db"
        self.snap = mock.patch.object(plays, "SNAPSHOT", Path(self.dir.name) / "s.json")
        self.snap.start()

    def tearDown(self):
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
        self.assertGreater(ev["CHARTDESK·Breakout"][0], 0)
        self.assertLess(ev["CHARTDESK·Breakout"][1], 0)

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
                    mock.patch.object(mp, "report_ideas", return_value=([{"id": "x"}], "f")), \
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
                                events_log=Path(d) / "none.log")
        self.assertIn("WEEKLY REVIEW · 07 Dec to 11 Dec", text)
        self.assertIn("Real trades closed: none.", text)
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
