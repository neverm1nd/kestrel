"""
Tests for the NSE F&O bhavcopy reader, the membership list and the OI buildup backtest.
Offline: synthetic files and prices only.
"""
import io
import math
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from levels import nse_fo
from levels import oi_backtest as ob
from levels.core import Instrument, Params, clean_daily
from levels.universe import membership_mask

OLD_CSV = """INSTRUMENT,SYMBOL,EXPIRY_DT,STRIKE_PR,OPTION_TYP,OPEN,HIGH,LOW,CLOSE,SETTLE_PR,CONTRACTS,VAL_INLAKH,OPEN_INT,CHG_IN_OI,TIMESTAMP,
FUTSTK,ACC,28-Jan-2016,0,XX,1300,1310,1290,1305.5,1305.5,1000,3263.75,1500000,25000,05-JAN-2016,
FUTSTK,ACC,25-Feb-2016,0,XX,1310,1320,1300,1312.0,1312.0,100,328.0,200000,5000,05-JAN-2016,
OPTSTK,ACC,28-Jan-2016,1300,CE,20,25,18,22,22,500,10,90000,1000,05-JAN-2016,
FUTIDX,NIFTY,28-Jan-2016,0,XX,7800,7850,7780,7820,7820,200000,780000,20000000,-100000,05-JAN-2016,
"""
NEW_CSV = """TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks,Rsvd1,Rsvd2,Rsvd3,Rsvd4
2024-07-08,2024-07-08,FO,NSE,STF,1,,RELIANCE,,2024-07-25,2024-07-25,,,RELIANCE24JULFUT,3200,3220,3190,3210,3210,3195,3205,3210,40000000,-500000,8000000,25680000000,100,F1,250,,,,,
2024-07-08,2024-07-08,FO,NSE,STF,2,,RELIANCE,,2024-08-29,2024-08-29,,,RELIANCE24AUGFUT,3220,3240,3210,3230,3230,3215,3205,3230,5000000,600000,900000,2907000000,20,F1,250,,,,,
2024-07-08,2024-07-08,FO,NSE,STO,3,,RELIANCE,,2024-07-25,2024-07-25,3200,CE,RELIANCE24JUL3200CE,50,60,45,55,55,50,3205,55,100000,1000,5000,1000000,5,F1,250,,,,,
2024-07-08,2024-07-08,FO,NSE,IDF,4,,NIFTY,,2024-07-25,2024-07-25,,,NIFTY24JULFUT,24400,24450,24350,24420,24420,24380,24320,24420,13000000,200000,5000000,122100000000,500,F1,25,,,,,
"""


OLD_OPT_CSV = OLD_CSV + """OPTIDX,NIFTY,28-Jan-2016,7800,CE,60,70,50,65,65,9000,70000,800000,5000,05-JAN-2016,
OPTIDX,NIFTY,28-Jan-2016,7700,PE,40,45,30,35,35,8000,60000,700000,4000,05-JAN-2016,
OPTIDX,NIFTY,28-Jan-2016,6500,PE,1,1,1,1,1,0,0,0,0,05-JAN-2016,
OPTIDX,NIFTY,28-Jan-2016,9000,CE,0.5,0.5,0.5,0.5,0.5,10,1,500,0,05-JAN-2016,
OPTIDX,NIFTY,31-Mar-2016,7800,CE,200,210,190,205,205,100,800,9000,10,05-JAN-2016,
OPTIDX,BANKEX,28-Jan-2016,20000,CE,1,1,1,1,1,1,1,1,1,05-JAN-2016,
"""


def zipped(text: str, name: str = "bhav.csv") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, text)
    return buf.getvalue()


