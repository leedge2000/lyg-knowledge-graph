from __future__ import annotations

import json

import pytest
from decimal import Decimal

from lyg13_ingest.import_agri import (
    MAPPING,
    NUMERIC_FIELDS,
    TABLE_SPECS,
    CellIndex,
    EvidenceResolver,
    batch_rows,
    build_observation,
    document_id,
    evidence_match,
    normalize_file_id,
    observation_id,
    _cell_number_equal,
    ordered_bijection,
    record_anchor_rule,
    record_anchor_candidates,
    record_id,
    region_id,
    resolve_cell,
    geo_derivation,
    document_metadata,
    household_derivation,
    pest_sheet_bijection,
    subject_sheet_bijection,
)


def cell(cell_id, **kwargs):
    value = {
        "id": cell_id,
        "file_id": 7,
        "sheet_id": 9,
        "sheet_name": "周报",
        "row_idx": 3,
        "col_idx": 4,
        "row_label": "菌核病",
        "col_label": "当前发生面积（万亩）",
        "value_text": "0.96",
        "value_num": 0.96,
    }
    value.update(kwargs)
    return value


def test_record_and_observation_uris_are_stable_and_scoped():
    assert record_id("fact_disaster_summary", 19) == "lyg-data:agri/fact_disaster_summary/19"
    assert record_id("fact_disaster_summary", 19) == record_id("fact_disaster_summary", 19)
    assert observation_id("lyg-data:agri/fact_pest_weekly/3", "area_current").endswith(
        "/observation/area_current"
    )
    assert document_id(7) == "lyg-data:agri/document/7"


def test_region_uri_uses_level_and_actual_path_without_inventing_admin_code():
    first = region_id("village", "江津区", "永兴镇", "黄庄村")
    assert first == region_id("village", "江津区", "永兴镇", "黄庄村")
    assert first != region_id("town", "江津区", "永兴镇", None)
    assert first.startswith("lyg-data:agri/region/")


def test_fertilizer_text_file_id_must_be_lossless_and_registered():
    assert normalize_file_id("2511", {2511, 2520}) == 2511
    assert normalize_file_id(2511, {2511}) == 2511
    with pytest.raises(ValueError, match="无法安全转换"):
        normalize_file_id("25x11", {2511})
    with pytest.raises(ValueError, match="未登记"):
        normalize_file_id("9999", {2511})


def test_numeric_observation_skips_null_and_preserves_source_metric():
    record = record_id("fact_disaster_summary", 19)
    assert build_observation(
        source_table="fact_disaster_summary", record_entity_id=record, field="value",
        value=None, period="2025-灾损", metric="受灾面积", document_id=document_id(7),
    ) is None
    result = build_observation(
        source_table="fact_disaster_summary", record_entity_id=record, field="value",
        value=40.987073, period="2025-灾损", metric="受灾面积", document_id=document_id(7),
    )
    assert result["id"] == observation_id(record, "value")
    assert result["value"] == Decimal(str(40.987073))
    assert "受灾面积" in result["indicator_code"]
    assert result["caliber"] == "粮油处13项数据/fact_disaster_summary/value"
    assert result["derived_from"] == record


def test_missing_period_is_explicit_and_not_fabricated():
    result = build_observation(
        source_table="fact_density", record_entity_id=record_id("fact_density", 1),
        field="density_2025", value=9866, period=None, metric="density_2025",
        document_id=document_id(2527),
    )
    assert result["period"] == "未提供"


def test_large_real_is_adapted_as_decimal_without_pg_float8_rounding():
    value = 9.350011968394483e17
    result = build_observation(
        source_table="fact_subject_indicator", record_entity_id=record_id("fact_subject_indicator", 260),
        field="value_num", value=value, period="未提供", metric="统一信用代码",
        document_id=document_id(1),
    )
    assert result["value"] == Decimal(str(value))
    assert isinstance(result["value"], Decimal)


def test_cell_resolution_uses_sheet_row_column_and_numeric_value():
    cells = [
        cell(10, sheet_name="其他"),
        cell(11, row_label="蚜虫"),
        cell(12),
    ]
    matched, reason = resolve_cell(
        cells, value=0.96, sheet_name="周报", row_label="菌核病",
        col_label="当前发生面积（万亩）",
    )
    assert reason is None
    assert matched["id"] == 12
    index = CellIndex(cells)
    assert [item["id"] for item in index.pool(0.96, {
        "sheet_name": "周报", "row_label": "菌核病",
        "col_label": "当前发生面积（万亩）",
    })] == [12]


def test_cell_resolution_refuses_ambiguous_same_value_cells():
    cells = [cell(10, row_idx=3), cell(11, row_idx=4)]
    matched, reason = resolve_cell(cells, value=0.96, col_label="当前发生面积（万亩）")
    assert matched is None
    assert "不唯一" in reason
    assert "10" in reason and "11" in reason


def test_numeric_value_matches_complete_unit_text_but_not_a_range():
    unit = cell(70, value_text="400亩", value_num=None)
    matched, reason = resolve_cell([unit], 400.0)
    assert reason is None
    assert matched["id"] == 70
    range_cell = cell(71, value_text="80/85", value_num=None)
    matched, reason = resolve_cell([range_cell], 80.0)
    assert matched is None
    assert reason


def test_numeric_unit_comparison_accepts_sqlite_rows():
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE sample(value_text TEXT, value_num REAL)")
    conn.execute("INSERT INTO sample VALUES ('400亩', NULL)")
    row = conn.execute("SELECT * FROM sample").fetchone()
    assert _cell_number_equal(400.0, row)


def test_cell_resolution_can_be_scoped_to_a_proven_record_row():
    cells = [cell(10, row_idx=3), cell(11, row_idx=4)]
    matched, reason = resolve_cell(cells, value=0.96, col_label="当前发生面积（万亩）",
                                   sheet_id=9, row_idx=4)
    assert reason is None
    assert matched["id"] == 11


def test_cell_resolution_uses_same_row_semantic_context():
    cells = [
        cell(10, row_idx=3, station="ignored"),
        cell(11, row_idx=4),
        cell(12, row_idx=3, col_idx=3, row_label="CQ001", col_label="站点编号",
             value_text="CQ001", value_num=None),
        cell(13, row_idx=4, col_idx=3, row_label="CQ002", col_label="站点编号",
             value_text="CQ002", value_num=None),
    ]
    matched, reason = resolve_cell(cells, value=0.96, context_values=["CQ002"])
    assert reason is None
    assert matched["id"] == 11


def test_cell_resolution_can_match_verified_label_affixes():
    target = cell(15, col_label="大量元素（折纯N-P2O5-K2O）/水稻/上期")
    matched, reason = resolve_cell(
        [target], value=0.96, col_label_prefix="大量元素（折纯N-P2O5-K2O）/",
        col_label_suffix="/上期",
    )
    assert reason is None
    assert matched["id"] == 15


def test_cell_resolution_can_use_previous_row_semantics_and_label_variants():
    target = cell(21, row_idx=14, row_label="产量（吨）", col_label="数据", value_num=5.3,
                  value_text="5.3")
    other = cell(22, row_idx=20, row_label="产量（吨）", col_label="数据", value_num=5.3,
                 value_text="5.3")
    crop = cell(23, row_idx=13, row_label="一季中稻", col_label="监测指标",
                value_text="一季中稻", value_num=None)
    matched, reason = resolve_cell(
        [target, other, crop], value=5.3, col_label="数据",
        offset_contexts={-1: ["一季中稻"]},
    )
    assert reason is None
    assert matched["id"] == 21
    half_width = cell(24, col_label="当前仍需防治面积(万亩)")
    assert resolve_cell([half_width], value=0.96,
                        col_label="当前仍需防治面积（万亩）")[0]["id"] == 24


def test_batch_rows_is_bounded_and_deterministic():
    assert list(batch_rows(iter(range(5)), 2)) == [[0, 1], [2, 3], [4]]


def test_all_thirteen_categories_have_mapped_record_entities():
    expected = {
        "dim_file", "dim_geo", "dim_subject", "dim_household", "dim_big_grower",
        "dim_pesticide_enterprise", "fact_big_grower_crop", "fact_density",
        "fact_disaster_summary", "fact_fertilizer_reg", "fact_fertilizer_use",
        "fact_household_crop", "fact_pest_weekly", "fact_pesticide_monthly",
        "fact_pesticide_store", "fact_report_value", "fact_soil_moisture",
        "fact_subject_indicator", "fact_yield_project",
    }
    assert set(TABLE_SPECS) == expected
    assert all(value in MAPPING["entity_types"].values() for value in TABLE_SPECS.values())


