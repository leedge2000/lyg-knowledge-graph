"""用 Semantica DBIngestor 连接 SQLite，生成可供本体推断的数据画像。"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from semantica import __version__ as semantica_version
from semantica.ingest import DBIngestor

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB = Path(r"c:\semantica rice\database\粮油处13项数据.db")
OUTPUT_PATH = BASE_DIR / "ontology" / "review" / "agri-db-profile.json"
TOP_N = 10
MAX_ENUM_CARDINALITY = 100


def quote_identifier(value: str) -> str:
    """仅用于 SQLite 系统表返回的标识符。"""
    return '"' + value.replace('"', '""') + '"'


def json_default(value: Any) -> str:
    return str(value)


def profile_database(db_path: Path) -> dict:
    if not db_path.is_file():
        raise FileNotFoundError(f"SQLite 数据库不存在：{db_path}")

    connection_string = f"sqlite:///{db_path.resolve().as_posix()}"
    ingestor = DBIngestor()
    schema = ingestor.analyze_schema(connection_string)
    schema_by_name = {table["name"]: table for table in schema["tables"]}

    conn = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tables = []
        for table_name in sorted(schema_by_name):
            table_schema = schema_by_name[table_name]
            quoted_table = quote_identifier(table_name)
            row_count = conn.execute(f"SELECT count(*) FROM {quoted_table}").fetchone()[0]
            column_names = [column["name"] for column in table_schema["columns"]]
            stats_sql = []
            for column in column_names:
                quoted = quote_identifier(column)
                alias = quote_identifier(column)
                stats_sql.append(f"count({quoted}) AS {alias}")
            non_null_counts = (
                dict(conn.execute(
                    f"SELECT {', '.join(stats_sql)} FROM {quoted_table}").fetchone())
                if column_names else {}
            )

            columns = []
            for column in table_schema["columns"]:
                name = column["name"]
                quoted_column = quote_identifier(name)
                non_null = int(non_null_counts.get(name, 0))
                distinct = int(conn.execute(
                    f"SELECT count(DISTINCT {quoted_column}) FROM {quoted_table}"
                ).fetchone()[0])
                item = {
                    **column,
                    "non_null_count": non_null,
                    "null_count": row_count - non_null,
                    "null_rate": round((row_count - non_null) / row_count, 6)
                    if row_count else 0.0,
                    "distinct_count": distinct,
                    "is_unique_candidate": row_count > 0 and non_null == row_count
                    and distinct == row_count,
                    "top_values": [],
                }
                declared_type = str(column.get("type", "")).upper()
                if (row_count and distinct <= MAX_ENUM_CARDINALITY
                        and not any(token in declared_type for token in ("INT", "REAL", "FLOA", "DOUB"))):
                    rows = conn.execute(
                        f"""SELECT {quoted_column} AS value, count(*) AS n
                            FROM {quoted_table}
                            WHERE {quoted_column} IS NOT NULL
                            GROUP BY {quoted_column}
                            ORDER BY n DESC, value LIMIT ?""", (TOP_N,)).fetchall()
                    item["top_values"] = [
                        {"value": row["value"], "count": row["n"]} for row in rows
                    ]
                columns.append(item)

            sample = ingestor.export_table(connection_string, table_name, limit=5)
            tables.append({
                "name": table_name,
                "row_count": row_count,
                "columns": columns,
                "primary_keys": table_schema.get("primary_keys", []),
                "candidate_primary_keys": [
                    column["name"] for column in columns if column["is_unique_candidate"]
                ],
                "indexes": table_schema.get("indexes", []),
                "sample_rows": sample.rows,
            })

        # SQLite 中未声明 FK；只采用明确的业务命名，避免把各表自增 id 误判为互引。
        reference_map = {
            "file_id": ("dim_file", "id"),
            "sheet_id": ("dim_sheet", "id"),
            "template_id": ("dim_template", "id"),
            "household_id": ("dim_household", "id"),
            "subject_id": ("dim_subject", "id"),
            "grower_id": ("dim_big_grower", "id"),
            "category_code": ("dim_category", "code"),
            "duplicate_of": ("dim_file", "id"),
        }
        candidate_foreign_keys = []
        for table in tables:
            for column in table["columns"]:
                name = column["name"]
                reference = reference_map.get(name)
                if not reference or reference[0] == table["name"]:
                    continue
                target_table, target_column = reference
                orphan_count = conn.execute(
                    f"""SELECT count(*) FROM {quote_identifier(table['name'])} AS s
                        LEFT JOIN {quote_identifier(target_table)} AS t
                          ON s.{quote_identifier(name)} = t.{quote_identifier(target_column)}
                        WHERE s.{quote_identifier(name)} IS NOT NULL
                          AND t.{quote_identifier(target_column)} IS NULL"""
                ).fetchone()[0]
                candidate_foreign_keys.append({
                    "table": table["name"], "column": name,
                    "candidates": [f"{target_table}.{target_column}"],
                    "basis": "业务字段命名",
                    "orphan_count": int(orphan_count),
                })

        return {
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "generator": {"name": "Semantica DBIngestor", "version": semantica_version},
            "source": {"path": str(db_path), "bytes": db_path.stat().st_size},
            "analysis": schema.get("analysis", {}),
            "tables": tables,
            "foreign_keys": schema.get("foreign_keys", []),
            "candidate_foreign_keys": candidate_foreign_keys,
        }
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path,
                        default=Path(os.environ.get("LYG_SOURCE_DB", str(DEFAULT_DB))))
    parser.add_argument("--output", type=Path, default=OUTPUT_PATH)
    args = parser.parse_args()

    profile = profile_database(args.db)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(profile, ensure_ascii=False, indent=2, default=json_default) + "\n",
        encoding="utf-8")
    print(f"已画像 {len(profile['tables'])} 张表：{args.output}")
    for table in profile["tables"]:
        print(f"  {table['name']}: {table['row_count']} 行，{len(table['columns'])} 列")


if __name__ == "__main__":
    main()
