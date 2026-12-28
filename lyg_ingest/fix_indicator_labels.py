"""修正指标实体的 pref_label。

问题：
    年鉴导入时把表格行名直接当作指标名称，导致 GRAIN_AREA_SHARE 的
    pref_label 变成"粮食作物"、GRAIN_PER_CAPITA 变成"粮食"，与品种实体同名，
    既影响检索，也干扰实体消歧候选。

运行：
    .venv/Scripts/python.exe lyg_ingest/fix_indicator_labels.py
"""

from __future__ import annotations

import sys

import psycopg

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

DEFAULT_DSN = "postgresql://postgres:grain_kg_local_dev@127.0.0.1:5432/lyg_kg"

LABELS = {
    "TOTAL_SOWN_AREA": "农作物总播种面积",
    "GRAIN_SOWN_AREA": "粮食播种面积",
    "RICE_SOWN_AREA": "稻谷播种面积",
    "WHEAT_SOWN_AREA": "小麦播种面积",
    "MAIZE_SOWN_AREA": "玉米播种面积",
    "OILSEED_SOWN_AREA": "油料播种面积",
    "GRAIN_PRODUCTION": "粮食产量",
    "RICE_PRODUCTION": "稻谷产量",
    "WHEAT_PRODUCTION": "小麦产量",
    "MAIZE_PRODUCTION": "玉米产量",
    "SOYBEAN_PRODUCTION": "大豆产量",
    "OILSEED_PRODUCTION": "油料产量",
    "RAPESEED_PRODUCTION": "油菜籽产量",
    "PEANUT_PRODUCTION": "花生产量",
    "GRAIN_YIELD": "粮食单位面积产量",
    "PEANUT_YIELD": "花生单位面积产量",
    "RAPESEED_YIELD": "油菜籽单位面积产量",
    "COTTON_YIELD": "棉花单位面积产量",
    "GRAIN_AREA_SHARE": "粮食种植结构占比",
    "RICE_AREA_SHARE": "稻谷种植结构占比",
    "WHEAT_AREA_SHARE": "小麦种植结构占比",
    "MAIZE_AREA_SHARE": "玉米种植结构占比",
    "SOYBEAN_AREA_SHARE": "大豆种植结构占比",
    "OILSEED_AREA_SHARE": "油料种植结构占比",
    "COTTON_AREA_SHARE": "棉花种植结构占比",
    "GRAIN_PER_CAPITA": "人均粮食产量",
    "OILSEED_PER_CAPITA": "人均油料产量",
    "COTTON_PER_CAPITA": "人均棉花产量",
    "CEREAL_PRODUCTION_INDEX": "谷物生产指数",
    "WORLD_RICE_PRODUCTION": "全球稻米产量",
    "WORLD_CEREAL_UTILIZATION": "全球谷物利用量",
    "WORLD_CEREAL_STOCKS": "全球谷物库存",
}


def main() -> None:
    """按 indicator_code 修正标签。"""
    dsn = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DSN
    updated = 0
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            for code, label in LABELS.items():
                cur.execute(
                    """UPDATE entities
                       SET pref_label = %s
                       WHERE entity_type = 'lyg-econ:EconomicIndicator'
                         AND properties ->> 'indicator_code' = %s
                         AND pref_label <> %s""",
                    (label, code, label))
                updated += cur.rowcount
        conn.commit()
    print(f"已修正 {updated} 个指标标签")


if __name__ == "__main__":
    main()