def test_numeric_scope_includes_all_required_business_fields():
    assert NUMERIC_FIELDS["fact_soil_moisture"] == {"value": "metric"}
    assert NUMERIC_FIELDS["fact_disaster_summary"] == {"value": "metric"}
    assert NUMERIC_FIELDS["fact_report_value"] == {
        "actual": "indicator", "last_year": "indicator", "diff": "indicator",
    }
    assert "value_num" in NUMERIC_FIELDS["fact_subject_indicator"]
    assert "density_avg" in NUMERIC_FIELDS["fact_pest_weekly"]
    assert "sow_area" in NUMERIC_FIELDS["dim_subject"]
    assert "area" in NUMERIC_FIELDS["fact_household_crop"]
    assert "area" in NUMERIC_FIELDS["fact_big_grower_crop"]
    assert "amount" in NUMERIC_FIELDS["fact_yield_project"]
    assert set(NUMERIC_FIELDS["dim_geo"]) == {"household_cnt", "subject_cnt"}


def test_disaster_evidence_rule_uses_crop_disaster_metric_and_sheet():
    row = {"file_id": 135, "sheet_name": "灾损", "region": None, "crop": "总 数",
           "disaster": "重大自然灾害", "metric": "受灾面积", "value": 40.987073}
    rule = evidence_match("fact_disaster_summary", row, "value")
    assert rule["sheet_name"] == "灾损"
    assert rule["row_label"] == "总 数"
    assert rule["col_label"] == "重大自然灾害/受灾面积"


def test_disaster_area_rule_excludes_weight_unit_block():
    row = {"file_id": 136, "sheet_name": "灾损", "region": None, "crop": "（一）粮食",
           "disaster": "低温冻害", "metric": "成灾面积", "value": 0.0}
    area = cell(10, sheet_name="灾损", row_idx=4, row_label="（一）粮食",
                col_label="低温冻害/成灾面积", value_num=0.0, value_text="0")
    weight = cell(11, sheet_name="灾损", row_idx=24, row_label="（一）粮食",
                  col_label="低温冻害/成灾面积", value_num=0.0, value_text="0")
    unit = cell(12, sheet_name="灾损", row_idx=21, row_label="成灾万吨",
                col_label="低温冻害/成灾面积", value_num=None, value_text="成灾万吨")
    rule = evidence_match("fact_disaster_summary", row, "value")
    matched, reason = resolve_cell([area, weight, unit], 0.0, **rule)
    assert reason is None
    assert matched["id"] == 10


def test_disaster_area_rule_excludes_distant_weight_unit_header():
    row = {"file_id": 135, "sheet_name": "灾损", "region": None, "crop": "其它粮食",
           "disaster": "低温冻害", "metric": "受灾面积", "value": 0.0}
    area = cell(10, sheet_name="灾损", row_idx=8, row_label="其它粮食",
                col_label="低温冻害/受灾面积", value_num=0.0, value_text="0")
    weight = cell(11, sheet_name="灾损", row_idx=58, row_label="其它粮食",
                  col_label="低温冻害/受灾面积", value_num=0.0, value_text="0")
    unit = cell(12, sheet_name="灾损", row_idx=21, row_label="受灾万吨",
                col_label="低温冻害/受灾面积", value_num=None, value_text="受灾万吨")
    matched, reason = resolve_cell([area, weight, unit], 0.0,
                                   **evidence_match("fact_disaster_summary", row, "value"))
    assert reason is None
    assert matched["id"] == 10


def test_density_change_rate_uses_actual_growth_label():
    rule = evidence_match("fact_density", {"crop": "水稻"}, "change_rate")
    assert rule["col_label"] == "增幅"


def test_fertilizer_rule_uses_period_context_and_report_uses_file_scope():
    fertilizer = evidence_match("fact_fertilizer_use", {
        "region": "武隆区", "period": "上期", "nutrient": "N", "crop": "水稻"}, "value")
    assert fertilizer["context_values"] == ["上期"]
    report = evidence_match("fact_report_value", {"report_name": "农情15 夏播农作物种植意向表（停用）"}, "actual")
    assert "sheet_name_prefix" not in report
    assert "sheet_name" not in report


def test_numbered_subject_row_does_not_require_indicator_from_previous_row():
    row = {"seq_no": "25", "indicator": "其他销售情况", "item": "其他销售单价/（元/公斤）",
           "unit": "（元/公斤）", "value_num": 2.4}
    target = cell(31, row_idx=54, row_label="25", col_label="数据", value_text="2.4", value_num=2.4)
    item = cell(30, row_idx=54, row_label="25", col_label="监测内容",
                value_text="其他销售单价", value_num=None)
    rule = evidence_match("fact_subject_indicator", row, "value_num")
    matched, reason = resolve_cell([target, item], 2.4, **rule)
    assert reason is None
    assert matched["id"] == 31


def test_household_crop_area_uses_next_row_yield_and_label_quote_is_normalized():
    row = {"crop": "甘薯", "area": 1.5, "yield": 3.1}
    first = cell(40, row_idx=21, row_label="甘薯", col_label="数据", value_text="1.5", value_num=1.5)
    second = cell(41, sheet_id=10, row_idx=21, row_label="甘薯", col_label="数据",
                  value_text="1.5", value_num=1.5)
    first_yield = cell(42, row_idx=22, row_label="产量（吨）", col_label="数据",
                       value_text="3.1", value_num=3.1)
    second_yield = cell(43, sheet_id=10, row_idx=22, row_label="产量（吨）", col_label="数据",
                        value_text="2.8", value_num=2.8)
    matched, reason = resolve_cell([first, second, first_yield, second_yield], 1.5,
                                   **evidence_match("fact_household_crop", row, "area"))
    assert reason is None
    assert matched["id"] == 40
    quoted = cell(44, row_label="产量（吨）”", col_label="数据", value_text="4.5", value_num=4.5)
    crop = cell(45, row_idx=2, row_label="甘薯", col_label="监测指标", value_text="甘薯", value_num=None)
    quoted["row_idx"] = 3
    matched, reason = resolve_cell([quoted, crop], 4.5,
                                   **evidence_match("fact_household_crop", row, "yield"))
    assert reason is None
    assert matched["id"] == 44


def test_household_crop_yield_context_compares_numbers_not_formatting():
    row = {"crop": "玉米", "area": 50.0, "yield": 25.0}
    target = cell(50, row_idx=10, row_label="玉米", col_label="数据", value_text="50", value_num=50.0)
    other = cell(51, row_idx=20, row_label="玉米", col_label="数据", value_text="50", value_num=50.0)
    target_yield = cell(52, row_idx=11, row_label="产量（吨）", col_label="数据",
                        value_text="25", value_num=25.0)
    other_yield = cell(53, row_idx=21, row_label="产量（吨）", col_label="数据",
                       value_text="24", value_num=24.0)
    matched, reason = resolve_cell([target, other, target_yield, other_yield], 50.0,
                                   **evidence_match("fact_household_crop", row, "area"))
    assert reason is None
    assert matched["id"] == 50


def test_credit_code_rule_uses_its_real_identity_row():
    household = evidence_match("dim_household", {"credit_code": "510281197908174539"}, "credit_code")
    subject = evidence_match("dim_subject", {"credit_code": "91500116MA5UJ49A7K"}, "credit_code")
    assert household["row_label"] == "5"
    assert household["col_label"] == "具体信息"
    assert subject["row_label"] == "5"
    assert subject["col_label"] == "数据"


def test_file_only_empty_record_uses_document_anchor_without_fake_cell():
    anchor = record_anchor_rule("dim_household", {"file_id": 1977})
    assert anchor["source_field"] == "file_id"
    assert anchor["source_value"] == 1977
    assert anchor["document"] is True


def test_household_derivation_recomputes_crop_sum_and_lists_anchors():
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE fact_household_crop (
        id INTEGER, file_id INTEGER, household_id INTEGER, area REAL, yield REAL)""")
    conn.executemany("INSERT INTO fact_household_crop VALUES (?,?,?,?,?)", [
        (8, 100, 3, 6.5, 2.25), (9, 100, 3, 4.0, 2.0),
    ])
    result = household_derivation(conn, {"id": 3}, "total_yield")
    assert result["value_sum"] == "4.25"
    assert result["contribution_count"] == 2
    assert [item["source_pk"] for item in result["contributions"]] == ["8", "9"]
    assert all(item["source_field"] == "yield" for item in result["contributions"])
    assert "household_id=?" in result["query"]


def test_household_derivation_exposes_two_decimal_rounding():
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE fact_household_crop (
        id INTEGER, file_id INTEGER, household_id INTEGER, area REAL, yield REAL)""")
    conn.execute("INSERT INTO fact_household_crop VALUES (1, 100, 3, 1.2, 0.825)")
    result = household_derivation(conn, {"id": 3}, "total_yield")
    assert result["value_sum"] == "0.825"
    assert result["rounded_sum_2dp"] == "0.82"
    assert result["rounded_sum_2dp_half_up"] == "0.83"
    assert result["rounding"] == "ROUND_DOWN:0.01"


