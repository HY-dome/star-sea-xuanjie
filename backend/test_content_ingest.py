import tempfile
import unittest
from pathlib import Path
from content_ingest import ContentStore, inspect_content, validate_manifest

class ContentIngestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ContentStore(Path(self.tmp.name) / "test.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def test_hash_is_stable_and_never_canon(self):
        a = inspect_content("../卷一.md", "玄初少年")
        b = inspect_content("卷一.md", "玄初少年")
        self.assertEqual(a["sha256"], b["sha256"])
        self.assertEqual(a["filename"], "卷一.md")
        self.assertEqual(inspect_content(r"C:\private\卷二.md", "内容")["filename"], "卷二.md")
        self.assertFalse(a["canon_write_allowed"])
        self.assertEqual(a["lifecycle_status"], "REVIEW")

    def test_reject_unknown_evidence_and_source(self):
        with self.assertRaises(ValueError):
            inspect_content("资料.txt", "内容", evidence_status="AUTO_CANON")
        with self.assertRaises(ValueError):
            inspect_content("资料.txt", "内容", source_kind="UNKNOWN_SOURCE")

    def test_persists_original_and_provenance(self):
        saved = self.store.ingest("卷一.md", "正文内容", source_reference="聊天记录第1份")
        record = self.store.get_record(saved["id"])
        self.assertEqual(record["content"], "正文内容")
        self.assertEqual(record["source_reference"], "聊天记录第1份")
        self.assertEqual(record["lifecycle_status"], "REVIEW")
        self.assertFalse(record["canon_write_allowed"])

    def test_exact_duplicate_is_detected(self):
        first = self.store.ingest("原稿.md", "相同正文")
        second = self.store.ingest("副本.md", "相同正文")
        self.assertEqual(first["lifecycle_status"], "REVIEW")
        self.assertEqual(second["lifecycle_status"], "DUPLICATE")
        self.assertEqual(second["duplicate_of"], first["id"])

    def test_same_name_different_content_is_conflict(self):
        first = self.store.ingest("第一卷.md", "旧版本")
        second = self.store.ingest("第一卷.md", "新版本")
        self.assertEqual(second["lifecycle_status"], "CONFLICT")
        self.assertEqual(second["conflict_with"], first["id"])

    def test_review_audit_and_canon_protection(self):
        saved = self.store.ingest("设定.md", "设定内容")
        reviewed = self.store.review(saved["id"], "MARK_STRUCTURED", "已完成结构化初审")
        self.assertEqual(reviewed["lifecycle_status"], "STRUCTURED")
        self.assertEqual(len(reviewed["audit_history"]), 2)
        with self.assertRaises(ValueError):
            self.store.review(saved["id"], "WRITE_CANON")
        self.assertFalse(reviewed["canon_write_allowed"])

    def test_batch_ingest_is_atomic_and_detects_in_batch_duplicates(self):
        items = [
            {"filename": "甲.md", "content": "同一段内容"},
            {"filename": "乙.md", "content": "同一段内容"},
            {"filename": "丙.md", "content": "另一段内容"},
        ]
        results = self.store.ingest_many(items)
        self.assertEqual(len(results), 3)
        self.assertEqual(results[0]["lifecycle_status"], "REVIEW")
        self.assertEqual(results[1]["lifecycle_status"], "DUPLICATE")
        self.assertEqual(results[2]["lifecycle_status"], "REVIEW")
        self.assertFalse(any(item["canon_write_allowed"] for item in results))

    def test_batch_ingest_rolls_back_on_invalid_item(self):
        with self.assertRaises(ValueError):
            self.store.ingest_many([
                {"filename": "有效.md", "content": "这条不应保存"},
                {"filename": "非法.md", "content": "内容", "evidence_status": "AUTO_CANON"},
            ])
        self.assertEqual(self.store.list_records(), [])

    def test_world_entity_and_source_traceability(self):
        record = self.store.ingest("人物设定.md", "林玄，星海玄界主角")
        entity = self.store.create_entity("CHARACTER", "林玄", "主角人物档案")
        self.assertTrue(entity["created"])
        duplicate = self.store.create_entity("CHARACTER", "林玄", "重复创建不覆盖原档")
        self.assertFalse(duplicate["created"])
        link = self.store.link_entity_source(entity["id"], record["id"], "SUPPORTS", "人物身份来源")
        self.assertEqual(link["relation"], "SUPPORTS")
        detail = self.store.get_entity(entity["id"])
        self.assertEqual(detail["sources"][0]["record_id"], record["id"])
        self.assertFalse(detail["canon_write_allowed"])

    def test_entity_link_rejects_missing_records(self):
        entity = self.store.create_entity("LOCATION", "星海大陆")
        with self.assertRaises(LookupError):
            self.store.link_entity_source(entity["id"], "missing-record")

    def test_entity_relations_are_idempotent_and_validated(self):
        a = self.store.create_entity("CHARACTER", "林玄")
        b = self.store.create_entity("FACTION", "星海宗")
        relation = self.store.link_entities(a["id"], b["id"], "MEMBER_OF", "林玄加入星海宗")
        self.store.link_entities(a["id"], b["id"], "MEMBER_OF", "重复关联")
        self.assertEqual(relation["source_name"], "林玄")
        self.assertEqual(len(self.store.list_entity_relations(a["id"])), 1)
        with self.assertRaises(ValueError):
            self.store.link_entities(a["id"], a["id"], "RELATED_TO")
        with self.assertRaises(ValueError):
            self.store.link_entities(a["id"], b["id"], "UNKNOWN")

    def test_world_graph_returns_nodes_and_edges_without_canon_write(self):
        a = self.store.create_entity("CHARACTER", "林玄")
        b = self.store.create_entity("FACTION", "星海宗")
        self.store.link_entities(a["id"], b["id"], "MEMBER_OF")
        graph = self.store.list_world_graph()
        self.assertEqual(graph["node_count"], 2)
        self.assertEqual(graph["edge_count"], 1)
        self.assertEqual(graph["edges"][0]["relation"], "MEMBER_OF")
        self.assertFalse(graph["canon_write_allowed"])

    def test_event_timeline_supports_uncertain_dates_and_locations(self):
        event = self.store.create_entity("EVENT", "星海初战")
        place = self.store.create_entity("LOCATION", "星海边境")
        saved = self.store.set_event_date(event["id"], "第三纪元中期", "ERA", place["id"])
        self.assertEqual(saved["date_precision"], "ERA")
        self.assertEqual(saved["location_name"], "星海边境")
        self.assertEqual(self.store.list_event_timeline()[0]["name"], "星海初战")
        with self.assertRaises(ValueError):
            self.store.set_event_date(place["id"], "纪元初", "ERA")

    def test_manifest_counts(self):
        manifest = {"known_totals": {"planned_volumes": 2, "space_layers": 11,
                    "character_ids": 136, "planned_chapters": 2900}, "volumes": [{}, {}]}
        self.assertTrue(validate_manifest(manifest)["passed"])

if __name__ == "__main__":
    unittest.main()

class WorldCalendarTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ContentStore(Path(self.tmp.name) / "calendar.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def test_era_registry_and_chronological_sort(self):
        self.store.create_era("ERA_2", "第二纪元", 2)
        self.store.create_era("ERA_1", "第一纪元", 1)
        later = self.store.create_entity("EVENT", "后期事件")
        earlier = self.store.create_entity("EVENT", "早期事件")
        self.store.set_event_date(later["id"], "第二纪元·第3年", "YEAR", "", "ERA_2", 3, 1)
        self.store.set_event_date(earlier["id"], "第一纪元·第80年", "YEAR", "", "ERA_1", 80, 20)
        timeline = self.store.list_event_timeline()
        self.assertEqual([item["name"] for item in timeline], ["早期事件", "后期事件"])
        self.assertEqual(timeline[0]["era_name"], "第一纪元")

    def test_duplicate_era_order_rejected(self):
        self.store.create_era("ERA_A", "甲纪元", 1)
        with self.assertRaises(ValueError):
            self.store.create_era("ERA_B", "乙纪元", 1)

    def test_numeric_date_requires_registered_era(self):
        event = self.store.create_entity("EVENT", "测试事件")
        with self.assertRaises(LookupError):
            self.store.set_event_date(event["id"], "未知纪元第1年", "YEAR", "", "MISSING", 1, 1)

    def test_existing_timeline_schema_is_upgraded_without_losing_rows(self):
        import sqlite3
        legacy_path = Path(self.tmp.name) / "legacy.sqlite3"
        conn = sqlite3.connect(legacy_path)
        conn.executescript("""
            CREATE TABLE world_entities (id TEXT PRIMARY KEY, entity_type TEXT NOT NULL, name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '', lifecycle_status TEXT NOT NULL DEFAULT 'REVIEW',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(entity_type,name));
            CREATE TABLE world_event_timeline (entity_id TEXT PRIMARY KEY, event_date TEXT NOT NULL,
                date_precision TEXT NOT NULL DEFAULT 'UNKNOWN', location_entity_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL, FOREIGN KEY(entity_id) REFERENCES world_entities(id));
            INSERT INTO world_entities(id,entity_type,name,created_at,updated_at)
                VALUES('evt-old','EVENT','旧事件','now','now');
            INSERT INTO world_event_timeline(entity_id,event_date,date_precision,created_at,updated_at)
                VALUES('evt-old','远古时期','UNKNOWN','now','now');
        """)
        conn.commit(); conn.close()
        upgraded = ContentStore(legacy_path)
        timeline = upgraded.list_event_timeline()
        self.assertEqual(timeline[0]["name"], "旧事件")
        self.assertEqual(timeline[0]["event_date"], "远古时期")
        self.assertEqual(timeline[0]["era_code"], "")

class CharacterHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = ContentStore(Path(self.temp_dir.name) / "character-history.sqlite3")
        self.character = self.store.create_entity("CHARACTER", "林玄")
        self.faction = self.store.create_entity("FACTION", "星海宗")
        self.civilization = self.store.create_entity("CIVILIZATION", "星海文明")
        self.store.create_era("ERA1", "第一纪元", 1)
        self.store.create_era("ERA2", "第二纪元", 2)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_cultivation_history_accepts_established_realm(self):
        row = self.store.add_cultivation_record(self.character["id"], "化神", "中期", "突破后稳定", "ERA1", 120)
        self.assertEqual(row["realm"], "化神")
        self.assertEqual(row["substage"], "中期")
        self.assertFalse(row["canon_write_allowed"])
        self.assertEqual(len(self.store.list_cultivation_history(self.character["id"])), 1)

    def test_cultivation_rejects_unknown_realm_and_non_character(self):
        with self.assertRaises(ValueError):
            self.store.add_cultivation_record(self.character["id"], "宇宙主宰")
        with self.assertRaises(LookupError):
            self.store.add_cultivation_record(self.faction["id"], "化神")

    def test_cultivation_numeric_year_requires_registered_era(self):
        with self.assertRaises(ValueError):
            self.store.add_cultivation_record(self.character["id"], "炼气", year_in_era=3)
        with self.assertRaises(LookupError):
            self.store.add_cultivation_record(self.character["id"], "炼气", era_code="NOPE", year_in_era=3)

    def test_affiliation_history_supports_faction_and_civilization(self):
        row = self.store.add_character_affiliation(self.character["id"], self.faction["id"], "内门弟子", "ERA1", 10, "ERA2", 3)
        self.assertEqual(row["organization_name"], "星海宗")
        self.assertEqual(len(self.store.list_character_affiliations(self.character["id"])), 1)
        second = self.store.add_character_affiliation(self.character["id"], self.civilization["id"], "守护者")
        self.assertEqual(second["organization_name"], "星海文明")

    def test_affiliation_rejects_wrong_entity_and_reversed_period(self):
        with self.assertRaises(LookupError):
            self.store.add_character_affiliation(self.character["id"], self.character["id"])
        with self.assertRaises(ValueError):
            self.store.add_character_affiliation(self.character["id"], self.faction["id"], start_era_code="ERA2", start_year=8, end_era_code="ERA1", end_year=2)

    def test_affiliation_requires_valid_era_for_numeric_year(self):
        with self.assertRaises(ValueError):
            self.store.add_character_affiliation(self.character["id"], self.faction["id"], start_year=1)
