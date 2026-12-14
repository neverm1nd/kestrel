"""Square-off split (MIS 15:12, NRML expiry day 15:15, NRML 1+ DTE kept) and expiry/DTE lookup."""
import unittest
from datetime import date, datetime

from scanner import eod_squareoff as eod
from scanner import position_expiry as pe
from scanner import options_chain as oc


class FakeKite:
    def __init__(self, positions, instruments=None, fail_instruments=False):
        self._pos = positions
        self._inst = instruments or []
        self._fail = fail_instruments

    def positions(self):
        return {"net": self._pos, "day": []}

    def instruments(self, exchange):
        if self._fail:
            raise RuntimeError("instrument API down")
        return [r for r in self._inst if r.get("exchange") == exchange]


def pos(sym, product, qty=-75, exch="NFO"):
    return {"tradingsymbol": sym, "exchange": exch, "product": product, "quantity": qty}


class ResetCaches(unittest.TestCase):
    def setUp(self):
        pe._map_cache.update(day=None, map=None)
        oc._instr_cache.update(day=None, rows=None)


class SymbolTests(ResetCaches):
    def test_weekly_december_symbol(self):
        # 26D15 = 15 Dec 2026 (D = December)
        self.assertEqual(pe.expiry_from_symbol("NIFTY26D1525000CE"), date(2026, 12, 15))

    def test_weekly_single_digit_and_letter_months(self):
        self.assertEqual(pe.expiry_from_symbol("NIFTY2610725000PE"), date(2026, 1, 7))  # 1 = January, 07
        self.assertEqual(pe.expiry_from_symbol("NIFTY26O0725000CE"), date(2026, 10, 7))  # O = October
        self.assertEqual(pe.expiry_from_symbol("NIFTY26N0525000CE"), date(2026, 11, 5))  # N = November

    def test_monthly_symbol_uses_earlier_of_last_tuesday_and_thursday(self):
        # Dec 2026: last Thursday 31 Dec, last Tuesday 29 Dec -> 29 Dec (the safe, earlier guess)
        self.assertEqual(pe.expiry_from_symbol("NIFTY26DEC25000CE"), date(2026, 12, 29))

    def test_unknown_format_returns_none(self):
        self.assertIsNone(pe.expiry_from_symbol("RELIANCE"))

    def test_instrument_table_beats_the_symbol(self):
        # The table says the monthly expires on the 31st; the parser would say the 29th.
        kite = FakeKite([], [{"exchange": "NFO", "tradingsymbol": "NIFTY26DEC25000CE",
                              "instrument_type": "CE", "expiry": date(2026, 12, 31)}])
        p = pos("NIFTY26DEC25000CE", "NRML")
        self.assertEqual(pe.get_position_expiry(p, kite), date(2026, 12, 31))

    def test_falls_back_to_symbol_when_table_unavailable(self):
        kite = FakeKite([], fail_instruments=True)
        p = pos("NIFTY26D1525000CE", "NRML")
        self.assertEqual(pe.get_position_expiry(p, kite), date(2026, 12, 15))


class DteTests(ResetCaches):
    def test_zero_on_expiry_day_and_one_the_day_before(self):
        p = pos("NIFTY26D1525000CE", "NRML")
        self.assertEqual(pe.get_position_dte(p, date(2026, 12, 15)), 0)
        self.assertEqual(pe.get_position_dte(p, date(2026, 12, 14)), 1)

    def test_none_when_expiry_unknown(self):
        self.assertIsNone(pe.get_position_dte(pos("RELIANCE", "NRML"), date(2026, 12, 15)))


class SelectTests(ResetCaches):
    TODAY = date(2026, 12, 15)            # expiry day for the weekly
    LATER = date(2026, 12, 14)            # 1 DTE for the weekly

    def rows(self):
        return [
            pos("NIFTY26D1525000CE", "MIS"),          # intraday, expiry today
            pos("NIFTY26D1525100PE", "NRML"),         # NRML expiring today -> 15:15
            pos("NIFTY26D2225000CE", "NRML"),         # NRML 7 DTE -> kept overnight
        ]

    def test_mis_selected_for_1512_only(self):
        sel = eod.select_rows(self.rows(), "MIS", self.TODAY)
        self.assertEqual([p["tradingsymbol"] for p in sel], ["NIFTY26D1525000CE"])

    def test_nrml_expiry_day_selected_for_1515(self):
        sel = eod.select_rows(self.rows(), "EXPIRY", self.TODAY)
        self.assertEqual([p["tradingsymbol"] for p in sel], ["NIFTY26D1525100PE"])

    def test_nrml_with_days_left_never_selected_for_close(self):
        sel = eod.select_rows(self.rows(), "EXPIRY", self.TODAY)
        self.assertNotIn("NIFTY26D2225000CE", [p["tradingsymbol"] for p in sel])
        self.assertNotIn("NIFTY26D2225000CE", [p["tradingsymbol"] for p in eod.select_rows(self.rows(), "MIS", self.TODAY)])

    def test_nrml_1_dte_is_kept_not_closed_on_the_day_before(self):
        keep = eod.select_rows(self.rows(), "KEEP", self.LATER)
        self.assertIn("NIFTY26D1525100PE", [p["tradingsymbol"] for p in keep])
        self.assertEqual(eod.select_rows(self.rows(), "EXPIRY", self.LATER), [])

    def test_unknown_expiry_nrml_is_not_closed(self):
        rows = [pos("RELIANCE", "NRML", exch="NFO")]
        self.assertEqual(eod.select_rows(rows, "EXPIRY", self.TODAY), [])

    def test_mcx_takes_everything(self):
        self.assertEqual(len(eod.select_rows(self.rows(), None, self.TODAY)), 3)


class SessionTests(ResetCaches):
    def test_trading_day_has_intraday_and_expiry_sessions_at_the_right_times(self):
        from scanner import trade_quality as tq
        import unittest.mock as m
        with m.patch.object(tq, "is_trading_day", return_value=True):
            s = eod.sessions_for(date(2026, 12, 15))
        nse = {x["select"]: x for x in s if x["name"].startswith("NSE/BSE")}
        self.assertEqual(nse["MIS"]["at"], 15 * 60 + 12)
        self.assertEqual(nse["EXPIRY"]["at"], 15 * 60 + 15)


if __name__ == "__main__":
    unittest.main()