def test_subject_sheet_bijection_uses_item_and_value_for_unique_sheet():
    sources = [
        {"id": 1, "item": "用种量/（公斤）", "value_text": "1.3", "value_num": 1.3},
        {"id": 2, "item": "种子单价/（元/公斤）", "value_text": "90", "value_num": 90.0},
        {"id": 3, "item": "—", "value_text": "", "value_num": None},
        {"id": 4, "item": "五洞镇", "value_text": "", "value_num": None},
    ]
    cells = []
    for sheet_id, price in ((9, 90.0), (10, 85.0)):
        cells.extend([
            cell(500 + sheet_id * 10, sheet_id=sheet_id, row_idx=34, col_idx=3,
                 row_label="14", col_label="监测内容（油菜苗情）", value_text="用种量", value_num=None),
            cell(501 + sheet_id * 10, sheet_id=sheet_id, row_idx=34, col_idx=4,
                 row_label="14", col_label="数据", value_text="1.3", value_num=1.3),
            cell(502 + sheet_id * 10, sheet_id=sheet_id, row_idx=36, col_idx=3,
                 row_label="（元/公斤）", col_label="监测内容", value_text="种子单价", value_num=None),
            cell(503 + sheet_id * 10, sheet_id=sheet_id, row_idx=36, col_idx=4,
                 row_label="（元/公斤）", col_label="数据", value_text=str(int(price)), value_num=price),
            cell(508 + sheet_id * 10, sheet_id=sheet_id, row_idx=35, col_idx=0,
                 row_label="二、生产情况", col_label="序号", value_text="二、生产情况", value_num=None),
            cell(504 + sheet_id * 10, sheet_id=sheet_id, row_idx=37, col_idx=0,
                 row_label="5", col_label="序号", value_text="5", value_num=5.0),
            cell(505 + sheet_id * 10, sheet_id=sheet_id, row_idx=37, col_idx=1,
                 row_label="5", col_label="监测指标", value_text="统一信用代码", value_num=None),
            cell(506 + sheet_id * 10, sheet_id=sheet_id, row_idx=37, col_idx=2,
                 row_label="5", col_label="单位", value_text="—", value_num=None),
            cell(507 + sheet_id * 10, sheet_id=sheet_id, row_idx=38, col_idx=2,
                 row_label="2", col_label="单位", value_text="五洞镇", value_num=None),
        ])
    proof, reason = subject_sheet_bijection(sources, cells)
    assert reason is None
    assert proof["sheet_id"] == 9
    assert proof["matches"][2]["cells"]["value"]["id"] == 593
    assert proof["matches"][2]["ordinal"] == 2


def test_subject_sheet_bijection_maps_repeated_cycles_to_distinct_sheets():
    sources = [
        {"id": 1, "seq_no": "1", "item": "用种量/（公斤）", "value_text": "1.3", "value_num": 1.3},
        {"id": 2, "seq_no": "1", "item": "用种量/（公斤）", "value_text": "1.2", "value_num": 1.2},
    ]
    cells = []
    for sheet_id, value in ((9, 1.3), (10, 1.2)):
        cells.extend([
            cell(700 + sheet_id, sheet_id=sheet_id, row_idx=34, col_idx=3,
                 row_label="14", col_label="监测内容", value_text="用种量", value_num=None),
            cell(720 + sheet_id, sheet_id=sheet_id, row_idx=34, col_idx=4,
                 row_label="14", col_label="数据", value_text=str(value), value_num=value),
        ])
    proof, reason = subject_sheet_bijection(sources, cells)
    assert reason is None
    assert proof["cycles"] == 2
    assert proof["matches"][1]["validation"]["selected_sheet_id"] == 9
    assert proof["matches"][2]["validation"]["selected_sheet_id"] == 10
    assert proof["matches"][2]["cycle"] == 2


def test_pest_name_rule_does_not_require_truncated_row_label():
    rule = evidence_match("fact_pest_weekly", {"pest": "长文本" * 100}, "pest")
    assert rule["col_label"] == "病虫名称"
    assert "row_label" not in rule


def test_pest_sheet_bijection_requires_unique_complete_week_group():
    sources = [{"id": 1, "pest": "稻飞虱", "area_cum": 0.8, "density_avg": None,
                "density_index": "秧田虫量"},
               {"id": 2, "pest": "二化螟", "area_cum": 3.0}]
    cells = []
    for sheet_id, second_value in ((9, 3.0), (10, 4.0)):
        cells.extend([
            cell(100 + sheet_id * 10, sheet_id=sheet_id, row_idx=2, col_idx=0,
                 row_label="稻飞虱", col_label="病虫名称", value_text="稻飞虱", value_num=None),
            cell(101 + sheet_id * 10, sheet_id=sheet_id, row_idx=2, col_idx=1,
                 row_label="稻飞虱", col_label="累计发生面积（万亩）", value_text="0.8", value_num=0.8),
            cell(105 + sheet_id * 10, sheet_id=sheet_id, row_idx=2, col_idx=9,
                 row_label="稻飞虱", col_label="密度指标", value_text="秧田虫量", value_num=None),
            cell(106 + sheet_id * 10, sheet_id=sheet_id, row_idx=3, col_idx=9,
                 row_label="成若虫", col_label="密度指标", value_text="成若虫", value_num=None),
            cell(104 + sheet_id * 10, sheet_id=sheet_id, row_idx=3, col_idx=10,
                 row_label="成若虫", col_label="平均密度", value_text="4.2", value_num=4.2),
            cell(107 + sheet_id * 10, sheet_id=sheet_id, row_idx=3, col_idx=11,
                 row_label="成若虫", col_label="最高密度", value_text="3", value_num=3.0),
            cell(102 + sheet_id * 10, sheet_id=sheet_id, row_idx=6, col_idx=0,
                 row_label="二化螟", col_label="病虫名称", value_text="二化螟", value_num=None),
            cell(103 + sheet_id * 10, sheet_id=sheet_id, row_idx=6, col_idx=1,
                 row_label="二化螟", col_label="累计发生面积（万亩）",
                 value_text=str(second_value), value_num=second_value),
        ])
    proof, reason = pest_sheet_bijection(sources, cells)
    assert reason is None
    assert proof["sheet_id"] == 9
    assert proof["matches"][2]["cells"]["area_cum"]["id"] == 193
    assert proof["matches"][2]["ordinal"] == 2
    assert proof["candidate_sheet_count"] == 2

    cells.extend([dict(item, id=item["id"] + 1000, sheet_id=11) for item in cells[:8]])
    proof, reason = pest_sheet_bijection(sources, cells)
    assert proof is None
    assert "不唯一" in reason


def test_report_observation_inheriting_ordered_entity_row_must_keep_ordered_proof(tmp_path):
    import json
    import sqlite3
    db = tmp_path / "evidence.db"
    _evidence_db(db)
    conn = sqlite3.connect(db)
    conn.execute("""CREATE TABLE fact_report_value (
        id INTEGER,file_id INTEGER,report_name TEXT,indicator TEXT,
        actual REAL,actual_text TEXT,last_year REAL,last_year_text TEXT,diff REAL,diff_text TEXT)""")
    conn.executemany("INSERT INTO fact_report_value VALUES (?,?,?,?,?,?,?,?,?,?)", [
        (1, 1, "报表", "台风", 0.0, "0", 0.0, "0", 0.0, "0"),
        (2, 1, "报表", "台风", 0.0, "0", 0.0, "0", 0.0, "0"),
    ])
    conn.executemany("INSERT INTO fact_cell VALUES (?,?,?,?,?,?,?,?,?)", [
        (11, 1, 1, 10, 2, "台风", "当年实际", "0", 0.0),
        (12, 1, 1, 10, 3, "台风", "上年同期", "0", 0.0),
        (13, 1, 1, 10, 4, "台风", "增减数", "0", 0.0),
        (14, 1, 1, 11, 2, "台风", "当年实际", "0", 0.0),
        (15, 1, 1, 11, 3, "台风", "上年同期", "0", 0.0),
        (16, 1, 1, 11, 4, "台风", "增减数", "0", 0.0),
    ])
    conn.commit()
    conn.close()
    resolver = EvidenceResolver(db, {1: {"id": 1, "rel_path": "a.xls"}})
    try:
        row = {"id": 1, "file_id": 1, "_normalized_file_id": 1, "report_name": "报表",
               "indicator": "台风", "actual": 0.0, "actual_text": "0",
               "last_year": 0.0, "last_year_text": "0", "diff": 0.0, "diff_text": "0"}
        entity = json.loads(resolver.provenance("report-1", "fact_report_value", row, "actual",
                                                {"row_label": "台风", "col_label": "当年实际"}, "entity")["output_raw"])
        observation = json.loads(resolver.provenance(
            "report-1:actual", "fact_report_value", row, "actual",
            {"row_label": "台风", "col_label": "当年实际"}, "observation")["output_raw"])
        assert entity["match_method"] == "ordered_bijection"
        assert observation["match_method"] == "ordered_bijection"
        assert observation["cell_id"] == 11
        assert observation["validation"]["target_field"] == "actual_text"
    finally:
        resolver.close()


