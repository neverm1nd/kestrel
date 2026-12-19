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

    def test_deploy_window_is_after_midnight_only(self):
        self.assertTrue(fq.deploy_allowed(datetime(2026, 12, 22, 0, 5)))       # 00:05
        self.assertTrue(fq.deploy_allowed(datetime(2026, 12, 22, 8, 44)))
        self.assertFalse(fq.deploy_allowed(datetime(2026, 12, 21, 8, 45)))     # pre-market
        self.assertFalse(fq.deploy_allowed(datetime(2026, 12, 21, 21, 0)))     # evening, MCX open
        self.assertTrue(fq.deploy_allowed(datetime(2026, 12, 19, 17, 10)))    # Saturday afternoon
        self.assertTrue(fq.deploy_allowed(datetime(2026, 12, 20, 21, 0)))     # Sunday evening


if __name__ == "__main__":
    unittest.main()


class Outbox(unittest.TestCase):
    def test_enqueue_then_flush_sends_once(self):
        from core import outbox
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "o.jsonl"
            outbox.enqueue("hello", [[["Approve", "fbapprove:feedback/x"]]], path)
            sent = []
            self.assertEqual(outbox.flush(lambda t, rows: sent.append((t, rows)), path), 1)
            self.assertEqual(outbox.flush(lambda t, rows: sent.append((t, rows)), path), 0)
            self.assertEqual(sent[0][0], "hello")
            self.assertEqual(sent[0][1][0][0]["callback_data"], "fbapprove:feedback/x")


class ApproveQueue(unittest.TestCase):
    def test_queue_then_pop_returns_each_branch_once_and_clears(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "approve_queue.txt"
            fq.queue_approval("feedback/mobile-menu", p)
            fq.queue_approval("feedback/mobile-menu", p)
            fq.queue_approval("feedback/other", p)
            self.assertEqual(fq.pop_approvals(p), ["feedback/mobile-menu", "feedback/other"])
            self.assertFalse(p.exists())
            self.assertEqual(fq.pop_approvals(p), [])

    def test_bad_branch_names_are_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "approve_queue.txt"
            for bad in ["main", "feedback/x; rm -rf /", "../feedback/x", "feedback/UPPER"]:
                with self.assertRaises(ValueError):
                    fq.queue_approval(bad, p)
            self.assertFalse(p.exists())

    def test_bad_lines_in_the_queue_are_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "approve_queue.txt"
            p.write_text("garbage\nfeedback/ok\n\n")
            self.assertEqual(fq.pop_approvals(p), ["feedback/ok"])
