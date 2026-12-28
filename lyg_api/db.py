"""PostgreSQL 连接池。作为系统记录，是唯一权威数据源。"""

from __future__ import annotations

import time
from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


LYG13_ACTIVITY_ID = "agri-lyg13-import"
LYG13_REVIEW_PREFIX = "lyg13-quarantine:"
LYG13_ADVISORY_LOCK_KEY = 4_913_130_013


def acquire_lyg13_advisory_lock(conn: Any) -> None:
    try:
        with conn.cursor() as cur:
            cur.execute("SET lock_timeout='30s'")
            cur.execute("SELECT pg_advisory_lock(%s)", (LYG13_ADVISORY_LOCK_KEY,))
    except Exception as exc:
        raise RuntimeError("获取粮油处 13 项导入/同步锁失败（30 秒超时）") from exc
    finally:
        with conn.cursor() as cur:
            cur.execute("RESET lock_timeout")


def release_lyg13_advisory_lock(conn: Any) -> None:
    with conn.cursor() as cur:
        released = cur.execute("SELECT pg_advisory_unlock(%s)",
                               (LYG13_ADVISORY_LOCK_KEY,)).fetchone()[0]
    if not released:
        raise RuntimeError("当前连接未持有粮油处 13 项导入/同步锁")


def _sql_alias(alias: str) -> str:
    if not alias.isidentifier():
        raise ValueError(f"Invalid SQL alias: {alias!r}")
    return alias


def accepted_entity_condition(alias: str = "entities") -> str:
    alias = _sql_alias(alias)
    return (f"{alias}.trust_tier<>'quarantine' AND "
            f"({alias}.properties->>'agri_source' IS DISTINCT FROM 'lyg13' "
            f"OR {alias}.status='active')")


def accepted_observation_condition(alias: str = "observations") -> str:
    alias = _sql_alias(alias)
    return f"""NOT EXISTS (SELECT 1 FROM review_queue rq
               WHERE starts_with(rq.id, '{LYG13_REVIEW_PREFIX}') AND rq.status='pending'
                 AND rq.payload->>'target_kind'='observation'
                 AND rq.payload->>'target_id'={alias}.id)"""


def accepted_relationship_condition(alias: str = "relationships") -> str:
    alias = _sql_alias(alias)
    return f"""(NOT EXISTS (SELECT 1 FROM entities qe
                WHERE qe.id IN ({alias}.source_id,{alias}.target_id)
                  AND qe.trust_tier='quarantine')
               AND NOT EXISTS (SELECT 1 FROM review_queue rq
                   WHERE starts_with(rq.id, '{LYG13_REVIEW_PREFIX}') AND rq.status='pending'
                     AND rq.payload->>'target_kind'='observation'
                     AND rq.payload->>'target_id'={alias}.source_id)
               AND NOT EXISTS (SELECT 1 FROM review_queue rq
                   WHERE starts_with(rq.id, '{LYG13_REVIEW_PREFIX}') AND rq.status='pending'
                     AND rq.payload->>'target_kind'='observation'
                     AND rq.payload->>'target_id'={alias}.target_id))"""


def accepted_provenance_condition(alias: str = "prov_records") -> str:
    alias = _sql_alias(alias)
    return f"""({alias}.activity_id IS DISTINCT FROM '{LYG13_ACTIVITY_ID}' OR NOT EXISTS (
               SELECT 1 FROM review_queue rq
               WHERE starts_with(rq.id, '{LYG13_REVIEW_PREFIX}') AND rq.status='pending'
                 AND rq.payload->>'target_id'={alias}.entity_id))"""


class Database:
    """轻量连接池封装，提供健康探测与只读查询。"""

    def __init__(self, dsn: str) -> None:
        self._pool = ConnectionPool(
            conninfo=dsn,
            min_size=1,
            max_size=8,
            timeout=10,
            kwargs={"row_factory": dict_row},
            open=False,
        )

    def open(self) -> None:
        """打开连接池（惰性连接，不阻塞启动）。"""
        self._pool.open()
        self._pool.wait(timeout=10)

    def close(self) -> None:
        """关闭连接池。"""
        self._pool.close()

    def ping(self) -> dict[str, Any]:
        """执行探活查询，返回耗时。"""
        started = time.perf_counter()
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 AS ok")
                cur.fetchone()
        return {"ok": True, "latency_ms": round((time.perf_counter() - started) * 1000, 2)}

    def fetch_all(self, sql: str, params: tuple | None = None) -> list[dict[str, Any]]:
        """执行查询并返回字典列表。"""
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return cur.fetchall()

    def fetch_one(self, sql: str, params: tuple | None = None) -> dict[str, Any] | None:
        """执行查询并返回单行。"""
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return cur.fetchone()

    def table_counts(self, tables: list[str]) -> dict[str, int]:
        """统计 accepted 行数。对有 accepted 条件的核心表保持精确 COUNT 以确保数字正确。"""
        counts: dict[str, int] = {}
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                for table in tables:
                    if table == "entities":
                        sql = f"SELECT count(*) AS n FROM entities e WHERE {accepted_entity_condition('e')}"
                    elif table == "observations":
                        sql = f"SELECT count(*) AS n FROM observations o WHERE {accepted_observation_condition('o')}"
                    elif table == "relationships":
                        sql = f"SELECT count(*) AS n FROM relationships r WHERE {accepted_relationship_condition('r')}"
                    elif table == "prov_records":
                        sql = f"SELECT count(*) AS n FROM prov_records p WHERE {accepted_provenance_condition('p')}"
                    else:
                        sql = f"SELECT count(*) AS n FROM {table}"
                    cur.execute(sql)
                    row = cur.fetchone()
                    counts[table] = int(row["n"]) if row else 0
        return counts

    def quarantine_counts(self) -> dict[str, int]:
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""SELECT count(*) AS n FROM entities
                    WHERE properties->>'agri_source'='lyg13' AND trust_tier='quarantine'""")
                entities = int(cur.fetchone()["n"])
                cur.execute("""SELECT count(DISTINCT payload->>'target_id') AS n
                    FROM review_queue WHERE id LIKE 'lyg13-quarantine:%' AND status='pending'
                      AND payload->>'target_kind'='observation'""")
                observations = int(cur.fetchone()["n"])
                cur.execute("""SELECT count(*) AS n FROM prov_records p
                    WHERE p.activity_id='agri-lyg13-import' AND EXISTS (
                        SELECT 1 FROM review_queue rq
                        WHERE starts_with(rq.id, 'lyg13-quarantine:') AND rq.status='pending'
                          AND rq.payload->>'target_id'=p.entity_id)""")
                provenance = int(cur.fetchone()["n"])
                cur.execute(f"""SELECT count(*) AS n FROM relationships r
                    WHERE r.properties->>'agri_source'='lyg13'
                      AND NOT {accepted_relationship_condition('r')}""")
                relationships = int(cur.fetchone()["n"])
        return {"entities": entities, "observations": observations,
                "provenance": provenance, "relationships": relationships}