"""Chart indicators (VWAP bands, Supertrend, ADX, EMA, RSI, ORB), the setup decision, and the fetch path."""
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from scanner import chart_indicators as ci
from scanner.options_chain import IST


def bar(t, o, h, l, c, v=100):
    return {"date": t, "open": o, "high": h, "low": l, "close": c, "volume": v}


def series(start, n, minutes, price=100.0, step=0.0, spread=0.5, vol=100):
    out, p = [], price
    for i in range(n):
        o = p
        p = p + step
        out.append(bar(start + timedelta(minutes=minutes * i), o, max(o, p) + spread, min(o, p) - spread, p, vol))
    return out


class Vwap(unittest.TestCase):
    def test_bands_from_two_equal_volume_prices(self):
        r = ci.vwap_bands([bar(None, 100, 100, 100, 100), bar(None, 110, 110, 110, 110)])
        self.assertEqual(r["vwap"], 105.0)
        self.assertEqual(r["sigma"], 5.0)
        self.assertEqual((r["vwap_upper_1"], r["vwap_lower_1"]), (110.0, 100.0))
        self.assertEqual((r["vwap_upper_2"], r["vwap_lower_2"]), (115.0, 95.0))

    def test_flat_price_has_no_band_width(self):
        r = ci.vwap_bands([bar(None, 100, 100, 100, 100)] * 5)
        self.assertEqual(r["sigma"], 0.0)
        self.assertEqual(r["vwap_upper_2"], r["vwap"])

    def test_zero_volume_gives_none(self):
        self.assertIsNone(ci.vwap_bands([bar(None, 100, 101, 99, 100, v=0)]))

    def test_slope_is_positive_when_price_climbs(self):
        bars = series(datetime(2026, 12, 15, 9, 15), 12, 5, price=100, step=1.0)
        self.assertGreater(ci.vwap_bands(bars)["vwap_slope"], 0)


class Supertrend(unittest.TestCase):
    def test_rising_market_is_bullish_with_line_below_price(self):
        bars = series(datetime(2026, 12, 15, 9, 15), 40, 15, price=100, step=1.0)
        r = ci.supertrend(bars, 10, 3.0)
        self.assertEqual(r["trend"], ci.BULLISH)
        self.assertLess(r["line"], float(bars[-1]["close"]))

    def test_falling_market_is_bearish_with_line_above_price(self):
        bars = series(datetime(2026, 12, 15, 9, 15), 40, 15, price=200, step=-1.0)
        r = ci.supertrend(bars, 10, 3.0)
        self.assertEqual(r["trend"], ci.BEARISH)
        self.assertGreater(r["line"], float(bars[-1]["close"]))

    def test_needs_enough_bars(self):
        self.assertIsNone(ci.supertrend(series(datetime(2026, 12, 15, 9, 15), 5, 5), 7, 2.0))


class Adx(unittest.TestCase):
    def test_trend_scores_higher_than_chop_and_points_up(self):
        trend = series(datetime(2026, 12, 15, 9, 15), 60, 15, price=100, step=2.0, spread=0.5)
        chop_bars = []
        for i in range(60):
            p = 100.0 + (1.0 if i % 2 else 0.0)
            chop_bars.append(bar(datetime(2026, 12, 15, 9, 15) + timedelta(minutes=15 * i), p, p + 0.5, p - 0.5, p))
        t, c = ci.adx(trend), ci.adx(chop_bars)
        self.assertGreater(t["adx"], 25)
        self.assertGreater(t["di_plus"], t["di_minus"])
        self.assertLess(c["adx"], t["adx"])

    def test_needs_2n_plus_1_bars(self):
        self.assertIsNone(ci.adx(series(datetime(2026, 12, 15, 9, 15), 20, 15)))


class Averages(unittest.TestCase):
    def test_ema_seeds_with_simple_average(self):
        self.assertEqual(ci.ema(list(range(1, 21)), 20), 10.5)
        self.assertEqual(ci.ema(list(range(1, 22)), 20), 11.5)   # seed 10.5, multiplier 2/21: 21 * 2/21 + 10.5 * 19/21
        self.assertIsNone(ci.ema([1.0] * 5, 20))

    def test_rsi_saturates_both_ways(self):
        self.assertEqual(ci.rsi([float(i) for i in range(1, 20)]), 100.0)
        self.assertEqual(ci.rsi([float(i) for i in range(20, 1, -1)]), 0.0)
        self.assertIsNone(ci.rsi([1.0, 2.0], 14))


