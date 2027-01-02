import tempfile
import unittest
from pathlib import Path

from content_ingest import ContentStore
from world_event_engine import WorldEventStore
from test_world_seed import seed_test_universe, get_test_universe


class TestWorldSeedTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "fixture.sqlite3"
        self.content_store = ContentStore(db_path)
        self.event_store = WorldEventStore(db_path)
        self.world_id = "XH-TEST-UNIVERSE-SEED-001"

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_seed_is_repeatable_and_isolated(self):
        first = seed_test_universe(self.world_id, self.content_store, self.event_store)
        second = seed_test_universe(self.world_id, self.content_store, self.event_store)
        self.assertEqual(first["entity_count"], 18)
        self.assertEqual(first["relation_count"], 17)
        self.assertEqual(second["entity_count"], 18)
        self.assertFalse(first["canon_write_allowed"])
        self.assertTrue(first["isolated"])
        self.assertEqual(
            {item["id"] for item in first["entities"]},
            {item["id"] for item in second["entities"]},
        )
        loaded = get_test_universe(self.world_id, self.content_store, self.event_store)
        self.assertEqual(loaded["entity_count"], 18)
        self.assertEqual(len([x for x in loaded["entities"] if x["kind"] == "CHARACTER"]), 10)
        self.assertTrue(all(item["stateVersion"] == 1 for item in loaded["entities"]))

    def test_rejects_non_test_world_identifier(self):
        with self.assertRaises(ValueError):
            seed_test_universe("CANON-UNIVERSE-001", self.content_store, self.event_store)


if __name__ == "__main__":
    unittest.main()
