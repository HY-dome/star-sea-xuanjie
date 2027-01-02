import json
import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
import main
from account_auth import AccountAuthStore
from content_ingest import ContentStore
from world_event_engine import WorldEventStore
from world_time_control import WorldClockStore
from spatial_frame_store import SpatialFrameStore

class WorldEventApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "world-event-api.sqlite3"
        self.env_keys = (
            "XUANJIE_ADMIN_TOKEN",
            "XUANJIE_EDITOR_TOKEN",
            "XUANJIE_REVIEWER_TOKEN",
            "XUANJIE_READONLY_TOKEN",
        )
        self.previous_env = {key: os.environ.get(key) for key in self.env_keys}
        self.tokens = {
            "ADMIN": "test-event-admin-token-" + "a" * 40,
            "EDITOR": "test-event-editor-token-" + "e" * 40,
            "REVIEWER": "test-event-reviewer-token-" + "r" * 40,
            "READ_ONLY": "test-event-readonly-token-" + "v" * 40,
        }
        for role, key in zip(self.tokens, self.env_keys):
            os.environ[key] = self.tokens[role]

        self.previous_stores = (
            main.content_store,
            main.auth_store,
            main.world_event_store,
            main.world_clock_store,
            main.spatial_frame_store,
        )
        main.content_store = ContentStore(self.db_path)
        main.auth_store = AccountAuthStore(self.db_path)
        main.world_event_store = WorldEventStore(self.db_path)
        main.world_clock_store = WorldClockStore(self.db_path)
        main.spatial_frame_store = SpatialFrameStore(self.db_path)
        self.client = TestClient(
            main.app,
            headers={"Authorization": f"Bearer {self.tokens['ADMIN']}"},
        )
        self.world_id = "XH-TEST-UNIVERSE-API-001"
        self.entity_id = "XH-TEST-PLANET-API-001"

    def tearDown(self):
        self.client.close()
        (
            main.content_store,
            main.auth_store,
            main.world_event_store,
            main.world_clock_store,
            main.spatial_frame_store,
        ) = self.previous_stores
        for key, value in self.previous_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp_dir.cleanup()

    def submit(self, key="api-event-001", patch=None, expected=0):
        return self.client.post(
            "/api/v1/simulation/events",
            json={
                "world_id": self.world_id,
                "entity_id": self.entity_id,
                "event_type": "STATE_PATCH",
                "payload": {"patch": patch if patch is not None else {"population": 1234}},
                "idempotency_key": key,
                "expected_state_version": expected,
            },
        )

    def test_write_endpoint_rejects_anonymous_request(self):
        anonymous = TestClient(main.app)
        try:
            response = anonymous.post(
                "/api/v1/simulation/events",
                json={
                    "world_id": self.world_id,
                    "entity_id": self.entity_id,
                    "event_type": "STATE_PATCH",
                    "payload": {"patch": {"population": 1}},
                    "idempotency_key": "anonymous-event",
                },
            )
            self.assertEqual(response.status_code, 401, response.text)
        finally:
            anonymous.close()

    def test_read_only_role_cannot_submit_world_event(self):
        readonly = TestClient(
            main.app,
            headers={"Authorization": f"Bearer {self.tokens['READ_ONLY']}"},
        )
        try:
            response = readonly.post(
                "/api/v1/simulation/events",
                json={
                    "world_id": self.world_id,
                    "entity_id": self.entity_id,
                    "event_type": "STATE_PATCH",
                    "payload": {"patch": {"population": 1}},
                    "idempotency_key": "readonly-event",
                },
            )
            self.assertEqual(response.status_code, 403, response.text)
        finally:
            readonly.close()

    def test_http_submit_duplicate_and_execute_are_idempotent(self):
        first = self.submit()
        self.assertEqual(first.status_code, 200, first.text)
        event_id = first.json()["event_id"]

        duplicate = self.submit()
        self.assertEqual(duplicate.status_code, 200, duplicate.text)
        self.assertEqual(duplicate.json()["event_id"], event_id)
        self.assertTrue(duplicate.json()["duplicate_submission"])

        executed = self.client.post(f"/api/v1/simulation/events/{event_id}/execute")
        self.assertEqual(executed.status_code, 200, executed.text)
        self.assertEqual(executed.json()["status"], "SUCCEEDED")

        repeated = self.client.post(f"/api/v1/simulation/events/{event_id}/execute")
        self.assertEqual(repeated.status_code, 200, repeated.text)
        self.assertTrue(repeated.json()["already_executed"])

        state = self.client.get(
            f"/api/v1/simulation/entities/{self.entity_id}/state",
            params={"world_id": self.world_id},
        )
        self.assertEqual(state.status_code, 200, state.text)
        self.assertEqual(state.json()["state_version"], 1)
        self.assertEqual(state.json()["state"]["population"], 1234)

    def test_http_idempotency_conflict_returns_409(self):
        first = self.submit(key="same-api-key", patch={"population": 10})
        self.assertEqual(first.status_code, 200, first.text)
        second = self.submit(key="same-api-key", patch={"population": 20})
        self.assertEqual(second.status_code, 409, second.text)

    def test_http_stale_state_version_is_rejected_without_mutation(self):
        first = self.submit(key="api-first", patch={"population": 100}, expected=0)
        first_id = first.json()["event_id"]
        self.assertEqual(
            self.client.post(f"/api/v1/simulation/events/{first_id}/execute").json()["status"],
            "SUCCEEDED",
        )

        stale = self.submit(key="api-stale", patch={"population": 200}, expected=0)
        stale_id = stale.json()["event_id"]
        rejected = self.client.post(f"/api/v1/simulation/events/{stale_id}/execute")
        self.assertEqual(rejected.status_code, 200, rejected.text)
        self.assertEqual(rejected.json()["status"], "REJECTED")

        state = self.client.get(
            f"/api/v1/simulation/entities/{self.entity_id}/state",
            params={"world_id": self.world_id},
        ).json()
        self.assertEqual(state["state"]["population"], 100)
        self.assertEqual(state["state_version"], 1)

    def test_http_state_version_history_is_queryable(self):
        submitted = self.submit(key="history-api", patch={"temperature": 288})
        event_id = submitted.json()["event_id"]
        self.client.post(f"/api/v1/simulation/events/{event_id}/execute")

        history = self.client.get(
            f"/api/v1/simulation/entities/{self.entity_id}/state/versions",
            params={"world_id": self.world_id},
        )
        self.assertEqual(history.status_code, 200, history.text)
        self.assertEqual(len(history.json()["items"]), 1)
        self.assertEqual(history.json()["items"][0]["state"]["temperature"], 288)

    def test_http_cancel_and_not_found_responses(self):
        submitted = self.submit(key="cancel-api")
        event_id = submitted.json()["event_id"]
        cancelled = self.client.post(f"/api/v1/simulation/events/{event_id}/cancel")
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(cancelled.json()["status"], "CANCELLED")

        missing = self.client.get("/api/v1/simulation/events/not-a-real-event")
        self.assertEqual(missing.status_code, 404, missing.text)

    def test_http_validation_rejects_identity_field_patch(self):
        response = self.submit(key="protected-field", patch={"entity_id": "OTHER"})
        self.assertEqual(response.status_code, 422, response.text)

    def test_http_resource_events_apply_balanced_deltas(self):
        grant = self.client.post(
            "/api/v1/simulation/events",
            json={
                "world_id": self.world_id,
                "entity_id": self.entity_id,
                "event_type": "RESOURCE_DELTA",
                "payload": {"resource_key": "spirit_stone", "delta": 50},
                "idempotency_key": "api-resource-grant",
                "expected_state_version": 0,
            },
        )
        self.assertEqual(grant.status_code, 200, grant.text)
        grant_result = self.client.post(
            f"/api/v1/simulation/events/{grant.json()['event_id']}/execute"
        )
        self.assertEqual(grant_result.json()["status"], "SUCCEEDED")

        spend = self.client.post(
            "/api/v1/simulation/events",
            json={
                "world_id": self.world_id,
                "entity_id": self.entity_id,
                "event_type": "RESOURCE_DELTA",
                "payload": {"resource_key": "spirit_stone", "delta": -12},
                "idempotency_key": "api-resource-spend",
                "expected_state_version": 1,
            },
        )
        self.assertEqual(spend.status_code, 200, spend.text)
        spend_result = self.client.post(
            f"/api/v1/simulation/events/{spend.json()['event_id']}/execute"
        )
        self.assertEqual(spend_result.json()["status"], "SUCCEEDED")

        state = self.client.get(
            f"/api/v1/simulation/entities/{self.entity_id}/state",
            params={"world_id": self.world_id},
        ).json()
        self.assertEqual(state["state"]["resources"]["spirit_stone"], 38)
        self.assertEqual(state["state_version"], 2)

    def test_authenticated_websocket_receives_entity_state_updates(self):
        account = main.auth_store.create_initial_admin(
            "ws.integration", "Strong-WebSocket-Password-2027"
        )
        session_token, _, _ = main.auth_store.login(
            "ws.integration", "Strong-WebSocket-Password-2027", source_ip="ws-test-client"
        )
        session_client = TestClient(
            main.app,
            headers={"Authorization": f"Bearer {session_token}"},
        )
        from starlette.websockets import WebSocketDisconnect
        try:
            ticket_response = session_client.post("/api/auth/ws-ticket")
            self.assertEqual(ticket_response.status_code, 200, ticket_response.text)
            ticket = ticket_response.json()["ticket"]

            with session_client.websocket_connect(
                f"/api/v1/simulation/stream?world_id={self.world_id}&ticket={ticket}"
            ) as socket:
                submitted = session_client.post(
                    "/api/v1/simulation/events",
                    json={
                        "world_id": self.world_id,
                        "entity_id": self.entity_id,
                        "event_type": "STATE_PATCH",
                        "payload": {"patch": {"population": 456}},
                        "idempotency_key": "websocket-event-001",
                        "expected_state_version": 0,
                    },
                )
                self.assertEqual(submitted.status_code, 200, submitted.text)
                event_id = submitted.json()["event_id"]
                executed = session_client.post(
                    f"/api/v1/simulation/events/{event_id}/execute"
                )
                self.assertEqual(executed.status_code, 200, executed.text)
                message = socket.receive_json()
                self.assertEqual(message["message_type"], "ENTITY_STATE_UPDATED")
                self.assertEqual(message["world_id"], self.world_id)
                self.assertEqual(message["entity_id"], self.entity_id)
                self.assertEqual(message["state_version"], 1)
                self.assertEqual(message["payload"]["state"]["population"], 456)
            with self.assertRaises(WebSocketDisconnect):
                with session_client.websocket_connect(
                    f"/api/v1/simulation/stream?world_id={self.world_id}&ticket={ticket}"
                ):
                    pass
        finally:
            session_client.close()

    def test_http_snapshot_create_inspect_and_idempotent_restore(self):
        initial = self.client.post(
            "/api/v1/simulation/events",
            json={
                "world_id": self.world_id, "entity_id": self.entity_id,
                "event_type": "STATE_PATCH", "payload": {"patch": {"population": 100}},
                "idempotency_key": "snapshot-api-initial", "expected_state_version": 0,
            },
        ).json()
        tick = self.client.post(
            f"/api/v1/simulation/worlds/{self.world_id}/ticks/0/execute"
        )
        self.assertEqual(tick.status_code, 200, tick.text)

        created = self.client.post(
            f"/api/v1/simulation/worlds/{self.world_id}/ticks/0/snapshot"
        )
        self.assertEqual(created.status_code, 200, created.text)
        snapshot_id = created.json()["snapshot_id"]
        inspected = self.client.get(f"/api/v1/simulation/snapshots/{snapshot_id}")
        self.assertEqual(inspected.status_code, 200, inspected.text)
        self.assertEqual(inspected.json()["snapshot"]["entities"][0]["state"]["population"], 100)

        later = self.client.post(
            "/api/v1/simulation/events",
            json={
                "world_id": self.world_id, "entity_id": self.entity_id,
                "event_type": "STATE_PATCH", "payload": {"patch": {"population": 250}},
                "idempotency_key": "snapshot-api-later", "expected_state_version": 1,
            },
        ).json()
        self.client.post(f"/api/v1/simulation/events/{later['event_id']}/execute")

        restored = self.client.post(
            f"/api/v1/simulation/snapshots/{snapshot_id}/restore",
            json={"restore_key": "api-restore-key-001"},
        )
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertFalse(restored.json()["replayed"])
        replay = self.client.post(
            f"/api/v1/simulation/snapshots/{snapshot_id}/restore",
            json={"restore_key": "api-restore-key-001"},
        )
        self.assertTrue(replay.json()["replayed"])

        state = self.client.get(
            f"/api/v1/simulation/entities/{self.entity_id}/state",
            params={"world_id": self.world_id},
        ).json()
        self.assertEqual(state["state"]["population"], 100)
        self.assertEqual(state["state_version"], 3)

    def test_snapshot_restores_complete_fixture_topology_and_relations(self):
        seeded = main.seed_test_universe(self.world_id, main.content_store, main.world_event_store)
        self.assertEqual(seeded["entity_count"], 18)
        self.assertEqual(seeded["relation_count"], 17)
        planet = next(item for item in seeded["entities"] if item["kind"] == "PLANET")
        source = main.content_store.ingest("snapshot-source-evidence.md", "用于快照来源关联恢复测试")
        main.content_store.link_entity_source(planet["id"], source["id"], "EVIDENCE", "快照来源关联")
        tick = self.client.post(f"/api/v1/simulation/worlds/{self.world_id}/ticks/0/execute")
        self.assertEqual(tick.status_code, 200, tick.text)
        created = self.client.post(f"/api/v1/simulation/worlds/{self.world_id}/ticks/0/snapshot")
        self.assertEqual(created.status_code, 200, created.text)
        snapshot_id = created.json()["snapshot_id"]
        snapshot = self.client.get(f"/api/v1/simulation/snapshots/{snapshot_id}").json()["snapshot"]
        self.assertEqual(len(snapshot["world_entities"]), 18)
        self.assertEqual(len(snapshot["world_entity_relations"]), 17)

        extra = main.content_store.create_entity("LOCATION", self.world_id + "::后来新增地点", "快照之后新增")
        self.assertTrue(extra["created"])
        city = next(item for item in seeded["entities"] if item["kind"] == "CITY")
        main.content_store.link_entities(planet["id"], city["id"], "RELATED_TO", "快照之后新增关系")
        with main.content_store._connect() as conn:
            conn.execute(
                "DELETE FROM entity_sources WHERE entity_id=? AND record_id=?",
                (planet["id"], source["id"]),
            )
        before_restore = self.client.get(f"/api/v1/simulation/snapshots/{snapshot_id}/diff")
        self.assertFalse(before_restore.json()["matches_snapshot"])
        self.assertEqual(len(before_restore.json()["missing_sources"]), 1)
        self.assertIn(extra["id"], before_restore.json()["added_entities"])

        restored = self.client.post(
            f"/api/v1/simulation/snapshots/{snapshot_id}/restore",
            json={"restore_key": "full-topology-restore-001"},
        )
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertEqual(restored.json()["topology_entity_count"], 18)
        self.assertEqual(restored.json()["relation_count"], 17)
        self.assertEqual(restored.json()["retired_entity_count"], 1)
        after_restore = self.client.get(f"/api/v1/simulation/snapshots/{snapshot_id}/diff")
        self.assertTrue(after_restore.json()["matches_snapshot"], after_restore.text)
        self.assertEqual(main.content_store.get_entity(extra["id"])["lifecycle_status"], "RETIRED")
        with main.content_store._connect() as conn:
            restored_source = conn.execute(
                "SELECT 1 FROM entity_sources WHERE entity_id=? AND record_id=?",
                (planet["id"], source["id"]),
            ).fetchone()
        self.assertIsNotNone(restored_source)
        scene = main.get_test_universe(self.world_id, main.content_store, main.world_event_store)
        self.assertEqual(scene["entity_count"], 18)

    def test_legacy_state_only_snapshot_preserves_existing_topology(self):
        main.seed_test_universe(self.world_id, main.content_store, main.world_event_store)
        self.client.post(f"/api/v1/simulation/worlds/{self.world_id}/ticks/0/execute")
        created = self.client.post(f"/api/v1/simulation/worlds/{self.world_id}/ticks/0/snapshot")
        snapshot_id = created.json()["snapshot_id"]
        with main.world_event_store._connect() as conn:
            row = conn.execute(
                "SELECT snapshot_json FROM world_simulation_snapshots WHERE snapshot_id=?",
                (snapshot_id,),
            ).fetchone()
            legacy = json.loads(row["snapshot_json"])
            legacy.pop("world_entities", None)
            legacy.pop("world_entity_relations", None)
            legacy.pop("entity_sources", None)
            legacy.pop("topology_version", None)
            conn.execute(
                "UPDATE world_simulation_snapshots SET snapshot_json=? WHERE snapshot_id=?",
                (json.dumps(legacy, ensure_ascii=False, sort_keys=True), snapshot_id),
            )
        extra = main.content_store.create_entity("LOCATION", self.world_id + "::legacy-extra", "旧版快照之后新增")
        restored = self.client.post(
            f"/api/v1/simulation/snapshots/{snapshot_id}/restore",
            json={"restore_key": "legacy-state-only-restore"},
        )
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertEqual(main.content_store.get_entity(extra["id"])["lifecycle_status"], "REVIEW")
        diff = self.client.get(f"/api/v1/simulation/snapshots/{snapshot_id}/diff")
        self.assertFalse(diff.json()["topology_comparable"])

    def test_world_timeline_and_read_only_state_replay(self):
        first = self.client.post(
            "/api/v1/simulation/events",
            json={
                "world_id": self.world_id, "entity_id": self.entity_id,
                "event_type": "STATE_PATCH", "payload": {"patch": {"population": 11}},
                "idempotency_key": "timeline-event-1", "expected_state_version": 0,
            },
        ).json()
        self.client.post(f"/api/v1/simulation/events/{first['event_id']}/execute")
        second = self.client.post(
            "/api/v1/simulation/events",
            json={
                "world_id": self.world_id, "entity_id": self.entity_id,
                "event_type": "STATE_PATCH", "payload": {"patch": {"population": 22}},
                "idempotency_key": "timeline-event-2", "expected_state_version": 1,
            },
        ).json()
        self.client.post(f"/api/v1/simulation/events/{second['event_id']}/execute")
        timeline = self.client.get(f"/api/v1/simulation/worlds/{self.world_id}/timeline")
        self.assertEqual(timeline.status_code, 200, timeline.text)
        self.assertEqual(len(timeline.json()["events"]), 2)
        replay = self.client.get(
            f"/api/v1/simulation/worlds/{self.world_id}/entities/{self.entity_id}/replay",
            params={"state_version": 1},
        )
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json()["state"]["population"], 11)
        self.assertTrue(replay.json()["read_only"])
        current = self.client.get(
            f"/api/v1/simulation/entities/{self.entity_id}/state",
            params={"world_id": self.world_id},
        ).json()
        self.assertEqual(current["state"]["population"], 22)

    def test_spatial_coordinate_conversion_api(self):
        distance = self.client.post(
            "/api/v1/spatial/convert-distance",
            json={"value": 1, "from_unit": "AU", "to_unit": "km"},
        )
        self.assertEqual(distance.status_code, 200, distance.text)
        self.assertAlmostEqual(distance.json()["value"], 149597870.7, places=4)
        scene = self.client.post(
            "/api/v1/spatial/world-to-scene",
            json={
                "position": {"x": 110, "y": 220, "z": 330},
                "origin": {"x": 100, "y": 200, "z": 300},
                "scene_units_per_meter": 0.1,
            },
        )
        self.assertEqual(scene.status_code, 200, scene.text)
        self.assertEqual(scene.json()["position"], {"x": 1, "y": 2, "z": 3})
        invalid = self.client.post(
            "/api/v1/spatial/convert-distance",
            json={"value": 1, "from_unit": "sim", "to_unit": "km"},
        )
        self.assertEqual(invalid.status_code, 422)

    def test_http_simulation_tick_executes_due_events_in_priority_order(self):
        low = self.client.post(
            "/api/v1/simulation/events",
            json={
                "world_id": self.world_id, "entity_id": "ENTITY-LOW",
                "event_type": "STATE_PATCH", "payload": {"patch": {"value": "low"}},
                "idempotency_key": "tick-low", "scheduled_tick": 0, "priority": 100,
            },
        ).json()
        high = self.client.post(
            "/api/v1/simulation/events",
            json={
                "world_id": self.world_id, "entity_id": "ENTITY-HIGH",
                "event_type": "STATE_PATCH", "payload": {"patch": {"value": "high"}},
                "idempotency_key": "tick-high", "scheduled_tick": 0, "priority": 1,
            },
        ).json()
        response = self.client.post(
            f"/api/v1/simulation/worlds/{self.world_id}/ticks/0/execute"
        )
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(
            [item["event_id"] for item in result["events"]],
            [high["event_id"], low["event_id"]],
        )
        replay = self.client.post(
            f"/api/v1/simulation/worlds/{self.world_id}/ticks/0/execute"
        )
        self.assertTrue(replay.json()["replayed"])

    def test_http_resource_overdraft_is_rejected(self):
        response = self.client.post(
            "/api/v1/simulation/events",
            json={
                "world_id": self.world_id,
                "entity_id": self.entity_id,
                "event_type": "RESOURCE_DELTA",
                "payload": {"resource_key": "spirit_stone", "delta": -1},
                "idempotency_key": "api-resource-overdraft",
                "expected_state_version": 0,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        result = self.client.post(
            f"/api/v1/simulation/events/{response.json()['event_id']}/execute"
        )
        self.assertEqual(result.json()["status"], "REJECTED")
        state = self.client.get(
            f"/api/v1/simulation/entities/{self.entity_id}/state",
            params={"world_id": self.world_id},
        ).json()
        self.assertFalse(state["exists"])



    def test_hierarchical_spatial_api_preserves_decimal_coordinates(self):
        contract = self.client.get("/api/v1/spatial/hierarchy")
        self.assertEqual(contract.status_code, 200, contract.text)
        response = self.client.post("/api/v1/spatial/compose-hierarchy", json={
            "frames": [
                {"id": "u", "level": "universe", "parent_id": None, "unit": "pc",
                 "position": {"x": "100000000000000000000", "y": "0", "z": "0"}},
                {"id": "g", "level": "galaxy", "parent_id": "u", "unit": "ly",
                 "position": {"x": "1", "y": "0", "z": "0"}},
            ]
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["precision"], "decimal-string")
        broken = self.client.post("/api/v1/spatial/compose-hierarchy", json={
            "frames": [
                {"id": "u", "level": "universe", "parent_id": None, "position": {"x": 0, "y": 0, "z": 0}},
                {"id": "g", "level": "galaxy", "parent_id": "missing", "position": {"x": 0, "y": 0, "z": 0}},
            ]
        })
        self.assertEqual(broken.status_code, 422)

    def test_world_clock_advance_executes_tick_and_writes_audit(self):
        initial = self.client.get(f"/api/v1/simulation/worlds/{self.world_id}/clock")
        self.assertEqual(initial.status_code, 200, initial.text)
        self.assertTrue(initial.json()["paused"])
        configured = self.client.put(
            f"/api/v1/simulation/worlds/{self.world_id}/clock",
            json={"paused": True, "rate": 5, "expected_version": initial.json()["version"]},
        )
        self.assertEqual(configured.status_code, 200, configured.text)
        submitted = self.submit(key="clock-integrated-event", patch={"clock_test": True})
        self.assertEqual(submitted.status_code, 200, submitted.text)
        advanced = self.client.post(
            f"/api/v1/simulation/worlds/{self.world_id}/clock/advance",
            json={"seconds_per_tick": 2, "expected_version": configured.json()["version"]},
        )
        self.assertEqual(advanced.status_code, 200, advanced.text)
        payload = advanced.json()
        self.assertEqual(payload["clock"]["tick"], 1)
        self.assertEqual(payload["clock"]["world_time_seconds"], 2)
        self.assertEqual(payload["simulation"]["status"], "COMPLETED")
        audit = self.client.get(f"/api/v1/simulation/worlds/{self.world_id}/clock/audit")
        self.assertEqual(audit.status_code, 200, audit.text)
        self.assertEqual(len(audit.json()["items"]), 2)

    def test_world_clock_rejects_manual_advance_when_running(self):
        initial = self.client.get(f"/api/v1/simulation/worlds/{self.world_id}/clock").json()
        configured = self.client.put(
            f"/api/v1/simulation/worlds/{self.world_id}/clock",
            json={"paused": False, "expected_version": initial["version"]},
        )
        self.assertEqual(configured.status_code, 200, configured.text)
        response = self.client.post(
            f"/api/v1/simulation/worlds/{self.world_id}/clock/advance",
            json={"expected_version": configured.json()["version"]},
        )
        self.assertEqual(response.status_code, 409, response.text)


    def test_persistent_spatial_frame_api_is_world_scoped(self):
        root = self.client.put(
            f"/api/v1/spatial/worlds/{self.world_id}/frames/universe",
            json={"level": "universe", "unit": "pc", "position": {"x": "100000000000000000000", "y": "0", "z": "0"}},
        )
        self.assertEqual(root.status_code, 200, root.text)
        child = self.client.put(
            f"/api/v1/spatial/worlds/{self.world_id}/frames/galaxy",
            json={"level": "galaxy", "unit": "ly", "parent_frame_id": "universe",
                  "position": {"x": "2", "y": "0", "z": "0"}},
        )
        self.assertEqual(child.status_code, 200, child.text)
        subtree = self.client.get(
            f"/api/v1/spatial/worlds/{self.world_id}/frames/universe/subtree?max_depth=1&limit=1"
        )
        self.assertEqual(subtree.status_code, 200, subtree.text)
        self.assertEqual(subtree.json()["total"], 2)
        self.assertTrue(subtree.json()["has_more"])
        subtree_next = self.client.get(
            f"/api/v1/spatial/worlds/{self.world_id}/frames/universe/subtree?max_depth=1&limit=1&offset=1"
        )
        self.assertEqual(subtree_next.status_code, 200, subtree_next.text)
        self.assertEqual(len(subtree_next.json()["items"]), 1)
        missing_subtree = self.client.get(
            f"/api/v1/spatial/worlds/{self.world_id}/frames/missing/subtree"
        )
        self.assertEqual(missing_subtree.status_code, 404)
        listed = self.client.get(f"/api/v1/spatial/worlds/{self.world_id}/frames")
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(len(listed.json()["items"]), 2)
        self.assertEqual(listed.json()["total"], 2)
        page_one = self.client.get(
            f"/api/v1/spatial/worlds/{self.world_id}/frames?limit=1&offset=0"
        )
        page_two = self.client.get(
            f"/api/v1/spatial/worlds/{self.world_id}/frames?limit=1&offset=1"
        )
        self.assertEqual(page_one.status_code, 200, page_one.text)
        self.assertEqual(page_two.status_code, 200, page_two.text)
        self.assertEqual(len(page_one.json()["items"]), 1)
        self.assertTrue(page_one.json()["has_more"])
        self.assertEqual(len(page_two.json()["items"]), 1)
        self.assertFalse(page_two.json()["has_more"])
        invalid_page = self.client.get(
            f"/api/v1/spatial/worlds/{self.world_id}/frames?limit=501"
        )
        self.assertEqual(invalid_page.status_code, 422)
        invalid_parent_update = self.client.put(
            f"/api/v1/spatial/worlds/{self.world_id}/frames/universe",
            json={"level": "city", "unit": "pc", "position": {"x": 0, "y": 0, "z": 0}},
        )
        self.assertEqual(invalid_parent_update.status_code, 422)
        composed = self.client.get(
            f"/api/v1/spatial/worlds/{self.world_id}/frames/galaxy/position"
        )
        self.assertEqual(composed.status_code, 200, composed.text)
        self.assertEqual(composed.json()["precision"], "decimal-string")
        missing_parent = self.client.put(
            f"/api/v1/spatial/worlds/{self.world_id}/frames/orphan",
            json={"level": "city", "parent_frame_id": "missing", "position": {"x": 0, "y": 0, "z": 0}},
        )
        self.assertEqual(missing_parent.status_code, 422)


    def test_spatial_tile_query_api_filters_decimal_region(self):
        root = self.client.put(
            f"/api/v1/spatial/worlds/{self.world_id}/frames/tile-root",
            json={"level": "universe", "unit": "m", "position": {"x": "0", "y": "0", "z": "0"}},
        )
        self.assertEqual(root.status_code, 200, root.text)
        for frame_id, x, unit in (("near", "1500", "m"), ("near-km", "1.5", "km"), ("far", "9000000", "m")):
            response = self.client.put(
                f"/api/v1/spatial/worlds/{self.world_id}/frames/{frame_id}",
                json={"level": "galaxy", "parent_frame_id": "tile-root", "unit": unit,
                      "position": {"x": x, "y": "0", "z": "0"}},
            )
            self.assertEqual(response.status_code, 200, response.text)
        query = self.client.get(
            f"/api/v1/spatial/worlds/{self.world_id}/frames/tile-root/tiles",
            params={"min_x": "0", "max_x": "2000", "min_y": "-1", "max_y": "1",
                    "min_z": "-1", "max_z": "1", "tile_size_m": "1000"},
        )
        self.assertEqual(query.status_code, 200, query.text)
        payload = query.json()
        self.assertEqual(payload["coordinate_space"], "parent-local-meters")
        self.assertEqual(payload["matched_count"], 2)
        self.assertEqual({item["frame_id"] for item in payload["items"]}, {"near", "near-km"})
        self.assertEqual({item["tile_key"] for item in payload["items"]}, {"tile-root/1/0/0"})
        missing = self.client.get(
            f"/api/v1/spatial/worlds/{self.world_id}/frames/not-found/tiles",
            params={"min_x": 0, "max_x": 1, "min_y": 0, "max_y": 1, "min_z": 0, "max_z": 1},
        )
        self.assertEqual(missing.status_code, 404)
        invalid = self.client.get(
            f"/api/v1/spatial/worlds/{self.world_id}/frames/tile-root/tiles",
            params={"min_x": "2", "max_x": "1", "min_y": 0, "max_y": 1, "min_z": 0, "max_z": 1},
        )
        self.assertEqual(invalid.status_code, 422)

if __name__ == "__main__":
    unittest.main()
