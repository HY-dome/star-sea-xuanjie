import os
import tempfile
import unittest
from pathlib import Path

try:
    from fastapi.testclient import TestClient
    from main import app
    from spatial_frame_store import SpatialFrameStore
    CLIENT_AVAILABLE = True
except Exception:
    CLIENT_AVAILABLE = False


@unittest.skipUnless(CLIENT_AVAILABLE, "FastAPI 测试依赖不可用")
class SpatialBatchApiTests(unittest.TestCase):
    def setUp(self):
        import main
        self.temp = tempfile.TemporaryDirectory()
        self.previous_store = main.spatial_frame_store
        self.previous_admin_token = os.environ.get("XUANJIE_ADMIN_TOKEN")
        self.admin_token = "spatial-api-admin-token-" + ("x" * 40)
        os.environ["XUANJIE_ADMIN_TOKEN"] = self.admin_token
        main.spatial_frame_store = SpatialFrameStore(Path(self.temp.name) / "spatial-api.sqlite3")
        self.store = main.spatial_frame_store
        self.world = "XH-TEST-SPATIAL-API-001"
        self.store.put_frame(self.world, "root", "universe", {"x": 0, "y": 0, "z": 0})
        self.store.put_frame(self.world, "galaxy", "galaxy", {"x": 10, "y": 0, "z": 0}, "km", "root")
        self.store.put_frame(self.world, "planet-a", "planetary_body", {"x": 1, "y": 0, "z": 0}, "km", "galaxy")
        self.store.put_frame(self.world, "planet-b", "planetary_body", {"x": 2, "y": 0, "z": 0}, "km", "galaxy")
        self.client = TestClient(app, headers={"Authorization": "Bearer " + self.admin_token})

    def tearDown(self):
        self.client.close()
        import main
        main.spatial_frame_store = self.previous_store
        if self.previous_admin_token is None:
            os.environ.pop("XUANJIE_ADMIN_TOKEN", None)
        else:
            os.environ["XUANJIE_ADMIN_TOKEN"] = self.previous_admin_token
        self.temp.cleanup()

    def test_batch_relative_transform_api_is_read_only_and_world_scoped(self):
        response = self.client.post(
            f"/api/v1/spatial/worlds/{self.world}/relative-positions",
            json={"origin_frame_id": "galaxy", "frame_ids": ["planet-a", "planet-b"]},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["count"], 2)
        self.assertTrue(data["read_only"])
        self.assertAlmostEqual(float(data["items"][0]["position_m"]["x"]), 1000.0, places=8)
        self.assertAlmostEqual(float(data["items"][1]["position_m"]["x"]), 2000.0, places=8)
        self.assertEqual(self.store.get_frame(self.world, "planet-a")["position"]["x"], 1)

    def test_batch_relative_transform_api_rejects_invalid_batches(self):
        duplicate = self.client.post(
            f"/api/v1/spatial/worlds/{self.world}/relative-positions",
            json={"origin_frame_id": "galaxy", "frame_ids": ["planet-a", "planet-a"]},
        )
        self.assertEqual(duplicate.status_code, 422)
        missing = self.client.post(
            f"/api/v1/spatial/worlds/{self.world}/relative-positions",
            json={"origin_frame_id": "galaxy", "frame_ids": ["missing"]},
        )
        self.assertEqual(missing.status_code, 404)

    def test_spatial_schema_status_api_reports_compatible_database(self):
        response = self.client.get("/api/v1/spatial/schema")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["compatible"])
        self.assertEqual(response.json()["schema_version"], 2)
