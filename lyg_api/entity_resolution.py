"""实体消歧：候选发现、人工审核、合并执行。

设计原则：
    1. 只对"同类型、同概念"的实体提合并建议，跨类型绝不合并；
    2. 合并必须可回溯：合并前写入 entity_versions 快照与 audit_log；
    3. 关系与业务外键一并重定向，不留悬空引用；
    4. 被合并实体保留记录（status=superseded），不做物理删除。

置信判定：
    high   两个实体的标签归一后映射到同一词表概念（最强证据）
    medium 名称相似度达到阈值且类型一致，需人工确认
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from rdflib import RDF, Graph
from rdflib.namespace import SKOS

from .db import accepted_entity_condition, accepted_relationship_condition

BASE_DIR = Path(__file__).resolve().parent.parent
VOCAB_DIR = BASE_DIR / "ontology" / "vocab"

# 参与消歧的实体类型。
# 指标以 indicator_code 唯一，条款与观测值语义唯一，三者均不参与名称消歧。
RESOLVABLE_TYPES = (
    "lyg:Commodity",
    "lyg-policy:PolicyInstrument",
    "lyg:Region",
    "lyg-global:IntelligenceSource",
    "lyg:Organization",
)
SIMILARITY_THRESHOLD = 0.85

_LABEL_TO_CANONICAL: dict | None = None


def _now() -> str:
    """当前时间。"""
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def load_label_canonical() -> dict:
    """标签 -> 词表规范标识，作为"同概念"判定依据。"""
    global _LABEL_TO_CANONICAL
    if _LABEL_TO_CANONICAL is not None:
        return _LABEL_TO_CANONICAL

    from lyg_api.vocab_loader import load_all_concepts

    mapping: dict = {}
    for concept in load_all_concepts([
        "commodity.skos.ttl", "policy_instrument.skos.ttl",
        "indicator.skos.ttl", "region.skos.ttl",
    ]):
        slug = concept["slug"]
        for label in concept["pref_labels"]:
            mapping[label] = slug
        for label in concept["alt_labels"]:
            mapping.setdefault(label, slug)
    _LABEL_TO_CANONICAL = mapping
    return mapping


def _normalize(label: str | None) -> str:
    """去除空白与常见后缀，用于相似度比较。"""
    if not label:
        return ""
    cleaned = re.sub(r"\s+", "", label)
    cleaned = re.sub(r"(作物|制品|产品)$", "", cleaned)
    return cleaned


def _similarity(left: str, right: str) -> float:
    """名称相似度。"""
    if not left or not right:
        return 0.0
    return SequenceMatcher(None, _normalize(left), _normalize(right)).ratio()


def find_candidates(dsn: str, threshold: float = SIMILARITY_THRESHOLD) -> list[dict]:
    """扫描同类型实体，返回潜在重复对。"""
    canonical = load_label_canonical()
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""SELECT id, entity_type, pref_label, status, recorded_at
                   FROM entities e
                   WHERE e.entity_type = ANY(%s) AND e.status = 'active'
                     AND {accepted_entity_condition('e')}
                   ORDER BY e.entity_type, e.id""",
                (list(RESOLVABLE_TYPES),))
            rows = cur.fetchall()

    # 按类型分组
    groups: dict = {}
    for row in rows:
        groups.setdefault(row["entity_type"], []).append(row)

    candidates = []
    for entity_type, items in groups.items():
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                left, right = items[i], items[j]
                left_key = canonical.get(left["pref_label"] or "")
                right_key = canonical.get(right["pref_label"] or "")
                score = _similarity(left["pref_label"], right["pref_label"])

                if left_key and right_key and left_key == right_key:
                    confidence = "high"
                    reason = f"同属词表概念 {left_key}"
                elif score >= threshold:
                    confidence = "medium"
                    reason = f"名称相似度 {score:.2f}"
                else:
                    continue

                candidates.append({
                    "entity_type": entity_type,
                    "left": {"id": left["id"], "pref_label": left["pref_label"]},
                    "right": {"id": right["id"], "pref_label": right["pref_label"]},
                    "similarity": round(score, 3),
                    "confidence": confidence,
                    "reason": reason,
                    "suggested_primary": left["id"],
                })

    candidates.sort(key=lambda item: (item["confidence"] != "high", -item["similarity"]))
    return candidates


