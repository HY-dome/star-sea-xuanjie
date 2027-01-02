import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
import main
from account_auth import AccountAuthStore
from content_ingest import ContentStore
from spatial_frame_store import SpatialFrameStore
from world_event_engine import WorldEventStore
from world_rule_registry import WorldRuleStore
from world_time_control import WorldClockStore


class WorldRuleApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "world-rule-api.sqlite3"
        self.env_keys = (
            "XUANJIE_ADMIN_TOKEN",
            "XUANJIE_EDITOR_TOKEN",
            "XUANJIE_REVIEWER_TOKEN",
            "XUANJIE_READONLY_TOKEN",
        )
        self.previous_env = {key: os.environ.get(key) for key in self.env_keys}
        self.tokens = {
            "ADMIN": "test-rule-admin-token-" + "a" * 40,
            "EDITOR": "test-rule-editor-token-" + "e" * 40,
            "REVIEWER": "test-rule-reviewer-token-" + "r" * 40,
            "READ_ONLY": "test-rule-readonly-token-" + "v" * 40,
        }
        for role, key in zip(self.tokens, self.env_keys):
            os.environ[key] = self.tokens[role]

        self.previous_stores = (
            main.content_store, main.auth_store, main.world_event_store,
            main.world_clock_store, main.spatial_frame_store, main.world_rule_store,
        )
        main.content_store = ContentStore(self.db_path)
        main.auth_store = AccountAuthStore(self.db_path)
        main.world_event_store = WorldEventStore(self.db_path)
        main.world_clock_store = WorldClockStore(self.db_path)
        main.spatial_frame_store = SpatialFrameStore(self.db_path)
        main.world_rule_store = WorldRuleStore(self.db_path)
        self.admin = TestClient(main.app, headers={"Authorization": f"Bearer {self.tokens['ADMIN']}"})
        self.editor = TestClient(main.app, headers={"Authorization": f"Bearer {self.tokens['EDITOR']}"})
        self.readonly = TestClient(main.app, headers={"Authorization": f"Bearer {self.tokens['READ_ONLY']}"})

    def tearDown(self):
        self.admin.close()
        self.editor.close()
        self.readonly.close()
        (
            main.content_store, main.auth_store, main.world_event_store,
            main.world_clock_store, main.spatial_frame_store, main.world_rule_store,
        ) = self.previous_stores
        for key, value in self.previous_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp_dir.cleanup()

    def payload(self, **overrides):
        data = {
            "rule_code": "XJ.ENV.API.001",
            "name": "玄界环境能量映射",
            "system": "XUANJIE",
            "category": "ENVIRONMENT",
            "description": "API测试规则。",
            "priority": 100,
            "scope": {"layer": "U03"},
            "parameters": {"coefficient": "0.1"},
            "cost": {"energy": "灵气"},
            "effect": {"operation": "ADJUST_ENVIRONMENT"},
            "source_reference": "API测试设计依据",
            "evidence_status": "D-DESIGNED",
        }
        data.update(overrides)
        return data

    def test_editor_can_create_draft_but_readonly_cannot(self):
        created = self.editor.post("/api/v1/world/rules", json=self.payload())
        self.assertEqual(created.status_code, 200, created.text)
        self.assertEqual(created.json()["lifecycle_status"], "DRAFT")
        self.assertFalse(created.json()["canon_write_allowed"])
        self.assertFalse(created.json()["execution_implemented"])
        self.assertEqual(created.json()["created_by"], "LEGACY_EDITOR")

        denied = self.readonly.post("/api/v1/world/rules", json=self.payload(rule_code="XJ.ENV.API.002"))
        self.assertEqual(denied.status_code, 403, denied.text)

    def test_anonymous_cannot_create_rule(self):
        anonymous = TestClient(main.app)
        try:
            response = anonymous.post("/api/v1/world/rules", json=self.payload())
            self.assertEqual(response.status_code, 401, response.text)
        finally:
            anonymous.close()

    def test_hybrid_api_rejects_missing_bridge(self):
        response = self.admin.post(
            "/api/v1/world/rules",
            json=self.payload(system="HYBRID", rule_code="HY.BRIDGE.API.001"),
        )
        self.assertEqual(response.status_code, 422, response.text)

    def test_admin_review_publish_conflict_and_audit_flow(self):
        first = self.admin.post("/api/v1/world/rules", json=self.payload())
        self.assertEqual(first.status_code, 200, first.text)
        rule_id = first.json()["rule_id"]

        editor_transition = self.editor.post(
            f"/api/v1/world/rules/{rule_id}/transition",
            json={"action": "SUBMIT", "note": "编辑者不能审批流转"},
        )
        self.assertEqual(editor_transition.status_code, 403, editor_transition.text)

        for action in ("SUBMIT", "APPROVE", "PUBLISH"):
            response = self.admin.post(
                f"/api/v1/world/rules/{rule_id}/transition",
                json={"action": action, "note": action},
            )
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.admin.get(f"/api/v1/world/rules/{rule_id}").json()["lifecycle_status"], "PUBLISHED")

        audit = self.admin.get(f"/api/v1/world/rules/{rule_id}/audit")
        self.assertEqual(audit.status_code, 200, audit.text)
        self.assertEqual(
            [item["action"] for item in audit.json()["items"]],
            ["PUBLISH", "APPROVE", "SUBMIT", "CREATE_DRAFT"],
        )

    def test_conflict_endpoint_and_publish_gate(self):
        first = self.admin.post("/api/v1/world/rules", json=self.payload(rule_code="XJ.ENV.API.010"))
        second = self.admin.post("/api/v1/world/rules", json=self.payload(rule_code="XJ.ENV.API.011"))
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        first_id, second_id = first.json()["rule_id"], second.json()["rule_id"]
        conflicts = self.admin.get(f"/api/v1/world/rules/{first_id}/conflicts")
        self.assertEqual(conflicts.status_code, 200, conflicts.text)
        self.assertEqual(len(conflicts.json()["items"]), 1)

        for action in ("SUBMIT", "APPROVE", "PUBLISH"):
            response = self.admin.post(f"/api/v1/world/rules/{first_id}/transition", json={"action": action})
            self.assertEqual(response.status_code, 200, response.text)
        for action in ("SUBMIT", "APPROVE"):
            response = self.admin.post(f"/api/v1/world/rules/{second_id}/transition", json={"action": action})
            self.assertEqual(response.status_code, 200, response.text)
        blocked = self.admin.post(f"/api/v1/world/rules/{second_id}/transition", json={"action": "PUBLISH"})
        self.assertEqual(blocked.status_code, 409, blocked.text)

    def test_list_filters_by_system_and_lifecycle(self):
        self.admin.post("/api/v1/world/rules", json=self.payload())
        self.admin.post("/api/v1/world/rules", json=self.payload(
            rule_code="REAL.ORBIT.API.001", name="真实轨道规则",
            system="REAL", category="ORBIT", scope={},
        ))
        result = self.admin.get("/api/v1/world/rules", params={"system": "REAL", "lifecycle_status": "DRAFT"})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["total"], 1)
        self.assertEqual(result.json()["items"][0]["system"], "REAL")


    def test_published_version_snapshot_api(self):
        created = self.admin.post("/api/v1/world/rules", json=self.payload(
            rule_code="XJ.VERSION.API.001", semantic_version="2.1.0",
        ))
        self.assertEqual(created.status_code, 200, created.text)
        rule_id = created.json()["rule_id"]
        for action in ("SUBMIT", "APPROVE", "PUBLISH"):
            response = self.admin.post(
                f"/api/v1/world/rules/{rule_id}/transition", json={"action": action},
            )
            self.assertEqual(response.status_code, 200, response.text)
        versions = self.admin.get(f"/api/v1/world/rules/{rule_id}/versions")
        self.assertEqual(versions.status_code, 200, versions.text)
        self.assertEqual(versions.json()["items"][0]["semantic_version"], "2.1.0")
        snapshot = self.admin.get(f"/api/v1/world/rules/{rule_id}/versions/2.1.0")
        self.assertEqual(snapshot.status_code, 200, snapshot.text)
        self.assertTrue(snapshot.json()["immutable"])
        self.assertEqual(snapshot.json()["snapshot"]["rule_code"], "XJ.VERSION.API.001")

    def test_invalid_semantic_version_is_rejected(self):
        response = self.admin.post("/api/v1/world/rules", json=self.payload(
            rule_code="XJ.VERSION.API.002", semantic_version="v2",
        ))
        self.assertEqual(response.status_code, 422, response.text)


if __name__ == "__main__":
    unittest.main()
