import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import automation_mode as am


class Mode(unittest.TestCase):
    def test_default_is_manual_and_bad_file_falls_back(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "mode.txt"
            self.assertEqual(am.get_mode(p), "manual")
            p.write_text("turbo")
            self.assertEqual(am.get_mode(p), "manual")

    def test_set_and_read_back(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "mode.txt"
            am.set_mode("AUTOMATED", p)
            self.assertTrue(am.automated(p))
            am.set_mode("manual", p)
            self.assertFalse(am.automated(p))
            with self.assertRaises(ValueError):
                am.set_mode("full send", p)

    def test_aliases_auto_on_off(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "mode.txt"
            self.assertEqual(am.set_mode("auto", p), "automated")
            self.assertTrue(am.automated(p))
            self.assertEqual(am.set_mode("off", p), "manual")
            self.assertEqual(am.set_mode("on", p), "automated")

    def test_manual_mode_forces_paper_picks(self):
        from scanner import morning_picks
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(am, "MODE_FILE", Path(d) / "mode.txt"), \
                mock.patch.object(morning_picks.tq, "load_plan",
                                  return_value={"automation": {"picks_mode": "live"}}):
            self.assertEqual(morning_picks.picks_mode(), "paper")
            am.set_mode("automated")
            self.assertEqual(morning_picks.picks_mode(), "live")
