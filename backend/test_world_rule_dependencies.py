import tempfile
import unittest
from pathlib import Path

from world_rule_registry import WorldRuleStore
from world_rule_dependencies import (
    RuleDependencyConflict, RuleDependencyError, RuleDependencyStore,
)


class RuleDependencyStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "rules.sqlite3"
        self.rules = WorldRuleStore(self.db)
        self.deps = RuleDependencyStore(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def create(self, code, system="XUANJIE"):
        return self.rules.create_rule({
            "rule_code": code, "name": code, "system": system, "category": "TEST",
            "scope": {}, "parameters": {}, "cost": {}, "effect": {},
            "source_reference": "测试设计依据", "evidence_status": "D-DESIGNED",
        })

    def test_dependency_order_is_topological_and_deterministic(self):
        base = self.create("XJ.BASE.001")
        middle = self.create("XJ.MID.001")
        root = self.create("XJ.ROOT.001")
        self.deps.add_dependency(middle["rule_id"], base["rule_id"])
        self.deps.add_dependency(root["rule_id"], middle["rule_id"])
        result = self.deps.resolve(root["rule_id"])
        self.assertTrue(result["valid"], result)
        self.assertEqual(result["ordered_rule_codes"], ["XJ.BASE.001", "XJ.MID.001", "XJ.ROOT.001"])

    def test_self_dependency_is_rejected(self):
        rule = self.create("XJ.SELF.001")
        with self.assertRaises(RuleDependencyError):
            self.deps.add_dependency(rule["rule_id"], rule["rule_id"])

    def test_cross_system_dependency_is_rejected(self):
        real = self.create("REAL.PHYS.001", "REAL")
        xuan = self.create("XJ.PHYS.001", "XUANJIE")
        with self.assertRaises(RuleDependencyError):
            self.deps.add_dependency(xuan["rule_id"], real["rule_id"])

    def test_cycle_is_rejected(self):
        first = self.create("XJ.CYCLE.001")
        second = self.create("XJ.CYCLE.002")
        self.deps.add_dependency(first["rule_id"], second["rule_id"])
        with self.assertRaises(RuleDependencyConflict):
            self.deps.add_dependency(second["rule_id"], first["rule_id"])

    def test_duplicate_dependency_is_rejected(self):
        first = self.create("XJ.DUP.001")
        second = self.create("XJ.DUP.002")
        self.deps.add_dependency(first["rule_id"], second["rule_id"])
        with self.assertRaises(RuleDependencyConflict):
            self.deps.add_dependency(first["rule_id"], second["rule_id"])

    def test_version_range_is_validated_when_added(self):
        first = self.create("XJ.VER.001")
        second = self.create("XJ.VER.002")
        with self.assertRaises(RuleDependencyError):
            self.deps.add_dependency(first["rule_id"], second["rule_id"], min_version=2)
        with self.assertRaises(RuleDependencyError):
            self.deps.add_dependency(first["rule_id"], second["rule_id"], min_version=3, max_version=2)

    def test_resolution_reports_version_drift(self):
        base = self.create("XJ.DRIFT.001")
        root = self.create("XJ.DRIFT.002")
        self.deps.add_dependency(root["rule_id"], base["rule_id"], min_version=1, max_version=1)
        self.rules.transition(base["rule_id"], "SUBMIT")
        result = self.deps.resolve(root["rule_id"])
        self.assertFalse(result["valid"])
        self.assertIn("VERSION_INCOMPATIBLE", [item["type"] for item in result["issues"]])

    def test_published_requirement_is_reported_without_mutation(self):
        base = self.create("XJ.LIFE.001")
        root = self.create("XJ.LIFE.002")
        self.deps.add_dependency(root["rule_id"], base["rule_id"])
        result = self.deps.resolve(root["rule_id"], require_published=True)
        self.assertFalse(result["valid"])
        self.assertIn("LIFECYCLE_INCOMPATIBLE", [item["type"] for item in result["issues"]])

    def test_retired_dependency_is_rejected(self):
        base = self.create("XJ.RET.001")
        root = self.create("XJ.RET.002")
        self.rules.transition(base["rule_id"], "RETIRE")
        with self.assertRaises(RuleDependencyError):
            self.deps.add_dependency(root["rule_id"], base["rule_id"])

    def test_unrelated_rule_graphs_are_isolated(self):
        one = self.create("XJ.ISO.001")
        two = self.create("XJ.ISO.002")
        other = self.create("REAL.ISO.001", "REAL")
        self.deps.add_dependency(two["rule_id"], one["rule_id"])
        result = self.deps.resolve(other["rule_id"])
        self.assertEqual(result["ordered_rule_codes"], ["REAL.ISO.001"])
        self.assertTrue(result["valid"])


if __name__ == "__main__":
    unittest.main()
