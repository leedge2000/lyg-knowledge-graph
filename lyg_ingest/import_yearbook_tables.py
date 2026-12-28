"""年鉴农业表 OCR 结果入库。

数据来源：
    samples/raw/yearbook/tables/ocr_C12-01.md   播种面积（千公顷）
    samples/raw/yearbook/tables/ocr_C12-02.md   主要农产品产量（万吨）
    原始图片：samples/raw/yearbook/tables/C12-01.jpg、C12-02.jpg

处理原则：
    1. 面积统一换算为万公顷，与既有公报序列同单位；原值保留在溯源记录中；
    2. 年鉴与公报同属国家统计局年度数据，口径一致，合并为同一序列；
    3. 每条观测值都记录来源图片指纹、识别方式，可回溯到 OCR 文本。

运行：
    .venv/Scripts/python.exe lyg_ingest/import_yearbook_tables.py
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "samples" / "raw" / "yearbook" / "tables"
DEFAULT_DSN = "postgresql://postgres:grain_kg_local_dev@127.0.0.1:5432/lyg_kg"

REGION_CN = "lyg-data:region/china"
CALIBER = "国家统计局年度数据"
OCR_RULE_VERSION = "yearbook-ocr-v1"
AGENT_ID = "lyg-ocr-extractor"

# 产量表映射：指标名 -> (指标编码, 品种 slug, 单位, 换算除数)
PRODUCTION_MAP = {
    "粮食": ("GRAIN_PRODUCTION", "grain", "万吨", 1.0),
    "稻谷": ("RICE_PRODUCTION", "rice-paddy", "万吨", 1.0),
    "小麦": ("WHEAT_PRODUCTION", "wheat", "万吨", 1.0),
    "玉米": ("MAIZE_PRODUCTION", "maize", "万吨", 1.0),
    "大豆": ("SOYBEAN_PRODUCTION", "soybean", "万吨", 1.0),
    "油料": ("OILSEED_PRODUCTION", "oilseed", "万吨", 1.0),
    "油菜籽": ("RAPESEED_PRODUCTION", "rapeseed", "万吨", 1.0),
    "花生": ("PEANUT_PRODUCTION", "groundnut", "万吨", 1.0),
}

# 面积表映射：原始单位千公顷，换算为万公顷（除以 10）
AREA_MAP = {
    "农作物总播种面积": ("TOTAL_SOWN_AREA", "grain", "万公顷", 10.0),
    "粮食": ("GRAIN_SOWN_AREA", "grain", "万公顷", 10.0),
    "稻谷": ("RICE_SOWN_AREA", "rice-paddy", "万公顷", 10.0),
    "小麦": ("WHEAT_SOWN_AREA", "wheat", "万公顷", 10.0),
    "玉米": ("MAIZE_SOWN_AREA", "maize", "万公顷", 10.0),
    "油料": ("OILSEED_SOWN_AREA", "oilseed", "万公顷", 10.0),
}

COMMODITY_LABELS = {
    "grain": "粮食作物",
    "rice-paddy": "稻谷",
    "wheat": "小麦",
    "maize": "玉米",
    "soybean": "大豆",
    "oilseed": "油料作物",
    "rapeseed": "油菜籽",
    "groundnut": "花生",
    "cotton": "棉花",
}

# 单位面积产量表（表 12-11，公斤/公顷）
YIELD_MAP = {
    "粮食": ("GRAIN_YIELD", "grain", "公斤/公顷", 1.0),
    "花生": ("PEANUT_YIELD", "groundnut", "公斤/公顷", 1.0),
    "油菜籽": ("RAPESEED_YIELD", "rapeseed", "公斤/公顷", 1.0),
    "棉花": ("COTTON_YIELD", "cotton", "公斤/公顷", 1.0),
}

# 种植结构表（表 12-9，百分比）
STRUCTURE_MAP = {
    "粮食作物": ("GRAIN_AREA_SHARE", "grain", "%", 1.0),
    "稻谷": ("RICE_AREA_SHARE", "rice-paddy", "%", 1.0),
    "小麦": ("WHEAT_AREA_SHARE", "wheat", "%", 1.0),
    "玉米": ("MAIZE_AREA_SHARE", "maize", "%", 1.0),
    "大豆": ("SOYBEAN_AREA_SHARE", "soybean", "%", 1.0),
    "油料作物": ("OILSEED_AREA_SHARE", "oilseed", "%", 1.0),
    "棉花": ("COTTON_AREA_SHARE", "cotton", "%", 1.0),
}

# 人均产量表（表 12-16，公斤/人）
PERCAPITA_MAP = {
    "粮食": ("GRAIN_PER_CAPITA", "grain", "公斤/人", 1.0),
    "油料": ("OILSEED_PER_CAPITA", "oilseed", "公斤/人", 1.0),
    "棉花": ("COTTON_PER_CAPITA", "cotton", "公斤/人", 1.0),
}

# 农林牧渔业总产值（表 12-3）
OUTPUT_MAP = {
    "农林牧渔业总产值": ("AGRI_OUTPUT_TOTAL", "grain", "亿元", 1.0),
    "农业产值": ("AGRI_OUTPUT_FARMING", "grain", "亿元", 1.0),
    "农林牧渔业总产值指数": ("AGRI_OUTPUT_INDEX", "grain", "上年=100", 1.0),
}


def parse_markdown_table(path: Path) -> tuple[list[str], list[list[str]]]:
    """解析 OCR 产出的 Markdown 表格，返回表头与数据行。"""
    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()]
    rows = []
    for line in lines:
        if not line.startswith("|"):
            continue
        if set(line.replace("|", "").replace("-", "").strip()) == set():
            continue
        cells = [cell.strip().replace("**", "") for cell in line.strip("|").split("|")]
        rows.append(cells)
    if not rows:
        return [], []
    return rows[0], rows[1:]


def file_sha256(path: Path) -> str:
    """计算文件指纹。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def upsert_commodity(cur, slug: str) -> str:
    """确保品种实体存在，返回实体 ID。"""
    entity_id = f"lyg-data:commodity/{slug}"
    cur.execute(
        """INSERT INTO entities (id, entity_type, pref_label, properties)
           VALUES (%s, 'lyg:Commodity', %s, '{}'::jsonb)
           ON CONFLICT (id) DO NOTHING""",
        (entity_id, COMMODITY_LABELS.get(slug, slug)))
    return entity_id


