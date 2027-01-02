"""宇宙坐标与单位换算；使用米作为物理基准，渲染坐标采用局部原点。"""
from __future__ import annotations

import math
from typing import Any

UNIT_TO_METERS = {
    "m": 1.0,
    "km": 1_000.0,
    "AU": 149_597_870_700.0,
    "ly": 9_460_730_472_580_800.0,
    "pc": 30_856_775_814_913_672.0,
}


class CoordinateValidationError(ValueError):
    """坐标、单位或渲染比例不合法。"""


def _finite_number(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CoordinateValidationError(f"{field}必须是有限数值")
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError) as exc:
        raise CoordinateValidationError(f"{field}必须是有限数值") from exc
    if not math.isfinite(number):
        raise CoordinateValidationError(f"{field}必须是有限数值")
    return number


def convert_distance(value: Any, from_unit: str, to_unit: str) -> float:
    """在m、km、AU、ly、pc之间换算；不混用无量纲渲染单位。"""
    if not isinstance(from_unit, str) or not isinstance(to_unit, str) or from_unit not in UNIT_TO_METERS or to_unit not in UNIT_TO_METERS:
        raise CoordinateValidationError("距离单位仅支持m、km、AU、ly、pc")
    meters = _finite_number(value, "value") * UNIT_TO_METERS[from_unit]
    result = meters / UNIT_TO_METERS[to_unit]
    if not math.isfinite(result):
        raise CoordinateValidationError("单位换算结果超出数值范围")
    return result


def _coordinate_object(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise CoordinateValidationError(f"{field}必须是包含x、y、z的JSON对象")
    return value


def world_to_scene(
    position: dict[str, Any],
    origin: dict[str, Any],
    scene_units_per_meter: Any,
) -> dict[str, float]:
    """将物理坐标相对局部原点映射到Three.js场景单位。"""
    position = _coordinate_object(position, "position")
    origin = _coordinate_object(origin, "origin")
    scale = _finite_number(scene_units_per_meter, "scene_units_per_meter")
    if scale <= 0 or scale > 1e12:
        raise CoordinateValidationError("场景缩放比例必须大于0且不超过1e12")
    result: dict[str, float] = {}
    for axis in ("x", "y", "z"):
        delta = _finite_number(position.get(axis), f"position.{axis}") - _finite_number(
            origin.get(axis), f"origin.{axis}"
        )
        coordinate = delta * scale
        if not math.isfinite(coordinate):
            raise CoordinateValidationError("场景坐标超出数值范围")
        result[axis] = coordinate
    return result


def scene_to_world(
    position: dict[str, Any],
    origin: dict[str, Any],
    scene_units_per_meter: Any,
) -> dict[str, float]:
    """将局部场景坐标反算为物理坐标；不执行旋转或相对论修正。"""
    position = _coordinate_object(position, "position")
    origin = _coordinate_object(origin, "origin")
    scale = _finite_number(scene_units_per_meter, "scene_units_per_meter")
    if scale <= 0 or scale > 1e12:
        raise CoordinateValidationError("场景缩放比例必须大于0且不超过1e12")
    result: dict[str, float] = {}
    for axis in ("x", "y", "z"):
        local = _finite_number(position.get(axis), f"position.{axis}")
        base = _finite_number(origin.get(axis), f"origin.{axis}")
        coordinate = base + local / scale
        if not math.isfinite(coordinate):
            raise CoordinateValidationError("物理坐标超出数值范围")
        result[axis] = coordinate
    return result


def describe_coordinate_system() -> dict[str, Any]:
    return {
        "physical_base_unit": "m",
        "supported_units": list(UNIT_TO_METERS),
        "rendering": "origin-relative local coordinates",
        "axes": ["x", "y", "z"],
        "transform": "translation plus positive uniform scale",
        "rotation_supported": False,
        "relativistic_corrections": False,
        "note": "大尺度宇宙应采用分层局部参考系，避免直接用单一浮点坐标表示全宇宙。",
    }
