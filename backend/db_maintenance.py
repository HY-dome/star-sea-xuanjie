"""SQLite 资料库备份与恢复工具。恢复前校验备份，使用原子替换降低损坏风险。"""
from __future__ import annotations
import os
import sqlite3
import tempfile
from pathlib import Path


def verify_database(path: str | Path) -> dict:
    db = Path(path).resolve()
    if not db.is_file():
        return {"valid": False, "path": str(db), "message": "数据库文件不存在"}
    try:
        with sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True) as conn:
            result = conn.execute("PRAGMA integrity_check").fetchone()[0]
            tables = [row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )]
        return {"valid": result == "ok", "integrity": result, "tables": tables, "path": str(db)}
    except sqlite3.Error as exc:
        return {"valid": False, "path": str(db), "message": f"数据库读取失败：{exc}"}


def backup_database(source: str | Path, destination: str | Path) -> dict:
    src, dst = Path(source).resolve(), Path(destination).resolve()
    if src == dst:
        raise ValueError("备份目标不能与当前数据库相同")
    if not src.is_file():
        raise FileNotFoundError("源数据库不存在")
    dst.parent.mkdir(parents=True, exist_ok=True)
    temp = dst.with_name(dst.name + ".tmp")
    if temp.exists():
        temp.unlink()
    try:
        with sqlite3.connect(src) as source_conn, sqlite3.connect(temp) as backup_conn:
            source_conn.backup(backup_conn)
        checked = verify_database(temp)
        if not checked["valid"]:
            raise RuntimeError("备份文件完整性检查失败")
        os.replace(temp, dst)
    finally:
        if temp.exists():
            temp.unlink()
    return {"created": True, "path": str(dst), "size_bytes": dst.stat().st_size,
            "integrity": "ok", "tables": checked["tables"]}


def restore_database(backup: str | Path, target: str | Path) -> dict:
    src, dst = Path(backup).resolve(), Path(target).resolve()
    if src == dst:
        raise ValueError("备份文件与恢复目标不能是同一个文件")
    checked = verify_database(src)
    if not checked["valid"]:
        raise ValueError("备份文件不存在或完整性校验未通过，已拒绝恢复")
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".restore", dir=dst.parent)
    os.close(fd)
    temp = Path(temp_name)
    try:
        with sqlite3.connect(src) as source_conn, sqlite3.connect(temp) as target_conn:
            source_conn.backup(target_conn)
        restored = verify_database(temp)
        if not restored["valid"]:
            raise RuntimeError("恢复副本完整性检查失败，原数据库未更改")
        os.replace(temp, dst)
    finally:
        if temp.exists():
            temp.unlink()
    return {"restored": True, "path": str(dst), "integrity": "ok", "tables": restored["tables"]}
