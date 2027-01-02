import tempfile
import unittest
from pathlib import Path

from world_rule_registry import (
    RuleConflictError,
    RuleValidationError,
    WorldRuleStore,
)


class WorldRuleStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = WorldRuleStore(Path(self.temp_dir.name) / "rules.sqlite3")

    def tearDown(self):
        self.temp_dir.cleanup()

    def rule(self, **overrides):
        data = {
            "rule_code": "XJ.ENV.001",
            "name": "玄界环境能量衰减",
            "system": "XUANJIE",
            "category": "ENVIRONMENT",
            "description": "测试用规则草稿。",
            "priority": 100,
            "scope": {"layer": "U03"},
            "parameters": {"decay_rate": "0.01"},
            "cost": {"energy": "灵气"},
            "effect": {"operation": "ADJUST_ENVIRONMENT"},
            "source_reference": "设计依据：测试规则",
            "evidence_status": "D-DESIGNED",
        }
        data.update(overrides)
        return data

    def test_create_rule_starts_as_inert_draft(self):
        item = self.store.create_rule(self.rule(), actor="tester")
        self.assertEqual(item["lifecycle_status"], "DRAFT")
        self.assertEqual(item["system"], "XUANJIE")
        self.assertFalse(item["execution_implemented"])
        self.assertEqual(item["scope"], {"layer": "U03"})
        self.assertEqual(item["created_by"], "tester")

    def test_rule_code_is_unique(self):
        self.store.create_rule(self.rule())
        with self.assertRaises(RuleConflictError):
            self.store.create_rule(self.rule(name="重复编号"))

    def test_hybrid_requires_explicit_cross_system_bridge(self):
        with self.assertRaises(RuleValidationError):
            self.store.create_rule(self.rule(system="HYBRID"))

    def test_hybrid_bridge_requires_both_systems_and_mapping(self):
        invalid = {"source_system": "REAL", "target_system": "REAL", "mapping": "映射"}
        with self.assertRaises(RuleValidationError):
            self.store.create_rule(self.rule(system="HYBRID", bridge=invalid))
        invalid = {"source_system": "REAL", "target_system": "XUANJIE", "mapping": ""}
        with self.assertRaises(RuleValidationError):
            self.store.create_rule(self.rule(system="HYBRID", bridge=invalid))

    def test_real_rule_cannot_mutate_physical_constants(self):
        with self.assertRaises(RuleValidationError):
            self.store.create_rule(self.rule(
                system="REAL",
                effect={"writes": {"gravitational_constant": 1}},
            ))

    def test_hybrid_rule_cannot_mutate_real_physics(self):
        bridge = {
            "source_system": "REAL",
            "target_system": "XUANJIE",
            "mapping": "将辐射输入映射为玄界环境能量",
            "mutates_real_physics": False,
        }
        with self.assertRaises(RuleValidationError):
            self.store.create_rule(self.rule(
                system="HYBRID",
                bridge={**bridge, "writes_real_constants": True},
            ))

    def test_rejects_non_finite_json_numbers(self):
        with self.assertRaises(RuleValidationError):
            self.store.create_rule(self.rule(parameters={"bad": float("nan")}))

    def test_lifecycle_requires_review_and_approval_before_publish(self):
        item = self.store.create_rule(self.rule())
        with self.assertRaises(RuleValidationError):
            self.store.transition(item["rule_id"], "PUBLISH")
        item = self.store.transition(item["rule_id"], "SUBMIT", actor="editor")
        self.assertEqual(item["lifecycle_status"], "REVIEW")
        item = self.store.transition(item["rule_id"], "APPROVE", actor="admin")
        self.assertEqual(item["lifecycle_status"], "APPROVED")
        item = self.store.transition(item["rule_id"], "PUBLISH", actor="admin")
        self.assertEqual(item["lifecycle_status"], "PUBLISHED")
        self.assertFalse(item["execution_implemented"])

    def test_publish_requires_traceable_source(self):
        item = self.store.create_rule(self.rule(source_reference=""))
        self.store.transition(item["rule_id"], "SUBMIT")
        self.store.transition(item["rule_id"], "APPROVE")
        with self.assertRaises(RuleValidationError):
            self.store.transition(item["rule_id"], "PUBLISH")

    def test_publish_blocks_same_scope_same_priority_conflict(self):
        first = self.store.create_rule(self.rule(rule_code="XJ.ENV.001"))
        second = self.store.create_rule(self.rule(rule_code="XJ.ENV.002"))
        self.assertEqual(len(self.store.find_conflicts(first["rule_id"])), 1)
        self.store.transition(first["rule_id"], "SUBMIT")
        self.store.transition(first["rule_id"], "APPROVE")
        self.store.transition(first["rule_id"], "PUBLISH")
        self.store.transition(second["rule_id"], "SUBMIT")
        self.store.transition(second["rule_id"], "APPROVE")
        with self.assertRaises(RuleConflictError):
            self.store.transition(second["rule_id"], "PUBLISH")

    def test_different_priority_is_not_exact_conflict(self):
        first = self.store.create_rule(self.rule(rule_code="XJ.ENV.001", priority=100))
        second = self.store.create_rule(self.rule(rule_code="XJ.ENV.002", priority=200))
        self.assertEqual(self.store.find_conflicts(first["rule_id"]), [])
        self.assertEqual(self.store.find_conflicts(second["rule_id"]), [])

    def test_list_filters_and_paginates(self):
        self.store.create_rule(self.rule(rule_code="XJ.ENV.001"))
        self.store.create_rule(self.rule(rule_code="REAL.ORBIT.001", name="轨道参数约束",
                                         system="REAL", category="ORBIT", scope={}))
        result = self.store.list_rules(system="XUANJIE", limit=1, offset=0)
        self.assertEqual(result["total"], 1)
        self.assertEqual(len(result["items"]), 1)
        self.assertFalse(result["has_more"])

    def test_audit_history_records_lifecycle_actions(self):
        item = self.store.create_rule(self.rule(), actor="creator")
        self.store.transition(item["rule_id"], "SUBMIT", actor="editor", note="提交审核")
        history = self.store.audit_history(item["rule_id"])
        self.assertEqual([row["action"] for row in history], ["SUBMIT", "CREATE_DRAFT"])
        self.assertEqual(history[0]["actor"], "editor")


    def test_semantic_version_must_follow_major_minor_patch(self):
        with self.assertRaises(RuleValidationError):
            self.store.create_rule(self.rule(semantic_version="v1"))
        with self.assertRaises(RuleValidationError):
            self.store.create_rule(self.rule(semantic_version="01.2.3"))

    def test_publish_creates_immutable_content_snapshot(self):
        item = self.store.create_rule(self.rule(semantic_version="1.2.3"))
        self.store.transition(item["rule_id"], "SUBMIT")
        self.store.transition(item["rule_id"], "APPROVE")
        published = self.store.transition(item["rule_id"], "PUBLISH", actor="publisher")
        self.assertEqual(published["semantic_version"], "1.2.3")
        versions = self.store.list_published_versions(item["rule_id"])
        self.assertEqual(len(versions), 1)
        snapshot = self.store.get_published_version(item["rule_id"], "1.2.3")
        self.assertTrue(snapshot["immutable"])
        self.assertEqual(snapshot["snapshot"]["parameters"], {"decay_rate": "0.01"})
        self.assertEqual(len(snapshot["content_hash"]), 64)

    def test_published_snapshot_rejects_database_mutation(self):
        item = self.store.create_rule(self.rule())
        self.store.transition(item["rule_id"], "SUBMIT")
        self.store.transition(item["rule_id"], "APPROVE")
        self.store.transition(item["rule_id"], "PUBLISH")
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store._connect() as conn:
                conn.execute("UPDATE world_rule_versions SET content_hash='tampered' WHERE rule_id=?",
                             (item["rule_id"],))


if __name__ == "__main__":
    unittest.main()
