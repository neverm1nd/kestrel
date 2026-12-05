"""Tests for scanner/trade_quality.py, core/review.py and the daily HTML builder. Offline, synthetic data only."""
import math
import sqlite3
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

import numpy as np

from core import review
from scanner import trade_quality as tq
from scanner.options_chain import bs_price

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import build_daily_html as bdh  # noqa: E402


def leg(side, typ, strike, price, **kw):
    return {"side": side, "type": typ, "strike": strike, "price": price, **kw}


PLAN = {"account": {"capital_allocated": 500000},
        "risk": {"max_risk_per_trade_pct": 2, "max_risk_per_trade_inr": 10000, "max_lots_per_position": 2,
                 "max_open_positions": 3, "max_same_direction_positions": 2},
        "regimes": {"low": {"india_vix_range": [0, 13], "position_size_multiplier": 1.0},
                    "normal": {"india_vix_range": [13, 18], "position_size_multiplier": 0.8}}}


class Payoff(unittest.TestCase):
    def test_bull_put_spread(self):
        p = tq.profile([leg("S", "P", 25400, 109.7), leg("B", "P", 25000, 39.05)])
        self.assertAlmostEqual(p["max_profit"], 70.65, places=2)
        self.assertAlmostEqual(p["max_loss"], 329.35, places=2)
        self.assertEqual(p["breakevens"], [25329.35])
        self.assertAlmostEqual(p["net"], 70.65, places=2)

    def test_bull_call_spread(self):
        p = tq.profile([leg("B", "C", 25800, 243), leg("S", "C", 26100, 122.9)])
        self.assertAlmostEqual(p["max_profit"], 179.9, places=2)
        self.assertAlmostEqual(p["max_loss"], 120.1, places=2)
        self.assertEqual(p["breakevens"], [25920.1])
        self.assertAlmostEqual(p["net"], -120.1, places=2)

    def test_iron_condor_two_breakevens(self):
        p = tq.profile([leg("S", "C", 85000, 252.45), leg("B", "C", 85400, 158.4),
                        leg("S", "P", 82500, 174.7), leg("B", "P", 82200, 125.4)])
        self.assertAlmostEqual(p["max_profit"], 143.35, places=2)
        self.assertAlmostEqual(p["max_loss"], 256.65, places=2)
        self.assertEqual(p["breakevens"], [82356.65, 85143.35])

    def test_unlimited(self):
        self.assertIsNone(tq.profile([leg("B", "C", 100, 5)])["max_profit"])
        p = tq.profile([leg("S", "C", 100, 5)])
        self.assertIsNone(p["max_loss"])
        self.assertEqual(p["breakevens"], [105.0])


class Model(unittest.TestCase):
    def test_fair_long_call_has_zero_ev_in_risk_neutral_world(self):
        s, k, days, vol, r = 100.0, 105.0, 30, 20.0, 0.065
        price = bs_price(s, k, days / 365, r, vol / 100, True)
        out = tq.lognormal_stats([leg("B", "C", k, price)], s, vol, days, 0.0, r)
        # Undiscounted expectation of a fairly priced option = price * (e^{rT} - 1): tiny
        self.assertAlmostEqual(out["ev"], price * (math.exp(r * days / 365) - 1), delta=0.02)

    def test_drift_raises_bull_spread_ev(self):
        legs = [leg("B", "C", 100, 3), leg("S", "C", 110, 0.8)]
        flat = tq.lognormal_stats(legs, 100, 25, 20, 0.0)
        up = tq.lognormal_stats(legs, 100, 25, 20, 3.0)
        self.assertGreater(up["ev"], flat["ev"])
        self.assertGreater(up["pop"], flat["pop"])

    def test_realised_vol(self):
        rng = np.random.default_rng(3)
        closes = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, 400)))
        rv = tq.realised_vol(closes, 300)
        self.assertAlmostEqual(rv, 0.01 * math.sqrt(252) * 100, delta=1.5)
        self.assertIsNone(tq.realised_vol([100, 101], 20))

    def test_vol_context_prefers_own_history_then_vix(self):
        closes = 100 * np.exp(np.cumsum(np.full(30, 0.0) + np.tile([0.01, -0.01], 15)))
        own = {f"2026-01-{d:02d}": 10 + d for d in range(1, 26)}
        v = tq.vol_context(20.0, closes, own, None)
        self.assertEqual(v["percentile_source"], "atm_iv")
        self.assertEqual(v["iv_percentile"], 36.0)            # 9 of 25 readings below 20
        short = {"2026-01-01": 12}
        v = tq.vol_context(20.0, closes, short, np.arange(10, 40, 1.0))
        self.assertEqual(v["percentile_source"], "india_vix_proxy")
        self.assertEqual(v["iv_percentile"], 100.0)
        self.assertIn(v["signal"], ("rich", "cheap", "fair"))

    def test_leg_quote(self):
        q = tq.leg_quote({"last_price": 10, "depth": {"buy": [{"price": 9.8}], "sell": [{"price": 10.2}]}})
        self.assertEqual((q["mid"], q["spread_pct"], q["source"]), (10.0, 4.0, "mid"))
        q = tq.leg_quote({"last_price": 10, "depth": {"buy": [{"price": 0}], "sell": [{"price": 0}]}})
        self.assertEqual((q["mid"], q["source"]), (10, "ltp"))


