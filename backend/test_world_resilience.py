import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from content_ingest import ContentStore
from world_event_engine import WorldEventStore


class WorldEventResilienceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "resilience.sqlite3"
        self.content = ContentStore(self.db_path)
        self.store = WorldEventStore(self.db_path)
        self.world_id = "XH-TEST-RESILIENCE-001"

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_concurrent_duplicate_execution_is_applied_once(self):
        event = self.store.submit_event(
            self.world_id, "entity-concurrent", "STATE_PATCH",
            {"patch": {"counter": 1}}, "concurrent-once", 0,
        )
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.store.execute_event(event["event_id"]), range(8)))
        state = self.store.get_entity_state(self.world_id, "entity-concurrent")
        self.assertEqual(state["state"]["counter"], 1)
        self.assertEqual(state["state_version"], 1)
        self.assertEqual(sum(not item.get("already_executed", False) for item in results), 1)

    def test_interrupted_tick_resumes_pending_events(self):
        first = self.store.submit_event(
            self.world_id, "entity-a", "STATE_PATCH", {"patch": {"value": 1}},
            "resume-a", 0, scheduled_tick=4, priority=1,
        )
        second = self.store.submit_event(
            self.world_id, "entity-b", "STATE_PATCH", {"patch": {"value": 2}},
            "resume-b", 0, scheduled_tick=4, priority=2,
        )
        original_execute = self.store.execute_event
        calls = {"count": 0}

        def fail_once(event_id):
            calls["count"] += 1
            if calls["count"] == 2:
                raise RuntimeError("模拟进程中断")
            return original_execute(event_id)

        self.store.execute_event = fail_once
        with self.assertRaises(RuntimeError):
            self.store.run_tick(self.world_id, 4)
        self.store.execute_event = original_execute
        resumed = self.store.run_tick(self.world_id, 4)
        self.assertEqual(resumed["status"], "COMPLETED")
        self.assertEqual(resumed["event_count"], 2)
        self.assertEqual(self.store.get_entity_state(self.world_id, "entity-a")["state"]["value"], 1)
        self.assertEqual(self.store.get_entity_state(self.world_id, "entity-b")["state"]["value"], 2)
        self.assertEqual(self.store.run_tick(self.world_id, 4)["replayed"], True)

    def test_snapshot_restores_many_entity_states_without_version_rollback(self):
        entity_ids = [f"entity-{index:02d}" for index in range(30)]
        for index, entity_id in enumerate(entity_ids):
            event = self.store.submit_event(
                self.world_id, entity_id, "STATE_PATCH",
                {"patch": {"value": index, "resources": {"灵石": 1000}}},
                "stress-initial-" + entity_id, 0, scheduled_tick=1,
            )
            self.assertEqual(event["status"], "READY")
        tick = self.store.run_tick(self.world_id, 1)
        self.assertEqual(tick["event_count"], 30)
        snapshot = self.store.create_snapshot(self.world_id, 1)
        self.assertEqual(snapshot["entity_count"], 30)

        for entity_id in entity_ids:
            current = self.store.get_entity_state(self.world_id, entity_id)
            event = self.store.submit_event(
                self.world_id, entity_id, "STATE_PATCH",
                {"patch": {"value": 999}},
                "stress-later-" + entity_id, current["state_version"], scheduled_tick=2,
            )
            self.assertEqual(event["status"], "READY")
        self.assertEqual(self.store.run_tick(self.world_id, 2)["event_count"], 30)
        restored = self.store.restore_snapshot(snapshot["snapshot_id"], "stress-restore-001")
        self.assertEqual(restored["entity_count"], 30)
        for index, entity_id in enumerate(entity_ids):
            current = self.store.get_entity_state(self.world_id, entity_id)
            self.assertEqual(current["state"]["value"], index)
            self.assertEqual(current["state"]["resources"]["灵石"], 1000)
            self.assertEqual(current["state_version"], 3)



    def test_batch_scheduler_handles_200_entities_and_snapshot(self):
        total = 200
        for index in range(total):
            event = self.store.submit_event(
                self.world_id, f"entity-load-{index:04d}", "STATE_PATCH",
                {"patch": {"load_index": index}},
                f"load-test-{index:04d}", 0, scheduled_tick=10, priority=index % 7,
            )
            self.assertEqual(event["status"], "READY")
        result = self.store.run_tick(self.world_id, 10)
        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(result["event_count"], total)
        snapshot = self.store.create_snapshot(self.world_id, 10)
        self.assertEqual(snapshot["entity_count"], total)
        for index in (0, 99, 199):
            state = self.store.get_entity_state(self.world_id, f"entity-load-{index:04d}")
            self.assertEqual(state["state"]["load_index"], index)
            self.assertEqual(state["state_version"], 1)

if __name__ == "__main__":
    unittest.main()
