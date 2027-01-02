import unittest

from spatial_coordinates import (
    CoordinateValidationError,
    convert_distance,
    describe_coordinate_system,
    scene_to_world,
    world_to_scene,
)


class SpatialCoordinateTests(unittest.TestCase):
    def test_astronomical_unit_conversion(self):
        self.assertAlmostEqual(convert_distance(1, "AU", "km"), 149_597_870.7, places=4)
        self.assertAlmostEqual(convert_distance(1, "pc", "ly"), 3.26156, places=4)

    def test_local_scene_round_trip(self):
        origin = {"x": 1.0e12, "y": -2.0e12, "z": 3.0e12}
        position = {"x": 1.0e12 + 125.0, "y": -2.0e12 + 50.0, "z": 3.0e12 - 25.0}
        scene = world_to_scene(position, origin, 0.01)
        self.assertEqual(scene, {"x": 1.25, "y": 0.5, "z": -0.25})
        restored = scene_to_world(scene, origin, 0.01)
        self.assertEqual(restored, position)

    def test_rejects_invalid_units_and_non_finite_values(self):
        with self.assertRaises(CoordinateValidationError):
            convert_distance(1, "sim", "km")
        with self.assertRaises(CoordinateValidationError):
            world_to_scene({"x": float("nan"), "y": 0, "z": 0}, {"x": 0, "y": 0, "z": 0}, 1)
        with self.assertRaises(CoordinateValidationError):
            scene_to_world({"x": 1, "y": 2, "z": 3}, {"x": 0, "y": 0, "z": 0}, 0)
        with self.assertRaises(CoordinateValidationError):
            world_to_scene(None, {"x": 0, "y": 0, "z": 0}, 1)
        with self.assertRaises(CoordinateValidationError):
            convert_distance(1, [], "km")

    def test_coordinate_contract_discloses_current_transform_limits(self):
        contract = describe_coordinate_system()
        self.assertEqual(contract["physical_base_unit"], "m")
        self.assertFalse(contract["rotation_supported"])
        self.assertFalse(contract["relativistic_corrections"])


if __name__ == "__main__":
    unittest.main()