def upsert_indicator(cur, code: str, label: str, unit: str) -> str:
    """确保指标实体存在，返回实体 ID。"""
    entity_id = f"lyg-data:indicator/{code.lower().replace('_', '-')}"
    cur.execute(
        """INSERT INTO entities (id, entity_type, pref_label, properties)
           VALUES (%s, 'lyg-econ:EconomicIndicator', %s, %s)
           ON CONFLICT (id) DO NOTHING""",
        (entity_id, label, json.dumps(
            {"indicator_code": code, "unit": unit, "caliber": CALIBER},
            ensure_ascii=False)))
    return entity_id


def import_table(conn, md_name: str, image_name: str, mapping: dict,
                 divisor_default: float, stats: dict) -> None:
    """导入单张表。"""
    md_path = DATA_DIR / md_name
    image_path = DATA_DIR / image_name
    header, rows = parse_markdown_table(md_path)
    if not header:
        print(f"{md_name} 解析失败")
        return
    years = header[1:]

    sha = file_sha256(image_path)
    doc_id = f"lyg-data:yearbook-image/{sha[:16]}"

    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO documents
                   (id, sha256, file_name, mime, category, source_id, title,
                    publisher, status, raw_path)
               VALUES (%s, %s, %s, 'image/jpeg', 'yearbook', 'src-nbs', %s,
                       '国家统计局', '现行', %s)
               ON CONFLICT (sha256) DO NOTHING""",
            (doc_id, sha, image_name,
             f"中国统计年鉴2023 表 {md_name.split('_')[1].replace('.md', '')}", str(image_path)))

        for row in rows:
            label = row[0].strip("　 #")
            mapping_entry = mapping.get(label)
            if not mapping_entry:
                continue
            code, slug, unit, divisor = mapping_entry
            divisor = divisor or divisor_default

            commodity_id = upsert_commodity(cur, slug)
            indicator_id = upsert_indicator(cur, code, label, unit)

            for year, raw_value in zip(years, row[1:]):
                text = raw_value.replace(",", "").strip()
                if not text:
                    continue
                try:
                    value = float(text)
                except ValueError:
                    continue
                converted = round(value / divisor, 2)

                observation_id = f"lyg-data:observation/{code.lower()}-{year}-CN"
                cur.execute(
                    """INSERT INTO entities (id, entity_type, pref_label, properties)
                       VALUES (%s, 'lyg-econ:Observation', %s, %s)
                       ON CONFLICT (id) DO NOTHING""",
                    (observation_id, f"{label}{year}",
                     json.dumps({"value": converted, "unit": unit,
                                 "original_value": value,
                                 "original_unit": "千公顷" if divisor > 1 else unit},
                                ensure_ascii=False)))
                cur.execute(
                    """INSERT INTO observations
                           (id, indicator_code, region_id, commodity_id, period, value,
                            unit, caliber, source_document_id)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (id) DO NOTHING""",
                    (observation_id, code, REGION_CN, commodity_id, str(year),
                     converted, unit, CALIBER, doc_id))
                if not cur.rowcount:
                    continue
                stats["observations"] += 1

                for rel_type, target in (
                        ("lyg-econ:observes", indicator_id),
                        ("lyg-econ:observed_in", REGION_CN),
                        ("lyg-econ:observed_commodity", commodity_id)):
                    cur.execute(
                        """INSERT INTO relationships (id, source_id, target_id, rel_type)
                           VALUES (%s, %s, %s, %s)
                           ON CONFLICT (id) DO NOTHING""",
                        (f"{observation_id}--{rel_type.split(':')[-1]}--{target.rsplit('/', 1)[-1]}",
                         observation_id, target, rel_type))

                cur.execute(
                    """INSERT INTO prov_records
                           (entity_id, activity_id, agent_id, source_doc_id,
                            rule_version, output_raw)
                       VALUES (%s, %s, %s, %s, %s, %s)""",
                    (observation_id, f"ocr-{md_name}", AGENT_ID, doc_id,
                     OCR_RULE_VERSION,
                     json.dumps({"table": md_name, "row": label, "year": year,
                                 "original": text}, ensure_ascii=False)))

    conn.commit()
    print(f"  {image_name}: 行 {len(rows)}，累计观测 {stats['observations']}")


def main() -> None:
    """执行入库。"""
    dsn = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DSN
    stats = {"observations": 0}

    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            # 年鉴与公报同口径，统一 caliber 描述，避免同一序列出现两种口径字符串
            cur.execute(
                """UPDATE observations SET caliber = %s
                   WHERE indicator_code IN ('GRAIN_PRODUCTION', 'GRAIN_SOWN_AREA')
                     AND caliber = '国家统计局年度统计公报'""", (CALIBER,))
        conn.commit()

        print("[1/2] 播种面积表")
        import_table(conn, "ocr_C12-01.md", "C12-01.jpg", AREA_MAP, 10.0, stats)
        print("[2/2] 农产品产量表")
        import_table(conn, "ocr_C12-02.md", "C12-02.jpg", PRODUCTION_MAP, 1.0, stats)
        print("[3/3] 单位面积产量表")
        import_table(conn, "ocr_C12-11.md", "C12-11.jpg", YIELD_MAP, 1.0, stats)
        print("[4/4] 种植结构表")
        import_table(conn, "ocr_C12-09.md", "C12-09.jpg", STRUCTURE_MAP, 1.0, stats)
        print("[5/5] 人均产量表")
        import_table(conn, "ocr_C12-16.md", "C12-16.jpg", PERCAPITA_MAP, 1.0, stats)
        print("[6/6] 农林牧渔业总产值表")
        import_table(conn, "ocr_C12-03.md", "C12-03.jpg", OUTPUT_MAP, 1.0, stats)

    print("\n=== 年鉴表格入库完成 ===")
    print(f"新增观测值 {stats['observations']}")


if __name__ == "__main__":
    main()