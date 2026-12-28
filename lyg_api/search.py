"""混合检索：关键词加权匹配 + 实体归一化关联 + 图关联度。

设计取舍：
    当前镜像不含 pgvector，向量通道暂不可用，先实现可解释的融合打分：
        关键词通道：按词长加权，避免 2-gram 噪音压过业务短语；
        实体通道：查询中的别名归一化为词表规范名，再与条款关联实体比对；
        图通道：以条款关联实体数量衡量信息密度。
    每条结果返回 score_detail 与原文片段，满足"可解释检索"契约。
"""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel, Field
from rdflib import RDF, Graph
from rdflib.namespace import SKOS

from .db import accepted_entity_condition, accepted_relationship_condition

BASE_DIR = Path(__file__).resolve().parent.parent
VOCAB_DIR = BASE_DIR / "ontology" / "vocab"

STOPWORDS = {
    "影响", "哪些", "什么", "如何", "怎么", "有关", "相关", "情况", "方面",
    "是否", "可以", "以及", "或者", "并且", "进行", "对于", "关于", "根据",
    "目前", "现在", "最近", "要求", "规定", "文件", "内容", "主要",
}

CHINESE_RUN = re.compile(r"[\u4e00-\u9fa5]{2,}")

# 词长权重：业务短语（4 字及以上）比二元片段更能区分主题
TOKEN_WEIGHTS = {2: 1.0, 3: 1.6, 4: 2.2}


class SearchRequest(BaseModel):
    """检索请求。"""

    query: str = Field(min_length=1, max_length=200)
    mode: str = Field(default="hybrid", pattern="^(keyword|hybrid)$")
    entity_type: str | None = None
    top_k: int = Field(default=10, ge=1, le=50)
    min_score: float = Field(default=0.0, ge=0.0, le=1.0)


def load_label_map() -> dict:
    """构建 任意标签 -> (类型, 规范标签) 映射。"""
    from lyg_api.vocab_loader import load_all_concepts

    mapping: dict = {}
    file_kind = {
        "commodity.skos.ttl": "commodity",
        "policy_instrument.skos.ttl": "instrument",
    }
    for filename, kind in file_kind.items():
        for concept in load_all_concepts([filename]):
            primaries = concept["pref_labels"]
            if not primaries:
                continue
            canonical = sorted(primaries)[0]
            for label in primaries:
                mapping[label] = (kind, canonical)
            for label in concept["alt_labels"]:
                mapping.setdefault(label, (kind, canonical))
    return mapping


LABEL_MAP = load_label_map()


def analyze_query(query: str) -> tuple[dict, dict]:
    """返回（规范实体集合, 关键词权重表）。"""
    entities: dict = {}
    for label, (kind, canonical) in LABEL_MAP.items():
        if label in query:
            entities[canonical] = kind

    tokens: dict = {}
    for run in CHINESE_RUN.findall(query):
        if 2 <= len(run) <= 8:
            tokens[run] = max(tokens.get(run, 0.0), 3.0)
        for size, weight in TOKEN_WEIGHTS.items():
            if len(run) < size:
                continue
            for start in range(len(run) - size + 1):
                token = run[start:start + size]
                if token in STOPWORDS:
                    continue
                tokens[token] = max(tokens.get(token, 0.0), weight)

    if not tokens:
        return entities, {}
    top_tokens = dict(sorted(tokens.items(), key=lambda item: item[1], reverse=True)[:15])
    return entities, top_tokens


