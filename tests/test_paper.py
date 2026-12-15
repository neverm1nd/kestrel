"""Paper picks: "Place for real" from Telegram, and the end-of-day paper report."""
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from scanner import forward_log as fl
from scanner import morning_picks as mp
from tests.test_research import FakeKite, idea

PAPER = {"day": "2026-12-07", "lots": 1, "max_loss": 120.0,
         "idea": {"id": "nifty-bull_call-break_up-w6", "symbol": "NIFTY", "expiry": "2026-12-15",
                  "strategy": "Bull call spread", "setup": "break_up", "direction": "bullish", "lot": 65,
                  "spot": 25699.0, "thesis": "t", "invalidation": "close below 25,500", "invalid_below": 25500.0,
                  "invalid_above": None,
                  "legs": [{"side": "B", "type": "C", "strike": 25800.0, "tradingsymbol": "NIFTY26D1525800CE",
                            "exchange": "NFO"},
                           {"side": "S", "type": "C", "strike": 26100.0, "tradingsymbol": "NIFTY26D1526100CE",
                            "exchange": "NFO"}]}}
PLAN = {"account": {"capital_allocated": 500000}, "risk": {"max_risk_per_trade_pct": 5,
        "max_risk_per_trade_inr": 50000, "max_lots_per_position": 2}, "regimes": {}}


