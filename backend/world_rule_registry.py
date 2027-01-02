"""双体系规则注册表：只登记、校验和审核规则，不执行规则。"""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SYSTEMS = {"REAL", "XUANJIE", "HYBRID"}
LIFECYCLES = {"DRAFT", "REVIEW", "APPROVED", "PUBLISHED", "RETIRED"}
EVIDENCE = {"O-VERIFIED", "O-PARTIAL", "R-RESTORED", "C-CONFIRMED", "D-DESIGNED", "P-PENDING", "X-CONFLICT"}
REAL_CONSTANT_KEYS = {
    "physical_constants", "gravitational_constant", "speed_of_light",
    "planck_constant", "elementary_charge", "boltzmann_constant",
}


class RuleValidationError(ValueError):
    pass


class RuleConflictError(RuntimeError):
    pass


class RuleNotFoundError(LookupError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_object(value: Any, field: str) -> str:
    if not isinstance(value, dict):
        raise RuleValidationError(f"{field}必须是JSON对象")
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise RuleValidationError(f"{field}包含不可序列化或非有限数值") from exc
    if len(encoded.encode("utf-8")) > 65536:
        raise RuleValidationError(f"{field}超过64KiB限制")
    return encoded


def _contains_real_constant_write(value: Any) -> bool:
    if isinstance(value, dict):
        for key, child in value.items():
            if str(key).lower() in REAL_CONSTANT_KEYS and child not in (None, False, "", [], {}):
                return True
            if key in {"writes_real_constants", "mutates_real_physics"} and child is True:
                return True
            if _contains_real_constant_write(child):
                return True
    elif isinstance(value, list):
        return any(_contains_real_constant_write(item) for item in value)
    return False


class WorldRuleStore:
    """持久化 REAL/XUANJIE/HYBRID 规则元数据与审核历史；无规则执行接口。"""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connect(self):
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
                CREATE TABLE IF NOT EXISTS world_rule_registry (
                    rule_id TEXT PRIMARY KEY,
                    rule_code TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    system TEXT NOT NULL CHECK(system IN ('REAL','XUANJIE','HYBRID')),
                    category TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    priority INTEGER NOT NULL CHECK(priority BETWEEN 0 AND 1000),
                    scope_json TEXT NOT NULL,
                    parameters_json TEXT NOT NULL,
                    cost_json TEXT NOT NULL,
                    effect_json TEXT NOT NULL,
                    bridge_json TEXT,
                    source_reference TEXT NOT NULL DEFAULT '',
                    evidence_status TEXT NOT NULL,
                    lifecycle_status TEXT NOT NULL CHECK(lifecycle_status IN
                        ('DRAFT','REVIEW','APPROVED','PUBLISHED','RETIRED')),
                    version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
                    created_by TEXT NOT NULL,
                    reviewed_by TEXT NOT NULL DEFAULT '',
                    review_note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_world_rules_system_status
                    ON world_rule_registry(system,lifecycle_status,category);
                CREATE TABLE IF NOT EXISTS world_rule_audit (
                    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    rule_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(rule_id) REFERENCES world_rule_registry(rule_id)
                );
                CREATE INDEX IF NOT EXISTS idx_world_rule_audit_rule
                    ON world_rule_audit(rule_id,audit_id);
            """)

    @staticmethod
    def _public(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        for field in ("scope", "parameters", "cost", "effect"):
            item[field] = json.loads(item.pop(field + "_json"))
        bridge = item.pop("bridge_json")
        item["bridge"] = json.loads(bridge) if bridge else None
        item["execution_implemented"] = False
        return item

    def _validate(self, data: dict[str, Any]) -> dict[str, Any]:
        code = str(data.get("rule_code", "")).strip().upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9_.-]{2,63}", code):
            raise RuleValidationError("规则编号须为3至64位大写字母、数字、点、下划线或连字符")
        name = str(data.get("name", "")).strip()
        category = str(data.get("category", "")).strip().upper()
        system = str(data.get("system", "")).strip().upper()
        if not name or len(name) > 160:
            raise RuleValidationError("规则名称不能为空且不得超过160字符")
        if not category or len(category) > 64 or not re.fullmatch(r"[A-Z][A-Z0-9_.-]*", category):
            raise RuleValidationError("规则类别须使用大写英文标识")
        if system not in SYSTEMS:
            raise RuleValidationError("规则体系必须是REAL、XUANJIE或HYBRID")
        priority = data.get("priority", 100)
        if isinstance(priority, bool) or not isinstance(priority, int) or not 0 <= priority <= 1000:
            raise RuleValidationError("规则优先级必须是0至1000的整数")
        evidence = str(data.get("evidence_status", "P-PENDING")).strip().upper()
        if evidence not in EVIDENCE:
            raise RuleValidationError("证据状态不在允许范围内")
        scope = _json_object(data.get("scope", {}), "scope")
        parameters = _json_object(data.get("parameters", {}), "parameters")
        cost = _json_object(data.get("cost", {}), "cost")
        effect = _json_object(data.get("effect", {}), "effect")
        bridge_data = data.get("bridge")
        bridge = None
        effect_obj = json.loads(effect)
        if system == "HYBRID":
            if not isinstance(bridge_data, dict):
                raise RuleValidationError("HYBRID规则必须声明bridge映射")
            source_system = bridge_data.get("source_system")
            target_system = bridge_data.get("target_system")
            if {source_system, target_system} != {"REAL", "XUANJIE"}:
                raise RuleValidationError("HYBRID桥接必须明确声明REAL与XUANJIE两个方向端点")
            if not str(bridge_data.get("mapping", "")).strip():
                raise RuleValidationError("HYBRID桥接必须提供非空mapping说明")
            if _contains_real_constant_write(bridge_data) or _contains_real_constant_write(effect_obj):
                raise RuleValidationError("桥接规则不得修改真实物理常数或声明改写真实物理")
            bridge = _json_object(bridge_data, "bridge")
        elif bridge_data is not None:
            raise RuleValidationError("只有HYBRID规则可以声明bridge映射")
        if system == "REAL" and _contains_real_constant_write(effect_obj):
            raise RuleValidationError("REAL规则不得通过规则效果改写基础物理常数")
        description = str(data.get("description", "")).strip()
        if len(description) > 8000:
            raise RuleValidationError("规则说明不得超过8000字符")
        source_reference = str(data.get("source_reference", "")).strip()
        if len(source_reference) > 2048:
            raise RuleValidationError("来源引用不得超过2048字符")
        return {
            "rule_code": code, "name": name, "system": system, "category": category,
            "description": description, "priority": priority, "scope_json": scope,
            "parameters_json": parameters, "cost_json": cost, "effect_json": effect,
            "bridge_json": bridge, "source_reference": source_reference,
            "evidence_status": evidence,
        }

    def create_rule(self, data: dict[str, Any], actor: str = "SYSTEM") -> dict[str, Any]:
        clean = self._validate(data)
        now = _now()
        rule_id = "RULE-" + uuid.uuid4().hex
        try:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("""
                    INSERT INTO world_rule_registry(
                        rule_id,rule_code,name,system,category,description,priority,
                        scope_json,parameters_json,cost_json,effect_json,bridge_json,
                        source_reference,evidence_status,lifecycle_status,created_by,
                        created_at,updated_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'DRAFT',?,?,?)
                """, (
                    rule_id, clean["rule_code"], clean["name"], clean["system"], clean["category"],
                    clean["description"], clean["priority"], clean["scope_json"],
                    clean["parameters_json"], clean["cost_json"], clean["effect_json"],
                    clean["bridge_json"], clean["source_reference"], clean["evidence_status"],
                    actor[:128], now, now,
                ))
                conn.execute(
                    "INSERT INTO world_rule_audit(rule_id,action,actor,note,created_at) VALUES(?,?,?,?,?)",
                    (rule_id, "CREATE_DRAFT", actor[:128], "规则进入草稿区；尚未执行或发布。", now),
                )
                conn.commit()
        except sqlite3.IntegrityError as exc:
            if "rule_code" in str(exc).lower() or "unique" in str(exc).lower():
                raise RuleConflictError("规则编号已存在") from exc
            raise
        item = self.get_rule(rule_id)
        item["conflicts"] = self.find_conflicts(rule_id)
        return item

    def get_rule(self, rule_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM world_rule_registry WHERE rule_id=?", (rule_id,)).fetchone()
        return self._public(row) if row else None

    def list_rules(self, system: str | None = None, lifecycle_status: str | None = None,
                   category: str | None = None, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        if not 1 <= limit <= 200 or offset < 0:
            raise RuleValidationError("分页参数无效")
        clauses, params = [], []
        if system:
            system = system.upper()
            if system not in SYSTEMS:
                raise RuleValidationError("规则体系筛选值无效")
            clauses.append("system=?")
            params.append(system)
        if lifecycle_status:
            lifecycle_status = lifecycle_status.upper()
            if lifecycle_status not in LIFECYCLES:
                raise RuleValidationError("规则状态筛选值无效")
            clauses.append("lifecycle_status=?")
            params.append(lifecycle_status)
        if category:
            clauses.append("category=?")
            params.append(category.upper())
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM world_rule_registry" + where, params).fetchone()[0]
            rows = conn.execute(
                "SELECT * FROM world_rule_registry" + where + " ORDER BY priority,rule_code LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        return {"items": [self._public(row) for row in rows], "total": total,
                "limit": limit, "offset": offset, "has_more": offset + len(rows) < total,
                "execution_implemented": False}

    def find_conflicts(self, rule_id: str) -> list[dict[str, Any]]:
        rule = self.get_rule(rule_id)
        if not rule:
            raise RuleNotFoundError("规则不存在")
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT rule_id,rule_code,name,system,category,priority,lifecycle_status
                FROM world_rule_registry
                WHERE rule_id<>? AND system=? AND category=? AND scope_json=?
                  AND priority=? AND lifecycle_status<>'RETIRED'
                ORDER BY rule_code
            """, (rule_id, rule["system"], rule["category"],
                  json.dumps(rule["scope"], ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                  rule["priority"])).fetchall()
        return [dict(row) for row in rows]

    def transition(self, rule_id: str, action: str, actor: str = "ADMIN", note: str = "") -> dict[str, Any]:
        action = action.strip().upper()
        transitions = {
            ("DRAFT", "SUBMIT"): "REVIEW",
            ("REVIEW", "APPROVE"): "APPROVED",
            ("REVIEW", "REJECT"): "DRAFT",
            ("APPROVED", "PUBLISH"): "PUBLISHED",
            ("DRAFT", "RETIRE"): "RETIRED",
            ("REVIEW", "RETIRE"): "RETIRED",
            ("APPROVED", "RETIRE"): "RETIRED",
            ("PUBLISHED", "RETIRE"): "RETIRED",
        }
        now = _now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM world_rule_registry WHERE rule_id=?", (rule_id,)).fetchone()
            if not row:
                raise RuleNotFoundError("规则不存在")
            current = row["lifecycle_status"]
            next_status = transitions.get((current, action))
            if not next_status:
                raise RuleValidationError(f"不允许执行状态转换：{current} -> {action}")
            if action == "PUBLISH":
                if not row["source_reference"].strip():
                    raise RuleValidationError("发布前必须补充可追溯的来源或设计依据")
                conflicts = conn.execute("""
                    SELECT rule_code FROM world_rule_registry
                    WHERE rule_id<>? AND system=? AND category=? AND scope_json=?
                      AND priority=? AND lifecycle_status IN ('APPROVED','PUBLISHED')
                    ORDER BY rule_code
                """, (rule_id, row["system"], row["category"], row["scope_json"], row["priority"])).fetchall()
                if conflicts:
                    raise RuleConflictError("存在同体系、同类别、同作用范围及同优先级规则冲突：" +
                                             "、".join(item["rule_code"] for item in conflicts))
            conn.execute("""
                UPDATE world_rule_registry
                SET lifecycle_status=?,version=version+1,
                    reviewed_by=CASE WHEN ? IN ('APPROVE','REJECT','PUBLISH') THEN ? ELSE reviewed_by END,
                    review_note=?,updated_at=?
                WHERE rule_id=?
            """, (next_status, action, actor[:128], note[:4000], now, rule_id))
            conn.execute(
                "INSERT INTO world_rule_audit(rule_id,action,actor,note,created_at) VALUES(?,?,?,?,?)",
                (rule_id, action, actor[:128], note[:4000], now),
            )
            conn.commit()
        return self.get_rule(rule_id)

    def audit_history(self, rule_id: str, limit: int = 100) -> list[dict[str, Any]]:
        if not 1 <= limit <= 500:
            raise RuleValidationError("审计记录数量必须为1至500")
        if not self.get_rule(rule_id):
            raise RuleNotFoundError("规则不存在")
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT audit_id,rule_id,action,actor,note,created_at FROM world_rule_audit "
                "WHERE rule_id=? ORDER BY audit_id DESC LIMIT ?", (rule_id, limit)
            ).fetchall()
        return [dict(row) for row in rows]
