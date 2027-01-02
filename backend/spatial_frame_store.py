"""按世界隔离持久化的多尺度空间参考系目录。"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Any

from spatial_hierarchy import LEVELS, UNIT_TO_METERS, compose_hierarchical_position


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
                CREATE INDEX IF NOT EXISTS idx_spatial_frames_entity
                    ON spatial_reference_frames(world_id, entity_id);
            """)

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
                  entity_id: str | None = None, source_reference: str = "") -> dict:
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
                "unit": unit, "position": position,
            }])
            position_json = json.dumps(position, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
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
                (world_id,frame_id,parent_frame_id,level,unit,position_json,entity_id,source_reference,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(world_id,frame_id) DO UPDATE SET
                    parent_frame_id=excluded.parent_frame_id,level=excluded.level,unit=excluded.unit,
                    position_json=excluded.position_json,entity_id=excluded.entity_id,
                    source_reference=excluded.source_reference,updated_at=excluded.updated_at
            """, (world_id, frame_id, parent_frame_id, level, unit, position_json,
                  entity_id.strip() if entity_id else None, source_reference, created_at, now))
            conn.commit()
        return self.get_frame(world_id, frame_id)

    @staticmethod
    def _public(row: sqlite3.Row) -> dict:
        item = dict(row)
        item["position"] = json.loads(item.pop("position_json"))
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
                    "position": item["position"],
                })
                cursor = item["parent_frame_id"]
        chain.reverse()
        try:
            result = compose_hierarchical_position(chain)
        except ValueError as exc:
            raise SpatialFrameError(str(exc)) from exc
        result["world_id"] = world_id
        return result
