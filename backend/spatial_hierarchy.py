"""多尺度分层空间参考系；十进制位置与四元数姿态组合。"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, localcontext
from math import sqrt
from typing import Any

UNIT_TO_METERS = {
    "m": Decimal("1"),
    "km": Decimal("1000"),
    "AU": Decimal("149597870700"),
    "ly": Decimal("9460730472580800"),
    "pc": Decimal("30856775814913672"),
}
LEVELS = (
    "universe", "supercluster", "cluster", "group", "galaxy",
    "stellar_cluster", "star_system", "planetary_body", "city",
)
IDENTITY = (0.0, 0.0, 0.0, 1.0)


class SpatialHierarchyError(ValueError):
    """分层参考系数据不合法。"""


def _decimal(value: Any, field: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise SpatialHierarchyError(f"{field}必须是十进制数值")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise SpatialHierarchyError(f"{field}不是有效数值") from exc
    if not result.is_finite():
        raise SpatialHierarchyError(f"{field}必须是有限数值")
    return result


def _quaternion(value: Any, field: str) -> tuple[float, float, float, float]:
    if value is None:
        return IDENTITY
    if not isinstance(value, dict):
        raise SpatialHierarchyError(f"{field}必须是x、y、z、w四元数对象")
    components = []
    for axis in ("x", "y", "z", "w"):
        number = _decimal(value.get(axis), f"{field}.{axis}")
        components.append(float(number))
    norm = sqrt(sum(component * component for component in components))
    if not 0.999999 <= norm <= 1.000001:
        raise SpatialHierarchyError(f"{field}必须是已归一化四元数（模长接近1）")
    return tuple(component / norm for component in components)


def _multiply_quaternions(
    left: tuple[float, float, float, float],
    right: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    ax, ay, az, aw = left
    bx, by, bz, bw = right
    result = (
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    )
    norm = sqrt(sum(value * value for value in result))
    return tuple(value / norm for value in result)


def _rotate_decimal_vector(
    vector: dict[str, Decimal],
    quaternion: tuple[float, float, float, float],
) -> dict[str, Decimal]:
    x, y, z, w = (Decimal(str(value)) for value in quaternion)
    two = Decimal("2")
    matrix = (
        (1 - two * (y*y + z*z), two * (x*y - z*w), two * (x*z + y*w)),
        (two * (x*y + z*w), 1 - two * (x*x + z*z), two * (y*z - x*w)),
        (two * (x*z - y*w), two * (y*z + x*w), 1 - two * (x*x + y*y)),
    )
    axes = ("x", "y", "z")
    return {
        axis: sum((matrix[row][column] * vector[axes[column]] for column in range(3)), Decimal("0"))
        for row, axis in enumerate(axes)
    }


def compose_hierarchical_position(frames: Any) -> dict[str, Any]:
    """从父至子合成位置和姿态；位置保持米制十进制字符串。"""
    if not isinstance(frames, list) or not frames or len(frames) > len(LEVELS):
        raise SpatialHierarchyError("frames必须是1至9层的数组")
    total = {axis: Decimal("0") for axis in ("x", "y", "z")}
    world_orientation = IDENTITY
    previous_id = None
    root_frame_id = None
    previous_level_index = -1
    seen_ids = set()
    with localcontext() as context:
        context.prec = 80
        for index, frame in enumerate(frames):
            if not isinstance(frame, dict):
                raise SpatialHierarchyError(f"frames[{index}]必须是对象")
            frame_id = frame.get("id")
            if not isinstance(frame_id, str) or not frame_id or len(frame_id) > 128 or frame_id in seen_ids:
                raise SpatialHierarchyError("参考系id必须唯一且为非空字符串")
            seen_ids.add(frame_id)
            level = frame.get("level")
            if level not in LEVELS:
                raise SpatialHierarchyError(f"不支持的空间层级：{level}")
            level_index = LEVELS.index(level)
            if level_index <= previous_level_index:
                raise SpatialHierarchyError("空间层级必须从大尺度到小尺度严格递进")
            if index == 0:
                root_frame_id = frame_id
                if frame.get("parent_id") is not None:
                    raise SpatialHierarchyError("最外层参考系的parent_id必须为空")
            elif frame.get("parent_id") != previous_id:
                raise SpatialHierarchyError("每一层必须直接引用上一层参考系")
            unit = frame.get("unit", "m")
            if unit not in UNIT_TO_METERS:
                raise SpatialHierarchyError(f"不支持的空间单位：{unit}")
            position = frame.get("position")
            if not isinstance(position, dict):
                raise SpatialHierarchyError("position必须包含x、y、z")
            local_position = {
                axis: _decimal(position.get(axis), f"{frame_id}.{axis}") * UNIT_TO_METERS[unit]
                for axis in ("x", "y", "z")
            }
            rotated = _rotate_decimal_vector(local_position, world_orientation)
            for axis in ("x", "y", "z"):
                total[axis] += rotated[axis]
            local_orientation = _quaternion(frame.get("orientation"), f"{frame_id}.orientation")
            world_orientation = _multiply_quaternions(world_orientation, local_orientation)
            previous_id = frame_id
            previous_level_index = level_index
    return {
        "coordinate_model": "hierarchical-local-v2",
        "base_unit": "m",
        "precision": "decimal-string",
        "frame_count": len(frames),
        "root_frame_id": root_frame_id,
        "leaf_frame_id": previous_id,
        "position_m": {axis: format(value, "f") for axis, value in total.items()},
        "orientation": {axis: format(Decimal(str(value)), ".15g") for axis, value in zip(("x", "y", "z", "w"), world_orientation)},
        "scene_conversion": "请相对于当前观察参考系原点转换为局部场景坐标",
    }


def relative_hierarchical_transform(target: dict, origin: dict) -> dict[str, Any]:
    """将目标参考系变换到观察参考系的局部坐标系中。"""
    if not isinstance(target, dict) or not isinstance(origin, dict):
        raise SpatialHierarchyError("target和origin必须是已合成的参考系坐标对象")
    if target.get("root_frame_id") != origin.get("root_frame_id"):
        raise SpatialHierarchyError("目标与观察参考系必须属于同一根参考系坐标树")
    target_position = target.get("position_m")
    origin_position = origin.get("position_m")
    if not isinstance(target_position, dict) or not isinstance(origin_position, dict):
        raise SpatialHierarchyError("目标与原点必须包含position_m")
    delta = {
        axis: _decimal(target_position.get(axis), f"target.position_m.{axis}")
        - _decimal(origin_position.get(axis), f"origin.position_m.{axis}")
        for axis in ("x", "y", "z")
    }
    origin_orientation = _quaternion(origin.get("orientation"), "origin.orientation")
    target_orientation = _quaternion(target.get("orientation"), "target.orientation")
    inverse_origin = (-origin_orientation[0], -origin_orientation[1], -origin_orientation[2], origin_orientation[3])
    with localcontext() as context:
        context.prec = 80
        relative_position = _rotate_decimal_vector(delta, inverse_origin)
        relative_orientation = _multiply_quaternions(inverse_origin, target_orientation)
        return {
            "coordinate_model": "hierarchical-local-v2",
            "origin_frame_id": origin.get("leaf_frame_id"),
            "target_frame_id": target.get("leaf_frame_id"),
            "base_unit": "m",
            "precision": "decimal-string",
            "position_m": {axis: format(value, "f") for axis, value in relative_position.items()},
            "orientation": {axis: format(Decimal(str(value)), ".15g") for axis, value in zip(("x", "y", "z", "w"), relative_orientation)},
        }


def describe_spatial_hierarchy() -> dict[str, Any]:
    return {
        "model_version": "hierarchical-local-v2",
        "levels": list(LEVELS),
        "supported_units": list(UNIT_TO_METERS),
        "composition": "四元数姿态：父位置加父姿态旋转后的子局部位置；姿态使用四元数相乘；支持任意已连接参考系之间的相对变换",
        "numeric_representation": "位置使用十进制字符串，姿态使用归一化四元数",
        "limitations": [
            "当前不包含天体力学积分或相对论修正",
            "层级定义是坐标组织模型，不代表已校准真实天体目录",
            "四元数姿态为经典欧氏空间刚体变换，不含尺度变化和非惯性参考系效应",
        ],
    }
