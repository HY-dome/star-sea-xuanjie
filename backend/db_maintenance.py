"""SQLite 资料库一致性备份、校验与原子恢复。"""
from __future__ import annotations

import os
import sqlite3
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from contextlib import closing


def verify_database(path: str | Path) -> dict:
    db = Path(path).resolve()
    if not db.is_file():
        return {"valid": False, "path": str(db), "message": "数据库文件不存在"}
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=30)) as conn:
            integrity_rows = [row[0] for row in conn.execute("PRAGMA integrity_check")]
            foreign_key_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
            tables = [row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )]
        valid = integrity_rows == ["ok"] and not foreign_key_errors
        return {
            "valid": valid,
            "integrity": integrity_rows[0] if len(integrity_rows) == 1 else integrity_rows,
            "foreign_key_errors": len(foreign_key_errors),
            "tables": tables,
            "path": str(db),
        }
    except sqlite3.Error as exc:
        return {"valid": False, "path": str(db), "message": f"数据库读取失败：{exc}"}


def _copy_sqlite_snapshot(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent)
    os.close(fd)
    temporary = Path(temp_name)
    try:
        with closing(sqlite3.connect(source, timeout=30)) as source_conn, closing(sqlite3.connect(temporary, timeout=30)) as target_conn:
            with source_conn, target_conn:
                source_conn.backup(target_conn, pages=256, sleep=0.05)
                target_conn.commit()
        checked = verify_database(temporary)
        if not checked["valid"]:
            raise RuntimeError(f"SQLite 快照校验失败：{checked}")
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink()


def backup_database(source: str | Path, destination: str | Path) -> dict:
    src, dst = Path(source).resolve(), Path(destination).resolve()
    if src == dst:
        raise ValueError("备份目标不能与当前数据库相同")
    if not src.is_file():
        raise FileNotFoundError("源数据库不存在")
    if dst.exists():
        raise FileExistsError(f"备份目标已存在，为防止覆盖已拒绝：{dst}")
    _copy_sqlite_snapshot(src, dst)
    checked = verify_database(dst)
    return {
        "created": True,
        "path": str(dst),
        "size_bytes": dst.stat().st_size,
        "integrity": checked["integrity"],
        "foreign_key_errors": checked["foreign_key_errors"],
        "tables": checked["tables"],
    }


def restore_database(backup: str | Path, target: str | Path) -> dict:
    """恢复前校验备份并生成当前数据库安全副本；调用前必须停止所有数据库服务。"""
    src, dst = Path(backup).resolve(), Path(target).resolve()
    if src == dst:
        raise ValueError("备份文件与恢复目标不能是同一个文件")
    checked = verify_database(src)
    if not checked["valid"]:
        raise ValueError("备份文件不存在、损坏或外键校验未通过，已拒绝恢复")
    dst.parent.mkdir(parents=True, exist_ok=True)

    safety_copy = None
    if dst.exists():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safety_copy = dst.with_name(f"{dst.name}.pre-restore-{stamp}-{uuid.uuid4().hex[:8]}.bak")
        backup_database(dst, safety_copy)

    _copy_sqlite_snapshot(src, dst)
    restored = verify_database(dst)
    if not restored["valid"]:
        if safety_copy and safety_copy.exists():
            _copy_sqlite_snapshot(safety_copy, dst)
        raise RuntimeError("恢复后数据库校验失败；已尝试回滚到恢复前安全副本")
    return {
        "restored": True,
        "path": str(dst),
        "integrity": restored["integrity"],
        "foreign_key_errors": restored["foreign_key_errors"],
        "tables": restored["tables"],
        "safety_backup": str(safety_copy) if safety_copy else None,
    }