class ParseTests(unittest.TestCase):
    def test_old_format_futures_only_and_totals(self):
        rows, fmt = nse_fo.parse_rows(OLD_CSV)
        self.assertEqual(fmt, "old")
        self.assertEqual(len(rows), 3)  # option row ignored
        agg = {r["symbol"]: r for r in nse_fo.aggregate(rows, date(2016, 1, 5), fmt)}
        acc = agg["ACC"]
        self.assertEqual(acc["kind"], "STK")
        self.assertEqual(acc["oi"], 1_700_000)
        self.assertEqual(acc["chg_oi"], 30_000)
        self.assertAlmostEqual(acc["turnover"], (3263.75 + 328.0) * 1e5)  # lakhs to rupees
        self.assertEqual(acc["near_expiry"], "2016-01-28")
        self.assertEqual(acc["near_close"], 1305.5)
        self.assertEqual(agg["NIFTY"]["kind"], "IDX")

    def test_udiff_format(self):
        rows, fmt = nse_fo.parse_rows(NEW_CSV)
        self.assertEqual(fmt, "udiff")
        agg = {r["symbol"]: r for r in nse_fo.aggregate(rows, date(2024, 7, 8), fmt)}
        rel = agg["RELIANCE"]
        self.assertEqual(rel["oi"], 45_000_000)
        self.assertEqual(rel["chg_oi"], 100_000)
        self.assertAlmostEqual(rel["turnover"], 25_680_000_000 + 2_907_000_000)
        self.assertEqual(rel["near_expiry"], "2024-07-25")
        self.assertEqual(agg["NIFTY"]["kind"], "IDX")

    def test_url_choice_by_date(self):
        self.assertIn("archives.nseindia.com/content/historical/DERIVATIVES/2016/JAN/fo05JAN2016bhav",
                      nse_fo.urls_for(date(2016, 1, 5))[0])
        self.assertIn("BhavCopy_NSE_FO_0_0_0_20240708_F_0000", nse_fo.urls_for(date(2024, 7, 8))[0])

    def test_fetch_day_and_holiday(self):
        with mock.patch.object(nse_fo, "_get", side_effect=lambda url: zipped(OLD_CSV) if "archives" in url else None):
            rows, status = nse_fo.fetch_day(date(2016, 1, 5))
        self.assertEqual(status, "ok")
        self.assertEqual({r["symbol"] for r in rows}, {"ACC", "NIFTY"})
        with mock.patch.object(nse_fo, "_get", return_value=None):
            self.assertEqual(nse_fo.fetch_day(date(2016, 1, 26)), ([], "holiday"))


class OptionParseTests(unittest.TestCase):
    def test_old_format_options_filtered(self):
        opts, fmt = nse_fo.parse_options(OLD_OPT_CSV)
        self.assertEqual(len(opts), 5)  # BANKEX is not an NSE index option we keep
        agg = nse_fo.aggregate(nse_fo.parse_rows(OLD_OPT_CSV)[0], date(2016, 1, 5), fmt)
        kept = nse_fo.filter_options(opts, agg, date(2016, 1, 5), fmt)
        # kept: 7800 CE and 7700 PE. Dropped: 6500 PE (no trades or OI, and far), 9000 CE (over 8% away),
        # March expiry (over 45 days)
        self.assertEqual(sorted((k["strike"], k["type"]) for k in kept), [(7700.0, "PE"), (7800.0, "CE")])
        self.assertEqual(kept[0]["underlying"], 7820.0)  # near-month future close

    def test_udiff_options_use_future_close_as_level(self):
        text = NEW_CSV + "2024-07-08,2024-07-08,FO,NSE,IDO,9,,NIFTY,,2024-07-11,2024-07-11,24400,CE,NIFTY24JUL24400CE,120,150,100,130,130,110,24320,130,5000000,100000,9000000,1170000000,900,F1,25,,,,,\n"
        opts, fmt = nse_fo.parse_options(text)
        agg = nse_fo.aggregate(nse_fo.parse_rows(text)[0], date(2024, 7, 8), fmt)
        kept = nse_fo.filter_options(opts, agg, date(2024, 7, 8), fmt)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["underlying"], 24420.0)
        self.assertEqual(kept[0]["expiry"], "2024-07-11")


