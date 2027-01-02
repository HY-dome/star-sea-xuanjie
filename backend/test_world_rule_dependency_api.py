import os
import tempfile
import unittest
from pathlib import Path
from fastapi.testclient import TestClient

import main
from world_rule_registry import WorldRuleStore
from account_auth import AccountAuthStore
from content_ingest import ContentStore
from world_rule_dependencies import RuleDependencyStore


class RuleDependencyApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "api.sqlite3"
        self.old = (main.world_rule_store, getattr(main, "world_rule_dependency_store", None), main.auth_store, main.content_store)
        self.token = "rule-dependency-admin-" + "a" * 40
        self.previous = os.environ.get("XUANJIE_ADMIN_TOKEN")
        os.environ["XUANJIE_ADMIN_TOKEN"] = self.token
        main.world_rule_store = WorldRuleStore(self.db)
        main.world_rule_dependency_store = RuleDependencyStore(self.db)
        main.auth_store = AccountAuthStore(self.db)
        main.content_store = ContentStore(self.db)
        self.client = TestClient(main.app, headers={"Authorization": f"Bearer {self.token}"})

    def tearDown(self):
        self.client.close()
        main.world_rule_store, main.world_rule_dependency_store, main.auth_store, main.content_store = self.old
        if self.previous is None:
            os.environ.pop("XUANJIE_ADMIN_TOKEN", None)
        else:
            os.environ["XUANJIE_ADMIN_TOKEN"] = self.previous
        self.tmp.cleanup()

    def create_rule(self, code, system="XUANJIE"):
        response = self.client.post("/api/v1/world/rules", json={
            "rule_code": code, "name": code, "system": system, "category": "TEST",
            "scope": {}, "parameters": {}, "cost": {}, "effect": {},
            "source_reference": "API测试依据", "evidence_status": "D-DESIGNED",
        })
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["rule_id"]

    def test_dependency_api_and_topological_resolution(self):
        base = self.create_rule("XJ.API.BASE.001")
        root = self.create_rule("XJ.API.ROOT.001")
        response = self.client.post(f"/api/v1/world/rules/{root}/dependencies", json={
            "depends_on_rule_id": base, "min_version": 1, "max_version": 10,
        })
        self.assertEqual(response.status_code, 200, response.text)
        resolved = self.client.get(f"/api/v1/world/rules/{root}/dependency-resolution")
        self.assertEqual(resolved.status_code, 200, resolved.text)
        self.assertEqual(resolved.json()["ordered_rule_ids"], [base, root])
        self.assertTrue(resolved.json()["valid"])

    def test_cross_system_dependency_returns_422(self):
        real = self.create_rule("REAL.API.001", "REAL")
        xuan = self.create_rule("XJ.API.001", "XUANJIE")
        response = self.client.post(f"/api/v1/world/rules/{xuan}/dependencies", json={
            "depends_on_rule_id": real,
        })
        self.assertEqual(response.status_code, 422, response.text)

    def test_dependency_mutation_requires_admin(self):
        base = self.create_rule("XJ.AUTH.BASE.001")
        root = self.create_rule("XJ.AUTH.ROOT.001")
        response = TestClient(main.app, headers={"Authorization": "Bearer invalid"}).post(
            f"/api/v1/world/rules/{root}/dependencies", json={"depends_on_rule_id": base}
        )
        self.assertIn(response.status_code, (401, 403))


if __name__ == "__main__":
    unittest.main()
