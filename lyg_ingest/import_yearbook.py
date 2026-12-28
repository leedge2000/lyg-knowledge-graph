"""年鉴数据入库：说明文本 + 农业表目录。

数据现状：
    中国统计年鉴 2023 的农业表是 JPG 图片，无法直接解析数值。
    因此本轮入库说明文本（口径定义）与 17 张农业表的元数据，
    表格状态标记为 image_pending_ocr，不编造数值。

产出：
    documents    年鉴说明、目录
    entities     Yearbook、17 个 StatisticalTable
    relationships contains_table

运行：
    .venv/Scripts/python.exe lyg_ingest/import_yearbook.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent.parent
SAMPLE_DIR = BASE_DIR / "samples" / "yearbook"
DEFAULT_DSN = "postgresql://postgres:grain_kg_local_dev@127.0.0.1:5432/lyg_kg"

YEARBOOK_ID = "lyg-data:yearbook/ndsj-2023"


def load_sample(name: str) -> dict | None:
    """读取年鉴样例。"""
    path = SAMPLE_DIR / name
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def insert_document(cur, record: dict, title: str) -> str:
    """登记文档，返回文档 ID。"""
    doc_id = f"lyg-data:yearbook/{record['sha256'][:16]}"
    cur.execute(
        """INSERT INTO documents
               (id, sha256, file_name, mime, category, source_id, title,
                publisher, status, raw_path, properties)
           VALUES (%s, %s, %s, 'text/html', 'yearbook', 'src-nbs', %s,
                   '国家统计局', '现行', %s, %s)
           ON CONFLICT (sha256) DO NOTHING""",
        (doc_id, record["sha256"], Path(record["raw_file"]).name, title,
         record["raw_file"],
         json.dumps({"source_url": record.get("source_url")}, ensure_ascii=False)))
    return doc_id


def main() -> None:
    """执行入库。"""
    dsn = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DSN
    note = load_sample("ndsj2023_agri_note.json")
    catalog = load_sample("ndsj2023_catalog.json")
    if not note or not catalog:
        print("缺少年鉴样例文件")
        sys.exit(1)

    stats = {"documents": 0, "tables": 0, "relationships": 0}

    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            note_id = insert_document(cur, note, "中国统计年鉴2023 农业章 简要说明")
            catalog_id = insert_document(cur, catalog, "中国统计年鉴2023 目录")
            stats["documents"] = 2

            cur.execute(
                """INSERT INTO entities (id, entity_type, pref_label, properties)
                   VALUES (%s, 'lyg-yearbook:Yearbook', '中国统计年鉴2023', %s)
                   ON CONFLICT (id) DO NOTHING""",
                (YEARBOOK_ID, json.dumps({
                    "year": 2023,
                    "publisher": "国家统计局",
                    "table_total": catalog.get("table_count"),
                    "agri_table_total": len(catalog.get("agri_tables") or []),
                    "note_document": note_id,
                    "catalog_document": catalog_id,
                }, ensure_ascii=False)))

            for item in catalog.get("agri_tables") or []:
                label = item["label"]
                table_no = label.split(" ")[0]
                table_name = label[len(table_no):].strip()
                table_id = f"lyg-data:yearbook-table/{table_no.replace('.', '-')}"
                cur.execute(
                    """INSERT INTO entities (id, entity_type, pref_label, properties)
                       VALUES (%s, 'lyg-yearbook:StatisticalTable', %s, %s)
                       ON CONFLICT (id) DO NOTHING""",
                    (table_id, table_name, json.dumps({
                        "table_no": table_no,
                        "source_file": item["file"],
                        "format": "jpg",
                        "status": "image_pending_ocr",
                        "yearbook": YEARBOOK_ID,
                    }, ensure_ascii=False)))
                stats["tables"] += 1

                cur.execute(
                    """INSERT INTO relationships (id, source_id, target_id, rel_type)
                       VALUES (%s, %s, %s, 'lyg-yearbook:contains_table')
                       ON CONFLICT (id) DO NOTHING""",
                    (f"{YEARBOOK_ID}--contains_table--{table_no.replace('.', '-')}",
                     YEARBOOK_ID, table_id))
                stats["relationships"] += 1

            conn.commit()

    print("=== 年鉴入库完成 ===")
    print(f"文档 {stats['documents']}，统计表 {stats['tables']}，关系 {stats['relationships']}")
    print("说明：农业表为 JPG 图片，已标记 image_pending_ocr，未编造数值")


if __name__ == "__main__":
    main()