class Orb(unittest.TestCase):
    def setUp(self):
        self.bars = [bar(datetime(2026, 12, 15, 9, 15, tzinfo=IST), 100, 101, 99, 100)]

    def at(self, hh, mm):
        return datetime(2026, 12, 15, hh, mm, tzinfo=IST)

    def test_breakout_breakdown_and_inside(self):
        self.assertEqual(ci.orb(self.bars, 102, self.at(9, 45))["status"], "BREAKOUT_UP")
        self.assertEqual(ci.orb(self.bars, 98, self.at(9, 45))["status"], "BREAKDOWN")
        self.assertEqual(ci.orb(self.bars, 100, self.at(9, 45))["status"], "INSIDE")

    def test_pending_until_the_range_closes(self):
        self.assertEqual(ci.orb(self.bars, 102, self.at(9, 20))["status"], "PENDING")

    def test_range_levels(self):
        r = ci.orb(self.bars, 100, self.at(9, 45))
        self.assertEqual((r["high"], r["low"]), (101.0, 99.0))


def facts(**over):
    base = dict(st15_trend=ci.BULLISH, aligned=True, st15_line=99.0, vwap=100.0, upper1=101.0, lower1=99.0,
                ltp=102.0, adx=30.0, orb_status="BREAKOUT_UP", iv_rv=-2.0, dte=2)
    base.update(over)
    return base


class Decide(unittest.TestCase):
    def test_strong_trend_debit(self):
        r = ci.decide(facts())
        self.assertEqual((r["setup"], r["direction"]), ("STRONG_TREND_DEBIT", "bullish"))
        self.assertEqual((r["stop_basis"], r["stop_level"]), ("15m Supertrend", 99.0))

    def test_directional_credit_at_zero_dte_with_rich_iv(self):
        r = ci.decide(facts(dte=0, iv_rv=3.0, adx=22.0, orb_status="INSIDE"))
        self.assertEqual(r["setup"], "TREND_DIRECTIONAL_CREDIT")
        self.assertEqual(r["stop_basis"], "15m Supertrend")

    def test_debit_not_taken_at_one_dte_with_cheap_iv(self):
        self.assertEqual(ci.decide(facts(dte=1, iv_rv=-2.0))["setup"], "NO_TRADE")

    def test_iron_condor_in_a_range_with_rich_iv_uses_vwap_stop(self):
        r = ci.decide(facts(st15_trend=ci.BEARISH, aligned=False, adx=15.0, orb_status="INSIDE",
                            ltp=100.0, iv_rv=2.0, dte=3))
        self.assertEqual((r["setup"], r["direction"]), ("RANGE_IRON_CONDOR", "neutral"))
        self.assertEqual((r["stop_basis"], r["stop_level"]), ("VWAP", 100.0))

    def test_no_trade_gives_reasons(self):
        r = ci.decide(facts(aligned=False, adx=27.0, orb_status="INSIDE", ltp=102.0))
        self.assertEqual(r["setup"], "NO_TRADE")
        self.assertIsNone(r["stop_level"])
        self.assertTrue(any("disagree" in x for x in r["reasons"]))

    def test_missing_iv_rv_is_no_trade_with_the_reason(self):
        r = ci.decide(facts(iv_rv=None))
        self.assertEqual(r["setup"], "NO_TRADE")
        self.assertIn("missing: iv_rv", r["reasons"])


class Fetch(unittest.TestCase):
    """A fake Kite client: the futures and option rows, and candles per interval."""

    def setUp(self):
        ci._cache.clear()
        today = date(2026, 12, 15)
        self.now = datetime(2026, 12, 15, 10, 30, tzinfo=IST)
        prev = datetime(2026, 12, 14, 9, 15, tzinfo=IST)
        self.bars5 = series(prev, 75, 5, price=100, step=0.2) + series(datetime(2026, 12, 15, 9, 15, tzinfo=IST), 15, 5, price=103, step=0.3)
        self.bars15 = series(prev, 25, 15, price=100, step=0.6) + series(datetime(2026, 12, 15, 9, 15, tzinfo=IST), 5, 15, price=103, step=0.6)
        self.rows = [
            {"instrument_type": "FUT", "name": "NIFTY", "expiry": date(2026, 12, 29), "instrument_token": 111,
             "tradingsymbol": "NIFTY26DECFUT"},
            {"instrument_type": "CE", "name": "NIFTY", "expiry": date(2026, 12, 17), "instrument_token": 1},
        ]

    def fake_kite(self):
        bars = {"5minute": self.bars5, "15minute": self.bars15}

        class K:
            def historical_data(inner, token, start, end, interval):
                return [b for b in bars[interval] if start <= b["date"] <= end]
        return K()

    def test_snapshot_has_every_field_and_a_setup(self):
        with mock.patch.object(ci.options_chain, "_instruments", return_value=self.rows), \
                mock.patch.object(ci, "_iv_rv", return_value=3.0):
            r = ci.classify_chart_setup("NIFTY", self.fake_kite(), self.now)
        self.assertIn(r["setup"], {"STRONG_TREND_DEBIT", "TREND_DIRECTIONAL_CREDIT", "RANGE_IRON_CONDOR", "NO_TRADE"})
        f = r["facts"]
        for key in ("vwap", "vwap_upper_1", "vwap_lower_1", "vwap_upper_2", "vwap_lower_2", "vwap_slope",
                    "st15_trend", "st5_trend", "aligned", "adx", "ema20_15m", "rsi14_5m", "orb_status", "iv_rv", "dte"):
            self.assertIn(key, f)
        self.assertEqual(f["dte"], 2)
        self.assertEqual(f["iv_rv"], 3.0)

    def test_no_futures_is_no_trade_with_reason(self):
        with mock.patch.object(ci.options_chain, "_instruments", return_value=[]):
            r = ci.classify_chart_setup("NIFTY", self.fake_kite(), self.now)
        self.assertEqual(r["setup"], "NO_TRADE")
        self.assertIn("No futures contract found.", r["reasons"])

    def test_bad_kite_read_is_no_trade_not_a_crash(self):
        class Broken:
            def historical_data(self, *a, **k):
                raise RuntimeError("Kite down")
        with mock.patch.object(ci.options_chain, "_instruments", return_value=self.rows):
            r = ci.classify_chart_setup("NIFTY", Broken(), self.now)
        self.assertEqual(r["setup"], "NO_TRADE")

    def test_stocks_have_no_iv_reading(self):
        self.assertIsNone(ci._iv_rv("RELIANCE"))

    def test_universe_starts_with_the_indexes(self):
        u = ci.universe()
        self.assertEqual(u[:3], ["NIFTY", "BANKNIFTY", "SENSEX"])