class FetchRangeTests(unittest.TestCase):
    def test_resumes_without_refetching(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            with mock.patch.object(nse_fo, "FO_DIR", tmp), mock.patch.object(nse_fo, "STATUS_FILE", tmp / "status.csv"):
                calls = []

                def fake(day):
                    calls.append(day)
                    if day == date(2016, 1, 26):
                        return [], [], "holiday"
                    agg = nse_fo.aggregate(nse_fo.parse_rows(OLD_CSV)[0], day, "old")
                    return agg, nse_fo.filter_options(nse_fo.parse_options(OLD_OPT_CSV)[0], agg, day, "old"), "ok"

                with mock.patch.object(nse_fo, "fetch_day_all", side_effect=fake):
                    c = nse_fo.fetch_range(date(2016, 1, 25), date(2016, 1, 29), sleep_sec=0, log=lambda *a: None,
                                           sleep=lambda s: None)
                    self.assertEqual((c["ok"], c["holiday"]), (4, 1))
                    n = len(calls)
                    nse_fo.fetch_range(date(2016, 1, 25), date(2016, 1, 29), sleep_sec=0, log=lambda *a: None,
                                       sleep=lambda s: None)
                    self.assertEqual(len(calls), n)  # nothing fetched again
                stored = pd.read_csv(tmp / "fut_2016.csv")
                self.assertEqual(len(stored), 8)  # 4 days x (ACC, NIFTY)
                opts = pd.read_csv(tmp / "opt_2016.csv.gz", compression="gzip")  # several gzip members
                self.assertEqual(len(opts), 3 * 2)  # 2 kept per day; on 29 Jan the Jan expiry has passed

    def test_options_added_later_without_refetching_futures_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            with mock.patch.object(nse_fo, "FO_DIR", tmp), mock.patch.object(nse_fo, "STATUS_FILE", tmp / "status.csv"):
                def fake(day):
                    agg = nse_fo.aggregate(nse_fo.parse_rows(OLD_CSV)[0], day, "old")
                    return agg, nse_fo.filter_options(nse_fo.parse_options(OLD_OPT_CSV)[0], agg, day, "old"), "ok"
                quiet = dict(sleep_sec=0, log=lambda *a: None, sleep=lambda s: None)
                with mock.patch.object(nse_fo, "fetch_day_all", side_effect=fake) as m:
                    nse_fo.fetch_range(date(2016, 1, 4), date(2016, 1, 8), want=("fut",), **quiet)
                    self.assertFalse((tmp / "opt_2016.csv.gz").exists())
                    nse_fo.fetch_range(date(2016, 1, 4), date(2016, 1, 8), **quiet)   # both: options pending
                    self.assertEqual(m.call_count, 10)
                    nse_fo.fetch_range(date(2016, 1, 4), date(2016, 1, 8), **quiet)   # nothing left
                    self.assertEqual(m.call_count, 10)
                self.assertEqual(len(pd.read_csv(tmp / "fut_2016.csv")), 10)  # futures not written twice
                self.assertEqual(len(pd.read_csv(tmp / "opt_2016.csv.gz", compression="gzip")), 10)


class MembershipTests(unittest.TestCase):
    def test_periods_and_mask(self):
        d1 = pd.bdate_range("2020-01-01", "2020-03-31")
        d2 = pd.bdate_range("2020-06-01", "2020-12-31")
        df = pd.DataFrame({"date": list(d1) + list(d2) + list(pd.bdate_range("2020-01-01", "2020-12-31")),
                           "symbol": ["AAA"] * (len(d1) + len(d2)) + ["BBB"] * len(pd.bdate_range("2020-01-01", "2020-12-31")),
                           "kind": "STK"})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "m.csv"
            self.assertEqual(nse_fo.build_membership(df, path), 3)
            m = pd.read_csv(path, keep_default_na=False)
            aaa = m[m.symbol == "AAA"]
            self.assertEqual(list(aaa["from"]), ["2020-01-01", "2020-06-01"])
            self.assertEqual(list(aaa["to"]), ["2020-03-31", ""])  # still a member at the end
        members = pd.DataFrame({"symbol": ["AAA", "AAA"], "from": pd.to_datetime(["2020-01-01", "2020-06-01"]),
                                "to": pd.to_datetime(["2020-03-31", "2100-01-01"])})
        rows = pd.DataFrame({"symbol": ["AAA", "AAA", "AAA", "NIFTY"],
                             "date": pd.to_datetime(["2020-02-03", "2020-04-15", "2020-07-01", "2020-04-15"])})
        self.assertEqual(list(membership_mask(rows, members)), [True, False, True, True])

    def test_dates_before_coverage_are_kept(self):
        members = pd.DataFrame({"symbol": ["AAA", "BBB"], "from": pd.to_datetime(["2025-11-03", "2026-02-02"]),
                                "to": pd.to_datetime(["2100-01-01", "2100-01-01"])})
        rows = pd.DataFrame({"symbol": ["AAA", "BBB", "BBB"],
                             "date": pd.to_datetime(["2020-05-04", "2020-05-04", "2025-12-01"])})
        # before 2025-11-03 nothing is known: keep; BBB in Dec 2025 is known to be outside F&O: drop
        self.assertEqual(list(membership_mask(rows, members)), [True, True, False])


def synth_pair(seed=1, n_events=40, effect=0.0):
    """Daily prices plus a futures summary, with planted long-buildup days; `effect` adds drift after them."""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2016-01-01", "2024-12-31")
    r = rng.normal(0.0002, 0.015, len(dates))
    turnover = rng.lognormal(20, 0.3, len(dates))
    chg = rng.normal(0, 0.01, len(dates))
    event_days = rng.choice(np.arange(300, len(dates) - 80), n_events, replace=False)
    for t in event_days:
        r[t] = 0.025
        chg[t] = 0.10
        turnover[t] *= 3.5
        r[t + 1:t + 21] += effect
    c = 100 * np.exp(np.cumsum(r))
    o = np.r_[c[0], c[:-1]] * np.exp(rng.normal(0, 0.002, len(c)))
    h = np.maximum(o, c) * 1.006
    lo = np.minimum(o, c) * 0.994
    daily = clean_daily(pd.DataFrame({"open": o, "high": h, "low": lo, "close": c,
                                      "volume": rng.lognormal(12, 0.4, len(c))}, index=dates))
    oi = 1e6 * np.exp(np.cumsum(np.log1p(chg)))
    prev = np.r_[oi[0] / (1 + chg[0]), oi[:-1]]
    fo = pd.DataFrame({"date": dates, "symbol": "SYN", "kind": "STK", "oi": oi, "chg_oi": oi - prev,
                       "turnover": turnover, "near_expiry": dates + pd.Timedelta(days=10)})
    return daily, fo, dates[event_days]


class OIRuleTests(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(ob.classify(1.0, 0.08, 3.0), "long_buildup_bigvol")
        self.assertEqual(ob.classify(1.0, 0.08, 1.2), "long_buildup_ordvol")
        self.assertEqual(ob.classify(-1.0, 0.08, 3.0), "short_buildup_bigvol")
        self.assertEqual(ob.classify(1.0, -0.08, 3.0), "short_covering_bigvol")
        self.assertEqual(ob.classify(-1.0, -0.08, 1.0), "long_unwinding_ordvol")
        self.assertIsNone(ob.classify(0.2, 0.08, 3.0))   # price move too small
        self.assertIsNone(ob.classify(1.0, 0.02, 3.0))   # OI change too small
        self.assertIsNone(ob.classify(1.0, 0.95, 3.0))   # data anomaly
        self.assertIsNone(ob.classify(1.0, 0.08, math.nan))

    def test_prepare_fo_turnover_excludes_today_and_expiry_days(self):
        dates = pd.bdate_range("2024-01-01", periods=30)
        near = [pd.Timestamp("2024-01-25")] * 19 + [pd.Timestamp("2024-02-29")] * 11
        fo = pd.DataFrame({"date": dates, "oi": 1000.0, "chg_oi": 100.0, "turnover": [1.0] * 25 + [10.0] + [1.0] * 4,
                           "near_expiry": near})
        p = ob.prepare_fo(fo)
        self.assertAlmostEqual(p["oi_pct"].iloc[5], 100 / 900)
        self.assertEqual(p["turn_ratio"].iloc[25], 10.0)
        self.assertTrue(math.isnan(p["turn_ratio"].iloc[10]))
        self.assertTrue(p.loc["2024-01-24", "excluded"])   # within 3 days of expiry
        self.assertTrue(p.loc["2024-01-26", "excluded"])   # first day after the roll
        self.assertFalse(p.loc["2024-01-10", "excluded"])

    def test_event_replay(self):
        daily, fo, _ = synth_pair(2)
        prep = ob.prepare_fo(fo)
        full = ob.generate_oi_events(Instrument("SYN", daily), prep)
        self.assertGreater(len(full), 20)
        for t in pd.to_datetime(["2019-06-14", "2021-03-03", "2023-11-30"]):
            got = ob.generate_oi_events(Instrument("SYN", daily.loc[:t]), ob.prepare_fo(fo[fo.date <= t]))
            want = [e for e in full if e["date"] <= t]
            self.assertEqual([(e["label"], e["i"]) for e in want], [(e["label"], e["i"]) for e in got])

    def test_planted_events_detected(self):
        daily, fo, planted = synth_pair(3)
        events = ob.generate_oi_events(Instrument("SYN", daily), ob.prepare_fo(fo))
        big = {e["date"] for e in events if e["label"] == "long_buildup_bigvol"}
        self.assertGreaterEqual(len(big & set(planted)), int(0.6 * len(planted)))  # some fall on expiry days


class OIPipelineTests(unittest.TestCase):
    def test_finds_a_planted_effect_and_not_a_missing_one(self):
        from levels import stats
        nifty = synth_pair(99)[0]
        for effect, expect in ((0.004, True), (0.0, False)):
            items = []
            for k in range(6):
                daily, fo, _ = synth_pair(10 + k, n_events=60, effect=effect)
                items.append((f"S{k}", "stock", daily, fo.assign(symbol=f"S{k}")))
            ev, bs, err = ob.run_oi_backtest(items, Params(), "2016-03-01", None, nifty, None)
            self.assertEqual(err, {})
            s = stats.summarize(ev, bs, B=300)
            row = s[(s.label == "long_buildup_bigvol") & (s.horizon == 20)].iloc[0]
            if expect:
                self.assertGreater(row["diff"], 0.5)
                self.assertLess(row["q"], 0.05)
            else:
                self.assertGreater(row["q"], 0.05)
            vol = ob.volume_effect(ev, B=200)
            self.assertEqual(set(vol["pattern"]), set(ob.BASE_DIRECTION))


if __name__ == "__main__":
    unittest.main()


class InsightTests(unittest.TestCase):
    def test_verdict_rules(self):
        from levels.insights import verdict
        self.assertEqual(verdict(0.01, 0.4, 500, 8, 9, 5, 6), "Held up")
        self.assertEqual(verdict(0.01, 0.4, 150, 8, 9, 5, 6), "Worth watching")     # too few events to hold up
        self.assertEqual(verdict(0.01, 0.4, 500, 5, 9, 5, 6), "No reliable edge")   # inconsistent years
        self.assertEqual(verdict(0.10, 0.2, 500, 6, 9, 3, 6), "Worth watching")
        self.assertEqual(verdict(0.01, -0.4, 500, 1, 9, 1, 6), "Opposite of the usual reading")
        self.assertEqual(verdict(0.60, 0.1, 5000, 9, 9, 6, 6), "No reliable edge")
        self.assertEqual(verdict(None, None, 0, 0, 0, 0, 0), "No reliable edge")

    def test_build_reads_like_a_sentence(self):
        from levels.insights import build
        bt = {"available": True, "run": "oi_20260101_0000", "meta": [], "volume_effect": [
                  {"pattern": "long_buildup", "horizon": 20, "diff": 0.3, "q": 0.01}],
              "summary": [{"label": "long_buildup_bigvol", "tf": "-", "horizon": 20, "n_events": 900, "q": 0.01,
                           "diff": 0.5, "exret_raw_event": 1.4, "exret_raw_baseline": 0.3}],
              "by_year": [{"label": "long_buildup_bigvol", "tf": "-", "year": y, "mean_event_h20": 0.5,
                           "mean_baseline_h20": 0.1} for y in range(2016, 2025)],
              "walkforward": [{"label": "long_buildup_bigvol", "tf": "-", "test_years": 6, "years_positive": 5}]}
        out = build(bt)
        c = out["cards"][0]
        self.assertEqual(c["verdict"], "Held up")
        self.assertIn("+1.4% against NIFTY", c["text"])
        self.assertIn("9 of 9 years", c["text"])
        self.assertIn("more reliable", out["volume"][0])
        self.assertTrue(out["headline"].startswith("1 of 1"))
