"""可重复生成的隔离测试宇宙；只写入测试实体，不写入正式设定档案。"""
from __future__ import annotations

import hashlib
from typing import Any

from content_ingest import ContentStore
from world_event_engine import WorldEventStore


def _fixture_id(world_id: str, key: str) -> str:
    return hashlib.sha256((world_id + ":" + key).encode("utf-8")).hexdigest()[:24]


def seed_test_universe(
    world_id: str,
    content_store: ContentStore,
    event_store: WorldEventStore,
) -> dict[str, Any]:
    world_id = world_id.strip()
    if not world_id.startswith("XH-TEST-") or len(world_id) > 128:
        raise ValueError("测试世界编号必须以XH-TEST-开头，且不超过128个字符")

    specs = [
        ("galaxy", "LOCATION", "测试星系", "GALAXY", None, 0.0, 0.0, 0.0, 2.2, "#9abaff", 0.0, "隔离测试星系"),
        ("star", "LOCATION", "测试恒星", "STAR", "galaxy", 0.0, 0.0, 0.0, 0.72, "#ffd58a", 0.0, "测试恒星"),
        ("planet-a", "LOCATION", "测试行星甲", "PLANET", "star", 2.8, 0.0, 0.0, 0.24, "#69d8ff", 0.9, "测试宜居行星"),
        ("planet-b", "LOCATION", "测试行星乙", "PLANET", "star", 4.4, 0.0, 0.0, 0.19, "#75e6b1", 1.4, "测试外侧行星"),
        ("city", "LOCATION", "测试主城", "CITY", "planet-a", 0.0, 0.24, 0.0, 0.07, "#e7c7a1", 0.0, "测试行星上的城市"),
        ("sect", "FACTION", "测试星海宗门", "SECT", "city", 0.0, 0.31, 0.0, 0.055, "#bd8cff", 0.0, "隔离测试宗门"),
        ("race-a", "CIVILIZATION", "测试人族", "RACE", "planet-a", 0.0, 0.0, 0.0, 0.0, "#8fc7ff", 0.0, "测试种族数据"),
        ("race-b", "CIVILIZATION", "测试灵族", "RACE", "planet-b", 0.0, 0.0, 0.0, 0.0, "#9fe6c2", 0.0, "测试种族数据"),
    ]
    for index in range(1, 11):
        specs.append((
            "character-" + str(index), "CHARACTER", "测试人物" + str(index).zfill(2),
            "CHARACTER", "sect" if index <= 6 else ("race-a" if index <= 8 else "race-b"),
            float((index - 1) % 5) * 0.035, 0.34 + float(index % 3) * 0.018,
            float(index % 2) * 0.03, 0.018, "#d7e5ff", 0.0,
            "仅用于测试模拟的人物档案，不属于正式剧情人物",
        ))

    entities: dict[str, dict[str, Any]] = {}
    for key, entity_type, label, kind, parent_key, x, y, z, radius, color, orbit, description in specs:
        fixture_key = _fixture_id(world_id, key)
        name = f"{world_id}::{label}"
        entity = content_store.create_entity(entity_type, name, description)
        entity_id = entity["id"]
        entities[key] = {
            "id": entity_id,
            "fixture_key": fixture_key,
            "name": label,
            "entity_type": entity_type,
            "kind": kind,
            "parent_key": parent_key,
            "position": {"x": x, "y": y, "z": z},
            "radius": radius,
            "color": color,
            "orbit_radius": x if kind == "PLANET" else 0.0,
            "orbital_period": orbit,
            "description": description,
        }

    relations = []
    for key, entity in entities.items():
        parent_key = entity["parent_key"]
        if parent_key:
            parent = entities[parent_key]
            relation = "LOCATED_IN" if entity["entity_type"] in {"LOCATION", "CIVILIZATION"} else "MEMBER_OF"
            if key in {"planet-a", "planet-b"}:
                relation = "LOCATED_IN"
            if key == "sect":
                relation = "LOCATED_IN"
            if key.startswith("character-"):
                relation = "MEMBER_OF" if parent_key == "sect" else "RELATED_TO"
            content_store.link_entities(entity["id"], parent["id"], relation, "自动生成的隔离测试关系")
            relations.append({"source_id": entity["id"], "target_id": parent["id"], "relation": relation})

    for key, entity in entities.items():
        state = {
            "fixture": True,
            "fixture_world_id": world_id,
            "fixture_key": entity["fixture_key"],
            "name": entity["name"],
            "kind": entity["kind"],
            "entity_type": entity["entity_type"],
            "parent_id": entities[entity["parent_key"]]["id"] if entity["parent_key"] else None,
            "position": entity["position"],
            "radius": entity["radius"],
            "color": entity["color"],
            "orbit_radius": entity["orbit_radius"],
            "orbital_period": entity["orbital_period"],
            "description": entity["description"],
            "resources": {"灵石": 1000, "灵气": 500} if key == "sect" else {},
        }
        event = event_store.submit_event(
            world_id=world_id,
            entity_id=entity["id"],
            event_type="STATE_PATCH",
            payload={"patch": state},
            idempotency_key="fixture-seed-v1-" + entity["fixture_key"],
            expected_state_version=0,
        )
        result = event_store.execute_event(event["event_id"])
        if result.get("status") != "SUCCEEDED":
            current = event_store.get_entity_state(world_id, entity["id"])
            if not current.get("exists"):
                raise RuntimeError("测试实体状态初始化失败：" + key)

    return {
        "world_id": world_id,
        "fixture_version": 1,
        "isolated": True,
        "canon_write_allowed": False,
        "entity_count": len(entities),
        "relation_count": len(relations),
        "entities": [
            {
                "id": entity["id"],
                "fixture_key": entity["fixture_key"],
                "name": entity["name"],
                "entity_type": entity["entity_type"],
                "kind": entity["kind"],
                "parent_id": entities[entity["parent_key"]]["id"] if entity["parent_key"] else None,
                "position": entity["position"],
                "radius": entity["radius"],
                "color": entity["color"],
                "orbit_radius": entity["orbit_radius"],
                "orbital_period": entity["orbital_period"],
                "description": entity["description"],
            }
            for entity in entities.values()
        ],
        "relations": relations,
    }