class Presentation(unittest.TestCase):
    def test_trade_block_names_setup_direction_and_stop(self):
        res = {"symbol": "NIFTY", "setup": "STRONG_TREND_DEBIT", "direction": "bullish",
               "stop_basis": "15m Supertrend", "stop_level": 25950.0, "reasons": [],
               "facts": {"ltp": 26100.0, "vwap": 26000.0, "vwap_lower_1": 25980.0, "vwap_upper_1": 26020.0,
                         "st15_trend": "BULLISH", "st5_trend": "BULLISH", "aligned": True,
                         "adx": 31.2, "di_plus": 28.0, "di_minus": 12.0, "orb_status": "BREAKOUT_UP",
                         "iv_rv": -2.5, "dte": 3}}
        text = ci.format_text(res)
        self.assertIn("NIFTY: STRONG_TREND_DEBIT (bullish)", text)
        self.assertIn("Stop: 15m Supertrend 25,950.00", text)
        self.assertIn("aligned", text)
        self.assertNotIn("·  ", text)

    def test_no_trade_lists_reasons_and_no_stop(self):
        res = {"symbol": "SENSEX", "setup": "NO_TRADE", "direction": None, "stop_basis": None,
               "stop_level": None, "reasons": ["ADX 12.0 below 25", "ORB is PENDING"], "facts": {}}
        text = ci.format_text(res)
        self.assertIn("SENSEX: NO_TRADE", text)
        self.assertIn("· ADX 12.0 below 25", text)
        self.assertNotIn("Stop:", text)

    def test_missing_values_show_n_a_not_a_crash(self):
        text = ci.format_text({"symbol": "X", "setup": "NO_TRADE", "direction": None, "stop_basis": None,
                               "stop_level": None, "reasons": ["No futures contract found."],
                               "facts": {"ltp": 10.0, "dte": None}})
        self.assertIn("n/a", text)

    def test_classify_many_caps_and_keeps_order(self):
        seen = []
        with mock.patch.object(ci, "classify_chart_setup", side_effect=lambda s, k, n: seen.append(s) or {}):
            ci.classify_many(None, [f"S{i}" for i in range(12)])
        self.assertEqual(seen, [f"S{i}" for i in range(ci.MAX_SYMBOLS)])


class SetupCommand(unittest.TestCase):
    def test_without_kite_says_so(self):
        from scanner import telegram_ops
        with mock.patch.object(telegram_ops, "_kite", return_value=None):
            self.assertIn("not connected", telegram_ops._on_command("/setup"))

    def test_runs_in_background_and_acknowledges(self):
        from scanner import telegram_ops
        sent = []

        class Bot:
            def send(self, msg):
                sent.append(msg)
        with mock.patch.object(telegram_ops, "_kite", return_value=object()), \
                mock.patch.object(telegram_ops, "_bot", Bot()), \
                mock.patch.object(ci, "classify_many", return_value=[{
                    "symbol": "NIFTY", "setup": "NO_TRADE", "direction": None, "stop_basis": None,
                    "stop_level": None, "reasons": ["ADX low"], "facts": {}}]) as cm:
            ack = telegram_ops._on_command("/setup nifty")
            import time
            for _ in range(50):
                if sent:
                    break
                time.sleep(0.02)
        self.assertIn("Checking", ack)
        self.assertEqual(cm.call_args[0][1], ["NIFTY"])
        self.assertIn("NIFTY: NO_TRADE", sent[0])


if __name__ == "__main__":
    unittest.main()
