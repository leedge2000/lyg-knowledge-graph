"""把本次农情 PostgreSQL 数据幂等同步到 Neo4j 查询副本。"""

from __future__ import annotations

import argparse
import json
import re
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

import psycopg
from neo4j import GraphDatabase
from psycopg.rows import dict_row

from lyg_api.db import (
    accepted_entity_condition as db_accepted_entity_condition,
    accepted_relationship_condition as db_accepted_relationship_condition,
    acquire_lyg13_advisory_lock,
    release_lyg13_advisory_lock,
)

BASE_DIR = Path(__file__).resolve().parent.parent
MAPPING = json.loads((BASE_DIR / "ontology" / "lyg-agri-mapping.json").read_text(encoding="utf-8"))


def accepted_entity_scope() -> str:
    return ("properties->>'agri_source'='lyg13' AND id LIKE 'lyg-data:agri/%' "
            f"AND {db_accepted_entity_condition('entities')}")


def accepted_relationship_scope() -> str:
    return ("properties->>'agri_source'='lyg13' AND id LIKE 'lyg-data:agri/%' "
            f"AND {db_accepted_relationship_condition('relationships')}")


def neo4j_label(entity_type: str) -> str:
    local = entity_type.split(":", 1)[-1]
    label = re.sub(r"[^A-Za-z0-9_]", "_", local)
    if not label:
        raise ValueError(f"实体类型无法转换为 Neo4j label：{entity_type!r}")
    return f"_{label}" if label[0].isdigit() else label


def neo4j_rel_type(mapped_rel_type: str) -> str:
    if mapped_rel_type not in set(MAPPING["relation_types"].values()):
        raise ValueError(f"关系类型未登记于农情映射：{mapped_rel_type!r}")
    local = mapped_rel_type.split(":", 1)[-1]
    snake = re.sub(r"(?<!^)(?=[A-Z])", "_", local)
    result = re.sub(r"[^A-Za-z0-9_]", "_", snake).upper()
    if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", result):
        raise ValueError(f"非法 Neo4j 关系类型：{mapped_rel_type!r}")
    return result


def pg_batches(conn: Any, sql: str, params: tuple, batch_size: int,
               cursor_name: str) -> Iterator[list[dict[str, Any]]]:
    """命名游标在调用者的 PostgreSQL 事务快照内流式读取。"""
    with conn.cursor(name=cursor_name, row_factory=dict_row) as cur:
        cur.itersize = batch_size
        cur.execute(sql, params)
        while True:
            rows = cur.fetchmany(batch_size)
            if not rows:
                break
            yield [dict(row) for row in rows]


def _agri_labels() -> set[str]:
    return {neo4j_label(entity_type) for entity_type in MAPPING["entity_types"].values()}


def node_merge_query(entity_type: str) -> str:
    label = neo4j_label(entity_type)
    removals = "\n".join(f"REMOVE n:{old}" for old in sorted(_agri_labels() - {label}))
    return f"""
        UNWIND $rows AS row
        MERGE (n:Entity {{id: row.id}})
        SET n = row.properties
        SET n.id = row.id, n.entity_type = row.entity_type,
            n.pref_label = row.pref_label, n.recorded_at = row.recorded_at,
            n.source = 'postgresql', n.agri_source = 'lyg13', n.agri_sync_run = $run_id
        {removals}
        SET n:{label}
    """


def relationship_merge_query(rel_type: str) -> str:
    safe_type = neo4j_rel_type(rel_type)
    return f"""
        UNWIND $rows AS row
        MATCH (a:Entity {{id: row.source_id}})
        MATCH (b:Entity {{id: row.target_id}})
        MERGE (a)-[r:{safe_type} {{id: row.id}}]->(b)
        SET r = row.properties
        SET r.id = row.id, r.rel_type = row.rel_type,
            r.source = 'postgresql', r.agri_source = 'lyg13', r.agri_sync_run = $run_id
    """


STALE_RELATIONSHIP_QUERY = """
    MATCH ()-[r]->()
    WHERE r.agri_source='lyg13' AND r.source='postgresql'
      AND (r.agri_sync_run IS NULL OR r.agri_sync_run <> $run_id)
    DELETE r
"""


def stale_node_query(connected: bool) -> str:
    condition = "(n)--()" if connected else "NOT (n)--()"
    removals = "\n".join(f"REMOVE n:{label}" for label in sorted(_agri_labels()))
    action = ("SET n.agri_source=NULL, n.source=NULL, n.agri_sync_run=NULL, "
              "n.status='deprecated'\n" + removals if connected else "DELETE n")
    return f"""
        MATCH (n:Entity)
        WHERE n.agri_source='lyg13' AND n.source='postgresql'
          AND (n.agri_sync_run IS NULL OR n.agri_sync_run <> $run_id)
          AND {condition}
        {action}
    """


