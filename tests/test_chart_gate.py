"""Chart gate: entry rules for DEBIT and DIRECTIONAL CREDIT, the low-IV chop block, technical exits, the 5m VWAP
cross, the Supertrend strike candidate, and the auto-exit flag for technical alerts."""
import unittest
from datetime import datetime, timedelta
from unittest import mock

from scanner import chart_gate as cg
from scanner import chart_indicators as ci
from scanner import directional_credit as dc
from scanner import exit_monitor as em
from scanner import playbook
from scanner.options_chain import IST


def facts(**over):
    base = dict(st15_trend=ci.BULLISH, st5_trend=ci.BULLISH, aligned=True, adx=25.0, ltp=102.0, vwap=100.0,
                orb_status="BREAKOUT_UP", dte=2, iv_rv=-1.0, ivp=50.0, cross5=None, st15_line=98.0)
    base.update(over)
    return base


class DebitGate(unittest.TestCase):
    def test_passes_when_every_condition_holds(self):
        self.assertIsNone(cg.tag_reason(playbook.DEBIT, facts(), "bull"))

    def test_adx_must_be_strictly_above_22(self):
        self.assertIsNotNone(cg.tag_reason(playbook.DEBIT, facts(adx=22.0), "bull"))
        self.assertIsNone(cg.tag_reason(playbook.DEBIT, facts(adx=22.1), "bull"))

    def test_supertrend_must_agree_with_the_side(self):
        self.assertIn("not both bullish", cg.tag_reason(playbook.DEBIT, facts(st15_trend=ci.BEARISH, aligned=False), "bull"))

    def test_vwap_or_orb_confirms(self):
        self.assertIsNone(cg.tag_reason(playbook.DEBIT, facts(orb_status="INSIDE"), "bull"))      # VWAP side confirms
        self.assertIsNone(cg.tag_reason(playbook.DEBIT, facts(ltp=99.0), "bull"))                 # ORB breakout confirms
        self.assertIn("does not confirm", cg.tag_reason(playbook.DEBIT, facts(ltp=99.0, orb_status="INSIDE"), "bull"))

    def test_dte_must_be_at_least_two(self):
        self.assertIn("DTE 1 under 2", cg.tag_reason(playbook.DEBIT, facts(dte=1), "bull"))

    def test_bearish_side_mirrors_the_rules(self):
        bear = facts(st15_trend=ci.BEARISH, st5_trend=ci.BEARISH, ltp=98.0, orb_status="BREAKDOWN")
        self.assertIsNone(cg.tag_reason(playbook.DEBIT, bear, "bear"))


class DirectionalCreditGate(unittest.TestCase):
    def test_passes_at_zero_or_one_dte_with_rich_iv(self):
        self.assertIsNone(cg.tag_reason(playbook.DIRECTIONAL_CREDIT, facts(dte=0, iv_rv=2.0), "bull"))
        self.assertIsNone(cg.tag_reason(playbook.DIRECTIONAL_CREDIT, facts(dte=1, iv_rv=2.0), "bull"))

    def test_refused_at_two_dte_or_cheap_iv(self):
        self.assertIn("DTE 2", cg.tag_reason(playbook.DIRECTIONAL_CREDIT, facts(dte=2, iv_rv=2.0), "bull"))
        self.assertIn("IV - RV", cg.tag_reason(playbook.DIRECTIONAL_CREDIT, facts(dte=0, iv_rv=-1.0), "bull"))

    def test_other_tags_are_not_gated(self):
        self.assertIsNone(cg.tag_reason(playbook.CREDIT, facts(aligned=False, dte=9), "bull"))
        self.assertIsNone(cg.tag_reason(None, {}, "bull"))


class NoChartReading(unittest.TestCase):
    def test_charts_needed_tags_are_refused_when_unreadable(self):
        self.assertIn("No chart reading", cg.tag_reason(playbook.DEBIT, {"error": "Kite down"}, "bull"))
        self.assertIn("No chart reading", cg.tag_reason(playbook.DIRECTIONAL_CREDIT, {"error": "x"}, "bull"))

    def test_plain_credit_is_not_blocked_by_missing_charts(self):
        self.assertIsNone(cg.tag_reason(playbook.CREDIT, {"error": "x"}, "bull"))
        self.assertIsNone(cg.chop_reason({"error": "x"}, 10.0))


class Chop(unittest.TestCase):
    def test_conflict_with_weak_trend_and_low_iv_blocks_all_entries(self):
        r = cg.chop_reason(facts(aligned=False, adx=15.0, ivp=20.0))
        self.assertIn("Chop", r)
        self.assertIn("No new entries", r)

    def test_each_condition_must_hold(self):
        self.assertIsNone(cg.chop_reason(facts(aligned=True, adx=15.0, ivp=20.0)))     # aligned: no chop
        self.assertIsNone(cg.chop_reason(facts(aligned=False, adx=18.0, ivp=20.0)))    # ADX not under 18
        self.assertIsNone(cg.chop_reason(facts(aligned=False, adx=15.0, ivp=35.0)))    # IV percentile not under 35

    def test_no_iv_percentile_no_block(self):
        self.assertIsNone(cg.chop_reason(facts(aligned=False, adx=15.0, ivp=None)))


