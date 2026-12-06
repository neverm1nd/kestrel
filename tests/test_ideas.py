"""Idea reader: post parsing, Kestrel's checks, scoring and scorecards (no Claude or network calls)."""
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from scanner import ideas


def prices(n=120, start=100.0, step=0.5, seed=1):
    rng = np.random.default_rng(seed)
    c = start + step * np.arange(n) + rng.normal(0, 0.3, n)
    idx = pd.bdate_range("2026-06-01", periods=n)
    return pd.DataFrame({"open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 1e6}, index=idx)


def fut_frame(oi_start, oi_end, p_start, p_end, n=11):
    return pd.DataFrame({"date": pd.bdate_range("2026-11-20", periods=n), "oi": np.linspace(oi_start, oi_end, n),
                         "near_close": np.linspace(p_start, p_end, n), "near_expiry": "2026-12-29"})


def ctx(**kw):
    px = kw.pop("px", prices())
    base = {"symbol": "ABC", "is_index": False, "px": px, "nifty": prices(step=0.1)["close"], "scan": {}, "fut": None,
            "opt": None, "deliv": None, "mwpl": None, "chain": None, "positions": [], "live": None,
            "today": date(2026, 12, 7)}
    base.update(kw)
    return base


class Parsing(unittest.TestCase):
    def test_x_links(self):
        t = "look https://x.com/someone/status/123?s=20 and (https://twitter.com/a/status/9)."
        self.assertEqual(ideas.x_links(t), ["https://x.com/someone/status/123?s=20", "https://twitter.com/a/status/9"])
        self.assertEqual(ideas.x_links("no link"), [])

    def test_oembed_text(self):
        h = '<blockquote class="twitter-tweet"><p lang="en" dir="ltr">Cup &amp; handle on <a href="#">$TATAMOTORS</a><br>above 1020</p>&mdash; A (@a)</blockquote>'
        self.assertEqual(ideas.oembed_text(h), "Cup & handle on $TATAMOTORS\nabove 1020")

    def test_cost(self):
        self.assertAlmostEqual(ideas.cost_inr("claude-sonnet-5-5", 1_000_000, 0), 2.0 * ideas.USD_INR, places=1)
        self.assertLess(ideas.cost_inr("claude-sonnet-5-5", 8000, 1500), 5)

    def test_cost_text(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "u.csv"
            u = mock.Mock(input_tokens=8000, output_tokens=1000, cache_read_input_tokens=0, cache_creation_input_tokens=0)
            ideas.log_usage("read post", "claude-sonnet-5-5", u, 1, p)
            ideas.log_usage("overall", "claude-sonnet-5-5", u, 1, p)
            t = ideas.cost_text(date.today(), p)
            self.assertIn("2 calls", t)
            self.assertIn("read post", t)


class Wants(unittest.TestCase):
    def setUp(self):
        ideas._pending = {}

    def test_kinds(self):
        self.assertTrue(ideas.wants({"photo": [{"file_id": "a"}]}))
        self.assertTrue(ideas.wants({"text": "https://x.com/a/status/1"}))
        self.assertTrue(ideas.wants({"text": "/idea TCS bullish"}))
        self.assertFalse(ideas.wants({"text": "/ideas stats"}))
        self.assertFalse(ideas.wants({"text": "hello"}))
        self.assertTrue(ideas.wants({"document": {"file_id": "d", "mime_type": "image/png"}}))

    def test_view_while_pending(self):
        ideas._pending = {"at": 1000.0, "post": {}, "images": []}
        self.assertTrue(ideas.wants({"text": "bullish above 1020"}, now=1100.0))
        self.assertFalse(ideas.wants({"text": "/status"}, now=1100.0))
        self.assertFalse(ideas.wants({"text": "bullish"}, now=1000.0 + ideas.VIEW_WAIT_SEC + 1))


class Flow(unittest.TestCase):
    def setUp(self):
        ideas._pending = {}

    def test_post_then_view(self):
        bot = mock.Mock()
        with mock.patch.object(ideas, "download", return_value=b"img"), \
                mock.patch.object(ideas, "analyse", return_value="CARD") as an:
            r = ideas.on_message(bot, {"photo": [{"file_id": "s"}, {"file_id": "big"}]}, now=1000.0)
            self.assertIn("What's your view", r)
            an.assert_not_called()
            r = ideas.on_message(bot, {"text": "bullish above 1020"}, now=1010.0)
            self.assertEqual(r, "CARD")
            post, view, imgs = an.call_args[0][:3]
            self.assertEqual(view, "bullish above 1020")
            self.assertEqual(imgs, [b"img"])
        self.assertEqual(ideas._pending, {})

    def test_caption_is_the_view(self):
        with mock.patch.object(ideas, "download", return_value=b"img"), \
                mock.patch.object(ideas, "fetch_post", return_value={"author": "@a", "text": "t"}), \
                mock.patch.object(ideas, "analyse", return_value="CARD") as an:
            r = ideas.on_message(mock.Mock(), {"photo": [{"file_id": "x"}],
                                               "caption": "https://x.com/a/status/1 I think it breaks 1020"})
            self.assertEqual(r, "CARD")
            post, view, _ = an.call_args[0][:3]
            self.assertEqual(post["author"], "@a")
            self.assertEqual(view, "I think it breaks 1020")

    def test_skip(self):
        ideas._pending = {"at": 1.0, "post": {"text": "p"}, "images": []}
        with mock.patch.object(ideas, "analyse", return_value="CARD") as an:
            ideas.on_message(mock.Mock(), {"text": "skip"}, now=2.0)
            self.assertEqual(an.call_args[0][1], "")

    def test_idea_command(self):
        with mock.patch.object(ideas, "analyse", return_value="CARD") as an:
            self.assertEqual(ideas.on_message(mock.Mock(), {"text": "/idea TCS bearish below 3000"}), "CARD")
            self.assertEqual(an.call_args[0][1], "TCS bearish below 3000")
            self.assertIn("Send /idea", ideas.on_message(mock.Mock(), {"text": "/idea"}))


    def test_watchlist_post(self):
        ex = {"symbol": "", "kind": "none", "also_mentioned": ["SYNCOMF", "MANKIND", "akums", "NIFTY", "MANKIND"],
              "post_direction": "bullish", "user_direction": "none"}
        seen = []

        def fake_context(sym, kite=None):
            seen.append(sym)
            return ctx(symbol=sym, is_index=sym == "NIFTY")
        with mock.patch.object(ideas, "extract", return_value=ex), \
                mock.patch.object(ideas, "_fno_symbols", return_value=["MANKIND", "TCS"]), \
                mock.patch.object(ideas, "context", side_effect=fake_context), \
                mock.patch.object(ideas, "save") as save, \
                mock.patch.object(ideas, "load", return_value=[]):
            out = ideas.analyse({"text": "breakout watchlist", "author": "@x"}, "", [])
        self.assertEqual(sorted(seen), ["MANKIND", "NIFTY"])
        save.assert_not_called()
        self.assertIn("Watchlist from @x: 4 names, 2 in F&O. Read as bullish", out)
        self.assertIn("MANKIND", out)
        self.assertIn("for, ", out)
        self.assertIn("Not in F&O, so Kestrel has no data: SYNCOMF, AKUMS", out)
        self.assertIn("Nothing from this list is saved", out)

    def test_watchlist_no_data_and_failures(self):
        def fake_context(sym, kite=None):
            if sym == "TCS":
                raise RuntimeError("boom")
            return ctx(symbol=sym, px=prices(n=10))         # too short to check
        with mock.patch.object(ideas, "_fno_symbols", return_value=["TCS", "MANKIND"]), \
                mock.patch.object(ideas, "context", side_effect=fake_context):
            out = ideas.watchlist(["TCS", "MANKIND"], 1)
        self.assertIn("No price history: TCS, MANKIND.", out)
        self.assertNotIn("Send /idea", out)

    def test_watchlist_detection(self):
        self.assertEqual(ideas._watch_names("RELIANCE", {"kind": "stock", "also_mentioned": ["ONGC", "BPCL"]}), [])
        self.assertEqual(ideas._watch_names("", {"kind": "none", "also_mentioned": ["ONGC"]}), [])
        self.assertEqual(ideas._watch_names("", {"kind": "none", "also_mentioned": ["ONGC", "bpcl"]}), ["ONGC", "BPCL"])
        self.assertEqual(ideas._watch_names("RELIANCE", {"kind": "stock", "also_mentioned": ["A", "B", "C"]}),
                         ["RELIANCE", "A", "B", "C"])

class Checks(unittest.TestCase):
    def test_chasing_a_breakout(self):
        c = ctx()
        close = float(c["px"]["close"].iloc[-1])
        out = ideas.checks(c, 1, [{"price": close - 10, "role": "breakout", "source": "post"}], "days")
        self.assertTrue(any(x["key"] == "chase" and x["sign"] == -1 for x in out))

    def test_level_matches_kestrel_zone(self):
        c = ctx()
        close = float(c["px"]["close"].iloc[-1])
        c["scan"] = {"W_res_zone": f"{close + 2:.2f}-{close + 4:.2f}", "W_res_touches": 3}
        out = ideas.checks(c, 1, [{"price": close + 3, "role": "breakout", "source": "chart"}], "days")
        lv = [x for x in out if x["key"] == "level"][0]
        self.assertEqual(lv["sign"], 1)
        self.assertIn("weekly resistance zone", lv["text"])
        self.assertIn("3 touches", lv["text"])
        self.assertFalse(any(x["key"] == "room" for x in out))   # the stated level is that zone

    def test_zone_at_target_is_an_obstacle(self):
        c = ctx()
        close = float(c["px"]["close"].iloc[-1])
        c["scan"] = {"M_res_zone": f"{close + 20:.2f}-{close + 30:.2f}", "M_res_touches": 2}
        lv = [{"price": close + 25, "role": "target", "source": "post"}, {"price": close + 25, "role": "target", "source": "chart"}]
        out = [x for x in ideas.checks(c, 1, lv, "weeks") if x["key"] == "level"]
        self.assertEqual(len(out), 1)                          # duplicate level read once
        self.assertEqual(out[0]["sign"], 0)
        self.assertIn("may stall", out[0]["text"])

    def test_resistance_close_above(self):
        c = ctx()
        close = float(c["px"]["close"].iloc[-1])
        c["scan"] = {"D_res_zone": f"{close + 0.5:.2f}-{close + 1.5:.2f}"}
        out = ideas.checks(c, 1, [], "days")
        self.assertTrue(any(x["key"] == "room" and x["sign"] == -1 for x in out))

    def test_trend_and_direction(self):
        up = ideas.checks(ctx(), 1, [], "weeks")
        dn = ideas.checks(ctx(), -1, [], "weeks")
        self.assertEqual([x["sign"] for x in up if x["key"] == "trend"], [1])
        self.assertEqual([x["sign"] for x in dn if x["key"] == "trend"], [-1])
        none = ideas.checks(ctx(), 0, [], "weeks")
        self.assertTrue(all(x["sign"] == 0 for x in none if x["key"] in ("trend", "rs", "market")))

    def test_oi_buildup(self):
        out = ideas.checks(ctx(fut=fut_frame(1e6, 1.3e6, 100, 105)), 1, [], "weeks")
        oi = [x for x in out if x["key"] == "oi"][0]
        self.assertEqual(oi["sign"], 1)
        self.assertIn("long buildup", oi["text"])
        out = ideas.checks(ctx(fut=fut_frame(1e6, 1.3e6, 105, 100)), 1, [], "weeks")
        self.assertEqual([x["sign"] for x in out if x["key"] == "oi"], [-1])
        out = ideas.checks(ctx(fut=fut_frame(1e6, 1.02e6, 100, 105)), 1, [], "weeks")
        self.assertEqual([x["sign"] for x in out if x["key"] == "oi"], [0])

    def test_ban_and_mwpl(self):
        mw = pd.DataFrame({"date": [pd.Timestamp("2026-12-04")], "mwpl": [100.0], "oi": [85.0], "ban": [0]})
        out = ideas.checks(ctx(mwpl=mw), 1, [], "days")
        self.assertTrue(any(x["key"] == "ban" and x["sign"] == -1 and "85%" in x["text"] for x in out))
        mw["ban"] = 1
        out = ideas.checks(ctx(mwpl=mw), 1, [], "days")
        self.assertTrue(any("In the F&O ban" in x["text"] for x in out))

    def test_options_lean(self):
        opt = pd.DataFrame({"date": pd.bdate_range("2026-11-20", periods=11), "otm_ce_chg": 100.0, "otm_pe_chg": 900.0,
                            "ce_oi": 1000.0, "pe_oi": 1500.0})
        out = ideas.checks(ctx(opt=opt), 1, [], "days")
        o = [x for x in out if x["key"] == "options"][0]
        self.assertEqual(o["sign"], 1)
        self.assertIn("put/call OI 1.50", o["text"])

    def test_positions_and_no_history(self):
        out = ideas.checks(ctx(positions=[{"tradingsymbol": "ABC26DECFUT", "quantity": 50}]), 1, [], "days")
        self.assertTrue(any("You already hold: ABC26DECFUT +50" in x["text"] for x in out))
        out = ideas.checks(ctx(px=None), 1, [], "days")
        self.assertEqual(out[0]["key"], "data")

    def test_tally(self):
        self.assertEqual(ideas.tally([{"sign": 1}, {"sign": -1}, {"sign": 1}, {"sign": 0}]), (2, 1))


class Scoring(unittest.TestCase):
    def idea(self, d=1, **kw):
        base = {"id": 1, "direction": d, "kind": "stock", "ref_date": "2026-06-30", "ref_price": 100.0, "outcomes": {},
                "levels": [{"price": 103, "role": "target", "source": "post"}, {"price": 98, "role": "stop", "source": "post"}]}
        base.update(kw)
        return base

    def px(self):
        idx = pd.bdate_range("2026-06-29", periods=25)
        c = np.r_[99.0, 100.0, 101, 102, 104, 103, 105] .tolist() + [106.0] * 18
        return pd.DataFrame({"high": np.array(c) + 0.5, "low": np.array(c) - 0.5, "close": c}, index=idx)

    def test_horizons(self):
        out = ideas.score(self.idea(), self.px())
        self.assertEqual(out["1"]["ret"], 1.0)
        self.assertEqual(out["5"]["ret"], 5.0)
        self.assertTrue(out["5"]["target_hit"])
        self.assertFalse(out["5"]["stop_hit"])
        self.assertEqual(out["20"]["ret"], 6.0)

    def test_bearish_and_partial(self):
        out = ideas.score(self.idea(-1), self.px().iloc[:4])
        self.assertEqual(out["1"]["ret"], -1.0)
        self.assertNotIn("5", out)

    def test_vs_nifty(self):
        n = self.px()["close"] * 0 + 100.0
        n.iloc[2:] = 101.0
        out = ideas.score(self.idea(), self.px(), n)
        self.assertEqual(out["1"]["vs_nifty"], 0.0)          # stock +1%, NIFTY +1%

    def test_no_direction(self):
        self.assertEqual(ideas.score(self.idea(0), self.px()), {})

    def test_stats_and_list(self):
        rows = [
            {"id": 1, "created": "2026-12-01T10:00", "symbol": "ABC", "direction": 1, "author": "@a", "user_direction": "bullish",
             "conflict": False, "for": 3, "against": 1, "outcomes": {"5": {"ret": 2.0}}},
            {"id": 2, "created": "2026-12-02T10:00", "symbol": "XYZ", "direction": -1, "author": "@a", "user_direction": "bearish",
             "conflict": True, "for": 1, "against": 3, "outcomes": {"5": {"ret": -1.0}}},
            {"id": 3, "created": "2026-12-03T10:00", "symbol": "NIFTY", "direction": 1, "author": "", "user_direction": "none",
             "for": 2, "against": 2, "outcomes": {}},
        ]
        s = ideas.stats_text(rows)
        self.assertIn("All: 2 scored, right 50%", s)
        self.assertIn("Your views: 2 scored", s)
        self.assertIn("mostly for: 1 scored, right 100%", s)
        self.assertIn("@a: 2 ideas", s)
        lt = ideas.list_text(rows)
        self.assertIn("#3 2026-12-03 NIFTY bullish", lt)
        self.assertIn("+2.0% after 5", lt)

    def test_store_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "i.json"
            self.assertEqual(ideas.load(p), [])
            ideas.save([{"id": 1, "symbol": "₹"}], p)
            self.assertEqual(ideas.load(p)[0]["symbol"], "₹")


class Card(unittest.TestCase):
    def test_card(self):
        idea = {"id": 7, "symbol": "TATAMOTORS", "direction": 1, "user_direction": "bullish", "post_direction": "bearish",
                "conflict": True, "timeframe": "days", "levels": [{"price": 1020, "role": "breakout"}], "author": "@a",
                "post_summary": "Cup and handle.", "user_view_summary": "Breaks 1020 this week.",
                "checks": [{"sign": 1, "text": "for", "warn": False}, {"sign": -1, "text": "against", "warn": False},
                           {"sign": 0, "text": "event", "warn": True}], "verdict": "Wait for a close above 1,020."}
        t = ideas.card(idea)
        self.assertIn("#7 TATAMOTORS: your view bullish, days (breakout 1,020)", t)
        self.assertIn("you are bullish, the post is bearish", t)
        self.assertIn("✅ for", t)
        self.assertIn("❌ against", t)
        self.assertIn("⚠️ event", t)
        self.assertIn("Overall (1 for, 1 against): Wait", t)



class TelegramRouting(unittest.TestCase):
    def test_ideas_and_holds_commands_reach_their_handlers(self):
        from core import positional
        from scanner import telegram_ops
        with mock.patch.object(ideas, "command", return_value="IDEAS") as ic, \
                mock.patch.object(positional, "command", return_value="HOLDS"), \
                mock.patch.object(telegram_ops, "_kite", return_value=None):
            self.assertEqual(telegram_ops._on_command("/ideas"), "IDEAS")
            self.assertEqual(telegram_ops._on_command("/ideas stats"), "IDEAS")
            self.assertEqual(telegram_ops._on_command("/holds"), "HOLDS")
        self.assertEqual(ic.call_count, 2)


if __name__ == "__main__":
    unittest.main()