def test_report_last_year_accepts_actual_source_label_variant():
    row = {"report_name": "农情49 秋冬种农作物冬前苗情调查表", "indicator": "小麦"}
    target = cell(60, row_label="小麦", col_label="上年实际", value_text="2", value_num=2.0)
    matched, reason = resolve_cell([target], 2.0,
                                   **evidence_match("fact_report_value", row, "last_year"))
    assert reason is None
    assert matched["id"] == 60


def test_report_evidence_rule_distinguishes_actual_last_year_and_diff():
    row = {"file_id": 577, "report_name": "农情05 当前灾害统计表（14）",
           "indicator": "一、农作物受灾面积"}
    assert evidence_match("fact_report_value", row, "actual")["col_label"] == "当年实际"
    assert evidence_match("fact_report_value", row, "last_year")["col_label"] == "上年同期"
    assert evidence_match("fact_report_value", row, "diff")["col_label"] == "增减数"


def test_subject_indicator_evidence_uses_source_sequence_and_item_context():
    row = {"file_id": 1, "seq_no": "23", "indicator": "播种面积", "item": "玉米",
           "value_num": 10.0}
    rule = evidence_match("fact_subject_indicator", row, "value_num")
    assert rule["row_label"] == "23"
    assert rule["col_label"] == "数据"
    assert rule["context_values"] == ["玉米"]


def test_continuation_subject_indicator_uses_real_unit_row_and_item_context():
    row = {"file_id": 1, "seq_no": "", "indicator": "苗期", "item": "二类苗占比（正常）",
           "unit": "", "value_num": 60.0}
    rule = evidence_match("fact_subject_indicator", row, "value_num")
    assert rule["row_label"] == "二类苗占比（正常）"
    assert rule["context_values"] == ["二类苗占比（正常）"]

    row.update({"item": "平均土地流转费用/（元/亩）", "unit": "（元/亩）"})
    rule = evidence_match("fact_subject_indicator", row, "value_num")
    assert rule["row_label"] == "（元/亩）"
    assert rule["context_values"] == ["平均土地流转费用"]


def test_household_total_rules_use_total_indicator_and_adjacent_row():
    row = {"file_id": 1698, "household_name": "汪登元"}
    area = evidence_match("dim_household", row, "total_area")
    yield_rule = evidence_match("dim_household", row, "total_yield")
    assert area["context_values"] == ["全年粮油总计"]
    assert yield_rule["offset_contexts"] == {-1: ["全年粮油总计"]}


def test_grower_rules_include_same_row_identity_context():
    row = {"seq_no": "12", "grower_name": "袁葵琼", "location": "龙沙镇印合村4、5、6组",
           "phone": "15523745669", "county": "万州"}
    rule = evidence_match("dim_big_grower", row, "total_area")
    assert rule["context_values"] == ["袁葵琼", "龙沙镇印合村4、5、6组", "15523745669", "万州"]


def test_ordered_bijection_validates_report_text_triples_and_metadata():
    source_rows = [
        {"id": source_id, "actual_text": "0.00", "last_year_text": "0.00", "diff_text": "0"}
        for source_id in (4, 10, 16)
    ]
    cells = []
    for row_idx, first_id in ((4, 100), (10, 110), (16, 120)):
        for offset, (label, text) in enumerate((("当年实际", "0.00"), ("上年同期", "0.00"),
                                                ("增减数", "0"))):
            cells.append(cell(first_id + offset, row_idx=row_idx, col_idx=offset + 1,
                              row_label="台风", col_label=label, value_text=text,
                              value_num=0.0))
    matches, reason = ordered_bijection(source_rows, cells, fields={
        "actual_text": "当年实际", "last_year_text": "上年同期", "diff_text": "增减数",
    })
    assert reason is None
    assert matches[10]["cells"]["actual_text"]["id"] == 110
    assert matches[10]["cells"]["last_year_text"]["id"] == 111
    assert matches[10]["ordinal"] == 2
    assert matches[10]["candidate_count"] == 3
    assert matches[10]["validation"]["source_order"] == "id"
    assert matches[10]["validation"]["cell_order"] == "sheet_id,row_idx,col_idx,id"
    assert matches[10]["validation"]["values_and_labels_verified"] is True

    source_rows[1]["diff_text"] = "1"
    rejected, reason = ordered_bijection(source_rows, cells, fields={
        "actual_text": "当年实际", "last_year_text": "上年同期", "diff_text": "增减数",
    })
    assert rejected == {}
    assert "逐项" in reason


def test_ordered_bijection_rejects_group_count_mismatch_instead_of_taking_first():
    source_rows = [{"id": 1, "value": 2.0}, {"id": 2, "value": 3.0}]
    cells = [cell(50, value_num=2.0, value_text="2")]
    matches, reason = ordered_bijection(source_rows, cells, fields={"value": None})
    assert matches == {}
    assert "数量" in reason


def test_global_order_proof_requires_independent_bounds_for_duplicate_groups():
    from lyg13_ingest.import_agri import attach_global_order_proofs
    sources = [{"id": 1, "value": "A"}, {"id": 2, "value": "X"},
               {"id": 3, "value": "X"}, {"id": 4, "value": "B"}]
    cells = [cell(11, row_idx=10, col_idx=4, value_text="A", value_num=None),
             cell(12, row_idx=20, col_idx=4, value_text="X", value_num=None),
             cell(13, row_idx=30, col_idx=4, value_text="X", value_num=None),
             cell(14, row_idx=40, col_idx=4, value_text="B", value_num=None)]
    matches, reason = ordered_bijection(sources, cells, fields={"value": None})
    assert reason is None
    records = []
    for source in sources:
        match = matches[source["id"]]
        target = match["cells"]["value"]
        records.append({"payload": {"source_table": "fact_fertilizer_use", "file_id": 1,
            "source_pk": str(source["id"]), "source_field": "value",
            "match_method": "ordered_bijection", "sheet_id": 1, "row_idx": target["row_idx"],
            "col_idx": target["col_idx"], "cell_id": target["id"],
            "validation": match["validation"], "unmatched_reason": None}})
    stats = attach_global_order_proofs(records)
    assert stats["unmatched"] == 0
    assert records[1]["payload"]["validation"]["anchor_eligible"] is False
    assert records[1]["payload"]["global_proof"]["previous_anchor"]["source_pk"] == "1"
    assert records[1]["payload"]["global_proof"]["next_anchor"]["source_pk"] == "4"
    duplicates_only = records[1:3]
    for record in duplicates_only:
        record["payload"].pop("global_proof", None)
        record["payload"]["match_method"] = "ordered_bijection"
    stats = attach_global_order_proofs(duplicates_only)
    assert stats["unmatched"] == 2
    assert all(record["payload"]["match_method"] is None for record in duplicates_only)

    from copy import deepcopy
    two_blocks = deepcopy(records)
    for index, record in enumerate(two_blocks):
        validation = record["payload"]["validation"]
        validation["anchor_eligible"] = False
        validation["source_query"] = "SELECT * FROM block_" + ("a" if index < 2 else "b")
        validation["source_params"] = []
        record["payload"]["match_method"] = "ordered_bijection"
    stats = attach_global_order_proofs(two_blocks)
    assert stats["unmatched"] == 4
    for record in two_blocks:
        record["payload"]["match_method"] = "ordered_bijection"
        record["payload"]["unmatched_reason"] = None
        record["payload"].pop("global_proof", None)
    direct_anchors = []
    for source_pk, cell_id, row_idx in (("0", 1, 0), ("5", 15, 50)):
        direct_anchors.append({"payload": {"source_table": "fact_fertilizer_use", "file_id": 1,
            "source_pk": source_pk, "source_field": "anchor", "match_method": "direct_value",
            "evidence_stage": "entity", "candidate_count": 1, "sheet_id": 1, "row_idx": row_idx,
            "col_idx": 4, "cell_id": cell_id, "unmatched_reason": None}})
    stats = attach_global_order_proofs(direct_anchors + two_blocks)
    assert stats["unmatched"] == 0
    assert two_blocks[0]["payload"]["global_proof"]["previous_anchor"]["anchor_basis"] == "direct_value"
    assert two_blocks[-1]["payload"]["global_proof"]["next_anchor"]["anchor_basis"] == "direct_value"


