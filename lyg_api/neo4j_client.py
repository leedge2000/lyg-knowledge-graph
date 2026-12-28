"""Neo4j 客户端。图副本，可由 PostgreSQL 重建，不作为权威。"""

from __future__ import annotations

import time
from typing import Any

from neo4j import GraphDatabase


class Neo4jClient:
    """图数据库封装，仅提供探活与规模统计。"""

    def __init__(self, uri: str, user: str, password: str) -> None:
        self._driver = GraphDatabase.driver(uri, auth=(user, password))

    def open(self) -> None:
        """驱动为惰性连接，此处不做阻塞校验。"""

    def close(self) -> None:
        """释放驱动。"""
        self._driver.close()

    def ping(self) -> dict[str, Any]:
        """执行 RETURN 1 探活，返回耗时。"""
        started = time.perf_counter()
        with self._driver.session() as session:
            session.run("RETURN 1 AS ok").consume()
        return {"ok": True, "latency_ms": round((time.perf_counter() - started) * 1000, 2)}

    def stats(self) -> dict[str, Any]:
        """返回节点数、关系数与标签列表。单次查询避免两次全表扫描。"""
        with self._driver.session() as session:
            row = session.run(
                "MATCH (n) OPTIONAL MATCH (n)-[r]->() "
                "RETURN count(DISTINCT n) AS nodes, count(r) AS relationships"
            ).single()
            labels = session.run("CALL db.labels() YIELD label RETURN collect(label) AS labels").single()["labels"]
        return {"nodes": row["nodes"], "relationships": row["relationships"], "labels": labels}
    def neighbors(self, node_id: str, depth: int = 1, limit: int = 200) -> dict[str, Any]:
        """查询 N 跳邻域。depth 限制在 1-3，避免一次查询拖垮图副本。"""
        safe_depth = max(1, min(int(depth), 3))
        query = f"""
            MATCH p=(n:Entity {{id: $id}})-[*1..{safe_depth}]-(m:Entity)
            RETURN p
            LIMIT $limit
        """
        nodes: dict[str, dict] = {}
        edges: dict[str, dict] = {}

        with self._driver.session() as session:
            center = session.run(
                "MATCH (n:Entity {id: $id}) "
                "RETURN n.id AS id, n.entity_type AS entity_type, n.pref_label AS pref_label",
                id=node_id,
            ).single()
            if center is None:
                return {"center": node_id, "found": False, "nodes": [], "edges": []}
            nodes[node_id] = {
                "id": center["id"],
                "entity_type": center["entity_type"],
                "pref_label": center["pref_label"],
            }

            for record in session.run(query, id=node_id, limit=limit):
                path = record["p"]
                for node in path.nodes:
                    nodes[node["id"]] = {
                        "id": node.get("id"),
                        "entity_type": node.get("entity_type"),
                        "pref_label": node.get("pref_label"),
                    }
                for rel in path.relationships:
                    edges[rel.get("id")] = {
                        "id": rel.get("id"),
                        "source": rel.start_node.get("id"),
                        "target": rel.end_node.get("id"),
                        "rel_type": rel.get("rel_type"),
                    }

        return {
            "center": node_id,
            "found": True,
            "depth": safe_depth,
            "nodes": list(nodes.values()),
            "edges": list(edges.values()),
            "truncated": len(edges) >= limit,
        }

    def ontology_graph(self) -> dict[str, Any]:
        """返回水稻经济本体概念节点（re_ontology）与 SUBCLASS_OF 层级边。"""
        with self._driver.session() as session:
            nodes = []
            for rec in session.run(
                "MATCH (n:Concept {agri_source:'re_ontology'}) "
                "RETURN n.id AS id, n.local AS local, n.pref_label AS label, "
                "n.synonyms AS synonyms"
            ):
                nodes.append({
                    "id": rec["id"],
                    "local": rec["local"],
                    "label": rec["label"],
                    "synonyms": rec["synonyms"] or [],
                })
            edges = []
            for rec in session.run(
                "MATCH (a:Concept)-[r]->(b:Concept) "
                "WHERE r.agri_source='re_ontology' "
                "RETURN a.id AS source, b.id AS target, "
                "type(r) AS rel_type, r.label AS label"
            ):
                edges.append({
                    "source": rec["source"],
                    "target": rec["target"],
                    "rel_type": rec["rel_type"],
                    "label": rec["label"] or rec["rel_type"],
                })
        return {"nodes": nodes, "edges": edges, "count": len(nodes)}