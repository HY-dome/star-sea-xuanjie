"""第十五批：资料接收、来源追踪、去重与审核存储（仅标准库）。
所有新资料默认进入审核区；本模块绝不提供写入 CANON 的能力。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ALLOWED_EVIDENCE = {
    "O-VERIFIED", "O-PARTIAL", "R-RESTORED", "C-CONFIRMED",
    "D-DESIGNED", "P-PENDING", "X-CONFLICT", "RETIRED",
}
ALLOWED_SOURCE_KINDS = {"USER_PROVIDED", "PROJECT_FILE", "UPSTREAM", "AI_GENERATED", "RESTORED", "OTHER"}
ALLOWED_REVIEW_ACTIONS = {"KEEP_REVIEW", "MARK_CONFLICT", "MARK_RETIRED", "MARK_STRUCTURED"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def inspect_content(filename: str, content: str, source_kind: str = "USER_PROVIDED",
                    evidence_status: str = "P-PENDING") -> dict[str, Any]:
    """计算内容指纹并给出基础校验；结果永远不是 CANON。"""
    safe_name = Path(filename.replace("\\", "/")).name.strip()
    if not safe_name or safe_name in {".", ".."}:
        raise ValueError("文件名不能为空或无效")
    if evidence_status not in ALLOWED_EVIDENCE:
        raise ValueError("证据状态不在允许范围内")
    if source_kind not in ALLOWED_SOURCE_KINDS:
        raise ValueError("资料来源类型不在允许范围内")
    raw = content.encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    warnings: list[str] = []
    if not raw:
        warnings.append("内容为空")
    if len(raw) > 10 * 1024 * 1024:
        warnings.append("文本超过10MiB，建议拆分后导入")
    return {
        "filename": safe_name, "source_kind": source_kind, "sha256": digest,
        "size_bytes": len(raw), "evidence_status": evidence_status,
        "lifecycle_status": "REVIEW", "canon_write_allowed": False,
        "warnings": warnings,
        "message": "资料指纹与基础校验已完成；内容仍处于待审核状态，未写入正式世界档案。",
    }


def validate_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    """核对迁移清单的关键数量，不补造缺失实体。"""
    totals = manifest.get("known_totals", {})
    volumes = manifest.get("volumes", [])
    checks = {
        "卷数量与规划一致": len(volumes) == totals.get("planned_volumes"),
        "空间层级数量已声明": isinstance(totals.get("space_layers"), int) and totals["space_layers"] > 0,
        "角色编号数量已声明": isinstance(totals.get("character_ids"), int) and totals["character_ids"] > 0,
        "章节规划数量已声明": isinstance(totals.get("planned_chapters"), int) and totals["planned_chapters"] > 0,
    }
    return {"passed": all(checks.values()), "checks": checks,
            "volume_count": len(volumes), "known_totals": totals,
            "note": "数量核对不代表逐章正文、角色资料或世界设定已全部恢复。"}


def load_manifest(path: str | Path) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as f:
        return json.load(f)


class ContentStore:
    """SQLite 资料收件箱。冲突只标记，不自动合并或覆盖原文。"""
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS content_records (
                id TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                content TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                source_kind TEXT NOT NULL,
                source_reference TEXT NOT NULL DEFAULT '',
                evidence_status TEXT NOT NULL,
                lifecycle_status TEXT NOT NULL,
                conflict_with TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                review_note TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_content_hash ON content_records(sha256);
            CREATE INDEX IF NOT EXISTS idx_content_name ON content_records(filename);
            CREATE INDEX IF NOT EXISTS idx_content_status ON content_records(lifecycle_status);
            CREATE TABLE IF NOT EXISTS content_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                record_id TEXT NOT NULL,
                action TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY(record_id) REFERENCES content_records(id)
            );
            CREATE TABLE IF NOT EXISTS world_entities (
                id TEXT PRIMARY KEY,
                entity_type TEXT NOT NULL,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                lifecycle_status TEXT NOT NULL DEFAULT 'REVIEW',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(entity_type, name)
            );
            CREATE TABLE IF NOT EXISTS entity_sources (
                entity_id TEXT NOT NULL,
                record_id TEXT NOT NULL,
                relation TEXT NOT NULL DEFAULT 'MENTIONS',
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                PRIMARY KEY(entity_id, record_id, relation),
                FOREIGN KEY(entity_id) REFERENCES world_entities(id),
                FOREIGN KEY(record_id) REFERENCES content_records(id)
            );
            CREATE TABLE IF NOT EXISTS world_entity_relations (
                source_entity_id TEXT NOT NULL,
                target_entity_id TEXT NOT NULL,
                relation TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                PRIMARY KEY(source_entity_id, target_entity_id, relation),
                CHECK(source_entity_id <> target_entity_id),
                FOREIGN KEY(source_entity_id) REFERENCES world_entities(id),
                FOREIGN KEY(target_entity_id) REFERENCES world_entities(id)
            );
            CREATE TABLE IF NOT EXISTS world_eras (
                era_code TEXT PRIMARY KEY,
                era_name TEXT NOT NULL UNIQUE,
                order_index INTEGER NOT NULL UNIQUE,
                description TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS world_event_timeline (
                entity_id TEXT PRIMARY KEY,
                event_date TEXT NOT NULL,
                date_precision TEXT NOT NULL DEFAULT 'UNKNOWN',
                location_entity_id TEXT NOT NULL DEFAULT '',
                era_code TEXT NOT NULL DEFAULT '',
                year_in_era INTEGER,
                day_in_year INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(entity_id) REFERENCES world_entities(id)
            );
            CREATE TABLE IF NOT EXISTS world_event_participants (
                event_entity_id TEXT NOT NULL,
                participant_entity_id TEXT NOT NULL,
                role TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                PRIMARY KEY(event_entity_id, participant_entity_id, role),
                CHECK(event_entity_id <> participant_entity_id),
                FOREIGN KEY(event_entity_id) REFERENCES world_entities(id),
                FOREIGN KEY(participant_entity_id) REFERENCES world_entities(id)
            );
            CREATE TABLE IF NOT EXISTS character_cultivation_history (
                id TEXT PRIMARY KEY,
                character_entity_id TEXT NOT NULL,
                realm TEXT NOT NULL,
                substage TEXT NOT NULL DEFAULT '',
                detail TEXT NOT NULL DEFAULT '',
                era_code TEXT NOT NULL DEFAULT '',
                year_in_era INTEGER,
                note TEXT NOT NULL DEFAULT '',
                source_record_id TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY(character_entity_id) REFERENCES world_entities(id),
                FOREIGN KEY(source_record_id) REFERENCES content_records(id)
            );
            CREATE INDEX IF NOT EXISTS idx_cultivation_character
                ON character_cultivation_history(character_entity_id, created_at);
            CREATE TABLE IF NOT EXISTS character_affiliation_history (
                id TEXT PRIMARY KEY,
                character_entity_id TEXT NOT NULL,
                organization_entity_id TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT '',
                start_era_code TEXT NOT NULL DEFAULT '',
                start_year INTEGER,
                end_era_code TEXT NOT NULL DEFAULT '',
                end_year INTEGER,
                note TEXT NOT NULL DEFAULT '',
                source_record_id TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY(character_entity_id) REFERENCES world_entities(id),
                FOREIGN KEY(organization_entity_id) REFERENCES world_entities(id),
                FOREIGN KEY(source_record_id) REFERENCES content_records(id),
                CHECK(character_entity_id <> organization_entity_id)
            );
            CREATE INDEX IF NOT EXISTS idx_affiliation_character
                ON character_affiliation_history(character_entity_id, created_at);
            """)
            # 兼容早期版本数据库：为已有事件表补充可排序的结构化时间字段。
            columns = {row['name'] for row in conn.execute("PRAGMA table_info(world_event_timeline)")}
            if 'era_code' not in columns:
                conn.execute("ALTER TABLE world_event_timeline ADD COLUMN era_code TEXT NOT NULL DEFAULT ''")
            if 'year_in_era' not in columns:
                conn.execute("ALTER TABLE world_event_timeline ADD COLUMN year_in_era INTEGER")
            if 'day_in_year' not in columns:
                conn.execute("ALTER TABLE world_event_timeline ADD COLUMN day_in_year INTEGER")

    @staticmethod
    def _public(row: sqlite3.Row, include_content: bool = False) -> dict[str, Any]:
        result = dict(row)
        if not include_content:
            result.pop("content", None)
        result["canon_write_allowed"] = False
        return result

    def ingest(self, filename: str, content: str, source_kind: str = "USER_PROVIDED",
               source_reference: str = "", evidence_status: str = "P-PENDING") -> dict[str, Any]:
        checked = inspect_content(filename, content, source_kind, evidence_status)
        if len(source_reference) > 2048:
            raise ValueError("来源说明不能超过2048个字符")
        now, record_id = utc_now(), str(uuid.uuid4())
        with self._connect() as conn:
            duplicate = conn.execute("SELECT id FROM content_records WHERE sha256=? ORDER BY created_at LIMIT 1",
                                     (checked["sha256"],)).fetchone()
            same_name = conn.execute("SELECT id,sha256 FROM content_records WHERE filename=? ORDER BY created_at LIMIT 1",
                                     (checked["filename"],)).fetchone()
            conflict_with = ""
            status = "REVIEW"
            if duplicate:
                status = "DUPLICATE"
                conflict_with = duplicate["id"]
            elif same_name and same_name["sha256"] != checked["sha256"]:
                status = "CONFLICT"
                conflict_with = same_name["id"]
            conn.execute("""INSERT INTO content_records
                (id,filename,content,sha256,size_bytes,source_kind,source_reference,evidence_status,
                 lifecycle_status,conflict_with,created_at,updated_at)
                 VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (record_id, checked["filename"], content, checked["sha256"], checked["size_bytes"],
                 source_kind, source_reference, evidence_status, status, conflict_with, now, now))
            conn.execute("INSERT INTO content_audit(record_id,action,note,created_at) VALUES(?,?,?,?)",
                         (record_id, "INGEST", f"资料接收，状态：{status}", now))
            row = conn.execute("SELECT * FROM content_records WHERE id=?", (record_id,)).fetchone()
        return {**self._public(row), "duplicate_of": conflict_with if status == "DUPLICATE" else None,
                "conflict_with": conflict_with if status == "CONFLICT" else None,
                "message": "原文已保存至资料审核区；未写入正式世界档案。"}

    def ingest_many(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """原子批量导入：任一条资料校验失败则整批回滚。"""
        if not items or len(items) > 50:
            raise ValueError("每批必须包含1至50条资料")
        prepared = []
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("批量资料格式无效")
            filename = item.get("filename", "")
            content = item.get("content", "")
            source_kind = item.get("source_kind", "USER_PROVIDED")
            evidence_status = item.get("evidence_status", "P-PENDING")
            source_reference = item.get("source_reference", "")
            if not isinstance(content, str) or not isinstance(source_reference, str):
                raise ValueError("资料正文和来源说明必须为文本")
            if len(source_reference) > 2048:
                raise ValueError("来源说明不能超过2048个字符")
            checked = inspect_content(filename, content, source_kind, evidence_status)
            prepared.append((checked, content, source_kind, source_reference, evidence_status))

        results = []
        with self._connect() as conn:
            for checked, content, source_kind, source_reference, evidence_status in prepared:
                now, record_id = utc_now(), str(uuid.uuid4())
                duplicate = conn.execute(
                    "SELECT id FROM content_records WHERE sha256=? ORDER BY created_at LIMIT 1",
                    (checked["sha256"],)).fetchone()
                same_name = conn.execute(
                    "SELECT id,sha256 FROM content_records WHERE filename=? ORDER BY created_at LIMIT 1",
                    (checked["filename"],)).fetchone()
                conflict_with, status = "", "REVIEW"
                if duplicate:
                    status, conflict_with = "DUPLICATE", duplicate["id"]
                elif same_name and same_name["sha256"] != checked["sha256"]:
                    status, conflict_with = "CONFLICT", same_name["id"]
                conn.execute("""INSERT INTO content_records
                    (id,filename,content,sha256,size_bytes,source_kind,source_reference,evidence_status,
                     lifecycle_status,conflict_with,created_at,updated_at)
                     VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (record_id, checked["filename"], content, checked["sha256"], checked["size_bytes"],
                     source_kind, source_reference, evidence_status, status, conflict_with, now, now))
                conn.execute("INSERT INTO content_audit(record_id,action,note,created_at) VALUES(?,?,?,?)",
                             (record_id, "BATCH_INGEST", f"批量资料接收，状态：{status}", now))
                row = conn.execute("SELECT * FROM content_records WHERE id=?", (record_id,)).fetchone()
                results.append({**self._public(row),
                    "duplicate_of": conflict_with if status == "DUPLICATE" else None,
                    "conflict_with": conflict_with if status == "CONFLICT" else None})
        return results

    def list_records(self, status: str | None = None, limit: int = 50, keyword: str | None = None) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 200))
        clauses, params = [], []
        if status:
            clauses.append("lifecycle_status=?")
            params.append(status.upper())
        if keyword and keyword.strip():
            term = f"%{keyword.strip()[:120]}%"
            clauses.append("(filename LIKE ? OR source_reference LIKE ? OR sha256 LIKE ?)")
            params.extend([term, term, term])
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(f"SELECT * FROM content_records{where} ORDER BY created_at DESC LIMIT ?", params).fetchall()
        return [self._public(row) for row in rows]

    def content_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute("SELECT lifecycle_status,COUNT(*) AS total FROM content_records GROUP BY lifecycle_status").fetchall()
            entity_total = conn.execute("SELECT COUNT(*) FROM world_entities").fetchone()[0]
            source_total = conn.execute("SELECT COUNT(*) FROM entity_sources").fetchone()[0]
        counts = {row["lifecycle_status"]: row["total"] for row in rows}
        return {"records_total": sum(counts.values()), "by_status": counts,
                "entities_total": entity_total, "entity_source_links": source_total,
                "canon_write_allowed": False}

    def get_record(self, record_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM content_records WHERE id=?", (record_id,)).fetchone()
            if not row:
                return None
            audits = conn.execute("SELECT action,note,created_at FROM content_audit WHERE record_id=? ORDER BY id",
                                  (record_id,)).fetchall()
        return {**self._public(row, include_content=True), "audit_history": [dict(x) for x in audits]}

    def create_entity(self, entity_type: str, name: str, description: str = "") -> dict[str, Any]:
        allowed_types = {"CHARACTER", "FACTION", "CIVILIZATION", "LOCATION", "EVENT", "RULE", "PLOT_THREAD"}
        entity_type = entity_type.strip().upper()
        name = name.strip()
        if entity_type not in allowed_types:
            raise ValueError("实体类型不在允许范围内")
        if not name or len(name) > 200 or len(description) > 8000:
            raise ValueError("实体名称不能为空且不超过200字，说明不超过8000字")
        now, entity_id = utc_now(), str(uuid.uuid4())
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM world_entities WHERE entity_type=? AND name=?", (entity_type, name)).fetchone()
            if existing:
                return {**dict(existing), "created": False, "canon_write_allowed": False}
            conn.execute("INSERT INTO world_entities(id,entity_type,name,description,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                         (entity_id, entity_type, name, description, now, now))
            row = conn.execute("SELECT * FROM world_entities WHERE id=?", (entity_id,)).fetchone()
        return {**dict(row), "created": True, "canon_write_allowed": False}

    def list_entities(self, entity_type: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 200))
        with self._connect() as conn:
            if entity_type:
                rows = conn.execute("SELECT * FROM world_entities WHERE entity_type=? ORDER BY name LIMIT ?", (entity_type.upper(), limit)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM world_entities ORDER BY entity_type,name LIMIT ?", (limit,)).fetchall()
        return [{**dict(row), "canon_write_allowed": False} for row in rows]

    def link_entity_source(self, entity_id: str, record_id: str, relation: str = "MENTIONS", note: str = "") -> dict[str, Any]:
        relation = relation.strip().upper()
        if not relation or len(relation) > 40 or len(note) > 2000:
            raise ValueError("关联类型或备注长度无效")
        now = utc_now()
        with self._connect() as conn:
            if not conn.execute("SELECT 1 FROM world_entities WHERE id=?", (entity_id,)).fetchone():
                raise LookupError("世界实体不存在")
            if not conn.execute("SELECT 1 FROM content_records WHERE id=?", (record_id,)).fetchone():
                raise LookupError("资料记录不存在")
            conn.execute("INSERT OR IGNORE INTO entity_sources(entity_id,record_id,relation,note,created_at) VALUES(?,?,?,?,?)",
                         (entity_id, record_id, relation, note, now))
            row = conn.execute("SELECT * FROM entity_sources WHERE entity_id=? AND record_id=? AND relation=?",
                               (entity_id, record_id, relation)).fetchone()
        return {**dict(row), "canon_write_allowed": False}

    def get_entity(self, entity_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM world_entities WHERE id=?", (entity_id,)).fetchone()
            if not row:
                return None
            sources = conn.execute("""SELECT es.relation,es.note,es.created_at,cr.id AS record_id,cr.filename,
                cr.sha256,cr.lifecycle_status,cr.evidence_status FROM entity_sources es
                JOIN content_records cr ON cr.id=es.record_id WHERE es.entity_id=? ORDER BY es.created_at""", (entity_id,)).fetchall()
        return {**dict(row), "sources": [dict(x) for x in sources], "canon_write_allowed": False}

    def review(self, record_id: str, action: str, note: str = "") -> dict[str, Any] | None:
        if action not in ALLOWED_REVIEW_ACTIONS:
            raise ValueError("审核操作不允许；正式档案 CANON 不可通过此接口写入")
        if len(note) > 4000:
            raise ValueError("审核备注不能超过4000个字符")
        transitions = {"KEEP_REVIEW": "REVIEW", "MARK_CONFLICT": "CONFLICT",
                       "MARK_RETIRED": "RETIRED", "MARK_STRUCTURED": "STRUCTURED"}
        now = utc_now()
        with self._connect() as conn:
            exists = conn.execute("SELECT id FROM content_records WHERE id=?", (record_id,)).fetchone()
            if not exists:
                return None
            conn.execute("UPDATE content_records SET lifecycle_status=?,review_note=?,updated_at=? WHERE id=?",
                         (transitions[action], note, now, record_id))
            conn.execute("INSERT INTO content_audit(record_id,action,note,created_at) VALUES(?,?,?,?)",
                         (record_id, action, note, now))
        return self.get_record(record_id)


    def link_entities(self, source_entity_id: str, target_entity_id: str,
                      relation: str, note: str = "") -> dict[str, Any]:
        allowed = {"RELATED_TO", "ALLY_OF", "ENEMY_OF", "MEMBER_OF", "LEADS",
                   "LOCATED_IN", "PARTICIPATES_IN", "CAUSES", "FOLLOWS", "PARENT_OF",
                   "MASTER_OF", "DISCIPLE_OF", "BLOOD_RELATED", "DAO_COMPANION_OF",
                   "FOUNDED_BY", "INHERITS_FROM", "SPLIT_FROM", "MERGED_INTO", "SUCCEEDED_BY", "COLLAPSED_INTO"}
        relation = relation.strip().upper()
        if relation not in allowed:
            raise ValueError("实体关系类型不在允许范围内")
        if source_entity_id == target_entity_id:
            raise ValueError("实体不能与自身建立关系")
        if len(note) > 2000:
            raise ValueError("关系说明不能超过2000个字符")
        now = utc_now()
        with self._connect() as conn:
            entity_rows = {}
            for entity_id in (source_entity_id, target_entity_id):
                entity_rows[entity_id] = conn.execute(
                    "SELECT entity_type FROM world_entities WHERE id=?", (entity_id,)
                ).fetchone()
                if not entity_rows[entity_id]:
                    raise LookupError("关系中的世界实体不存在")
            character_relations = {"MASTER_OF", "DISCIPLE_OF", "BLOOD_RELATED", "DAO_COMPANION_OF"}
            if relation in character_relations and any(
                row["entity_type"] != "CHARACTER" for row in entity_rows.values()
            ):
                raise ValueError("师承、血缘和道侣关系只能连接人物实体")
            faction_relations = {"INHERITS_FROM", "SPLIT_FROM", "MERGED_INTO", "SUCCEEDED_BY", "COLLAPSED_INTO"}
            if relation in faction_relations and any(
                row["entity_type"] not in {"FACTION", "CIVILIZATION"} for row in entity_rows.values()
            ):
                raise ValueError("宗门沿革关系只能连接势力或文明实体")
            if relation == "FOUNDED_BY" and (
                entity_rows[source_entity_id]["entity_type"] not in {"FACTION", "CIVILIZATION"}
                or entity_rows[target_entity_id]["entity_type"] != "CHARACTER"
            ):
                raise ValueError("创立者关系要求起点为势力或文明，终点为人物")
            conn.execute("INSERT OR IGNORE INTO world_entity_relations VALUES(?,?,?,?,?)",
                         (source_entity_id, target_entity_id, relation, note, now))
            row = conn.execute("""SELECT r.*,s.name AS source_name,t.name AS target_name
                FROM world_entity_relations r JOIN world_entities s ON s.id=r.source_entity_id
                JOIN world_entities t ON t.id=r.target_entity_id
                WHERE r.source_entity_id=? AND r.target_entity_id=? AND r.relation=?""",
                (source_entity_id, target_entity_id, relation)).fetchone()
        return {**dict(row), "canon_write_allowed": False}

    def list_world_graph(self, limit: int = 200) -> dict[str, Any]:
        """返回可视化所需的实体节点与关系边；不提升资料审核状态。"""
        limit = max(1, min(limit, 500))
        with self._connect() as conn:
            nodes = conn.execute(
                "SELECT id,entity_type,name,description,lifecycle_status FROM world_entities ORDER BY entity_type,name LIMIT ?",
                (limit,),
            ).fetchall()
            node_ids = [row["id"] for row in nodes]
            if not node_ids:
                edges = []
            else:
                placeholders = ",".join("?" for _ in node_ids)
                edges = conn.execute(
                    f"""SELECT r.source_entity_id,r.target_entity_id,r.relation,r.note,
                    s.name AS source_name,t.name AS target_name
                    FROM world_entity_relations r
                    JOIN world_entities s ON s.id=r.source_entity_id
                    JOIN world_entities t ON t.id=r.target_entity_id
                    WHERE r.source_entity_id IN ({placeholders}) OR r.target_entity_id IN ({placeholders})
                    ORDER BY r.created_at""",
                    (*node_ids, *node_ids),
                ).fetchall()
        return {
            "nodes": [dict(row) for row in nodes],
            "edges": [dict(row) for row in edges],
            "node_count": len(nodes),
            "edge_count": len(edges),
            "truncated": len(nodes) >= limit,
            "canon_write_allowed": False,
        }

    def list_entity_relations(self, entity_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if not conn.execute("SELECT 1 FROM world_entities WHERE id=?", (entity_id,)).fetchone():
                raise LookupError("世界实体不存在")
            rows = conn.execute("""SELECT r.*,s.name AS source_name,t.name AS target_name
                FROM world_entity_relations r JOIN world_entities s ON s.id=r.source_entity_id
                JOIN world_entities t ON t.id=r.target_entity_id
                WHERE r.source_entity_id=? OR r.target_entity_id=? ORDER BY r.created_at""",
                (entity_id, entity_id)).fetchall()
        return [{**dict(row), "canon_write_allowed": False} for row in rows]

    def create_era(self, era_code: str, era_name: str, order_index: int,
                   description: str = "") -> dict[str, Any]:
        code = era_code.strip().upper()
        name = era_name.strip()
        if not code or len(code) > 32 or not name or len(name) > 120:
            raise ValueError("纪元编号或名称无效")
        if order_index < 0 or order_index > 1_000_000:
            raise ValueError("纪元顺序必须在0至1000000之间")
        now = utc_now()
        with self._connect() as conn:
            try:
                conn.execute("""INSERT INTO world_eras(era_code,era_name,order_index,description,created_at,updated_at)
                    VALUES(?,?,?,?,?,?)""", (code, name, order_index, description[:4000], now, now))
            except sqlite3.IntegrityError as exc:
                raise ValueError("纪元编号、名称或顺序已存在") from exc
            row = conn.execute("SELECT * FROM world_eras WHERE era_code=?", (code,)).fetchone()
        return {**dict(row), "canon_write_allowed": False}

    def list_eras(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM world_eras ORDER BY order_index,era_code").fetchall()
        return [{**dict(row), "canon_write_allowed": False} for row in rows]

    def set_event_date(self, entity_id: str, event_date: str,
                       date_precision: str = "UNKNOWN", location_entity_id: str = "",
                       era_code: str = "", year_in_era: int | None = None,
                       day_in_year: int | None = None) -> dict[str, Any]:
        precisions = {"EXACT", "YEAR", "ERA", "RELATIVE", "UNKNOWN"}
        if date_precision not in precisions:
            raise ValueError("事件时间精度不合法")
        if not event_date.strip() or len(event_date) > 120:
            raise ValueError("事件时间标记不能为空且不能超过120字")
        if year_in_era is not None and not 0 <= year_in_era <= 1_000_000_000:
            raise ValueError("纪元内年份必须在0至1000000000之间")
        if day_in_year is not None and not 0 <= day_in_year <= 10_000_000:
            raise ValueError("纪元内日序必须在0至10000000之间")
        if (year_in_era is not None or day_in_year is not None) and not era_code:
            raise ValueError("填写纪元内年份或日序时，必须指定已登记的纪元")
        now = utc_now()
        with self._connect() as conn:
            entity = conn.execute("SELECT entity_type FROM world_entities WHERE id=?", (entity_id,)).fetchone()
            if not entity:
                raise LookupError("世界实体不存在")
            if entity["entity_type"] != "EVENT":
                raise ValueError("只有事件类型实体可以加入事件时间线")
            if location_entity_id and not conn.execute("SELECT 1 FROM world_entities WHERE id=? AND entity_type='LOCATION'", (location_entity_id,)).fetchone():
                raise LookupError("事件地点不存在或不是地点实体")
            if era_code and not conn.execute("SELECT 1 FROM world_eras WHERE era_code=?", (era_code.upper(),)).fetchone():
                raise LookupError("指定纪元尚未登记")
            era_code = era_code.upper()
            conn.execute("""INSERT INTO world_event_timeline
                (entity_id,event_date,date_precision,location_entity_id,era_code,year_in_era,day_in_year,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(entity_id) DO UPDATE SET event_date=excluded.event_date,
                date_precision=excluded.date_precision,location_entity_id=excluded.location_entity_id,
                era_code=excluded.era_code,year_in_era=excluded.year_in_era,day_in_year=excluded.day_in_year,
                updated_at=excluded.updated_at""",
                (entity_id, event_date.strip(), date_precision, location_entity_id, era_code,
                 year_in_era, day_in_year, now, now))
            row = conn.execute("""SELECT e.id AS entity_id,e.name,e.description,t.event_date,t.date_precision,
                t.location_entity_id,l.name AS location_name,t.era_code,r.era_name,r.order_index AS era_order,
                t.year_in_era,t.day_in_year,t.created_at,t.updated_at
                FROM world_event_timeline t JOIN world_entities e ON e.id=t.entity_id
                LEFT JOIN world_entities l ON l.id=t.location_entity_id
                LEFT JOIN world_eras r ON r.era_code=t.era_code WHERE t.entity_id=?""", (entity_id,)).fetchone()
        return {**dict(row), "canon_write_allowed": False}

    def add_event_participant(self, event_entity_id: str, participant_entity_id: str,
                              role: str, note: str = "") -> dict[str, Any]:
        allowed_roles = {"主导者", "参与者", "协助者", "对立方", "受影响者", "见证者"}
        role = role.strip()
        if role not in allowed_roles:
            raise ValueError("事件参与角色不在允许范围内")
        if event_entity_id == participant_entity_id:
            raise ValueError("事件不能作为自身参与者")
        if len(note) > 2000:
            raise ValueError("参与说明不能超过2000个字符")
        now = utc_now()
        with self._connect() as conn:
            event = conn.execute("SELECT entity_type FROM world_entities WHERE id=?", (event_entity_id,)).fetchone()
            participant = conn.execute("SELECT entity_type FROM world_entities WHERE id=?", (participant_entity_id,)).fetchone()
            if not event or event["entity_type"] != "EVENT":
                raise LookupError("事件实体不存在或类型不正确")
            if not participant:
                raise LookupError("参与者实体不存在")
            conn.execute("INSERT OR IGNORE INTO world_event_participants VALUES(?,?,?,?,?)",
                         (event_entity_id, participant_entity_id, role, note, now))
            row = conn.execute("""SELECT p.*,e.name AS event_name,x.name AS participant_name,
                x.entity_type AS participant_type FROM world_event_participants p
                JOIN world_entities e ON e.id=p.event_entity_id
                JOIN world_entities x ON x.id=p.participant_entity_id
                WHERE p.event_entity_id=? AND p.participant_entity_id=? AND p.role=?""",
                (event_entity_id, participant_entity_id, role)).fetchone()
        return {**dict(row), "canon_write_allowed": False}

    def list_event_participants(self, event_entity_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            event = conn.execute("SELECT entity_type FROM world_entities WHERE id=?", (event_entity_id,)).fetchone()
            if not event or event["entity_type"] != "EVENT":
                raise LookupError("事件实体不存在或类型不正确")
            rows = conn.execute("""SELECT p.*,x.name AS participant_name,x.entity_type AS participant_type
                FROM world_event_participants p JOIN world_entities x ON x.id=p.participant_entity_id
                WHERE p.event_entity_id=? ORDER BY p.created_at,p.role""", (event_entity_id,)).fetchall()
        return [{**dict(row), "canon_write_allowed": False} for row in rows]

    CULTIVATION_REALMS = ("炼气", "筑基", "金丹", "元婴", "化神", "炼虚", "合体", "大乘", "渡劫", "真仙", "金仙", "太乙金仙", "大罗金仙", "道祖")

    def add_cultivation_record(self, character_entity_id: str, realm: str, substage: str = "",
                               detail: str = "", era_code: str = "", year_in_era: int | None = None,
                               note: str = "", source_record_id: str = "") -> dict[str, Any]:
        realm = realm.strip()
        if realm not in self.CULTIVATION_REALMS:
            raise ValueError("修为境界不在《星海玄界》已登记的境界序列中")
        if len(substage) > 80 or len(detail) > 500 or len(note) > 2000:
            raise ValueError("修为阶段、详情或备注长度超出限制")
        if year_in_era is not None and (year_in_era < 0 or year_in_era > 1_000_000_000):
            raise ValueError("纪元内年份超出允许范围")
        if year_in_era is not None and not era_code:
            raise ValueError("填写纪元内年份时必须指定已登记纪元")
        now, record_id = utc_now(), str(uuid.uuid4())
        with self._connect() as conn:
            character = conn.execute("SELECT entity_type FROM world_entities WHERE id=?", (character_entity_id,)).fetchone()
            if not character or character["entity_type"] != "CHARACTER":
                raise LookupError("人物实体不存在或类型不正确")
            if era_code and not conn.execute("SELECT 1 FROM world_eras WHERE era_code=?", (era_code.upper(),)).fetchone():
                raise LookupError("指定纪元尚未登记")
            if source_record_id and not conn.execute("SELECT 1 FROM content_records WHERE id=?", (source_record_id,)).fetchone():
                raise LookupError("修为记录来源资料不存在")
            conn.execute("""INSERT INTO character_cultivation_history
                (id,character_entity_id,realm,substage,detail,era_code,year_in_era,note,source_record_id,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (record_id, character_entity_id, realm, substage.strip(), detail.strip(), era_code.upper(),
                 year_in_era, note.strip(), source_record_id or None, now))
            row = conn.execute("""SELECT h.*,c.name AS character_name,e.era_name,s.filename AS source_filename
                FROM character_cultivation_history h JOIN world_entities c ON c.id=h.character_entity_id
                LEFT JOIN world_eras e ON e.era_code=h.era_code
                LEFT JOIN content_records s ON s.id=h.source_record_id WHERE h.id=?""", (record_id,)).fetchone()
        return {**dict(row), "canon_write_allowed": False}

    def list_cultivation_history(self, character_entity_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            character = conn.execute("SELECT entity_type FROM world_entities WHERE id=?", (character_entity_id,)).fetchone()
            if not character or character["entity_type"] != "CHARACTER":
                raise LookupError("人物实体不存在或类型不正确")
            rows = conn.execute("""SELECT h.*,e.era_name,s.filename AS source_filename
                FROM character_cultivation_history h LEFT JOIN world_eras e ON e.era_code=h.era_code
                LEFT JOIN content_records s ON s.id=h.source_record_id
                WHERE h.character_entity_id=? ORDER BY CASE WHEN e.order_index IS NULL THEN 1 ELSE 0 END,
                e.order_index,h.year_in_era,h.created_at""", (character_entity_id,)).fetchall()
        return [{**dict(row), "canon_write_allowed": False} for row in rows]

    def add_character_affiliation(self, character_entity_id: str, organization_entity_id: str,
                                  role: str = "", start_era_code: str = "", start_year: int | None = None,
                                  end_era_code: str = "", end_year: int | None = None,
                                  note: str = "", source_record_id: str = "") -> dict[str, Any]:
        if len(role) > 120 or len(note) > 2000:
            raise ValueError("职务或备注长度超出限制")
        for year in (start_year, end_year):
            if year is not None and not 0 <= year <= 1_000_000_000:
                raise ValueError("纪元内年份超出允许范围")
        if start_year is not None and not start_era_code:
            raise ValueError("填写加入年份时必须指定起始纪元")
        if end_year is not None and not end_era_code:
            raise ValueError("填写离开年份时必须指定结束纪元")
        now, record_id = utc_now(), str(uuid.uuid4())
        with self._connect() as conn:
            character = conn.execute("SELECT entity_type FROM world_entities WHERE id=?", (character_entity_id,)).fetchone()
            organization = conn.execute("SELECT entity_type FROM world_entities WHERE id=?", (organization_entity_id,)).fetchone()
            if not character or character["entity_type"] != "CHARACTER":
                raise LookupError("人物实体不存在或类型不正确")
            if not organization or organization["entity_type"] not in {"FACTION", "CIVILIZATION"}:
                raise LookupError("所属对象必须是势力或文明实体")
            for code in (start_era_code, end_era_code):
                if code and not conn.execute("SELECT 1 FROM world_eras WHERE era_code=?", (code.upper(),)).fetchone():
                    raise LookupError("起始或结束纪元尚未登记")
            if source_record_id and not conn.execute("SELECT 1 FROM content_records WHERE id=?", (source_record_id,)).fetchone():
                raise LookupError("任职记录来源资料不存在")
            if start_era_code and end_era_code and start_year is not None and end_year is not None:
                a = conn.execute("SELECT order_index FROM world_eras WHERE era_code=?", (start_era_code.upper(),)).fetchone()[0]
                b = conn.execute("SELECT order_index FROM world_eras WHERE era_code=?", (end_era_code.upper(),)).fetchone()[0]
                if (b, end_year) < (a, start_year):
                    raise ValueError("离开时间不能早于加入时间")
            conn.execute("""INSERT INTO character_affiliation_history
                (id,character_entity_id,organization_entity_id,role,start_era_code,start_year,end_era_code,end_year,note,source_record_id,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (record_id, character_entity_id, organization_entity_id, role.strip(), start_era_code.upper(),
                 start_year, end_era_code.upper(), end_year, note.strip(), source_record_id or None, now))
            row = conn.execute("""SELECT h.*,c.name AS character_name,o.name AS organization_name,
                se.era_name AS start_era_name,ee.era_name AS end_era_name,s.filename AS source_filename
                FROM character_affiliation_history h JOIN world_entities c ON c.id=h.character_entity_id
                JOIN world_entities o ON o.id=h.organization_entity_id
                LEFT JOIN world_eras se ON se.era_code=h.start_era_code
                LEFT JOIN world_eras ee ON ee.era_code=h.end_era_code
                LEFT JOIN content_records s ON s.id=h.source_record_id WHERE h.id=?""", (record_id,)).fetchone()
        return {**dict(row), "canon_write_allowed": False}

    def list_character_affiliations(self, character_entity_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            character = conn.execute("SELECT entity_type FROM world_entities WHERE id=?", (character_entity_id,)).fetchone()
            if not character or character["entity_type"] != "CHARACTER":
                raise LookupError("人物实体不存在或类型不正确")
            rows = conn.execute("""SELECT h.*,o.name AS organization_name,se.era_name AS start_era_name,
                ee.era_name AS end_era_name,s.filename AS source_filename
                FROM character_affiliation_history h JOIN world_entities o ON o.id=h.organization_entity_id
                LEFT JOIN world_eras se ON se.era_code=h.start_era_code
                LEFT JOIN world_eras ee ON ee.era_code=h.end_era_code
                LEFT JOIN content_records s ON s.id=h.source_record_id
                WHERE h.character_entity_id=? ORDER BY CASE WHEN se.order_index IS NULL THEN 1 ELSE 0 END,
                se.order_index,h.start_year,h.created_at""", (character_entity_id,)).fetchall()
        return [{**dict(row), "canon_write_allowed": False} for row in rows]

    def get_character_biography_timeline(self, character_entity_id: str) -> dict[str, Any]:
        """合并人物修为、势力归属与参与事件，形成可追溯生平时间线。"""
        with self._connect() as conn:
            character = conn.execute(
                "SELECT id,name,description FROM world_entities WHERE id=? AND entity_type='CHARACTER'",
                (character_entity_id,),
            ).fetchone()
            if not character:
                raise LookupError("人物实体不存在或类型不正确")
            era_rows = conn.execute("SELECT era_code,era_name,order_index FROM world_eras").fetchall()
            event_rows = conn.execute("""SELECT e.id,e.name,e.description,t.event_date,t.date_precision,
                t.era_code,t.year_in_era,t.day_in_year,t.location_entity_id,l.name AS location_name,
                r.order_index AS era_order,p.role AS participant_role,p.note AS participant_note
                FROM world_event_participants p
                JOIN world_entities e ON e.id=p.event_entity_id
                LEFT JOIN world_event_timeline t ON t.entity_id=e.id
                LEFT JOIN world_entities l ON l.id=t.location_entity_id
                LEFT JOIN world_eras r ON r.era_code=t.era_code
                WHERE p.participant_entity_id=?""", (character_entity_id,)).fetchall()
        era_map = {row['era_code']: dict(row) for row in era_rows}
        entries: list[dict[str, Any]] = []
        for item in self.list_cultivation_history(character_entity_id):
            era = era_map.get(item.get('era_code'))
            entries.append({"kind": "CULTIVATION", "kind_name": "修为变化",
                "title": f"{item['realm']}{item.get('substage') or ''}",
                "detail": item.get('detail') or item.get('note') or "",
                "era_code": item.get('era_code', ''), "era_name": item.get('era_name', ''),
                "year_in_era": item.get('year_in_era'), "era_order": era['order_index'] if era else None,
                "source_filename": item.get('source_filename', ''), "record_id": item['id']})
        for item in self.list_character_affiliations(character_entity_id):
            era = era_map.get(item.get('start_era_code'))
            end = f"；至{item.get('end_era_name') or item.get('end_era_code')} {item.get('end_year') if item.get('end_year') is not None else ''}" if item.get('end_era_code') or item.get('end_year') is not None else "；仍在任或结束时间未记"
            entries.append({"kind": "AFFILIATION", "kind_name": "势力经历",
                "title": f"{item['organization_name']} · {item.get('role') or '身份未注明'}",
                "detail": (item.get('note') or '') + end,
                "era_code": item.get('start_era_code', ''), "era_name": item.get('start_era_name', ''),
                "year_in_era": item.get('start_year'), "era_order": era['order_index'] if era else None,
                "source_filename": item.get('source_filename', ''), "record_id": item['id']})
        for item in event_rows:
            entries.append({"kind": "EVENT", "kind_name": "参与事件",
                "title": item['name'], "detail": "；".join(x for x in [item['description'], f"参与身份：{item['participant_role']}", item['participant_note'], f"发生地点：{item['location_name']}" if item['location_name'] else ""] if x),
                "era_code": item['era_code'] or '', "era_name": era_map.get(item['era_code'], {}).get('era_name', ''),
                "year_in_era": item['year_in_era'], "era_order": item['era_order'],
                "event_date": item['event_date'] or '时间未登记', "date_precision": item['date_precision'] or 'UNKNOWN',
                "record_id": item['id']})
        entries.sort(key=lambda x: (x.get('era_order') is None, x.get('era_order') if x.get('era_order') is not None else 10**9,
                                    x.get('year_in_era') is None, x.get('year_in_era') if x.get('year_in_era') is not None else 10**9,
                                    x['kind'], x['title']))
        return {"character": dict(character), "items": entries, "count": len(entries),
                "canon_write_allowed": False,
                "note": "时间线仅汇总已登记的工作档案；未登记时间的条目置后，不代表正式设定或完整生平。"}

    def list_event_timeline(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("""SELECT e.id AS entity_id,e.name,e.description,t.event_date,t.date_precision,
                t.location_entity_id,l.name AS location_name,t.era_code,r.era_name,r.order_index AS era_order,
                t.year_in_era,t.day_in_year,t.created_at,t.updated_at
                FROM world_event_timeline t JOIN world_entities e ON e.id=t.entity_id
                LEFT JOIN world_entities l ON l.id=t.location_entity_id
                LEFT JOIN world_eras r ON r.era_code=t.era_code
                ORDER BY CASE WHEN r.order_index IS NULL THEN 1 ELSE 0 END,
                r.order_index,t.year_in_era,t.day_in_year,t.created_at""").fetchall()
        return [{**dict(row), "canon_write_allowed": False} for row in rows]