def get_test_universe(
    world_id: str,
    content_store: ContentStore,
    event_store: WorldEventStore,
) -> dict[str, Any]:
    world_id = world_id.strip()
    if not world_id.startswith("XH-TEST-") or len(world_id) > 128:
        raise ValueError("测试世界编号无效")
    items = []
    prefix = world_id + "::"
    with content_store._connect() as conn:
        entity_rows = conn.execute(
            "SELECT * FROM world_entities WHERE substr(name,1,?)=? ORDER BY name",
            (len(prefix), prefix),
        ).fetchall()
    for row in entity_rows:
        entity = dict(row)
        if entity.get("lifecycle_status") == "RETIRED":
            continue
        state_result = event_store.get_entity_state(world_id, entity["id"])
        if not state_result.get("exists"):
            continue
        state = state_result["state"]
        items.append({
            "entityId": entity["id"],
            "name": state.get("name", entity["name"].split("::", 1)[-1]),
            "kind": state.get("kind", entity["entity_type"]),
            "entityType": entity["entity_type"],
            "parentId": state.get("parent_id"),
            "distance": float(state.get("orbit_radius", 0.0)),
            "size": float(state.get("radius", 0.05)),
            "color": state.get("color", "#9abaff"),
            "orbit": max(0.0, float(state.get("orbital_period", 0.0))),
            "phase": (int(state.get("fixture_key", "0")[:6], 16) % 628) / 100.0,
            "position": state.get("position", {"x": 0, "y": 0, "z": 0}),
            "description": state.get("description", entity["description"]),
            "state": state,
            "stateVersion": state_result["state_version"],
        })
    order = {"GALAXY": 0, "STAR": 1, "PLANET": 2, "CITY": 3, "SECT": 4, "RACE": 5, "CHARACTER": 6}
    items.sort(key=lambda item: (order.get(item["kind"], 99), item["name"]))
    return {
        "world_id": world_id,
        "fixture_version": 1,
        "isolated": True,
        "canon_write_allowed": False,
        "entity_count": len(items),
        "entities": items,
    }
