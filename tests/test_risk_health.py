import unittest

from core import risk_health as rh


class RiskHealth(unittest.TestCase):
    def setUp(self):
        rh._state.update(last_ok=None, reason="", alerted=False)
        self.sent = []

    def send(self, text, silent):
        self.sent.append(text)

    def test_alert_when_stale_then_recovery(self):
        rh.record_ok(1000.0)
        rh.tick(1100.0, True, self.send)               # fresh: nothing
        self.assertEqual(self.sent, [])
        rh.tick(1000.0 + rh.STALE_SEC + 1, True, self.send)   # stale: one warning
        rh.tick(1000.0 + rh.STALE_SEC + 60, True, self.send)  # still stale: no repeat
        self.assertEqual(len(self.sent), 1)
        self.assertIn("NOT working", self.sent[0])
        rh.record_ok(2000.0)
        rh.tick(2000.0, True, self.send)               # back: one recovery message
        self.assertEqual(len(self.sent), 2)
        self.assertIn("back", self.sent[1])

    def test_failure_reason_is_in_the_alert(self):
        rh.record_ok(0.0)
        rh.record_fail("Too many requests")
        rh.tick(10_000.0, True, self.send)
        self.assertIn("Too many requests", self.sent[0])

    def test_no_alerts_outside_market_hours(self):
        rh.record_fail("x")
        self.assertIsNone(rh.tick(10_000.0, False, self.send))
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
