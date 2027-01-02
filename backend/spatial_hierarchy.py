"""多尺度分层空间参考系；使用十进制字符串避免大尺度坐标精度损失。"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, localcontext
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


def compose_hierarchical_position(frames: Any) -> dict[str, Any]:
    """按宇宙至局部的顺序合成位置；返回米制十进制字符串，不转换为浮点数。"""
    if not isinstance(frames, list) or not frames or len(frames) > len(LEVELS):
        raise SpatialHierarchyError("frames必须是1至9层的数组")
    total = {axis: Decimal("0") for axis in ("x", "y", "z")}
    previous_id = None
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
            for axis in ("x", "y", "z"):
                total[axis] += _decimal(position.get(axis), f"{frame_id}.{axis}") * UNIT_TO_METERS[unit]
            previous_id = frame_id
            previous_level_index = level_index
    return {
        "coordinate_model": "hierarchical-local-v1",
        "base_unit": "m",
        "precision": "decimal-string",
        "frame_count": len(frames),
        "leaf_frame_id": previous_id,
        "position_m": {axis: format(value, "f") for axis, value in total.items()},
        "scene_conversion": "请使用局部叶节点原点调用现有world-to-scene接口",
    }


def describe_spatial_hierarchy() -> dict[str, Any]:
    return {
        "model_version": "hierarchical-local-v1",
        "levels": list(LEVELS),
        "supported_units": list(UNIT_TO_METERS),
        "composition": "父参考系位置与子参考系局部位置逐层相加",
        "numeric_representation": "十进制字符串，避免大尺度坐标先转为二进制浮点数",
        "limitations": ["当前不支持参考系旋转与姿态矩阵", "不包含天体力学积分或相对论修正", "层级定义是坐标组织模型，不代表已校准真实天体目录"],
    }