class ExitFlags(unittest.TestCase):
    def test_bullish_position_alerts_on_bearish_supertrend_and_downward_cross(self):
        keys = [k for k, _ in cg.exit_flags(facts(st15_trend=ci.BEARISH, cross5="DOWN"), "bullish")]
        self.assertEqual(keys, ["tech_st15", "tech_vwap5"])

    def test_bearish_position_alerts_on_upward_cross_only_when_trend_still_agrees(self):
        keys = [k for k, _ in cg.exit_flags(facts(st15_trend=ci.BEARISH, cross5="UP"), "bearish")]
        self.assertEqual(keys, ["tech_vwap5"])

    def test_no_alert_when_nothing_is_against_the_position(self):
        self.assertEqual(cg.exit_flags(facts(cross5=None), "bullish"), [])
        self.assertEqual(cg.exit_flags({"error": "x"}, "bullish"), [])


class FiveMinuteCross(unittest.TestCase):
    def bar(self, t, c):
        return {"date": t, "open": c, "high": c, "low": c, "close": c, "volume": 100}

    def test_last_completed_candle_closing_across_vwap(self):
        t0 = datetime(2026, 12, 15, 9, 15, tzinfo=IST)
        bars = [self.bar(t0, 102.0), self.bar(t0 + timedelta(minutes=5), 98.0)]
        self.assertEqual(ci.vwap_cross(bars, datetime(2026, 12, 15, 9, 31, tzinfo=IST)), "DOWN")

    def test_forming_candle_is_ignored(self):
        t0 = datetime(2026, 12, 15, 9, 15, tzinfo=IST)
        bars = [self.bar(t0, 102.0), self.bar(t0 + timedelta(minutes=5), 98.0)]
        self.assertIsNone(ci.vwap_cross(bars, datetime(2026, 12, 15, 9, 23, tzinfo=IST)))

    def test_vwap_series_carries_through_zero_volume(self):
        bars = [self.bar(None, 100.0), {"date": None, "open": 0, "high": 0, "low": 0, "close": 0, "volume": 0}]
        self.assertEqual(ci.vwap_series(bars), [100.0, 100.0])


class StrikeCandidate(unittest.TestCase):
    def test_supertrend_further_than_one_sd_sets_the_short_call(self):
        pick = dc.plan(100.0, 2.0, None, "bear", 1.0, st_line=105.0)
        self.assertEqual((pick["short_strike"], pick["basis"]), (105.0, "15m Supertrend"))

    def test_supertrend_on_the_wrong_side_of_spot_is_ignored(self):
        pick = dc.plan(100.0, 2.0, None, "bear", 1.0, st_line=95.0)
        self.assertEqual(pick["basis"], "1-SD expected move")

    def test_supertrend_further_for_a_put(self):
        pick = dc.plan(100.0, 2.0, None, "bull", 1.0, st_line=95.0)
        self.assertEqual((pick["short_strike"], pick["basis"]), (95.0, "15m Supertrend"))


class TechnicalExitAutoFlag(unittest.TestCase):
    def setUp(self):
        em._tech.clear()

    def test_alert_only_when_auto_execute_is_off(self):
        plan = em.plan_actions([("tech_st15", "15m flipped")], set(), auto_exit=False)
        self.assertEqual(plan["alert"], [("tech_st15", "15m flipped")])
        self.assertFalse(plan["exit"])

    def test_exits_when_auto_execute_is_on(self):
        self.assertTrue(em.plan_actions([("tech_vwap5", "x")], set(), auto_exit=True)["exit"])

    def test_each_technical_alert_once_per_position(self):
        plan = em.plan_actions([("tech_st15", "x")], {"tech_st15"}, auto_exit=True)
        self.assertEqual(plan["alert"], [])
        self.assertFalse(plan["exit"])

    def test_credit_spreads_get_no_technical_alerts(self):
        with mock.patch.object(cg, "facts_for", return_value=facts(st15_trend=ci.BEARISH)) as ff:
            out = em._technical(None, "NIFTY", "bullish", "credit_spread", datetime(2026, 12, 15, 10, tzinfo=IST))
        self.assertEqual(out, [])
        ff.assert_not_called()

    def test_directional_position_reads_the_chart_once_a_minute(self):
        now = datetime(2026, 12, 15, 10, 0, tzinfo=IST)
        with mock.patch.object(cg, "facts_for", return_value=facts(st15_trend=ci.BEARISH)) as ff:
            first = em._technical(None, "NIFTY", "bullish", "directional_credit", now)
            again = em._technical(None, "NIFTY", "bullish", "directional_credit", now + timedelta(seconds=30))
        self.assertEqual([k for k, _ in first], ["tech_st15"])
        self.assertEqual([k for k, _ in again], ["tech_st15"])
        self.assertEqual(ff.call_count, 1)


class ThresholdAlignment(unittest.TestCase):
    def test_classifier_and_gate_share_the_debit_adx(self):
        self.assertEqual(ci.ADX_TREND, cg.ADX_DEBIT)


if __name__ == "__main__":
    unittest.main()
