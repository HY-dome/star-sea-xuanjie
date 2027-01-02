import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from spatial_frame_store import SpatialFrameStore


class SpatialResilienceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SpatialFrameStore(Path(self.temp.name) / "spatial-resilience.sqlite3")
        self.worlds = ("XH-TEST-SPATIAL-RESILIENCE-A", "XH-TEST-SPATIAL-RESILIENCE-B")
        for world_index, world_id in enumerate(self.worlds):
            self.store.put_frame(world_id, "root", "universe", {"x": world_index * 1000000, "y": 0, "z": 0})
            for index in range(80):
                self.store.put_frame(
                    world_id, f"child-{index:03d}", "galaxy",
                    {"x": str(index * 1000), "y": str(world_index * 100), "z": "0"},
                    "m", "root",
                )

    def tearDown(self):
        self.temp.cleanup()

    def test_concurrent_tile_reads_remain_world_isolated(self):
        def read_batch(index):
            world_id = self.worlds[index % 2]
            result = self.store.query_child_tiles(
                world_id, "root",
                {"min_x": "0", "max_x": "100000", "min_y": "-1", "max_y": "200",
                 "min_z": "-1", "max_z": "1"},
                tile_size_m="10000", limit=100,
            )
            return world_id, result["total_children"], result["matched_count"], {
                item["frame_id"] for item in result["items"]
            }

        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(read_batch, range(40)))
        for world_id, total, matched, ids in results:
            self.assertEqual(total, 80)
            self.assertEqual(matched, 80)
            self.assertEqual(len(ids), 80)
            self.assertTrue(all(frame_id.startswith("child-") for frame_id in ids))
        self.assertEqual(self.store.schema_status()["integrity_check"], "ok")

    def test_repeated_spatial_read_lifecycle_does_not_mutate_world_state(self):
        before = {
            world_id: self.store.list_frames_page(world_id, limit=100)["total"]
            for world_id in self.worlds
        }
        for index in range(60):
            world_id = self.worlds[index % 2]
            origin = self.store.compose_position(world_id, "root")
            batch = self.store.compose_relative_positions(
                world_id, ["child-000", "child-040", "child-079"], "root",
            )
            tiles = self.store.query_child_tiles(
                world_id, "root",
                {"min_x": "0", "max_x": "80000", "min_y": "-1", "max_y": "200",
                 "min_z": "-1", "max_z": "1"},
                tile_size_m="10000", limit=100,
            )
            self.assertEqual(origin["root_frame_id"], "root")
            self.assertEqual(batch["count"], 3)
            self.assertEqual(tiles["matched_count"], 80)
        after = {
            world_id: self.store.list_frames_page(world_id, limit=100)["total"]
            for world_id in self.worlds
        }
        self.assertEqual(before, after)
        self.assertTrue(self.store.schema_status()["compatible"])


if __name__ == "__main__":
    unittest.main()