def test_postgres_stale_cleanup_is_complete_ordered_and_limited_to_lyg13():
    from lyg13_ingest.import_agri import PG_STALE_CLEANUP_SQL, PostgresWriter
    assert [kind for kind, _ in PG_STALE_CLEANUP_SQL] == [
        "relationships", "observations", "entities", "documents"]
    for kind, query in PG_STALE_CLEANUP_SQL:
        assert "lyg13_current_ids" in query
        assert "lyg13" in query
        assert "nano" not in query.lower()
    assert "r.id LIKE 'lyg-data:agri/%'" in PG_STALE_CLEANUP_SQL[0][1]
    assert "o.caliber LIKE '粮油处13项数据/%'" in PG_STALE_CLEANUP_SQL[1][1]

    class Cursor:
        rowcount = 1
        def __init__(self, owner): self.owner = owner
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def execute(self, query, params=None): self.owner.queries.append((query, params))
    class Connection:
        def __init__(self): self.queries = []; self.commits = 0
        def cursor(self): return Cursor(self)
        def commit(self): self.commits += 1
    conn = Connection()
    writer = PostgresWriter.__new__(PostgresWriter)
    writer.conn = conn
    assert writer.cleanup_stale() == {kind: 1 for kind, _ in PG_STALE_CLEANUP_SQL}
    writer.begin_run()
    assert conn.commits == 0
    delete_query = [query for query, _ in conn.queries if "DELETE FROM prov_records" in query][0]
    assert "rule_version" not in delete_query


@pytest.mark.integration
def test_postgres_live_stale_cleanup_behavior_isolated_in_temp_tables():
    import os
    import pytest
    if os.environ.get("LYG13_RUN_INTEGRATION") != "1":
        pytest.skip("set LYG13_RUN_INTEGRATION=1 for isolated live PostgreSQL behavior")
    import psycopg
    from lyg_api.config import settings
    from lyg13_ingest.import_agri import ACTIVITY_ID, PostgresWriter
    prefix = "lyg-data:agri"
    conn = psycopg.connect(settings.database_url)
    try:
        with conn.cursor() as cur:
            for table in ("documents", "entities", "relationships", "observations", "prov_records",
                          "review_queue"):
                cur.execute(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL)")
            cur.execute("""INSERT INTO prov_records(entity_id,activity_id,rule_version,output_raw)
                           VALUES (%s,%s,'old-rule','{}'),(%s,'nano-test','old-rule','{}')""",
                        (prefix + "/entity/current", ACTIVITY_ID, prefix + "/entity/current"))
        writer = PostgresWriter(conn)
        writer.begin_run()
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM prov_records WHERE activity_id=%s", (ACTIVITY_ID,))
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT count(*) FROM prov_records WHERE activity_id='nano-test'")
            assert cur.fetchone()[0] == 1
        writer.documents([{"id": prefix + "/document/current", "sha256": "a", "file_name": "a",
                           "mime": "text/plain", "title": "current", "status": "active",
                           "raw_path": "a", "properties": '{"agri_source":"lyg13"}'}])
        writer.entities([
            {"id": prefix + "/entity/a", "entity_type": "lyg-agri:CropSubject", "pref_label": "a",
             "properties": '{"agri_source":"lyg13"}'},
            {"id": prefix + "/entity/b", "entity_type": "lyg-agri:CropSubject", "pref_label": "b",
             "properties": '{"agri_source":"lyg13"}'},
            {"id": prefix + "/entity/current", "entity_type": "lyg-agri:CropSubject", "pref_label": "c",
             "properties": '{"agri_source":"lyg13"}'},
        ])
        with conn.cursor() as cur:
            cur.execute("""INSERT INTO documents(id,sha256,file_name,category,properties)
                           VALUES (%s,'s','stale','agri','{"agri_source":"lyg13"}'),
                                  ('nano-test-doc','n','nano','policy','{"agri_source":"nano"}')""",
                        (prefix + "/document/stale",))
            cur.execute("""INSERT INTO entities(id,entity_type,pref_label,properties)
                           VALUES (%s,'lyg-agri:CropSubject','stale','{"agri_source":"lyg13"}'),
                                  (%s,'lyg-agri:CropSubject','stale-isolated','{"agri_source":"lyg13"}'),
                                  ('nano-test-entity','nano:Entity','nano','{"agri_source":"nano"}')""",
                        (prefix + "/entity/stale", prefix + "/entity/stale-isolated"))
            cur.execute("""INSERT INTO relationships(id,source_id,target_id,rel_type,properties)
                           VALUES (%s,%s,%s,'lyg-agri:derivedFrom','{"agri_source":"lyg13"}'),
                                  ('nano-test-rel','nano-test-entity','nano-test-entity','nano:rel',
                                   '{"agri_source":"nano"}'),
                                  ('nano-test-agri-rel','nano-test-entity',%s,'nano:rel',
                                   '{"agri_source":"nano"}')""",
                        (prefix + "/relationship/stale", prefix + "/entity/a", prefix + "/entity/stale",
                         prefix + "/entity/stale"))
            cur.execute("""INSERT INTO observations(id,indicator_code,period,value,caliber)
                           VALUES (%s,'stale','2024',1,'粮油处13项数据/test'),
                                  ('nano-test-obs','nano','2024',1,'nano/test')""",
                        (prefix + "/observation/stale",))
        relationship = {"id": prefix + "/relationship/current", "source_id": prefix + "/entity/a",
                        "target_id": prefix + "/entity/current", "rel_type": "lyg-agri:derivedFrom",
                        "properties": '{"agri_source":"lyg13","version":1}'}
        writer.relationships([relationship])
        writer.relationships([{**relationship, "target_id": prefix + "/entity/b",
                               "properties": '{"agri_source":"lyg13","version":2}'}])
        writer.observations([{"id": prefix + "/observation/current", "indicator_code": "current",
                              "region_id": None, "commodity_id": None, "period": "2024", "value": 1,
                              "unit": None, "caliber": "粮油处13项数据/test", "source_document_id": None,
                              "derived_from": None}])
        assert writer.cleanup_stale() == {"relationships": 1, "observations": 1,
                                          "entities": 1, "documents": 1}
        with conn.cursor() as cur:
            cur.execute("SELECT status FROM entities WHERE id=%s", (prefix + "/entity/stale",))
            assert cur.fetchone()[0] == "deprecated"
            cur.execute("SELECT count(*) FROM entities WHERE id=%s", (prefix + "/entity/stale-isolated",))
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT count(*) FROM relationships WHERE id='nano-test-agri-rel'")
            assert cur.fetchone()[0] == 1
            from lyg_api.db import accepted_entity_condition
            cur.execute(f"SELECT count(*) FROM entities e WHERE e.id=%s AND {accepted_entity_condition('e')}",
                        (prefix + "/entity/stale",))
            assert cur.fetchone()[0] == 0
        with conn.cursor() as cur:
            cur.execute("SELECT target_id,properties->>'version' FROM relationships WHERE id=%s",
                        (prefix + "/relationship/current",))
            assert cur.fetchone() == (prefix + "/entity/b", "2")
            for table, identifier in (("entities", "nano-test-entity"),
                                      ("documents", "nano-test-doc"),
                                      ("relationships", "nano-test-rel"),
                                      ("observations", "nano-test-obs")):
                cur.execute(f"SELECT count(*) FROM {table} WHERE id=%s", (identifier,))
                assert cur.fetchone()[0] == 1
            cur.execute("SELECT count(*) FROM observations WHERE id=%s", (prefix + "/observation/current",))
            assert cur.fetchone()[0] == 1
        entity_raw = {"source_table": "fact_fertilizer_use", "source_pk": "1", "source_field": "value",
                      "source_value": 0, "evidence_stage": "entity", "match_method": None,
                      "cell_id": 10, "unmatched_reason": "global_proof 无效"}
        observation_raw = {**entity_raw, "evidence_stage": "observation", "source_field": "value"}
        writer.provenance([
            {"entity_id": prefix + "/entity/current", "activity_id": ACTIVITY_ID, "agent_id": "test",
             "source_doc_id": None, "rule_version": "test", "output_raw": json.dumps(entity_raw),
             "confidence": 0},
            {"entity_id": prefix + "/observation/current", "activity_id": ACTIVITY_ID, "agent_id": "test",
             "source_doc_id": None, "rule_version": "test", "output_raw": json.dumps(observation_raw),
             "confidence": 0},
        ])
        with conn.cursor() as cur:
            cur.execute("INSERT INTO review_queue(id,entity_type,payload,reason) VALUES ('nano-review','nano','{}','nano')")
        expected = {"quarantined_provenance": 2, "quarantined_entities": 1,
                    "quarantined_observations": 1}
        assert writer.sync_quarantine() == expected
        assert writer.sync_quarantine() == expected
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM review_queue WHERE id LIKE 'lyg13-quarantine:%'")
            assert cur.fetchone()[0] == 2
            cur.execute("SELECT trust_tier FROM entities WHERE id=%s", (prefix + "/entity/current",))
            assert cur.fetchone()[0] == "quarantine"
            cur.execute("DELETE FROM prov_records WHERE entity_id=%s", (prefix + "/observation/current",))
        resolved = writer.sync_quarantine()
        assert resolved["quarantined_provenance"] == 1
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM review_queue WHERE id LIKE 'lyg13-quarantine:%'")
            assert cur.fetchone()[0] == 1
            cur.execute("SELECT count(*) FROM review_queue WHERE id='nano-review'")
            assert cur.fetchone()[0] == 1
    finally:
        conn.close()


