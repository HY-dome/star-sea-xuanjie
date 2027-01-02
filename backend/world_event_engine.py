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
                 expected_state_version,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (event_id, world_id, entity_id, event_type, "READY", payload_json,
                 idempotency_key, expected_state_version, now, now),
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
