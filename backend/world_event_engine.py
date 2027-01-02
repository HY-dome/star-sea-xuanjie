"""事务化世界事件执行器（状态补丁与资源增减事件）。"""
from __future__ import annotations

import json
import math
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


class EventValidationError(ValueError):
    """事件输入不符合当前版本契约。"""


class EventConflictError(RuntimeError):
    """事件幂等键或状态版本发生冲突。"""


class EventNotFoundError(LookupError):
    """事件不存在。"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_object(value: Any, field: str) -> str:
    if not isinstance(value, dict):
        raise EventValidationError(f"{field}必须是JSON对象")
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise EventValidationError(f"{field}包含不可序列化的值") from exc


class WorldEventStore:
    """将事件状态、实体状态和状态版本写入同一SQLite事务。"""

    ALLOWED_EVENT_TYPES = {"STATE_PATCH", "RESOURCE_DELTA"}
    PROTECTED_STATE_KEYS = {"id", "world_id", "entity_id", "version", "state_version"}

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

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

    def _initialize(self) -> None:
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS world_event_queue (
                    event_id TEXT PRIMARY KEY,
                    world_id TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN
                        ('READY','PROCESSING','SUCCEEDED','FAILED','REJECTED','CANCELLED')),
                    payload_json TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    expected_state_version INTEGER,
                    resulting_state_version INTEGER,
                    error_message TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(world_id, idempotency_key)
                );
                CREATE INDEX IF NOT EXISTS idx_world_event_status
                    ON world_event_queue(world_id, status, created_at);
                CREATE TABLE IF NOT EXISTS world_entity_states (
                    world_id TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    state_version INTEGER NOT NULL CHECK(state_version >= 1),
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(world_id, entity_id)
                );
                CREATE TABLE IF NOT EXISTS world_entity_state_versions (
                    world_id TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    state_version INTEGER NOT NULL,
                    state_json TEXT NOT NULL,
                    event_id TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(world_id, entity_id, state_version),
                    FOREIGN KEY(event_id) REFERENCES world_event_queue(event_id)
                );
            """)
            event_columns = {row["name"] for row in conn.execute("PRAGMA table_info(world_event_queue)")}
            if "scheduled_tick" not in event_columns:
                conn.execute("ALTER TABLE world_event_queue ADD COLUMN scheduled_tick INTEGER NOT NULL DEFAULT 0")
            if "priority" not in event_columns:
                conn.execute("ALTER TABLE world_event_queue ADD COLUMN priority INTEGER NOT NULL DEFAULT 100")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS world_simulation_ticks (
                    world_id TEXT NOT NULL,
                    tick INTEGER NOT NULL CHECK(tick >= 0),
                    status TEXT NOT NULL CHECK(status IN ('RUNNING','COMPLETED')),
                    event_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    PRIMARY KEY(world_id, tick)
                );
                CREATE TABLE IF NOT EXISTS world_simulation_tick_events (
                    world_id TEXT NOT NULL,
                    tick INTEGER NOT NULL,
                    event_id TEXT NOT NULL,
                    sequence_no INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    result_json TEXT,
                    PRIMARY KEY(world_id, tick, event_id),
                    UNIQUE(world_id, tick, sequence_no),
                    FOREIGN KEY(world_id, tick) REFERENCES world_simulation_ticks(world_id, tick),
                    FOREIGN KEY(event_id) REFERENCES world_event_queue(event_id)
                );
                CREATE TABLE IF NOT EXISTS world_simulation_snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    world_id TEXT NOT NULL,
                    tick INTEGER NOT NULL,
                    snapshot_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(world_id, tick),
                    FOREIGN KEY(world_id, tick) REFERENCES world_simulation_ticks(world_id, tick)
                );
                CREATE TABLE IF NOT EXISTS world_snapshot_restores (
                    restore_id TEXT PRIMARY KEY,
                    snapshot_id TEXT NOT NULL,
                    world_id TEXT NOT NULL,
                    restore_key TEXT NOT NULL,
                    entity_count INTEGER NOT NULL,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(world_id, restore_key),
                    FOREIGN KEY(snapshot_id) REFERENCES world_simulation_snapshots(snapshot_id)
                );
            """)

    @staticmethod
    def _public(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["payload"] = json.loads(item.pop("payload_json"))
        return item

    def submit_event(
        self,
        world_id: str,
        entity_id: str,
        event_type: str,
        payload: dict[str, Any],
        idempotency_key: str,
        expected_state_version: int | None = None,
        scheduled_tick: int = 0,
        priority: int = 100,
    ) -> dict[str, Any]:
        world_id = world_id.strip()
        entity_id = entity_id.strip()
        idempotency_key = idempotency_key.strip()
        if not world_id or len(world_id) > 128:
            raise EventValidationError("world_id不能为空且不能超过128个字符")
        if not entity_id or len(entity_id) > 128:
            raise EventValidationError("entity_id不能为空且不能超过128个字符")
        if not idempotency_key or len(idempotency_key) > 200:
            raise EventValidationError("idempotency_key不能为空且不能超过200个字符")
        if event_type not in self.ALLOWED_EVENT_TYPES:
            raise EventValidationError("不支持的事件类型")
        if expected_state_version is not None and expected_state_version < 0:
            raise EventValidationError("expected_state_version不能小于0")
        if scheduled_tick < 0:
            raise EventValidationError("scheduled_tick不能小于0")
        if priority < 0 or priority > 1000:
            raise EventValidationError("priority必须在0至1000之间")
        if not isinstance(payload, dict):
            raise EventValidationError("payload必须是JSON对象")
        if event_type == "STATE_PATCH":
            if not isinstance(payload.get("patch"), dict):
                raise EventValidationError("STATE_PATCH事件必须提供patch对象")
            forbidden = self.PROTECTED_STATE_KEYS.intersection(payload["patch"])
            if forbidden:
                raise EventValidationError("状态补丁不能修改身份或版本字段：" + ",".join(sorted(forbidden)))
        elif event_type == "RESOURCE_DELTA":
            resource_key = payload.get("resource_key")
            delta = payload.get("delta")
            if not isinstance(resource_key, str) or not resource_key.strip() or len(resource_key) > 128:
                raise EventValidationError("RESOURCE_DELTA必须提供有效resource_key")
            if isinstance(delta, bool) or not isinstance(delta, (int, float)) or not math.isfinite(delta) or delta == 0:
                raise EventValidationError("RESOURCE_DELTA的delta必须是有限且非零的数值")
        payload_json = _json_object(payload, "payload")
        now = _now()
        event_id = str(uuid.uuid4())
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM world_event_queue WHERE world_id=? AND idempotency_key=?",
                (world_id, idempotency_key),
            ).fetchone()
            if existing:
                same = (
                    existing["entity_id"] == entity_id
                    and existing["event_type"] == event_type
                    and existing["payload_json"] == payload_json
                    and existing["expected_state_version"] == expected_state_version
                )
                if not same:
                    conn.rollback()
                    raise EventConflictError("相同幂等键对应了不同事件内容")
                conn.commit()
                return {**self._public(existing), "duplicate_submission": True}
            conn.execute(
                """INSERT INTO world_event_queue
                (event_id,world_id,entity_id,event_type,status,payload_json,idempotency_key,
                 expected_state_version,scheduled_tick,priority,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (event_id, world_id, entity_id, event_type, "READY", payload_json,
                 idempotency_key, expected_state_version, scheduled_tick, priority, now, now),
            )
            row = conn.execute("SELECT * FROM world_event_queue WHERE event_id=?", (event_id,)).fetchone()
            conn.commit()
            return {**self._public(row), "duplicate_submission": False}

    def execute_event(self, event_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            event = conn.execute(
                "SELECT * FROM world_event_queue WHERE event_id=?", (event_id,)
            ).fetchone()
            if event is None:
                conn.rollback()
                raise EventNotFoundError("事件不存在")
            if event["status"] == "SUCCEEDED":
                conn.commit()
                return {**self._public(event), "already_executed": True}
            if event["status"] != "READY":
                conn.rollback()
                raise EventConflictError("只有READY状态的事件可以执行")

            now = _now()
            conn.execute(
                "UPDATE world_event_queue SET status='PROCESSING',updated_at=? WHERE event_id=?",
                (now, event_id),
            )
            state_row = conn.execute(
                "SELECT state_json,state_version FROM world_entity_states WHERE world_id=? AND entity_id=?",
                (event["world_id"], event["entity_id"]),
            ).fetchone()
            old_state = json.loads(state_row["state_json"]) if state_row else {}
            old_version = int(state_row["state_version"]) if state_row else 0
            expected = event["expected_state_version"]
            if expected is not None and expected != old_version:
                message = f"状态版本冲突：期望{expected}，当前{old_version}"
                conn.execute(
                    "UPDATE world_event_queue SET status='REJECTED',error_message=?,updated_at=? WHERE event_id=?",
                    (message, now, event_id),
                )
                conn.commit()
                rejected = conn.execute(
                    "SELECT * FROM world_event_queue WHERE event_id=?", (event_id,)
                ).fetchone()
                return {**self._public(rejected), "already_executed": False}

            payload = json.loads(event["payload_json"])
            new_state = dict(old_state)
            if event["event_type"] == "STATE_PATCH":
                new_state.update(payload["patch"])
            elif event["event_type"] == "RESOURCE_DELTA":
                resource_key = payload["resource_key"]
                existing_resources = new_state.get("resources", {})
                current = existing_resources.get(resource_key, 0) if isinstance(existing_resources, dict) else None
                if (
                    isinstance(current, bool)
                    or not isinstance(current, (int, float))
                    or not math.isfinite(current)
                    or current < 0
                ):
                    message = "实体现有资源余额表或余额无效"
                    conn.execute(
                        "UPDATE world_event_queue SET status='REJECTED',error_message=?,updated_at=? WHERE event_id=?",
                        (message, now, event_id),
                    )
                    conn.commit()
                    rejected = conn.execute(
                        "SELECT * FROM world_event_queue WHERE event_id=?", (event_id,)
                    ).fetchone()
                    return {**self._public(rejected), "already_executed": False}
                updated_balance = current + payload["delta"]
                if not math.isfinite(updated_balance) or updated_balance < 0:
                    message = f"资源余额不足或超出数值范围：{resource_key}"
                    conn.execute(
                        "UPDATE world_event_queue SET status='REJECTED',error_message=?,updated_at=? WHERE event_id=?",
                        (message, now, event_id),
                    )
                    conn.commit()
                    rejected = conn.execute(
                        "SELECT * FROM world_event_queue WHERE event_id=?", (event_id,)
                    ).fetchone()
                    return {**self._public(rejected), "already_executed": False}
                resources = dict(existing_resources)
                resources[resource_key] = updated_balance
                new_state["resources"] = resources
            new_version = old_version + 1
            state_json = _json_object(new_state, "resulting_state")
            conn.execute(
                """INSERT INTO world_entity_states(world_id,entity_id,state_json,state_version,updated_at)
                VALUES(?,?,?,?,?)
                ON CONFLICT(world_id,entity_id) DO UPDATE SET
                    state_json=excluded.state_json,
                    state_version=excluded.state_version,
                    updated_at=excluded.updated_at""",
                (event["world_id"], event["entity_id"], state_json, new_version, now),
            )
            conn.execute(
                """INSERT INTO world_entity_state_versions
                (world_id,entity_id,state_version,state_json,event_id,created_at)
                VALUES(?,?,?,?,?,?)""",
                (event["world_id"], event["entity_id"], new_version, state_json, event_id, now),
            )
            conn.execute(
                """UPDATE world_event_queue
                SET status='SUCCEEDED',resulting_state_version=?,error_message='',updated_at=?
                WHERE event_id=?""",
                (new_version, now, event_id),
            )
            conn.commit()
            completed = conn.execute(
                "SELECT * FROM world_event_queue WHERE event_id=?", (event_id,)
            ).fetchone()
            return {**self._public(completed), "already_executed": False}

    def run_tick(self, world_id: str, tick: int) -> dict[str, Any]:
        """按确定性顺序执行一个模拟周期；中断后可重入恢复。"""
        world_id = world_id.strip()
        if not world_id or len(world_id) > 128:
            raise EventValidationError("world_id不能为空且不能超过128个字符")
        if isinstance(tick, bool) or not isinstance(tick, int) or tick < 0:
            raise EventValidationError("tick必须是非负整数")
        now = _now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            tick_row = conn.execute(
                "SELECT * FROM world_simulation_ticks WHERE world_id=? AND tick=?",
                (world_id, tick),
            ).fetchone()
            if tick_row and tick_row["status"] == "COMPLETED":
                rows = conn.execute(
                    """SELECT e.*,te.sequence_no,te.status AS tick_event_status
                    FROM world_simulation_tick_events te
                    JOIN world_event_queue e ON e.event_id=te.event_id
                    WHERE te.world_id=? AND te.tick=? ORDER BY te.sequence_no""",
                    (world_id, tick),
                ).fetchall()
                conn.commit()
                return {"world_id": world_id, "tick": tick, "status": "COMPLETED",
                        "event_count": len(rows), "events": [self._public(row) for row in rows],
                        "replayed": True}
            if not tick_row:
                latest = conn.execute(
                    "SELECT tick,status FROM world_simulation_ticks WHERE world_id=? ORDER BY tick DESC LIMIT 1",
                    (world_id,),
                ).fetchone()
                if latest and latest["status"] != "COMPLETED":
                    conn.rollback()
                    raise EventConflictError("上一模拟周期尚未完成，必须先恢复该周期")
                if latest and tick <= latest["tick"]:
                    conn.rollback()
                    raise EventConflictError("新的模拟周期必须大于上一个已完成周期")
                conn.execute(
                    "INSERT INTO world_simulation_ticks(world_id,tick,status,created_at) VALUES(?,?,?,?)",
                    (world_id, tick, "RUNNING", now),
                )
                due = conn.execute(
                    """SELECT event_id FROM world_event_queue
                    WHERE world_id=? AND status='READY' AND scheduled_tick<=?
                    ORDER BY scheduled_tick ASC,priority ASC,created_at ASC,event_id ASC""",
                    (world_id, tick),
                ).fetchall()
                for sequence_no, row in enumerate(due, start=1):
                    conn.execute(
                        """INSERT INTO world_simulation_tick_events
                        (world_id,tick,event_id,sequence_no,status)
                        VALUES(?,?,?,?, 'PENDING')""",
                        (world_id, tick, row["event_id"], sequence_no),
                    )
                conn.execute(
                    "UPDATE world_simulation_ticks SET event_count=? WHERE world_id=? AND tick=?",
                    (len(due), world_id, tick),
                )
            pending = conn.execute(
                """SELECT event_id,sequence_no FROM world_simulation_tick_events
                WHERE world_id=? AND tick=? AND status='PENDING' ORDER BY sequence_no""",
                (world_id, tick),
            ).fetchall()
            conn.commit()

        results = []
        for item in pending:
            try:
                result = self.execute_event(item["event_id"])
            except EventConflictError:
                result = self.get_event(item["event_id"])
                if result is None:
                    raise
            with self._connect() as conn:
                conn.execute(
                    """UPDATE world_simulation_tick_events
                    SET status=?,result_json=?
                    WHERE world_id=? AND tick=? AND event_id=?""",
                    (result["status"], json.dumps(result, ensure_ascii=False, sort_keys=True),
                     world_id, tick, item["event_id"]),
                )
            results.append(result)

        with self._connect() as conn:
            conn.execute(
                """UPDATE world_simulation_ticks SET status='COMPLETED',completed_at=?
                WHERE world_id=? AND tick=?""",
                (_now(), world_id, tick),
            )
            rows = conn.execute(
                """SELECT e.*,te.sequence_no,te.status AS tick_event_status
                FROM world_simulation_tick_events te
                JOIN world_event_queue e ON e.event_id=te.event_id
                WHERE te.world_id=? AND te.tick=? ORDER BY te.sequence_no""",
                (world_id, tick),
            ).fetchall()
        return {"world_id": world_id, "tick": tick, "status": "COMPLETED",
                "event_count": len(rows), "events": [self._public(row) for row in rows],
                "replayed": False}

    def create_snapshot(self, world_id: str, tick: int) -> dict[str, Any]:
        """为已完成周期创建不可变状态快照；同一世界/周期只能有一个快照。"""
        world_id = world_id.strip()
        if not world_id or len(world_id) > 128:
            raise EventValidationError("world_id不能为空且不能超过128个字符")
        if isinstance(tick, bool) or not isinstance(tick, int) or tick < 0:
            raise EventValidationError("tick必须是非负整数")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            tick_row = conn.execute(
                "SELECT status FROM world_simulation_ticks WHERE world_id=? AND tick=?",
                (world_id, tick),
            ).fetchone()
            if not tick_row or tick_row["status"] != "COMPLETED":
                conn.rollback()
                raise EventConflictError("只能为已完成的模拟周期创建快照")
            rows = conn.execute(
                """SELECT entity_id,state_json,state_version FROM world_entity_states
                WHERE world_id=? ORDER BY entity_id""",
                (world_id,),
            ).fetchall()
            prefix = world_id + "::"
            topology_available = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='world_entities'"
            ).fetchone() is not None
            topology_rows = conn.execute(
                "SELECT id,entity_type,name,description,lifecycle_status,created_at,updated_at "
                "FROM world_entities WHERE substr(name,1,?)=? AND lifecycle_status<>'RETIRED' ORDER BY id",
                (len(prefix), prefix),
            ).fetchall() if topology_available else []
            topology_ids = [row["id"] for row in topology_rows]
            if topology_ids and topology_available:
                placeholders = ",".join("?" for _ in topology_ids)
                relation_rows = conn.execute(
                    "SELECT source_entity_id,target_entity_id,relation,note,created_at "
                    f"FROM world_entity_relations WHERE source_entity_id IN ({placeholders}) "
                    f"AND target_entity_id IN ({placeholders}) ORDER BY source_entity_id,target_entity_id,relation",
                    (*topology_ids, *topology_ids),
                ).fetchall()
                source_rows = conn.execute(
                    "SELECT entity_id,record_id,relation,note,created_at FROM entity_sources "
                    f"WHERE entity_id IN ({placeholders}) ORDER BY entity_id,record_id,relation",
                    topology_ids,
                ).fetchall()
            else:
                relation_rows = []
                source_rows = []
            snapshot = {
                "world_id": world_id,
                "tick": tick,
                "entities": [
                    {"entity_id": row["entity_id"], "state": json.loads(row["state_json"]),
                     "state_version": row["state_version"]}
                    for row in rows
                ],
                "world_entities": [dict(row) for row in topology_rows],
                "world_entity_relations": [dict(row) for row in relation_rows],
                "entity_sources": [dict(row) for row in source_rows],
                "topology_version": 1,
            }
            snapshot_json = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
            existing = conn.execute(
                "SELECT * FROM world_simulation_snapshots WHERE world_id=? AND tick=?",
                (world_id, tick),
            ).fetchone()
            if existing:
                if existing["snapshot_json"] != snapshot_json:
                    conn.rollback()
                    raise EventConflictError("该周期已经存在不同内容的快照")
                conn.commit()
                return {"snapshot_id": existing["snapshot_id"], "world_id": world_id,
                        "tick": tick, "entity_count": len(rows), "created_at": existing["created_at"],
                        "reused": True}
            snapshot_id = str(uuid.uuid4())
            created_at = _now()
            conn.execute(
                """INSERT INTO world_simulation_snapshots
                (snapshot_id,world_id,tick,snapshot_json,created_at) VALUES(?,?,?,?,?)""",
                (snapshot_id, world_id, tick, snapshot_json, created_at),
            )
            conn.commit()
            return {"snapshot_id": snapshot_id, "world_id": world_id, "tick": tick,
                    "entity_count": len(rows), "created_at": created_at, "reused": False}

    def get_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT snapshot_id,world_id,tick,snapshot_json,created_at FROM world_simulation_snapshots WHERE snapshot_id=?",
                (snapshot_id,),
            ).fetchone()
            if row is None:
                return None
            snapshot = dict(row)
            snapshot["snapshot"] = json.loads(snapshot.pop("snapshot_json"))
            snapshot["entity_count"] = len(snapshot["snapshot"]["entities"])
            return snapshot

    def get_snapshot_diff(self, snapshot_id: str) -> dict[str, Any] | None:
        """只读比较快照与当前世界的实体状态、拓扑和关系差异。"""
        snapshot_record = self.get_snapshot(snapshot_id)
        if snapshot_record is None:
            return None
        snapshot = snapshot_record["snapshot"]
        world_id = snapshot_record["world_id"]
        prefix = world_id + "::"
        with self._connect() as conn:
            current_states = conn.execute(
                "SELECT entity_id,state_json,state_version FROM world_entity_states WHERE world_id=? ORDER BY entity_id",
                (world_id,),
            ).fetchall()
            topology_available = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='world_entities'"
            ).fetchone() is not None
            current_entities = conn.execute(
                "SELECT id,entity_type,name,description,lifecycle_status FROM world_entities "
                "WHERE substr(name,1,?)=? AND lifecycle_status<>'RETIRED' ORDER BY id",
                (len(prefix), prefix),
            ).fetchall() if topology_available else []
            current_ids = [row["id"] for row in current_entities]
            if current_ids:
                placeholders = ",".join("?" for _ in current_ids)
                current_relations = conn.execute(
                    "SELECT source_entity_id,target_entity_id,relation,note FROM world_entity_relations "
                    f"WHERE source_entity_id IN ({placeholders}) AND target_entity_id IN ({placeholders}) "
                    "ORDER BY source_entity_id,target_entity_id,relation",
                    (*current_ids, *current_ids),
                ).fetchall()
                current_sources = conn.execute(
                    "SELECT entity_id,record_id,relation,note FROM entity_sources "
                    f"WHERE entity_id IN ({placeholders}) ORDER BY entity_id,record_id,relation",
                    current_ids,
                ).fetchall()
            else:
                current_relations = []
                current_sources = []
        state_map = {row["entity_id"]: (json.loads(row["state_json"]), row["state_version"]) for row in current_states}
        saved_state_map = {item["entity_id"]: (item["state"], item["state_version"]) for item in snapshot["entities"]}
        saved_entity_map = {item["id"]: item for item in snapshot.get("world_entities", [])}
        current_entity_map = {row["id"]: dict(row) for row in current_entities}
        saved_relations = {
            (item["source_entity_id"], item["target_entity_id"], item["relation"], item["note"])
            for item in snapshot.get("world_entity_relations", [])
        }
        current_relation_set = {
            (row["source_entity_id"], row["target_entity_id"], row["relation"], row["note"])
            for row in current_relations
        }
        saved_source_set = {
            (item["entity_id"], item["record_id"], item["relation"], item["note"])
            for item in snapshot.get("entity_sources", [])
        }
        current_source_set = {
            (row["entity_id"], row["record_id"], row["relation"], row["note"])
            for row in current_sources
        }
        changed_states = []
        for entity_id in sorted(set(saved_state_map) | set(state_map)):
            saved = saved_state_map.get(entity_id)
            current = state_map.get(entity_id)
            state_differs = (saved[0] if saved else None) != (current[0] if current else None)
            if state_differs or saved is None or current is None:
                changed_states.append({
                    "entity_id": entity_id,
                    "snapshot_state_version": saved[1] if saved else None,
                    "current_state_version": current[1] if current else None,
                    "state_differs": state_differs,
                    "version_advanced": bool(saved and current and current[1] > saved[1]),
                })
        return {
            "snapshot_id": snapshot_id,
            "world_id": world_id,
            "tick": snapshot_record["tick"],
            "state_changes": changed_states,
            "added_entities": sorted(set(current_entity_map) - set(saved_entity_map)),
            "missing_entities": sorted(set(saved_entity_map) - set(current_entity_map)),
            "changed_entities": sorted(
                entity_id for entity_id in set(saved_entity_map) & set(current_entity_map)
                if any(saved_entity_map[entity_id].get(key) != current_entity_map[entity_id].get(key)
                       for key in ("entity_type", "name", "description", "lifecycle_status"))
            ),
            "added_relations": sorted(current_relation_set - saved_relations),
            "missing_relations": sorted(saved_relations - current_relation_set),
            "added_sources": sorted(current_source_set - saved_source_set),
            "missing_sources": sorted(saved_source_set - current_source_set),
            "topology_comparable": snapshot.get("topology_version") == 1,
            "matches_snapshot": (
                not changed_states
                and set(saved_entity_map) == set(current_entity_map)
                and not any(
                    any(saved_entity_map[eid].get(key) != current_entity_map[eid].get(key)
                        for key in ("entity_type", "name", "description", "lifecycle_status"))
                    for eid in set(saved_entity_map) & set(current_entity_map)
                )
                and saved_relations == current_relation_set
                and saved_source_set == current_source_set
                and snapshot.get("topology_version") == 1
            ),
        }

    def list_world_timeline(self, world_id: str, entity_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        """按时间顺序返回世界事件历史，支持限制到单个实体。"""
        if not world_id or len(world_id) > 128:
            raise EventValidationError("world_id不能为空且不能超过128个字符")
        limit = max(1, min(int(limit), 500))
        with self._connect() as conn:
            if entity_id:
                rows = conn.execute(
                    "SELECT * FROM world_event_queue WHERE world_id=? AND entity_id=? "
                    "ORDER BY created_at,event_id LIMIT ?",
                    (world_id, entity_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM world_event_queue WHERE world_id=? "
                    "ORDER BY created_at,event_id LIMIT ?",
                    (world_id, limit),
                ).fetchall()
        return [self._public(row) for row in rows]

    def replay_entity_state(self, world_id: str, entity_id: str, state_version: int | None = None) -> dict[str, Any]:
        """从不可变状态版本历史中读取指定版本；不写入或改变当前世界。"""
        versions = self.list_state_versions(world_id, entity_id)
        if state_version is None:
            selected = versions
        else:
            selected = [item for item in versions if item["state_version"] <= state_version]
        if not selected:
            return {
                "world_id": world_id, "entity_id": entity_id,
                "requested_state_version": state_version, "state_version": 0,
                "state": {}, "replayed": True, "read_only": True,
            }
        latest = selected[-1]
        return {
            "world_id": world_id, "entity_id": entity_id,
            "requested_state_version": state_version,
            "state_version": latest["state_version"], "state": latest["state"],
            "event_id": latest["event_id"], "created_at": latest["created_at"],
            "replayed": True, "read_only": True,
        }

    def restore_snapshot(self, snapshot_id: str, restore_key: str) -> dict[str, Any]:
        """以新状态版本恢复快照中包含的实体；恢复动作本身可通过restore_key幂等重试。"""
        restore_key = restore_key.strip()
        if not restore_key or len(restore_key) > 200:
            raise EventValidationError("restore_key不能为空且不能超过200个字符")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            snapshot_row = conn.execute(
                "SELECT * FROM world_simulation_snapshots WHERE snapshot_id=?",
                (snapshot_id,),
            ).fetchone()
            if snapshot_row is None:
                conn.rollback()
                raise EventNotFoundError("模拟快照不存在")
            existing = conn.execute(
                "SELECT * FROM world_snapshot_restores WHERE world_id=? AND restore_key=?",
                (snapshot_row["world_id"], restore_key),
            ).fetchone()
            if existing:
                if existing["snapshot_id"] != snapshot_id:
                    conn.rollback()
                    raise EventConflictError("相同恢复幂等键不能用于不同快照")
                result = json.loads(existing["result_json"])
                conn.commit()
                return {**result, "replayed": True}

            snapshot = json.loads(snapshot_row["snapshot_json"])
            now = _now()
            restored = []
            topology_entities = snapshot.get("world_entities", [])
            topology_ids = [item["id"] for item in topology_entities]
            topology_available = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='world_entities'"
            ).fetchone() is not None
            extra_ids = []
            if topology_available and snapshot.get("topology_version") == 1:
                prefix = snapshot_row["world_id"] + "::"
                current_fixture_rows = conn.execute(
                    "SELECT id FROM world_entities WHERE substr(name,1,?)=?",
                    (len(prefix), prefix),
                ).fetchall()
                current_fixture_ids = [row["id"] for row in current_fixture_rows]
                extra_ids = sorted(set(current_fixture_ids) - set(topology_ids))
                for entity in topology_entities:
                    existing_entity = conn.execute(
                        "SELECT id FROM world_entities WHERE id=?", (entity["id"],)
                    ).fetchone()
                    name_conflict = conn.execute(
                        "SELECT id FROM world_entities WHERE entity_type=? AND name=? AND id<>?",
                        (entity["entity_type"], entity["name"], entity["id"]),
                    ).fetchone()
                    if name_conflict:
                        conn.rollback()
                        raise EventConflictError("快照实体名称已被其他实体占用，拒绝覆盖")
                    if existing_entity:
                        conn.execute(
                            "UPDATE world_entities SET entity_type=?,name=?,description=?,lifecycle_status=?,updated_at=? WHERE id=?",
                            (entity["entity_type"], entity["name"], entity["description"],
                             entity["lifecycle_status"], now, entity["id"]),
                        )
                    else:
                        conn.execute(
                            "INSERT INTO world_entities(id,entity_type,name,description,lifecycle_status,created_at,updated_at) "
                            "VALUES(?,?,?,?,?,?,?)",
                            (entity["id"], entity["entity_type"], entity["name"], entity["description"],
                             entity["lifecycle_status"], entity["created_at"], now),
                        )
                if extra_ids:
                    placeholders = ",".join("?" for _ in extra_ids)
                    conn.execute(
                        f"UPDATE world_entities SET lifecycle_status='RETIRED',updated_at=? WHERE id IN ({placeholders})",
                        (now, *extra_ids),
                    )
                    conn.execute(
                        f"DELETE FROM world_entity_relations WHERE source_entity_id IN ({placeholders}) "
                        f"OR target_entity_id IN ({placeholders})",
                        (*extra_ids, *extra_ids),
                    )
                if current_fixture_ids:
                    placeholders = ",".join("?" for _ in current_fixture_ids)
                    conn.execute(
                        f"DELETE FROM world_entity_relations WHERE source_entity_id IN ({placeholders}) "
                        f"AND target_entity_id IN ({placeholders})",
                        (*current_fixture_ids, *current_fixture_ids),
                    )
                for relation in snapshot.get("world_entity_relations", []):
                    conn.execute(
                        "INSERT INTO world_entity_relations(source_entity_id,target_entity_id,relation,note,created_at) "
                        "VALUES(?,?,?,?,?)",
                        (relation["source_entity_id"], relation["target_entity_id"], relation["relation"],
                         relation["note"], relation["created_at"]),
                    )
                if topology_ids:
                    placeholders = ",".join("?" for _ in topology_ids)
                    conn.execute(f"DELETE FROM entity_sources WHERE entity_id IN ({placeholders})", topology_ids)
                for source in snapshot.get("entity_sources", []):
                    conn.execute(
                        "INSERT INTO entity_sources(entity_id,record_id,relation,note,created_at) VALUES(?,?,?,?,?)",
                        (source["entity_id"], source["record_id"], source["relation"], source["note"], source["created_at"]),
                    )
            for item in snapshot["entities"]:
                entity_id = item["entity_id"]
                current = conn.execute(
                    "SELECT state_version FROM world_entity_states WHERE world_id=? AND entity_id=?",
                    (snapshot_row["world_id"], entity_id),
                ).fetchone()
                next_version = (int(current["state_version"]) if current else 0) + 1
                event_id = str(uuid.uuid4())
                payload = {
                    "snapshot_id": snapshot_id,
                    "restore_key": restore_key,
                    "source_state_version": item["state_version"],
                    "resulting_state_version": next_version,
                }
                conn.execute(
                    """INSERT INTO world_event_queue
                    (event_id,world_id,entity_id,event_type,status,payload_json,idempotency_key,
                     expected_state_version,scheduled_tick,priority,resulting_state_version,error_message,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (event_id, snapshot_row["world_id"], entity_id, "SNAPSHOT_RESTORE", "SUCCEEDED",
                     _json_object(payload, "snapshot_restore_payload"),
                     f"snapshot-restore:{restore_key}:{entity_id}", None,
                     snapshot_row["tick"], 0, next_version, "", now, now),
                )
                state_json = _json_object(item["state"], "snapshot_entity_state")
                conn.execute(
                    """INSERT INTO world_entity_states(world_id,entity_id,state_json,state_version,updated_at)
                    VALUES(?,?,?,?,?)
                    ON CONFLICT(world_id,entity_id) DO UPDATE SET
                    state_json=excluded.state_json,state_version=excluded.state_version,updated_at=excluded.updated_at""",
                    (snapshot_row["world_id"], entity_id, state_json, next_version, now),
                )
                conn.execute(
                    """INSERT INTO world_entity_state_versions
                    (world_id,entity_id,state_version,state_json,event_id,created_at)
                    VALUES(?,?,?,?,?,?)""",
                    (snapshot_row["world_id"], entity_id, next_version, state_json, event_id, now),
                )
                restored.append({"entity_id": entity_id, "state_version": next_version, "event_id": event_id})
            restore_id = str(uuid.uuid4())
            result = {
                "restore_id": restore_id,
                "snapshot_id": snapshot_id,
                "world_id": snapshot_row["world_id"],
                "tick": snapshot_row["tick"],
                "entity_count": len(restored),
                "topology_entity_count": len(topology_entities),
                "relation_count": len(snapshot.get("world_entity_relations", [])),
                "retired_entity_count": len(extra_ids),
                "restored_entities": restored,
                "created_at": now,
            }
            conn.execute(
                """INSERT INTO world_snapshot_restores
                (restore_id,snapshot_id,world_id,restore_key,entity_count,result_json,created_at)
                VALUES(?,?,?,?,?,?,?)""",
                (restore_id, snapshot_id, snapshot_row["world_id"], restore_key,
                 len(restored), json.dumps(result, ensure_ascii=False, sort_keys=True), now),
            )
            conn.commit()
            return {**result, "replayed": False}

    def cancel_event(self, event_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM world_event_queue WHERE event_id=?", (event_id,)).fetchone()
            if row is None:
                conn.rollback()
                raise EventNotFoundError("事件不存在")
            if row["status"] != "READY":
                conn.rollback()
                raise EventConflictError("只有READY状态的事件可以取消")
            conn.execute(
                "UPDATE world_event_queue SET status='CANCELLED',updated_at=? WHERE event_id=?",
                (_now(), event_id),
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM world_event_queue WHERE event_id=?", (event_id,)).fetchone()
            return self._public(updated)

    def get_event(self, event_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM world_event_queue WHERE event_id=?", (event_id,)).fetchone()
            return self._public(row) if row else None

    def get_entity_state(self, world_id: str, entity_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT state_json,state_version,updated_at FROM world_entity_states WHERE world_id=? AND entity_id=?",
                (world_id, entity_id),
            ).fetchone()
            if row is None:
                return {"world_id": world_id, "entity_id": entity_id, "state": {}, "state_version": 0, "exists": False}
            return {
                "world_id": world_id, "entity_id": entity_id,
                "state": json.loads(row["state_json"]), "state_version": row["state_version"],
                "updated_at": row["updated_at"], "exists": True,
            }

    def list_state_versions(self, world_id: str, entity_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT state_version,state_json,event_id,created_at
                FROM world_entity_state_versions
                WHERE world_id=? AND entity_id=? ORDER BY state_version""",
                (world_id, entity_id),
            ).fetchall()
            return [
                {"state_version": row["state_version"], "state": json.loads(row["state_json"]),
                 "event_id": row["event_id"], "created_at": row["created_at"]}
                for row in rows
            ]
