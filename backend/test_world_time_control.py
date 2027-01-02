import tempfile
import unittest
from pathlib import Path

from world_time_control import WorldClockError, WorldClockStore


class WorldClockStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = WorldClockStore(Path(self.temp.name) / "clock.sqlite3")

    def tearDown(self):
        self.temp.cleanup()

    def test_default_clock_is_paused_and_persisted(self):
        first = self.store.get("XH-TEST-UNIVERSE-001")
        second = self.store.get("XH-TEST-UNIVERSE-001")
        self.assertTrue(first["paused"])
        self.assertEqual(first["version"], second["version"])

    def test_configure_and_version_conflict(self):
        current = self.store.get("world")
        updated = self.store.configure("world", paused=False, rate=5, expected_version=current["version"])
        self.assertFalse(updated["paused"])
        self.assertEqual(updated["rate"], 5)
        with self.assertRaises(WorldClockError):
            self.store.configure("world", paused=True, expected_version=current["version"])

    def test_manual_advance_requires_pause_and_monotonic_ticks(self):
        current = self.store.get("world")
        advanced = self.store.advance_completed_tick("world", 1, 2.5, current["version"])
        self.assertEqual(advanced["tick"], 1)
        self.assertEqual(advanced["world_time_seconds"], 2.5)
        with self.assertRaises(WorldClockError):
            self.store.advance_completed_tick("world", 3)
        current = self.store.configure("world", paused=False)
        with self.assertRaises(WorldClockError):
            self.store.advance_completed_tick("world", 2, expected_version=current["version"])

    def test_audit_is_written_for_configuration_and_advance(self):
        current = self.store.get("world")
        self.store.configure("world", paused=True, rate=2, expected_version=current["version"])
        self.store.advance_completed_tick("world", 1)
        audit = self.store.list_audit("world")
        self.assertEqual([item["action"] for item in reversed(audit)],
                         ["CONFIGURE", "ADVANCE_COMPLETED_TICK"])


if __name__ == "__main__":
    unittest.main()