class PlaceForReal(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        d = Path(self.dir.name)
        self.patches = [mock.patch.object(mp, "PAPER_FILE", d / "paper.json"),
                        mock.patch.object(mp, "META_FILE", d / "meta.json"),
                        mock.patch.object(fl, "DB_FILE", d / "f.db"),
                        mock.patch.object(mp.tq, "load_plan", return_value=PLAN)]
        for p in self.patches:
            p.start()
        mp._save_paper({"paper-20261207-1": dict(PAPER)})
        self.made = []

        def create_proposal(**kw):
            self.made.append(kw)
            return SimpleNamespace(proposal_id="real1", status=SimpleNamespace(value="pending"), error="")

        self.om = SimpleNamespace(create_proposal=create_proposal)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        mp._meta.clear()
        self.dir.cleanup()

    def place(self, kite, when=datetime(2026, 12, 7, 10, 0), ok=True):
        with mock.patch("scanner.approval.approve", return_value={"ok": ok, "message": "Placed real1: 2 order(s)."}) as ap:
            res = mp.place_real(kite, self.om, "paper-20261207-1", when)
        return res, ap

    def test_places_at_live_prices_once(self):
        kite = FakeKite({"NIFTY26D1525800CE": 245.0, "NIFTY26D1526100CE": 123.0}, 25700.0)
        res, ap = self.place(kite)
        self.assertTrue(res["ok"])
        ap.assert_called_once()
        legs = self.made[0]["legs"]
        self.assertEqual([(l["transaction_type"], l["price"]) for l in legs], [("BUY", 246.0), ("SELL", 122.0)])
        self.assertEqual(self.made[0]["num_lots"], 1)
        self.assertIn("REAL TRADE from paper-20261207-1", res["message"])
        self.assertEqual(mp._load_paper()["paper-20261207-1"]["real_pid"], "real1")
        self.assertIn("real1", mp._meta)                                    # trailing stop data kept
        again, _ = self.place(kite)
        self.assertFalse(again["ok"])
        self.assertIn("already placed", again["message"])

    def test_refuses_when_prices_moved(self):
        kite = FakeKite({"NIFTY26D1525800CE": 270.0, "NIFTY26D1526100CE": 123.0}, 25700.0)   # debit 149 vs 120
        res, ap = self.place(kite)
        self.assertFalse(res["ok"])
        self.assertIn("Prices moved", res["message"])
        ap.assert_not_called()
        self.assertEqual(self.made, [])

    def test_time_and_day_limits(self):
        kite = FakeKite({"NIFTY26D1525800CE": 245.0, "NIFTY26D1526100CE": 123.0}, 25700.0)
        self.assertIn("accepted 9:15–14:45", self.place(kite, datetime(2026, 12, 7, 14, 45))[0]["message"])
        self.assertIn("only today's", self.place(kite, datetime(2026, 12, 8, 10, 0))[0]["message"])
        self.assertIn("not connected", self.place(None)[0]["message"])
        self.assertIn("not found", mp.place_real(kite, self.om, "paper-x", datetime(2026, 12, 7, 10, 0))["message"])

    def test_failed_placement_can_be_retried(self):
        kite = FakeKite({"NIFTY26D1525800CE": 245.0, "NIFTY26D1526100CE": 123.0}, 25700.0)
        res, _ = self.place(kite, ok=False)
        self.assertFalse(res["ok"])
        self.assertNotIn("real_pid", mp._load_paper()["paper-20261207-1"])


class Names(unittest.TestCase):
    def test_play_names(self):
        n = mp.play_name
        self.assertEqual(n({"source": "rules", "setup": "break_up"}), "LEVELS·Breakout")
        self.assertEqual(n({"source": "rules", "setup": "break_down", "direction": "bearish"}), "LEVELS·Breakdown")
        self.assertEqual(n({"source": "rules", "setup": "break_down", "direction": "bullish"}), "LEVELS·Fade")
        self.assertEqual(n({"source": "rules", "setup": "retest_up"}), "LEVELS·Support")
        self.assertEqual(n({"source": "rules", "setup": "near_resistance"}), "LEVELS·Resistance")
        self.assertEqual(n({"source": "report", "setup": None, "strategy": "Iron condor"}), "CHARTDESK")


class LaterRuns(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        d = Path(self.dir.name)
        self.patches = [mock.patch.object(mp, "PAPER_FILE", d / "paper.json"),
                        mock.patch.object(mp, "META_FILE", d / "meta.json"),
                        mock.patch.object(fl, "DB_FILE", d / "f.db"),
                        mock.patch.object(mp.tq, "load_plan", return_value={**PLAN, "risk": {
                            **PLAN["risk"], "max_open_positions": 2},
                            "automation": {"picks_mode": "paper", "picks_times": ["09:30", "11:00", "13:00"]}})]
        for p in self.patches:
            p.start()
        mp._slots_done.clear()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        mp._slots_done.clear()
        self.dir.cleanup()

    def priced(self, *syms):
        out = []
        for s in syms:
            i = idea(id=f"{s.lower()}-x", symbol=s, source="rules")
            i["legs"] = [{**l, "source": "mid", "tradingsymbol": l["tradingsymbol"].replace("NIFTY", s)} for l in i["legs"]]
            i["size"] = {"lots": 1}
            out.append(i)
        return {"ideas": out}

    def run_at(self, slot, *syms):
        sent = []
        with mock.patch.object(mp, "report_ideas", return_value=([{"id": "x", "symbol": "NIFTY"}], "f")), \
                mock.patch.object(mp.tq, "evaluate_ideas", return_value=self.priced(*syms)):
            res = mp.run(object(), SimpleNamespace(), lambda t, b=None, silent=False: sent.append(t),
                         today=date(2026, 12, 7), slot=slot)
        return res, sent

    def test_schedule(self):
        with mock.patch("scanner.trade_quality.is_trading_day", return_value=True):
            self.assertTrue(mp.due(datetime(2026, 12, 7, 9, 30)))
            self.assertTrue(mp.due(datetime(2026, 12, 7, 11, 10)))
            self.assertTrue(mp.due(datetime(2026, 12, 7, 13, 0)))
            self.assertFalse(mp.due(datetime(2026, 12, 7, 10, 0)))
            self.assertFalse(mp.due(datetime(2026, 12, 7, 14, 0)))

    def test_later_run_adds_new_symbols_up_to_the_cap(self):
        res, sent = self.run_at("09:30", "NIFTY")
        self.assertEqual(res["sent"], ["paper-20261207-1"])
        res, sent = self.run_at("11:00", "NIFTY", "BANKNIFTY", "FINNIFTY")
        self.assertEqual(res["sent"], ["paper-20261207-2"])                  # NIFTY already, then the cap of 2
        self.assertIn("BANKNIFTY", sent[0])
        reasons = {s: r for s, _, r in res["skipped"]}
        self.assertEqual(reasons["NIFTY"], "already paper-traded today")
        self.assertEqual(reasons["FINNIFTY"], "daily cap of paper trades reached")
        res, sent = self.run_at("11:00", "MIDCPNIFTY")
        self.assertEqual(res.get("slot"), "11:00")                            # same slot again: not rerun
        self.assertEqual(sent, [])
        res, sent = self.run_at("13:00", "MIDCPNIFTY")
        self.assertEqual((res["sent"], sent), ([], []))                       # nothing new: no message
        import sqlite3
        con = sqlite3.connect(Path(self.dir.name) / "f.db")
        self.assertEqual(con.execute("SELECT COUNT(*) FROM pick_runs").fetchone()[0], 3)
        self.assertEqual(sorted(r[0] for r in con.execute("SELECT play FROM ideas WHERE sent=1")),
                         ["LEVELS·Breakout", "LEVELS·Breakout"])


class DayReport(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = Path(self.dir.name) / "f.db"

    def tearDown(self):
        self.dir.cleanup()

    def test_report_after_square_off(self):
        priced = {"ideas": [idea(), idea(id="other", selected=False, skip_reason="EV not positive")]}
        fl.record(date(2026, 12, 7), priced, "rules", {"nifty-bull_call-break_up-w6": "paper-20261207-1"}, {}, db=self.db)
        fl.mark(FakeKite({"NIFTY26D1525800CE": 263.0, "NIFTY26D1526100CE": 128.0}, 25750.0), date(2026, 12, 7), db=self.db)
        done = set()
        with mock.patch("scanner.trade_quality.is_trading_day", return_value=True):
            self.assertIsNone(fl.tick(None, datetime(2026, 12, 7, 15, 15), done, db=self.db))
            text = fl.tick(None, datetime(2026, 12, 7, 15, 16), done, db=self.db)
            self.assertIsNone(fl.tick(None, datetime(2026, 12, 7, 15, 17), done, db=self.db))     # once a day
        self.assertIn("END OF DAY", text)
        self.assertIn("WIN  CHARTDESK·Breakout · NIFTY Bull call spread (09:30)", text)   # +15/unit x 65 before costs
        self.assertIn("All 2 ideas priced today", text)
        self.assertIn("Since the start: 1 paper trades", text)
        self.assertIn("CHARTDESK·Breakout: 1 trades", text)

    def test_no_report_without_a_run_and_says_when_not_valued(self):
        self.assertIsNone(fl.day_report(date(2026, 12, 7), db=self.db))
        fl.record(date(2026, 12, 7), {"ideas": [idea()]}, "rules", {"nifty-bull_call-break_up-w6": "p"}, {}, db=self.db)
        self.assertIn("not valued", fl.day_report(date(2026, 12, 7), db=self.db))


class BigGap(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = Path(self.dir.name) / "f.db"

    def tearDown(self):
        self.dir.cleanup()

    def test_gap_from_quote(self):
        kite = SimpleNamespace(quote=lambda keys: {"NSE:NIFTY 50": {"ohlc": {"open": 25957.0, "close": 25700.0}},
                                                   "NSE:BANKNIFTY": {"ohlc": {"open": 0, "close": 0}}})
        with mock.patch("scanner.morning_picks._spot_key",
                        side_effect=lambda s: {"NIFTY": "NSE:NIFTY 50", "BANKNIFTY": "NSE:BANKNIFTY"}[s]):
            g = fl.open_gaps(kite, ["NIFTY", "BANKNIFTY", "NIFTY"])
        self.assertEqual(g, {"NIFTY": 1.0})                       # no open yet: not guessed
        self.assertTrue(fl.big_gap(1.0) and fl.big_gap(-1.4))
        self.assertFalse(fl.big_gap(0.99) or fl.big_gap(None))
        self.assertIn("opened +1.0%", fl.gap_note("NIFTY", 1.0))
        self.assertEqual(fl.gap_note("NIFTY", 0.3), "")

    def test_failed_quote_gives_no_gaps(self):
        def boom(keys):
            raise Exception("not logged in")
        self.assertEqual(fl.open_gaps(SimpleNamespace(quote=boom), ["NIFTY"]), {})

    def test_flag_stored_and_reported(self):
        d = date(2026, 12, 7)
        fl.record(d, {"ideas": [idea()]}, "rules", {"nifty-bull_call-break_up-w6": "paper-20261207-1"}, {},
                  db=self.db, gaps={"NIFTY": -1.3}, us=-1.8)
        fl.mark(FakeKite({"NIFTY26D1525800CE": 263.0, "NIFTY26D1526100CE": 128.0}, 25750.0), d, db=self.db)
        import sqlite3
        row = sqlite3.connect(self.db).execute("SELECT gap_pct, us_ret FROM ideas").fetchone()
        self.assertEqual(row, (-1.3, -1.8))
        text = fl.day_report(d, db=self.db)
        self.assertIn("[big gap -1.3%]", text)
        self.assertIn("Big-gap days (1%+ open): 1 trades", text)
        self.assertIn("Other days: 0 trades", text)

    def test_day_type_stored_and_tagged(self):
        d = date(2026, 12, 7)
        day = {"band": "wide", "swing_mult": 1.4, "events": ["rbi"]}
        fl.record(d, {"ideas": [idea()]}, "rules", {"nifty-bull_call-break_up-w6": "paper-20261207-1"}, {},
                  db=self.db, days={"NIFTY": day})
        fl.mark(FakeKite({"NIFTY26D1525800CE": 263.0, "NIFTY26D1526100CE": 128.0}, 25750.0), d, db=self.db)
        import sqlite3
        self.assertEqual(sqlite3.connect(self.db).execute("SELECT day_band, swing_mult, events FROM ideas").fetchone(),
                         ("wide", 1.4, "rbi"))
        text = fl.day_report(d, db=self.db)
        self.assertIn("[wide day] [event: rbi]", text)
        self.assertIn("By day type: wide 1", text)

    def test_rotation_stored_and_split(self):
        d = date(2026, 12, 7)
        bear = idea(id="b", direction="bearish")
        fl.record(d, {"ideas": [idea(), bear]}, "rules", {"nifty-bull_call-break_up-w6": "p1", "b": "p2"}, {},
                  db=self.db, rotation="ON:into India")
        fl.mark(FakeKite({"NIFTY26D1525800CE": 263.0, "NIFTY26D1526100CE": 128.0}, 25750.0), d, db=self.db)
        text = fl.day_report(d, db=self.db)
        self.assertIn("[against the flow]", text)
        self.assertIn("By rotation: against the flow 1", text)
        self.assertIn("with the flow 1", text)

    def test_us_move_uses_the_previous_session(self):
        import pandas as pd
        g = pd.DataFrame({"close": [100.0, 102.0, 99.96]},
                         index=pd.to_datetime(["2026-12-03", "2026-12-04", "2026-12-07"]))
        with mock.patch("levels.macro.load_global", return_value=g):
            self.assertEqual(fl.us_move(date(2026, 12, 7)), 2.0)   # Friday's US session, not Monday's


if __name__ == "__main__":
    unittest.main()
