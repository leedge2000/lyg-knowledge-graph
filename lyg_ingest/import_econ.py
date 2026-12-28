"""接入农业经济数据：统计公报（LLM 抽取）+ 世界银行指标（直接映射）。

为什么优先做这一类：
    政策图谱已通，但经济指标表为空，"政策影响价格/产量"这类关联无法验证。
    先接入产量与面积两类核心指标，让政策与指标在图上有共同的品种节点。

数据来源：
    samples/econ/gb2022.json、gb2023.json       国家统计局统计公报（LLM 抽取）
    samples/global/worldbank_chn_cereal.json     世界银行谷物生产指数（结构化）

校验规则：
    指标名、单位必须在白名单内；数值必须在合理区间；年份必须在 2000-2030。
    不通过的不入库，写入 review_queue 并记录原因。

运行：
    set ARK_API_KEY=... && .venv/Scripts/python.exe lyg_ingest/import_econ.py
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent.parent
SAMPLE_DIR = BASE_DIR / "samples"
DEFAULT_DSN = "postgresql://postgres:grain_kg_local_dev@127.0.0.1:5432/lyg_kg"

LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "https://ark.cn-beijing.volces.com/api/plan/v3")
LLM_MODEL = os.environ.get("LLM_MODEL", "doubao-seed-2-1-pro-260915")
PROMPT_VERSION = "econ-extract-v1"

REGION_CN = "lyg-data:region/china"
COMMODITY_GRAIN = "lyg-data:commodity/grain"
INDICATOR_ENTITIES = {
    "粮食产量": ("lyg-data:indicator/grain-production", "GRAIN_PRODUCTION", "万吨"),
    "粮食播种面积": ("lyg-data:indicator/grain-sown-area", "GRAIN_SOWN_AREA", "万公顷"),
}

ALLOWED_INDICATORS = set(INDICATOR_ENTITIES)
ALLOWED_UNITS = {"万吨", "万公顷"}
VALUE_RANGES = {"万吨": (10000.0, 100000.0), "万公顷": (5000.0, 30000.0)}

SYSTEM_PROMPT = (
    "从给定的中国统计公报段落中提取粮食相关指标。只输出 JSON 数组，不要解释。"
    "每项字段：indicator（只能取：粮食产量、粮食播种面积）、value（数字，不带千分位）、"
    "unit（粮食产量用万吨，粮食播种面积用万公顷）、year（四位整数）。"
    "段落中没有明确数值时输出空数组。"
)


def now_iso() -> str:
    """当前时间。"""
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def call_llm(paragraph: str, year_hint: int, api_key: str) -> tuple[list | None, dict]:
    """调用模型抽取段落中的指标。"""
    payload = {
        "model": LLM_MODEL,
        "max_tokens": 512,
        "temperature": 0,
        "thinking": {"type": "disabled"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"年份提示：{year_hint}\n段落：{paragraph[:900]}"},
        ],
    }
    request = urllib.request.Request(
        f"{LLM_BASE_URL}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=90) as response:
        data = json.loads(response.read())
    text = data["choices"][0]["message"]["content"].strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end < 0:
        return None, {"model": data.get("model")}
    try:
        parsed = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None, {"model": data.get("model")}
    return parsed if isinstance(parsed, list) else None, {"model": data.get("model")}


def validate(item: dict) -> tuple[bool, str]:
    """校验指标、单位、数值区间与年份。"""
    indicator = item.get("indicator")
    unit = item.get("unit")
    value = item.get("value")
    year = item.get("year")
    if indicator not in ALLOWED_INDICATORS:
        return False, f"指标不在白名单: {indicator}"
    if unit not in ALLOWED_UNITS:
        return False, f"单位不在白名单: {unit}"
    if not isinstance(value, (int, float)):
        return False, f"数值类型错误: {value!r}"
    low, high = VALUE_RANGES[unit]
    if not (low <= float(value) <= high):
        return False, f"数值超出合理区间 {low}-{high}: {value}"
    if not isinstance(year, int) or not (2000 <= year <= 2030):
        return False, f"年份异常: {year}"
    return True, ""


def upsert_reference_entities(cur) -> None:
    """建立地区、品种、指标实体，作为观测值的关联锚点。"""
    cur.execute(
        """INSERT INTO entities (id, entity_type, pref_label, properties)
           VALUES (%s, 'lyg:Region', '中国', '{}'::jsonb)
           ON CONFLICT (id) DO NOTHING""", (REGION_CN,))
    cur.execute(
        """INSERT INTO entities (id, entity_type, pref_label, properties)
           VALUES (%s, 'lyg:Commodity', '粮食作物', '{}'::jsonb)
           ON CONFLICT (id) DO NOTHING""", (COMMODITY_GRAIN,))
    for label, (entity_id, code, unit) in INDICATOR_ENTITIES.items():
        cur.execute(
            """INSERT INTO entities (id, entity_type, pref_label, properties)
               VALUES (%s, 'lyg-econ:EconomicIndicator', %s, %s)
               ON CONFLICT (id) DO NOTHING""",
            (entity_id, label, json.dumps({"indicator_code": code, "unit": unit},
                                          ensure_ascii=False)))


def import_bulletins(conn, api_key: str, stats: dict) -> None:
    """从统计公报抽取指标。"""
    for filename, year in (("econ/gb2023.json", 2023), ("econ/gb2022.json", 2022)):
        path = SAMPLE_DIR / filename
        if not path.exists():
            continue
        record = json.loads(path.read_text(encoding="utf-8"))
        paragraphs = record.get("grain_paragraphs") or []
        if not paragraphs:
            continue

        doc_id = f"lyg-data:econ/{record['sha256'][:16]}"
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO documents
                       (id, sha256, file_name, mime, category, source_id, title,
                        publisher, issued_date, status, properties)
                   VALUES (%s, %s, %s, 'text/html', 'econ', 'src-nbs', %s, '国家统计局', %s,
                           '现行', %s)
                   ON CONFLICT (sha256) DO NOTHING""",
                (doc_id, record["sha256"], Path(record["raw_file"]).name,
                 record["title"], f"{year + 1}-02-28",
                 json.dumps({"source_url": record["source_url"]}, ensure_ascii=False)))

        for paragraph in paragraphs:
            results, meta = call_llm(paragraph, year, api_key)
            stats["llm_calls"] += 1
            time.sleep(0.5)
            if results is None:
                stats["failed"] += 1
                continue
            with conn.cursor() as cur:
                for item in results:
                    ok, reason = validate(item)
                    if not ok:
                        stats["rejected"] += 1
                        cur.execute(
                            """INSERT INTO review_queue (id, entity_type, payload, reason)
                               VALUES (%s, 'observation', %s, %s)
                               ON CONFLICT (id) DO NOTHING""",
                            (f"rq-econ-{hashlib.md5(json.dumps(item, sort_keys=True).encode()).hexdigest()[:12]}",
                             json.dumps({"item": item, "paragraph": paragraph[:300]},
                                        ensure_ascii=False), reason))
                        continue

                    indicator_entity, code, unit = INDICATOR_ENTITIES[item["indicator"]]
                    observation_id = f"lyg-data:observation/{code.lower()}-{item['year']}-CN"
                    cur.execute(
                        """INSERT INTO entities (id, entity_type, pref_label, properties)
                           VALUES (%s, 'lyg-econ:Observation', %s, %s)
                           ON CONFLICT (id) DO NOTHING""",
                        (observation_id, f"{item['indicator']}{item['year']}",
                         json.dumps({"value": item["value"], "unit": unit}, ensure_ascii=False)))
                    cur.execute(
                        """INSERT INTO observations
                               (id, indicator_code, region_id, commodity_id, period, value,
                                unit, caliber, source_document_id)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, '国家统计局年度统计公报', %s)
                           ON CONFLICT (id) DO NOTHING""",
                        (observation_id, code, REGION_CN, COMMODITY_GRAIN,
                         str(item["year"]), float(item["value"]), unit, doc_id))
                    if cur.rowcount:
                        stats["observations"] += 1

                    for rel_type, target in (("lyg-econ:observes", indicator_entity),
                                             ("lyg-econ:observed_in", REGION_CN),
                                             ("lyg-econ:observed_commodity", COMMODITY_GRAIN)):
                        cur.execute(
                            """INSERT INTO relationships (id, source_id, target_id, rel_type)
                               VALUES (%s, %s, %s, %s)
                               ON CONFLICT (id) DO NOTHING""",
                            (f"{observation_id}--{rel_type.split(':')[-1]}--{target.rsplit('/', 1)[-1]}",
                             observation_id, target, rel_type))

                    cur.execute(
                        """INSERT INTO prov_records
                               (entity_id, activity_id, agent_id, source_doc_id,
                                prompt_version, model, output_raw)
                           VALUES (%s, %s, 'lyg-llm-extractor', %s, %s, %s, %s)""",
                        (observation_id, f"llm-econ-{PROMPT_VERSION}", doc_id,
                         PROMPT_VERSION, meta.get("model"),
                         json.dumps(item, ensure_ascii=False)))
            conn.commit()