@pytest.mark.integration
def test_postgres_import_midway_failure_rolls_back_every_owned_table():
    import os
    if os.environ.get("LYG13_RUN_INTEGRATION") != "1":
        pytest.skip("set LYG13_RUN_INTEGRATION=1 for isolated live PostgreSQL rollback behavior")
    import psycopg
    from lyg_api.config import settings
    from lyg13_ingest.import_agri import ACTIVITY_ID, AgriImporter, PostgresWriter

    conn = psycopg.connect(settings.database_url)
    try:
        with conn.cursor() as cur:
            for table in ("documents", "entities", "relationships", "observations", "prov_records",
                          "review_queue"):
                cur.execute(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL)")
            cur.execute("""INSERT INTO entities(id,entity_type,pref_label,properties,trust_tier)
                VALUES ('lyg-data:agri/entity/current','lyg-agri:CropSubject','before',
                        '{"agri_source":"lyg13"}','quarantine'),
                       ('nano-test-entity','nano:Entity','nano','{"agri_source":"nano"}','gold')""")
            cur.execute("""INSERT INTO relationships(id,source_id,target_id,rel_type,properties)
                VALUES ('lyg-data:agri/relationship/current','lyg-data:agri/entity/current',
                        'nano-test-entity','lyg-agri:derivedFrom','{"agri_source":"lyg13","v":1}')""")
            cur.execute("""INSERT INTO observations(id,indicator_code,period,value,caliber)
                VALUES ('lyg-data:agri/observation/current','before','2024',1,'粮油处13项数据/test')""")
            cur.execute("""INSERT INTO prov_records(entity_id,activity_id,rule_version,output_raw)
                VALUES ('lyg-data:agri/entity/current',%s,'before','{"before":true}'),
                       ('nano-test-entity','nano-test','before','{"before":true}')""", (ACTIVITY_ID,))
            cur.execute("""INSERT INTO review_queue(id,entity_type,payload,reason,status)
                VALUES ('lyg13-quarantine:before','lyg-agri:CropSubject',
                        '{"target_kind":"entity","target_id":"lyg-data:agri/entity/current"}',
                        'before','pending')""")
        conn.commit()
        tables = ("entities", "relationships", "observations", "prov_records", "review_queue")

        def snapshot():
            with conn.cursor() as cur:
                return {table: cur.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
                        for table in tables}

        before = snapshot()
        writer = PostgresWriter(conn)
        importer = AgriImporter.__new__(AgriImporter)
        importer.pg = conn
        importer.writer = writer

        def write_changes():
            writer.entities([{"id": "lyg-data:agri/entity/current",
                              "entity_type": "lyg-agri:CropSubject", "pref_label": "after",
                              "properties": '{"agri_source":"lyg13"}'}])
            writer.relationships([{"id": "lyg-data:agri/relationship/current",
                                   "source_id": "lyg-data:agri/entity/current",
                                   "target_id": "nano-test-entity",
                                   "rel_type": "lyg-agri:derivedFrom",
                                   "properties": '{"agri_source":"lyg13","v":2}'}])
            writer.observations([{"id": "lyg-data:agri/observation/current",
                                  "indicator_code": "after", "region_id": None, "commodity_id": None,
                                  "period": "2025", "value": 2, "unit": None,
                                  "caliber": "粮油处13项数据/test", "source_document_id": None,
                                  "derived_from": None}])
            raw = {"source_table": "fact_fertilizer_use", "source_pk": "1", "source_field": "value",
                   "source_value": 2, "evidence_stage": "entity", "match_method": None,
                   "cell_id": 1, "unmatched_reason": "injected"}
            writer.provenance([{"entity_id": "lyg-data:agri/entity/current", "activity_id": ACTIVITY_ID,
                                "agent_id": "test", "source_doc_id": None, "rule_version": "after",
                                "output_raw": json.dumps(raw), "confidence": 0}])

        importer.import_documents = write_changes
        importer.import_geo = lambda: None
        importer.import_table = lambda table: None
        importer._finalize_global_order_proofs = lambda: {}

        def fail_cleanup():
            raise RuntimeError("injected after quarantine")

        writer.cleanup_stale = fail_cleanup
        with pytest.raises(RuntimeError, match="injected after quarantine"):
            importer.run()
        conn.rollback()
        assert snapshot() == before
    finally:
        conn.close()


def test_quarantine_entry_is_stable_complete_and_source_db_is_unchanged(tmp_path):
    import sqlite3
    from lyg13_ingest.import_agri import (
        make_quarantine_entry, quarantine_review_id, source_database_fingerprint)
    db = tmp_path / "source.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE dim_subject (id INTEGER,seed_use REAL)")
    conn.execute("INSERT INTO dim_subject VALUES (16,85)")
    conn.commit()
    conn.close()
    before = source_database_fingerprint(db)
    original = {"source_table": "dim_subject", "source_pk": "16", "source_field": "seed_use",
                "source_value": 85, "evidence_stage": "observation", "match_method": None,
                "cell_id": 7966, "unmatched_reason": "匹配单元格不唯一（2 个候选：7966,8136）"}
    first = make_quarantine_entry("observation-16", original, "observation")
    second = make_quarantine_entry("observation-16", dict(original), "observation")
    assert first == second
    assert first["id"] == quarantine_review_id("observation", "observation-16")
    assert first["status"] == "pending"
    import json
    review_payload = json.loads(first["payload"])
    assert review_payload["target_id"] == "observation-16"
    assert review_payload["target_kind"] == "observation"
    assert review_payload["candidate_cell_ids"] == [7966, 8136]
    assert review_payload["output_raw"] == original
    assert original["match_method"] is None
    assert source_database_fingerprint(db) == before


def test_import_baseline_requires_complete_keys_and_atomic_replacement(tmp_path):
    from lyg13_ingest.import_agri import (
        expected_baseline_count_keys, source_database_fingerprint, write_import_baseline)
    import hashlib
    source = tmp_path / "source.db"
    source.write_bytes(b"source-instance-v1")
    baseline = tmp_path / "baseline.json"
    counts = {key: 0 for key in expected_baseline_count_keys()}
    write_import_baseline(baseline, source, counts)
    original = baseline.read_bytes()
    payload = json.loads(original)
    assert payload["source_fingerprint"] == hashlib.sha256(b"source-instance-v1").hexdigest()
    assert set(payload["counts"]) == expected_baseline_count_keys()
    counts.pop("observations.dim_geo.household_cnt")
    with pytest.raises(ValueError, match="计数键不完整"):
        write_import_baseline(baseline, source, counts)
    assert baseline.read_bytes() == original
    assert source_database_fingerprint(source) == payload["source_fingerprint"]


def test_import_baseline_requires_two_valid_writes_and_rejects_first_or_corrupt_previous(tmp_path):
    from lyg13_ingest.import_agri import expected_baseline_count_keys, write_import_baseline
    source = tmp_path / "source.db"
    source.write_bytes(b"source-instance-v1")
    baseline = tmp_path / "baseline.json"
    counts = {key: 0 for key in expected_baseline_count_keys()}
    write_import_baseline(baseline, source, counts)
    first = json.loads(baseline.read_text(encoding="utf-8"))
    assert first["generated_at"]
    assert first["idempotency_proof"]["matched"] is False
    assert first["idempotency_proof"]["differences"]
    first_generated_at = first["generated_at"]
    write_import_baseline(baseline, source, counts)
    second = json.loads(baseline.read_text(encoding="utf-8"))
    proof = second["idempotency_proof"]
    assert proof["matched"] is True and proof["differences"] == []
    assert proof["previous_generated_at"] == first_generated_at
    assert set(proof["compared_keys"]) == expected_baseline_count_keys()
    broken = tmp_path / "broken.json"
    broken.write_text("not-json", encoding="utf-8")
    write_import_baseline(broken, source, counts)
    assert json.loads(broken.read_text(encoding="utf-8"))["idempotency_proof"]["matched"] is False
    missing_key = tmp_path / "missing-key.json"
    missing_key.write_text(json.dumps(first), encoding="utf-8")
    missing_key_payload = json.loads(missing_key.read_text(encoding="utf-8"))
    missing_key_payload["counts"].pop("documents")
    missing_key.write_text(json.dumps(missing_key_payload), encoding="utf-8")
    write_import_baseline(missing_key, source, counts)
    proof = json.loads(missing_key.read_text(encoding="utf-8"))["idempotency_proof"]
    assert proof["matched"] is False
    assert any("documents" in str(item) for item in proof["differences"])


