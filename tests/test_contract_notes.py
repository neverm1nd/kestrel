"""Contract-note parsing and realised P&L (synthetic text in Zerodha's layout)."""
import unittest
from datetime import date

from core import contract_notes as cn

HEAD = "Trade Date: {d}\nUCC: XX0000\nI / We have this day done by your order and on your account the following transactions:\n"
TAIL = ("1 WAP (Weighted Average Price) = Total buy/sell trade value\n"
        "NCL-Cash NCL-F&O NET TOTAL\nPay in/Pay out obligation (₹) 0.00 {ob} {ob}\n"
        "Net amount receivable/(payable by client) (₹) 0.00 {net} {net}\n")


def note(d, rows, ob, net):
    return HEAD.format(d=d) + "Derivatives\nRemarks\n" + "\n".join(rows) + "\n" + TAIL.format(ob=ob, net=net)


class Parse(unittest.TestCase):
    def test_rows_wrapped_names_carry_lines_and_charges(self):
        t = note("02/12/2026", [
            "BANKNIFTY26DEC62800PE - \nNSE\nB 60 819.55 0.3333 819.8833 −49193.0000",
            "BANKNIFTY26DEC62800PE - NSE S 60 675.10 0.3333 674.7667 40486.0000",
            "GOLDM26DECFUT - MCX B 150 134624.00 0.0000 134624.0000 134304.00 93960.0000",   # carry mark
            "NIFTY26NOV25350CE- / - \nNSE\nS 2600 0.00 0.0000 0.0000 0.0000"],             # expiry at 0
            "(8687.00)", "(8900.50)")
        n = cn.parse(t)
        self.assertEqual(n.day, date(2026, 12, 2))
        self.assertEqual(n.trades, [("BANKNIFTY26DEC62800PE:NSE", "B", 60, 819.55),
                                    ("BANKNIFTY26DEC62800PE:NSE", "S", 60, 675.10),
                                    ("NIFTY26NOV25350CE:NSE", "S", 2600, 0.0)])
        self.assertAlmostEqual(n.charges, 213.5)

    def test_equity_row(self):
        t = note("18/11/2026", ["INE000A01024 NSE 1000 2092.0000 0.0200 2092.0200 2092020.00 1000 2085.0000 0.0200 "
                                "2084.9800 2084980.00 0 −7040.00"], "(7000.00)", "(7100.00)")
        self.assertEqual(cn.parse(t).trades, [("INE000A01024:EQ", "B", 1000, 2092.0), ("INE000A01024:EQ", "S", 1000, 2085.0)])


class Realise(unittest.TestCase):
    def test_intraday_then_fifo_across_days(self):
        a = cn.Note(date(2026, 11, 16), "X", "mcx", [("G:MCX", "B", 210, 100.0), ("G:MCX", "S", 60, 110.0)], 0, -10)
        b = cn.Note(date(2026, 11, 17), "X", "mcx", [("G:MCX", "B", 60, 90.0), ("G:MCX", "S", 210, 95.0)], 0, -20)
        days, open_pos, _ = cn.realise([a, b])
        self.assertAlmostEqual(days[date(2026, 11, 16)]["mcx"], 600.0)          # 60 x (110 - 100)
        self.assertAlmostEqual(days[date(2026, 11, 17)]["mcx"], 300.0 - 750.0)  # 60 x 5, then 150 x (95 - 100)
        self.assertAlmostEqual(days[date(2026, 11, 17)]["charges_mcx"], 20.0)
        self.assertEqual(open_pos, {})

    def test_short_then_cover(self):
        a = cn.Note(date(2026, 11, 30), "X", "fo", [("O:NSE", "S", 500, 800.0)], 0, 0)
        b = cn.Note(date(2026, 12, 1), "X", "fo", [("O:NSE", "B", 500, 600.0)], 0, 0)
        days, open_pos, _ = cn.realise([a, b])
        self.assertEqual(days[date(2026, 11, 30)]["fo"], 0.0)
        self.assertEqual(days[date(2026, 12, 1)]["fo"], 100000.0)
        self.assertEqual(open_pos, {})
