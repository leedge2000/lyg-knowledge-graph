"""全球农业情报入库：FAO 谷物供需简报（LLM 抽取）+ 来源实体。

数据特征：
    FAO 页面正文含真实全球供需数据，如稻米产量 552.0 百万吨、
    2026/27 全球谷物利用量 2971 百万吨、期末库存增加 17.2 百万吨。
    这些都是市场年度口径，必须与国内统计年度区分，故 caliber 显式标注来源。

校验：
    指标名白名单、数值区间、期间格式；不通过的不入库。

运行：
    set ARK_API_KEY=... && .venv/Scripts/python.exe lyg_ingest/import_global.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent.parent
SAMPLE_PATH = BASE_DIR / "samples" / "global" / "fao_wfs.json"
DEFAULT_DSN = "postgresql://postgres:grain_kg_local_dev@127.0.0.1:5432/lyg_kg"

LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "https://ark.cn-beijing.volces.com/api/plan/v3")
LLM_MODEL = os.environ.get("LLM_MODEL", "doubao-seed-2-1-pro-260915")
PROMPT_VERSION = "global-extract-v1"

REGION_WORLD = "lyg-data:region/world"
COMMODITY_GRAIN = "lyg-data:commodity/grain"
SOURCE_FAO = "lyg-data:global/fao"

INDICATORS = {
    "WORLD_RICE_PRODUCTION": ("lyg-data:indicator/world-rice-production", "全球稻米产量", "百万吨"),
    "WORLD_CEREAL_UTILIZATION": ("lyg-data:indicator/world-cereal-utilization", "全球谷物利用量", "百万吨"),
    "WORLD_CEREAL_STOCKS": ("lyg-data:indicator/world-cereal-stocks", "全球谷物库存", "百万吨"),
}
ALLOWED = set(INDICATORS)
VALUE_RANGE = (100.0, 5000.0)
PERIOD_PATTERN = re.compile(r"^(20\d{2}(/\d{2})?)$")

SYSTEM_PROMPT = (
    "从 FAO 谷物供需简报中提取全球指标。只输出 JSON 数组，不要解释。"
    "每项字段：indicator（只能取：WORLD_RICE_PRODUCTION、WORLD_CEREAL_UTILIZATION、"
    "WORLD_CEREAL_STOCKS）、value（数字，单位为百万吨，不带千分位）、"
    "period（统计期间，如 2026/27 或 2027）、evidence（原文短句，不超过 60 字）。"
    "只提取明确给出数值的指标，没有则输出空数组。"
)


def call_llm(text: str, api_key: str) -> tuple[list | None, dict]:
    """调用模型抽取。"""
    payload = {
        "model": LLM_MODEL,
        "max_tokens": 800,
        "temperature": 0,
        "thinking": {"type": "disabled"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": text[:4000]},
        ],
    }
    request = urllib.request.Request(
        f"{LLM_BASE_URL}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        data = json.loads(response.read())
    text_out = data["choices"][0]["message"]["content"].strip()
    text_out = re.sub(r"^```(?:json)?\s*", "", text_out)
    text_out = re.sub(r"\s*```$", "", text_out)
    start, end = text_out.find("["), text_out.rfind("]")
    if start < 0 or end < 0:
        return None, {"model": data.get("model")}
    try:
        parsed = json.loads(text_out[start:end + 1])
    except json.JSONDecodeError:
        return None, {"model": data.get("model")}
    return parsed if isinstance(parsed, list) else None, {"model": data.get("model")}


def validate(item: dict) -> tuple[bool, str]:
    """校验指标、数值、期间与语义一致性。

    数值区间只能拦住数量级错误；品种归属错误必须靠 evidence 与指标名的
    作物词一致性来判断（实测出现过把"rice reserves"标成全球谷物库存的情况）。
    """
    if item.get("indicator") not in ALLOWED:
        return False, f"指标不在白名单: {item.get('indicator')}"
    value = item.get("value")
    if not isinstance(value, (int, float)):
        return False, f"数值类型错误: {value!r}"
    if not (VALUE_RANGE[0] <= float(value) <= VALUE_RANGE[1]):
        return False, f"数值超出区间 {VALUE_RANGE}: {value}"
    period = str(item.get("period") or "")
    if not PERIOD_PATTERN.match(period):
        return False, f"期间格式异常: {period}"

    evidence = str(item.get("evidence") or "").lower()
    indicator = str(item.get("indicator"))
    for crop, token in (("rice", "RICE"), ("wheat", "WHEAT"), ("maize", "MAIZE")):
        if crop in evidence and token not in indicator:
            return False, f"语义不一致：依据提到 {crop}，但指标为 {indicator}"
    return True, ""


def main() -> None:
    """执行入库。"""
    dsn = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DSN
    api_key = os.environ.get("ARK_API_KEY", "").strip()
    if not api_key:
        print("缺少 ARK_API_KEY")
        sys.exit(1)

    record = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    stats = {"observations": 0, "rejected": 0, "events": 0}
    doc_id = f"lyg-data:global/{record['sha256'][:16]}"

    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO source_registry (id, source_name, authority_level, category, fetch_url)
                   VALUES ('src-fao', '联合国粮农组织', 'international', 'global',
                           'https://www.fao.org/worldfoodsituation/')
                   ON CONFLICT (id) DO NOTHING""")

            cur.execute(
                """INSERT INTO documents
                       (id, sha256, file_name, mime, category, source_id, title,
                        publisher, status, raw_path, properties)
                   VALUES (%s, %s, %s, 'text/html', 'global', 'src-fao', %s,
                           '联合国粮农组织', '现行', %s, %s)
                   ON CONFLICT (sha256) DO NOTHING""",
                (doc_id, record["sha256"], Path(record["raw_file"]).name,
                 record["title"], record["raw_file"],
                 json.dumps({"source_url": record.get("source_url")}, ensure_ascii=False)))

            # 来源实体与全球地区实体
            cur.execute(
                """INSERT INTO entities (id, entity_type, pref_label, properties)
                   VALUES (%s, 'lyg-global:IntelligenceSource', '联合国粮农组织', %s)
                   ON CONFLICT (id) DO NOTHING""",
                (SOURCE_FAO, json.dumps({"authority_level": "international",
                                         "update_frequency": "monthly"}, ensure_ascii=False)))
            cur.execute(
                """INSERT INTO entities (id, entity_type, pref_label, properties)
                   VALUES (%s, 'lyg:Region', '全球', '{}'::jsonb)
                   ON CONFLICT (id) DO NOTHING""", (REGION_WORLD,))

            for code, (entity_id, label, unit) in INDICATORS.items():
                cur.execute(
                    """INSERT INTO entities (id, entity_type, pref_label, properties)
                       VALUES (%s, 'lyg-econ:EconomicIndicator', %s, %s)
                       ON CONFLICT (id) DO NOTHING""",
                    (entity_id, label, json.dumps({
                        "indicator_code": code, "unit": unit,
                        "caliber": "FAO 谷物供需简报"}, ensure_ascii=False)))

            results, meta = call_llm(record.get("content", ""), api_key)
        if results is None:
            print("模型输出解析失败")
            conn.commit()
            return

        with conn.cursor() as cur:
            for item in results:
                ok, reason = validate(item)
                if not ok:
                    stats["rejected"] += 1
                    cur.execute(
                        """INSERT INTO review_queue (id, entity_type, payload, reason)
                           VALUES (%s, 'observation', %s, %s)
                           ON CONFLICT (id) DO NOTHING""",
                        (f"rq-global-{abs(hash(json.dumps(item, sort_keys=True))) % 10**10}",
                         json.dumps(item, ensure_ascii=False), reason))
                    continue

                entity_id, label, unit = INDICATORS[item["indicator"]]
                period = str(item["period"])
                observation_id = (f"lyg-data:observation/{item['indicator'].lower()}-"
                                  f"{period.replace('/', '-')}-WORLD")
                cur.execute(
                    """INSERT INTO entities (id, entity_type, pref_label, properties)
                       VALUES (%s, 'lyg-econ:Observation', %s, %s)
                       ON CONFLICT (id) DO NOTHING""",
                    (observation_id, f"{label}{period}",
                     json.dumps({"value": item["value"], "unit": unit},
                                ensure_ascii=False)))
                cur.execute(
                    """INSERT INTO observations
                           (id, indicator_code, region_id, commodity_id, period, value,
                            unit, caliber, source_document_id)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, 'FAO 谷物供需简报', %s)
                       ON CONFLICT (id) DO NOTHING""",
                    (observation_id, item["indicator"], REGION_WORLD, COMMODITY_GRAIN,
                     period, float(item["value"]), unit, doc_id))
                if cur.rowcount:
                    stats["observations"] += 1

                for rel_type, target in (
                        ("lyg-econ:observes", entity_id),
                        ("lyg-econ:observed_in", REGION_WORLD),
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
                    (observation_id, f"llm-global-{PROMPT_VERSION}", doc_id,
                     PROMPT_VERSION, meta.get("model"),
                     json.dumps(item, ensure_ascii=False)))
        conn.commit()

    print("=== 全球情报入库完成 ===")
    print(f"新增观测值 {stats['observations']}，校验拒绝 {stats['rejected']}")
    print(f"模型输出条目 {len(results)}")


if __name__ == "__main__":
    main()