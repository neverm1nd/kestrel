import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from core import feedback, feedback_queue as fq


class Queue(unittest.TestCase):
    def test_unprocessed_then_marked(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            fb, st = d / "feedback.jsonl", d / "state.json"
            fb.write_text(json.dumps({"time": "t1", "kind": "feedback", "text": "a"}) + "\n"
                          + json.dumps({"time": "t2", "kind": "feedback", "text": "b"}) + "\n")
            rows = fq.unprocessed(fb, st)
            self.assertEqual(len(rows), 2)
            fq.mark_processed([rows[0]["id"]], st)
            left = fq.unprocessed(fb, st)
            self.assertEqual([r["text"] for r in left], ["b"])

    def test_questions_and_decisions_are_appended(self):
        with tempfile.TemporaryDirectory() as d:
            qid = fq.add_question("which stop?", "sl-1", Path(d) / "q.jsonl")
            fq.record_decision("feedback/x", "approved", Path(d) / "d.jsonl")
            self.assertEqual(len(qid), 6)
            self.assertIn("feedback/x", (Path(d) / "d.jsonl").read_text())

    def test_answer_tag_is_saved_as_answer(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "f.jsonl"
            sent = []
            feedback.handle({"text": "#answer ab12 keep the stop at 2%"}, "tok",
                            lambda t, s: sent.append(t), lambda: "", path=path)
            row = json.loads(path.read_text().splitlines()[0])
            self.assertEqual((row["kind"], row["ref"], row["text"]), ("answer", "ab12", "keep the stop at 2%"))

    def test_market_hours_window(self):
        self.assertTrue(fq.in_market_hours(datetime(2026, 12, 21, 10, 0)))     # Monday 10:00
        self.assertFalse(fq.in_market_hours(datetime(2026, 12, 19, 10, 0)))    # Saturday
        self.assertFalse(fq.in_market_hours(datetime(2026, 12, 21, 16, 0)))    # after close


if __name__ == "__main__":
    unittest.main()
