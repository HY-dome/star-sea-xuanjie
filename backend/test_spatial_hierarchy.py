import unittest
from spatial_hierarchy import (
    SpatialHierarchyError, compose_hierarchical_position, describe_spatial_hierarchy,
    relative_hierarchical_transform,
)


class SpatialHierarchyTests(unittest.TestCase):
    def test_composes_nested_scales_without_float_rounding(self):
        result = compose_hierarchical_position([
            {"id": "universe", "level": "universe", "parent_id": None, "unit": "pc",
             "position": {"x": "100000000000000000000.125", "y": "0", "z": "0"}},
            {"id": "galaxy", "level": "galaxy", "parent_id": "universe", "unit": "ly",
             "position": {"x": "3.5", "y": "2", "z": "-1"}},
            {"id": "planet", "level": "planetary_body", "parent_id": "galaxy", "unit": "km",
             "position": {"x": "12.25", "y": "0", "z": "0"}},
        ])
        self.assertEqual(result["coordinate_model"], "hierarchical-local-v2")
        self.assertEqual(result["precision"], "decimal-string")
        self.assertTrue(result["position_m"]["x"].startswith("30856775814913672"))

    def test_rejects_broken_parent_chain(self):
        with self.assertRaises(SpatialHierarchyError):
            compose_hierarchical_position([
                {"id": "root", "level": "universe", "parent_id": None, "position": {"x": 0, "y": 0, "z": 0}},
                {"id": "child", "level": "galaxy", "parent_id": "wrong", "position": {"x": 0, "y": 0, "z": 0}},
            ])

    def test_rejects_duplicate_ids_and_invalid_numbers(self):
        base = {"id": "same", "level": "universe", "parent_id": None, "position": {"x": 0, "y": 0, "z": 0}}
        with self.assertRaises(SpatialHierarchyError):
            compose_hierarchical_position([base, {**base, "level": "galaxy"}])
        with self.assertRaises(SpatialHierarchyError):
            compose_hierarchical_position([{**base, "position": {"x": "NaN", "y": 0, "z": 0}}])

    def test_rotates_child_translation_by_parent_quaternion(self):
        half = 0.7071067811865476
        result = compose_hierarchical_position([
            {"id": "root", "level": "universe", "parent_id": None, "unit": "m",
             "position": {"x": "1000", "y": "0", "z": "0"},
             "orientation": {"x": 0, "y": 0, "z": half, "w": half}},
            {"id": "galaxy", "level": "galaxy", "parent_id": "root", "unit": "km",
             "position": {"x": "2", "y": "0", "z": "0"}},
        ])
        self.assertAlmostEqual(float(result["position_m"]["x"]), 1000.0, places=8)
        self.assertAlmostEqual(float(result["position_m"]["y"]), 2000.0, places=8)
        self.assertAlmostEqual(float(result["orientation"]["z"]), half, places=12)
        self.assertEqual(result["coordinate_model"], "hierarchical-local-v2")

    def test_relative_transform_uses_origin_inverse_orientation(self):
        half = 0.7071067811865476
        origin = compose_hierarchical_position([
            {"id": "root", "level": "universe", "parent_id": None,
             "position": {"x": "100", "y": "0", "z": "0"},
             "orientation": {"x": 0, "y": 0, "z": half, "w": half}},
        ])
        target = compose_hierarchical_position([
            {"id": "root", "level": "universe", "parent_id": None,
             "position": {"x": "100", "y": "0", "z": "0"},
             "orientation": {"x": 0, "y": 0, "z": half, "w": half}},
            {"id": "galaxy", "level": "galaxy", "parent_id": "root", "unit": "m",
             "position": {"x": "200", "y": "0", "z": "0"}},
        ])
        relative = relative_hierarchical_transform(target, origin)
        self.assertAlmostEqual(float(relative["position_m"]["x"]), 200.0, places=8)
        self.assertAlmostEqual(float(relative["position_m"]["y"]), 0.0, places=8)
        self.assertAlmostEqual(float(relative["orientation"]["w"]), 1.0, places=12)

    def test_rejects_relative_transform_between_unrelated_root_frames(self):
        origin = compose_hierarchical_position([
            {"id": "universe-a", "level": "universe", "parent_id": None,
             "position": {"x": 0, "y": 0, "z": 0}},
        ])
        target = compose_hierarchical_position([
            {"id": "universe-b", "level": "universe", "parent_id": None,
             "position": {"x": 100, "y": 0, "z": 0}},
        ])
        with self.assertRaises(SpatialHierarchyError):
            relative_hierarchical_transform(target, origin)

    def test_rejects_non_unit_quaternion(self):
        base = {"id": "root", "level": "universe", "parent_id": None,
                "position": {"x": 0, "y": 0, "z": 0}, "orientation": {"x": 0, "y": 0, "z": 0, "w": 2}}
        with self.assertRaises(SpatialHierarchyError):
            compose_hierarchical_position([base])

    def test_contract_discloses_scope(self):
        contract = describe_spatial_hierarchy()
        self.assertEqual(contract["model_version"], "hierarchical-local-v2")
        self.assertIn("city", contract["levels"])
        self.assertIn("四元数姿态", contract["composition"])

if __name__ == "__main__":
    unittest.main()
