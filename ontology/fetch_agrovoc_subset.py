"""从 AGROVOC SPARQL 端点抽取粮油相关概念子集。

不下载全量叙词表（数百 MB），而是按粮油术语清单查询，保留：
    概念 URI、中文标签、英文标签、上位概念、所属词表

输出：
    ontology/external/agrovoc/agrovoc_grain_oil_subset.json   结构化子集
    ontology/external/agrovoc/agrovoc_grain_oil_subset.ttl    SKOS 三元组子集

运行：
    .venv/Scripts/python.exe ontology/fetch_agrovoc_subset.py
"""

import json
import sys
import time
from pathlib import Path

import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "external" / "agrovoc"
ENDPOINT = "https://agrovoc.fao.org/sparql"

KEYWORDS = [
    "小麦", "玉米", "稻谷", "稻米", "大米", "大麦", "高粱", "燕麦", "薯类", "谷物",
    "大豆", "油菜籽", "花生", "葵花籽", "棉籽", "芝麻", "亚麻籽", "棕榈",
    "豆油", "菜籽油", "花生油", "棕榈油", "葵花籽油", "豆粕", "菜籽粕", "面粉",
    "粮食安全", "谷物产量", "作物产量", "种植面积", "播种面积", "单产", "存货",
    "粮食价格", "粮食消费", "贸易", "进口量", "出口量", "供应链", "价值链",
    "农业政策", "补贴", "关税", "配额", "植物油", "食用油", "饲料", "粮食加工",
    "产量", "面积", "储备", "进口", "出口", "加工", "块茎", "薯",
]
BATCH_SIZE = 5
REQUEST_TIMEOUT_SECONDS = 60
RETRY_TIMES = 2

SPARQL_TEMPLATE = """
PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
SELECT DISTINCT ?kw ?c ?zh ?en ?broader WHERE {{
  VALUES ?kw {{ {values} }}
  ?c skos:prefLabel ?zh .
  FILTER(lang(?zh) = "zh")
  FILTER(CONTAINS(?zh, ?kw))
  OPTIONAL {{ ?c skos:prefLabel ?en . FILTER(lang(?en) = "en") }}
  OPTIONAL {{ ?c skos:broader ?broader }}
}}
LIMIT 400
"""


def run_query(keywords: list) -> list:
    """执行一批关键词查询，返回绑定列表。"""
    values = " ".join(f'"{kw}"' for kw in keywords)
    query = SPARQL_TEMPLATE.format(values=values)
    for attempt in range(RETRY_TIMES + 1):
        try:
            response = requests.post(
                ENDPOINT,
                data={"query": query, "format": "application/sparql-results+json"},
                headers={"Accept": "application/sparql-results+json"},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            payload = response.json()
            return payload.get("results", {}).get("bindings", [])
        except Exception as exc:
            if attempt == RETRY_TIMES:
                print(f"  批次失败 {keywords}: {type(exc).__name__}")
                return []
            time.sleep(2)
    return []


def main() -> None:
    """分批查询并合并结果。"""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    concepts = {}
    total_batches = (len(KEYWORDS) + BATCH_SIZE - 1) // BATCH_SIZE

    for index in range(total_batches):
        batch = KEYWORDS[index * BATCH_SIZE:(index + 1) * BATCH_SIZE]
        print(f"[{index + 1}/{total_batches}] {' '.join(batch)}")
        bindings = run_query(batch)
        for binding in bindings:
            uri = binding["c"]["value"]
            entry = concepts.setdefault(uri, {
                "uri": uri,
                "labels_zh": [],
                "labels_en": [],
                "broader": [],
                "matched_keywords": [],
            })
            keyword = binding["kw"]["value"]
            if keyword not in entry["matched_keywords"]:
                entry["matched_keywords"].append(keyword)
            zh = binding.get("zh", {}).get("value")
            if zh and zh not in entry["labels_zh"]:
                entry["labels_zh"].append(zh)
            en = binding.get("en", {}).get("value")
            if en and en not in entry["labels_en"]:
                entry["labels_en"].append(en)
            broader = binding.get("broader", {}).get("value")
            if broader and broader not in entry["broader"]:
                entry["broader"].append(broader)
        time.sleep(1)

    records = sorted(concepts.values(), key=lambda item: item["matched_keywords"][0])
    summary = {
        "source": "AGROVOC SPARQL endpoint",
        "endpoint": ENDPOINT,
        "keywords": KEYWORDS,
        "concept_count": len(records),
        "concepts": records,
    }
    json_path = OUTPUT_DIR / "agrovoc_grain_oil_subset.json"
    json_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "@prefix skos: <http://www.w3.org/2004/02/skos/core#> .",
        "@prefix agrovoc: <http://aims.fao.org/aos/agrovoc/> .",
        "",
    ]
    for record in records:
        uri = f"<{record['uri']}>"
        for label in record["labels_zh"]:
            lines.append(f'{uri} skos:prefLabel "{label}"@zh .')
        for label in record["labels_en"]:
            lines.append(f'{uri} skos:prefLabel "{label}"@en .')
        for broader in record["broader"]:
            lines.append(f"{uri} skos:broader <{broader}> .")
    lines.append("")
    ttl_path = OUTPUT_DIR / "agrovoc_grain_oil_subset.ttl"
    ttl_path.write_text("\n".join(lines), encoding="utf-8")

    print(f"\n概念 {len(records)} 个")
    print(f"JSON {json_path}")
    print(f"TTL  {ttl_path}")


if __name__ == "__main__":
    main()