class Risk(unittest.TestCase):
    def test_size_respects_smaller_cap_and_regime(self):
        s = tq.size_position(120.1, 65, PLAN, vix=15.1)         # budget min(10000, 10000) * 0.8 = 8000
        self.assertEqual(s["budget_inr"], 8000)
        self.assertEqual(s["lots"], 1)                          # 7806.5 per lot
        s = tq.size_position(329.35, 65, PLAN, vix=15.1)
        self.assertEqual(s["lots"], 0)
        self.assertIn("budget", s["reason"])
        self.assertEqual(tq.size_position(10, 65, PLAN, vix=10)["lots"], 2)   # capped by max lots

    def _idea(self, sym, d, score, **kw):
        base = {"symbol": sym, "dir": d, "direction": {1: "bullish", -1: "bearish", 0: "neutral"}[d],
                "score": score, "ev_net": score, "liquidity": "ok", "edge": {"grade": "unproven"},
                "size": {"lots": 1}}
        base.update(kw)
        return base

    def test_select_caps_and_correlation(self):
        ideas = [self._idea("BANKNIFTY", 1, 0.5), self._idea("AXISBANK", 1, 0.4),
                 self._idea("TCS", 1, 0.3), self._idea("HCLTECH", 1, 0.2),
                 self._idea("RELIANCE", -1, 0.1), self._idea("MIDCPNIFTY", -1, -0.1),
                 self._idea("SBIN", -1, 0.05, edge={"grade": "against"})]
        corr = {frozenset(("BANKNIFTY", "AXISBANK")): 0.85}
        tq.select_portfolio(ideas, lambda a, b: corr.get(frozenset((a, b)), 0.2), 3, 2)
        picked = [i["symbol"] for i in ideas if i["selected"]]
        self.assertEqual(picked, ["BANKNIFTY", "TCS", "RELIANCE"])
        why = {i["symbol"]: i["skip_reason"] for i in ideas}
        self.assertIn("same bet as BANKNIFTY", why["AXISBANK"])
        self.assertIn("2 bullish", why["HCLTECH"])
        self.assertIn("not positive", why["MIDCPNIFTY"])
        self.assertIn("reverse", why["SBIN"])


BT = {"available": True, "summary": [
    {"label": "break_down", "tf": "D", "horizon": 20, "diff": -0.15, "ci_lo": -0.28, "ci_hi": -0.02,
     "exret_pct_event": -0.156, "n_events": 8923, "q": 0.074},
    {"label": "break_up", "tf": "D", "horizon": 20, "diff": -0.058, "ci_lo": -0.177, "ci_hi": 0.064,
     "exret_pct_event": 0.032, "n_events": 9886, "q": 0.42},
    {"label": "near_support", "tf": "D", "horizon": 20, "diff": 0.2, "ci_lo": 0.05, "ci_hi": 0.3,
     "exret_pct_event": 0.5, "n_events": 1000, "q": 0.01}],
    "walkforward": [{"label": "break_down", "tf": "D", "test_years": 6, "years_positive": 2},
                    {"label": "break_up", "tf": "D", "test_years": 6, "years_positive": 3},
                    {"label": "near_support", "tf": "D", "test_years": 6, "years_positive": 5}]}


