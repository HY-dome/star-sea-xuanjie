import sqlite3
import tempfile
import unittest
from pathlib import Path

from spatial_frame_store import SpatialFrameError, SpatialFrameStore


class SpatialFrameStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SpatialFrameStore(Path(self.temp.name) / "frames.sqlite3")
        self.world = "XH-TEST-SPATIAL-001"

    def tearDown(self):
        self.temp.cleanup()

    def test_migrates_legacy_frame_table_with_identity_orientation(self):
        legacy_path = Path(self.temp.name) / "legacy.sqlite3"
        conn = sqlite3.connect(legacy_path)
        try:
            conn.execute("""
                CREATE TABLE spatial_reference_frames (
                    world_id TEXT NOT NULL, frame_id TEXT NOT NULL, parent_frame_id TEXT,
                    level TEXT NOT NULL, unit TEXT NOT NULL, position_json TEXT NOT NULL,
                    entity_id TEXT, source_reference TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    PRIMARY KEY(world_id, frame_id)
                )
            """)
            conn.execute(
                "INSERT INTO spatial_reference_frames VALUES(?,?,?,?,?,?,?,?,?,?)",
                (self.world, "legacy-root", None, "universe", "m",
                 '{"x":"0","y":"0","z":"0"}', None, "", "2027-01-01T00:00:00Z", "2027-01-01T00:00:00Z"),
            )
            conn.commit()
        finally:
            conn.close()
        migrated = SpatialFrameStore(legacy_path)
        saved = migrated.get_frame(self.world, "legacy-root")
        self.assertEqual(saved["orientation"], {"x": 0, "y": 0, "z": 0, "w": 1})
        composed = migrated.compose_position(self.world, "legacy-root")
        self.assertEqual(composed["coordinate_model"], "hierarchical-local-v2")
        with migrated._connect() as conn:
            legacy_columns = conn.execute(
                "SELECT world_id,frame_id,parent_frame_id,level,unit,position_json,entity_id,source_reference,created_at,updated_at "
                "FROM spatial_reference_frames WHERE world_id=? AND frame_id=?",
                (self.world, "legacy-root"),
            ).fetchone()
        self.assertEqual(legacy_columns["frame_id"], "legacy-root")

    def test_persists_and_composes_nested_frames(self):
        self.store.put_frame(self.world, "universe", "universe", {"x": "100000000000000000000", "y": 0, "z": 0}, "pc")
        self.store.put_frame(self.world, "galaxy", "galaxy", {"x": 2, "y": 0, "z": 0}, "ly", "universe")
        self.store.put_frame(self.world, "planet", "planetary_body", {"x": 10, "y": 0, "z": 0}, "km", "galaxy", entity_id="XH-TEST-PLANET-001")
        composed = self.store.compose_position(self.world, "planet")
        self.assertEqual(composed["leaf_frame_id"], "planet")
        self.assertEqual(composed["precision"], "decimal-string")
        self.assertEqual(len(self.store.list_frames(self.world)), 3)
        self.assertEqual(self.store.list_frames(self.world, "galaxy")[0]["frame_id"], "planet")

    def test_persists_and_composes_frame_orientation(self):
        half = 0.7071067811865476
        self.store.put_frame(
            self.world, "root", "universe", {"x": 0, "y": 0, "z": 0},
            orientation={"x": 0, "y": 0, "z": half, "w": half},
        )
        self.store.put_frame(
            self.world, "galaxy", "galaxy", {"x": 2, "y": 0, "z": 0},
            parent_frame_id="root", unit="km",
        )
        saved = self.store.get_frame(self.world, "root")
        self.assertAlmostEqual(saved["orientation"]["z"], half, places=12)
        composed = self.store.compose_position(self.world, "galaxy")
        self.assertTrue(composed["position_m"]["y"].startswith("2000"))
        self.assertAlmostEqual(float(composed["orientation"]["z"]), half, places=12)

    def test_composes_relative_transform_between_nested_frames(self):
        half = 0.7071067811865476
        self.store.put_frame(
            self.world, "root", "universe", {"x": 0, "y": 0, "z": 0},
            orientation={"x": 0, "y": 0, "z": half, "w": half},
        )
        self.store.put_frame(
            self.world, "galaxy", "galaxy", {"x": 2, "y": 0, "z": 0},
            "km", "root",
        )
        self.store.put_frame(
            self.world, "planet", "planetary_body", {"x": 1, "y": 0, "z": 0},
            "km", "galaxy",
        )
        relative = self.store.compose_relative_position(self.world, "planet", "galaxy")
        self.assertEqual(relative["origin_frame_id"], "galaxy")
        self.assertEqual(relative["target_frame_id"], "planet")
        self.assertAlmostEqual(float(relative["position_m"]["x"]), 1000.0, places=8)
        self.assertAlmostEqual(float(relative["position_m"]["y"]), 0.0, places=8)

    def test_spatial_schema_version_and_integrity_are_auditable(self):
        status = self.store.schema_status()
        self.assertEqual(status["schema_version"], 2)
        self.assertEqual(status["coordinate_model"], "hierarchical-local-v2")
        self.assertTrue(status["orientation_column"])
        self.assertEqual(status["integrity_check"], "ok")
        self.assertEqual(status["foreign_key_errors"], 0)
        self.assertTrue(status["compatible"])
        self.assertIn("旧版读取器", status["rollback_compatibility"])
        self.assertEqual(status["migrations"][0]["version"], 2)

    def test_legacy_schema_migration_is_recorded_and_idempotent(self):
        legacy_path = Path(self.temp.name) / "legacy-migration.sqlite3"
        conn = sqlite3.connect(legacy_path)
        try:
            conn.execute("""
                CREATE TABLE spatial_reference_frames (
                    world_id TEXT NOT NULL, frame_id TEXT NOT NULL, parent_frame_id TEXT,
                    level TEXT NOT NULL, unit TEXT NOT NULL, position_json TEXT NOT NULL,
                    entity_id TEXT, source_reference TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    PRIMARY KEY(world_id, frame_id)
                )
            """)
            conn.commit()
        finally:
            conn.close()
        migrated = SpatialFrameStore(legacy_path)
        first = migrated.schema_status()
        SpatialFrameStore(legacy_path)
        second = migrated.schema_status()
        self.assertTrue(first["compatible"])
        self.assertEqual(first["schema_version"], 2)
        self.assertEqual(len(first["migrations"]), 1)
        self.assertEqual(first["migrations"], second["migrations"])

    def test_batch_relative_transforms_share_origin_and_preserve_world_isolation(self):
        half = 0.7071067811865476
        self.store.put_frame(
            self.world, "root", "universe", {"x": 0, "y": 0, "z": 0},
            orientation={"x": 0, "y": 0, "z": half, "w": half},
        )
        self.store.put_frame(self.world, "galaxy", "galaxy", {"x": 10, "y": 0, "z": 0}, "km", "root")
        self.store.put_frame(self.world, "planet-a", "planetary_body", {"x": 1, "y": 0, "z": 0}, "km", "galaxy")
        self.store.put_frame(self.world, "planet-b", "planetary_body", {"x": 2, "y": 0, "z": 0}, "km", "galaxy")
        batch = self.store.compose_relative_positions(self.world, ["planet-a", "planet-b"], "galaxy")
        self.assertEqual(batch["count"], 2)
        self.assertTrue(batch["read_only"])
        self.assertAlmostEqual(float(batch["items"][0]["position_m"]["x"]), 1000.0, places=8)
        self.assertAlmostEqual(float(batch["items"][1]["position_m"]["x"]), 2000.0, places=8)
        with self.assertRaises(SpatialFrameError):
            self.store.compose_relative_positions("XH-TEST-SPATIAL-OTHER", ["planet-a"], "galaxy")
        with self.assertRaises(SpatialFrameError):
            self.store.compose_relative_positions(self.world, ["planet-a", "planet-a"], "galaxy")
        with self.assertRaises(SpatialFrameError):
            self.store.compose_relative_positions(self.world, ["missing"], "galaxy")

    def test_rejects_missing_parent_and_invalid_level_order(self):
        with self.assertRaises(SpatialFrameError):
            self.store.put_frame(self.world, "child", "galaxy", {"x": 0, "y": 0, "z": 0}, parent_frame_id="missing")
        self.store.put_frame(self.world, "root", "galaxy", {"x": 0, "y": 0, "z": 0})
        with self.assertRaises(SpatialFrameError):
            self.store.put_frame(self.world, "bad-child", "universe", {"x": 0, "y": 0, "z": 0}, parent_frame_id="root")

    def test_rejects_parent_cycles_and_keeps_worlds_isolated(self):
        self.store.put_frame(self.world, "root", "universe", {"x": 0, "y": 0, "z": 0})
        self.store.put_frame(self.world, "child", "galaxy", {"x": 1, "y": 0, "z": 0}, parent_frame_id="root")
        with self.assertRaises(SpatialFrameError):
            self.store.put_frame(self.world, "root", "universe", {"x": 0, "y": 0, "z": 0}, parent_frame_id="child")
        self.store.put_frame("XH-TEST-SPATIAL-002", "root", "universe", {"x": 9, "y": 0, "z": 0})
        self.assertEqual(self.store.get_frame(self.world, "root")["position"]["x"], 0)
        self.assertEqual(self.store.get_frame("XH-TEST-SPATIAL-002", "root")["position"]["x"], 9)

    def test_rejects_invalid_coordinates(self):
        with self.assertRaises(SpatialFrameError):
            self.store.put_frame(self.world, "bad", "universe", {"x": "NaN", "y": 0, "z": 0})



    def test_pagination_is_stable_and_reports_remaining_items(self):
        for index in range(5):
            self.store.put_frame(
                self.world, f"root-{index}", "universe",
                {"x": index, "y": 0, "z": 0},
            )
        first = self.store.list_frames_page(self.world, limit=2, offset=0)
        second = self.store.list_frames_page(self.world, limit=2, offset=2)
        third = self.store.list_frames_page(self.world, limit=2, offset=4)
        self.assertEqual(first["total"], 5)
        self.assertEqual(len(first["items"]), 2)
        self.assertTrue(first["has_more"])
        self.assertEqual(len(second["items"]), 2)
        self.assertTrue(second["has_more"])
        self.assertEqual(len(third["items"]), 1)
        self.assertFalse(third["has_more"])
        self.assertNotEqual(first["items"][0]["frame_id"], second["items"][0]["frame_id"])

    def test_rejects_parent_level_update_that_invalidates_children(self):
        self.store.put_frame(self.world, "root", "universe", {"x": 0, "y": 0, "z": 0})
        self.store.put_frame(self.world, "galaxy", "galaxy", {"x": 1, "y": 0, "z": 0}, parent_frame_id="root")
        with self.assertRaises(SpatialFrameError):
            self.store.put_frame(self.world, "root", "city", {"x": 0, "y": 0, "z": 0})
        self.assertEqual(self.store.get_frame(self.world, "root")["level"], "universe")

    def test_rejects_invalid_pagination_arguments(self):
        with self.assertRaises(SpatialFrameError):
            self.store.list_frames_page(self.world, limit=0)
        with self.assertRaises(SpatialFrameError):
            self.store.list_frames_page(self.world, offset=-1)


    def test_bounded_subtree_query_returns_depth_and_pagination(self):
        self.store.put_frame(self.world, "root", "universe", {"x": 0, "y": 0, "z": 0})
        self.store.put_frame(self.world, "galaxy-a", "galaxy", {"x": 1, "y": 0, "z": 0}, parent_frame_id="root")
        self.store.put_frame(self.world, "galaxy-b", "galaxy", {"x": 2, "y": 0, "z": 0}, parent_frame_id="root")
        self.store.put_frame(self.world, "planet", "planetary_body", {"x": 3, "y": 0, "z": 0}, parent_frame_id="galaxy-a")
        first = self.store.list_subtree_page(self.world, "root", max_depth=2, limit=2, offset=0)
        second = self.store.list_subtree_page(self.world, "root", max_depth=2, limit=2, offset=2)
        self.assertEqual(first["total"], 4)
        self.assertEqual([item["depth"] for item in first["items"]], [0, 1])
        self.assertTrue(first["has_more"])
        self.assertEqual([item["frame_id"] for item in second["items"]], ["galaxy-b", "planet"])
        self.assertFalse(second["has_more"])
        shallow = self.store.list_subtree_page(self.world, "root", max_depth=0)
        self.assertEqual([item["frame_id"] for item in shallow["items"]], ["root"])

    def test_subtree_query_rejects_missing_root_and_invalid_bounds(self):
        with self.assertRaises(SpatialFrameError):
            self.store.list_subtree_page(self.world, "missing")
        self.store.put_frame(self.world, "root", "universe", {"x": 0, "y": 0, "z": 0})
        with self.assertRaises(SpatialFrameError):
            self.store.list_subtree_page(self.world, "root", max_depth=9)
        with self.assertRaises(SpatialFrameError):
            self.store.list_subtree_page(self.world, "root", limit=501)


    def test_thousand_frame_catalog_pages_and_tile_queries_are_bounded(self):
        self.store.put_frame(self.world, "root", "universe", {"x": 0, "y": 0, "z": 0})
        for index in range(1000):
            self.store.put_frame(
                self.world, f"galaxy-{index:04d}", "galaxy",
                {"x": index, "y": 0, "z": 0}, parent_frame_id="root",
            )
        first = self.store.list_frames_page(self.world, limit=500, offset=0)
        second = self.store.list_frames_page(self.world, limit=500, offset=500)
        subtree = self.store.list_subtree_page(self.world, "root", max_depth=1, limit=500)
        self.assertEqual(first["total"], 1001)
        self.assertEqual(len(first["items"]), 500)
        self.assertTrue(first["has_more"])
        self.assertEqual(len(second["items"]), 500)
        self.assertTrue(second["has_more"])
        self.assertEqual(subtree["total"], 1001)
        self.assertEqual(len(subtree["items"]), 500)
        self.assertTrue(subtree["has_more"])
        tiles = self.store.query_child_tiles(
            self.world, "root",
            {"min_x": "0", "max_x": "1000", "min_y": "-1", "max_y": "1",
             "min_z": "-1", "max_z": "1"},
            tile_size_m="100", limit=500,
        )
        self.assertEqual(tiles["total_children"], 1000)
        self.assertEqual(tiles["matched_count"], 1000)
        self.assertEqual(len(tiles["items"]), 500)
        self.assertTrue(tiles["has_more"])


    def test_decimal_spatial_tile_query_filters_and_groups_children(self):
        self.store.put_frame(self.world, "root", "universe", {"x": 0, "y": 0, "z": 0})
        self.store.put_frame(self.world, "near-a", "galaxy", {"x": "1500", "y": "0", "z": "0"}, "m", "root")
        self.store.put_frame(self.world, "near-b", "galaxy", {"x": "1.5", "y": "0", "z": "0"}, "km", "root")
        self.store.put_frame(self.world, "far", "galaxy", {"x": "9000000", "y": "0", "z": "0"}, "m", "root")
        result = self.store.query_child_tiles(
            self.world, "root",
            {"min_x": "0", "max_x": "2000", "min_y": "-1", "max_y": "1",
             "min_z": "-1", "max_z": "1"},
            tile_size_m="1000", limit=10,
        )
        self.assertEqual(result["total_children"], 3)
        self.assertEqual(result["matched_count"], 2)
        self.assertTrue(result["scan_complete"])
        self.assertEqual({item["frame_id"] for item in result["items"]}, {"near-a", "near-b"})
        self.assertEqual({item["tile_key"] for item in result["items"]}, {"root/1/0/0"})
        self.assertEqual(result["items"][0]["position_m"]["x"], "1500")
        page = self.store.query_child_tiles(
            self.world, "root",
            {"min_x": "0", "max_x": "2000", "min_y": "-1", "max_y": "1",
             "min_z": "-1", "max_z": "1"},
            tile_size_m="1000", limit=1, offset=1,
        )
        self.assertEqual(len(page["items"]), 1)
        self.assertFalse(page["has_more"])

    def test_decimal_spatial_tile_query_rejects_invalid_bounds_and_isolates_worlds(self):
        self.store.put_frame(self.world, "root", "universe", {"x": 0, "y": 0, "z": 0})
        self.store.put_frame("XH-TEST-SPATIAL-OTHER", "root", "universe", {"x": 0, "y": 0, "z": 0})
        with self.assertRaises(SpatialFrameError):
            self.store.query_child_tiles(
                self.world, "missing",
                {"min_x": 0, "max_x": 1, "min_y": 0, "max_y": 1, "min_z": 0, "max_z": 1},
            )
        with self.assertRaises(SpatialFrameError):
            self.store.query_child_tiles(
                self.world, "root",
                {"min_x": "2", "max_x": "1", "min_y": 0, "max_y": 1, "min_z": 0, "max_z": 1},
            )
        with self.assertRaises(SpatialFrameError):
            self.store.query_child_tiles(
                self.world, "root",
                {"min_x": 0, "max_x": 1, "min_y": 0, "max_y": 1, "min_z": 0, "max_z": 1},
                tile_size_m="0",
            )
        result = self.store.query_child_tiles(
            self.world, "root",
            {"min_x": 0, "max_x": 1, "min_y": 0, "max_y": 1, "min_z": 0, "max_z": 1},
        )
        self.assertEqual(result["total_children"], 0)

    def test_decimal_spatial_tile_query_bounds_candidate_scan(self):
        self.store.put_frame(self.world, "root", "universe", {"x": 0, "y": 0, "z": 0})
        for index in range(4):
            self.store.put_frame(self.world, f"child-{index}", "galaxy",
                                 {"x": index, "y": 0, "z": 0}, parent_frame_id="root")
        result = self.store.query_child_tiles(
            self.world, "root",
            {"min_x": 0, "max_x": 10, "min_y": 0, "max_y": 1, "min_z": 0, "max_z": 1},
            max_candidates=2,
        )
        self.assertEqual(result["scanned_children"], 2)
        self.assertFalse(result["scan_complete"])
        self.assertTrue(result["has_more"])
        self.assertEqual(result["next_candidate_offset"], 2)
        next_batch = self.store.query_child_tiles(
            self.world, "root",
            {"min_x": 0, "max_x": 10, "min_y": 0, "max_y": 1, "min_z": 0, "max_z": 1},
            max_candidates=2, candidate_offset=result["next_candidate_offset"],
        )
        self.assertEqual(next_batch["scanned_children"], 2)
        self.assertTrue(next_batch["scan_complete"])
        self.assertEqual(next_batch["candidate_offset"], 2)
        self.assertEqual(next_batch["next_candidate_offset"], 4)
        self.assertEqual(
            {item["frame_id"] for item in result["items"] + next_batch["items"]},
            {"child-0", "child-1", "child-2", "child-3"},
        )


    def test_one_thousand_spatial_children_resume_in_bounded_batches(self):
        self.store.put_frame(self.world, "root", "universe", {"x": 0, "y": 0, "z": 0})
        for index in range(1000):
            self.store.put_frame(
                self.world, f"tile-child-{index:04d}", "galaxy",
                {"x": str(index * 1000), "y": str(-(index % 7)), "z": "0"},
                "m", "root",
            )
        candidate_offset = 0
        collected = []
        batches = 0
        while True:
            page = self.store.query_child_tiles(
                self.world, "root",
                {"min_x": "0", "max_x": "1000000", "min_y": "-10", "max_y": "1",
                 "min_z": "-1", "max_z": "1"},
                tile_size_m="10000", limit=500, max_candidates=250,
                candidate_offset=candidate_offset,
            )
            collected.extend(item["frame_id"] for item in page["items"])
            batches += 1
            candidate_offset = page["next_candidate_offset"]
            if page["scan_complete"]:
                break
            self.assertLessEqual(page["scanned_children"], 250)
        self.assertEqual(batches, 4)
        self.assertEqual(len(collected), 1000)
        self.assertEqual(len(set(collected)), 1000)
        self.assertEqual(candidate_offset, 1000)


    def test_spatial_child_scan_uses_stable_covering_index(self):
        self.store.put_frame(self.world, "root", "universe", {"x": 0, "y": 0, "z": 0})
        with self.store._connect() as conn:
            plan = conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM spatial_reference_frames "
                "WHERE world_id=? AND parent_frame_id=? ORDER BY frame_id LIMIT ? OFFSET ?",
                (self.world, "root", 100, 0),
            ).fetchall()
        details = " ".join(row["detail"] for row in plan)
        self.assertIn("idx_spatial_frames_parent_frame", details)

if __name__ == "__main__":
    unittest.main()
