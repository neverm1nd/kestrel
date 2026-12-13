"""Black-Scholes price and implied volatility round trip."""
import unittest

from scanner import implied_vol as iv


class BlackScholesTests(unittest.TestCase):
    def test_atm_call_known_value(self):
        # S=K=100, T=1, r=0, sigma=0.2: the textbook call is about 7.9656
        self.assertAlmostEqual(iv.bs_price(100, 100, 1, 0.2, r=0.0, call=True), 7.9656, places=3)

    def test_put_call_parity(self):
        c = iv.bs_price(24000, 24500, 0.1, 0.15, call=True)
        p = iv.bs_price(24000, 24500, 0.1, 0.15, call=False)
        self.assertAlmostEqual(c - p, 24000 - 24500 * 2.718281828 ** (-0.065 * 0.1), places=6)


class ImpliedVolTests(unittest.TestCase):
    def test_round_trip_call_and_put(self):
        for call in (True, False):
            price = iv.bs_price(52000, 52000, 30 / 365, 0.18, call=call)
            got = iv.implied_vol(price, 52000, 52000, 30 / 365, call=call)
            self.assertAlmostEqual(got, 0.18, places=4)

    def test_price_below_intrinsic_has_no_iv(self):
        self.assertIsNone(iv.implied_vol(50, 52000, 51000, 0.1, call=True))

    def test_zero_price_has_no_iv(self):
        self.assertIsNone(iv.implied_vol(0, 52000, 52000, 0.1))


if __name__ == "__main__":
    unittest.main()