def make_snippet(text: str, tokens: list, width: int = 60) -> str:
    """截取包含关键词的片段，优先匹配权重高的词。"""
    for token in tokens:
        position = text.find(token)
        if position >= 0:
            start = max(0, position - width // 2)
            end = min(len(text), position + len(token) + width // 2)
            prefix = "…" if start > 0 else ""
            suffix = "…" if end < len(text) else ""
            return f"{prefix}{text[start:end]}{suffix}"
    return text[:width * 2]


def run_search(database, request: SearchRequest) -> dict:
    """执行检索并打分。"""
    entities, tokens = analyze_query(request.query)
    if not tokens:
        return {"items": [], "total": 0, "query_analysis": {"raw": request.query,
                                                            "entities": [], "keywords": []}}

    token_list = list(tokens.keys())
    pattern_conditions = " OR ".join(["c.clause_text ILIKE %s"] * len(token_list))
    params: list = [f"%{token}%" for token in token_list]

    type_filter = ""
    if request.entity_type:
        type_filter = (f" AND EXISTS (SELECT 1 FROM relationships r2 "
                       f"JOIN entities e2 ON e2.id = r2.target_id "
                       f"WHERE r2.source_id = c.id AND e2.entity_type = %s "
                       f"AND {accepted_entity_condition('e2')} "
                       f"AND {accepted_relationship_condition('r2')})")
        params.append(request.entity_type)

    sql = f"""
        SELECT c.id, c.clause_no, c.clause_text, c.clause_type,
               d.id AS document_id, d.title AS document_title
        FROM clauses c
        JOIN documents d ON d.id = c.document_id
        WHERE ({pattern_conditions}){type_filter}
        LIMIT 200
    """
    rows = database.fetch_all(sql, tuple(params))
    if not rows:
        return {"items": [], "total": 0,
                "query_analysis": {"raw": request.query, "entities": sorted(entities),
                                   "keywords": token_list}}

    clause_ids = [row["id"] for row in rows]
    relation_rows = database.fetch_all(
        f"SELECT r.source_id, e.pref_label "
        f"FROM relationships r JOIN entities e ON e.id = r.target_id "
        f"WHERE r.source_id = ANY(%s) AND {accepted_entity_condition('e')} "
        f"AND {accepted_relationship_condition('r')}", (clause_ids,))
    entity_map: dict = {}
    for rel in relation_rows:
        entity_map.setdefault(rel["source_id"], set()).add(rel["pref_label"])

    query_entities = set(entities.keys())
    total_weight = sum(tokens.values())
    items = []

    for row in rows:
        text = row["clause_text"] or ""
        hit_weight = sum(weight for token, weight in tokens.items() if token in text)
        keyword_score = hit_weight / total_weight

        clause_entities = entity_map.get(row["id"], set())
        entity_score = (len(clause_entities & query_entities) / len(query_entities)
                        if query_entities else 0.0)
        graph_score = min(len(clause_entities) / 5.0, 1.0)
        title_score = 1.0 if any(token in (row["document_title"] or "")
                                 for token in token_list) else 0.0

        if request.mode == "keyword":
            score = keyword_score
            detail = {"keyword": round(keyword_score, 3)}
        else:
            score = (0.5 * keyword_score + 0.25 * entity_score
                     + 0.1 * graph_score + 0.15 * title_score)
            detail = {
                "keyword": round(keyword_score, 3),
                "entity": round(entity_score, 3),
                "graph": round(graph_score, 3),
                "title": round(title_score, 3),
            }

        if score < request.min_score:
            continue

        items.append({
            "entity": {
                "id": row["id"],
                "type": "lyg-policy:PolicyClause",
                "clause_no": row["clause_no"],
                "clause_type": row["clause_type"],
                "document_id": row["document_id"],
                "document_title": row["document_title"],
                "related_entities": sorted(clause_entities),
            },
            "score": round(score, 3),
            "score_detail": detail,
            "evidence": {
                "snippet": make_snippet(text, token_list),
                "source": f"{row['document_title']} {row['clause_no']}",
            },
            "provenance_ref": f"/api/v1/provenance/{row['id']}",
        })

    items.sort(key=lambda item: item["score"], reverse=True)
    return {
        "items": items[:request.top_k],
        "total": len(items),
        "mode_used": request.mode,
        "query_analysis": {
            "raw": request.query,
            "entities": sorted(entities),
            "keywords": token_list,
        },
    }