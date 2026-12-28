"""把 PostgreSQL 中的实体与关系同步到 Neo4j 图副本。

原则（见 design/01 §2.2）：
    PostgreSQL 是唯一权威源，Neo4j 是可重建副本；
    单向写入：先 PG 提交，再异步同步；重复同步按 id 幂等覆盖。

运行：
    .venv/Scripts/python.exe lyg_ingest/sync_neo4j.py
"""

from __future__ import annotations

import sys
from datetime import datetime

import psycopg
from neo4j import GraphDatabase
from psycopg.rows import dict_row

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

DEFAULT_DSN = "postgresql://postgres:grain_kg_local_dev@127.0.0.1:5432/lyg_kg"
NEO4J_URI = "bolt://127.0.0.1:7687"
NEO4J_USER = "neo4j"
NEO4J_PASSWORD = "grain_kg_local_dev"
BATCH_SIZE = 500

MERGE_NODES = """
UNWIND $rows AS row
MERGE (n:Entity {id: row.id})
SET n.entity_type = row.entity_type,
    n.pref_label = row.pref_label,
    n.recorded_at = row.recorded_at,
    n.source = 'postgresql'
"""

MERGE_RELATIONSHIPS = """
UNWIND $rows AS row
MATCH (a:Entity {id: row.source_id})
MATCH (b:Entity {id: row.target_id})
MERGE (a)-[r:RELATED {id: row.id}]->(b)
SET r.rel_type = row.rel_type,
    r.source = 'postgresql'
"""


def chunk(rows: list, size: int):
    """按批切分。"""
    for start in range(0, len(rows), size):
        yield rows[start:start + size]


def main() -> None:
    """执行同步。"""
    dsn = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DSN

    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, entity_type, pref_label, recorded_at "
                "FROM entities WHERE status = 'active' ORDER BY id")
            nodes = cur.fetchall()
            active_ids = {row["id"] for row in nodes}
            cur.execute(
                "SELECT id, source_id, target_id, rel_type FROM relationships ORDER BY id")
            relationships = [row for row in cur.fetchall()
                             if row["source_id"] in active_ids and row["target_id"] in active_ids]

    prepared_nodes = [
        {
            "id": row["id"],
            "entity_type": row["entity_type"],
            "pref_label": row["pref_label"],
            "recorded_at": row["recorded_at"].isoformat() if isinstance(
                row["recorded_at"], datetime) else row["recorded_at"],
        }
        for row in nodes
    ]
    prepared_relationships = [
        {"id": row["id"], "source_id": row["source_id"],
         "target_id": row["target_id"], "rel_type": row["rel_type"]}
        for row in relationships
    ]

    driver = GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, NEO4J_PASSWORD))
    try:
        with driver.session() as session:
            for batch in chunk(prepared_nodes, BATCH_SIZE):
                session.run(MERGE_NODES, rows=batch).consume()
            for batch in chunk(prepared_relationships, BATCH_SIZE):
                session.run(MERGE_RELATIONSHIPS, rows=batch).consume()

        with driver.session() as session:
            total_nodes = session.run(
                "MATCH (n:Entity) RETURN count(n) AS n").single()["n"]
            total_rels = session.run(
                "MATCH (:Entity)-[r:RELATED]->(:Entity) RETURN count(r) AS n").single()["n"]
    finally:
        driver.close()

    print("=== 同步完成 ===")
    print(f"PostgreSQL 实体 {len(prepared_nodes)}，关系 {len(prepared_relationships)}")
    print(f"Neo4j Entity 节点 {total_nodes}，RELATED 关系 {total_rels}")


if __name__ == "__main__":
    main()