def sync(dsn: str, neo4j_uri: str, user: str, password: str, batch_size: int,
         run_id: str | None = None) -> dict[str, Any]:
    run_id = run_id or uuid.uuid4().hex
    entity_scope = accepted_entity_scope()
    relationship_scope = accepted_relationship_scope()
    pg_entity_scope = entity_scope.replace("%", "%%")
    pg_relationship_scope = relationship_scope.replace("%", "%%")
    with psycopg.connect(dsn, autocommit=True) as conn:
        acquire_lyg13_advisory_lock(conn)
        try:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                    cur.execute(f"SELECT count(*) FROM entities WHERE {entity_scope}")
                    expected_nodes = int(cur.fetchone()[0])
                    cur.execute(f"SELECT count(*) FROM relationships WHERE {relationship_scope}")
                    expected_rels = int(cur.fetchone()[0])
                    cur.execute(f"SELECT DISTINCT entity_type FROM entities WHERE {entity_scope} ORDER BY entity_type")
                    entity_types = [row[0] for row in cur.fetchall()]
                    cur.execute(f"SELECT DISTINCT rel_type FROM relationships WHERE {relationship_scope} ORDER BY rel_type")
                    relation_types = [row[0] for row in cur.fetchall()]
                    cur.execute("""SELECT count(*) FROM entities
                                   WHERE properties->>'agri_source'='lyg13' AND trust_tier='quarantine'""")
                    quarantined_entities = int(cur.fetchone()[0])
                    cur.execute("""SELECT count(DISTINCT payload->>'target_id') FROM review_queue
                                   WHERE id LIKE 'lyg13-quarantine:%' AND status='pending'
                                     AND payload->>'target_kind'='observation'""")
                    quarantined_observations = int(cur.fetchone()[0])

                driver = GraphDatabase.driver(neo4j_uri, auth=(user, password))
                written_nodes = 0
                written_rels = 0
                try:
                    driver.verify_connectivity()
                    with driver.session() as session:
                        session.run("CREATE INDEX entity_id_index IF NOT EXISTS FOR (n:Entity) ON (n.id)").consume()
                        session.run("CALL db.awaitIndex('entity_id_index', 300)").consume()
                        for entity_type in entity_types:
                            label = neo4j_label(entity_type)
                            batches = pg_batches(conn, f"""
                                SELECT id, entity_type, pref_label, properties, recorded_at
                                FROM entities WHERE {pg_entity_scope} AND entity_type=%s ORDER BY id
                            """, (entity_type,), batch_size, f"agri_nodes_{written_nodes}")
                            for rows in batches:
                                prepared = [{"id": row["id"], "entity_type": row["entity_type"],
                                             "pref_label": row["pref_label"],
                                             "recorded_at": row["recorded_at"].isoformat()
                                             if isinstance(row["recorded_at"], datetime) else row["recorded_at"],
                                             "properties": row["properties"] or {}} for row in rows]
                                session.run(node_merge_query(entity_type), rows=prepared, run_id=run_id).consume()
                                written_nodes += len(prepared)
                            print(f"Neo4j 节点 {label}: 累计处理 {written_nodes}", flush=True)
                        for rel_type in relation_types:
                            safe_type = neo4j_rel_type(rel_type)
                            batches = pg_batches(conn, f"""
                                SELECT id, source_id, target_id, rel_type, properties
                                FROM relationships WHERE {pg_relationship_scope} AND rel_type=%s ORDER BY id
                            """, (rel_type,), batch_size, f"agri_rels_{written_rels}")
                            for rows in batches:
                                session.run(relationship_merge_query(rel_type), rows=rows, run_id=run_id).consume()
                                written_rels += len(rows)
                            print(f"Neo4j 关系 {safe_type}: 累计处理 {written_rels}", flush=True)
                        session.run(STALE_RELATIONSHIP_QUERY, run_id=run_id).consume()
                        session.run(stale_node_query(False), run_id=run_id).consume()
                        session.run(stale_node_query(True), run_id=run_id).consume()
                        actual_nodes = int(session.run(
                            "MATCH (n:Entity) WHERE n.source='postgresql' AND n.agri_source='lyg13' "
                            "RETURN count(n) AS n").single()["n"])
                        actual_rels = int(session.run(
                            "MATCH ()-[r]->() WHERE r.source='postgresql' AND r.agri_source='lyg13' "
                            "RETURN count(r) AS n").single()["n"])
                finally:
                    driver.close()
                if actual_nodes != expected_nodes or actual_rels != expected_rels:
                    raise RuntimeError(f"Neo4j 同步对账失败：PG nodes={expected_nodes}, rels={expected_rels}; "
                                       f"Neo4j nodes={actual_nodes}, rels={actual_rels}")
                return {"pg_nodes": expected_nodes, "pg_relationships": expected_rels,
                        "neo4j_nodes": actual_nodes, "neo4j_relationships": actual_rels, "run_id": run_id,
                        "quarantined_entities_excluded": quarantined_entities,
                        "quarantined_observations_excluded": quarantined_observations}
        finally:
            release_lyg13_advisory_lock(conn)


def main() -> None:
    if str(BASE_DIR) not in sys.path:
        sys.path.insert(0, str(BASE_DIR))
    from lyg_api.config import settings

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=settings.database_url)
    parser.add_argument("--neo4j-uri", default=settings.neo4j_uri)
    parser.add_argument("--batch-size", type=int, default=1000)
    args = parser.parse_args()
    if not 500 <= args.batch_size <= 2000:
        parser.error("--batch-size 必须在 500~2000 之间")
    result = sync(args.dsn, args.neo4j_uri, settings.neo4j_user,
                  settings.neo4j_password, args.batch_size)
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
