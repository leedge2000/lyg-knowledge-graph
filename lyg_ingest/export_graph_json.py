"""把 lyg_kg 中的实体与关系导出为 Semantica ContextGraph 图文件。

为什么这样做：
    Semantica Explorer 前端是现成的工作台，它读取 Explorer 后端的 ContextGraph。
    只要把数据库内容转成同样的图格式，前端无需改动即可浏览真实粮油数据。

输出：
    artifacts/lyg_graph.json

运行：
    .venv/Scripts/python.exe lyg_ingest/export_graph_json.py
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent.parent
OUTPUT_DIR = BASE_DIR / "artifacts"
DEFAULT_DSN = "postgresql://postgres:grain_kg_local_dev@127.0.0.1:5432/lyg_kg"

# 前端图例按 type 分类，这里把 URI 型类型转成短标签
TYPE_SHORT = {
    "lyg-policy:PolicyClause": "政策条款",
    "lyg-policy:PolicyInstrument": "政策工具",
    "lyg:Commodity": "粮油品种",
    "lyg-econ:Observation": "观测值",
    "lyg-econ:EconomicIndicator": "经济指标",
    "lyg:Region": "地区",
}


def short_type(entity_type: str) -> str:
    """把本体类型转为便于展示的短标签。"""
    return TYPE_SHORT.get(entity_type, entity_type.split(":")[-1])


def main() -> None:
    """执行导出。"""
    dsn = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DSN
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, entity_type, pref_label, properties, recorded_at "
                "FROM entities WHERE status = 'active' ORDER BY id")
            entity_rows = cur.fetchall()
            active_ids = {row["id"] for row in entity_rows}
            cur.execute(
                "SELECT id, source_id, target_id, rel_type FROM relationships ORDER BY id")
            # 只保留两端都活跃的关系，避免已合并实体以悬空边出现
            relation_rows = [row for row in cur.fetchall()
                             if row["source_id"] in active_ids and row["target_id"] in active_ids]

    nodes = []
    for row in entity_rows:
        label = row["pref_label"] or row["id"].rsplit("/", 1)[-1]
        properties = row["properties"] or {}
        properties.update({
            "content": label,
            "entity_type": row["entity_type"],
            "recorded_at": row["recorded_at"].isoformat()
            if isinstance(row["recorded_at"], datetime) else row["recorded_at"],
        })
        nodes.append({
            "id": row["id"],
            "type": short_type(row["entity_type"]),
            "properties": properties,
        })

    edges = []
    for row in relation_rows:
        edges.append({
            "id": row["id"],
            "familyId": row["id"],
            "source_id": row["source_id"],
            "target_id": row["target_id"],
            "type": row["rel_type"].split(":")[-1],
            "weight": 1.0,
            "properties": {},
        })

    payload = {
        "graph_id": f"lyg-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M')}",
        "nodes": nodes,
        "edges": edges,
        "links": [],
    }

    output = OUTPUT_DIR / "lyg_graph.json"
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== 导出完成 ===")
    print(f"节点 {len(nodes)}，关系 {len(edges)}")
    print(f"文件 {output}（{output.stat().st_size / 1024:.0f} KB）")


if __name__ == "__main__":
    main()