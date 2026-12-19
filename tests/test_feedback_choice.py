import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from core import feedback_choice as fc, feedback_queue as fq


class Taps(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        d = Path(self._d.name)
        self.p = dict(path=d / "choices.json", questions_path=d / "q.jsonl",
                      answers_path=d / "fb.jsonl", outbox_path=d / "outbox.jsonl")
        self.now = datetime(2026, 12, 19, 21, 0)
        self.kw = dict(path=self.p["path"], questions_path=self.p["questions_path"],
                       answers_path=self.p["answers_path"], now=self.now)

    def tearDown(self):
        self._d.cleanup()

    def answers(self):
        return [json.loads(l) for l in self.p["answers_path"].read_text().splitlines() if l.strip()]

    def ask(self, options):
        return fc.ask("layout", "Phone?", options, self.p["questions_path"], self.p["outbox_path"])

    def test_ask_sends_one_button_per_option_and_done_and_text(self):
        qid = self.ask(["Responsive", "PWA"])
        self.assertEqual(fq.find_question(qid, self.p["questions_path"])["options"], ["Responsive", "PWA"])
        sent = [json.loads(l) for l in self.p["outbox_path"].read_text().splitlines()]
        callbacks = [btn[1] for row in sent[0]["buttons"] for btn in row]
        self.assertEqual(callbacks, [f"fbq:{qid}:1", f"fbq:{qid}:2", f"fbq:{qid}:done", f"fbq:{qid}:text"])
        self.assertTrue(all(len(c) <= 64 for c in callbacks))

    def test_toggle_several_then_done_saves_one_answer(self):
        qid = self.ask(["Responsive", "PWA", "Native"])
        fc.handle_tap(f"{qid}:1", **self.kw)
        fc.handle_tap(f"{qid}:3", **self.kw)
        fc.handle_tap(f"{qid}:1", **self.kw)          # unselect 1
        self.assertIn("3. Native", fc.handle_tap(f"{qid}:done", **self.kw))
        ans = self.answers()
        self.assertEqual(len(ans), 1)
        self.assertEqual((ans[0]["ref"], ans[0]["choices"]), (qid, [3]))
        self.assertEqual(fc.handle_tap(f"{qid}:2", **self.kw), "That question is already answered.")

    def test_done_without_selection_saves_nothing(self):
        qid = self.ask(["A", "B"])
        self.assertIn("Nothing selected", fc.handle_tap(f"{qid}:done", **self.kw))
        self.assertFalse(self.p["answers_path"].exists())

    def test_type_my_own_takes_the_next_message(self):
        qid = self.ask(["A", "B"])
        fc.handle_tap(f"{qid}:text", **self.kw)
        reply = fc.take_typed("1 and then my own idea", path=self.p["path"],
                              answers_path=self.p["answers_path"], now=self.now)
        self.assertIn("my own idea", reply)
        self.assertEqual(self.answers()[0]["text"], "1 and then my own idea")
        self.assertIsNone(fc.take_typed("hello", path=self.p["path"], answers_path=self.p["answers_path"]))

    def test_unknown_question_and_option(self):
        qid = self.ask(["A"])
        self.assertEqual(fc.handle_tap("nope:1", **self.kw), "I can't find that question.")
        self.assertEqual(fc.handle_tap(f"{qid}:9", **self.kw), "Unknown option.")
