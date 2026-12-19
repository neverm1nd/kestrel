"""A Reject tap is not final: the owner must confirm. Only the confirmation records the rejection."""
import unittest
from unittest import mock

from scanner import telegram_ops


class RejectConfirm(unittest.TestCase):
    def test_first_tap_records_nothing(self):
        with mock.patch("core.feedback_queue.record_decision") as rec:
            reply = telegram_ops._on_callback("fbreject", "feedback/x")
        rec.assert_not_called()
        self.assertIn("Confirm", reply)

    def test_yes_records_the_rejection(self):
        with mock.patch("core.feedback_queue.record_decision") as rec:
            reply = telegram_ops._on_callback("fbrejectyes", "feedback/x")
        rec.assert_called_once_with("feedback/x", "rejected")
        self.assertIn("Nothing was deployed", reply)

    def test_no_records_nothing(self):
        with mock.patch("core.feedback_queue.record_decision") as rec:
            telegram_ops._on_callback("fbrejectno", "feedback/x")
        rec.assert_not_called()