def merge_entities(dsn: str, primary_id: str, duplicate_ids: list[str],
                   reviewer: str = "manual") -> dict:
    """把重复实体合并到主实体，并重定向所有引用。"""
    if not duplicate_ids:
        raise ValueError("缺少待合并实体")
    if primary_id in duplicate_ids:
        raise ValueError("主实体不能同时作为待合并实体")

    stats = {"relationships_moved": 0, "relationships_dropped": 0,
             "observations_updated": 0, "entities_superseded": 0}

    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            ids = [primary_id] + duplicate_ids
            cur.execute(
                f"SELECT id, entity_type, pref_label, properties FROM entities e "
                f"WHERE e.id = ANY(%s) AND {accepted_entity_condition('e')}",
                (ids,))
            found = {row["id"]: row for row in cur.fetchall()}
            if primary_id not in found:
                raise ValueError("主实体不存在")
            primary_type = found[primary_id]["entity_type"]
            for duplicate_id in duplicate_ids:
                if duplicate_id not in found:
                    raise ValueError(f"待合并实体不存在: {duplicate_id}")
                if found[duplicate_id]["entity_type"] != primary_type:
                    raise ValueError("仅允许合并同类型实体")

            # 1. 快照（合并前）
            for duplicate_id in duplicate_ids:
                cur.execute(
                    """INSERT INTO entity_versions
                           (entity_id, version, snapshot, change_reason)
                       VALUES (%s, 1, %s, %s)""",
                    (duplicate_id,
                     json.dumps({"id": duplicate_id, "pref_label": found[duplicate_id]["pref_label"],
                                 "properties": found[duplicate_id]["properties"]},
                                ensure_ascii=False, default=str),
                     f"合并至 {primary_id}"))

            # 2. 关系重定向（源端与目标端）
            for duplicate_id in duplicate_ids:
                for column in ("source_id", "target_id"):
                    cur.execute(
                        f"SELECT id, rel_type, source_id, target_id FROM relationships "
                        f"WHERE {column} = %s", (duplicate_id,))
                    for relation in cur.fetchall():
                        new_source = primary_id if relation["source_id"] == duplicate_id else relation["source_id"]
                        new_target = primary_id if relation["target_id"] == duplicate_id else relation["target_id"]
                        if new_source == new_target:
                            cur.execute("DELETE FROM relationships WHERE id = %s", (relation["id"],))
                            stats["relationships_dropped"] += 1
                            continue
                        new_id = f"{new_source}--{relation['rel_type'].split(':')[-1]}--{new_target.rsplit('/', 1)[-1]}"
                        cur.execute(
                            """ INSERT INTO relationships (id, source_id, target_id, rel_type)
                                VALUES (%s, %s, %s, %s)
                                ON CONFLICT (id) DO NOTHING""",
                            (new_id, new_source, new_target, relation["rel_type"]))
                        if cur.rowcount:
                            stats["relationships_moved"] += 1
                        cur.execute("DELETE FROM relationships WHERE id = %s", (relation["id"],))

            # 3. 业务外键（观测值的品种与地区）
            for duplicate_id in duplicate_ids:
                cur.execute(
                    "UPDATE observations SET commodity_id = %s WHERE commodity_id = %s",
                    (primary_id, duplicate_id))
                stats["observations_updated"] += cur.rowcount
                cur.execute(
                    "UPDATE observations SET region_id = %s WHERE region_id = %s",
                    (primary_id, duplicate_id))

            # 4. 标记被合并实体
            for duplicate_id in duplicate_ids:
                merged_props = dict(found[duplicate_id]["properties"] or {})
                merged_props["merged_into"] = primary_id
                merged_props["merged_at"] = _now()
                cur.execute(
                    """UPDATE entities
                       SET status = 'superseded', properties = %s
                       WHERE id = %s""",
                    (json.dumps(merged_props, ensure_ascii=False), duplicate_id))
                stats["entities_superseded"] += 1

            # 5. 冲突记录（合并的实体对自动登记为已解决冲突）
            for duplicate_id in duplicate_ids:
                cur.execute(
                    """INSERT INTO conflicts (id, entity_type, subject_key, values, suggested_resolution, status, resolved_by, resolved_at)
                       VALUES (%s, %s, %s, %s, %s, 'resolved', %s, now())""",
                    (f"conflict-{uuid.uuid4().hex[:8]}",
                     primary_type,
                     f"{duplicate_id} vs {primary_id}",
                     json.dumps({"duplicate": duplicate_id, "primary": primary_id}, ensure_ascii=False),
                     f"合并至 {primary_id}",
                     reviewer))

            # 6. 审计
            cur.execute(
                """INSERT INTO audit_log (actor, action, target_type, target_id, before, after)
                   VALUES (%s, 'merge_entities', %s, %s, %s, %s)""",
                (reviewer, primary_type, primary_id,
                 json.dumps({"duplicates": duplicate_ids}, ensure_ascii=False, default=str),
                 json.dumps(stats, ensure_ascii=False)))

        conn.commit()

    return {"primary_id": primary_id, "merged": duplicate_ids, **stats}


def preview_merge(dsn: str, primary_id: str, duplicate_ids: list[str]) -> dict:
    """合并前预览：两实体属性与关系数量对比。"""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            ids = [primary_id] + duplicate_ids
            cur.execute(
                f"""SELECT e.id, e.entity_type, e.pref_label, e.status,
                          (SELECT count(*) FROM relationships r
                           WHERE (r.source_id = e.id OR r.target_id = e.id)
                             AND {accepted_relationship_condition('r')}) AS relation_count
                   FROM entities e WHERE e.id = ANY(%s)
                     AND {accepted_entity_condition('e')}""", (ids,))
            rows = {row["id"]: row for row in cur.fetchall()}
    return {
        "primary": rows.get(primary_id),
        "duplicates": [rows.get(item) for item in duplicate_ids],
    }