"""The rule check's IV percentile falls back to the saved Day Trend view before the live reading exists."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import daytrend_store as dts


class SavedIvp(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def _write(self, rec):
        f = self.dir / "last_view.json"
        f.write_text(json.dumps(rec), encoding="utf-8")
        return mock.patch.object(dts, "VIEW_FILE", f)

    def test_returns_the_saved_percentile_with_its_time(self):
        with self._write({"last_updated": "2026-12-14T15:20:00", "view": {"vol": {"ivp": 57.0}}}):
            self.assertEqual(dts.saved_ivp(), {"ivp": 57.0, "as_of": "2026-12-14T15:20:00"})

    def test_none_when_the_view_has_no_percentile(self):
        with self._write({"last_updated": "x", "view": {"vol": {"ivp": None}}}):
            self.assertIsNone(dts.saved_ivp())

    def test_none_before_any_view_is_saved(self):
        with mock.patch.object(dts, "VIEW_FILE", self.dir / "missing.json"):
            self.assertIsNone(dts.saved_ivp())


if __name__ == "__main__":
    unittest.main()