class Edge(unittest.TestCase):
    def test_breakdown_reverses_so_bearish_is_against(self):
        e = tq.setup_edge("break_down", -1, BT, 20)
        self.assertEqual(e["grade"], "against")
        self.assertGreater(e["drift_pct"], 0)                  # price tends to rise after the break
        self.assertEqual(e["walkforward"], "2/6 years")

    def test_fading_a_breakdown_is_supported_when_years_agree(self):
        e = tq.setup_edge("break_down", 1, BT, 20)
        self.assertEqual(e["grade"], "supported")              # CI flips to +0.02..+0.28, 4/6 years
        self.assertEqual(e["walkforward"], "4/6 years")

    def test_unproven_has_no_drift(self):
        e = tq.setup_edge("break_up", 1, BT, 20)
        self.assertEqual((e["grade"], e["drift_pct"]), ("unproven", 0.0))

    def test_supported_and_untested(self):
        self.assertEqual(tq.setup_edge("near_support", 1, BT, 10)["grade"], "supported")
        self.assertEqual(tq.setup_edge(None, 1, BT, 10)["grade"], "untested")
        self.assertEqual(tq.setup_edge("break_up", 0, BT, 10)["grade"], "untested")


class Evaluate(unittest.TestCase):
    def test_no_quote_and_wide_liquidity(self):
        vol = {"atm_iv": 15.0, "rv20": 12.0}
        edge = {"grade": "unproven", "drift_pct": 0.0}
        legs = [leg("B", "C", 25800, 243, source="ltp"), leg("S", "C", 26100, 122.9, source="ltp")]
        r = tq.evaluate_idea({"symbol": "NIFTY", "direction": "bullish"}, legs, 25699, 65, 10, vol, edge, PLAN, 15)
        self.assertEqual(r["liquidity"], "no_quote")
        self.assertEqual(r["slippage"], 0)
        self.assertAlmostEqual(r["sigma_model"], 13.5)
        legs = [leg("B", "C", 25800, 243, source="mid", bid=235, ask=251, spread_pct=6.6),
                leg("S", "C", 26100, 122.9, source="mid", bid=121, ask=124.8, spread_pct=3.1)]
        r = tq.evaluate_idea({"symbol": "NIFTY", "direction": "bullish"}, legs, 25699, 65, 10, vol, edge, PLAN, 15)
        self.assertEqual(r["liquidity"], "wide")
        self.assertAlmostEqual(r["slippage"], 9.9)
        self.assertAlmostEqual(r["ev_net"], round(r["ev"] - 9.9, 2))


class Review(unittest.TestCase):
    def test_review_groups(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "j.db"
            c = sqlite3.connect(db)
            c.execute("CREATE TABLE trades (id TEXT, trade_date TEXT, underlying TEXT, strategy TEXT, direction TEXT,"
                      " status TEXT, setup_reason TEXT, pnl_net REAL, followed_plan INTEGER, emotion_at_entry TEXT,"
                      " lesson_learned TEXT)")
            rows = [(f"t{i}", "2026-12-0%d" % (1 + i % 4), "NIFTY", "bull_call_spread", "bullish", "exited",
                     "setup:break_up reclaim" if i % 2 else "setup:near_support bounce", p, 1, "calm", "")
                    for i, p in enumerate([1000, -500, 800, -600, 1200, -400, 900, -700, 300, -200])]
            c.executemany("INSERT INTO trades VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
            c.commit()
            c.close()
            r = review.build(4, db, today=date(2026, 12, 6))
            self.assertEqual(r["overall"]["trades"], 10)
            self.assertEqual(r["overall"]["net"], 1800)
            setups = {x["key"]: x for x in r["cuts"][0]["rows"]}
            self.assertEqual(setups["near_support"]["net"], 4200)
            self.assertEqual(setups["break_up"]["net"], -2400)
            self.assertIn("near_support", r["keep"])
            self.assertIn("break_up", r["drop"])
            self.assertIn("Keep doing", review.render_html(r))

    def test_empty_review(self):
        r = review.build(4, Path("/nonexistent/j.db"))
        self.assertEqual(r["overall"]["trades"], 0)
        self.assertIn("No closed trades", review.render_html(r))


class Builder(unittest.TestCase):
    def test_markdown_is_escaped(self):
        out = bdh.md_to_html("## Head\n- **bold** <script>x</script>\n\ntext *it*")
        self.assertIn("<h3>Head</h3>", out)
        self.assertIn("<b>bold</b> &lt;script&gt;", out)
        self.assertIn("<i>it</i>", out)

    def test_levels_parse(self):
        rows = bdh.parse_levels("| Symbol | Close |\n|---|---|\n| NIFTY | 25698.90 | nan | % |")
        self.assertEqual(rows, [["NIFTY", "25698.90", "", ""]])


if __name__ == "__main__":
    unittest.main()
