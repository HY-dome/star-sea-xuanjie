import unittest
from spatial_hierarchy import (
    SpatialHierarchyError, compose_hierarchical_position, describe_spatial_hierarchy,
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
        self.assertEqual(result["coordinate_model"], "hierarchical-local-v1")
        self.assertEqual(result["precision"], "decimal-string")
        self.assertTrue(result["position_m"]["x"].startswith("3085677581491367200000000000000000000"))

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

    def test_contract_discloses_scope(self):
        contract = describe_spatial_hierarchy()
        self.assertEqual(contract["model_version"], "hierarchical-local-v1")
        self.assertIn("city", contract["levels"])


if __name__ == "__main__":
    unittest.main()
