"""The gamma alert names each level and the chain time, so max pain and the put wall are never confused."""
import unittest

from scanner import expiry_watch as ew


class GammaAlertCopy(unittest.TestCase):
    def test_max_pain_reason_names_max_pain(self):
        latest = {"ts": "2026-12-14T14:05:00+05:30", "spot": 25850, "max_pain": 25900,
                  "call_wall": 26500, "put_wall": 25500}
        text = "; ".join(ew.gamma_alert(latest)["reasons"])
        self.assertIn("max pain 25,900", text)
        self.assertNotIn("put wall", text)
        self.assertIn("(14:05)", text)

    def test_put_wall_reason_names_put_wall(self):
        latest = {"ts": "2026-12-14T14:05:00+05:30", "spot": 25450, "max_pain": 25900,
                  "call_wall": 26500, "put_wall": 25500}
        text = "; ".join(ew.gamma_alert(latest)["reasons"])
        self.assertIn("below the put wall 25,500", text)
        self.assertNotIn("25,900", text)

    def test_no_alert_when_inside_levels(self):
        out = ew.gamma_alert({"ts": "2026-12-14T11:00:00+05:30", "spot": 26000, "max_pain": 25000,
                              "call_wall": 26500, "put_wall": 25500})
        self.assertFalse(out["active"])


if __name__ == "__main__":
    unittest.main()
