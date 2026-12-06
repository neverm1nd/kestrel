"""ROTATION detector: decoupling, unwind signs, stale FII data, flow side, state-change alerts."""
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from core import rotation as rt


def markets(n=400, decouple_from=300, seed=3, ndq_catchup=False):
    """Nasdaq-led NIFTY, then NIFTY on its own and rising (money into India)."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2025-01-01", periods=n)
    q = rng.normal(0, 0.012, n)
    own = rng.normal(0, 0.006, n)
    q = np.where(np.arange(n) < decouple_from, q, q - 0.002)          # US tech sold...
    nifty_r = np.where(np.arange(n) < decouple_from, 0.6 * q + own, own + 0.003)   # ...India bought
    if ndq_catchup:
        q[-10:] = 0.006                                     # Nasdaq rallies in the last 10 days
        nifty_r[-20:] = 0.6 * q[-20:] + own[-20:] * 0.2     # and NIFTY follows it again
    ndq = pd.Series(10000 * np.exp(np.cumsum(q)), index=idx - pd.Timedelta(days=1))   # US session the day before
    nifty = pd.Series(20000 * np.exp(np.cumsum(nifty_r)), index=idx)
    return nifty, ndq


def next_day(s):
    return (s.index[-1] + pd.offsets.BDay(1)).date()


class Detector(unittest.TestCase):
    def test_coupled_is_off_decoupled_is_on(self):
        nifty, ndq = markets()
        early = rt.state(nifty.index[250].date(), nifty, ndq)
        self.assertEqual(early["state"], "OFF")
        self.assertGreater(early["corr60"], 0.3)
        s = rt.state(next_day(nifty), nifty, ndq)
        self.assertEqual((s["state"], s["direction"]), ("ON", "into India"))
        self.assertGreater(s["rel60_pct"], 5)
        self.assertIsNone(s["fii_fut"])

    def test_unwind_when_correlation_returns_and_nasdaq_catches_up(self):
        nifty, ndq = markets(n=420, decouple_from=300, ndq_catchup=True)
        s = rt.state(next_day(nifty), nifty, ndq)
        self.assertEqual(s["state"], "UNWIND")
        self.assertGreaterEqual(s["unwind_signals"], 2)
        self.assertIn("UNWIND RISK", rt.text(s))

    def test_fii_cash_selling_adds_a_sign(self):
        nifty, ndq = markets()
        d = next_day(nifty)
        sells = [{"date": (pd.Timestamp(d) - pd.Timedelta(days=k)).date().isoformat(), "fii_net": -3000} for k in range(1, 6)]
        buys = [{**r, "fii_net": 3000} for r in sells]
        self.assertEqual(rt.state(d, nifty, ndq, cash=buys)["fii_cash_5d_cr"], 15000)
        a = rt.state(d, nifty, ndq, cash=sells)
        self.assertEqual(a["unwind_signals"], rt.state(d, nifty, ndq, cash=buys)["unwind_signals"] + 1)

    def test_stale_fii_positions_ignored(self):
        nifty, ndq = markets()
        old = pd.DataFrame({"fut_idx_long": [100.0], "fut_idx_short": [50.0]}, index=pd.to_datetime(["2025-02-03"]))
        self.assertIsNone(rt.state(next_day(nifty), nifty, ndq, fii=old)["fii_fut"])
        days = nifty.index[-12:]
        fresh = pd.DataFrame({"fut_idx_long": np.linspace(100, 60, 12), "fut_idx_short": [50.0] * 12}, index=days)
        s = rt.state(next_day(nifty), nifty, ndq, fii=fresh)
        self.assertAlmostEqual(s["fii_fut"], round((60 - 50) / 110, 3), places=3)    # yesterday's positions
        self.assertLess(s["fii_fut_chg5"], -rt.FII_FUT_DROP)

    def test_uses_only_data_before_the_day(self):
        nifty, ndq = markets()
        d = nifty.index[-30].date()
        a = rt.state(d, nifty, ndq)
        b = rt.state(d, nifty[nifty.index < pd.Timestamp(d)], ndq[ndq.index < pd.Timestamp(d)])
        self.assertEqual(a, b)


class Notes(unittest.TestCase):
    def test_flow_side_and_notes(self):
        self.assertEqual(rt.flow_side("ON:into India", "bullish"), "with the flow")
        self.assertEqual(rt.flow_side("ON:into India", "bearish"), "against the flow")
        self.assertEqual(rt.flow_side("ON:out of India", "bearish"), "with the flow")
        self.assertEqual(rt.flow_side("UNWIND:into India", "bullish"), "unwind risk")
        self.assertEqual(rt.flow_side("OFF:into India", "bullish"), "no rotation")
        self.assertEqual(rt.flow_side(None, "bullish"), "unknown")
        on = {"state": "ON", "direction": "into India"}
        self.assertIn("against the flow", rt.note(on, "bearish"))
        self.assertNotIn("against", rt.note(on, "bullish"))
        self.assertEqual(rt.note({"state": "OFF", "direction": "into India"}, "bearish"), "")
        self.assertEqual(rt.tag(on), "ON:into India")

    def test_change_alert_once_per_day(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(rt, "STATE_FILE", Path(d) / "r.json"):
            self.assertIsNone(rt.remember({"day": "2026-12-07", "state": "ON"}))
            self.assertIsNone(rt.remember({"day": "2026-12-07", "state": "ON"}))
            self.assertEqual(rt.remember({"day": "2026-12-08", "state": "UNWIND"}), "ON")
            self.assertIsNone(rt.remember({"day": "2026-12-08", "state": "UNWIND"}))   # same day: no repeat


if __name__ == "__main__":
    unittest.main()