def test_record_anchor_rules_use_real_nonempty_status_and_item():
    soil = {"station_code": "CQ001", "depth": None, "metric": "墒情状态",
            "value": None, "status": "干旱"}
    anchor = record_anchor_rule("fact_soil_moisture", soil)
    assert anchor["source_field"] == "status"
    assert anchor["source_value"] == "干旱"
    assert anchor["rule"]["col_label_suffix"] == ":墒情状态"
    assert anchor["rule"]["context_values"] == ["CQ001"]

    subject = {"seq_no": "", "indicator": "种植主体类型", "item": "家庭农场", "unit": "",
               "value_text": "", "value_num": None}
    anchor = record_anchor_rule("fact_subject_indicator", subject)
    assert anchor["source_field"] == "item"
    assert anchor["source_value"] == "家庭农场"
    assert anchor["transform"] == "item_prefix"
    assert anchor["rule"]["col_label"] == "监测内容"


def test_geo_derivation_lists_contributing_primary_keys_and_review_query():
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE dim_household (id INTEGER, file_id INTEGER, county TEXT, town TEXT, village TEXT)")
    conn.execute("CREATE TABLE dim_subject (id INTEGER, file_id INTEGER, county TEXT, town TEXT, village TEXT)")
    conn.execute("INSERT INTO dim_household VALUES (7, 1698, '巴南区', '接龙镇', '塘边村')")
    conn.execute("INSERT INTO dim_subject VALUES (3, 1, '巴南区', '接龙镇', '塘边村')")
    row = {"county": "巴南区", "town": "接龙镇", "village": "塘边村"}
    result = geo_derivation(conn, row, "household_cnt")
    assert result["contribution_count"] == 1
    assert result["contributions"] == [{
        "source_table": "dim_household", "source_pk": "7",
        "anchor": "lyg-data:agri/dim_household/7", "file_id": 1698,
    }]
    assert "SELECT id, file_id FROM dim_household" in result["query"]
    assert result["params"] == ["巴南区", "接龙镇", "塘边村"]


def test_document_metadata_labels_synthetic_fingerprint_and_real_content_hash():
    import hashlib
    row = {"md5": "abc123", "rel_path": "a/b.xls"}
    result = document_metadata(row)
    assert result["sha256"] == hashlib.sha256(b"abc123\0a/b.xls").hexdigest()
    assert result["fingerprint_algorithm"] == "sha256(md5+NUL+rel_path)"
    assert result["content_hash_algorithm"] == "md5"
    assert result["source_md5"] == "abc123"


def _evidence_db(path):
    import sqlite3
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE dim_sheet (id INTEGER, file_id INTEGER, sheet_name TEXT)")
    conn.execute("""CREATE TABLE fact_cell (
        id INTEGER, sheet_id INTEGER, file_id INTEGER, row_idx INTEGER, col_idx INTEGER,
        row_label TEXT, col_label TEXT, value_text TEXT, value_num REAL)""")
    conn.execute("""CREATE TABLE fact_fertilizer_use (
        id INTEGER, file_id TEXT, year TEXT, region TEXT, period TEXT,
        nutrient TEXT, crop TEXT, value REAL)""")
    conn.execute("""CREATE TABLE fact_soil_moisture (
        id INTEGER, file_id INTEGER, period TEXT, station_code TEXT, depth TEXT,
        metric TEXT, value REAL, status TEXT, trend TEXT)""")
    conn.execute("""CREATE TABLE dim_household (
        id INTEGER, file_id INTEGER, county TEXT, town TEXT, village TEXT)""")
    conn.execute("""CREATE TABLE dim_subject (
        id INTEGER, file_id INTEGER, county TEXT, town TEXT, village TEXT)""")
    conn.execute("INSERT INTO dim_sheet VALUES (1, 1, 'Sheet0')")
    conn.commit()
    conn.close()


def test_evidence_resolver_persists_ordered_group_proof(tmp_path):
    import json
    import sqlite3
    db = tmp_path / "evidence.db"
    _evidence_db(db)
    conn = sqlite3.connect(db)
    conn.executemany("INSERT INTO fact_fertilizer_use VALUES (?,?,?,?,?,?,?,?)", [
        (1, "1", "2024", "合计", "本期", "N", "上期", 0.0),
        (2, "1", "2024", "合计", "本期", "N", "上期", 0.0),
    ])
    conn.executemany("INSERT INTO fact_cell VALUES (?,?,?,?,?,?,?,?,?)", [
        (10, 1, 1, 3, 2, "合计", "N/水稻/上期", "0.0", 0.0),
        (11, 1, 1, 3, 3, "合计", "N/小麦/上期", "0.0", 0.0),
    ])
    conn.commit()
    conn.close()
    resolver = EvidenceResolver(db, {1: {"id": 1, "rel_path": "a.xls"}})
    try:
        row = {"id": 2, "file_id": "1", "_normalized_file_id": 1, "year": "2024",
               "region": "合计", "period": "本期", "nutrient": "N", "crop": "上期",
               "value": 0.0}
        prov = resolver.provenance("entity-2", "fact_fertilizer_use", row, "value",
                                   evidence_match("fact_fertilizer_use", row, "value"), "entity")
        payload = json.loads(prov["output_raw"])
        assert payload["cell_id"] == 11
        assert payload["match_method"] == "ordered_bijection"
        assert payload["ordinal"] == 2
        assert payload["candidate_count"] == 2
        assert payload["group_key"]["nutrient"] == "N"
        assert payload["validation"]["values_and_labels_verified"] is True
        assert payload["unmatched_reason"] is None
    finally:
        resolver.close()


def test_evidence_resolver_uses_real_status_anchor_for_empty_value(tmp_path):
    import json
    import sqlite3
    db = tmp_path / "evidence.db"
    _evidence_db(db)
    conn = sqlite3.connect(db)
    conn.executemany("INSERT INTO fact_cell VALUES (?,?,?,?,?,?,?,?,?)", [
        (20, 1, 1, 1, 3, "渝中", "站点编号", "CQ001", None),
        (21, 1, 1, 1, 9, "渝中", "2025-01:墒情状态", "干旱", None),
    ])
    conn.commit()
    conn.close()
    resolver = EvidenceResolver(db, {1: {"id": 1, "rel_path": "a.xls"}})
    try:
        row = {"id": 4, "_normalized_file_id": 1, "station_code": "CQ001", "depth": None,
               "metric": "墒情状态", "value": None, "status": "干旱", "trend": "下降"}
        prov = resolver.provenance("entity-4", "fact_soil_moisture", row, None, {}, "entity")
        payload = json.loads(prov["output_raw"])
        assert payload["match_method"] == "record_anchor"
        assert payload["cell_id"] == 21
        assert payload["anchor"]["source_field"] == "status"
        assert payload["anchor"]["source_value"] == "干旱"
        assert payload["source_value"] is None
        assert payload["unmatched_reason"] is None
    finally:
        resolver.close()


def test_empty_subject_items_use_group_bijection_for_record_anchor(tmp_path):
    import json
    import sqlite3
    db = tmp_path / "evidence.db"
    _evidence_db(db)
    conn = sqlite3.connect(db)
    conn.execute("""CREATE TABLE fact_subject_indicator (
        id INTEGER, file_id INTEGER, subject_id INTEGER, seq_no TEXT, indicator TEXT,
        item TEXT, unit TEXT, value_text TEXT, value_num REAL)""")
    conn.executemany("INSERT INTO fact_subject_indicator VALUES (?,?,?,?,?,?,?,?,?)", [
        (1, 1, 1, "", "种植主体类型", "其他", "", "", None),
        (2, 1, 1, "", "种植作物", "其他", "", "", None),
        (3, 1, 1, "4", "主体名称", "—", "—", "", None),
    ])
    conn.executemany("INSERT INTO fact_cell VALUES (?,?,?,?,?,?,?,?,?)", [
        (40, 1, 1, 16, 3, "其他", "监测内容", "其他", None),
        (41, 1, 1, 24, 3, "其他", "监测内容", "其他", None),
        (42, 1, 1, 30, 1, "4", "监测指标", "主体名称", None),
        (43, 1, 1, 31, 1, "4", "监测指标", "主体名称", None),
    ])
    conn.commit()
    conn.close()
    resolver = EvidenceResolver(db, {1: {"id": 1, "rel_path": "a.xls"}})
    try:
        row = {"id": 2, "file_id": 1, "_normalized_file_id": 1, "subject_id": 1,
               "seq_no": "", "indicator": "种植作物", "item": "其他", "unit": "",
               "value_text": "", "value_num": None}
        prov = resolver.provenance("subject-indicator-2", "fact_subject_indicator", row, None,
                                   {}, "entity")
        payload = json.loads(prov["output_raw"])
        assert payload["match_method"] == "record_anchor"
        assert payload["cell_id"] == 41
        assert payload["ordinal"] == 2
        assert payload["candidate_count"] == 3
        assert payload["unmatched_reason"] is None
        row.update({"id": 3, "seq_no": "4", "indicator": "主体名称", "item": "—", "unit": "—"})
        prov = resolver.provenance("subject-indicator-3", "fact_subject_indicator", row, None,
                                   {}, "entity")
        payload = json.loads(prov["output_raw"])
        assert payload["match_method"] == "record_anchor"
        assert payload["cell_id"] == 42
        assert payload["anchor"]["source_field"] == "indicator"
        assert payload["unmatched_reason"] is None
    finally:
        resolver.close()


