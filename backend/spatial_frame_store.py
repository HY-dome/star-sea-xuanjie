"""按世界隔离持久化的多尺度空间参考系目录。"""
from __future__ import annotations

import json
import sqlite3
from decimal import Decimal, InvalidOperation, ROUND_FLOOR, localcontext
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Any

from spatial_hierarchy import LEVELS, UNIT_TO_METERS, compose_hierarchical_position, relative_hierarchical_transform


class SpatialFrameError(ValueError):
    """参考系数据、父子关系或查询目标不合法。"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SpatialFrameStore:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS spatial_reference_frames (
                    world_id TEXT NOT NULL,
                    frame_id TEXT NOT NULL,
                    parent_frame_id TEXT,
                    level TEXT NOT NULL,
                    unit TEXT NOT NULL,
                    position_json TEXT NOT NULL,
                    orientation_json TEXT NOT NULL DEFAULT '{"x":0,"y":0,"z":0,"w":1}',
                    entity_id TEXT,
                    source_reference TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(world_id, frame_id),
                    FOREIGN KEY(world_id, parent_frame_id)
                        REFERENCES spatial_reference_frames(world_id, frame_id)
                        DEFERRABLE INITIALLY DEFERRED
                );
                CREATE INDEX IF NOT EXISTS idx_spatial_frames_parent
                    ON spatial_reference_frames(world_id, parent_frame_id);
                CREATE INDEX IF NOT EXISTS idx_spatial_frames_parent_frame
                    ON spatial_reference_frames(world_id, parent_frame_id, frame_id);
                CREATE INDEX IF NOT EXISTS idx_spatial_frames_entity
                    ON spatial_reference_frames(world_id, entity_id);
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS spatial_schema_migrations (
                    version INTEGER PRIMARY KEY,
                    migration_key TEXT NOT NULL,
                    checksum TEXT NOT NULL,
                    applied_at TEXT NOT NULL
                )
            """)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(spatial_reference_frames)")}
            conn.execute("BEGIN IMMEDIATE")
            try:
                if "orientation_json" not in columns:
                    conn.execute("""ALTER TABLE spatial_reference_frames ADD COLUMN orientation_json TEXT NOT NULL DEFAULT '{"x":0,"y":0,"z":0,"w":1}'""")
                    migration_key = "hierarchical-local-v2-add-orientation"
                    checksum = "sha256:7f8f792b7a225ba7b1b4e3541f6403c00cc372bbcb127ada40e3d50e785bbd53"
                else:
                    migration_key = "hierarchical-local-v2-baseline"
                    checksum = "sha256:7f8f792b7a225ba7b1b4e3541f6403c00cc372bbcb127ada40e3d50e785bbd53"
                conn.execute(
                    "INSERT OR IGNORE INTO spatial_schema_migrations(version,migration_key,checksum,applied_at) VALUES(2,?,?,?)",
                    (migration_key, checksum, _now()),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=10000")
        try:
            yield conn
        finally:
            conn.close()

    @staticmethod
    def _validate_identity(world_id: Any, frame_id: Any) -> tuple[str, str]:
        if not isinstance(world_id, str) or not world_id.strip() or len(world_id.strip()) > 128:
            raise SpatialFrameError("world_id不能为空且不能超过128个字符")
        if not isinstance(frame_id, str) or not frame_id.strip() or len(frame_id.strip()) > 128:
            raise SpatialFrameError("frame_id不能为空且不能超过128个字符")
        return world_id.strip(), frame_id.strip()

    def put_frame(self, world_id: str, frame_id: str, level: str,
                  position: dict, unit: str = "m", parent_frame_id: str | None = None,
                  entity_id: str | None = None, source_reference: str = "",
                  orientation: dict | None = None) -> dict:
        world_id, frame_id = self._validate_identity(world_id, frame_id)
        if level not in LEVELS:
            raise SpatialFrameError("空间层级标识无效")
        if not isinstance(unit, str) or unit not in UNIT_TO_METERS:
            raise SpatialFrameError("空间单位无效")
        if parent_frame_id is not None and (
            not isinstance(parent_frame_id, str) or not parent_frame_id.strip() or len(parent_frame_id.strip()) > 128
        ):
            raise SpatialFrameError("parent_frame_id必须为空或有效参考系ID")
        parent_frame_id = parent_frame_id.strip() if parent_frame_id else None
        if entity_id is not None and (not isinstance(entity_id, str) or not entity_id.strip() or len(entity_id.strip()) > 128):
            raise SpatialFrameError("entity_id必须为空或有效实体ID")
        if not isinstance(source_reference, str) or len(source_reference) > 2048:
            raise SpatialFrameError("source_reference不能超过2048个字符")
        try:
            compose_hierarchical_position([{
                "id": frame_id, "level": level, "parent_id": None,
                "unit": unit, "position": position, "orientation": orientation,
            }])
            position_json = json.dumps(position, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
            orientation_json = json.dumps(orientation or {"x": 0, "y": 0, "z": 0, "w": 1}, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except (ValueError, TypeError) as exc:
            raise SpatialFrameError(str(exc)) from exc
        now = _now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            parent = None
            if parent_frame_id:
                parent = conn.execute(
                    "SELECT level FROM spatial_reference_frames WHERE world_id=? AND frame_id=?",
                    (world_id, parent_frame_id),
                ).fetchone()
                if parent is None:
                    conn.rollback()
                    raise SpatialFrameError("父参考系不存在或不属于当前世界")
                if LEVELS.index(level) <= LEVELS.index(parent["level"]):
                    conn.rollback()
                    raise SpatialFrameError("子参考系层级必须小于父参考系")
                cursor = parent_frame_id
                visited = set()
                while cursor:
                    if cursor == frame_id:
                        conn.rollback()
                        raise SpatialFrameError("参考系父子关系不能形成循环")
                    if cursor in visited:
                        conn.rollback()
                        raise SpatialFrameError("已有参考系链存在循环，拒绝继续写入")
                    visited.add(cursor)
                    row = conn.execute(
                        "SELECT parent_frame_id FROM spatial_reference_frames WHERE world_id=? AND frame_id=?",
                        (world_id, cursor),
                    ).fetchone()
                    cursor = row["parent_frame_id"] if row else None
            # 修改节点层级/父节点前，先保证所有直接子节点仍严格处于更局部的层级。
            children = conn.execute(
                "SELECT frame_id, level FROM spatial_reference_frames WHERE world_id=? AND parent_frame_id=?",
                (world_id, frame_id),
            ).fetchall()
            for child in children:
                if LEVELS.index(child["level"]) <= LEVELS.index(level):
                    conn.rollback()
                    raise SpatialFrameError(
                        f"更新会破坏子参考系层级关系：{child['frame_id']}"
                    )
            existing = conn.execute(
                "SELECT created_at FROM spatial_reference_frames WHERE world_id=? AND frame_id=?",
                (world_id, frame_id),
            ).fetchone()
            created_at = existing["created_at"] if existing else now
            conn.execute("""
                INSERT INTO spatial_reference_frames
                (world_id,frame_id,parent_frame_id,level,unit,position_json,orientation_json,entity_id,source_reference,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(world_id,frame_id) DO UPDATE SET
                    parent_frame_id=excluded.parent_frame_id,level=excluded.level,unit=excluded.unit,
                    position_json=excluded.position_json,orientation_json=excluded.orientation_json,entity_id=excluded.entity_id,
                    source_reference=excluded.source_reference,updated_at=excluded.updated_at
            """, (world_id, frame_id, parent_frame_id, level, unit, position_json, orientation_json,
                  entity_id.strip() if entity_id else None, source_reference, created_at, now))
            conn.commit()
        return self.get_frame(world_id, frame_id)

    @staticmethod
    def _public(row: sqlite3.Row) -> dict:
        item = dict(row)
        item["position"] = json.loads(item.pop("position_json"))
        item["orientation"] = json.loads(item.pop("orientation_json", '{"x":0,"y":0,"z":0,"w":1}'))
        return item

    def get_frame(self, world_id: str, frame_id: str) -> dict | None:
        world_id, frame_id = self._validate_identity(world_id, frame_id)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM spatial_reference_frames WHERE world_id=? AND frame_id=?",
                (world_id, frame_id),
            ).fetchone()
            return self._public(row) if row else None

    def list_frames(self, world_id: str, parent_frame_id: str | None = None) -> list[dict]:
        if not isinstance(world_id, str) or not world_id.strip() or len(world_id.strip()) > 128:
            raise SpatialFrameError("world_id不能为空且不能超过128个字符")
        with self._connect() as conn:
            if parent_frame_id is None:
                rows = conn.execute(
                    "SELECT * FROM spatial_reference_frames WHERE world_id=? ORDER BY level,frame_id",
                    (world_id.strip(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM spatial_reference_frames WHERE world_id=? AND parent_frame_id=? ORDER BY level,frame_id",
                    (world_id.strip(), parent_frame_id),
                ).fetchall()
            return [self._public(row) for row in rows]

    def list_frames_page(self, world_id: str, parent_frame_id: str | None = None,
                         limit: int = 100, offset: int = 0) -> dict:
        """分页列出参考系，避免大型世界一次性读取全部目录。"""
        if not isinstance(world_id, str) or not world_id.strip() or len(world_id.strip()) > 128:
            raise SpatialFrameError("world_id不能为空且不能超过128个字符")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise SpatialFrameError("limit必须是1至500之间的整数")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise SpatialFrameError("offset必须是非负整数")
        if parent_frame_id is not None and (
            not isinstance(parent_frame_id, str) or not parent_frame_id.strip()
            or len(parent_frame_id.strip()) > 128
        ):
            raise SpatialFrameError("parent_frame_id必须为空或有效参考系ID")
        world_id = world_id.strip()
        with self._connect() as conn:
            if parent_frame_id is None:
                where, params = "world_id=?", [world_id]
            else:
                where, params = "world_id=? AND parent_frame_id=?", [world_id, parent_frame_id.strip()]
            total = conn.execute(
                f"SELECT COUNT(*) AS total FROM spatial_reference_frames WHERE {where}", params
            ).fetchone()["total"]
            rows = conn.execute(
                f"SELECT * FROM spatial_reference_frames WHERE {where} ORDER BY frame_id LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        items = [self._public(row) for row in rows]
        return {
            "items": items, "total": total, "limit": limit, "offset": offset,
            "has_more": offset + len(items) < total,
        }

    def list_subtree_page(self, world_id: str, frame_id: str, max_depth: int = 8,
                          limit: int = 100, offset: int = 0) -> dict:
        """按根参考系读取有界子树，供浏览器按空间区域分块加载。"""
        world_id, frame_id = self._validate_identity(world_id, frame_id)
        if isinstance(max_depth, bool) or not isinstance(max_depth, int) or not 0 <= max_depth <= 8:
            raise SpatialFrameError("max_depth必须是0至8之间的整数")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise SpatialFrameError("limit必须是1至500之间的整数")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise SpatialFrameError("offset必须是非负整数")
        cte = """
            WITH RECURSIVE subtree AS (
                SELECT world_id,frame_id,parent_frame_id,level,unit,position_json,
                       entity_id,source_reference,created_at,updated_at,0 AS depth
                FROM spatial_reference_frames
                WHERE world_id=? AND frame_id=?
                UNION ALL
                SELECT child.world_id,child.frame_id,child.parent_frame_id,child.level,
                       child.unit,child.position_json,child.entity_id,child.source_reference,
                       child.created_at,child.updated_at,parent.depth+1
                FROM spatial_reference_frames AS child
                JOIN subtree AS parent
                  ON child.world_id=parent.world_id
                 AND child.parent_frame_id=parent.frame_id
                WHERE parent.depth < ?
            )
        """
        with self._connect() as conn:
            total = conn.execute(
                cte + " SELECT COUNT(*) AS total FROM subtree",
                (world_id, frame_id, max_depth),
            ).fetchone()["total"]
            if total == 0:
                raise SpatialFrameError("子树根参考系不存在或不属于当前世界")
            rows = conn.execute(
                cte + " SELECT * FROM subtree ORDER BY depth,frame_id LIMIT ? OFFSET ?",
                (world_id, frame_id, max_depth, limit, offset),
            ).fetchall()
        items = []
        for row in rows:
            item = self._public(row)
            item["depth"] = item.pop("depth")
            items.append(item)
        return {
            "root_frame_id": frame_id, "max_depth": max_depth, "items": items,
            "total": total, "limit": limit, "offset": offset,
            "has_more": offset + len(items) < total,
        }

    def query_child_tiles(self, world_id: str, parent_frame_id: str,
                          bounds_m: dict, tile_size_m: str = "1000000",
                          limit: int = 100, offset: int = 0,
                          max_candidates: int = 10000,
                          candidate_offset: int = 0) -> dict:
        """在父参考系局部米制坐标中查询有界子节点，并计算确定性空间瓦片键。"""
        world_id, parent_frame_id = self._validate_identity(world_id, parent_frame_id)
        if not isinstance(bounds_m, dict):
            raise SpatialFrameError("bounds_m必须是包含六个边界值的对象")
        try:
            bounds = {}
            for axis in ("x", "y", "z"):
                low = Decimal(str(bounds_m.get("min_" + axis)))
                high = Decimal(str(bounds_m.get("max_" + axis)))
                if not low.is_finite() or not high.is_finite() or low > high:
                    raise SpatialFrameError("空间区域边界必须是有限十进制数且最小值不大于最大值")
                bounds[axis] = (low, high)
            tile_size = Decimal(str(tile_size_m))
            if not tile_size.is_finite() or tile_size <= 0:
                raise SpatialFrameError("tile_size_m必须是正的有限十进制数")
        except (InvalidOperation, TypeError, ValueError) as exc:
            if isinstance(exc, SpatialFrameError):
                raise
            raise SpatialFrameError("空间区域边界或瓦片尺寸不是有效十进制数") from exc
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise SpatialFrameError("limit必须是1至500之间的整数")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise SpatialFrameError("offset必须是非负整数")
        if isinstance(max_candidates, bool) or not isinstance(max_candidates, int) or not 1 <= max_candidates <= 10000:
            raise SpatialFrameError("max_candidates必须是1至10000之间的整数")

        if isinstance(candidate_offset, bool) or not isinstance(candidate_offset, int) or candidate_offset < 0:
            raise SpatialFrameError("candidate_offset必须是非负整数")

        with self._connect() as conn:
            parent = conn.execute(
                "SELECT frame_id FROM spatial_reference_frames WHERE world_id=? AND frame_id=?",
                (world_id, parent_frame_id),
            ).fetchone()
            if parent is None:
                raise SpatialFrameError("父参考系不存在或不属于当前世界")
            total_children = conn.execute(
                "SELECT COUNT(*) AS total FROM spatial_reference_frames WHERE world_id=? AND parent_frame_id=?",
                (world_id, parent_frame_id),
            ).fetchone()["total"]
            rows = conn.execute(
                "SELECT * FROM spatial_reference_frames WHERE world_id=? AND parent_frame_id=? "
                "ORDER BY frame_id LIMIT ? OFFSET ?",
                (world_id, parent_frame_id, max_candidates + 1, candidate_offset),
            ).fetchall()

        scan_complete = len(rows) <= max_candidates
        rows = rows[:max_candidates]
        matches = []
        for row in rows:
            item = self._public(row)
            unit_factor = UNIT_TO_METERS[item["unit"]]
            with localcontext() as context:
                context.prec = 100
                position_m = {
                    axis: Decimal(str(item["position"][axis])) * unit_factor
                    for axis in ("x", "y", "z")
                }
                if not all(
                    bounds[axis][0] <= position_m[axis] <= bounds[axis][1]
                    for axis in ("x", "y", "z")
                ):
                    continue
                tile_coords = {
                    axis: int((position_m[axis] / tile_size).to_integral_value(rounding=ROUND_FLOOR))
                    for axis in ("x", "y", "z")
                }
            item["position_m"] = {axis: format(position_m[axis], "f") for axis in ("x", "y", "z")}
            item["tile_key"] = parent_frame_id + "/" + "/".join(
                str(tile_coords[axis]) for axis in ("x", "y", "z")
            )
            item["tile_coordinates"] = tile_coords
            matches.append(item)
        matches.sort(key=lambda item: (item["tile_key"], item["frame_id"]))
        items = matches[offset:offset + limit]
        next_candidate_offset = candidate_offset + len(rows)
        return {
            "world_id": world_id, "parent_frame_id": parent_frame_id,
            "coordinate_space": "parent-local-meters",
            "tile_model": "decimal-grid-v1", "tile_size_m": format(tile_size, "f"),
            "bounds_m": {key: format(value, "f") for axis in ("x", "y", "z")
                         for key, value in (("min_" + axis, bounds[axis][0]), ("max_" + axis, bounds[axis][1]))},
            "items": items, "total_children": total_children,
            "scanned_children": len(rows), "matched_count": len(matches),
            "limit": limit, "offset": offset,
            "candidate_offset": candidate_offset,
            "next_candidate_offset": next_candidate_offset,
            "scan_complete": scan_complete,
            "has_more": offset + len(items) < len(matches) or not scan_complete,
        }

    def schema_status(self) -> dict:
        """返回空间目录数据库版本、迁移记录与SQLite完整性状态。"""
        with self._connect() as conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(spatial_reference_frames)")}
            migrations = conn.execute(
                "SELECT version,migration_key,checksum,applied_at FROM spatial_schema_migrations ORDER BY version"
            ).fetchall()
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            foreign_key_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        return {
            "schema_version": max((row["version"] for row in migrations), default=0),
            "coordinate_model": "hierarchical-local-v2",
            "orientation_column": "orientation_json" in columns,
            "migrations": [dict(row) for row in migrations],
            "integrity_check": integrity,
            "foreign_key_errors": len(foreign_key_errors),
            "rollback_compatibility": "仅增加可忽略的姿态列；回退旧版读取器无需删除数据列",
            "compatible": "orientation_json" in columns and integrity == "ok" and not foreign_key_errors,
        }

    def compose_relative_positions(
        self, world_id: str, frame_ids: list[str], origin_frame_id: str,
    ) -> dict:
        """一次读取多条参考系祖先链，批量计算相对于同一观察参考系的变换。"""
        world_id, origin_frame_id = self._validate_identity(world_id, origin_frame_id)
        if not isinstance(frame_ids, list) or not 1 <= len(frame_ids) <= 500:
            raise SpatialFrameError("frame_ids必须包含1至500个参考系ID")
        normalized_ids = []
        for frame_id in frame_ids:
            _, normalized = self._validate_identity(world_id, frame_id)
            if normalized in normalized_ids:
                raise SpatialFrameError("frame_ids不能包含重复ID")
            normalized_ids.append(normalized)
        requested_ids = list(dict.fromkeys([origin_frame_id, *normalized_ids]))
        placeholders = ",".join("?" for _ in requested_ids)
        cte = f"""
            WITH RECURSIVE chains(
                target_id,world_id,frame_id,parent_frame_id,level,unit,
                position_json,orientation_json,entity_id,source_reference,
                created_at,updated_at,depth
            ) AS (
                SELECT frame_id,world_id,frame_id,parent_frame_id,level,unit,
                       position_json,orientation_json,entity_id,source_reference,
                       created_at,updated_at,0
                FROM spatial_reference_frames
                WHERE world_id=? AND frame_id IN ({placeholders})
                UNION ALL
                SELECT chains.target_id,parent.world_id,parent.frame_id,parent.parent_frame_id,
                       parent.level,parent.unit,parent.position_json,parent.orientation_json,
                       parent.entity_id,parent.source_reference,parent.created_at,parent.updated_at,
                       chains.depth+1
                FROM spatial_reference_frames AS parent
                JOIN chains ON parent.world_id=chains.world_id
                            AND parent.frame_id=chains.parent_frame_id
                WHERE chains.depth < 9
            )
        """
        with self._connect() as conn:
            rows = conn.execute(
                cte + " SELECT * FROM chains ORDER BY target_id,depth DESC",
                (world_id, *requested_ids),
            ).fetchall()
        grouped: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            grouped.setdefault(row["target_id"], []).append(row)
        missing = [frame_id for frame_id in requested_ids if frame_id not in grouped]
        if missing:
            raise SpatialFrameError("参考系不存在或不属于当前世界：" + ",".join(missing[:5]))

        def compose_chain(target_id: str) -> dict:
            chain_rows = grouped[target_id]
            frame_ids_in_chain = [row["frame_id"] for row in chain_rows]
            if len(chain_rows) > len(LEVELS) or len(set(frame_ids_in_chain)) != len(frame_ids_in_chain):
                raise SpatialFrameError("参考系祖先链超过层级上限或存在循环")
            chain = []
            for row in chain_rows:
                item = self._public(row)
                chain.append({
                    "id": item["frame_id"], "level": item["level"],
                    "parent_id": item["parent_frame_id"], "unit": item["unit"],
                    "position": item["position"], "orientation": item["orientation"],
                })
            try:
                return compose_hierarchical_position(chain)
            except ValueError as exc:
                raise SpatialFrameError(str(exc)) from exc

        origin = compose_chain(origin_frame_id)
        items = []
        for target_id in normalized_ids:
            target = compose_chain(target_id)
            try:
                relative = relative_hierarchical_transform(target, origin)
            except ValueError as exc:
                raise SpatialFrameError(str(exc)) from exc
            items.append({"frame_id": target_id, **relative})
        return {
            "world_id": world_id, "origin_frame_id": origin_frame_id,
            "coordinate_model": "hierarchical-local-v2",
            "items": items, "count": len(items), "read_only": True,
        }

    def compose_position(self, world_id: str, frame_id: str) -> dict:
        world_id, frame_id = self._validate_identity(world_id, frame_id)
        chain = []
        with self._connect() as conn:
            cursor = frame_id
            visited = set()
            while cursor:
                if cursor in visited:
                    raise SpatialFrameError("参考系链存在循环")
                visited.add(cursor)
                row = conn.execute(
                    "SELECT * FROM spatial_reference_frames WHERE world_id=? AND frame_id=?",
                    (world_id, cursor),
                ).fetchone()
                if row is None:
                    raise SpatialFrameError("参考系不存在或父参考系链不完整")
                item = self._public(row)
                chain.append({
                    "id": item["frame_id"], "level": item["level"],
                    "parent_id": item["parent_frame_id"], "unit": item["unit"],
                    "position": item["position"], "orientation": item["orientation"],
                })
                cursor = item["parent_frame_id"]
        chain.reverse()
        try:
            result = compose_hierarchical_position(chain)
        except ValueError as exc:
            raise SpatialFrameError(str(exc)) from exc
        result["world_id"] = world_id
        return result

    def compose_relative_position(self, world_id: str, frame_id: str, origin_frame_id: str) -> dict:
        """返回目标参考系相对于指定观察参考系的局部位置与姿态。"""
        world_id, frame_id = self._validate_identity(world_id, frame_id)
        world_id, origin_frame_id = self._validate_identity(world_id, origin_frame_id)
        target = self.compose_position(world_id, frame_id)
        origin = self.compose_position(world_id, origin_frame_id)
        try:
            result = relative_hierarchical_transform(target, origin)
        except ValueError as exc:
            raise SpatialFrameError(str(exc)) from exc
        result["world_id"] = world_id
        return result
