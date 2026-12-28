"""粮油处 13 项农情 SQLite 数据幂等导入 PostgreSQL。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from itertools import islice
from pathlib import Path
from typing import Any, Iterable, Iterator
from urllib.parse import quote

import psycopg

BASE_DIR = Path(__file__).resolve().parent.parent
MAPPING_PATH = BASE_DIR / "ontology" / "lyg-agri-mapping.json"
MAPPING = json.loads(MAPPING_PATH.read_text(encoding="utf-8"))
REVIEW_SHA256 = MAPPING["review_sha256"]
DEFAULT_DB = Path(r"c:\semantica rice\database\粮油处13项数据.db")
ACTIVITY_ID = "agri-lyg13-import"
AGENT_ID = "lyg13-agri-importer"
RULE_VERSION = f"agri-import-v1:{REVIEW_SHA256}"

TABLE_SPECS = {
    "dim_file": "lyg:Document",
    "dim_geo": "lyg:Region",
    "dim_subject": "lyg-agri:CropSubject",
    "dim_household": "lyg-agri:Household",
    "dim_big_grower": "lyg-agri:BigGrower",
    "dim_pesticide_enterprise": "lyg-agri:AgriInputEnterprise",
    "fact_big_grower_crop": "lyg-agri:GrowerCropRecord",
    "fact_density": "lyg-agri:DensityRecord",
    "fact_disaster_summary": "lyg-agri:DisasterEvent",
    "fact_fertilizer_reg": "lyg-agri:FertilizerRegistration",
    "fact_fertilizer_use": "lyg-agri:FertilizerUseRecord",
    "fact_household_crop": "lyg-agri:HouseholdCropRecord",
    "fact_pest_weekly": "lyg-agri:PestOccurrence",
    "fact_pesticide_monthly": "lyg-agri:EnterpriseReport",
    "fact_pesticide_store": "lyg-agri:AgriInputStore",
    "fact_report_value": "lyg-agri:ReportValueRecord",
    "fact_soil_moisture": "lyg-agri:SoilMoistureRecord",
    "fact_subject_indicator": "lyg-agri:SubjectIndicatorRecord",
    "fact_yield_project": "lyg-agri:YieldProject",
}

NUMERIC_FIELDS = {
    "dim_geo": {"household_cnt": "county", "subject_cnt": "county"},
    "dim_subject": {field: "crop_type" for field in (
        "land_transfer_area", "land_transfer_fee", "sow_area", "seed_use", "seed_price",
        "seedling_class1", "seedling_class2", "seedling_class3", "density", "cost_per_mu",
        "disaster_affected", "disaster_damaged", "disaster_lost", "pest_area", "total_yield",
        "reserve_grain", "reserve_price", "other_sales", "other_price")},
    "dim_household": {"total_area": "household_name", "total_yield": "household_name"},
    "dim_big_grower": {"total_area": "grower_name"},
    "fact_big_grower_crop": {"area": "crop"},
    "fact_density": {field: "crop" for field in (
        "density_2025", "density_2026", "change_value", "change_rate")},
    "fact_disaster_summary": {"value": "metric"},
    "fact_fertilizer_use": {"value": "nutrient"},
    "fact_household_crop": {"area": "crop", "yield": "crop"},
    "fact_pest_weekly": {field: "pest" for field in (
        "area_current", "area_current_yoy", "area_new", "area_cum", "area_cum_yoy",
        "area_need_control", "area_need_control_yoy", "area_controlled_week",
        "area_controlled_cum", "control_effect", "area_still_need", "density_avg", "density_max")},
    "fact_pesticide_monthly": {field: "enterprise" for field in (
        "input_amount", "staff_count", "pesticide_staff")},
    "fact_report_value": {"actual": "indicator", "last_year": "indicator", "diff": "indicator"},
    "fact_soil_moisture": {"value": "metric"},
    "fact_subject_indicator": {"value_num": "indicator"},
    "fact_yield_project": {"amount": "task"},
}

PEST_LABELS = {
    "area_current": "当前发生面积（万亩）",
    "area_current_yoy": "当前发生面积比上年同期增减%",
    "area_new": "本周新增发生面积（万亩）",
    "area_cum": "累计发生面积（万亩）",
    "area_cum_yoy": "累计发生面积比上年同期增减%",
    "area_need_control": "当前需防治面积（万亩）",
    "area_need_control_yoy": "当前需防治面积比上年同期增减%",
    "area_controlled_week": "本周完成防治面积（万亩）",
    "area_controlled_cum": "累计防治面积（万亩）",
    "control_effect": "防治效果%",
    "area_still_need": "当前仍需防治面积（万亩）",
    "density_avg": "平均密度",
    "density_max": "最高密度",
}

SUBJECT_INDICATORS = {
    "land_transfer_area": ("土地流转", "土地流转面积"),
    "land_transfer_fee": ("土地流转", "平均土地流转费用"),
    "sow_area": ("播种面积情况", "本季播种面积"),
    "seed_use": ("用种情况", "用种量"),
    "seed_price": ("用种情况", "种子单价"),
    "seedling_class1": ("苗期", "一类苗占比（壮苗）"),
    "seedling_class2": ("苗期", "二类苗占比（正常）"),
    "seedling_class3": ("苗期", "三类苗占比（弱苗及旺苗）"),
    "density": ("种植密度（株/亩）", "亩均种植株数"),
    "cost_per_mu": ("亩均生产成本", "亩均生产成本"),
    "disaster_affected": ("灾害情况", "气象灾害受灾面积"),
    "disaster_damaged": ("灾害情况", "气象灾害成灾面积"),
    "disaster_lost": ("灾害情况", "气象灾害绝收面积"),
    "pest_area": ("灾害情况", "病虫草害发生面积"),
    "total_yield": ("产量情况", "本季总产量"),
    "reserve_grain": ("储备粮收购情况", "交储备粮量"),
    "reserve_price": ("储备粮收购情况", "储备粮收购价格"),
    "other_sales": ("其他销售情况", "其他销售量"),
    "other_price": ("其他销售情况", "其他销售单价"),
}


def _item_context(item: Any) -> list[str]:
    text = _text(item)
    if not text or text in {"—", "-"}:
        return []
    return [text.split("/", 1)[0]]


def evidence_match(source_table: str, row: dict[str, Any], field: str) -> dict[str, Any]:
    """返回可由源表字段直接证明的单元格过滤条件。"""
    rule: dict[str, Any] = {}
    if source_table == "fact_disaster_summary":
        region, crop = _text(row.get("region")), _text(row.get("crop"))
        rule = {"sheet_name": row.get("sheet_name"),
                "row_label": region if region and crop else crop or region,
                "col_label": "/".join(part for part in (
                    crop if region and crop else None, row.get("disaster"), row.get("metric"))
                    if _text(part)),
                "forbidden_previous_contexts": ["受灾万吨", "成灾万吨", "绝收万吨"],
                "previous_context_lookback": 100}
    elif source_table == "fact_report_value":
        rule = {"row_label": row.get("indicator"),
                "col_label": {"actual": "当年实际", "last_year": "上年同期",
                              "diff": "增减数"}.get(field, "项目")}
        if field == "last_year":
            rule["col_label_alternatives"] = ["上年同期", "上年实际"]
    elif source_table == "fact_subject_indicator":
        items = _item_context(row.get("item"))
        seq_no, unit = _text(row.get("seq_no")), _text(row.get("unit"))
        row_label = seq_no or (unit if unit not in {"", "—", "-"} else None) or (items[0] if items else None)
        rule = {"row_label": row_label, "col_label": "数据", "context_values": items}
    elif source_table == "dim_subject" and field in SUBJECT_INDICATORS:
        indicator, item = SUBJECT_INDICATORS[field]
        rule = {"col_label": "数据", "context_values": [indicator, item]}
    elif source_table == "fact_soil_moisture":
        label_parts = [row.get("depth"), row.get("metric")]
        rule = {"col_label_suffix": "".join(f":{part}" for part in label_parts if _text(part)),
                "context_values": [row.get("station_code")]}
    elif source_table == "fact_yield_project":
        rule = {"sheet_name": row.get("sheet_name"), "row_label": row.get("county"),
                "col_label": row.get("task")}
    elif source_table == "fact_fertilizer_use":
        rule = {"row_label": row.get("region"),
                "col_label_prefix": f"{row.get('nutrient')}/",
                "col_label_suffix": f"/{row.get('crop')}",
                "context_values": [row.get("period")]}
    elif source_table == "fact_big_grower_crop":
        rule = {"row_label": row.get("_seq_no"),
                "col_label_suffix": f"/{row.get('crop')}",
                "context_values": [row.get("_grower_name"), row.get("_location"),
                                   row.get("_phone"), row.get("_county")]}
    elif source_table == "dim_big_grower":
        contexts = [row.get("grower_name"), row.get("location"), row.get("phone"), row.get("county")]
        if field == "total_area":
            rule = {"row_label": row.get("seq_no"), "col_label_suffix": "/合计",
                    "context_values": contexts}
        else:
            rule = {"row_label": row.get("seq_no"), "col_label": "种粮大户姓名",
                    "context_values": contexts}
    elif source_table == "dim_household":
        if field == "total_yield":
            rule = {"row_label": "产量（吨）", "col_label": "数据",
                    "offset_contexts": {-1: ["全年粮油总计"]}}
        elif field == "total_area":
            rule = {"col_label": "数据", "context_values": ["全年粮油总计"]}
        elif field in {"county", "town", "village", "household_name", "credit_code",
                       "legal_person", "phone"}:
            sequence = {"county": "1", "town": "2", "village": "3", "household_name": "4",
                        "credit_code": "5", "legal_person": "6", "phone": "7"}
            rule = {"row_label": sequence[field], "col_label": "具体信息"}
        else:
            rule = {"context_values": ["主体名称"]}
    elif source_table == "dim_subject":
        if field in SUBJECT_INDICATORS:
            indicator, item = SUBJECT_INDICATORS[field]
            rule = {"col_label": "数据", "context_values": [indicator, item]}
        elif field in {"county", "town", "village", "subject_name", "credit_code",
                       "legal_person", "phone"}:
            sequence = {"county": "1", "town": "2", "village": "3", "subject_name": "4",
                        "credit_code": "5", "legal_person": "6", "phone": "7"}
            rule = {"row_label": sequence[field], "col_label": "数据"}
        else:
            rule = {"context_values": ["主体名称"]}
    elif source_table == "dim_pesticide_enterprise":
        rule = {"col_label": "企业名称", "context_values": [row.get("ent_id"), row.get("address")]}
    elif source_table == "fact_pesticide_store":
        rule = {"row_label": row.get("name"), "col_label": "企业名称",
                "context_values": [row.get("credit_code"), row.get("address")]}
    elif source_table == "fact_fertilizer_reg":
        rule = {"col_label": "证号", "context_values": [row.get("company")]}
    elif source_table == "fact_household_crop":
        if field == "area":
            rule = {"row_label": row.get("crop"), "col_label": "数据",
                    "offset_contexts": {1: [_text(row.get("yield"))]}}
        elif field == "yield":
            rule = {"row_label": "产量（吨）", "col_label": "数据",
                    "offset_contexts": {-1: [row.get("crop")]}}
        else:
            rule = {"row_label": row.get("crop"), "col_label": "监测指标"}
    elif source_table == "fact_pest_weekly":
        rule = {"col_label": PEST_LABELS.get(field, "病虫名称")}
        if field != "pest":
            rule["row_label"] = row.get("pest")
    elif source_table == "fact_density":
        rule = {"sheet_name": "汇总", "row_label": row.get("crop"),
                "col_label": {"density_2025": "全市平均密度（亩株/窝数）",
                              "density_2026": "列3", "change_value": "列4",
                              "change_rate": "增幅"}.get(field)}
    elif source_table == "fact_pesticide_monthly":
        rule = {"row_label": row.get("enterprise"),
                "col_label": {"input_amount": "农药生产投入", "staff_count": "职工人数",
                              "pesticide_staff": "从事农药人数"}.get(field, "企业名称"),
                "context_values": [row.get("report_date"), row.get("address")]}
    return {key: value for key, value in rule.items() if value is not None}


def record_id(source_table: str, source_pk: Any) -> str:
    return f"lyg-data:agri/{quote(source_table, safe='')}/{quote(str(source_pk), safe='')}"


def document_id(file_id: Any) -> str:
    return f"lyg-data:agri/document/{quote(str(file_id), safe='')}"


def observation_id(record_entity_id: str, field: str) -> str:
    return f"{record_entity_id}/observation/{quote(field, safe='')}"


def region_id(level: str, county: Any = None, town: Any = None, village: Any = None) -> str:
    path = [None if value is None or str(value).strip() == "" else str(value).strip()
            for value in (county, town, village)]
    digest = hashlib.sha256(
        json.dumps([level, *path], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]
    return f"lyg-data:agri/region/{digest}"


def commodity_id(name: str) -> str:
    normalized = str(name).strip()
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]
    return f"lyg-data:agri/commodity/{digest}"


def normalize_file_id(value: Any, registered_file_ids: set[int]) -> int:
    if value is None or isinstance(value, bool):
        raise ValueError(f"file_id 无法安全转换为整数：{value!r}")
    text = str(value).strip()
    if not re.fullmatch(r"[+-]?\d+", text):
        raise ValueError(f"file_id 无法安全转换为整数：{value!r}")
    result = int(text)
    if result not in registered_file_ids:
        raise ValueError(f"file_id 未登记于 dim_file：{value!r}")
    return result


def _number_equal(left: Any, right: Any) -> bool:
    if left is None or right is None:
        return False
    try:
        return Decimal(str(left)) == Decimal(str(right))
    except Exception:
        return False


def _number_from_text(value: Any) -> Decimal | None:
    text = _text(value)
    match = re.fullmatch(
        r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))(?:\s*[%/A-Za-z\u4e00-\u9fff（）()·㎏㎡]+)?",
        text)
    if not match:
        return None
    try:
        return Decimal(match.group(1))
    except Exception:
        return None


def _cell_number_equal(expected: Any, cell: Any) -> bool:
    if _number_equal(expected, cell["value_num"]):
        return True
    numeric = _number_from_text(cell["value_text"])
    return numeric is not None and _number_equal(expected, numeric)


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _label(value: Any) -> str:
    return (re.sub(r"\s+", "", _text(value)).replace("(", "（").replace(")", "）")
            .replace("“", "").replace("”", ""))


def _numeric_context(value: Any) -> str | None:
    try:
        return "num:" + str(Decimal(str(value)).normalize())
    except Exception:
        return None


def _context_present(row_values: set[str], value: str) -> bool:
    numeric = _numeric_context(value)
    return value in row_values or (numeric is not None and numeric in row_values)


def _proof_label_equal(actual: Any, expected: Any) -> bool:
    left, right = _label(actual), _label(expected)
    return left == right or (right == "监测内容" and left.startswith("监测内容（"))


class CellIndex:
    """按源值和语义坐标裁剪候选，避免灾情大量同值单元格的线性扫描。"""

    def __init__(self, cells: list[dict[str, Any]]) -> None:
        self.values: dict[tuple, list[dict[str, Any]]] = {}
        self.rows: dict[tuple, list[dict[str, Any]]] = {}
        self.row_columns: dict[tuple, list[dict[str, Any]]] = {}
        self.exact: dict[tuple, list[dict[str, Any]]] = {}
        self.contexts: dict[tuple[Any, Any], set[str]] = {}
        for cell in cells:
            context_key = (cell.get("sheet_id"), cell.get("row_idx"))
            self.contexts.setdefault(context_key, set()).add(_text(cell.get("value_text")))
            numeric_context = _numeric_context(cell.get("value_num"))
            if numeric_context:
                self.contexts[context_key].add(numeric_context)
            for key in self._keys(cell):
                self.values.setdefault(key, []).append(cell)
                self.rows.setdefault((key, _label(cell.get("row_label"))), []).append(cell)
                self.row_columns.setdefault((key, _label(cell.get("row_label")),
                                             _label(cell.get("col_label"))), []).append(cell)
                self.exact.setdefault((key, _text(cell.get("sheet_name")),
                                       _label(cell.get("row_label")),
                                       _label(cell.get("col_label"))), []).append(cell)

    @staticmethod
    def _keys(cell: dict[str, Any]) -> Iterator[tuple]:
        if cell.get("value_num") is not None:
            try:
                yield "n", str(Decimal(str(cell["value_num"])))
            except Exception:
                pass
        else:
            numeric = _number_from_text(cell.get("value_text"))
            if numeric is not None:
                yield "n", str(numeric)
        yield "t", _text(cell.get("value_text"))

    @staticmethod
    def _key(value: Any) -> tuple:
        numeric = isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)
        if numeric:
            return "n", str(Decimal(str(value)))
        return "t", _text(value)

    def pool(self, value: Any, rule: dict[str, Any]) -> list[dict[str, Any]]:
        key = self._key(value)
        row = rule.get("row_label")
        column = None if rule.get("col_label_alternatives") else rule.get("col_label")
        sheet = rule.get("sheet_name")
        if row is not None and column is not None and sheet is not None:
            return self.exact.get((key, _text(sheet), _label(row), _label(column)), [])
        if row is not None and column is not None:
            return self.row_columns.get((key, _label(row), _label(column)), [])
        if row is not None:
            return self.rows.get((key, _label(row)), [])
        return self.values.get(key, [])


def resolve_cell(
    cells: list[dict[str, Any]], value: Any, *, sheet_name: str | None = None,
    sheet_name_prefix: str | None = None, sheet_id: int | None = None, row_idx: int | None = None,
    row_label: str | None = None, col_label: str | None = None,
    col_label_alternatives: Iterable[str] | None = None,
    col_label_prefix: str | None = None, col_label_suffix: str | None = None,
    context_values: Iterable[Any] = (),
    offset_contexts: dict[int, Iterable[Any]] | None = None,
    forbidden_offset_contexts: dict[int, Iterable[Any]] | None = None,
    forbidden_previous_contexts: Iterable[Any] = (), previous_context_lookback: int = 0,
    candidate_pool: Iterable[dict[str, Any]] | None = None,
    row_contexts: dict[tuple[Any, Any], set[str]] | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """只用源值和语义标签唯一匹配；任何歧义均返回 unmatched 原因。"""
    candidates = []
    numeric = isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)
    pool = cells if candidate_pool is None else candidate_pool
    for candidate in pool:
        actual = candidate.get("value_num") if numeric else candidate.get("value_text")
        equal = _cell_number_equal(value, candidate) if numeric else _text(actual) == _text(value)
        if not equal:
            continue
        if sheet_name is not None and _text(candidate.get("sheet_name")) != _text(sheet_name):
            continue
        if sheet_name_prefix is not None and not _text(candidate.get("sheet_name")).startswith(
                _text(sheet_name_prefix)):
            continue
        if sheet_id is not None and candidate.get("sheet_id") != sheet_id:
            continue
        if row_idx is not None and candidate.get("row_idx") != row_idx:
            continue
        if row_label is not None and _label(candidate.get("row_label")) != _label(row_label):
            continue
        if (col_label is not None and not col_label_alternatives and
                _label(candidate.get("col_label")) != _label(col_label)):
            continue
        if col_label_alternatives and _label(candidate.get("col_label")) not in {
                _label(item) for item in col_label_alternatives}:
            continue
        label = _label(candidate.get("col_label"))
        if col_label_prefix is not None and not label.startswith(_label(col_label_prefix)):
            continue
        if col_label_suffix is not None and not label.endswith(_label(col_label_suffix)):
            continue
        candidates.append(candidate)

    grouped_contexts = {0: list(context_values)}
    if offset_contexts:
        grouped_contexts.update({int(offset): list(values)
                                 for offset, values in offset_contexts.items()})
    forbidden_previous = {_text(value) for value in forbidden_previous_contexts if _text(value)}
    by_row: dict[tuple[Any, Any], set[str]] = {}
    if row_contexts is not None:
        by_row = row_contexts
    elif (any(grouped_contexts.values()) or forbidden_offset_contexts or
          (forbidden_previous and previous_context_lookback > 0)):
        for item in cells:
            key = (item.get("sheet_id"), item.get("row_idx"))
            by_row.setdefault(key, set()).add(_text(item.get("value_text")))
            numeric_context = _numeric_context(item.get("value_num"))
            if numeric_context:
                by_row[key].add(numeric_context)
    if any(grouped_contexts.values()):
        for offset, values in grouped_contexts.items():
            contexts = [_text(value) for value in values if _text(value)]
            if not contexts:
                continue
            candidates = [item for item in candidates if all(
                _context_present(by_row.get((item.get("sheet_id"), item.get("row_idx") + offset), set()),
                                 context)
                for context in contexts
            )]
    if forbidden_offset_contexts:
        for offset, values in forbidden_offset_contexts.items():
            forbidden = [_text(value) for value in values if _text(value)]
            candidates = [item for item in candidates if not any(
                context in by_row.get((item.get("sheet_id"), item.get("row_idx") + int(offset)), set())
                for context in forbidden
            )]
    if forbidden_previous and previous_context_lookback > 0:
        candidates = [item for item in candidates if not any(
            context in by_row.get((item.get("sheet_id"), item.get("row_idx") - offset), set())
            for offset in range(1, previous_context_lookback + 1) for context in forbidden_previous
        )]
    if len(candidates) == 1:
        return candidates[0], None
    if not candidates:
        return None, "无同时满足源值及语义标签的单元格"
    ids = ",".join(str(item["id"]) for item in candidates[:20])
    return None, f"匹配单元格不唯一（{len(candidates)} 个候选：{ids}）"


def _ordered_row_match(source: dict[str, Any], row_cells: list[dict[str, Any]], fields: dict[str, Any],
                       select_matching_duplicates: bool, optional: set[str]
                       ) -> tuple[dict[str, dict[str, Any]] | None, str | None]:
    by_field: dict[str, dict[str, Any]] = {}
    for field, expected_label in fields.items():
        if expected_label is None:
            found = row_cells if len(fields) == 1 else []
        else:
            expected_labels = (expected_label if isinstance(expected_label, (list, tuple))
                               else [expected_label])
            found = []
            for value in expected_labels:
                found = [item for item in row_cells
                         if _proof_label_equal(item.get("col_label"), value)]
                if found:
                    break
        expected = source.get(field)
        blank = expected is None or (isinstance(expected, str) and not expected.strip())
        if (select_matching_duplicates or field in optional) and blank:
            found = []
        elif select_matching_duplicates and len(found) > 1:
            if isinstance(expected, (int, float, Decimal)) and not isinstance(expected, bool):
                matching = [item for item in found if _cell_number_equal(expected, item)]
            else:
                matching = [item for item in found if _text(expected) == _text(item.get("value_text"))]
            if len(matching) == 1:
                found = matching
        if len(found) > 1:
            return None, f"列标签不唯一：{field}"
        if found:
            by_field[field] = found[0]
    for field in fields:
        expected = source.get(field)
        target = by_field.get(field)
        blank = expected is None or (isinstance(expected, str) and not expected.strip())
        if blank:
            if target is not None and _text(target.get("value_text")):
                return None, f"空白值逐项校验失败：{field}"
            continue
        if target is None:
            if field in optional:
                continue
            return None, f"缺少单元格：{field}"
        if field.endswith("_text"):
            equal = _text(expected) == _text(target.get("value_text"))
        elif isinstance(expected, (int, float, Decimal)) and not isinstance(expected, bool):
            equal = _cell_number_equal(expected, target)
        else:
            equal = _text(expected) == _text(target.get("value_text"))
        if not equal:
            return None, f"值逐项校验失败：{field}"
    return by_field, None


def _ordered_anchor_flags(compatibility: list[list[bool]]) -> tuple[list[bool], int]:
    """匹配图中的交替环表示另一个同样满足值的排列；环外匹配边是无歧义锚点。"""
    n = len(compatibility)
    graph: list[list[int]] = [[] for _ in range(2 * n)]
    for source_index, row in enumerate(compatibility):
        for cell_index, compatible in enumerate(row):
            if compatible:
                if source_index == cell_index:
                    graph[n + cell_index].append(source_index)
                else:
                    graph[source_index].append(n + cell_index)
    index = 0
    stack: list[int] = []
    on_stack: set[int] = set()
    indexes: dict[int, int] = {}
    low: dict[int, int] = {}
    component: dict[int, int] = {}
    sizes: dict[int, int] = {}

    def visit(node: int) -> None:
        nonlocal index
        indexes[node] = low[node] = index
        index += 1
        stack.append(node)
        on_stack.add(node)
        for target in graph[node]:
            if target not in indexes:
                visit(target)
                low[node] = min(low[node], low[target])
            elif target in on_stack:
                low[node] = min(low[node], indexes[target])
        if low[node] == indexes[node]:
            component_id = node
            size = 0
            while True:
                member = stack.pop()
                on_stack.remove(member)
                component[member] = component_id
                size += 1
                if member == node:
                    break
            sizes[component_id] = size

    for node in range(2 * n):
        if node not in indexes:
            visit(node)
    flags = [not (component[i] == component[n + i] and sizes[component[i]] > 1)
             for i in range(n)]
    return flags, 2 if any(sizes[component[i]] > 1 and component[i] == component[n + i]
                           for i in range(n)) else 1


def ordered_bijection(
    source_rows: list[dict[str, Any]], cells: list[dict[str, Any]], *,
    fields: dict[str, Any], select_matching_duplicates: bool = False,
    optional_fields: set[str] | None = None,
) -> tuple[dict[int, dict[str, Any]], str | None]:
    """按源 id 和单元格坐标排序，并逐项验证整组值及可用列标签。"""
    ordered_sources = sorted(source_rows, key=lambda row: row["id"])
    if len({row["id"] for row in ordered_sources}) != len(ordered_sources):
        return {}, "ordered_bijection 源主键不是一一对应"
    grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for item in cells:
        key = ((item.get("sheet_id"), item.get("row_idx"), item.get("col_idx"), item["id"])
               if len(fields) == 1 else (item.get("sheet_id"), item.get("row_idx")))
        grouped.setdefault(key, []).append(item)
    ordered_cells = sorted(
        grouped.items(), key=lambda pair: (
            pair[0][0], pair[0][1],
            min((item.get("col_idx"), item["id"]) for item in pair[1]),
        ))
    if len(ordered_sources) != len(ordered_cells):
        return {}, (f"ordered_bijection 组数量不一致：源记录 {len(ordered_sources)}，"
                    f"候选行 {len(ordered_cells)}")
    matches: dict[int, dict[str, Any]] = {}
    used_cells: set[int] = set()
    optional = optional_fields or set()
    validation = {
        "source_order": "id", "cell_order": "sheet_id,row_idx,col_idx,id",
        "fields": fields, "values_and_labels_verified": True,
        "select_matching_duplicates": select_matching_duplicates,
        "optional_fields": sorted(optional),
    }
    compatibility: list[list[bool]] = []
    row_matches: list[list[dict[str, dict[str, Any]] | None]] = []
    for source in ordered_sources:
        compatible_row: list[bool] = []
        matched_row: list[dict[str, dict[str, Any]] | None] = []
        for _, row_cells in ordered_cells:
            by_field, error = _ordered_row_match(
                source, row_cells, fields, select_matching_duplicates, optional)
            compatible_row.append(error is None)
            matched_row.append(by_field)
        compatibility.append(compatible_row)
        row_matches.append(matched_row)
    anchor_flags, solution_count = _ordered_anchor_flags(compatibility)
    for ordinal, source in enumerate(ordered_sources, 1):
        by_field = row_matches[ordinal - 1][ordinal - 1]
        if by_field is None:
            return {}, f"ordered_bijection 第 {ordinal} 项逐项校验失败"
        for target in by_field.values():
            if target["id"] in used_cells:
                return {}, "ordered_bijection 单元格被重复分配，不是双射"
            used_cells.add(target["id"])
        matches[int(source["id"])] = {
            "cells": by_field, "ordinal": ordinal, "candidate_count": len(ordered_sources),
            "validation": {**validation, "anchor_eligible": anchor_flags[ordinal - 1],
                           "local_solution_count": solution_count},
        }
    return matches, None


def _ordered_source_key(payload: dict[str, Any]) -> tuple[Any, ...]:
    source_pk = str(payload.get("source_pk"))
    return (0, int(source_pk)) if re.fullmatch(r"\d+", source_pk) else (1, source_pk)


def _ordered_coordinate(payload: dict[str, Any]) -> tuple[Any, ...]:
    return (payload.get("sheet_id"), payload.get("row_idx"), payload.get("col_idx"),
            payload.get("cell_id"))


def _ordered_anchor_summary(payload: dict[str, Any] | None,
                            basis: str | None = None) -> dict[str, Any] | None:
    if payload is None:
        return None
    if basis is None:
        basis = "direct_value" if payload.get("match_method") == "direct_value" else "ordered_unique"
    return {"source_pk": payload.get("source_pk"), "source_field": payload.get("source_field"),
            "cell_id": payload.get("cell_id"), "sheet_id": payload.get("sheet_id"),
            "row_idx": payload.get("row_idx"), "col_idx": payload.get("col_idx"),
            "anchor_basis": basis}


def attach_global_order_proofs(records: list[dict[str, Any]]) -> dict[str, int]:
    """在整文件/源表序列上绑定无歧义锚点；重复组缺边界时不得声称精确匹配。"""
    grouped: dict[tuple[str, Any], list[dict[str, Any]]] = {}
    for record in records:
        payload = record["payload"]
        grouped.setdefault((payload["source_table"], payload.get("file_id")), []).append(record)
    stats = {"scopes": 0, "invalid_scopes": 0, "unmatched": 0, "ordered": 0}
    for scope, scope_records in grouped.items():
        stats["scopes"] += 1
        by_field: dict[tuple[str, str], dict[str, Any]] = {}
        field_records: dict[tuple[str, str], list[dict[str, Any]]] = {}
        scope_error = None
        for record in scope_records:
            payload = record["payload"]
            key = (str(payload.get("source_pk")), str(payload.get("source_field")))
            if key in by_field and _ordered_coordinate(by_field[key]["payload"]) != _ordered_coordinate(payload):
                scope_error = "同一源字段存在冲突坐标"
            by_field.setdefault(key, record)
            field_records.setdefault(key, []).append(record)
        sequence = sorted(by_field.items(), key=lambda pair: (
            _ordered_source_key(pair[1]["payload"]), _ordered_coordinate(pair[1]["payload"])))
        payloads = [record["payload"] for _, record in sequence]
        coordinates = [_ordered_coordinate(payload) for payload in payloads]
        if any(value is None for coordinate in coordinates for value in coordinate):
            scope_error = "全局序列存在不完整坐标"
        elif any(coordinates[index] >= coordinates[index + 1]
                 for index in range(len(coordinates) - 1)):
            scope_error = "不同源记录块或同记录字段坐标不是严格递增"
        canonical = [[payload.get("source_pk"), payload.get("source_field"), *coordinate]
                     for payload, coordinate in zip(payloads, coordinates)]
        digest = hashlib.sha256(json.dumps(canonical, ensure_ascii=False, separators=(",", ":"))
                                .encode("utf-8")).hexdigest()
        semantic = [(payload.get("match_method") == "direct_value" and
                     payload.get("evidence_stage") == "entity" and payload.get("candidate_count") == 1)
                    or (payload.get("match_method") == "ordered_bijection" and
                        bool((payload.get("validation") or {}).get("anchor_eligible")))
                    for payload in payloads]
        if scope_error:
            stats["invalid_scopes"] += 1
        parent_proofs: dict[str, dict[str, Any]] = {}
        for index, payload in enumerate(payloads):
            if payload.get("match_method") != "ordered_bijection":
                continue
            stats["ordered"] += 1
            if (payload.get("validation") or {}).get("mode") == "record_row_projection":
                continue
            source_pk = str(payload.get("source_pk"))
            previous_index = next((j for j in range(index - 1, -1, -1)
                                   if semantic[j] and str(payloads[j].get("source_pk")) != source_pk), None)
            next_index = next((j for j in range(index + 1, len(payloads))
                               if semantic[j] and str(payloads[j].get("source_pk")) != source_pk), None)
            before = payloads[previous_index] if previous_index is not None else None
            after = payloads[next_index] if next_index is not None else None
            requires_bounds = not semantic[index]
            bounds_ok = before is not None and after is not None
            valid = scope_error is None and (not requires_bounds or bounds_ok)
            reason = scope_error or ("重复证据元组缺少跨源记录的无歧义前后真实锚点"
                                     if requires_bounds and not bounds_ok else None)
            proof = {"proof_kind": "file_table_strict_order", "source_table": scope[0],
                     "file_id": scope[1], "source_order": "source_pk,coordinate_within_record",
                     "coordinate_order": "sheet_id,row_idx,col_idx,cell_id",
                     "sequence_count": len(payloads), "sequence_digest": digest,
                     "anchor_eligible": semantic[index], "requires_anchor_bounds": requires_bounds,
                     "previous_anchor": _ordered_anchor_summary(before),
                     "next_anchor": _ordered_anchor_summary(after),
                     "anchor_bounds_verified": not requires_bounds or bounds_ok,
                     "valid": valid, "error": reason}
            if payload.get("evidence_stage") == "entity":
                parent_proofs[str(payload.get("source_pk"))] = proof
            key = (str(payload.get("source_pk")), str(payload.get("source_field")))
            for record in field_records[key]:
                other = record["payload"]
                if other.get("match_method") != "ordered_bijection":
                    continue
                other["global_proof"] = proof
                if not valid:
                    other["match_method"] = None
                    other["unmatched_reason"] = f"global_proof 无效：{reason}"
                    stats["unmatched"] += 1
        for payload in payloads:
            validation = payload.get("validation") or {}
            if payload.get("match_method") != "ordered_bijection" or validation.get(
                    "mode") != "record_row_projection":
                continue
            source_pk = str(payload.get("source_pk"))
            parent = parent_proofs.get(source_pk)
            valid = scope_error is None and bool(parent and parent.get("valid"))
            reason = scope_error or ((parent or {}).get("error") or "父实体 global_proof 无效")
            proof = {"proof_kind": "file_table_strict_order", "source_table": scope[0],
                     "file_id": scope[1], "source_order": "source_pk,coordinate_within_record",
                     "coordinate_order": "sheet_id,row_idx,col_idx,cell_id",
                     "sequence_count": len(payloads), "sequence_digest": digest,
                     "anchor_eligible": False, "requires_anchor_bounds": False,
                     "projection_parent": {"entity_id": validation.get("parent_entity_id"),
                                           "source_pk": source_pk,
                                           "sequence_digest": (parent or {}).get("sequence_digest")},
                     "previous_anchor": (parent or {}).get("previous_anchor"),
                     "next_anchor": (parent or {}).get("next_anchor"),
                     "anchor_bounds_verified": valid, "valid": valid,
                     "error": None if valid else reason}
            key = (source_pk, str(payload.get("source_field")))
            for record in field_records[key]:
                other = record["payload"]
                other["global_proof"] = proof
                if not valid:
                    other["match_method"] = None
                    other["unmatched_reason"] = f"global_proof 无效：{reason}"
                    stats["unmatched"] += 1
    return stats


def pest_sheet_bijection(
    source_rows: list[dict[str, Any]], cells: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, str | None]:
    fields = {"pest": "病虫名称", **{field: PEST_LABELS[field]
              for field in NUMERIC_FIELDS["fact_pest_weekly"]},
              "density_index": "密度指标", "main_region": "主要发生区域"}
    labels = {_label(label) for label in fields.values()}
    sheet_ids = sorted({item.get("sheet_id") for item in cells})
    valid: list[tuple[Any, dict[int, dict[str, Any]]]] = []
    for sheet_id in sheet_ids:
        sheet_cells = [item for item in cells if item.get("sheet_id") == sheet_id
                       and _label(item.get("col_label")) in labels]
        anchors = sorted({item["row_idx"] for item in sheet_cells
                          if _label(item.get("col_label")) == _label("病虫名称")})
        block_cells: list[dict[str, Any]] = []
        for index, start in enumerate(anchors):
            end = anchors[index + 1] if index + 1 < len(anchors) else None
            for item in sheet_cells:
                if item["row_idx"] >= start and (end is None or item["row_idx"] < end):
                    block_cells.append({**item, "row_idx": start})
        matches, _ = ordered_bijection(source_rows, block_cells, fields=fields,
                                       select_matching_duplicates=True)
        if matches:
            originals = {item["id"]: item for item in sheet_cells}
            for match in matches.values():
                match["cells"] = {field: originals[target["id"]]
                                  for field, target in match["cells"].items()}
            valid.append((sheet_id, matches))
    if not valid:
        return None, "整周 ordered_bijection 无完整满足的工作表"
    if len(valid) != 1:
        return None, f"整周 ordered_bijection 工作表不唯一（{len(valid)} 张）"
    sheet_id, matches = valid[0]
    proof_validation = {"mode": "pest_sheet_bijection", "fields": fields,
                        "selected_sheet_id": sheet_id, "candidate_sheet_ids": sheet_ids}
    for match in matches.values():
        match["validation"] = {**match["validation"], **proof_validation}
    return {"sheet_id": sheet_id, "matches": matches, "candidate_sheet_count": len(sheet_ids),
            "validation": proof_validation}, None


def subject_sheet_bijection(
    source_rows: list[dict[str, Any]], cells: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, str | None]:
    cycles: list[list[dict[str, Any]]] = []
    for row in source_rows:
        if _text(row.get("seq_no")) == "1" and cycles:
            cycles.append([])
        if not cycles:
            cycles.append([])
        cycles[-1].append(row)
    fields = {"item": ["监测内容", "单位"], "value": "数据", "indicator": "监测指标"}
    labels = {_label(label) for label in ("监测内容", "单位", "数据", "序号", "监测指标")}
    sheet_ids = sorted({item.get("sheet_id") for item in cells})
    cells_by_sheet = {
        sheet_id: [item for item in cells if item.get("sheet_id") == sheet_id
                   and (_label(item.get("col_label")) in labels
                        or _label(item.get("col_label")).startswith("监测内容（"))
                   and not ((_proof_label_equal(item.get("col_label"), "监测内容")
                             or _label(item.get("col_label")) == _label("单位"))
                            and _text(item.get("value_text")) in {"—", "-"})
                   and not (_label(item.get("col_label")) == _label("序号")
                            and _number_from_text(item.get("value_text")) is None)]
        for sheet_id in sheet_ids
    }
    combined: dict[int, dict[str, Any]] = {}
    selected_sheets: list[Any] = []
    used_cell_ids: set[int] = set()
    for cycle_number, cycle in enumerate(cycles, 1):
        prepared: list[dict[str, Any]] = []
        for row in cycle:
            items = _item_context(row.get("item"))
            value = row.get("value_text") if _text(row.get("value_text")) else row.get("value_num")
            prepared.append({"id": row["id"], "item": items[0] if items else None, "value": value,
                             "indicator": row.get("indicator")})
        valid: list[tuple[Any, dict[int, dict[str, Any]], dict[str, Any]]] = []
        for sheet_id, sheet_cells in cells_by_sheet.items():
            row_ids = sorted({item["row_idx"] for item in sheet_cells})
            if len(row_ids) < len(prepared):
                continue
            for start in range(len(row_ids) - len(prepared) + 1):
                window_rows = row_ids[start:start + len(prepared)]
                selected = set(window_rows)
                window = [item for item in sheet_cells if item["row_idx"] in selected]
                matches, _ = ordered_bijection(prepared, window, fields=fields,
                                               optional_fields={"indicator"})
                if matches:
                    valid.append((sheet_id, matches, {
                        "window_start_row": window_rows[0], "window_end_row": window_rows[-1],
                        "window_candidate_rows": len(row_ids),
                    }))
        if not valid:
            return None, f"主体 ordered_bijection 第 {cycle_number} 周期无完整窗口"
        if len(valid) != 1:
            return None, f"主体 ordered_bijection 第 {cycle_number} 周期窗口不唯一（{len(valid)} 个）"
        sheet_id, matches, window_info = valid[0]
        cycle_cell_ids = {target["id"] for match in matches.values() for target in match["cells"].values()}
        if used_cell_ids & cycle_cell_ids:
            return None, "主体 ordered_bijection 多周期复用了同一单元格，不是双射"
        used_cell_ids.update(cycle_cell_ids)
        selected_sheets.append(sheet_id)
        for match in matches.values():
            match["cycle"] = cycle_number
            match["validation"] = {**match["validation"], "mode": "subject_sheet_bijection",
                "fields": fields, "selected_sheet_id": sheet_id,
                "candidate_sheet_ids": sheet_ids, "cycle": cycle_number, **window_info}
        combined.update(matches)
    validation = {"mode": "subject_sheet_bijection", "fields": fields,
                  "candidate_sheet_ids": sheet_ids}
    return {"sheet_id": selected_sheets[0] if len(selected_sheets) == 1 else None,
            "sheet_ids": selected_sheets, "matches": combined, "cycles": len(cycles),
            "candidate_sheet_count": len(sheet_ids), "validation": validation}, None


def record_anchor_rule(source_table: str, row: dict[str, Any]) -> dict[str, Any] | None:
    """为空值记录选择同一源记录中真实、非空且可回查的锚点。"""
    if source_table == "fact_soil_moisture":
        if _text(row.get("status")):
            return {"source_field": "status", "source_value": row.get("status"),
                    "rule": {"col_label_suffix": f":{row.get('metric')}",
                             "context_values": [row.get("station_code")]}}
        if _text(row.get("trend")):
            return {"source_field": "trend", "source_value": row.get("trend"),
                    "rule": {"col_label": "变化情况",
                             "context_values": [row.get("station_code")]}}
    if source_table == "fact_subject_indicator":
        items = _item_context(row.get("item"))
        if items:
            rule = evidence_match(source_table, row, "value_text")
            rule["col_label"] = "监测内容"
            return {"source_field": "item", "source_value": items[0],
                    "transform": "item_prefix", "rule": rule}
        if _text(row.get("indicator")):
            rule = evidence_match(source_table, row, "value_text")
            rule.update({"col_label": "监测指标", "context_values": [row.get("indicator")]})
            return {"source_field": "indicator", "source_value": row.get("indicator"), "rule": rule}
        if _text(row.get("subject_name")):
            return {"source_field": "subject_name", "source_value": row.get("subject_name"),
                    "rule": {"col_label": "数据"}}
    if source_table in {"dim_household", "dim_subject"}:
        names = ("household_name", "credit_code", "legal_person", "phone", "county", "town",
                 "village") if source_table == "dim_household" else (
                     "subject_name", "credit_code", "legal_person", "phone", "county", "town",
                     "village")
        sequence = {"county": "1", "town": "2", "village": "3", names[0]: "4",
                    "credit_code": "5", "legal_person": "6", "phone": "7"}
        for field in names:
            if _text(row.get(field)):
                return {"source_field": field, "source_value": row.get(field),
                        "rule": {"row_label": sequence[field],
                                 "col_label": "具体信息" if source_table == "dim_household" else "数据"}}
        for field in NUMERIC_FIELDS.get(source_table, {}):
            if row.get(field) is not None:
                return {"source_field": field, "source_value": row.get(field),
                        "rule": evidence_match(source_table, row, field)}
    if row.get("file_id") is not None:
        return {"source_field": "file_id", "source_value": row.get("file_id"),
                "document": True, "rule": {}}
    return None


def record_anchor_candidates(source_table: str, row: dict[str, Any]) -> list[dict[str, Any]]:
    if source_table != "dim_subject":
        anchor = record_anchor_rule(source_table, row)
        return [anchor] if anchor else []
    candidates: list[dict[str, Any]] = []
    names = ("subject_name", "credit_code", "legal_person", "phone", "county", "town", "village")
    sequence = {"county": "1", "town": "2", "village": "3", "subject_name": "4",
                "credit_code": "5", "legal_person": "6", "phone": "7"}
    for field in names:
        if _text(row.get(field)):
            candidates.append({"source_field": field, "source_value": row.get(field),
                               "rule": {"row_label": sequence[field], "col_label": "数据"}})
    for field in NUMERIC_FIELDS["dim_subject"]:
        if row.get(field) is not None:
            candidates.append({"source_field": field, "source_value": row.get(field),
                               "rule": evidence_match(source_table, row, field)})
    if row.get("file_id") is not None:
        candidates.append({"source_field": "file_id", "source_value": row.get("file_id"),
                           "document": True, "rule": {}})
    return candidates


def geo_derivation(conn: sqlite3.Connection, row: dict[str, Any],
                   field: str | None) -> dict[str, Any]:
    """用贡献表主键和可执行查询证明地区实体或聚合计数。"""
    source_tables = {"household_cnt": ("dim_household",), "subject_cnt": ("dim_subject",)}.get(
        field, ("dim_household", "dim_subject"))
    path = [row.get("county"), row.get("town"), row.get("village")]
    contributions: list[dict[str, Any]] = []
    queries: list[dict[str, Any]] = []
    for source_table in source_tables:
        query = (f"SELECT id, file_id FROM {source_table} "
                 "WHERE county IS ? AND town IS ? AND village IS ? ORDER BY id")
        queries.append({"source_table": source_table, "query": query, "params": path})
        for item in conn.execute(query, path):
            source_pk = str(item["id"])
            contributions.append({"source_table": source_table, "source_pk": source_pk,
                                  "anchor": record_id(source_table, source_pk),
                                  "file_id": item["file_id"]})
    result = {"queries": queries, "contributions": contributions,
              "contributor_pks": [item["source_pk"] for item in contributions],
              "contribution_count": len(contributions), "region_path": path}
    if field in {"household_cnt", "subject_cnt"}:
        expected_count = int(row.get(field) or 0)
        result["expected_count"] = expected_count
        result["derivation_kind"] = ("zero_contributor_count"
                                     if not contributions and expected_count == 0
                                     else "contributor_count")
    else:
        result["derivation_kind"] = "region_membership"
    if len(queries) == 1:
        result.update({"query": queries[0]["query"], "params": path})
    return result


def household_derivation(conn: sqlite3.Connection, row: dict[str, Any],
                         field: str) -> dict[str, Any]:
    source_field = {"total_area": "area", "total_yield": "yield"}[field]
    query = (f'SELECT id,file_id,"{source_field}" AS value FROM fact_household_crop '
             f'WHERE household_id=? AND "{source_field}" IS NOT NULL ORDER BY id')
    params = [row["id"]]
    contributions: list[dict[str, Any]] = []
    total = Decimal(0)
    for item in conn.execute(query, params):
        source_pk = str(item["id"])
        value = Decimal(str(item["value"]))
        total += value
        contributions.append({"source_table": "fact_household_crop", "source_pk": source_pk,
                              "anchor": record_id("fact_household_crop", source_pk),
                              "file_id": item["file_id"], "source_field": source_field,
                              "source_value": item["value"]})
    rounded = total.quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    rounded_half_up = total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return {"query": query, "params": params,
            "queries": [{"source_table": "fact_household_crop", "query": query, "params": params}],
            "contributions": contributions, "contribution_count": len(contributions),
            "contributor_pks": [item["source_pk"] for item in contributions],
            "derivation_kind": "crop_component_sum",
            "value_sum": str(total), "rounded_sum_2dp": str(rounded),
            "rounded_sum_2dp_half_up": str(rounded_half_up),
            "rounding": "ROUND_DOWN:0.01", "rounding_half_up": "ROUND_HALF_UP:0.01",
            "source_field": source_field}


def document_metadata(row: dict[str, Any]) -> dict[str, Any]:
    md5 = row.get("md5") or ""
    return {
        "sha256": hashlib.sha256(f"{md5}\0{row['rel_path']}".encode("utf-8")).hexdigest(),
        "fingerprint_algorithm": "sha256(md5+NUL+rel_path)",
        "content_hash_algorithm": "md5", "source_md5": row.get("md5"),
    }


def build_observation(
    *, source_table: str, record_entity_id: str, field: str, value: Any,
    period: Any, metric: str, document_id: str | None, unit: str | None = None,
    region_id: str | None = None, commodity_id: str | None = None,
) -> dict[str, Any] | None:
    if value is None:
        return None
    metric_text = re.sub(r"\s+", "_", str(metric or field).strip())
    return {
        "id": observation_id(record_entity_id, field),
        "indicator_code": f"AGRI_{source_table}.{field}.{metric_text}",
        "region_id": region_id,
        "commodity_id": commodity_id,
        "period": _text(period) or "未提供",
        "value": Decimal(str(value)),
        "unit": unit,
        "caliber": f"粮油处13项数据/{source_table}/{field}",
        "source_document_id": document_id,
        "derived_from": record_entity_id,
    }


QUARANTINE_REVIEW_PREFIX = "lyg13-quarantine:"


def quarantine_review_id(target_kind: str, target_id: str) -> str:
    digest = hashlib.sha256(f"{target_kind}\0{target_id}".encode("utf-8")).hexdigest()[:32]
    return f"{QUARANTINE_REVIEW_PREFIX}{digest}"


def make_quarantine_entry(target_id: str, output_raw: dict[str, Any],
                          entity_type: str) -> dict[str, Any]:
    target_kind = output_raw.get("evidence_stage")
    if target_kind not in {"entity", "observation"}:
        raise ValueError(f"隔离证据阶段无效：{target_kind!r}")
    reason = output_raw.get("unmatched_reason")
    if not reason:
        raise ValueError("只有 unmatched provenance 可以进入隔离队列")
    candidate_ids = {output_raw["cell_id"]} if output_raw.get("cell_id") is not None else set()
    for match in re.finditer(r"候选[：:]\s*([\d,，\s]+)", str(reason)):
        candidate_ids.update(int(value) for value in re.split(r"[,，\s]+", match.group(1).strip()) if value)
    payload = {key: output_raw.get(key) for key in
               ("source_table", "source_pk", "source_field", "source_value", "unmatched_reason")}
    payload.update({"target_id": target_id, "target_kind": target_kind,
                    "candidate_cell_ids": sorted(candidate_ids), "output_raw": output_raw})
    return {"id": quarantine_review_id(target_kind, target_id), "entity_type": entity_type,
            "payload": json.dumps(payload, ensure_ascii=False, sort_keys=True),
            "reason": reason, "status": "pending"}


DEFAULT_BASELINE = DEFAULT_DB.parents[1] / "artifacts" / "agri-import-baseline.json"


def source_database_fingerprint(path: Path = DEFAULT_DB) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def expected_baseline_count_keys() -> set[str]:
    keys = {"documents", "entities", "relationships", "observations", "prov_records",
            "unmatched.total", "derived_zero", "evidence.direct_value",
            "evidence.ordered_bijection", "evidence.record_anchor", "evidence.derived",
            "quarantined_provenance", "quarantined_entities", "quarantined_observations",
            "unquarantined_unmatched", "accepted_entities", "accepted_observations",
            "accepted_relationships"}
    for table in TABLE_SPECS:
        keys.add(f"source.{table}")
        keys.add(f"unmatched.{table}.entity")
        keys.add(f"unmatched.{table}.observation")
        keys.add(f"quarantine.{table}.entity")
        keys.add(f"quarantine.{table}.observation")
        keys.add(f"accepted_entities.{table}")
        for field in NUMERIC_FIELDS.get(table, {}):
            keys.add(f"observations.{table}.{field}")
            keys.add(f"accepted_observations.{table}.{field}")
    return keys


def write_import_baseline(path: Path, db_path: Path, counts: dict[str, int]) -> None:
    expected_keys = expected_baseline_count_keys()
    if set(counts) != expected_keys:
        missing = sorted(expected_keys - set(counts))
        extra = sorted(set(counts) - expected_keys)
        raise ValueError(f"baseline 计数键不完整：missing={missing}, extra={extra}")
    fingerprint = source_database_fingerprint(db_path)
    previous = None
    differences: list[dict[str, Any]] = []
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(previous, dict):
            raise ValueError("previous baseline 不是 JSON object")
    except (OSError, ValueError) as exc:
        differences.append({"scope": "previous_baseline", "error": f"前次有效 baseline 不存在：{exc}"})
    previous_counts = previous.get("counts") if isinstance(previous, dict) else None
    previous_generated_at = previous.get("generated_at") if isinstance(previous, dict) else None
    if not isinstance(previous_counts, dict):
        if previous is not None:
            differences.append({"scope": "previous_baseline.counts", "error": "前次 counts 缺失或损坏"})
    else:
        for key in sorted(expected_keys | set(previous_counts)):
            if key not in previous_counts:
                differences.append({"scope": key, "previous": "missing", "current": counts.get(key)})
            elif key not in counts:
                differences.append({"scope": key, "previous": previous_counts[key], "current": "missing"})
            else:
                try:
                    previous_value = int(previous_counts[key])
                    current_value = int(counts[key])
                except (TypeError, ValueError):
                    differences.append({"scope": key, "error": "计数不是整数"})
                    continue
                if previous_value != current_value:
                    differences.append({"scope": key, "previous": previous_value, "current": current_value})
    if previous is not None:
        for key, expected in (("activity_id", ACTIVITY_ID), ("rule_version", RULE_VERSION),
                              ("source_fingerprint", fingerprint)):
            if previous.get(key) != expected:
                differences.append({"scope": f"previous_baseline.{key}",
                                    "previous": previous.get(key), "current": expected})
        if not previous_generated_at:
            differences.append({"scope": "previous_baseline.generated_at", "error": "前次 generated_at 缺失"})
    generated_at = datetime.now().astimezone().isoformat(timespec="microseconds")
    compared_keys = sorted(expected_keys | set(previous_counts or {})) if isinstance(previous_counts, dict) else []
    proof = {"previous_generated_at": previous_generated_at,
             "source_fingerprint": fingerprint,
             "previous_source_fingerprint": previous.get("source_fingerprint") if isinstance(previous, dict) else None,
             "compared_keys": compared_keys, "matched": not differences, "differences": differences}
    payload = {"source_database": db_path.name, "source_fingerprint": fingerprint,
               "activity_id": ACTIVITY_ID, "rule_version": RULE_VERSION,
               "generated_at": generated_at, "counts": dict(counts), "idempotency_proof": proof}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temporary, path)


def batch_rows(rows: Iterable[Any], size: int) -> Iterator[list[Any]]:
    if size < 1:
        raise ValueError("批大小必须大于 0")
    iterator = iter(rows)
    while batch := list(islice(iterator, size)):
        yield batch


PG_STALE_CLEANUP_SQL = [
    ("relationships", """
        DELETE FROM relationships r
        WHERE r.id LIKE 'lyg-data:agri/%' AND r.properties->>'agri_source'='lyg13'
          AND NOT EXISTS (SELECT 1 FROM lyg13_current_ids c
                          WHERE c.kind='relationship' AND c.id=r.id)
    """),
    ("observations", """
        DELETE FROM observations o
        WHERE o.id LIKE 'lyg-data:agri/%' AND o.caliber LIKE '粮油处13项数据/%'
          AND NOT EXISTS (SELECT 1 FROM lyg13_current_ids c
                          WHERE c.kind='observation' AND c.id=o.id)
    """),
    ("entities", """
        DELETE FROM entities e
        WHERE e.id LIKE 'lyg-data:agri/%' AND e.properties->>'agri_source'='lyg13'
          AND NOT EXISTS (SELECT 1 FROM lyg13_current_ids c
                          WHERE c.kind='entity' AND c.id=e.id)
          AND NOT EXISTS (SELECT 1 FROM relationships r
                          WHERE r.source_id=e.id OR r.target_id=e.id)
    """),
    ("documents", """
        DELETE FROM documents d
        WHERE d.id LIKE 'lyg-data:agri/document/%' AND d.category='agri'
          AND d.properties->>'agri_source'='lyg13'
          AND NOT EXISTS (SELECT 1 FROM lyg13_current_ids c
                          WHERE c.kind='document' AND c.id=d.id)
    """),
]


class PostgresWriter:
    def __init__(self, conn: Any) -> None:
        self.conn = conn
        with self.conn.cursor() as cur:
            cur.execute("""CREATE TEMP TABLE IF NOT EXISTS lyg13_current_ids (
                kind TEXT NOT NULL, id TEXT NOT NULL, PRIMARY KEY(kind,id)
            ) ON COMMIT PRESERVE ROWS""")

    def begin_run(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute("TRUNCATE lyg13_current_ids")
            cur.execute("DELETE FROM prov_records WHERE activity_id=%s", (ACTIVITY_ID,))

    def _register_current(self, kind: str, rows: list[dict[str, Any]]) -> None:
        self._many("""INSERT INTO lyg13_current_ids(kind,id) VALUES (%(kind)s,%(id)s)
                      ON CONFLICT(kind,id) DO NOTHING""",
                   [{"kind": kind, "id": row["id"]} for row in rows])

    def cleanup_stale(self) -> dict[str, int]:
        deleted: dict[str, int] = {}
        with self.conn.cursor() as cur:
            for kind, query in PG_STALE_CLEANUP_SQL:
                cur.execute(query)
                deleted[kind] = cur.rowcount
            cur.execute("""
                UPDATE entities e SET status='deprecated'
                WHERE e.id LIKE 'lyg-data:agri/%' AND e.properties->>'agri_source'='lyg13'
                  AND NOT EXISTS (SELECT 1 FROM lyg13_current_ids c
                                  WHERE c.kind='entity' AND c.id=e.id)
            """)
        return deleted

    def sync_quarantine(self) -> dict[str, int]:
        with self.conn.cursor() as cur:
            rows = cur.execute("""
                SELECT p.entity_id,p.output_raw,
                       CASE WHEN p.output_raw::jsonb->>'evidence_stage'='entity'
                            THEN e.entity_type ELSE 'observation' END AS entity_type
                FROM prov_records p
                LEFT JOIN entities e ON e.id=p.entity_id
                  AND p.output_raw::jsonb->>'evidence_stage'='entity'
                WHERE p.activity_id=%s
                  AND coalesce(p.output_raw::jsonb->>'unmatched_reason','')<>''
                ORDER BY p.entity_id
            """, (ACTIVITY_ID,)).fetchall()
        entries = [make_quarantine_entry(row[0], json.loads(row[1]), row[2] or "observation")
                   for row in rows]
        self._many("""
            INSERT INTO review_queue(id,entity_type,payload,reason,status)
            VALUES (%(id)s,%(entity_type)s,%(payload)s::jsonb,%(reason)s,'pending')
            ON CONFLICT(id) DO UPDATE SET entity_type=EXCLUDED.entity_type,
                payload=EXCLUDED.payload,reason=EXCLUDED.reason,status='pending',
                reviewer=NULL,reviewed_at=NULL
        """, entries)
        review_ids = [entry["id"] for entry in entries]
        entity_ids = sorted({entry_payload["target_id"] for entry in entries
                             for entry_payload in [json.loads(entry["payload"])]
                             if entry_payload["target_kind"] == "entity"})
        observation_ids = sorted({entry_payload["target_id"] for entry in entries
                                  for entry_payload in [json.loads(entry["payload"])]
                                  if entry_payload["target_kind"] == "observation"})
        with self.conn.cursor() as cur:
            cur.execute("""DELETE FROM review_queue
                           WHERE id LIKE 'lyg13-quarantine:%%' AND NOT(id=ANY(%s::text[]))""",
                        (review_ids,))
            cur.execute("""UPDATE entities SET trust_tier='bronze'
                           WHERE id LIKE 'lyg-data:agri/%%' AND properties->>'agri_source'='lyg13'
                             AND trust_tier='quarantine' AND NOT(id=ANY(%s::text[]))""",
                        (entity_ids,))
            cur.execute("""UPDATE entities SET trust_tier='quarantine'
                           WHERE id=ANY(%s::text[]) AND properties->>'agri_source'='lyg13'""",
                        (entity_ids,))
        return {"quarantined_provenance": len(entries), "quarantined_entities": len(entity_ids),
                "quarantined_observations": len(observation_ids)}

    def _many(self, sql: str, rows: list[dict[str, Any]]) -> None:
        if rows:
            with self.conn.pipeline():
                with self.conn.cursor() as cur:
                    cur.executemany(sql, rows)

    def documents(self, rows: list[dict[str, Any]]) -> None:
        self._register_current("document", rows)
        self._many("""
            INSERT INTO documents (id, sha256, file_name, mime, category, title, status,
                                   raw_path, properties)
            VALUES (%(id)s, %(sha256)s, %(file_name)s, %(mime)s, 'agri', %(title)s,
                    %(status)s, %(raw_path)s, %(properties)s::jsonb)
            ON CONFLICT (id) DO UPDATE SET sha256=EXCLUDED.sha256,
                file_name=EXCLUDED.file_name, mime=EXCLUDED.mime, title=EXCLUDED.title,
                status=EXCLUDED.status, raw_path=EXCLUDED.raw_path,
                properties=EXCLUDED.properties, recorded_at=now()
        """, rows)

    def entities(self, rows: list[dict[str, Any]]) -> None:
        unique = list({row["id"]: row for row in rows}.values())
        self._register_current("entity", unique)
        self._many("""
            INSERT INTO entities (id, entity_type, pref_label, properties, trust_tier)
            VALUES (%(id)s, %(entity_type)s, %(pref_label)s, %(properties)s::jsonb, 'bronze')
            ON CONFLICT (id) DO UPDATE SET entity_type=EXCLUDED.entity_type,
                pref_label=EXCLUDED.pref_label, properties=EXCLUDED.properties,
                recorded_at=now(), status='active', trust_tier='bronze'
        """, unique)

    def relationships(self, rows: list[dict[str, Any]]) -> None:
        unique = list({row["id"]: row for row in rows}.values())
        self._register_current("relationship", unique)
        self._many("""
            INSERT INTO relationships (id, source_id, target_id, rel_type, properties)
            VALUES (%(id)s, %(source_id)s, %(target_id)s, %(rel_type)s, %(properties)s::jsonb)
            ON CONFLICT (id) DO UPDATE SET source_id=EXCLUDED.source_id,
                target_id=EXCLUDED.target_id, rel_type=EXCLUDED.rel_type,
                properties=EXCLUDED.properties, recorded_at=now()
        """, unique)

    def observations(self, rows: list[dict[str, Any]]) -> None:
        self._register_current("observation", rows)
        self._many("""
            INSERT INTO observations (id, indicator_code, region_id, commodity_id, period,
                                      value, unit, caliber, source_document_id, derived_from)
            VALUES (%(id)s, %(indicator_code)s, %(region_id)s, %(commodity_id)s, %(period)s,
                    %(value)s, %(unit)s, %(caliber)s, %(source_document_id)s, %(derived_from)s)
            ON CONFLICT (id) DO UPDATE SET indicator_code=EXCLUDED.indicator_code,
                region_id=EXCLUDED.region_id, commodity_id=EXCLUDED.commodity_id,
                period=EXCLUDED.period, value=EXCLUDED.value, unit=EXCLUDED.unit,
                caliber=EXCLUDED.caliber, source_document_id=EXCLUDED.source_document_id,
                derived_from=EXCLUDED.derived_from, recorded_at=now(),
                superseded_at=NULL
        """, rows)

    def provenance(self, rows: list[dict[str, Any]]) -> None:
        self._many("""
            INSERT INTO prov_records (entity_id, activity_id, agent_id, source_doc_id,
                                      rule_version, output_raw, confidence)
            VALUES (%(entity_id)s, %(activity_id)s, %(agent_id)s, %(source_doc_id)s,
                    %(rule_version)s, %(output_raw)s, %(confidence)s)
        """, rows)
    def update_provenance_payloads(self, rows: list[dict[str, Any]]) -> None:
        self._many("""
            UPDATE prov_records SET output_raw=%(output_raw)s, confidence=%(confidence)s
            WHERE id=%(id)s AND activity_id=%(activity_id)s AND rule_version=%(rule_version)s
        """, rows)


class EvidenceResolver:
    def __init__(self, db_path: Path, files: dict[int, dict[str, Any]]) -> None:
        self.conn = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
        self.conn.row_factory = sqlite3.Row
        self.files = files
        self.file_id: int | None = None
        self.cells: list[dict[str, Any]] = []
        self.index = CellIndex([])
        self.ordered_cache: dict[tuple[str, str, str], dict[int, dict[str, Any]]] = {}
        self.record_rows: dict[tuple[str, str], dict[str, Any]] = {}

    def close(self) -> None:
        self.conn.close()

    def _load(self, file_id: int) -> None:
        if self.file_id == file_id:
            return
        self.file_id = file_id
        rows = self.conn.execute("""
            SELECT c.id, c.sheet_id, c.file_id, c.row_idx, c.col_idx, c.row_label,
                   c.col_label, c.value_text, c.value_num, s.sheet_name
            FROM fact_cell c JOIN dim_sheet s ON s.id=c.sheet_id
            WHERE c.file_id=? ORDER BY s.id, c.row_idx, c.col_idx, c.id
        """, (file_id,)).fetchall()
        self.cells = [dict(row) for row in rows]
        self.index = CellIndex(self.cells)

    def _dynamic_rule(self, source_table: str, row: dict[str, Any], field: str | None,
                      rule: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
        if source_table != "dim_subject" or field not in SUBJECT_INDICATORS:
            return rule, None
        indicator, item = SUBJECT_INDICATORS[field]
        rows = self.conn.execute("""
            SELECT * FROM fact_subject_indicator
            WHERE file_id=? AND subject_id=? AND indicator=? AND (item=? OR item LIKE ?)
            ORDER BY id
        """, (row.get("_normalized_file_id"), row["id"], indicator, item, item + "/%")).fetchall()
        if len(rows) > 1:
            expected = row.get(field)
            if isinstance(expected, (int, float, Decimal)) and not isinstance(expected, bool):
                matching = [item for item in rows if _cell_number_equal(expected, item)]
            else:
                matching = [item for item in rows if _text(expected) == _text(item["value_text"])]
            if len(matching) == 1:
                rows = matching
        if len(rows) != 1:
            return rule, None
        source_row = dict(rows[0])
        linked_rule = evidence_match("fact_subject_indicator", source_row, "value_num")
        return linked_rule, {"source_table": "fact_subject_indicator",
                             "source_pk": str(source_row["id"])}

    def _subject_ordered_match(self, row: dict[str, Any], field: str,
                               file_id: int) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
        identity = {
            "county": ("区县", None), "town": ("乡镇（街道）", None), "village": ("村（社区）", None),
            "subject_name": ("主体名称", None), "credit_code": ("统一信用代码", None),
            "legal_person": ("法定代表人（负责人）", None), "phone": ("联系电话", None),
        }
        if field in SUBJECT_INDICATORS:
            indicator, item = SUBJECT_INDICATORS[field]
            source_rows = self.conn.execute("""SELECT * FROM fact_subject_indicator
                WHERE file_id=? AND subject_id=? AND indicator=? AND (item=? OR item LIKE ?)
                ORDER BY id""", (file_id, row["id"], indicator, item, item + "/%")).fetchall()
        elif field in identity:
            source_rows = self.conn.execute("""SELECT * FROM fact_subject_indicator
                WHERE file_id=? AND subject_id=? AND indicator=? ORDER BY id""",
                (file_id, row["id"], identity[field][0])).fetchall()
        else:
            return None, None, None
        if len(source_rows) > 1:
            expected = row.get(field)
            if isinstance(expected, (int, float, Decimal)) and not isinstance(expected, bool):
                matching = [item for item in source_rows if _cell_number_equal(expected, item)]
            else:
                matching = [item for item in source_rows if _text(expected) == _text(item["value_text"])]
            if len(matching) == 1:
                source_rows = matching
        if len(source_rows) != 1:
            return None, None, f"主体桥接指标不唯一：{field}"
        fact_row = dict(source_rows[0])
        group_key = {"file_id": file_id, "subject_id": row["id"]}
        source_query = "SELECT * FROM fact_subject_indicator WHERE file_id=? AND subject_id=? ORDER BY id"
        source_params = [file_id, row["id"]]
        cell_query = """SELECT c.id,c.sheet_id,c.file_id,c.row_idx,c.col_idx,c.row_label,
                               c.col_label,c.value_text,c.value_num,s.sheet_name
            FROM fact_cell c JOIN dim_sheet s ON s.id=c.sheet_id WHERE c.file_id=?
            ORDER BY c.sheet_id,c.row_idx,c.col_idx,c.id"""
        cache_key = ("dim_subject", "__sheet__", json.dumps(group_key, sort_keys=True))
        if cache_key not in self.ordered_cache:
            all_sources = [dict(item) for item in self.conn.execute(source_query, source_params)]
            cells = [dict(item) for item in self.conn.execute(cell_query, (file_id,))]
            proof, _ = subject_sheet_bijection(all_sources, cells)
            matches = proof["matches"] if proof else {}
            for match in matches.values():
                match["group_key"] = {**group_key, "cycle": match.get("cycle", 1)}
                match["validation"] = {**match["validation"],
                    "source_query": source_query, "source_params": source_params,
                    "cell_query": cell_query, "cell_params": [file_id]}
            self.ordered_cache[cache_key] = matches
        match = self.ordered_cache[cache_key].get(int(fact_row["id"]))
        if not match:
            return None, None, f"主体 ordered_bijection 未通过整表证明：{group_key}"
        target = match["cells"].get("value")
        if target is None:
            return None, None, f"主体 ordered_bijection 目标字段为空：{field}"
        expected = row.get(field)
        equal = (_cell_number_equal(expected, target)
                 if isinstance(expected, (int, float, Decimal)) and not isinstance(expected, bool)
                 else _text(expected) == _text(target.get("value_text")))
        if not equal:
            return None, None, f"主体 ordered_bijection 已定位，但 dim_subject.{field} 与单元格值不一致"
        proof = {**match, "validation": {**match["validation"], "target_field": "value",
            "target_source_pk": str(fact_row["id"]), "value_source": "payload"}}
        return target, proof, None

    def _subject_indicator_ordered_match(
            self, row: dict[str, Any], field: str | None, file_id: int,
            anchor: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
        subject_id = row["subject_id"]
        group_key = {"file_id": file_id, "subject_id": subject_id}
        source_query = "SELECT * FROM fact_subject_indicator WHERE file_id=? AND subject_id=? ORDER BY id"
        source_params = [file_id, subject_id]
        cell_query = """SELECT c.id,c.sheet_id,c.file_id,c.row_idx,c.col_idx,c.row_label,
                               c.col_label,c.value_text,c.value_num,s.sheet_name
            FROM fact_cell c JOIN dim_sheet s ON s.id=c.sheet_id WHERE c.file_id=?
            ORDER BY c.sheet_id,c.row_idx,c.col_idx,c.id"""
        cache_key = ("dim_subject", "__sheet__", json.dumps(group_key, sort_keys=True))
        if cache_key not in self.ordered_cache:
            all_sources = [dict(item) for item in self.conn.execute(source_query, source_params)]
            cells = [dict(item) for item in self.conn.execute(cell_query, (file_id,))]
            proof, _ = subject_sheet_bijection(all_sources, cells)
            matches = proof["matches"] if proof else {}
            for match in matches.values():
                match["group_key"] = {**group_key, "cycle": match.get("cycle", 1)}
                match["validation"] = {**match["validation"],
                    "source_query": source_query, "source_params": source_params,
                    "cell_query": cell_query, "cell_params": [file_id]}
            self.ordered_cache[cache_key] = matches
        match = self.ordered_cache[cache_key].get(int(row["id"]))
        if not match:
            return None, None, f"主体指标 ordered_bijection 未通过整表证明：{group_key}"
        target_field = ("indicator" if anchor and anchor.get("source_field") == "indicator"
                        else "item") if field is None else "value"
        target = match["cells"].get(target_field)
        if target is None:
            return None, None, f"主体指标 ordered_bijection 目标单元格为空：{target_field}"
        if field is None:
            items = _item_context(row.get("item"))
            expected: Any = anchor.get("source_value") if anchor else (items[0] if items else None)
        else:
            expected = row.get(field)
        equal = (_cell_number_equal(expected, target)
                 if isinstance(expected, (int, float, Decimal)) and not isinstance(expected, bool)
                 else _text(expected) == _text(target.get("value_text")))
        if not equal:
            return None, None, "主体指标 ordered_bijection 目标值不一致"
        proof = {**match, "validation": {**match["validation"], "target_field": target_field,
            "target_source_pk": str(row["id"]),
            "value_source": "anchor" if field is None else "payload"}}
        return target, proof, None

    def _subject_anchor_match(
            self, row: dict[str, Any], file_id: int, skip_field: str | None
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None,
               str | None, dict[str, Any] | None]:
        last_reason = None
        for candidate in record_anchor_candidates("dim_subject", row):
            field = candidate["source_field"]
            if candidate.get("document") or field == skip_field:
                continue
            rule, link = self._dynamic_rule("dim_subject", row, field, candidate["rule"])
            candidate["rule"] = rule
            pool = self.index.pool(candidate["source_value"], rule)
            matched, reason = resolve_cell(self.cells, candidate["source_value"], candidate_pool=pool,
                                           row_contexts=self.index.contexts, **rule)
            if matched:
                return matched, candidate, None, None, link
            matched, proof, reason = self._subject_ordered_match(row, field, file_id)
            if matched:
                proof["validation"]["value_source"] = "anchor"
                return matched, candidate, proof, None, link
            last_reason = reason
        return None, None, None, last_reason, None

    def _pest_ordered_match(self, row: dict[str, Any], field: str,
                            file_id: int) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
        group_key = {"file_id": file_id, "crop": row.get("crop"),
                     "period_start": row.get("period_start"), "period_end": row.get("period_end")}
        source_query = """SELECT * FROM fact_pest_weekly
            WHERE file_id=? AND crop IS ? AND period_start IS ? AND period_end IS ? ORDER BY id"""
        source_params = [file_id, row.get("crop"), row.get("period_start"), row.get("period_end")]
        cell_query = """SELECT c.id,c.sheet_id,c.file_id,c.row_idx,c.col_idx,c.row_label,
                               c.col_label,c.value_text,c.value_num,s.sheet_name
            FROM fact_cell c JOIN dim_sheet s ON s.id=c.sheet_id WHERE c.file_id=?
            ORDER BY c.sheet_id,c.row_idx,c.col_idx,c.id"""
        cache_key = ("fact_pest_weekly", "__sheet__",
                     json.dumps(group_key, ensure_ascii=False, sort_keys=True))
        if cache_key not in self.ordered_cache:
            source_rows = [dict(item) for item in self.conn.execute(source_query, source_params)]
            cells = [dict(item) for item in self.conn.execute(cell_query, (file_id,))]
            proof, _ = pest_sheet_bijection(source_rows, cells)
            matches = proof["matches"] if proof else {}
            for match in matches.values():
                match["group_key"] = group_key
                match["validation"] = {**match["validation"],
                    "source_query": source_query, "source_params": source_params,
                    "cell_query": cell_query, "cell_params": [file_id]}
            self.ordered_cache[cache_key] = matches
        match = self.ordered_cache[cache_key].get(int(row["id"]))
        if not match:
            return None, None, f"整周 ordered_bijection 未通过：{group_key}"
        target = match["cells"].get(field)
        if target is None:
            return None, None, f"整周 ordered_bijection 目标字段缺少单元格：{field}"
        proof = {**match, "validation": {**match["validation"], "target_field": field}}
        return target, proof, None

    def _ordered_match(self, source_table: str, row: dict[str, Any], field: str,
                       file_id: int) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
        group_key: dict[str, Any]
        target_field = field
        if source_table == "fact_pest_weekly" and (
                field == "pest" or field in NUMERIC_FIELDS["fact_pest_weekly"]):
            return self._pest_ordered_match(row, field, file_id)
        if source_table == "fact_fertilizer_use":
            group_key = {key: row.get(key) for key in
                         ("year", "region", "period", "nutrient", "crop")}
            group_key["file_id"] = file_id
            source_query = """SELECT * FROM fact_fertilizer_use
                WHERE file_id=? AND year IS ? AND region IS ? AND period IS ? AND nutrient IS ?
                  AND crop IS ? ORDER BY id"""
            source_params = [row.get("file_id"), row.get("year"), row.get("region"),
                             row.get("period"), row.get("nutrient"), row.get("crop")]
            cell_query = """SELECT c.id,c.sheet_id,c.file_id,c.row_idx,c.col_idx,c.row_label,
                                   c.col_label,c.value_text,c.value_num,s.sheet_name
                FROM fact_cell c JOIN dim_sheet s ON s.id=c.sheet_id
                WHERE c.file_id=? AND c.row_label IS ? AND c.col_label LIKE ? AND c.col_label LIKE ?
                ORDER BY c.sheet_id,c.row_idx,c.col_idx,c.id"""
            cell_params = [file_id, row.get("region"), f"{row.get('nutrient')}/%",
                           f"%/{row.get('crop')}"]
            fields = {"value": None}
        elif source_table == "fact_report_value" and field in {"actual", "last_year", "diff"}:
            group_key = {"file_id": file_id, "report_name": row.get("report_name"),
                         "indicator": row.get("indicator")}
            source_query = """SELECT * FROM fact_report_value
                WHERE file_id=? AND report_name IS ? AND indicator IS ?
                  AND (coalesce(actual_text,'')<>'' OR coalesce(last_year_text,'')<>''
                       OR coalesce(diff_text,'')<>'') ORDER BY id"""
            source_params = [file_id, row.get("report_name"), row.get("indicator")]
            cell_query = """SELECT c.id,c.sheet_id,c.file_id,c.row_idx,c.col_idx,c.row_label,
                                   c.col_label,c.value_text,c.value_num,s.sheet_name
                FROM fact_cell c JOIN dim_sheet s ON s.id=c.sheet_id
                WHERE c.file_id=? AND c.row_label IS ?
                  AND c.col_label IN ('当年实际','上年同期','上年实际','增减数')
                ORDER BY c.sheet_id,c.row_idx,c.col_idx,c.id"""
            cell_params = [file_id, row.get("indicator")]
            fields = {"actual_text": "当年实际", "last_year_text": ["上年同期", "上年实际"],
                      "diff_text": "增减数"}
            target_field = {"actual": "actual_text", "last_year": "last_year_text",
                            "diff": "diff_text"}[field]
        elif source_table == "fact_disaster_summary" and field == "value":
            group_key = {key: row.get(key) for key in
                         ("sheet_name", "region", "crop", "disaster", "metric")}
            group_key["file_id"] = file_id
            source_query = """SELECT * FROM fact_disaster_summary
                WHERE file_id=? AND sheet_name IS ? AND region IS ? AND crop IS ?
                  AND disaster IS ? AND metric IS ? ORDER BY id"""
            source_params = [file_id, row.get("sheet_name"), row.get("region"), row.get("crop"),
                             row.get("disaster"), row.get("metric")]
            region, crop = _text(row.get("region")), _text(row.get("crop"))
            row_label = region if region and crop else crop or region
            col_label = "/".join(part for part in (
                crop if region and crop else None, row.get("disaster"), row.get("metric"))
                if _text(part))
            cell_query = """SELECT c.id,c.sheet_id,c.file_id,c.row_idx,c.col_idx,c.row_label,
                                   c.col_label,c.value_text,c.value_num,s.sheet_name
                FROM fact_cell c JOIN dim_sheet s ON s.id=c.sheet_id
                WHERE c.file_id=? AND s.sheet_name IS ? AND c.row_label IS ? AND c.col_label IS ?
                ORDER BY c.sheet_id,c.row_idx,c.col_idx,c.id"""
            cell_params = [file_id, row.get("sheet_name"), row_label, col_label]
            fields = {"value": col_label}
        elif source_table == "fact_pest_weekly" and (
                field == "pest" or field in NUMERIC_FIELDS["fact_pest_weekly"]):
            group_key = {"file_id": file_id, "crop": row.get("crop"), "pest": row.get("pest"),
                         "field": field}
            source_query = f"""SELECT * FROM fact_pest_weekly
                WHERE file_id=? AND crop IS ? AND pest IS ? AND \"{field}\" IS NOT NULL
                ORDER BY id"""
            source_params = [file_id, row.get("crop"), row.get("pest")]
            label = "病虫名称" if field == "pest" else PEST_LABELS[field]
            cell_query = """SELECT c.id,c.sheet_id,c.file_id,c.row_idx,c.col_idx,c.row_label,
                                   c.col_label,c.value_text,c.value_num,s.sheet_name
                FROM fact_cell c JOIN dim_sheet s ON s.id=c.sheet_id
                WHERE c.file_id=? AND c.row_label IS ? AND c.col_label IS ?
                ORDER BY c.sheet_id,c.row_idx,c.col_idx,c.id"""
            cell_params = [file_id, row.get("pest"), label]
            fields = {field: label}
        elif source_table == "fact_pesticide_monthly" and field == "enterprise":
            group_key = {"file_id": file_id, "enterprise": row.get("enterprise")}
            source_query = "SELECT * FROM fact_pesticide_monthly WHERE file_id=? AND enterprise IS ? ORDER BY id"
            source_params = [file_id, row.get("enterprise")]
            cell_query = """SELECT c.id,c.sheet_id,c.file_id,c.row_idx,c.col_idx,c.row_label,
                                   c.col_label,c.value_text,c.value_num,s.sheet_name
                FROM fact_cell c JOIN dim_sheet s ON s.id=c.sheet_id
                WHERE c.file_id=? AND c.row_label IS ? AND c.col_label='企业名称'
                ORDER BY c.sheet_id,c.row_idx,c.col_idx,c.id"""
            cell_params = [file_id, row.get("enterprise")]
            fields = {"enterprise": "企业名称"}
        else:
            return None, None, None
        cache_key = (source_table, field, json.dumps(group_key, ensure_ascii=False, sort_keys=True))
        if cache_key not in self.ordered_cache:
            source_rows = [dict(item) for item in self.conn.execute(source_query, source_params)]
            cells = [dict(item) for item in self.conn.execute(cell_query, cell_params)]
            if source_table == "fact_report_value":
                fields = {field: label for field, label in fields.items()
                          if any(_text(item.get(field)) for item in source_rows)}
            matches, reason = ordered_bijection(source_rows, cells, fields=fields)
            if reason:
                self.ordered_cache[cache_key] = {}
            else:
                for match in matches.values():
                    match["group_key"] = group_key
                    match["validation"] = {**match["validation"],
                        "source_query": source_query, "source_params": source_params,
                        "cell_query": cell_query, "cell_params": cell_params,
                        "target_field": target_field}
                self.ordered_cache[cache_key] = matches
        match = self.ordered_cache[cache_key].get(int(row["id"]))
        if not match:
            return None, None, f"ordered_bijection 未通过整组证明：{group_key}"
        target = match["cells"].get(target_field)
        if target is None:
            return None, None, f"ordered_bijection 目标字段缺少单元格：{target_field}"
        return target, match, None

    def provenance(self, entity_id: str, source_table: str, row: dict[str, Any],
                   field: str | None, rule: dict[str, Any], stage: str) -> dict[str, Any]:
        file_id = row.get("_normalized_file_id")
        source = self.files.get(file_id, {}) if file_id is not None else {}
        value = row.get(field) if field else None
        matched = None
        reason = None
        match_method = None
        anchor = None
        ordered_proof = None
        derivation = None
        source_link = None
        if source_table == "dim_geo":
            candidate_derivation = geo_derivation(self.conn, row, field)
            contribution_count = candidate_derivation["contribution_count"]
            if contribution_count == 0 and field in {"household_cnt", "subject_cnt"}:
                try:
                    zero_observation = value is not None and Decimal(str(value)) == 0
                except Exception:
                    zero_observation = False
                if zero_observation:
                    match_method = "derived"
                    derivation = candidate_derivation
                else:
                    reason = f"dim_geo {field} 贡献数=0 但观测值={value}，不能标记 derived_zero"
            elif contribution_count == 0:
                reason = f"dim_geo {field or 'entity'} 无贡献记录，保持 unmatched"
            else:
                match_method = "derived"
                derivation = candidate_derivation
            if field is None:
                value = "/".join(_text(part) for part in candidate_derivation["region_path"] if _text(part))
        elif file_id is None:
            reason = "源表无 file_id，无法建立文件与单元格直接关联"
        else:
            self._load(file_id)
            rule, source_link = self._dynamic_rule(source_table, row, field, rule)
            inherited_ordered = False
            if stage == "observation" and source_table in {
                "dim_big_grower", "fact_big_grower_crop", "fact_density", "fact_disaster_summary",
                "fact_fertilizer_use", "fact_pest_weekly", "fact_pesticide_monthly",
                "fact_report_value", "fact_soil_moisture", "fact_subject_indicator",
                "fact_yield_project",
            }:
                record_row = self.record_rows.get((source_table, str(row["id"])))
                if record_row:
                    inherited_ordered = record_row.get("match_method") == "ordered_bijection"
                    rule = {**rule, "sheet_id": record_row["sheet_id"], "row_idx": record_row["row_idx"]}
            if field is None or value is None or not _text(value):
                anchor = record_anchor_rule(source_table, row)
                if anchor:
                    if anchor.get("document"):
                        match_method = "record_anchor"
                        reason = None
                        anchor_rule = anchor["rule"]
                        matched = None
                    else:
                        anchor_rule, anchor_link = self._dynamic_rule(
                            source_table, row, anchor["source_field"], anchor["rule"])
                        anchor["rule"] = anchor_rule
                        source_link = anchor_link or source_link
                        pool = self.index.pool(anchor["source_value"], anchor_rule)
                        matched, reason = resolve_cell(
                            self.cells, anchor["source_value"], candidate_pool=pool,
                            row_contexts=self.index.contexts, **anchor_rule)
                    if matched:
                        match_method = "record_anchor"
                        reason = None
                    elif anchor.get("document"):
                        pass
                    elif source_table == "dim_subject":
                        matched, anchor, ordered_proof, ordered_reason, source_link = self._subject_anchor_match(
                            row, file_id, None)
                        if matched:
                            match_method = "record_anchor"
                            reason = None
                        elif ordered_reason:
                            reason = f"{reason}；{ordered_reason}"
                    elif source_table == "fact_subject_indicator":
                        matched, ordered_proof, ordered_reason = self._subject_indicator_ordered_match(
                            row, None, file_id, anchor)
                        if matched:
                            match_method = "record_anchor"
                            reason = None
                        elif ordered_reason:
                            reason = f"{reason}；{ordered_reason}"
                else:
                    reason = "源记录没有可用于 record_anchor 的真实非空字段"
            else:
                pool = self.index.pool(value, rule)
                matched, reason = resolve_cell(self.cells, value, candidate_pool=pool,
                                               row_contexts=self.index.contexts, **rule)
                if matched:
                    match_method = "direct_value"
                    reason = None
                    if inherited_ordered:
                        if source_table == "fact_pest_weekly":
                            inherited_match, inherited_proof, inherited_reason = self._pest_ordered_match(
                                row, field, file_id)
                        elif source_table == "fact_subject_indicator":
                            inherited_match, inherited_proof, inherited_reason = self._subject_indicator_ordered_match(
                                row, field, file_id)
                        else:
                            inherited_match, inherited_proof, inherited_reason = self._ordered_match(
                                source_table, row, field, file_id)
                        if inherited_match:
                            matched, ordered_proof = inherited_match, inherited_proof
                            match_method = "ordered_bijection"
                        elif inherited_reason is None and source_table == "fact_pesticide_monthly":
                            parent_proof = record_row["ordered_proof"]
                            match_method = "ordered_bijection"
                            reason = None
                            ordered_proof = {
                                "group_key": {"file_id": file_id, "source_pk": str(row["id"]),
                                              "projection": field},
                                "ordinal": parent_proof["ordinal"],
                                "candidate_count": parent_proof["candidate_count"],
                                "validation": {"mode": "record_row_projection",
                                    "parent_entity_id": record_id(source_table, row["id"]),
                                    "parent_source_field": record_row["source_field"],
                                    "parent_cell_id": record_row["cell_id"],
                                    "parent_sheet_id": record_row["sheet_id"],
                                    "parent_row_idx": record_row["row_idx"],
                                    "source_field": field, "expected_col_label": rule.get("col_label"),
                                    "anchor_eligible": False, "local_solution_count": None}}
                        else:
                            matched = None
                            match_method = None
                            reason = f"继承实体行失败：{inherited_reason}"
                elif field:
                    matched, ordered_proof, ordered_reason = self._ordered_match(
                        source_table, row, field, file_id)
                    if matched:
                        match_method = "ordered_bijection"
                        reason = None
                    elif ordered_reason:
                        reason = f"{reason}；{ordered_reason}"
                    if not matched and source_table == "dim_subject":
                        matched, ordered_proof, subject_reason = self._subject_ordered_match(
                            row, field, file_id)
                        if not matched and stage == "entity":
                            matched, anchor, ordered_proof, subject_reason, anchor_link = self._subject_anchor_match(
                                row, file_id, field)
                            if matched:
                                anchor["value_relation"] = "alternate_field"
                                match_method = "record_anchor"
                                source_link = anchor_link or source_link
                                reason = None
                        if matched:
                            if match_method is None:
                                match_method = "ordered_bijection"
                            reason = None
                        elif subject_reason:
                            reason = f"{reason}；{subject_reason}"
                    if not matched and source_table == "fact_subject_indicator":
                        matched, ordered_proof, subject_reason = self._subject_indicator_ordered_match(
                            row, field, file_id)
                        if matched:
                            match_method = "ordered_bijection"
                            reason = None
                        elif subject_reason:
                            reason = f"{reason}；{subject_reason}"
                    if not matched and source_table == "dim_household" and field in {
                            "total_area", "total_yield"}:
                        candidate_derivation = household_derivation(self.conn, row, field)
                        exact = Decimal(str(value)) == Decimal(candidate_derivation["value_sum"])
                        rounded = Decimal(str(value)) == Decimal(candidate_derivation["rounded_sum_2dp"])
                        rounded_half_up = Decimal(str(value)) == Decimal(
                            candidate_derivation["rounded_sum_2dp_half_up"])
                        if candidate_derivation["contribution_count"] > 0 and (exact or rounded or rounded_half_up):
                            if not exact:
                                candidate_derivation["applied_rounding"] = (
                                    candidate_derivation["rounding"] if rounded
                                    else candidate_derivation["rounding_half_up"])
                            match_method = "derived"
                            derivation = candidate_derivation
                            reason = None
        if stage == "entity" and matched:
            self.record_rows[(source_table, str(row["id"]))] = {
                "sheet_id": matched["sheet_id"], "row_idx": matched["row_idx"],
                "match_method": match_method, "source_field": field, "cell_id": matched["id"],
                "ordered_proof": ordered_proof}
        payload = {
            "source_table": source_table,
            "source_pk": str(row["id"]),
            "source_field": field,
            "source_value": value,
            "evidence_stage": stage,
            "match_method": match_method,
            "evidence_rule": rule,
            "source_link": source_link,
            "anchor": anchor if anchor and match_method in {"record_anchor", "ordered_bijection"} else None,
            "file_id": file_id,
            "rel_path": source.get("rel_path"),
            "sheet_id": (matched or {}).get("sheet_id"),
            "sheet_name": (matched or {}).get("sheet_name") or rule.get("sheet_name")
                          or row.get("sheet_name") or row.get("report_name"),
            "row_idx": (matched or {}).get("row_idx"),
            "col_idx": (matched or {}).get("col_idx"),
            "col_label": (matched or {}).get("col_label") or rule.get("col_label"),
            "cell_id": (matched or {}).get("id"),
            "candidate_count": 1 if match_method == "direct_value" else None,
            "unmatched_reason": reason,
        }
        if ordered_proof:
            payload.update({key: ordered_proof[key] for key in
                            ("group_key", "ordinal", "candidate_count", "validation")})
        if derivation:
            payload["evidence_kind"] = "derived"
            payload["derivation"] = derivation
        return {
            "entity_id": entity_id, "activity_id": ACTIVITY_ID, "agent_id": AGENT_ID,
            "source_doc_id": document_id(file_id) if file_id is not None else None,
            "rule_version": RULE_VERSION,
            "output_raw": json.dumps(payload, ensure_ascii=False, sort_keys=True),
            "confidence": 0 if reason else 1,
        }


class AgriImporter:
    def __init__(self, db_path: Path, pg_conn: Any, batch_size: int) -> None:
        self.db_path = db_path
        self.conn = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
        self.conn.row_factory = sqlite3.Row
        self.pg = pg_conn
        self.writer = PostgresWriter(pg_conn)
        self.batch_size = batch_size
        self.files = {int(row["id"]): dict(row) for row in self.conn.execute(
            "SELECT * FROM dim_file")}
        self.evidence = EvidenceResolver(db_path, self.files)
        self.grower_seq = {int(row["id"]): row["seq_no"] for row in self.conn.execute(
            "SELECT id,seq_no FROM dim_big_grower")}
        self.grower_context = {int(row["id"]): dict(row) for row in self.conn.execute(
            "SELECT * FROM dim_big_grower")}
        self.enterprise_names = {_text(row["name"]): int(row["id"]) for row in self.conn.execute(
            "SELECT id,name FROM dim_pesticide_enterprise") if _text(row["name"])}
        self.region_cache: dict[str, dict[str, Any]] = {}
        self.commodity_cache: dict[str, dict[str, Any]] = {}
        self.station_seen: set[str] = set()
        self.stats: dict[str, Counter] = {
            "source_rows": Counter(), "observations": Counter(), "unmatched": Counter()}

    def close(self) -> None:
        self.evidence.close()
        self.conn.close()

    def _batches(self, table: str) -> Iterator[list[dict[str, Any]]]:
        order = "CAST(file_id AS INTEGER), id" if table.startswith("fact_") and table not in {
            "fact_density", "fact_fertilizer_reg", "fact_pesticide_monthly",
            "fact_pesticide_store"} else "id"
        cursor = self.conn.execute(f'SELECT * FROM "{table}" ORDER BY {order}')
        cursor.arraysize = self.batch_size
        while True:
            rows = cursor.fetchmany(self.batch_size)
            if not rows:
                break
            yield [dict(row) for row in rows]

    @staticmethod
    def _property_name(field: str) -> str:
        if field == "name":
            return "enterpriseName"
        parts = field.split("_")
        camel = parts[0] + "".join(part[:1].upper() + part[1:] for part in parts[1:])
        return camel if camel in MAPPING["relation_types"] else f"source_{field}"

    def _properties(self, table: str, row: dict[str, Any]) -> dict[str, Any]:
        properties: dict[str, Any] = {
            "source": "粮油处13项数据", "agri_source": "lyg13", "source_table": table,
            "source_pk": str(row["id"]), "review_sha256": REVIEW_SHA256,
        }
        if row.get("_normalized_file_id") is not None:
            properties["file_id"] = str(row["_normalized_file_id"])
        for field, value in row.items():
            if field.startswith("_") or field in {"id", "file_id"}:
                continue
            properties[self._property_name(field)] = value
        return properties

    @staticmethod
    def _label(table: str, row: dict[str, Any]) -> str:
        fields = {
            "dim_subject": ["subject_name"], "dim_household": ["household_name"],
            "dim_big_grower": ["grower_name"], "dim_pesticide_enterprise": ["name"],
            "fact_pesticide_store": ["name"], "fact_fertilizer_reg": ["cert_no", "company"],
            "fact_pesticide_monthly": ["enterprise", "report_date"],
            "fact_disaster_summary": ["period", "region", "crop", "disaster", "metric"],
            "fact_pest_weekly": ["crop", "pest", "period_start"],
            "fact_report_value": ["report_name", "indicator", "stat_date"],
            "fact_soil_moisture": ["period", "station_code", "depth", "metric"],
            "fact_fertilizer_use": ["year", "region", "nutrient", "crop"],
            "fact_density": ["crop"], "fact_yield_project": ["county", "task"],
            "fact_subject_indicator": ["subject_name", "indicator", "item"],
            "fact_household_crop": ["household_name", "crop"],
            "fact_big_grower_crop": ["grower_name", "crop"],
        }.get(table, [])
        label = " · ".join(_text(row.get(field)) for field in fields if _text(row.get(field)))
        return label or f"{table}:{row['id']}"

    @staticmethod
    def _valid_region(value: Any) -> bool:
        text = _text(value)
        return bool(text and text not in {"合计", "总计", "总 数", "总数", "全市", "本期", "上期",
                                          "—", "-", "其他"} and not re.fullmatch(
                                              r"\d{1,2}(上|下)", text))

    @staticmethod
    def _valid_commodity(value: Any) -> bool:
        text = _text(value)
        return bool(text and text not in {"合计", "总计", "总 数", "总数", "本期", "上期", "—", "-"}
                    and "合计" not in text and "大棚" not in text)

    def _region(self, table: str, row: dict[str, Any]) -> dict[str, Any] | None:
        county, town, village = row.get("county"), row.get("town"), row.get("village")
        if not any(_text(value) for value in (county, town, village)):
            county = row.get("region") if self._valid_region(row.get("region")) else None
        if not any(_text(value) for value in (county, town, village)):
            return None
        level = "village" if _text(village) else "town" if _text(town) else "county"
        entity_id = region_id(level, county, town, village)
        if entity_id not in self.region_cache:
            properties = {
                "source": "粮油处13项数据", "agri_source": "lyg13",
                "source_table": table if table == "dim_geo" else f"reference:{table}",
                "source_pk": str(row["id"]), "regionLevel": level,
                "regionName": _text(village or town or county), "review_sha256": REVIEW_SHA256,
            }
            for field, value in (("county", county), ("town", town), ("village", village),
                                 ("household_cnt", row.get("household_cnt")),
                                 ("subject_cnt", row.get("subject_cnt"))):
                if value is not None:
                    properties[self._property_name(field)] = value
            self.region_cache[entity_id] = {
                "id": entity_id, "entity_type": MAPPING["entity_types"]["AdministrativeRegion"],
                "pref_label": properties["regionName"],
                "properties": json.dumps(properties, ensure_ascii=False),
            }
        return self.region_cache[entity_id]

    def _commodity(self, table: str, row: dict[str, Any]) -> dict[str, Any] | None:
        name = row.get("crop") or row.get("crop_type")
        if not self._valid_commodity(name):
            return None
        name = _text(name)
        entity_id = commodity_id(name)
        if entity_id not in self.commodity_cache:
            properties = {
                "source": "粮油处13项数据", "agri_source": "lyg13",
                "source_table": f"reference:{table}", "source_pk": str(row["id"]),
                "commodityName": name, "review_sha256": REVIEW_SHA256,
            }
            self.commodity_cache[entity_id] = {
                "id": entity_id, "entity_type": MAPPING["entity_types"]["Commodity"],
                "pref_label": name, "properties": json.dumps(properties, ensure_ascii=False)}
        return self.commodity_cache[entity_id]

    @staticmethod
    def _relationship(source_id: str, target_id: str, relation_name: str,
                      table: str, source_pk: Any) -> dict[str, Any]:
        rel_type = MAPPING["relation_types"][relation_name]
        rel_id = hashlib.sha256(f"{source_id}|{rel_type}|{target_id}".encode("utf-8")).hexdigest()[:32]
        return {"id": f"lyg-data:agri/relationship/{rel_id}", "source_id": source_id,
                "target_id": target_id, "rel_type": rel_type,
                "properties": json.dumps({"agri_source": "lyg13", "source_table": table,
                                           "source_pk": str(source_pk)}, ensure_ascii=False)}

    @staticmethod
    def _period(table: str, row: dict[str, Any], field: str) -> str:
        if table == "fact_disaster_summary":
            return _text(row.get("period"))
        if table == "fact_soil_moisture":
            return _text(row.get("period"))
        if table == "fact_report_value":
            return _text(row.get("stat_date"))
        if table == "fact_fertilizer_use":
            return "/".join(filter(None, [_text(row.get("year")), _text(row.get("period"))]))
        if table == "fact_pest_weekly":
            return f"{_text(row.get('period_start'))}/{_text(row.get('period_end'))}"
        if table == "fact_pesticide_monthly":
            return _text(row.get("report_date")) or _text(row.get("year"))
        if table == "fact_density":
            return {"density_2025": "2025", "density_2026": "2026"}.get(field, "2025-2026")
        return "未提供"

    @staticmethod
    def _metric(table: str, row: dict[str, Any], field: str) -> str:
        if table == "fact_subject_indicator":
            return "/".join(filter(None, [_text(row.get("indicator")), _text(row.get("item"))]))
        source_field = NUMERIC_FIELDS[table][field]
        return _text(row.get(source_field)) or field

    def _entity_evidence_field(self, table: str, row: dict[str, Any]) -> str | None:
        preferred = {
            "dim_subject": ["subject_name", "credit_code"],
            "dim_household": ["household_name", "credit_code"],
            "dim_big_grower": ["grower_name"], "dim_pesticide_enterprise": ["name"],
            "fact_fertilizer_reg": ["cert_no", "company"],
            "fact_pesticide_store": ["name", "credit_code"],
            "fact_pesticide_monthly": ["enterprise"],
            "fact_pest_weekly": ["area_current", "area_cum", "pest"],
            "fact_report_value": ["actual", "last_year", "diff", "indicator"],
            "fact_household_crop": ["area", "yield", "crop"],
            "fact_subject_indicator": ["value_num", "value_text"],
        }.get(table)
        fields = preferred or list(NUMERIC_FIELDS.get(table, {}))
        return next((field for field in fields if row.get(field) is not None
                     and _text(row.get(field))), None)

    def _prov(self, entity_id: str, table: str, row: dict[str, Any], field: str | None,
              stage: str) -> dict[str, Any]:
        rule = evidence_match(table, row, field) if field else {}
        prov = self.evidence.provenance(entity_id, table, row, field, rule, stage)
        payload = json.loads(prov["output_raw"])
        if payload["unmatched_reason"]:
            self.stats["unmatched"][f"{table}:{stage}"] += 1
        return prov

    def import_documents(self) -> None:
        for batch in self._batches("dim_file"):
            documents, entities = [], []
            for row in batch:
                file_id = int(row["id"])
                metadata = document_metadata(row)
                properties = self._properties("dim_file", {**row, "_normalized_file_id": file_id})
                properties.update({key: value for key, value in metadata.items() if key != "sha256"})
                documents.append({"id": document_id(file_id), "sha256": metadata["sha256"],
                                  "file_name": row.get("file_name"), "mime": "application/octet-stream",
                                  "title": row.get("file_name"), "status": row.get("ingest_status"),
                                  "raw_path": row.get("rel_path"),
                                  "properties": json.dumps(properties, ensure_ascii=False)})
                entities.append({"id": document_id(file_id), "entity_type": TABLE_SPECS["dim_file"],
                                 "pref_label": row.get("file_name"),
                                 "properties": json.dumps(properties, ensure_ascii=False)})
            self.writer.documents(documents)
            self.writer.entities(entities)
            self.stats["source_rows"]["dim_file"] += len(batch)
        print(f"dim_file: {self.stats['source_rows']['dim_file']} 文档及实体镜像", flush=True)

    def import_geo(self) -> None:
        for batch in self._batches("dim_geo"):
            entities, observations, provenance = [], [], []
            for row in batch:
                entity = self._region("dim_geo", row)
                assert entity is not None
                entities.append(entity)
                provenance.append(self._prov(entity["id"], "dim_geo", row, None, "entity"))
                for field in NUMERIC_FIELDS["dim_geo"]:
                    observation = build_observation(
                        source_table="dim_geo", record_entity_id=entity["id"], field=field,
                        value=row.get(field), period="未提供", metric=field,
                        document_id=None, region_id=entity["id"])
                    if observation is not None:
                        observations.append(observation)
                        provenance.append(self._prov(observation["id"], "dim_geo", row, field,
                                                     "observation"))
                        self.stats["observations"]["dim_geo"] += 1
            self.writer.entities(entities)
            self.writer.observations(observations)
            self.writer.provenance(provenance)
            self.stats["source_rows"]["dim_geo"] += len(batch)
        print(f"dim_geo: {self.stats['source_rows']['dim_geo']} 条唯一层级路径", flush=True)

    def _normalize_row(self, row: dict[str, Any]) -> None:
        if "file_id" in row and row.get("file_id") is not None:
            row["_normalized_file_id"] = normalize_file_id(row["file_id"], set(self.files))

    def import_table(self, table: str) -> None:
        for batch in self._batches(table):
            entities, relationships, observations, provenance = [], [], [], []
            for row in batch:
                self._normalize_row(row)
                if table == "fact_big_grower_crop":
                    grower = self.grower_context.get(int(row["grower_id"]), {})
                    row["_seq_no"] = grower.get("seq_no")
                    for source_field, context_field in (("grower_name", "_grower_name"),
                                                        ("location", "_location"),
                                                        ("phone", "_phone"), ("county", "_county")):
                        row[context_field] = grower.get(source_field)
                entity_id = record_id(table, row["id"])
                file_id = row.get("_normalized_file_id")
                properties = self._properties(table, row)
                entities.append({"id": entity_id, "entity_type": TABLE_SPECS[table],
                                 "pref_label": self._label(table, row),
                                 "properties": json.dumps(properties, ensure_ascii=False)})
                doc_id = document_id(file_id) if file_id is not None else None
                if doc_id:
                    relationships.append(self._relationship(entity_id, doc_id, "derivedFrom",
                                                             table, row["id"]))
                region = self._region(table, row)
                if region:
                    entities.append(region)
                    relationships.append(self._relationship(entity_id, region["id"], "locatedIn",
                                                             table, row["id"]))
                commodity = self._commodity(table, row)
                if commodity:
                    entities.append(commodity)
                    relationships.append(self._relationship(entity_id, commodity["id"], "aboutCommodity",
                                                             table, row["id"]))
                for parent_name, target in (("subject_id", "dim_subject"),
                                            ("household_id", "dim_household"),
                                            ("grower_id", "dim_big_grower")):
                    if row.get(parent_name) is not None:
                        relationships.append(self._relationship(
                            entity_id, record_id(target, row[parent_name]), "belongsTo", table, row["id"]))
                if table == "fact_pesticide_monthly" and _text(row.get("enterprise")) in self.enterprise_names:
                    enterprise_pk = self.enterprise_names[_text(row["enterprise"])]
                    relationships.append(self._relationship(
                        entity_id, record_id("dim_pesticide_enterprise", enterprise_pk),
                        "reportedBy", table, row["id"]))
                if table == "fact_soil_moisture" and _text(row.get("station_code")):
                    station_id = f"lyg-data:agri/station/{quote(_text(row['station_code']), safe='')}"
                    station_properties = self._properties(table, row)
                    station_properties["stationCode"] = _text(row["station_code"])
                    entities.append({"id": station_id,
                                     "entity_type": MAPPING["entity_types"]["MonitorStation"],
                                     "pref_label": _text(row.get("station_name")) or _text(row["station_code"]),
                                     "properties": json.dumps(station_properties, ensure_ascii=False)})
                    relationships.append(self._relationship(entity_id, station_id, "monitoredBy",
                                                             table, row["id"]))
                    if region and row["station_code"] not in self.station_seen:
                        relationships.append(self._relationship(station_id, region["id"], "locatedIn",
                                                                 table, row["id"]))
                        self.station_seen.add(row["station_code"])
                evidence_field = self._entity_evidence_field(table, row)
                provenance.append(self._prov(entity_id, table, row, evidence_field, "entity"))
                for field in NUMERIC_FIELDS.get(table, {}):
                    observation = build_observation(
                        source_table=table, record_entity_id=entity_id, field=field,
                        value=row.get(field), period=self._period(table, row, field),
                        metric=self._metric(table, row, field), document_id=doc_id,
                        unit=row.get("unit") if _text(row.get("unit")) not in {"", "—", "-"} else None,
                        region_id=region["id"] if region else None,
                        commodity_id=commodity["id"] if commodity else None)
                    if observation is None:
                        continue
                    observations.append(observation)
                    provenance.append(self._prov(observation["id"], table, row, field, "observation"))
                    self.stats["observations"][table] += 1
            self.writer.entities(entities)
            self.writer.relationships(relationships)
            self.writer.observations(observations)
            self.writer.provenance(provenance)
            self.stats["source_rows"][table] += len(batch)
        print(f"{table}: rows={self.stats['source_rows'][table]}, "
              f"observations={self.stats['observations'][table]}, "
              f"unmatched={sum(v for k,v in self.stats['unmatched'].items() if k.startswith(table + ':'))}",
              flush=True)

    def _finalize_global_order_proofs(self) -> dict[str, int]:
        with self.pg.cursor() as cur:
            ordered_rows = cur.execute("""SELECT id,output_raw FROM prov_records
                           WHERE activity_id=%s AND rule_version=%s
                             AND output_raw::jsonb->>'match_method'='ordered_bijection' ORDER BY id""",
                        (ACTIVITY_ID, RULE_VERSION)).fetchall()
            ordered_ids = {int(row[0]) for row in ordered_rows}
            tables = sorted({json.loads(row[1])["source_table"] for row in ordered_rows})
            rows = cur.execute("""SELECT id,output_raw FROM prov_records
                WHERE activity_id=%s AND rule_version=%s
                  AND output_raw::jsonb->>'match_method' IN ('direct_value','ordered_bijection')
                  AND output_raw::jsonb->>'source_table'=ANY(%s) ORDER BY id""",
                (ACTIVITY_ID, RULE_VERSION, tables)).fetchall()
        records = [{"id": row[0], "payload": json.loads(row[1])} for row in rows]
        stats = attach_global_order_proofs(records)
        updates = [{"id": record["id"], "output_raw": json.dumps(
            record["payload"], ensure_ascii=False, sort_keys=True),
            "confidence": 0 if record["payload"].get("unmatched_reason") else 1,
            "activity_id": ACTIVITY_ID, "rule_version": RULE_VERSION}
            for record in records if int(record["id"]) in ordered_ids]
        self.writer.update_provenance_payloads(updates)
        for record in records:
            if int(record["id"]) not in ordered_ids:
                continue
            payload = record["payload"]
            if payload.get("match_method") is None:
                self.stats["unmatched"][
                    f"{payload['source_table']}:{payload.get('evidence_stage')}"] += 1
        print(f"global_proof: scopes={stats['scopes']}, invalid_scopes={stats['invalid_scopes']}, "
              f"new_unmatched={stats['unmatched']}", flush=True)
        return stats

    def run(self) -> dict[str, Any]:
        self.writer.begin_run()
        self.import_documents()
        self.import_geo()
        for table in (
            "dim_subject", "dim_household", "dim_big_grower", "dim_pesticide_enterprise",
            "fact_big_grower_crop", "fact_density", "fact_disaster_summary",
            "fact_fertilizer_reg", "fact_fertilizer_use", "fact_household_crop",
            "fact_pest_weekly", "fact_pesticide_monthly", "fact_pesticide_store",
            "fact_report_value", "fact_soil_moisture", "fact_subject_indicator",
            "fact_yield_project",
        ):
            self.import_table(table)
        self._finalize_global_order_proofs()
        quarantine = self.writer.sync_quarantine()
        stale_deleted = self.writer.cleanup_stale()
        print(f"quarantine: {quarantine}", flush=True)
        print(f"stale_cleanup: {stale_deleted}", flush=True)
        with self.pg.cursor() as cur:
            counts = {}
            for name, sql in (
                ("documents", "SELECT count(*) FROM documents WHERE id LIKE 'lyg-data:agri/document/%' AND properties->>'agri_source'='lyg13'"),
                ("entities", "SELECT count(*) FROM entities WHERE id LIKE 'lyg-data:agri/%' AND properties->>'agri_source'='lyg13'"),
                ("relationships", "SELECT count(*) FROM relationships WHERE id LIKE 'lyg-data:agri/%' AND properties->>'agri_source'='lyg13'"),
                ("observations", "SELECT count(*) FROM observations WHERE id LIKE 'lyg-data:agri/%' AND caliber LIKE '粮油处13项数据/%'"),
                ("prov_records", "SELECT count(*) FROM prov_records WHERE activity_id=%s AND rule_version=%s"),
            ):
                cur.execute(sql, (ACTIVITY_ID, RULE_VERSION) if name == "prov_records" else None)
                counts[name] = int(cur.fetchone()[0])
        baseline_counts = dict(counts)
        with self.pg.cursor() as cur:
            observation_counts = {row[0]: int(row[1]) for row in cur.execute("""
                SELECT caliber,count(*) FROM observations
                WHERE id LIKE 'lyg-data:agri/%' AND caliber LIKE '粮油处13项数据/%'
                GROUP BY caliber""").fetchall()}
        for table in TABLE_SPECS:
            baseline_counts[f"source.{table}"] = int(self.stats["source_rows"].get(table, 0))
            for stage in ("entity", "observation"):
                baseline_counts[f"unmatched.{table}.{stage}"] = int(
                    self.stats["unmatched"].get(f"{table}:{stage}", 0))
            for field in NUMERIC_FIELDS.get(table, {}):
                baseline_counts[f"observations.{table}.{field}"] = observation_counts.get(
                    f"粮油处13项数据/{table}/{field}", 0)
        baseline_counts["unmatched.total"] = sum(
            value for key, value in baseline_counts.items() if key.startswith("unmatched."))
        with self.pg.cursor() as cur:
            evidence_rows = cur.execute("""SELECT output_raw::jsonb->>'match_method',count(*)
                FROM prov_records WHERE activity_id=%s AND rule_version=%s GROUP BY 1""",
                (ACTIVITY_ID, RULE_VERSION)).fetchall()
            for method, count in evidence_rows:
                if method:
                    baseline_counts[f"evidence.{method}"] = int(count)
            baseline_counts["derived_zero"] = int(cur.execute("""SELECT count(*) FROM prov_records
                WHERE activity_id=%s AND rule_version=%s
                  AND output_raw::jsonb->'derivation'->>'derivation_kind'='zero_contributor_count'""",
                (ACTIVITY_ID, RULE_VERSION)).fetchone()[0])
        baseline_counts.update(quarantine)
        baseline_counts["unquarantined_unmatched"] = 0
        from lyg13_ingest.sync_neo4j_agri import accepted_entity_scope, accepted_relationship_scope
        with self.pg.cursor() as cur:
            baseline_counts["accepted_entities"] = int(cur.execute(
                f"SELECT count(*) FROM entities WHERE {accepted_entity_scope()}").fetchone()[0])
            baseline_counts["accepted_relationships"] = int(cur.execute(
                f"SELECT count(*) FROM relationships WHERE {accepted_relationship_scope()}").fetchone()[0])
            baseline_counts["accepted_observations"] = int(cur.execute("""
                SELECT count(*) FROM observations o
                WHERE o.id LIKE 'lyg-data:agri/%' AND o.caliber LIKE '粮油处13项数据/%'
                  AND o.id NOT IN (SELECT rq.payload->>'target_id' FROM review_queue rq
                                  WHERE rq.id LIKE 'lyg13-quarantine:%' AND rq.status='pending'
                                    AND rq.payload->>'target_kind'='observation')
            """).fetchone()[0])
            quarantine_counts = {(row[0], row[1]): int(row[2]) for row in cur.execute("""
                SELECT payload->>'source_table',payload->>'target_kind',count(DISTINCT payload->>'target_id')
                FROM review_queue WHERE id LIKE 'lyg13-quarantine:%' AND status='pending'
                GROUP BY 1,2""").fetchall()}
            entity_scope = accepted_entity_scope().replace("%", "%%")
            for table, entity_type in TABLE_SPECS.items():
                for stage in ("entity", "observation"):
                    baseline_counts[f"quarantine.{table}.{stage}"] = quarantine_counts.get(
                        (table, stage), 0)
                baseline_counts[f"accepted_entities.{table}"] = int(cur.execute(f"""
                    SELECT count(*) FROM entities WHERE {entity_scope}
                      AND entity_type=%s AND properties->>'source_table'=%s""",
                    (entity_type, table)).fetchone()[0])
                for field in NUMERIC_FIELDS.get(table, {}):
                    baseline_counts[f"accepted_observations.{table}.{field}"] = int(cur.execute("""
                        SELECT count(*) FROM observations o WHERE o.caliber=%s
                          AND o.id NOT IN (SELECT rq.payload->>'target_id' FROM review_queue rq
                                          WHERE rq.id LIKE 'lyg13-quarantine:%%' AND rq.status='pending'
                                            AND rq.payload->>'target_kind'='observation')
                    """, (f"粮油处13项数据/{table}/{field}",)).fetchone()[0])
        for key in expected_baseline_count_keys():
            baseline_counts.setdefault(key, 0)
        return {"counts": counts, "baseline_counts": baseline_counts,
                "stale_deleted": stale_deleted, "quarantine": quarantine,
                "source_rows": dict(self.stats["source_rows"]),
                "observations_by_table": dict(self.stats["observations"]),
                "unmatched_by_scope": dict(self.stats["unmatched"])}


def main() -> None:
    if str(BASE_DIR) not in sys.path:
        sys.path.insert(0, str(BASE_DIR))
    from lyg_api.config import settings
    from lyg_api.db import acquire_lyg13_advisory_lock, release_lyg13_advisory_lock

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path(os.environ.get("LYG_SOURCE_DB", str(DEFAULT_DB))))
    parser.add_argument("--dsn", default=settings.database_url)
    parser.add_argument("--batch-size", type=int, default=1000)
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    args = parser.parse_args()
    if not 500 <= args.batch_size <= 2000:
        parser.error("--batch-size 必须在 500~2000 之间")
    with psycopg.connect(args.dsn, autocommit=True) as pg_conn:
        acquire_lyg13_advisory_lock(pg_conn)
        try:
            with pg_conn.transaction():
                importer = AgriImporter(args.db, pg_conn, args.batch_size)
                try:
                    result = importer.run()
                finally:
                    importer.close()
            write_import_baseline(args.baseline, args.db, result["baseline_counts"])
            result["baseline_path"] = str(args.baseline)
        finally:
            release_lyg13_advisory_lock(pg_conn)
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
