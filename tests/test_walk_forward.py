import unittest
from datetime import date, timedelta

from core import walk_forward as wf


def make(n, start=date(2026, 1, 1), pnl_fn=lambda i: 100.0, spacing=1):
    return [wf.Trade(day=start + timedelta(days=i * spacing), pnl=pnl_fn(i), max_loss=30000.0)
            for i in range(n)]


class Windows(unittest.TestCase):
    def test_test_windows_never_overlap_their_training_window(self):
        trades = make(200)
        for train, test in wf.windows(trades, train_days=60, test_days=20):
            self.assertTrue(all(t.day < test[0].day for t in train))

    def test_no_windows_for_empty_input(self):
        self.assertEqual(list(wf.windows([])), [])


class Verdict(unittest.TestCase):
    def test_waits_with_too_few_trades(self):
        trades = make(70)   # most trades fall in training, few out of sample
        v = wf.verdict(trades, size_cap=30000)
        self.assertEqual(v["status"], "wait")

    def test_passes_with_positive_expectancy_and_losses_within_cap(self):
        trades = make(300, pnl_fn=lambda i: 500.0 if i % 3 else -800.0)
        v = wf.verdict(trades, size_cap=30000)
        self.assertEqual(v["status"], "pass")
        self.assertGreater(v["expectancy_after_costs"], 0)

    def test_kills_when_expectancy_is_not_positive(self):
        trades = make(300, pnl_fn=lambda i: -200.0 if i % 2 else 150.0)
        v = wf.verdict(trades, size_cap=30000)
        self.assertEqual(v["status"], "kill")
        self.assertIn("not positive", v["why"])

    def test_kills_when_a_loss_breaches_the_cap(self):
        trades = make(300, pnl_fn=lambda i: -40000.0 if i == 250 else 300.0)
        v = wf.verdict(trades, size_cap=30000)
        self.assertEqual(v["status"], "kill")
        self.assertIn("exceeded the cap", v["why"])

    def test_only_out_of_sample_trades_are_judged(self):
        # Losing trades only inside the training window must not count against the verdict.
        trades = make(300, pnl_fn=lambda i: -5000.0 if i < 60 else 400.0)
        v = wf.verdict(trades, size_cap=30000)
        self.assertEqual(v["status"], "pass")


if __name__ == "__main__":
    unittest.main()
