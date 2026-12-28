"""用大模型为政策条款标注类型与关联概念。

设计要点（对应 design/05_llm_capability.md）：
    1. 关闭深度思考：实测开启时延 32.4s，关闭 2.6s；
    2. 温度固定为 0，保证可复现；
    3. 输出必须通过枚举白名单校验，不合规进入复核队列，不直接入库；
    4. 每次调用记录 prompt 版本、模型、原始输出，写入 prov_records。

运行：
    set ARK_API_KEY=... && .venv/Scripts/python.exe lyg_ingest/extract_clauses_llm.py --limit 10
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

DEFAULT_DSN = "postgresql://postgres:grain_kg_local_dev@127.0.0.1:5432/lyg_kg"
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "https://ark.cn-beijing.volces.com/api/plan/v3")
LLM_MODEL = os.environ.get("LLM_MODEL", "doubao-seed-2-1-pro-260915")
PROMPT_ID = "clause_labeling"
PROMPT_VERSION = "v1"
BATCH_SIZE = 5
MAX_RETRIES = 2
REQUEST_TIMEOUT = 90

BASE_DIR = Path(__file__).resolve().parent.parent
VOCAB_DIR = BASE_DIR / "ontology" / "vocab"


def load_vocab_concepts(path: Path, uri_prefix: str) -> tuple:
    """从受控词表加载规范标签与别名映射。

    返回（规范标签, 可接受标签, 别名->规范标签）。白名单以词表为准，
    别名在入库前归一化为规范值，满足数据库 CHECK 约束。
    """
    from rdflib import RDF, Graph
    from rdflib.namespace import SKOS

    graph = Graph()
    graph.parse(path, format="turtle")
    canonical: set = set()
    accepted: set = set()
    alias_map: dict = {}
    for concept in graph.subjects(RDF.type, SKOS.Concept):
        if not str(concept).startswith(uri_prefix):
            continue
        primaries = {str(label) for label in graph.objects(concept, SKOS.prefLabel)
                     if getattr(label, "language", None) == "zh"}
        canonical |= primaries
        accepted |= primaries
        canonical_value = sorted(primaries)[0] if primaries else None
        for label in graph.objects(concept, SKOS.altLabel):
            if getattr(label, "language", None) not in ("zh", None):
                continue
            text = str(label)
            accepted.add(text)
            if canonical_value:
                alias_map.setdefault(text, canonical_value)
    return canonical, accepted, alias_map


CLAUSE_TYPES, CLAUSE_ACCEPTED, CLAUSE_ALIAS = load_vocab_concepts(
    VOCAB_DIR / "policy_instrument.skos.ttl", "https://w3id.org/lyg/vocab/clause_type/")
COMMODITIES, COMMODITY_ACCEPTED, _ = load_vocab_concepts(
    VOCAB_DIR / "commodity.skos.ttl", "https://w3id.org/lyg/vocab/commodity/")
INSTRUMENTS, INSTRUMENT_ACCEPTED, _ = load_vocab_concepts(
    VOCAB_DIR / "policy_instrument.skos.ttl", "https://w3id.org/lyg/vocab/instrument/")

SYSTEM_PROMPT = (
    "你是粮油政策条款标注器。对给定的每条政策条款，输出一个 JSON 对象，"
    "字段为：id（原样返回）、clause_type（只能取：" + "、".join(sorted(CLAUSE_TYPES)) + "）、"
    "commodities（粮油品种数组，只能取：" + "、".join(sorted(COMMODITIES)) + "）、"
    "instruments（政策工具数组，只能取：" + "、".join(sorted(INSTRUMENTS)) + "）。"
    "条款未涉及品种或工具时给空数组，不要臆造。"
    "只输出 JSON 数组，不要输出解释、不要使用 markdown 代码块。"
)


def now_iso() -> str:
    """当前时间字符串。"""
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def call_model(items: list[dict], api_key: str) -> tuple[str, dict]:
    """调用 OpenAI 兼容接口，返回原始文本与用量信息。"""
    payload = {
        "model": LLM_MODEL,
        "max_tokens": 2048,
        "temperature": 0,
        "thinking": {"type": "disabled"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(items, ensure_ascii=False)},
        ],
    }
    request = urllib.request.Request(
        f"{LLM_BASE_URL}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        data = json.loads(response.read())
    text = data["choices"][0]["message"]["content"]
    usage = data.get("usage", {})
    return text, {"model": data.get("model"), "usage": usage}


def parse_json_array(text: str) -> list[dict] | None:
    """解析模型输出，容忍代码块包裹。"""
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("[")
    end = cleaned.rfind("]")
    if start < 0 or end < 0:
        return None
    try:
        parsed = json.loads(cleaned[start:end + 1])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, list) else None


def validate(item: dict) -> tuple[bool, str | None, str]:
    """校验枚举白名单并归一化条款类型。

    别名（如"应当"）映射为规范值（"要求"），否则会违反数据库 CHECK 约束。
    """
    raw_type = item.get("clause_type")
    clause_type = CLAUSE_ALIAS.get(raw_type, raw_type)
    if clause_type not in CLAUSE_TYPES:
        return False, None, f"clause_type 不在枚举内: {raw_type}"
    for commodity in item.get("commodities") or []:
        if commodity not in COMMODITY_ACCEPTED:
            return False, None, f"未知品种: {commodity}"
    for instrument in item.get("instruments") or []:
        if instrument not in INSTRUMENT_ACCEPTED:
            return False, None, f"未知工具: {instrument}"
    return True, clause_type, ""


def fetch_pending(conn, limit: int) -> list[dict]:
    """取出待标注条款。"""
    with conn.cursor() as cur:
        cur.execute(
            """SELECT id, clause_no, clause_text
               FROM clauses
               WHERE clause_type IS NULL
               ORDER BY document_id, id
               LIMIT %s""",
            (limit,),
        )
        return cur.fetchall()


def main() -> None:
    """执行抽取。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    args = parser.parse_args()

    api_key = os.environ.get("ARK_API_KEY", "").strip()
    if not api_key:
        print("缺少 ARK_API_KEY 环境变量")
        sys.exit(1)

    stats = {"ok": 0, "rejected": 0, "failed": 0, "batches": 0}

    with psycopg.connect(args.dsn, row_factory=dict_row) as conn:
        pending = fetch_pending(conn, args.limit)
        print(f"待标注 {len(pending)} 条，模型 {LLM_MODEL}，批大小 {BATCH_SIZE}")

        for start in range(0, len(pending), BATCH_SIZE):
            batch = pending[start:start + BATCH_SIZE]
            payload = [{"id": row["id"], "clause_no": row["clause_no"],
                        "text": row["clause_text"][:800]} for row in batch]
            started = time.perf_counter()
            text, meta = "", {}
            for attempt in range(MAX_RETRIES + 1):
                try:
                    text, meta = call_model(payload, api_key)
                    break
                except (urllib.error.URLError, TimeoutError, KeyError) as exc:
                    if attempt == MAX_RETRIES:
                        stats["failed"] += len(batch)
                        print(f"  批次失败: {type(exc).__name__}")
                        text = ""
                        break
                    time.sleep(2)

            results = parse_json_array(text) if text else None
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            if results is None:
                stats["failed"] += len(batch)
                print(f"  批次解析失败，原始输出前 80 字: {text[:80]}")
                continue

            by_id = {str(item.get("id")): item for item in results}
            with conn.cursor() as cur:
                for row in batch:
                    item = by_id.get(row["id"])
                    if not item:
                        stats["failed"] += 1
                        continue
                    ok, clause_type, reason = validate(item)
                    if ok:
                        cur.execute(
                            "UPDATE clauses SET clause_type = %s WHERE id = %s",
                            (clause_type, row["id"]),
                        )
                        stats["ok"] += 1
                    else:
                        cur.execute(
                            """INSERT INTO review_queue (id, entity_type, payload, reason)
                               VALUES (%s, 'clause', %s, %s)
                               ON CONFLICT (id) DO NOTHING""",
                            (f"rq-{row['id'].rsplit('/', 1)[-1]}-{int(time.time())}",
                             json.dumps({"clause_id": row["id"], "model_output": item,
                                         "text": row["clause_text"][:500]}, ensure_ascii=False),
                             reason),
                        )
                        stats["rejected"] += 1

                    cur.execute(
                        """INSERT INTO prov_records
                               (entity_id, activity_id, agent_id, source_doc_id,
                                prompt_version, model, output_raw, confidence)
                           VALUES (%s, %s, %s, NULL, %s, %s, %s, NULL)""",
                        (row["id"], f"llm-{PROMPT_ID}-{PROMPT_VERSION}",
                         "lyg-llm-extractor", PROMPT_VERSION,
                         meta.get("model") or LLM_MODEL,
                         json.dumps(item, ensure_ascii=False)),
                    )
            conn.commit()
            stats["batches"] += 1
            usage = meta.get("usage", {})
            print(f"  批次 {stats['batches']}: ok={stats['ok']} rejected={stats['rejected']} "
                  f"failed={stats['failed']} {elapsed_ms}ms tokens={usage.get('total_tokens')}")

    print("\n=== 抽取完成 ===")
    print(f"成功 {stats['ok']}，枚举不合规 {stats['rejected']}，失败 {stats['failed']}")


if __name__ == "__main__":
    main()