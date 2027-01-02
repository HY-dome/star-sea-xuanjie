import tempfile
import unittest
from pathlib import Path

from world_event_engine import (
    EventConflictError,
    EventValidationError,
    WorldEventStore,
)


class WorldEventStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "world.sqlite3"
        self.store = WorldEventStore(self.db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def submit(self, key="event-001", patch=None, expected=0):
        return self.store.submit_event(
            world_id="XH-TEST-UNIVERSE-001",
            entity_id="XH-TEST-PLANET-001",
            event_type="STATE_PATCH",
            payload={"patch": patch or {"population": 100}},
            idempotency_key=key,
            expected_state_version=expected,
        )

    def test_submit_is_idempotent_for_identical_payload(self):
        first = self.submit()
        second = self.submit()
        self.assertEqual(first["event_id"], second["event_id"])
        self.assertFalse(first["duplicate_submission"])
        self.assertTrue(second["duplicate_submission"])

    def test_reusing_idempotency_key_with_different_payload_is_conflict(self):
        self.submit()
        with self.assertRaises(EventConflictError):
            self.submit(patch={"population": 200})

    def test_execute_updates_state_and_records_version_atomically(self):
        event = self.submit()
        result = self.store.execute_event(event["event_id"])
        self.assertEqual(result["status"], "SUCCEEDED")
        self.assertEqual(result["resulting_state_version"], 1)
        state = self.store.get_entity_state("XH-TEST-UNIVERSE-001", "XH-TEST-PLANET-001")
        self.assertEqual(state["state"], {"population": 100})
        self.assertEqual(state["state_version"], 1)
        self.assertEqual(len(self.store.list_state_versions("XH-TEST-UNIVERSE-001", "XH-TEST-PLANET-001")), 1)

    def test_repeated_execution_does_not_apply_patch_twice(self):
        event = self.submit()
        first = self.store.execute_event(event["event_id"])
        second = self.store.execute_event(event["event_id"])
        self.assertFalse(first["already_executed"])
        self.assertTrue(second["already_executed"])
        state = self.store.get_entity_state("XH-TEST-UNIVERSE-001", "XH-TEST-PLANET-001")
        self.assertEqual(state["state_version"], 1)

    def test_optimistic_version_conflict_rejects_event_without_state_change(self):
        first = self.submit(key="first", patch={"population": 100}, expected=0)
        self.store.execute_event(first["event_id"])
        second = self.submit(key="stale", patch={"population": 200}, expected=0)
        result = self.store.execute_event(second["event_id"])
        self.assertEqual(result["status"], "REJECTED")
        self.assertIn("版本冲突", result["error_message"])
        state = self.store.get_entity_state("XH-TEST-UNIVERSE-001", "XH-TEST-PLANET-001")
        self.assertEqual(state["state"], {"population": 100})
        self.assertEqual(state["state_version"], 1)

    def test_cancel_only_ready_event(self):
        event = self.submit()
        cancelled = self.store.cancel_event(event["event_id"])
        self.assertEqual(cancelled["status"], "CANCELLED")
        with self.assertRaises(EventConflictError):
            self.store.execute_event(event["event_id"])

    def test_identity_and_version_fields_cannot_be_patched(self):
        with self.assertRaises(EventValidationError):
            self.submit(patch={"version": 99})

    def test_unsupported_event_type_is_rejected(self):
        with self.assertRaises(EventValidationError):
            self.store.submit_event(
                "world", "entity", "UNKNOWN", {"patch": {}}, "key"
            )

    def test_simulation_tick_orders_events_by_tick_priority_and_creation(self):
        low = self.store.submit_event(
            "XH-TEST-UNIVERSE-001", "ENTITY-LOW", "STATE_PATCH",
            {"patch": {"value": "low"}}, "priority-low", 0, 0, 100,
        )
        high = self.store.submit_event(
            "XH-TEST-UNIVERSE-001", "ENTITY-HIGH", "STATE_PATCH",
            {"patch": {"value": "high"}}, "priority-high", 0, 0, 1,
        )
        middle = self.store.submit_event(
            "XH-TEST-UNIVERSE-001", "ENTITY-MIDDLE", "STATE_PATCH",
            {"patch": {"value": "middle"}}, "priority-middle", 0, 0, 10,
        )
        future = self.store.submit_event(
            "XH-TEST-UNIVERSE-001", "ENTITY-FUTURE", "STATE_PATCH",
            {"patch": {"value": "future"}}, "scheduled-future", 0, 2, 0,
        )
        result = self.store.run_tick("XH-TEST-UNIVERSE-001", 0)
        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(result["event_count"], 3)
        self.assertEqual(
            [item["event_id"] for item in result["events"]],
            [high["event_id"], middle["event_id"], low["event_id"]],
        )
        self.assertEqual(self.store.get_event(future["event_id"])["status"], "READY")

        later = self.store.run_tick("XH-TEST-UNIVERSE-001", 2)
        self.assertEqual(later["event_count"], 1)
        self.assertEqual(later["events"][0]["event_id"], future["event_id"])

    def test_completed_simulation_tick_is_idempotent(self):
        event = self.submit(key="tick-idempotency")
        first = self.store.run_tick("XH-TEST-UNIVERSE-001", 0)
        second = self.store.run_tick("XH-TEST-UNIVERSE-001", 0)
        self.assertFalse(first["replayed"])
        self.assertTrue(second["replayed"])
        self.assertEqual(first["events"][0]["event_id"], event["event_id"])
        state = self.store.get_entity_state("XH-TEST-UNIVERSE-001", "XH-TEST-PLANET-001")
        self.assertEqual(state["state_version"], 1)

    def test_simulation_tick_cannot_move_backwards(self):
        self.store.run_tick("XH-TEST-UNIVERSE-001", 5)
        with self.assertRaises(EventConflictError):
            self.store.run_tick("XH-TEST-UNIVERSE-001", 4)

    def test_snapshot_restore_creates_new_monotonic_state_version(self):
        initial = self.submit(key="snapshot-initial", patch={"population": 100}, expected=0)
        self.store.run_tick("XH-TEST-UNIVERSE-001", 0)
        snapshot = self.store.create_snapshot("XH-TEST-UNIVERSE-001", 0)

        later = self.submit(key="snapshot-later", patch={"population": 250}, expected=1)
        self.store.execute_event(later["event_id"])
        before_restore = self.store.get_entity_state("XH-TEST-UNIVERSE-001", "XH-TEST-PLANET-001")
        self.assertEqual(before_restore["state"]["population"], 250)
        self.assertEqual(before_restore["state_version"], 2)

        restored = self.store.restore_snapshot(snapshot["snapshot_id"], "restore-key-001")
        after_restore = self.store.get_entity_state("XH-TEST-UNIVERSE-001", "XH-TEST-PLANET-001")
        self.assertEqual(restored["entity_count"], 1)
        self.assertFalse(restored["replayed"])
        self.assertEqual(after_restore["state"]["population"], 100)
        self.assertEqual(after_restore["state_version"], 3)
        self.assertEqual(len(self.store.list_state_versions("XH-TEST-UNIVERSE-001", "XH-TEST-PLANET-001")), 3)

        replay = self.store.restore_snapshot(snapshot["snapshot_id"], "restore-key-001")
        self.assertTrue(replay["replayed"])
        self.assertEqual(self.store.get_entity_state("XH-TEST-UNIVERSE-001", "XH-TEST-PLANET-001")["state_version"], 3)

    def test_snapshot_requires_completed_tick_and_is_immutable(self):
        with self.assertRaises(EventConflictError):
            self.store.create_snapshot("XH-TEST-UNIVERSE-001", 0)
        self.submit(key="snapshot-immutable", patch={"population": 100})
        self.store.run_tick("XH-TEST-UNIVERSE-001", 0)
        snapshot = self.store.create_snapshot("XH-TEST-UNIVERSE-001", 0)
        later = self.submit(key="snapshot-mutate", patch={"population": 200}, expected=1)
        self.store.execute_event(later["event_id"])
        with self.assertRaises(EventConflictError):
            self.store.create_snapshot("XH-TEST-UNIVERSE-001", 0)
        self.assertIsNotNone(self.store.get_snapshot(snapshot["snapshot_id"]))

    def test_resource_delta_adds_and_spends_balance_with_versions(self):
        grant = self.store.submit_event(
            "XH-TEST-UNIVERSE-001", "XH-TEST-PLANET-001", "RESOURCE_DELTA",
            {"resource_key": "spirit_stone", "delta": 100}, "resource-grant", 0,
        )
        self.assertEqual(self.store.execute_event(grant["event_id"])["status"], "SUCCEEDED")
        spend = self.store.submit_event(
            "XH-TEST-UNIVERSE-001", "XH-TEST-PLANET-001", "RESOURCE_DELTA",
            {"resource_key": "spirit_stone", "delta": -35}, "resource-spend", 1,
        )
        self.assertEqual(self.store.execute_event(spend["event_id"])["status"], "SUCCEEDED")
        state = self.store.get_entity_state("XH-TEST-UNIVERSE-001", "XH-TEST-PLANET-001")
        self.assertEqual(state["state"]["resources"]["spirit_stone"], 65)
        self.assertEqual(state["state_version"], 2)

    def test_resource_delta_rejects_insufficient_balance_without_mutation(self):
        event = self.store.submit_event(
            "XH-TEST-UNIVERSE-001", "XH-TEST-PLANET-001", "RESOURCE_DELTA",
            {"resource_key": "spirit_stone", "delta": -1}, "resource-overdraft", 0,
        )
        result = self.store.execute_event(event["event_id"])
        self.assertEqual(result["status"], "REJECTED")
        self.assertIn("资源余额不足", result["error_message"])
        state = self.store.get_entity_state("XH-TEST-UNIVERSE-001", "XH-TEST-PLANET-001")
        self.assertFalse(state["exists"])
        self.assertEqual(state["state_version"], 0)

    def test_resource_delta_rejects_invalid_amount(self):
        with self.assertRaises(EventValidationError):
            self.store.submit_event(
                "world", "entity", "RESOURCE_DELTA",
                {"resource_key": "spirit_stone", "delta": float("nan")}, "bad-resource",
            )

    def test_resource_delta_rejects_malformed_existing_resource_map(self):
        seed = self.submit(key="malformed-resource-state", patch={"resources": "not-an-object"})
        self.store.execute_event(seed["event_id"])
        event = self.store.submit_event(
            "XH-TEST-UNIVERSE-001", "XH-TEST-PLANET-001", "RESOURCE_DELTA",
            {"resource_key": "spirit_stone", "delta": 5}, "malformed-resource-delta", 1,
        )
        result = self.store.execute_event(event["event_id"])
        self.assertEqual(result["status"], "REJECTED")
        self.assertIn("资源余额表", result["error_message"])
        state = self.store.get_entity_state("XH-TEST-UNIVERSE-001", "XH-TEST-PLANET-001")
        self.assertEqual(state["state"]["resources"], "not-an-object")
        self.assertEqual(state["state_version"], 1)


if __name__ == "__main__":
    unittest.main()
