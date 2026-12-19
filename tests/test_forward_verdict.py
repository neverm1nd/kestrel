import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from scanner import forward_log as fl
from scanner import forward_verdict as fv


def add(con, i, pnl, strategy="iron_condor", max_loss=1000.0):
    day = (date(2026, 1, 1) + timedelta(days=i)).isoformat()
    con.execute(
        "INSERT INTO ideas (uid, day, idea_id, strategy, lot, max_loss, pnl_kestrel, cost_kestrel, "
        "status, settled_day, first_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (f"u{i}", day, f"id{i}", strategy, 1, max_loss, pnl, 0.0, "settled", day, 1))


class ForwardVerdict(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.db = Path(self.dir) / "forward.db"
        with fl._db(self.db) as con:
            pass

    def test_reads_only_settled_first_seen_rows(self):
        with fl._db(self.db) as con:
            add(con, 0, 500.0)
            con.execute("UPDATE ideas SET status='open' WHERE uid='u0'")
            add(con, 1, 300.0)
        self.assertEqual(len(fv.trades(self.db)), 1)

    def test_strategy_filter(self):
        with fl._db(self.db) as con:
            add(con, 0, 500.0, strategy="bear_call")
            add(con, 1, 300.0, strategy="iron_condor")
        self.assertEqual(len(fv.trades(self.db, strategy="bear_call")), 1)

    def test_waits_with_few_trades(self):
        with fl._db(self.db) as con:
            for i in range(5):
                add(con, i, 300.0)
        self.assertEqual(fv.verdict(30000, self.db)["status"], "wait")

    def test_pass_after_enough_trades(self):
        with fl._db(self.db) as con:
            for i in range(120):
                add(con, i, 300.0 if i % 3 else -200.0)
        v = fv.verdict(30000, self.db)
        self.assertEqual(v["status"], "pass")

    def test_missing_db_is_not_an_error(self):
        v = fv.verdict(30000, Path(self.dir) / "none" / "x.db")
        self.assertEqual(v["status"], "wait")


if __name__ == "__main__":
    unittest.main()
