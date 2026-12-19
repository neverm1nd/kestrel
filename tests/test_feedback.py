import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import feedback


class Feedback(unittest.TestCase):
    def test_text_tag_is_detected(self):
        self.assertTrue(feedback.is_feedback({"text": "#feedback the stop was too tight"}))
        self.assertTrue(feedback.is_feedback({"voice": {"file_id": "x"}}))
        self.assertFalse(feedback.is_feedback({"text": "hello"}))

    def test_text_feedback_is_saved_with_positions(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "f.jsonl"
            sent = []
            feedback.handle({"text": "#feedback the stop was too tight"}, "tok",
                            lambda t, silent: sent.append(t), lambda: "NIFTY 1 lot", path=path)
            rows = [json.loads(l) for l in path.read_text().splitlines()]
            self.assertEqual(rows[0]["text"], "the stop was too tight")
            self.assertEqual(rows[0]["source"], "text")
            self.assertEqual(rows[0]["positions"], "NIFTY 1 lot")
            self.assertIn("Saved feedback", sent[0])

    def test_failure_is_reported_in_chat(self):
        sent = []
        with mock.patch.object(feedback, "save", side_effect=OSError("disk full")):
            feedback.handle({"text": "#feedback x"}, "tok", lambda t, silent: sent.append(t),
                            lambda: "", path=None)
        self.assertIn("something went wrong", sent[0])

    def test_transcribe_reads_gemini_reply(self):
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = json.dumps(
            {"candidates": [{"content": {"parts": [{"text": " hello kestrel "}]}}]}).encode()
        with mock.patch("urllib.request.urlopen", return_value=fake):
            self.assertEqual(feedback.transcribe(b"x", "audio/ogg", "k"), "hello kestrel")


if __name__ == "__main__":
    unittest.main()