def test_conflicting_nonempty_subject_observation_cannot_use_alternate_record_anchor(tmp_path):
    import json
    import sqlite3
    db = tmp_path / "evidence.db"
    _evidence_db(db)
    conn = sqlite3.connect(db)
    conn.execute("""CREATE TABLE fact_subject_indicator (
        id INTEGER, file_id INTEGER, subject_id INTEGER, seq_no TEXT, indicator TEXT,
        item TEXT, unit TEXT, value_text TEXT, value_num REAL)""")
    conn.executemany("INSERT INTO fact_subject_indicator VALUES (?,?,?,?,?,?,?,?,?)", [
        (1, 1, 1, "4", "主体名称", "—", "—", "测试主体", None),
        (2, 1, 1, "14", "用种情况", "用种量/（公斤）", "（公斤）", "1.5公斤", None),
        (3, 1, 1, "", "用种情况", "种子单价/（元/公斤）", "（元/公斤）", "85", 85.0),
    ])
    conn.executemany("INSERT INTO fact_cell VALUES (?,?,?,?,?,?,?,?,?)", [
        (30, 1, 1, 5, 4, "4", "数据", "测试主体", None),
        (31, 1, 1, 34, 3, "14", "监测内容", "用种量", None),
        (32, 1, 1, 34, 4, "14", "数据", "1.5公斤", None),
        (33, 1, 1, 35, 3, "（元/公斤）", "监测内容", "种子单价", None),
        (34, 1, 1, 35, 4, "（元/公斤）", "数据", "85", 85.0),
    ])
    conn.commit()
    conn.close()
    resolver = EvidenceResolver(db, {1: {"id": 1, "rel_path": "a.xls"}})
    try:
        row = {"id": 1, "file_id": 1, "_normalized_file_id": 1, "subject_name": "测试主体",
               "seed_use": 85.0}
        prov = resolver.provenance("subject-1/observation/seed_use", "dim_subject", row, "seed_use",
                                   evidence_match("dim_subject", row, "seed_use"), "observation")
        payload = json.loads(prov["output_raw"])
        assert payload["source_value"] == 85.0
        assert payload["match_method"] is None
        assert payload.get("anchor") is None
        assert "无同时满足" in payload["unmatched_reason"] or "ordered_bijection" in payload["unmatched_reason"]
    finally:
        resolver.close()


def test_subject_record_anchor_tries_next_provable_field(tmp_path):
    import json
    import sqlite3
    db = tmp_path / "evidence.db"
    _evidence_db(db)
    conn = sqlite3.connect(db)
    conn.execute("""CREATE TABLE fact_subject_indicator (
        id INTEGER, file_id INTEGER, subject_id INTEGER, seq_no TEXT, indicator TEXT,
        item TEXT, unit TEXT, value_text TEXT, value_num REAL)""")
    conn.executemany("INSERT INTO fact_subject_indicator VALUES (?,?,?,?,?,?,?,?,?)", [
        (1, 1, 1, "10", "土地流转", "土地流转面积/（亩）", "（亩）", "46亩", None),
        (2, 1, 1, "", "土地流转", "平均土地流转费用/（元/亩）", "（元/亩）", "400", 400.0),
        (3, 1, 1, "11", "播种面积情况", "本季播种面积/（亩）", "（亩）", "50", 50.0),
    ])
    conn.executemany("INSERT INTO fact_cell VALUES (?,?,?,?,?,?,?,?,?)", [
        (50, 1, 1, 25, 4, "10", "数据", "46亩", None),
        (51, 1, 1, 26, 4, "（元/亩）", "数据", "400", 400.0),
        (52, 1, 1, 126, 4, "（元/亩）", "数据", "400", 400.0),
        (53, 1, 1, 28, 4, "11", "数据", "50", 50.0),
        (54, 1, 1, 28, 3, "11", "监测内容", "本季播种面积", None),
    ])
    conn.commit()
    conn.close()
    resolver = EvidenceResolver(db, {1: {"id": 1, "rel_path": "a.xls"}})
    try:
        row = {"id": 1, "file_id": 1, "_normalized_file_id": 1,
               "land_transfer_area": 400.0, "land_transfer_fee": 400.0, "sow_area": 50.0}
        prov = resolver.provenance("subject-1", "dim_subject", row, None, {}, "entity")
        payload = json.loads(prov["output_raw"])
        assert payload["match_method"] == "record_anchor"
        assert payload["anchor"]["source_field"] == "sow_area"
        assert payload["cell_id"] == 53
        assert payload["unmatched_reason"] is None
        assert [item["source_field"] for item in record_anchor_candidates("dim_subject", row)][:3] == [
            "land_transfer_area", "land_transfer_fee", "sow_area"]
    finally:
        resolver.close()


def test_zero_contribution_geo_count_is_replayable_derived_zero(tmp_path):
    import json
    db = tmp_path / "evidence.db"
    _evidence_db(db)
    resolver = EvidenceResolver(db, {})
    try:
        row = {"id": 1, "county": "巴南区", "town": "接龙镇", "village": "塘边村",
               "household_cnt": 0, "subject_cnt": 0}
        prov = resolver.provenance("geo-1:household_cnt", "dim_geo", row, "household_cnt",
                                   {}, "observation")
        payload = json.loads(prov["output_raw"])
        derivation = payload["derivation"]
        assert payload["match_method"] == "derived"
        assert payload["evidence_kind"] == "derived"
        assert payload["source_field"] == "household_cnt"
        assert payload["source_value"] == 0
        assert payload["file_id"] is None
        assert payload["cell_id"] is None
        assert prov["source_doc_id"] is None
        assert payload["unmatched_reason"] is None
        assert derivation["derivation_kind"] == "zero_contributor_count"
        assert derivation["contributor_pks"] == []
        assert derivation["contributions"] == []
        assert derivation["contribution_count"] == 0
        assert derivation["expected_count"] == 0
        assert derivation["region_path"] == ["巴南区", "接龙镇", "塘边村"]
        assert "dim_household" in derivation["query"]
        assert derivation["params"] == derivation["region_path"]
    finally:
        resolver.close()


def test_zero_contributor_query_does_not_derive_nonzero_geo_observation(tmp_path):
    import json
    db = tmp_path / "evidence.db"
    _evidence_db(db)
    resolver = EvidenceResolver(db, {})
    try:
        row = {"id": 1, "county": "巴南区", "town": "接龙镇", "village": "塘边村",
               "household_cnt": 1, "subject_cnt": 0}
        prov = resolver.provenance("geo-1:household_cnt", "dim_geo", row, "household_cnt",
                                   {}, "observation")
        payload = json.loads(prov["output_raw"])
        assert payload["match_method"] is None
        assert payload.get("derivation") is None
        assert "贡献数=0" in payload["unmatched_reason"]
        assert "观测值=1" in payload["unmatched_reason"]
    finally:
        resolver.close()


def test_evidence_resolver_derives_geo_count_from_contributions(tmp_path):
    import json
    import sqlite3
    db = tmp_path / "evidence.db"
    _evidence_db(db)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO dim_household VALUES (7, 1698, '巴南区', '接龙镇', '塘边村')")
    conn.commit()
    conn.close()
    resolver = EvidenceResolver(db, {})
    try:
        row = {"id": 1, "county": "巴南区", "town": "接龙镇", "village": "塘边村",
               "household_cnt": 1, "subject_cnt": 0}
        prov = resolver.provenance("geo-1", "dim_geo", row, "household_cnt", {}, "observation")
        payload = json.loads(prov["output_raw"])
        assert payload["match_method"] == "derived"
        assert payload["derivation"]["contribution_count"] == 1
        assert payload["derivation"]["contributions"][0]["source_pk"] == "7"
        assert payload["unmatched_reason"] is None
    finally:
        resolver.close()
