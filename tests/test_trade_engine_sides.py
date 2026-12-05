"""The daily trade engine must treat bullish and bearish setups the same way."""
import unittest
from datetime import date
from unittest import mock

try:
    from scanner import trade_engine as te
except Exception:  # sandbox without kiteconnect: reuse the stub from the resilience tests
    from tests.test_resilience import _ensure_kiteconnect
    _ensure_kiteconnect()
    from scanner import trade_engine as te

COMMON = {"iv_percentile": 70, "event_risk": False, "days_to_expiry": 5, "risk_ok": True, "risk_reason": "ok",
          "expiry_mode": False, "minutes_now": 600}
BEARISH = {**COMMON, "spot": 24000, "call_wall": 24300, "put_wall": 23500, "max_pain": 23900, "pcr": 0.8,
           "fii_fut_5d": -5000, "us_change_pct": 0.2}
BULLISH = {**COMMON, "spot": 24000, "call_wall": 24600, "put_wall": 23700, "max_pain": 24100, "pcr": 1.3,
           "fii_fut_5d": 5000, "us_change_pct": -0.2}


class SideTests(unittest.TestCase):
    def test_bearish_setup_gives_bear_side(self):
        r = te.evaluate(BEARISH)
        self.assertEqual((r["verdict"], r["side"], r["direction"]), ("SUGGEST", "bear", "bearish"))
        self.assertEqual(r["sides"]["bull"]["verdict"], "NO_TRADE")

    def test_mirrored_bullish_setup_gives_bull_side_with_same_score(self):
        bear, bull = te.evaluate(BEARISH), te.evaluate(BULLISH)
        self.assertEqual((bull["verdict"], bull["side"], bull["direction"]), ("SUGGEST", "bull", "bullish"))
        self.assertEqual(bear["passed"], bull["passed"])  # symmetric checklists
        self.assertEqual(len(bear["checklist"]), len(bull["checklist"]))

    def test_mixed_signals_no_trade(self):
        # max pain says bearish, PCR says bullish, FII flat: one directional check each, neither side qualifies
        mixed = {**BEARISH, "pcr": 1.3, "fii_fut_5d": 0, "max_pain": 23900}
        r = te.evaluate(mixed)
        self.assertEqual(r["verdict"], "NO_TRADE")
        self.assertIn("Neither direction qualified", r["reason"])
        self.assertEqual((r["sides"]["bear"]["verdict"], r["sides"]["bull"]["verdict"]), ("NO_TRADE", "NO_TRADE"))

    def test_equal_qualification_is_no_trade(self):
        with mock.patch.object(te, "_score", side_effect=lambda checks: {
                "verdict": "SUGGEST", "reason": "x", "passed": 6, "applicable": 9, "checklist": checks}):
            r = te.evaluate(BEARISH)
        self.assertEqual(r["verdict"], "NO_TRADE")
        self.assertIn("no clear direction", r["reason"])

    def test_hard_gates_apply_to_both_sides(self):
        for d in (BEARISH, BULLISH):
            self.assertEqual(te.evaluate({**d, "event_risk": True})["verdict"], "NO_TRADE")
            self.assertEqual(te.evaluate({**d, "risk_ok": False})["verdict"], "NO_TRADE")


def _chain():
    rows = []
    for k in range(23500, 24550, 50):
        rows.append({"strike": k,
                     "call": {"oi": 9e5 if k == 24300 else 1e5, "ltp": max(1.0, 400 - 0.4 * (k - 23500))},
                     "put": {"oi": 9e5 if k == 23700 else 1e5, "ltp": max(1.0, 400 - 0.4 * (24500 - k))}})
    return {"spot": 24000, "rows": rows}


def _instruments(_kite):
    exp = date(2026, 12, 3)
    out = []
    for k in range(23500, 24550, 50):
        for t in ("CE", "PE"):
            out.append({"name": "NIFTY", "expiry": exp, "instrument_type": t, "strike": k, "lot_size": 75,
                        "tradingsymbol": f"NIFTY{k}{t}", "exchange": "NFO"})
    return out


class SpreadTests(unittest.TestCase):
    def test_bear_call_and_bull_put_spreads(self):
        with mock.patch.object(te, "_instruments", _instruments):
            bear = te.build_spread(None, "NIFTY", date(2026, 12, 3), _chain(), 50000, side="bear")
            bull = te.build_spread(None, "NIFTY", date(2026, 12, 3), _chain(), 50000, side="bull")
        self.assertEqual((bear["structure"], bear["short_strike"], bear["long_strike"]), ("bear_call_spread", 24300, 24400))
        self.assertEqual((bull["structure"], bull["short_strike"], bull["long_strike"]), ("bull_put_spread", 23700, 23600))
        self.assertEqual([l["tradingsymbol"] for l in bull["legs"]], ["NIFTY23700PE", "NIFTY23600PE"])
        self.assertEqual([l["transaction_type"] for l in bull["legs"]], ["SELL", "BUY"])
        self.assertAlmostEqual(bull["breakeven"], 23700 - bull["credit_per_unit"])
        self.assertAlmostEqual(bear["breakeven"], 24300 + bear["credit_per_unit"])
        for s in (bear, bull):
            self.assertGreater(s["max_loss_inr"], 0)
            self.assertLessEqual(s["max_loss_inr"], 50000)


if __name__ == "__main__":
    unittest.main()
