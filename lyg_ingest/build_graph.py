"""把条款标注结果构建成实体与关系，形成可关联的图谱。

数据来源：
    clauses（条款）+ prov_records 中的模型原始输出（commodities / instruments）

产出：
    entities      条款实体、品种实体、政策工具实体
    relationships 条款 -> 品种（targets）、条款 -> 工具（uses_instrument）

映射规则：
    模型输出的是中文标签，通过受控词表映射到规范 URI，避免同一概念多种写法。
    无法映射的标签跳过并计数，不臆造实体。

运行：
    .venv/Scripts/python.exe lyg_ingest/build_graph.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from rdflib import RDF, Graph
from rdflib.namespace import SKOS

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent.parent
VOCAB_DIR = BASE_DIR / "ontology" / "vocab"
DEFAULT_DSN = "postgresql://postgres:grain_kg_local_dev@127.0.0.1:5432/lyg_kg"

REL_TARGETS = "lyg-policy:targets"
REL_INSTRUMENT = "lyg-policy:uses_instrument"


def load_label_to_uri(path: Path, uri_prefix: str) -> dict:
    """构建 中文标签/别名 -> 规范 URI 的映射。"""
    graph = Graph()
    graph.parse(path, format="turtle")
    mapping: dict = {}
    for concept in graph.subjects(RDF.type, SKOS.Concept):
        uri = str(concept)
        if not uri.startswith(uri_prefix):
            continue
        for label in graph.objects(concept, SKOS.prefLabel):
            if getattr(label, "language", None) == "zh":
                mapping[str(label)] = uri
        for label in graph.objects(concept, SKOS.altLabel):
            if getattr(label, "language", None) in ("zh", None):
                mapping.setdefault(str(label), uri)
    return mapping


def entity_id(vocab_uri: str, kind: str) -> str:
    """把词表 URI 转成实例 URI：.../vocab/commodity/soybean -> lyg-data:commodity/soybean。"""
    slug = vocab_uri.rstrip("/").rsplit("/", 1)[-1]
    return f"lyg-data:{kind}/{slug}"


def fetch_clauses_with_extraction(conn, limit: int | None = None) -> list[dict]:
    """取已标注条款及其最新模型输出。"""
    sql = """
        SELECT c.id, c.clause_text, c.clause_type, p.output_raw
        FROM clauses c
        JOIN LATERAL (
            SELECT output_raw FROM prov_records
            WHERE entity_id = c.id AND agent_id = 'lyg-llm-extractor'
            ORDER BY id DESC LIMIT 1
        ) p ON true
        WHERE c.clause_type IS NOT NULL
        ORDER BY c.id
    """
    if limit:
        sql += f" LIMIT {int(limit)}"
    with conn.cursor() as cur:
        cur.execute(sql)
        return cur.fetchall()


def main() -> None:
    """执行建图。"""
    dsn = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DSN
    commodity_map = load_label_to_uri(
        VOCAB_DIR / "commodity.skos.ttl", "https://w3id.org/lyg/vocab/commodity/")
    instrument_map = load_label_to_uri(
        VOCAB_DIR / "policy_instrument.skos.ttl", "https://w3id.org/lyg/vocab/instrument/")

    stats = {"clauses": 0, "entities": 0, "relationships": 0, "unmapped": 0}

    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        rows = fetch_clauses_with_extraction(conn)
        print(f"已标注条款 {len(rows)} 条")

        with conn.cursor() as cur:
            for row in rows:
                clause_id = row["id"]
                stats["clauses"] += 1

                cur.execute(
                    """INSERT INTO entities (id, entity_type, pref_label, properties)
                       VALUES (%s, 'lyg-policy:PolicyClause', %s, %s)
                       ON CONFLICT (id) DO NOTHING""",
                    (clause_id, row["clause_text"][:60],
                     json.dumps({"clause_type": row["clause_type"]}, ensure_ascii=False)),
                )
                stats["entities"] += 1

                try:
                    payload = json.loads(row["output_raw"] or "{}")
                except json.JSONDecodeError:
                    continue

                links = []
                for label in payload.get("commodities") or []:
                    uri = commodity_map.get(label)
                    if not uri:
                        stats["unmapped"] += 1
                        continue
                    links.append((entity_id(uri, "commodity"), "lyg:Commodity", label, REL_TARGETS))
                for label in payload.get("instruments") or []:
                    uri = instrument_map.get(label)
                    if not uri:
                        stats["unmapped"] += 1
                        continue
                    links.append((entity_id(uri, "instrument"),
                                  "lyg-policy:PolicyInstrument", label, REL_INSTRUMENT))

                for target_id, target_type, label, rel_type in links:
                    cur.execute(
                        """INSERT INTO entities (id, entity_type, pref_label, properties)
                           VALUES (%s, %s, %s, '{}'::jsonb)
                           ON CONFLICT (id) DO NOTHING""",
                        (target_id, target_type, label),
                    )
                    rel_id = f"{clause_id}--{rel_type.split(':')[-1]}--{target_id.rsplit('/', 1)[-1]}"
                    cur.execute(
                        """INSERT INTO relationships (id, source_id, target_id, rel_type)
                           VALUES (%s, %s, %s, %s)
                           ON CONFLICT (id) DO NOTHING""",
                        (rel_id, clause_id, target_id, rel_type),
                    )
                    stats["relationships"] += 1

            conn.commit()

    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) AS n FROM entities")
            entity_total = cur.fetchone()["n"]
            cur.execute("SELECT count(*) AS n FROM relationships")
            rel_total = cur.fetchone()["n"]

    print("\n=== 建图完成 ===")
    print(f"处理条款 {stats['clauses']}，新增关系 {stats['relationships']}，未映射标签 {stats['unmapped']}")
    print(f"库内实体 {entity_total}，关系 {rel_total}")


if __name__ == "__main__":
    main()