"""
Per-strike stock option data: parsing both bhavcopy formats, storage, and the buying/writing reading.
Offline: synthetic files only.
"""
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from levels import nse_fo
from tests.test_nse_oi import NEW_CSV, OLD_CSV, OLD_OPT_CSV

ROW_FIELDS = nse_fo.OPT_FIELDS


def row(day, expiry, strike, typ, close, oi, chg, vol, und=2750.0):
    return {"date": day, "symbol": "MANKIND", "expiry": expiry, "strike": strike, "type": typ, "open": close,
            "high": close, "low": close, "close": close, "settle": close, "volume": vol, "turnover": 0.0,
            "oi": oi, "chg_oi": chg, "underlying": und, "fmt": "udiff"}


class StockOptionParse(unittest.TestCase):
    def test_udiff_stock_options_only(self):
        text = NEW_CSV                                  # its one STO row is RELIANCE 3200 CE
        stk, fmt = nse_fo.parse_stock_options(text)
        self.assertEqual([(r["symbol"], r["strike"], r["type"]) for r in stk], [("RELIANCE", 3200.0, "CE")])
        self.assertEqual(stk[0]["underlying"], 3205.0)
        self.assertEqual(nse_fo.parse_options(text)[0], [])           # no index options in this sample

    def test_old_format_stock_options_only(self):
        text = OLD_CSV
        stk, fmt = nse_fo.parse_stock_options(text)
        self.assertEqual([(r["symbol"], r["strike"], r["type"]) for r in stk], [("ACC", 1300.0, "CE")])
        self.assertEqual(fmt, "old")
        self.assertEqual(len(nse_fo.parse_options(OLD_OPT_CSV)[0]), 5)   # index options unchanged

    def test_stock_filter_uses_the_future_close_as_level(self):
        text = NEW_CSV
        recs_fut = nse_fo.parse_rows(text)[0]
        agg = nse_fo.aggregate(recs_fut, date(2024, 7, 8), "udiff")
        stk = nse_fo.filter_options(nse_fo.parse_stock_options(text)[0], agg, date(2024, 7, 8), "udiff")
        self.assertEqual(len(stk), 1)            # 3200 is within 8% of the 3,230 near-month close
        self.assertEqual(stk[0]["underlying"], 3210.0)   # the near-month future close, not UndrlygPric 3205


class Reading(unittest.TestCase):
    def test_oi_and_premium_directions(self):
        self.assertEqual(nse_fo.read_side("CE", 500, 4.0), "call buying")
        self.assertEqual(nse_fo.read_side("CE", 500, -4.0), "call writing")
        self.assertEqual(nse_fo.read_side("CE", -500, 4.0), "call short covering")
        self.assertEqual(nse_fo.read_side("CE", -500, -4.0), "call long unwinding")
        self.assertEqual(nse_fo.read_side("PE", 500, -4.0), "put writing")
        self.assertEqual(nse_fo.read_side("PE", 0, 4.0), "no change")


class StoreAndCompare(unittest.TestCase):
    def fake_factory(self):
        day1 = [row("2026-12-03", "2026-12-29", 2750, "CE", 60, 1000, 0, 10),
                row("2026-12-03", "2026-12-29", 2800, "CE", 30, 500, 0, 5),
                row("2026-12-03", "2026-12-29", 2700, "PE", 40, 800, 0, 0)]
        day2 = [row("2026-12-04", "2026-12-29", 2750, "CE", 55, 1600, 0, 20, und=2761.1),
                row("2026-12-04", "2026-12-29", 2800, "CE", 35, 300, 0, 4, und=2761.1),
                row("2026-12-04", "2026-12-29", 2700, "PE", 40, 800, 0, 0, und=2761.1)]
        by_day = {"2026-12-03": day1, "2026-12-04": day2}

        def fake(day, stk=False):
            rows = by_day.get(day.isoformat(), [])
            return ([], [], rows, "ok") if stk else ([], [], "ok")
        return fake

    def test_fetch_stores_stock_options_and_compares_days(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            with mock.patch.object(nse_fo, "FO_DIR", tmp), mock.patch.object(nse_fo, "STATUS_FILE", tmp / "status.csv"):
                with mock.patch.object(nse_fo, "fetch_day_all", side_effect=self.fake_factory()) as m:
                    quiet = dict(sleep_sec=0, log=lambda *a: None, sleep=lambda s: None)
                    nse_fo.fetch_range(date(2026, 12, 3), date(2026, 12, 4), want=("stk",), **quiet)
                    self.assertEqual(m.call_count, 2)
                    nse_fo.fetch_range(date(2026, 12, 3), date(2026, 12, 4), want=("stk",), **quiet)
                    self.assertEqual(m.call_count, 2)            # nothing fetched again
                self.assertFalse((tmp / "fut_2026.csv").exists())  # futures were not asked for
                self.assertEqual(len(nse_fo.load_options("MANKIND", prefix="stkopt_")), 6)
                self.assertTrue((tmp / "status_stk.csv").exists())

                m2 = nse_fo.strike_moves("MANKIND", date(2026, 12, 4), date(2026, 12, 3), store="stkopt_")
                reads = {(r["type"], r["strike"]): r["read"] for _, r in m2.iterrows()}
                self.assertEqual(reads[("CE", 2750.0)], "call writing")
                self.assertEqual(reads[("CE", 2800.0)], "call short covering")
                self.assertEqual(reads[("PE", 2700.0)], "no trades")
                self.assertEqual(m2.iloc[0]["strike"], 2750.0)  # biggest OI change first
                self.assertAlmostEqual(float(m2.iloc[0]["underlying"]), 2761.1)


if __name__ == "__main__":
    unittest.main()