def import_worldbank(conn, stats: dict) -> None:
    """导入世界银行谷物生产指数。"""
    path = SAMPLE_DIR / "global/worldbank_chn_cereal.json"
    if not path.exists():
        return
    record = json.loads(path.read_text(encoding="utf-8"))
    observations = record.get("observations") or []
    if not observations:
        return

    indicator_entity = "lyg-data:indicator/cereal-production-index"
    doc_id = f"lyg-data:global/{record['sha256'][:16]}"
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO documents
                   (id, sha256, file_name, mime, category, source_id, title,
                    publisher, status, properties)
               VALUES (%s, %s, %s, 'application/json', 'global', 'src-worldbank', %s,
                       '世界银行', '现行', %s)
               ON CONFLICT (sha256) DO NOTHING""",
            (doc_id, record["sha256"], Path(record["raw_file"]).name, record["title"],
             json.dumps({"source_url": record["source_url"]}, ensure_ascii=False)))
        cur.execute(
            """INSERT INTO entities (id, entity_type, pref_label, properties)
               VALUES (%s, 'lyg-econ:EconomicIndicator', '谷物生产指数', %s)
               ON CONFLICT (id) DO NOTHING""",
            (indicator_entity,
             json.dumps({"indicator_code": "CEREAL_PRODUCTION_INDEX", "unit": "index",
                         "caliber": "世界银行，2014-2016=100"}, ensure_ascii=False)))

        for row in observations:
            if row.get("value") is None or not row.get("date"):
                continue
            observation_id = f"lyg-data:observation/cereal-index-{row['date']}-CN"
            cur.execute(
                """INSERT INTO entities (id, entity_type, pref_label, properties)
                   VALUES (%s, 'lyg-econ:Observation', %s, %s)
                   ON CONFLICT (id) DO NOTHING""",
                (observation_id, f"谷物生产指数{row['date']}",
                 json.dumps({"value": row["value"]}, ensure_ascii=False)))
            cur.execute(
                """INSERT INTO observations
                       (id, indicator_code, region_id, commodity_id, period, value,
                        unit, caliber, source_document_id)
                   VALUES (%s, 'CEREAL_PRODUCTION_INDEX', %s, %s, %s, %s, 'index',
                           '世界银行，2014-2016=100', %s)
                   ON CONFLICT (id) DO NOTHING""",
                (observation_id, REGION_CN, COMMODITY_GRAIN,
                 str(row["date"]), float(row["value"]), doc_id))
            if cur.rowcount:
                stats["observations"] += 1
            cur.execute(
                """INSERT INTO relationships (id, source_id, target_id, rel_type)
                   VALUES (%s, %s, %s, 'lyg-econ:observes')
                   ON CONFLICT (id) DO NOTHING""",
                (f"{observation_id}--observes--cereal-production-index",
                 observation_id, indicator_entity))
    conn.commit()


def main() -> None:
    """执行接入。"""
    dsn = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DSN
    api_key = os.environ.get("ARK_API_KEY", "").strip()

    stats = {"observations": 0, "rejected": 0, "failed": 0, "llm_calls": 0}

    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO source_registry (id, source_name, authority_level, category, fetch_url)
                   VALUES ('src-nbs', '国家统计局', 'official', 'econ', 'https://www.stats.gov.cn/')
                   ON CONFLICT (id) DO NOTHING""")
            cur.execute(
                """INSERT INTO source_registry (id, source_name, authority_level, category, fetch_url)
                   VALUES ('src-worldbank', '世界银行', 'international', 'global',
                           'https://api.worldbank.org/')
                   ON CONFLICT (id) DO NOTHING""")
            upsert_reference_entities(cur)
        conn.commit()

        if api_key:
            import_bulletins(conn, api_key, stats)
        else:
            print("未提供 ARK_API_KEY，跳过公报抽取，仅导入世界银行数据")

        import_worldbank(conn, stats)

    print("\n=== 经济数据接入完成 ===")
    print(f"新增观测值 {stats['observations']}，模型调用 {stats['llm_calls']}，"
          f"校验拒绝 {stats['rejected']}，失败 {stats['failed']}")


if __name__ == "__main__":
    main()