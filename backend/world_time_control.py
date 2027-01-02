"""持久化世界时钟：显式控制、版本并发保护与操作审计。"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator


class WorldClockError(ValueError):
    """世界时钟参数或状态冲突。"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class WorldClockStore:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS world_clocks (
                    world_id TEXT PRIMARY KEY,
                    tick INTEGER NOT NULL DEFAULT 0 CHECK(tick >= 0),
                    world_time_seconds TEXT NOT NULL DEFAULT '0',
                    rate REAL NOT NULL DEFAULT 1 CHECK(rate > 0 AND rate <= 100000),
                    paused INTEGER NOT NULL DEFAULT 1 CHECK(paused IN (0,1)),
                    version INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS world_clock_audit (
                    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    world_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    old_tick INTEGER NOT NULL,
                    new_tick INTEGER NOT NULL,
                    old_paused INTEGER NOT NULL,
                    new_paused INTEGER NOT NULL,
                    old_rate REAL NOT NULL,
                    new_rate REAL NOT NULL,
                    version INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_world_clock_audit
                    ON world_clock_audit(world_id, audit_id);
            """)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        try:
            yield conn
        finally:
            conn.close()

    @staticmethod
    def _public(row: sqlite3.Row) -> dict:
        item = dict(row)
        item["paused"] = bool(item["paused"])
        item["world_time_seconds"] = float(item["world_time_seconds"])
        return item

    def get(self, world_id: str) -> dict:
        world_id = world_id.strip() if isinstance(world_id, str) else ""
        if not world_id or len(world_id) > 128:
            raise WorldClockError("world_id不能为空且不能超过128个字符")
        with self._connect() as conn:
            conn.execute("INSERT OR IGNORE INTO world_clocks(world_id,updated_at) VALUES(?,?)", (world_id, _now()))
            row = conn.execute("SELECT * FROM world_clocks WHERE world_id=?", (world_id,)).fetchone()
            return self._public(row)

    def configure(self, world_id: str, paused: bool | None = None,
                  rate: float | None = None, expected_version: int | None = None) -> dict:
        current = self.get(world_id)
        if paused is not None and not isinstance(paused, bool):
            raise WorldClockError("paused必须是布尔值")
        if rate is not None and (isinstance(rate, bool) or not isinstance(rate, (int, float)) or not 0 < rate <= 100000):
            raise WorldClockError("时间倍率必须大于0且不超过100000")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM world_clocks WHERE world_id=?", (world_id,)).fetchone()
            if expected_version is not None and expected_version != row["version"]:
                conn.rollback()
                raise WorldClockError("世界时钟版本冲突，请重新读取后再操作")
            next_paused = row["paused"] if paused is None else int(paused)
            next_rate = row["rate"] if rate is None else float(rate)
            version = row["version"] + 1
            now = _now()
            conn.execute("UPDATE world_clocks SET paused=?,rate=?,version=?,updated_at=? WHERE world_id=?",
                         (next_paused, next_rate, version, now, world_id))
            conn.execute("""INSERT INTO world_clock_audit
                (world_id,action,old_tick,new_tick,old_paused,new_paused,old_rate,new_rate,version,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (world_id, "CONFIGURE", row["tick"], row["tick"], row["paused"], next_paused,
                 row["rate"], next_rate, version, now))
            updated = conn.execute("SELECT * FROM world_clocks WHERE world_id=?", (world_id,)).fetchone()
            conn.commit()
            return self._public(updated)

    def advance_completed_tick(self, world_id: str, tick: int, seconds_per_tick: float = 1.0,
                               expected_version: int | None = None) -> dict:
        if isinstance(tick, bool) or not isinstance(tick, int) or tick < 1:
            raise WorldClockError("tick必须是正整数")
        if isinstance(seconds_per_tick, bool) or not isinstance(seconds_per_tick, (int, float)) or not 0 < seconds_per_tick <= 86400:
            raise WorldClockError("每周期世界时间必须在0至86400秒之间")
        self.get(world_id)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM world_clocks WHERE world_id=?", (world_id,)).fetchone()
            if expected_version is not None and expected_version != row["version"]:
                conn.rollback()
                raise WorldClockError("世界时钟版本冲突，请重新读取后再操作")
            if tick != row["tick"] + 1:
                conn.rollback()
                raise WorldClockError("世界时钟只能按顺序推进下一个周期")
            if not row["paused"]:
                conn.rollback()
                raise WorldClockError("自动运行状态下禁止手动推进；请先暂停世界时钟")
            next_seconds = float(row["world_time_seconds"]) + float(seconds_per_tick)
            version = row["version"] + 1
            now = _now()
            conn.execute("UPDATE world_clocks SET tick=?,world_time_seconds=?,version=?,updated_at=? WHERE world_id=?",
                         (tick, str(next_seconds), version, now, world_id))
            conn.execute("""INSERT INTO world_clock_audit
                (world_id,action,old_tick,new_tick,old_paused,new_paused,old_rate,new_rate,version,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (world_id, "ADVANCE_COMPLETED_TICK", row["tick"], tick, row["paused"], row["paused"],
                 row["rate"], row["rate"], version, now))
            updated = conn.execute("SELECT * FROM world_clocks WHERE world_id=?", (world_id,)).fetchone()
            conn.commit()
            return self._public(updated)

    def list_audit(self, world_id: str, limit: int = 100) -> list[dict]:
        if not isinstance(limit, int) or not 1 <= limit <= 500:
            raise WorldClockError("审计记录数量必须在1至500之间")
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM world_clock_audit WHERE world_id=? ORDER BY audit_id DESC LIMIT ?",
                                (world_id, limit)).fetchall()
            return [dict(row) for row in rows]
