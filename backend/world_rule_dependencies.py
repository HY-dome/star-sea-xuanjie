"""规则依赖图与版本约束：只做治理校验和确定性排序，不执行规则。"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any


class RuleDependencyError(ValueError):
    pass


class RuleDependencyConflict(RuntimeError):
    pass


class RuleDependencyStore:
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

    def _initialize(self):
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS world_rule_dependencies (
                    rule_id TEXT NOT NULL,
                    depends_on_rule_id TEXT NOT NULL,
                    min_version INTEGER NOT NULL DEFAULT 1 CHECK(min_version >= 1),
                    max_version INTEGER CHECK(max_version IS NULL OR max_version >= min_version),
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(rule_id, depends_on_rule_id),
                    CHECK(rule_id <> depends_on_rule_id),
                    FOREIGN KEY(rule_id) REFERENCES world_rule_registry(rule_id),
                    FOREIGN KEY(depends_on_rule_id) REFERENCES world_rule_registry(rule_id)
                );
                CREATE INDEX IF NOT EXISTS idx_world_rule_dependencies_target
                    ON world_rule_dependencies(depends_on_rule_id);
            """)

    def _rules(self, conn):
        return {
            row["rule_id"]: dict(row)
            for row in conn.execute(
                "SELECT rule_id,rule_code,system,version,lifecycle_status FROM world_rule_registry"
            ).fetchall()
        }

    def _edges(self, conn):
        return [
            dict(row) for row in conn.execute(
                "SELECT rule_id,depends_on_rule_id,min_version,max_version "
                "FROM world_rule_dependencies ORDER BY rule_id,depends_on_rule_id"
            ).fetchall()
        ]

    @staticmethod
    def _cycle_path(graph: dict[str, list[str]]) -> list[str] | None:
        visiting, visited, stack = set(), set(), []
        def visit(node):
            if node in visiting:
                start = stack.index(node)
                return stack[start:] + [node]
            if node in visited:
                return None
            visiting.add(node)
            stack.append(node)
            for target in graph.get(node, []):
                found = visit(target)
                if found:
                    return found
            stack.pop()
            visiting.remove(node)
            visited.add(node)
            return None
        for node in sorted(graph):
            found = visit(node)
            if found:
                return found
        return None

    def add_dependency(self, rule_id: str, depends_on_rule_id: str,
                       min_version: int = 1, max_version: int | None = None) -> dict[str, Any]:
        if not isinstance(min_version, int) or isinstance(min_version, bool) or min_version < 1:
            raise RuleDependencyError("最低依赖版本必须是大于等于1的整数")
        if max_version is not None and (
            not isinstance(max_version, int) or isinstance(max_version, bool) or max_version < min_version
        ):
            raise RuleDependencyError("最高依赖版本必须为空或不小于最低版本的整数")
        from datetime import datetime, timezone
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rules = self._rules(conn)
            source, target = rules.get(rule_id), rules.get(depends_on_rule_id)
            if not source or not target:
                raise RuleDependencyError("依赖规则或被依赖规则不存在")
            if rule_id == depends_on_rule_id:
                raise RuleDependencyError("规则不能依赖自身")
            if source["system"] != target["system"]:
                raise RuleDependencyError("规则依赖必须保持同一体系；跨体系关系只能通过HYBRID桥接契约表达")
            if target["lifecycle_status"] == "RETIRED":
                raise RuleDependencyError("不能依赖已退役规则")
            if target["version"] < min_version or (max_version is not None and target["version"] > max_version):
                raise RuleDependencyError("被依赖规则当前版本不满足声明的版本范围")
            edges = self._edges(conn)
            graph = {}
            for edge in edges:
                graph.setdefault(edge["rule_id"], []).append(edge["depends_on_rule_id"])
            graph.setdefault(rule_id, []).append(depends_on_rule_id)
            cycle = self._cycle_path(graph)
            if cycle:
                raise RuleDependencyConflict("检测到规则依赖循环：" + " -> ".join(cycle))
            try:
                conn.execute(
                    "INSERT INTO world_rule_dependencies(rule_id,depends_on_rule_id,min_version,max_version,created_at) "
                    "VALUES(?,?,?,?,?)",
                    (rule_id, depends_on_rule_id, min_version, max_version,
                     datetime.now(timezone.utc).isoformat()),
                )
                conn.commit()
            except sqlite3.IntegrityError as exc:
                if "UNIQUE" in str(exc).upper():
                    raise RuleDependencyConflict("该规则依赖关系已存在") from exc
                raise
        return self.list_dependencies(rule_id)

    def list_dependencies(self, rule_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            rules = self._rules(conn)
            if rule_id not in rules:
                raise RuleDependencyError("规则不存在")
            rows = conn.execute("""
                SELECT d.rule_id,d.depends_on_rule_id,d.min_version,d.max_version,
                       r.rule_code,r.system,r.version,r.lifecycle_status
                FROM world_rule_dependencies d
                JOIN world_rule_registry r ON r.rule_id=d.depends_on_rule_id
                WHERE d.rule_id=? ORDER BY r.rule_code
            """, (rule_id,)).fetchall()
        return {"rule_id": rule_id, "items": [dict(row) for row in rows],
                "dependency_execution_implemented": False}

    def resolve(self, rule_id: str, require_published: bool = False) -> dict[str, Any]:
        with self._connect() as conn:
            rules = self._rules(conn)
            if rule_id not in rules:
                raise RuleDependencyError("规则不存在")
            edges = self._edges(conn)
        graph: dict[str, list[dict[str, Any]]] = {}
        for edge in edges:
            graph.setdefault(edge["rule_id"], []).append(edge)
        issues, ordered, visited = [], [], set()
        def visit(current):
            if current in visited:
                return
            visited.add(current)
            for edge in sorted(graph.get(current, []), key=lambda x: rules[x["depends_on_rule_id"]]["rule_code"]):
                target_id = edge["depends_on_rule_id"]
                target = rules.get(target_id)
                if target is None:
                    issues.append({"type": "MISSING_REFERENCE", "rule_id": current, "dependency_id": target_id})
                    continue
                if target["system"] != rules[current]["system"]:
                    issues.append({"type": "SYSTEM_ISOLATION", "rule_id": current, "dependency_id": target_id})
                if target["version"] < edge["min_version"] or (
                    edge["max_version"] is not None and target["version"] > edge["max_version"]
                ):
                    issues.append({"type": "VERSION_INCOMPATIBLE", "rule_id": current,
                                   "dependency_id": target_id, "actual_version": target["version"],
                                   "min_version": edge["min_version"], "max_version": edge["max_version"]})
                if target["lifecycle_status"] == "RETIRED" or (
                    require_published and target["lifecycle_status"] != "PUBLISHED"
                ):
                    issues.append({"type": "LIFECYCLE_INCOMPATIBLE", "rule_id": current,
                                   "dependency_id": target_id, "lifecycle_status": target["lifecycle_status"]})
                visit(target_id)
                ordered.append(target_id)
        visit(rule_id)
        # 依赖项先于使用方；去重并保留拓扑顺序。
        sequence = []
        for item in ordered + [rule_id]:
            if item not in sequence:
                sequence.append(item)
        cycle = self._cycle_path({
            node: [edge["depends_on_rule_id"] for edge in graph.get(node, [])]
            for node in rules
        })
        if cycle:
            issues.append({"type": "DEPENDENCY_CYCLE", "path": cycle})
        return {
            "root_rule_id": rule_id,
            "ordered_rule_ids": sequence,
            "ordered_rule_codes": [rules[item]["rule_code"] for item in sequence],
            "issues": issues,
            "valid": not issues,
            "execution_implemented": False,
            "note": "本结果仅用于依赖完整性、版本兼容性和拓扑排序；不会执行规则或改变世界状态。",
        }
