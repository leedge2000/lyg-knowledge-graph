"""把抓取的政策样例导入 lyg_kg。

处理链路：
    样例 JSON → documents（sha256 去重）→ policies（扩展属性）
              → document_contents（段落级文本块）
              → clauses（条款切分结果）
              → prov_records（PROV 溯源，规则版本与字符偏移）

幂等：以 documents.sha256 唯一约束为准，重复运行不产生重复数据。

运行：
    .venv/Scripts/python.exe lyg_ingest/import_policy_samples.py
"""

from __future__ import annotations

import hashlib
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent.parent
SAMPLE_DIR = BASE_DIR / "samples" / "policy"
DEFAULT_DSN = "postgresql://postgres:grain_kg_local_dev@127.0.0.1:5432/lyg_kg"
SOURCE_ID = "src-lswz"
SOURCE_NAME = "国家粮食和物资储备局"
SPLIT_RULE_VERSION = "split-rules-1.0.0"
AGENT_ID = "lyg-splitter-v1"


def now_iso() -> str:
    """当前时间，带时区。"""
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def normalize_level(title: str) -> str | None:
    """依据标题推断政策层级。"""
    if "条例" in title:
        return "国家级"
    if "国家粮食和物资储备局" in title:
        return "部委级"
    return None


def doc_identifier(record: dict) -> str:
    """生成稳定的文档 URI。

    无文号时退化为内容指纹前缀，保证同一文件重复导入得到同一标识。
    """
    return f"lyg-data:policy/{record['sha256'][:16]}"


def split_paragraphs(content: str) -> list[dict]:
    """把正文按段落切块，累计字符偏移。"""
    blocks = []
    offset = 0
    for line in content.split("\n"):
        text = line.strip()
        if text:
            blocks.append({"text": text, "char_offset": offset})
        offset += len(line) + 1
    return blocks


def load_samples() -> list[dict]:
    """读取全部政策样例，按 sha256 去重。"""
    seen = set()
    records = []
    for path in sorted(SAMPLE_DIR.glob("policy_*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["sha256"] in seen:
            continue
        seen.add(data["sha256"])
        records.append(data)
    return records


def import_samples(dsn: str) -> dict:
    """执行导入，返回统计结果。"""
    job_id = f"job-policy-{uuid.uuid4().hex[:8]}"
    stats = {"documents": 0, "skipped": 0, "clauses": 0, "contents": 0, "prov": 0}

    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO source_registry
                       (id, source_name, authority_level, category, fetch_url)
                   VALUES (%s, %s, 'official', 'policy', %s)
                   ON CONFLICT (id) DO UPDATE SET source_name = EXCLUDED.source_name""",
                (SOURCE_ID, SOURCE_NAME, "https://www.lswz.gov.cn/html/zcfb/"),
            )

            cur.execute(
                """INSERT INTO ingest_jobs (id, source_type, category, status, progress, started_at)
                   VALUES (%s, 'file', 'policy', 'running', %s, now())""",
                (job_id, json.dumps({"stage": "import", "percent": 0})),
            )

            samples = load_samples()
            for index, record in enumerate(samples, start=1):
                sha256 = record["sha256"]
                doc_id = doc_identifier(record)

                cur.execute("SELECT id FROM documents WHERE sha256 = %s", (sha256,))
                existing = cur.fetchone()
                if existing:
                    stats["skipped"] += 1
                    continue

                published_hint = record.get("published_hint")
                cur.execute(
                    """INSERT INTO documents
                           (id, sha256, file_name, mime, category, source_id, doc_number, title,
                            publisher, issued_date, status, raw_path, properties)
                       VALUES (%s, %s, %s, 'text/html', 'policy', %s, %s, %s, %s, %s,
                               '待确认', %s, %s)""",
                    (
                        doc_id,
                        sha256,
                        Path(record["raw_file"]).name,
                        SOURCE_ID,
                        record.get("doc_number"),
                        record.get("title"),
                        SOURCE_NAME,
                        published_hint,
                        record["raw_file"],
                        json.dumps({
                            "doc_type": record.get("doc_type"),
                            "extraction_status": record.get("extraction_status"),
                            "source_url": record.get("source_url"),
                            "issued_date_source": "page_date_hint",
                            "fetched_at": record.get("fetched_at"),
                        }, ensure_ascii=False),
                    ),
                )
                stats["documents"] += 1

                cur.execute(
                    """INSERT INTO policies
                           (id, doc_no, level, issued_date, status, issuing_authority_id)
                       VALUES (%s, %s, %s, %s, '待确认', NULL)
                       ON CONFLICT (id) DO NOTHING""",
                    (doc_id, record.get("doc_number"), normalize_level(record.get("title", "")), published_hint),
                )

                for block in split_paragraphs(record.get("content", "")):
                    cur.execute(
                        """INSERT INTO document_contents (document_id, page_no, char_offset, text)
                           VALUES (%s, NULL, %s, %s)""",
                        (doc_id, block["char_offset"], block["text"]),
                    )
                    stats["contents"] += 1

                for order_no, clause in enumerate(record.get("clauses", []), start=1):
                    clause_id = f"{doc_id}/clause-{order_no:02d}"
                    char_start = clause.get("char_start")
                    cur.execute(
                        """INSERT INTO clauses
                               (id, document_id, clause_no, clause_text, clause_type,
                                char_start, char_end, review_state)
                           VALUES (%s, %s, %s, %s, NULL, %s, %s, 'pending')
                           ON CONFLICT (id) DO NOTHING""",
                        (
                            clause_id, doc_id, clause["clause_no"], clause["clause_text"],
                            char_start, clause.get("char_end"),
                        ),
                    )
                    stats["clauses"] += 1

                    cur.execute(
                        """INSERT INTO prov_records
                               (entity_id, activity_id, agent_id, source_doc_id,
                                char_offset, rule_version)
                           VALUES (%s, %s, %s, %s, %s, %s)""",
                        (clause_id, job_id, AGENT_ID, doc_id, char_start, SPLIT_RULE_VERSION),
                    )
                    stats["prov"] += 1

                cur.execute(
                    "UPDATE ingest_jobs SET progress = %s WHERE id = %s",
                    (json.dumps({"stage": "import", "percent": round(index / len(samples) * 100)}), job_id),
                )

            cur.execute(
                """INSERT INTO job_steps (job_id, stage, status, started_at, ended_at)
                   VALUES (%s, 'import', 'succeeded', now(), now())""",
                (job_id,),
            )
            cur.execute(
                """UPDATE ingest_jobs
                   SET status = 'succeeded', progress = %s, finished_at = now()
                   WHERE id = %s""",
                (json.dumps({"stage": "done", "percent": 100}), job_id),
            )
        conn.commit()

    stats["job_id"] = job_id
    return stats


def main() -> None:
    """入口。"""
    dsn = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DSN
    print(f"目标库: {dsn.split('@')[-1]}")
    print(f"样例目录: {SAMPLE_DIR}")
    result = import_samples(dsn)
    print("\n=== 导入完成 ===")
    print(f"新增文档 {result['documents']}，跳过已存在 {result['skipped']}")
    print(f"条款 {result['clauses']}，文本块 {result['contents']}，溯源记录 {result['prov']}")
    print(f"任务号 {result['job_id']}")


if __name__ == "__main__":
    main()