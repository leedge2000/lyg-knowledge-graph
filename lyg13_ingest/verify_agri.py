"""农情 SQLite → PostgreSQL → Neo4j 全量对账。"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from pathlib import Path
from typing import Any
from urllib.parse import quote

import psycopg
from neo4j import GraphDatabase
from psycopg.rows import dict_row

_MODULE_BASE = Path(__file__).resolve().parent.parent
if str(_MODULE_BASE) not in sys.path:
    sys.path.insert(0, str(_MODULE_BASE))

from lyg13_ingest.import_agri import (
    ACTIVITY_ID, BASE_DIR, DEFAULT_DB, NUMERIC_FIELDS, REVIEW_SHA256, RULE_VERSION,
    TABLE_SPECS, _cell_number_equal, _item_context, document_id, document_metadata, ordered_bijection,
    pest_sheet_bijection, subject_sheet_bijection, record_id, resolve_cell, household_derivation,
    DEFAULT_BASELINE, expected_baseline_count_keys, source_database_fingerprint,
    QUARANTINE_REVIEW_PREFIX, make_quarantine_entry, quarantine_review_id,
    region_id, commodity_id,
)
from lyg13_ingest.sync_neo4j_agri import (
    neo4j_label, neo4j_rel_type, accepted_entity_scope, accepted_relationship_scope,
    _agri_labels)


class VerificationReport:
    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []
        self.differences: list[dict[str, Any]] = []
        self.unmatched: list[dict[str, Any]] = []

    @property
    def ok(self) -> bool:
        return not self.differences and not self.unmatched

    def compare(self, scope: str, expected: Any, actual: Any) -> None:
        difference = actual - expected if isinstance(expected, (int, float, Decimal)) and isinstance(
            actual, (int, float, Decimal)) else None
        item = {"kind": "count", "scope": scope, "expected": expected, "actual": actual,
                "difference": difference}
        self.checks.append(item)
        if expected != actual:
            self.differences.append(item)

    def compare_sum(self, scope: str, field: str, expected: Any, actual: Any) -> None:
        left = Decimal(str(expected if expected is not None else 0))
        right = Decimal(str(actual if actual is not None else 0))
        item = {"kind": "sum", "scope": scope, "field": field,
                "expected": str(left), "actual": str(right), "difference": str(right - left)}
        self.checks.append(item)
        if left != right:
            self.differences.append(item)

    def add_unmatched(self, scope: str, count: int, reason: str) -> None:
        item = {"kind": "unmatched_cell", "scope": scope, "count": count, "reason": reason}
        self.unmatched.append(item)
        self.differences.append(item)

    def require_sample_methods(self, samples: list[dict[str, Any]]) -> None:
        required = {"direct_value", "record_anchor", "derived"}
        missing = sorted(required - {item.get("match_method") for item in samples})
        if missing:
            self.differences.append({"kind": "sample_coverage", "scope": "evidence_methods",
                                     "missing_methods": missing})


def _validate_quarantine_registry(unmatched: list[dict[str, Any]],
                                  review_rows: list[dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    own_rows = {row["id"]: row for row in review_rows
                if str(row.get("id", "")).startswith(QUARANTINE_REVIEW_PREFIX)}
    expected_ids = set()
    for record in unmatched:
        target_id = record["entity_id"]
        output_raw = record["output_raw"]
        if isinstance(output_raw, str):
            output_raw = json.loads(output_raw)
        kind = output_raw.get("evidence_stage")
        if kind not in {"entity", "observation"}:
            errors.append(f"{target_id}: 无效 target_kind")
            continue
        review_id = quarantine_review_id(kind, target_id)
        expected_ids.add(review_id)
        if output_raw.get("match_method") is not None:
            errors.append(f"{target_id}: quarantine 不得改写为 direct/ordered match_method")
        row = own_rows.get(review_id)
        if row is None:
            errors.append(f"{target_id}: 未登记 quarantine review_queue")
            continue
        if row.get("status") != "pending":
            errors.append(f"{target_id}: review status 不是 pending")
        expected = make_quarantine_entry(target_id, output_raw, row.get("entity_type") or "")
        if row.get("reason") != expected["reason"]:
            errors.append(f"{target_id}: review reason 不一致")
        actual_payload = row.get("payload")
        if isinstance(actual_payload, str):
            try:
                actual_payload = json.loads(actual_payload)
            except json.JSONDecodeError:
                errors.append(f"{target_id}: review payload 不是有效 JSON")
                continue
        if actual_payload != json.loads(expected["payload"]):
            errors.append(f"{target_id}: review payload 与原始 output_raw/候选单元格不完整或不一致")
        expected_entity_type = record.get("expected_entity_type")
        if expected_entity_type is not None and row.get("entity_type") != expected_entity_type:
            errors.append(f"{target_id}: review entity_type 不一致")
    for stale_id in sorted(set(own_rows) - expected_ids):
        errors.append(f"{stale_id}: 已解决或不属于当前 unmatched 的旧隔离项仍存在")
    return errors


def _sqlite_decimal_sum(conn: sqlite3.Connection, table: str, field: str) -> Decimal:
    cursor = conn.execute(f'SELECT "{field}" FROM "{table}" WHERE "{field}" IS NOT NULL')
    total = Decimal(0)
    while True:
        rows = cursor.fetchmany(5000)
        if not rows:
            return total
        total += sum((Decimal(str(row[0])) for row in rows), Decimal(0))


def _same_value(source_value: Any, cell: sqlite3.Row) -> bool:
    if source_value is None:
        return False
    if isinstance(source_value, (int, float, Decimal)) and not isinstance(source_value, bool):
        try:
            return _cell_number_equal(source_value, dict(cell))
        except Exception:
            return False
    return str(source_value).strip() == str(cell["value_text"] or "").strip()


def _validate_unique_cell_rule(conn: sqlite3.Connection, file_id: Any, cell_id: Any,
                               value: Any, rule: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    cell = conn.execute("""SELECT c.*,s.sheet_name FROM fact_cell c
                           JOIN dim_sheet s ON s.id=c.sheet_id WHERE c.id=?""", (cell_id,)).fetchone()
    if not cell:
        return ["cell_id 不存在"]
    if int(cell["file_id"]) != int(file_id):
        errors.append("cell.file_id 不一致")
    if not _same_value(value, cell):
        errors.append("cell 值与证明字段值不一致")
    rows = conn.execute("""SELECT c.id,c.sheet_id,c.file_id,c.row_idx,c.col_idx,c.row_label,
                                  c.col_label,c.value_text,c.value_num,s.sheet_name
                           FROM fact_cell c JOIN dim_sheet s ON s.id=c.sheet_id
                           WHERE c.file_id=? ORDER BY s.id,c.row_idx,c.col_idx,c.id""",
                        (file_id,)).fetchall()
    matched, reason = resolve_cell([dict(row) for row in rows], value, **rule)
    if reason:
        errors.append(f"证据规则不能唯一复现：{reason}")
    elif matched["id"] != cell_id:
        errors.append(f"证据规则复现到另一单元格：{matched['id']} != {cell_id}")
    return errors


def _validate_anchor_payload(conn: sqlite3.Connection, source_row: Any,
                             payload: dict[str, Any], check_cell: bool = True) -> list[str]:
    anchor = payload.get("anchor") or {}
    field = anchor.get("source_field")
    errors: list[str] = []
    if not field or field not in source_row.keys():
        return ["record_anchor 字段不在源表"]
    original = source_row[field]
    if original is None or not str(original).strip():
        errors.append("record_anchor 使用了空源字段")
    if anchor.get("transform") == "item_prefix":
        contexts = _item_context(original)
        expected: Any = contexts[0] if contexts else None
    else:
        expected = original
    if str(expected if expected is not None else "").strip() != str(
            anchor.get("source_value") if anchor.get("source_value") is not None else "").strip():
        errors.append("record_anchor 值不是源字段的真实值或其声明的前缀")
    if anchor.get("document"):
        if str(payload.get("file_id")) != str(original):
            errors.append("document_anchor file_id 与源记录不一致")
        return errors
    if not check_cell:
        return errors
    errors.extend(_validate_unique_cell_rule(
        conn, payload.get("file_id"), payload.get("cell_id"), anchor.get("source_value"),
        anchor.get("rule") or {}))
    return errors


def _audit_global_order_payloads(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """独立重组全文件序列；不调用导入端 global proof 生成器。"""
    groups: dict[tuple[str, Any], list[dict[str, Any]]] = {}
    for record in records:
        payload = record["payload"]
        groups.setdefault((payload.get("source_table"), payload.get("file_id")), []).append(record)
    findings: list[dict[str, Any]] = []
    for scope, items in groups.items():
        unique: dict[tuple[str, str], dict[str, Any]] = {}
        for record in items:
            payload = record["payload"]
            unique.setdefault((str(payload.get("source_pk")), str(payload.get("source_field"))), record)
        def coordinate(payload: dict[str, Any]) -> tuple[Any, ...]:
            return (payload.get("sheet_id"), payload.get("row_idx"),
                    payload.get("col_idx"), payload.get("cell_id"))
        def record_key(payload: dict[str, Any]) -> tuple[Any, ...]:
            value = str(payload.get("source_pk"))
            return (0, int(value)) if value.isdigit() else (1, value)
        ordered = sorted(unique.values(), key=lambda record: (
            record_key(record["payload"]), coordinate(record["payload"])))
        payloads = [record["payload"] for record in ordered]
        coordinates = [coordinate(payload) for payload in payloads]
        canonical = [[payload.get("source_pk"), payload.get("source_field"), *point]
                     for payload, point in zip(payloads, coordinates)]
        import hashlib
        digest = hashlib.sha256(json.dumps(canonical, ensure_ascii=False, separators=(",", ":"))
                                .encode("utf-8")).hexdigest()
        monotonic = all(coordinates[index] < coordinates[index + 1]
                        for index in range(len(coordinates) - 1))
        semantic = [(payload.get("match_method") == "direct_value" and
                     payload.get("evidence_stage") == "entity" and payload.get("candidate_count") == 1)
                    or (payload.get("match_method") == "ordered_bijection" and
                        bool((payload.get("validation") or {}).get("anchor_eligible")))
                    for payload in payloads]
        for index, payload in enumerate(payloads):
            if payload.get("match_method") != "ordered_bijection":
                continue
            errors: list[str] = []
            proof = payload.get("global_proof") or {}
            if not monotonic:
                errors.append("全局源记录块/字段坐标不是严格递增")
            if proof.get("proof_kind") != "file_table_strict_order" or not proof.get("valid"):
                errors.append("缺少有效 file_table_strict_order global_proof")
            if proof.get("sequence_digest") != digest or proof.get("sequence_count") != len(payloads):
                errors.append("global_proof 序列摘要或数量不一致")
            if proof.get("source_order") != "source_pk,coordinate_within_record" or proof.get(
                    "coordinate_order") != "sheet_id,row_idx,col_idx,cell_id":
                errors.append("global_proof 排序声明不一致")
            if (payload.get("validation") or {}).get("mode") == "record_row_projection":
                source_pk = str(payload.get("source_pk"))
                parent = next((candidate for candidate in payloads
                               if str(candidate.get("source_pk")) == source_pk
                               and candidate.get("evidence_stage") == "entity"
                               and candidate.get("match_method") == "ordered_bijection"
                               and (candidate.get("validation") or {}).get("mode") != "record_row_projection"
                               and (candidate.get("global_proof") or {}).get("valid")), None)
                projection = proof.get("projection_parent") or {}
                if parent is None:
                    errors.append("record_row_projection 父实体 global_proof 缺失或无效")
                else:
                    if projection.get("source_pk") != source_pk or projection.get(
                            "sequence_digest") != (parent.get("global_proof") or {}).get("sequence_digest"):
                        errors.append("record_row_projection 父证明绑定不一致")
                if errors:
                    findings.append({"scope": f"{scope[0]}:{scope[1]}", "source_pk": source_pk,
                                     "source_field": payload.get("source_field"), "errors": errors})
                continue
            source_pk = str(payload.get("source_pk"))
            def usable(other_index: int) -> bool:
                return (semantic[other_index] and
                        str(payloads[other_index].get("source_pk")) != source_pk)
            previous_index = next((j for j in range(index - 1, -1, -1) if usable(j)), None)
            following_index = next((j for j in range(index + 1, len(payloads)) if usable(j)), None)
            def anchor(other_index: int | None) -> dict[str, Any] | None:
                if other_index is None:
                    return None
                value = payloads[other_index]
                result = {key: value.get(key) for key in
                          ("source_pk", "source_field", "cell_id", "sheet_id", "row_idx", "col_idx")}
                result["anchor_basis"] = ("direct_value" if value.get("match_method") == "direct_value"
                                          else "ordered_unique")
                return result
            expected_previous = anchor(previous_index)
            expected_following = anchor(following_index)
            if proof.get("previous_anchor") != expected_previous or proof.get(
                    "next_anchor") != expected_following:
                errors.append("global_proof 前后跨记录真实锚点边界不一致")
            if not semantic[index] and (expected_previous is None or expected_following is None):
                errors.append("重复证据元组没有跨记录独立前后真实锚点")
            if not semantic[index] and not proof.get("anchor_bounds_verified"):
                errors.append("重复证据元组 anchor_bounds 未验证")
            if errors:
                findings.append({"scope": f"{scope[0]}:{scope[1]}",
                                 "source_pk": payload.get("source_pk"),
                                 "source_field": payload.get("source_field"), "errors": errors})
    return findings


def _verify_number(value: Any) -> Decimal | None:
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return Decimal(str(value))
    import re
    text = "" if value is None else str(value).strip()
    match = re.match(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)", text)
    return Decimal(match.group(0)) if match else None


def _verify_label(actual: Any) -> str:
    return "".join(("" if actual is None else str(actual)).split())


def _verify_label_equal(actual: Any, expected: Any) -> bool:
    left, right = _verify_label(actual), _verify_label(expected)
    return left == right or (right == "监测内容" and left.startswith("监测内容（"))


def _independent_row_match(source: Any, row_cells: list[Any], fields: dict[str, Any],
                           select_duplicates: bool, optional: set[str]
                           ) -> dict[str, Any] | None:
    selected: dict[str, Any] = {}
    for field, declared in fields.items():
        labels = declared if isinstance(declared, (list, tuple)) else [declared]
        candidates = list(row_cells) if declared is None and len(fields) == 1 else []
        for label in labels:
            if label is None:
                continue
            candidates = [cell for cell in row_cells if _verify_label_equal(cell["col_label"], label)]
            if candidates:
                break
        expected = source[field] if field in source.keys() else None
        blank = expected is None or not str(expected).strip()
        if (select_duplicates or field in optional) and blank:
            candidates = []
        if select_duplicates and len(candidates) > 1:
            expected_number = _verify_number(expected)
            def same_value(cell: Any) -> bool:
                if expected_number is not None and isinstance(expected, (int, float, Decimal)):
                    actual_number = _verify_number(cell["value_num"] if cell["value_num"] is not None
                                                   else cell["value_text"])
                    return actual_number == expected_number
                return str(expected).strip() == str(cell["value_text"] or "").strip()
            narrowed = [cell for cell in candidates if same_value(cell)]
            if len(narrowed) == 1:
                candidates = narrowed
        if len(candidates) > 1:
            return None
        if candidates:
            selected[field] = candidates[0]
    for field in fields:
        expected = source[field] if field in source.keys() else None
        target = selected.get(field)
        if expected is None or not str(expected).strip():
            if target is not None and str(target["value_text"] or "").strip():
                return None
            continue
        if target is None:
            if field in optional:
                continue
            return None
        expected_number = _verify_number(expected)
        if isinstance(expected, (int, float, Decimal)) and not isinstance(expected, bool):
            actual_number = _verify_number(target["value_num"] if target["value_num"] is not None
                                           else target["value_text"])
            if expected_number != actual_number:
                return None
        elif str(expected).strip() != str(target["value_text"] or "").strip():
            return None
    return selected


def _independent_anchor_flags(compatibility: list[list[bool]]) -> tuple[list[bool], int]:
    """Kosaraju SCC；与导入端 Tarjan 实现独立。匹配边处于 SCC 环上即非锚点。"""
    n = len(compatibility)
    graph = [[] for _ in range(2 * n)]
    reverse = [[] for _ in range(2 * n)]
    for i, row in enumerate(compatibility):
        for j, compatible in enumerate(row):
            if not compatible:
                continue
            source, target = (n + j, i) if i == j else (i, n + j)
            graph[source].append(target)
            reverse[target].append(source)
    visited: set[int] = set()
    order: list[int] = []
    for start in range(2 * n):
        if start in visited:
            continue
        stack = [(start, 0)]
        visited.add(start)
        while stack:
            node, offset = stack.pop()
            if offset < len(graph[node]):
                target = graph[node][offset]
                stack.append((node, offset + 1))
                if target not in visited:
                    visited.add(target)
                    stack.append((target, 0))
            else:
                order.append(node)
    components: dict[int, int] = {}
    sizes: dict[int, int] = {}
    for start in reversed(order):
        if start in components:
            continue
        component_id = start
        components[start] = component_id
        stack = [start]
        while stack:
            node = stack.pop()
            for target in reverse[node]:
                if target not in components:
                    components[target] = component_id
                    stack.append(target)
    for component_id in components.values():
        sizes[component_id] = sizes.get(component_id, 0) + 1
    flags = [not (components[i] == components[n + i] and sizes[components[i]] > 1)
             for i in range(n)]
    return flags, 2 if any(not flag for flag in flags) else 1


def _independent_generic_group(conn: sqlite3.Connection, validation: dict[str, Any]
                               ) -> tuple[dict[int, dict[str, Any]], str | None]:
    sources = conn.execute(validation["source_query"], validation.get("source_params") or []).fetchall()
    cells = conn.execute(validation["cell_query"], validation.get("cell_params") or []).fetchall()
    fields = validation["fields"]
    labels = {_verify_label("序号")}
    wildcard = any(declared is None or (isinstance(declared, (list, tuple)) and None in declared)
                   for declared in fields.values())
    for declared in fields.values():
        for label in declared if isinstance(declared, (list, tuple)) else [declared]:
            if label is not None:
                labels.add(_verify_label(label))
    grouped: dict[tuple[Any, ...], list[Any]] = {}
    for cell in cells:
        if wildcard or _verify_label(cell["col_label"]) in labels or _verify_label(
                cell["col_label"]).startswith("监测内容（"):
            key = ((cell["sheet_id"], cell["row_idx"], cell["col_idx"], cell["id"])
                   if len(fields) == 1 else (cell["sheet_id"], cell["row_idx"]))
            grouped.setdefault(key, []).append(cell)
    ordered_sources = sorted(sources, key=lambda row: int(row["id"]))
    ordered_cells = [grouped[key] for key in sorted(grouped)]
    if len(ordered_sources) != len(ordered_cells):
        return {}, f"独立重放组内数量不等：{len(ordered_sources)} != {len(ordered_cells)}"
    optional = set(validation.get("optional_fields") or [])
    select_duplicates = bool(validation.get("select_matching_duplicates"))
    matrix: list[list[bool]] = []
    assignments: list[list[dict[str, Any] | None]] = []
    for source in ordered_sources:
        matches = [_independent_row_match(source, row_cells, fields, select_duplicates, optional)
                   for row_cells in ordered_cells]
        matrix.append([match is not None for match in matches])
        assignments.append(matches)
    flags, solution_count = _independent_anchor_flags(matrix)
    result: dict[int, dict[str, Any]] = {}
    for index, source in enumerate(ordered_sources):
        selected = assignments[index][index]
        if selected is None:
            return {}, f"独立重放第 {index + 1} 项值/标签不一致"
        result[int(source["id"])] = {"cells": selected, "ordinal": index + 1,
                                     "candidate_count": len(ordered_sources),
                                     "anchor_eligible": flags[index],
                                     "local_solution_count": solution_count}
    return result, None


def _validate_ordered_payload(conn: sqlite3.Connection, payload: dict[str, Any],
                              cache: dict[str, Any] | None = None) -> list[str]:
    validation = payload.get("validation") or {}
    if validation.get("mode") == "record_row_projection":
        try:
            cell = conn.execute("""SELECT id,sheet_id,row_idx,col_label,value_text,value_num
                                   FROM fact_cell WHERE id=?""", (payload.get("cell_id"),)).fetchone()
        except sqlite3.Error as exc:
            return [f"record_row_projection 单元格查询失败：{exc}"]
        errors = []
        if cell is None:
            return ["record_row_projection cell_id 不存在"]
        if cell["sheet_id"] != validation.get("parent_sheet_id") or cell["row_idx"] != validation.get(
                "parent_row_idx"):
            errors.append("record_row_projection 不在父实体已证明的同一行")
        if not _verify_label_equal(cell["col_label"], validation.get("expected_col_label")):
            errors.append("record_row_projection 列标签不一致")
        if not _same_value(payload.get("source_value"), cell):
            errors.append("record_row_projection 数值与源字段不一致")
        if not validation.get("parent_entity_id") or not validation.get("parent_cell_id"):
            errors.append("record_row_projection 缺少父实体/父单元格")
        return errors
    cache_key = json.dumps({key: validation.get(key) for key in
                            ("source_query", "source_params", "cell_query", "cell_params", "mode")},
                           ensure_ascii=False, sort_keys=True)
    if cache is not None and cache_key in cache:
        matches, reason, generic = cache[cache_key]
    else:
        generic = validation.get("mode") not in {"pest_sheet_bijection", "subject_sheet_bijection"}
        try:
            if generic:
                matches, reason = _independent_generic_group(conn, validation)
            else:
                source_rows = [dict(row) for row in conn.execute(
                    validation["source_query"], validation.get("source_params") or [])]
                cells = [dict(row) for row in conn.execute(
                    validation["cell_query"], validation.get("cell_params") or [])]
                if validation.get("mode") == "pest_sheet_bijection":
                    proof, reason = pest_sheet_bijection(source_rows, cells)
                else:
                    proof, reason = subject_sheet_bijection(source_rows, cells)
                matches = proof["matches"] if proof else {}
        except (KeyError, sqlite3.Error, TypeError, ValueError) as exc:
            return [f"ordered_bijection 复核查询失败：{exc}"]
        if cache is not None:
            cache[cache_key] = (matches, reason, generic)
    if reason:
        return [f"ordered_bijection 复核失败：{reason}"]
    proof_source_pk = validation.get("target_source_pk", payload["source_pk"])
    match = matches.get(int(proof_source_pk))
    if not match:
        return ["ordered_bijection 复核组中缺少 source_pk"]
    errors: list[str] = []
    if generic and "anchor_eligible" in validation and (
            match.get("anchor_eligible") != validation.get("anchor_eligible") or
            match.get("local_solution_count") != validation.get("local_solution_count")):
        errors.append("ordered_bijection 独立多解/锚点判断不一致")
    target = match["cells"].get(validation.get("target_field"))
    if not target or target["id"] != payload.get("cell_id"):
        errors.append("ordered_bijection 复核 cell_id 不一致")
    if target and validation.get("value_source") == "payload" and not _same_value(
            payload.get("source_value"), target):
        errors.append("ordered_bijection 目标值与源表字段不一致")
    if target and validation.get("value_source") == "anchor" and not _same_value(
            (payload.get("anchor") or {}).get("source_value"), target):
        errors.append("ordered_bijection 目标值与 record_anchor 字段不一致")
    if match["ordinal"] != payload.get("ordinal"):
        errors.append("ordered_bijection ordinal 不一致")
    if match["candidate_count"] != payload.get("candidate_count"):
        errors.append("ordered_bijection candidate_count 不一致")
    return errors


def _validate_derived_payload(conn: sqlite3.Connection, source_row: Any,
                              payload: dict[str, Any]) -> list[str]:
    derivation = payload.get("derivation") or {}
    errors: list[str] = []
    field = payload.get("source_field")
    if field is not None and field not in source_row.keys():
        return ["derived source_field 不在 dim_geo 源记录"]
    expected_path = [source_row["county"], source_row["town"], source_row["village"]]
    if derivation.get("region_path") != expected_path:
        errors.append("derived region_path 与 dim_geo 源记录不一致")
    contributions: list[dict[str, Any]] = []
    for query in derivation.get("queries") or []:
        try:
            rows = conn.execute(query["query"], query.get("params") or []).fetchall()
        except (KeyError, sqlite3.Error) as exc:
            errors.append(f"derived 贡献查询失败：{exc}")
            continue
        for row in rows:
            source_pk = str(row["id"])
            contributions.append({"source_table": query["source_table"], "source_pk": source_pk,
                                  "anchor": record_id(query["source_table"], source_pk),
                                  "file_id": row["file_id"]})
    if contributions != derivation.get("contributions"):
        errors.append("derived 贡献源表/主键/anchor 清单不一致")
    expected_pks = [item["source_pk"] for item in contributions]
    if derivation.get("contributor_pks") != expected_pks:
        errors.append("derived contributor_pks 与贡献查询重放不一致")
    if derivation.get("contribution_count") != len(contributions):
        errors.append("derived contribution_count 不一致")
    if field in {"household_cnt", "subject_cnt"}:
        try:
            if source_row[field] is None:
                raise ValueError("NULL")
            expected_count = int(source_row[field])
        except (TypeError, ValueError):
            errors.append("derived dim_geo 源观测值不是有效计数")
            return errors
        if derivation.get("expected_count") != expected_count:
            errors.append("derived expected_count 与 dim_geo 源观测值不一致")
        if len(contributions) != expected_count:
            errors.append(f"derived 聚合计数不一致：{len(contributions)} != {expected_count}")
        try:
            if payload.get("source_value") is None:
                raise ValueError("NULL")
            observed_count = Decimal(str(payload.get("source_value")))
            if observed_count != Decimal(expected_count):
                errors.append("derived source_value 与贡献计数不一致")
        except Exception:
            errors.append("derived source_value 不是有效计数")
            observed_count = None
        derivation_kind = derivation.get("derivation_kind")
        if not contributions and expected_count == 0:
            if derivation_kind != "zero_contributor_count":
                errors.append("零贡献零值必须使用 zero_contributor_count")
            if payload.get("evidence_kind") != "derived" or payload.get("match_method") != "derived":
                errors.append("zero_contributor_count evidence_kind/match_method 必须为 derived")
            if observed_count != 0:
                errors.append("zero_contributor_count 观测值必须为 0")
            if derivation.get("expected_count") != 0:
                errors.append("zero_contributor_count expected_count 必须为 0")
            for key in ("file_id", "cell_id", "document_id", "source_doc_id"):
                if payload.get(key) is not None:
                    errors.append(f"zero_contributor_count 不得伪造 {key}")
        elif derivation_kind == "zero_contributor_count":
            errors.append("zero_contributor_count 的实际贡献数或源观测值非 0")
        elif derivation_kind != "contributor_count":
            errors.append("非零贡献计数的 derivation_kind 必须为 contributor_count")
    return errors


def _validate_household_derived_payload(conn: sqlite3.Connection, source_row: Any,
                                        payload: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    field = payload.get("source_field")
    if payload.get("source_table") != "dim_household":
        errors.append("农户派生 source_table 必须为 dim_household")
    if payload.get("source_pk") != str(source_row["id"]):
        errors.append("农户派生 source_pk 与回查源行不一致")
    if field not in {"total_area", "total_yield"} or field not in source_row.keys():
        errors.append("农户派生 source_field 不在 dim_household 源行")
        return errors
    if str(payload.get("file_id")) != str(source_row["file_id"]):
        errors.append("农户派生 file_id 与回查源行不一致")
    try:
        source_value = Decimal(str(payload.get("source_value")))
        if source_value != Decimal(str(source_row[field])):
            errors.append("农户派生 source_value 与回查源行不一致")
    except Exception:
        errors.append("农户源总计不是有效数值")
        return errors
    expected = household_derivation(conn, dict(source_row), field)
    derivation = payload.get("derivation") or {}
    for key in ("query", "params", "queries", "contributions", "contributor_pks",
                "contribution_count", "value_sum", "rounded_sum_2dp",
                "rounded_sum_2dp_half_up", "rounding", "rounding_half_up",
                "source_field", "derivation_kind"):
        if derivation.get(key) != expected.get(key):
            errors.append(f"农户派生 {key} 与源行重新生成结果不一致")
    total = Decimal(expected["value_sum"])
    exact = source_value == total
    rounded = ((derivation.get("applied_rounding") == derivation.get("rounding") and
                source_value == Decimal(expected["rounded_sum_2dp"])) or
               (derivation.get("applied_rounding") == derivation.get("rounding_half_up") and
                source_value == Decimal(expected["rounded_sum_2dp_half_up"])))
    if not exact and not rounded:
        errors.append("农户源总计与作物明细求和及声明舍入均不一致")
    return errors


def _verify_expected_relationships(sqlite_conn: sqlite3.Connection, pg: Any,
                                   report: VerificationReport, counts: dict[str, int]) -> None:
    """从源字段独立构造关系规格；TEMP 表仅在 verify 会话存在。"""
    import hashlib
    relation_types = {"derivedFrom": "lyg-agri:derivedFrom", "locatedIn": "lyg:located_in",
                      "aboutCommodity": "lyg:about_commodity", "monitoredBy": "lyg-agri:monitoredBy",
                      "belongsTo": "lyg-agri:belongsTo", "reportedBy": "lyg-agri:reportedBy"}
    with pg.cursor() as cur:
        cur.execute("""CREATE TEMP TABLE IF NOT EXISTS lyg13_expected_rel (
            id TEXT,source_id TEXT,target_id TEXT,rel_type TEXT,source_table TEXT,source_pk TEXT
        ) ON COMMIT DROP""")
        cur.execute("TRUNCATE lyg13_expected_rel")
    registered_files = {int(row[0]) for row in sqlite_conn.execute("SELECT id FROM dim_file")}
    enterprise_names = {str(row["name"]).strip(): int(row["id"]) for row in sqlite_conn.execute(
        "SELECT id,name FROM dim_pesticide_enterprise ORDER BY id") if row["name"] and str(row["name"]).strip()}
    station_seen: set[str] = set()
    expected_by_table: Counter[str] = Counter()
    expected_by_type: Counter[str] = Counter()
    pending: list[dict[str, Any]] = []

    def flush() -> None:
        if pending:
            with pg.cursor() as cur:
                cur.executemany("""INSERT INTO lyg13_expected_rel
                    VALUES (%(id)s,%(source_id)s,%(target_id)s,%(rel_type)s,%(source_table)s,%(source_pk)s)""",
                    pending)
            pending.clear()

    def text(value: Any) -> str:
        return "" if value is None else str(value).strip()

    for table in TABLE_SPECS:
        if table in {"dim_file", "dim_geo"}:
            continue
        order = "CAST(file_id AS INTEGER),id" if table.startswith("fact_") and table not in {
            "fact_density", "fact_fertilizer_reg", "fact_pesticide_monthly", "fact_pesticide_store"} else "id"
        for row in sqlite_conn.execute(f'SELECT * FROM "{table}" ORDER BY {order}'):
            row = dict(row)
            source = record_id(table, row["id"])
            source_pk = str(row["id"])

            def add(source_id: str, target_id: str, name: str) -> None:
                rel_type = relation_types[name]
                digest = hashlib.sha256(f"{source_id}|{rel_type}|{target_id}".encode("utf-8")).hexdigest()[:32]
                pending.append({"id": f"lyg-data:agri/relationship/{digest}", "source_id": source_id,
                                "target_id": target_id, "rel_type": rel_type,
                                "source_table": table, "source_pk": source_pk})
                expected_by_table[table] += 1
                expected_by_type[rel_type] += 1
                if len(pending) >= 2000:
                    flush()

            if row.get("file_id") is not None:
                file_text = text(row.get("file_id"))
                if not file_text.lstrip("+-").isdigit() or int(file_text) not in registered_files:
                    raise ValueError(f"{table}/{source_pk} file_id 未登记")
                add(source, document_id(int(file_text)), "derivedFrom")
            county, town, village = row.get("county"), row.get("town"), row.get("village")
            if not any(text(value) for value in (county, town, village)):
                region_text = text(row.get("region"))
                invalid_regions = {"合计", "总计", "总 数", "总数", "全市", "本期", "上期", "—", "-", "其他"}
                import re
                county = row.get("region") if region_text and region_text not in invalid_regions and not re.fullmatch(
                    r"\d{1,2}(上|下)", region_text) else None
            region_target = None
            if any(text(value) for value in (county, town, village)):
                level = "village" if text(village) else "town" if text(town) else "county"
                region_target = region_id(level, county, town, village)
                add(source, region_target, "locatedIn")
            crop = row.get("crop") or row.get("crop_type")
            crop_text = text(crop)
            if crop_text and crop_text not in {"合计", "总计", "总 数", "总数", "本期", "上期", "—", "-"} \
                    and "合计" not in crop_text and "大棚" not in crop_text:
                add(source, commodity_id(crop_text), "aboutCommodity")
            for parent_field, parent_table in (("subject_id", "dim_subject"),
                                               ("household_id", "dim_household"),
                                               ("grower_id", "dim_big_grower")):
                if row.get(parent_field) is not None:
                    add(source, record_id(parent_table, row[parent_field]), "belongsTo")
            if table == "fact_pesticide_monthly" and text(row.get("enterprise")) in enterprise_names:
                add(source, record_id("dim_pesticide_enterprise", enterprise_names[text(row.get("enterprise"))]),
                    "reportedBy")
            if table == "fact_soil_moisture" and text(row.get("station_code")):
                station = f"lyg-data:agri/station/{quote(text(row.get('station_code')), safe='')}"
                add(source, station, "monitoredBy")
                if region_target and row.get("station_code") not in station_seen:
                    add(station, region_target, "locatedIn")
                    station_seen.add(row.get("station_code"))
        flush()
    with pg.cursor() as cur:
        cur.execute("""DELETE FROM lyg13_expected_rel e
                       WHERE EXISTS (SELECT 1 FROM entities q
                                     WHERE q.id IN (e.source_id,e.target_id) AND q.trust_tier='quarantine')
                          OR e.source_id IN (SELECT rq.payload->>'target_id' FROM review_queue rq
                                     WHERE rq.id LIKE 'lyg13-quarantine:%' AND rq.status='pending'
                                       AND rq.payload->>'target_kind'='observation')
                          OR e.target_id IN (SELECT rq.payload->>'target_id' FROM review_queue rq
                                     WHERE rq.id LIKE 'lyg13-quarantine:%' AND rq.status='pending'
                                       AND rq.payload->>'target_kind'='observation')""")
        expected_by_table = Counter({row["source_table"]: int(row["n"]) for row in cur.execute(
            "SELECT source_table,count(*) AS n FROM lyg13_expected_rel GROUP BY source_table")})
        expected_by_type = Counter({row["rel_type"]: int(row["n"]) for row in cur.execute(
            "SELECT rel_type,count(*) AS n FROM lyg13_expected_rel GROUP BY rel_type")})
        mismatch = cur.execute(f"""
            WITH actual AS (
                SELECT id,source_id,target_id,rel_type,properties->>'source_table' AS source_table,
                       properties->>'source_pk' AS source_pk FROM relationships
                WHERE {accepted_relationship_scope()}
            ), differences AS (
                SELECT e.id AS expected_id,a.id AS actual_id,e.source_table,e.source_pk
                FROM lyg13_expected_rel e FULL OUTER JOIN actual a
                  ON a.id=e.id AND a.source_id=e.source_id AND a.target_id=e.target_id
                 AND a.rel_type=e.rel_type AND a.source_table=e.source_table AND a.source_pk=e.source_pk
                WHERE e.id IS NULL OR a.id IS NULL
            ) SELECT count(*) FILTER (WHERE actual_id IS NULL) AS missing,
                     count(*) FILTER (WHERE expected_id IS NULL) AS extra FROM differences
        """).fetchone()
        missing, extra = int(mismatch["missing"]), int(mismatch["extra"])
        counts["relationships_expected"] = sum(expected_by_table.values())
        counts["relationships_independent_missing"] = missing
        counts["relationships_independent_extra"] = extra
        report.compare("relationships:independent_id_endpoints_types", 0, missing + extra)
        details = cur.execute(f"""
            WITH actual AS (
                SELECT id,source_id,target_id,rel_type,properties->>'source_table' AS source_table,
                       properties->>'source_pk' AS source_pk FROM relationships
                WHERE {accepted_relationship_scope()}
            ) SELECT e.id AS expected_id,a.id AS actual_id,e.source_id AS expected_source,
                     a.source_id AS actual_source,e.target_id AS expected_target,a.target_id AS actual_target,
                     e.rel_type AS expected_type,a.rel_type AS actual_type
              FROM lyg13_expected_rel e FULL OUTER JOIN actual a
                ON a.id=e.id AND a.source_id=e.source_id AND a.target_id=e.target_id
               AND a.rel_type=e.rel_type AND a.source_table=e.source_table AND a.source_pk=e.source_pk
              WHERE e.id IS NULL OR a.id IS NULL LIMIT 100
        """).fetchall()
        if details:
            report.checks.append({"scope": "relationships:independent_details",
                                  "items": [dict(row) for row in details]})
        actual_table = {row["source_table"]: int(row["n"]) for row in cur.execute(f"""
            SELECT properties->>'source_table' AS source_table,count(*) AS n FROM relationships
            WHERE {accepted_relationship_scope()} GROUP BY 1""") if row["source_table"] is not None}
        for table in sorted(set(expected_by_table) | set(actual_table)):
            counts[f"relationship_expected.{table}"] = int(expected_by_table[table])
            counts[f"relationship_actual.{table}"] = int(actual_table.get(table, 0))
            report.compare(f"relationships:table:{table}", expected_by_table[table], actual_table.get(table, 0))
        actual_type = {row["rel_type"]: int(row["n"]) for row in cur.execute(f"""
            SELECT rel_type,count(*) AS n FROM relationships
            WHERE {accepted_relationship_scope()} GROUP BY 1""")}
        for rel_type in sorted(set(expected_by_type) | set(actual_type)):
            counts[f"relationship_expected_type.{rel_type}"] = int(expected_by_type[rel_type])
            counts[f"relationship_actual_type.{rel_type}"] = int(actual_type.get(rel_type, 0))
            report.compare(f"relationships:type:{rel_type}", expected_by_type[rel_type],
                           actual_type.get(rel_type, 0))


def _canonical_agri_labels(labels: list[str]) -> list[str]:
    return sorted(set(labels) & (_agri_labels() | {"Entity"}))


def _pg_graph_digests(dsn: str) -> dict[str, str]:
    import hashlib
    node_digest = hashlib.sha256()
    relationship_digest = hashlib.sha256()
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor(name="verify_agri_node_digest") as cur:
            cur.itersize = 2000
            cur.execute(f"""SELECT id,entity_type FROM entities
                           WHERE {accepted_entity_scope()}
                           ORDER BY id""")
            for row in cur:
                line = json.dumps([row["id"], row["entity_type"],
                                   _canonical_agri_labels(["Entity", neo4j_label(row["entity_type"])])],
                                  ensure_ascii=False, separators=(",", ":"))
                node_digest.update(line.encode("utf-8") + b"\n")
        with conn.cursor(name="verify_agri_rel_digest") as cur:
            cur.itersize = 2000
            cur.execute(f"""SELECT id,source_id,target_id,rel_type FROM relationships
                           WHERE {accepted_relationship_scope()}
                           ORDER BY id""")
            for row in cur:
                line = json.dumps([row["id"], neo4j_rel_type(row["rel_type"]),
                                   row["source_id"], row["target_id"]],
                                  ensure_ascii=False, separators=(",", ":"))
                relationship_digest.update(line.encode("utf-8") + b"\n")
    return {"nodes": node_digest.hexdigest(), "relationships": relationship_digest.hexdigest()}


def _compare_import_baseline(report: VerificationReport, counts: dict[str, int],
                             baseline: dict[str, Any] | None, current_fingerprint: str) -> None:
    if not baseline or not isinstance(baseline, dict):
        report.differences.append({"scope": "baseline:required", "message": "缺少可读 import baseline"})
        report.checks.append({"scope": "baseline:required", "ok": False})
        return
    proof = baseline.get("idempotency_proof")
    if not isinstance(proof, dict):
        report.differences.append({"scope": "baseline:idempotency_proof", "message": "缺少双轮幂等证明"})
        return
    report.checks.append({"scope": "baseline:idempotency_proof",
                          "previous_generated_at": proof.get("previous_generated_at"),
                          "matched": proof.get("matched"), "differences": proof.get("differences")})
    proof_errors = []
    if proof.get("matched") is not True:
        proof_errors.append("matched 必须为 true，首轮导入不能通过")
    if proof.get("differences") != []:
        proof_errors.append("双轮完整计数比较 differences 必须为空")
    if not proof.get("previous_generated_at") or proof.get(
            "previous_generated_at") == baseline.get("generated_at"):
        proof_errors.append("previous_generated_at 缺失或未指向不同的前次 baseline")
    if proof.get("source_fingerprint") != current_fingerprint:
        proof_errors.append("proof 源指纹与当前源库不一致")
    if proof.get("previous_source_fingerprint") != current_fingerprint:
        proof_errors.append("前次 baseline 源指纹不一致")
    compared_keys = proof.get("compared_keys")
    if not isinstance(compared_keys, list) or len(compared_keys) != len(expected_baseline_count_keys()) or set(
            compared_keys) != expected_baseline_count_keys():
        proof_errors.append("compared_keys 不是完整基线键集合")
    if proof_errors:
        report.differences.append({"scope": "baseline:idempotency_proof", "errors": proof_errors})
        return
    report.compare("baseline:activity", ACTIVITY_ID, baseline.get("activity_id"))
    report.compare("baseline:rule_version", RULE_VERSION, baseline.get("rule_version"))
    report.compare("baseline:source_fingerprint", current_fingerprint, baseline.get("source_fingerprint"))
    baseline_counts = baseline.get("counts") or {}
    expected_keys = expected_baseline_count_keys()
    missing = expected_keys - set(baseline_counts)
    extra = set(baseline_counts) - expected_keys
    report.compare("baseline:complete_count_key_set", 0, len(missing) + len(extra))
    if missing or extra:
        report.checks.append({"scope": "baseline:count_key_set", "missing": sorted(missing),
                              "extra": sorted(extra)})
    for key in sorted(expected_keys | set(counts)):
        if key not in baseline_counts:
            continue
        if key not in counts:
            report.differences.append({"scope": f"baseline:{key}", "message": "verify 缺少计数键"})
            continue
        report.compare(f"baseline:{key}", baseline_counts[key], counts[key])


def verify(db_path: Path, dsn: str, neo4j_uri: str, neo4j_user: str, neo4j_password: str,
           previous: dict[str, Any] | None = None,
           baseline: dict[str, Any] | None = None) -> tuple[VerificationReport, dict[str, int],
                                                             list[dict[str, Any]]]:
    report = VerificationReport()
    counts: dict[str, int] = {key: 0 for key in expected_baseline_count_keys()}
    samples: list[dict[str, Any]] = []
    source_fingerprint_before = source_database_fingerprint(db_path)
    read_only_uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    sqlite_conn = sqlite3.connect(read_only_uri, uri=True)
    sqlite_conn.row_factory = sqlite3.Row
    try:
        with psycopg.connect(dsn, row_factory=dict_row) as pg:
            with pg.cursor() as cur:
                unmatched_records = [dict(row) for row in cur.execute("""
                    SELECT p.entity_id,p.output_raw,
                           CASE WHEN p.output_raw::jsonb->>'evidence_stage'='entity'
                                THEN e.entity_type ELSE 'observation' END AS expected_entity_type
                    FROM prov_records p
                    LEFT JOIN entities e ON e.id=p.entity_id
                      AND p.output_raw::jsonb->>'evidence_stage'='entity'
                    WHERE p.activity_id=%s AND p.rule_version=%s
                      AND coalesce(p.output_raw::jsonb->>'unmatched_reason','')<>''
                    ORDER BY p.entity_id
                """, (ACTIVITY_ID, RULE_VERSION)).fetchall()]
                review_rows = [dict(row) for row in cur.execute("""
                    SELECT id,entity_type,payload,reason,status FROM review_queue
                    WHERE id LIKE 'lyg13-quarantine:%' ORDER BY id
                """).fetchall()]
                registry_errors = _validate_quarantine_registry(unmatched_records, review_rows)
                for error in registry_errors[:100]:
                    report.differences.append({"kind": "quarantine_registry", "error": error})
                pending_review_ids = {row["id"] for row in review_rows if row["status"] == "pending"}
                registered_records = []
                quarantine_details = []
                for record in unmatched_records:
                    payload = json.loads(record["output_raw"])
                    kind = payload.get("evidence_stage")
                    review_id = quarantine_review_id(kind, record["entity_id"])
                    registered = review_id in pending_review_ids
                    if registered:
                        registered_records.append(record)
                    quarantine_details.append({
                        "review_id": review_id, "target_id": record["entity_id"], "target_kind": kind,
                        "registered_pending": registered, "source_table": payload.get("source_table"),
                        "source_pk": payload.get("source_pk"), "source_field": payload.get("source_field"),
                        "source_value": payload.get("source_value"),
                        "unmatched_reason": payload.get("unmatched_reason")})
                report.quarantine_details = quarantine_details
                counts["quarantined_provenance"] = len(registered_records)
                counts["unquarantined_unmatched"] = len(unmatched_records) - len(registered_records)
                for kind in ("entity", "observation"):
                    targets = {record["entity_id"] for record in registered_records
                               if json.loads(record["output_raw"]).get("evidence_stage") == kind}
                    counts["quarantined_entities" if kind == "entity" else "quarantined_observations"] = len(targets)
                for record in registered_records:
                    payload = json.loads(record["output_raw"])
                    counts[f"quarantine.{payload['source_table']}.{payload['evidence_stage']}"] = counts.get(
                        f"quarantine.{payload['source_table']}.{payload['evidence_stage']}", 0) + 1
                report.compare("quarantine:unquarantined_unmatched", 0, counts["unquarantined_unmatched"])
                report.compare("quarantine:provenance_target_coverage", counts["quarantined_provenance"],
                               counts["quarantined_entities"] + counts["quarantined_observations"])
                report.checks.append({"scope": "quarantine:coverage",
                    "provenance": len(unmatched_records),
                    "unique_entity_targets": counts["quarantined_entities"],
                    "unique_observation_targets": counts["quarantined_observations"],
                    "note": "provenance 按行计；entity/observation 按 target_id 去重"})
                quarantined_entity_ids = {record["entity_id"] for record in registered_records
                    if json.loads(record["output_raw"])["evidence_stage"] == "entity"}
                quarantined_observation_ids = {record["entity_id"] for record in registered_records
                    if json.loads(record["output_raw"])["evidence_stage"] == "observation"}
                quarantined_values: dict[tuple[str, str], list[Decimal]] = {}
                for record in registered_records:
                    payload = json.loads(record["output_raw"])
                    if payload["evidence_stage"] == "observation":
                        quarantined_values.setdefault((payload["source_table"], payload["source_field"]), []).append(
                            Decimal(str(payload["source_value"])))
                for table, entity_type in TABLE_SPECS.items():
                    source_count = int(sqlite_conn.execute(
                        f'SELECT count(*) FROM "{table}"').fetchone()[0])
                    cur.execute("""SELECT count(*) AS n FROM entities
                                   WHERE entity_type=%s AND properties->>'agri_source'='lyg13'
                                     AND properties->>'source_table'=%s""", (entity_type, table))
                    actual_count = int(cur.fetchone()["n"])
                    counts[f"source.{table}"] = source_count
                    counts[f"pg_entities.{table}"] = actual_count
                    report.compare(f"entities:{table}", source_count, actual_count)
                    cur.execute("""SELECT count(*) AS n FROM entities
                                   WHERE entity_type=%s AND properties->>'agri_source'='lyg13'
                                     AND properties->>'source_table'=%s AND trust_tier<>'quarantine'""",
                                (entity_type, table))
                    accepted_count = int(cur.fetchone()["n"])
                    quarantined_count = counts[f"quarantine.{table}.entity"]
                    counts[f"accepted_entities.{table}"] = accepted_count
                    report.compare(f"accepted_entities:{table}", source_count - quarantined_count,
                                   accepted_count)
                    report.compare(f"coverage:entities:{table}", source_count,
                                   accepted_count + quarantined_count)

                    if table != "dim_file":
                        cur.execute("""SELECT count(*) AS n FROM prov_records p
                                       JOIN entities e ON e.id=p.entity_id
                                       WHERE p.activity_id=%s AND p.rule_version=%s
                                         AND e.entity_type=%s
                                         AND e.properties->>'source_table'=%s""",
                                    (ACTIVITY_ID, RULE_VERSION, entity_type, table))
                        entity_prov = int(cur.fetchone()["n"])
                        counts[f"prov_entities.{table}"] = entity_prov
                        report.compare(f"entity_prov:{table}", source_count, entity_prov)

                    expected_file_rows = (0 if table in {"dim_file", "dim_geo"} else int(
                        sqlite_conn.execute(f'SELECT count(file_id) FROM "{table}"').fetchone()[0]))
                    if table not in {"dim_file", "dim_geo"}:
                        cur.execute("""SELECT count(*) AS n FROM relationships r
                                       JOIN entities e ON e.id=r.source_id
                                       WHERE r.rel_type='lyg-agri:derivedFrom'
                                         AND e.entity_type=%s
                                         AND e.properties->>'source_table'=%s""",
                                    (entity_type, table))
                        actual_derived = int(cur.fetchone()["n"])
                        counts[f"derivedFrom.{table}"] = actual_derived
                        report.compare(f"derivedFrom:{table}", expected_file_rows, actual_derived)

                    for field in NUMERIC_FIELDS.get(table, {}):
                        expected_obs = int(sqlite_conn.execute(
                            f'SELECT count("{field}") FROM "{table}"').fetchone()[0])
                        caliber = f"粮油处13项数据/{table}/{field}"
                        cur.execute("SELECT count(*) AS n, coalesce(sum(value),0) AS total "
                                    "FROM observations WHERE caliber=%s", (caliber,))
                        row = cur.fetchone()
                        actual_obs = int(row["n"])
                        counts[f"observations.{table}.{field}"] = actual_obs
                        report.compare(f"observations:{table}.{field}", expected_obs, actual_obs)
                        expected_sum = _sqlite_decimal_sum(sqlite_conn, table, field)
                        report.compare_sum(f"observations:{table}", field, expected_sum, row["total"])
                        cur.execute("""SELECT count(*) AS n FROM prov_records p
                                       JOIN observations o ON o.id=p.entity_id
                                       WHERE p.activity_id=%s AND p.rule_version=%s
                                         AND o.caliber=%s""", (ACTIVITY_ID, RULE_VERSION, caliber))
                        obs_prov = int(cur.fetchone()["n"])
                        counts[f"prov_observations.{table}.{field}"] = obs_prov
                        report.compare(f"observation_prov:{table}.{field}", expected_obs, obs_prov)
                        cur.execute("""SELECT count(*) AS n,coalesce(sum(o.value),0) AS total
                                       FROM observations o WHERE o.caliber=%s
                                         AND o.id NOT IN (SELECT rq.payload->>'target_id' FROM review_queue rq
                                           WHERE rq.id LIKE 'lyg13-quarantine:%%' AND rq.status='pending'
                                             AND rq.payload->>'target_kind'='observation')""", (caliber,))
                        accepted_row = cur.fetchone()
                        accepted_obs = int(accepted_row["n"])
                        excluded_values = quarantined_values.get((table, field), [])
                        counts[f"accepted_observations.{table}.{field}"] = accepted_obs
                        report.compare(f"accepted_observations:{table}.{field}",
                                       expected_obs - len(excluded_values), accepted_obs)
                        accepted_sum = expected_sum - sum(excluded_values, Decimal(0))
                        report.compare_sum(f"accepted_observations:{table}", field,
                                           accepted_sum, accepted_row["total"])
                        report.compare(f"coverage:observations:{table}.{field}", expected_obs,
                                       accepted_obs + len(excluded_values))
                        cur.execute("""SELECT count(*) AS n FROM prov_records p
                                       JOIN observations o ON o.id=p.entity_id
                                       WHERE p.activity_id=%s AND p.rule_version=%s AND o.caliber=%s
                                         AND o.id NOT IN (SELECT rq.payload->>'target_id' FROM review_queue rq
                                           WHERE rq.id LIKE 'lyg13-quarantine:%%' AND rq.status='pending'
                                             AND rq.payload->>'target_kind'='observation')""",
                                    (ACTIVITY_ID, RULE_VERSION, caliber))
                        accepted_obs_prov = int(cur.fetchone()["n"])
                        report.compare(f"accepted_observation_prov:{table}.{field}",
                                       expected_obs - len(excluded_values), accepted_obs_prov)

                cur.execute("""SELECT count(*) AS n FROM documents
                               WHERE id LIKE 'lyg-data:agri/document/%'
                                 AND properties->>'agri_source'='lyg13'""")
                counts["documents"] = int(cur.fetchone()["n"])
                report.compare("documents:dim_file", counts["source.dim_file"], counts["documents"])
                for name, sql in (
                    ("entities", "SELECT count(*) AS n FROM entities WHERE properties->>'agri_source'='lyg13'"),
                    ("relationships", "SELECT count(*) AS n FROM relationships WHERE properties->>'agri_source'='lyg13'"),
                    ("observations", "SELECT count(*) AS n FROM observations WHERE caliber LIKE '粮油处13项数据/%'"),
                    ("prov_records", "SELECT count(*) AS n FROM prov_records WHERE activity_id=%s AND rule_version=%s"),
                ):
                    cur.execute(sql, (ACTIVITY_ID, RULE_VERSION) if name == "prov_records" else None)
                    counts[name] = int(cur.fetchone()["n"])

                cur.execute(f"SELECT count(*) AS n FROM entities WHERE {accepted_entity_scope()}")
                counts["accepted_entities"] = int(cur.fetchone()["n"])
                cur.execute(f"SELECT count(*) AS n FROM relationships WHERE {accepted_relationship_scope()}")
                counts["accepted_relationships"] = int(cur.fetchone()["n"])
                cur.execute("""SELECT count(*) AS n FROM observations o
                               WHERE o.caliber LIKE '粮油处13项数据/%'
                                 AND o.id NOT IN (SELECT rq.payload->>'target_id' FROM review_queue rq
                                   WHERE rq.id LIKE 'lyg13-quarantine:%' AND rq.status='pending'
                                     AND rq.payload->>'target_kind'='observation')""")
                counts["accepted_observations"] = int(cur.fetchone()["n"])
                report.compare("coverage:accepted_plus_quarantined_entities", counts["entities"],
                               counts["accepted_entities"] + counts["quarantined_entities"])
                report.compare("coverage:accepted_plus_quarantined_observations", counts["observations"],
                               counts["accepted_observations"] + counts["quarantined_observations"])
                actual_quarantined_entity_ids = {row["id"] for row in cur.execute("""
                    SELECT id FROM entities WHERE properties->>'agri_source'='lyg13'
                      AND trust_tier='quarantine' ORDER BY id""").fetchall()}
                report.compare("quarantine:entity_trust_tier_ids", sorted(quarantined_entity_ids),
                               sorted(actual_quarantined_entity_ids))
                non_bronze = int(cur.execute("""SELECT count(*) AS n FROM entities
                    WHERE properties->>'agri_source'='lyg13' AND trust_tier<>'quarantine'
                      AND trust_tier<>'bronze'""").fetchone()["n"])
                report.compare("quarantine:accepted_entities_remain_bronze", 0, non_bronze)

                _verify_expected_relationships(sqlite_conn, pg, report, counts)

                cur.execute("""
                    SELECT output_raw::jsonb->>'source_table' AS source_table,
                           output_raw::jsonb->>'evidence_stage' AS stage,
                           count(*) AS n,
                           count(DISTINCT output_raw::jsonb->>'unmatched_reason') AS reason_count,
                           min(output_raw::jsonb->>'unmatched_reason') AS reason
                    FROM prov_records
                    WHERE activity_id=%s AND rule_version=%s
                      AND coalesce(output_raw::jsonb->>'unmatched_reason','')<>''
                    GROUP BY 1,2 ORDER BY 1,2
                """, (ACTIVITY_ID, RULE_VERSION))
                for row in cur.fetchall():
                    scope = f"{row['source_table']}:{row['stage']}"
                    counts[f"unmatched.{row['source_table']}.{row['stage']}"] = int(row["n"])
                    report.checks.append({"scope": f"quarantine:evidence:{scope}", "count": int(row["n"]),
                                          "reason": f"{row['reason']}；不同原因数={row['reason_count']}"})
                cur.execute("""
                    SELECT entity_id, output_raw FROM prov_records
                    WHERE activity_id=%s AND rule_version=%s
                      AND coalesce(output_raw::jsonb->>'unmatched_reason','')<>''
                    ORDER BY entity_id LIMIT 100
                """, (ACTIVITY_ID, RULE_VERSION))
                unmatched_details = [{"entity_id": row["entity_id"],
                                      **json.loads(row["output_raw"])} for row in cur.fetchall()]
                counts["unmatched.total"] = sum(
                    value for key, value in counts.items() if key.startswith("unmatched."))
                cur.execute("""
                    SELECT coalesce(output_raw::jsonb->>'match_method','unmatched') AS method,
                           count(*) AS n FROM prov_records
                    WHERE activity_id=%s AND rule_version=%s GROUP BY 1 ORDER BY 1
                """, (ACTIVITY_ID, RULE_VERSION))
                for row in cur.fetchall():
                    counts[f"evidence.{row['method']}"] = int(row["n"])

                cur.execute("""
                    SELECT entity_id,source_doc_id,output_raw FROM prov_records
                    WHERE activity_id=%s AND rule_version=%s
                      AND output_raw::jsonb->>'match_method'='derived' ORDER BY entity_id
                """, (ACTIVITY_ID, RULE_VERSION))
                derived_rows = cur.fetchall()
                derived_source_rows = {
                    table: {str(row["id"]): row for row in sqlite_conn.execute(f'SELECT * FROM "{table}"')}
                    for table in ("dim_geo", "dim_household")
                }
                derived_validated = 0
                derived_zero = 0
                for item in derived_rows:
                    payload = json.loads(item["output_raw"])
                    table = payload.get("source_table")
                    source_row = derived_source_rows.get(table, {}).get(payload.get("source_pk"))
                    if source_row is None:
                        errors = [f"derived source_pk 无法回查 {table}"]
                    elif table == "dim_geo":
                        errors = _validate_derived_payload(sqlite_conn, source_row, payload)
                    elif table == "dim_household":
                        errors = _validate_household_derived_payload(sqlite_conn, source_row, payload)
                    else:
                        errors = [f"未知 derived 源表：{table}"]
                    if (payload.get("derivation") or {}).get("derivation_kind") == "zero_contributor_count":
                        derived_zero += 1
                        if item["source_doc_id"] is not None:
                            errors.append("zero_contributor_count 不得关联 document")
                    if errors:
                        report.differences.append({"kind": "derived", "scope": item["entity_id"],
                                                   "errors": errors})
                    derived_validated += 1
                counts["derived_validated"] = derived_validated
                counts["derived_zero"] = derived_zero
                report.compare("derived:full_validation", counts.get("evidence.derived", 0),
                               derived_validated)

                forbidden_anchor_rows = cur.execute("""
                    SELECT entity_id FROM prov_records
                    WHERE activity_id=%s AND rule_version=%s
                      AND output_raw::jsonb->>'match_method'='record_anchor'
                      AND output_raw::jsonb->>'evidence_stage'='observation'
                      AND NULLIF(BTRIM(output_raw::jsonb->>'source_value'),'') IS NOT NULL
                """, (ACTIVITY_ID, RULE_VERSION)).fetchall()
                counts["forbidden_nonempty_observation_anchor"] = len(forbidden_anchor_rows)
                report.compare("policy:record_anchor_only_entity_or_empty", 0,
                               len(forbidden_anchor_rows))
                if forbidden_anchor_rows:
                    report.checks.append({"scope": "policy:forbidden_observation_anchors",
                                          "entity_ids": [row["entity_id"] for row in forbidden_anchor_rows[:100]]})

                ordered_rows = cur.execute("""
                    SELECT id,output_raw FROM prov_records
                    WHERE activity_id=%s AND rule_version=%s
                      AND output_raw::jsonb->>'match_method'='ordered_bijection' ORDER BY id
                """, (ACTIVITY_ID, RULE_VERSION)).fetchall()
                ordered_ids = {int(row["id"]) for row in ordered_rows}
                ordered_tables = sorted({json.loads(row["output_raw"])["source_table"]
                                         for row in ordered_rows})
                global_rows = cur.execute("""
                    SELECT id,output_raw FROM prov_records
                    WHERE activity_id=%s AND rule_version=%s
                      AND (output_raw::jsonb->>'match_method' IN ('direct_value','ordered_bijection')
                           OR output_raw::jsonb->'global_proof' IS NOT NULL)
                      AND output_raw::jsonb->>'source_table'=ANY(%s) ORDER BY id
                """, (ACTIVITY_ID, RULE_VERSION, ordered_tables)).fetchall()
                ordered_records = [{"id": row["id"], "payload": json.loads(row["output_raw"])}
                                   for row in global_rows]
                global_findings = _audit_global_order_payloads(ordered_records)
                replay_cache: dict[str, Any] = {}
                replay_findings = []
                for record in ordered_records:
                    if int(record["id"]) not in ordered_ids:
                        continue
                    errors = _validate_ordered_payload(sqlite_conn, record["payload"], replay_cache)
                    if errors:
                        replay_findings.append({"source_pk": record["payload"].get("source_pk"),
                                                "errors": errors})
                counts["ordered_global_validated"] = len(ordered_ids)
                report.compare("ordered:global_and_independent_replay", 0,
                               len(global_findings) + len(replay_findings))
                if global_findings or replay_findings:
                    report.checks.append({"scope": "ordered:global_proof_details",
                                          "findings": (global_findings + replay_findings)[:100]})

                for table, entity_type in TABLE_SPECS.items():
                    if table == "dim_file":
                        continue
                    cur.execute("""SELECT e.id, e.properties->>'source_pk' AS source_pk
                                   FROM entities e JOIN prov_records p ON p.entity_id=e.id
                                     AND p.activity_id=%s AND p.rule_version=%s
                                   WHERE e.entity_type=%s AND e.properties->>'agri_source'='lyg13'
                                     AND e.properties->>'source_table'=%s AND e.trust_tier<>'quarantine'
                                   ORDER BY CASE p.output_raw::jsonb->>'match_method'
                                       WHEN 'ordered_bijection' THEN 0
                                       WHEN 'record_anchor' THEN 1 ELSE 2 END, e.id LIMIT 2""",
                                (ACTIVITY_ID, RULE_VERSION, entity_type, table))
                    for entity in cur.fetchall():
                        sample = {"entity_id": entity["id"], "source_table": table,
                                  "source_pk": entity["source_pk"], "status": "pass",
                                  "errors": []}
                        cur.execute("""SELECT source_doc_id, output_raw FROM prov_records
                                       WHERE entity_id=%s AND activity_id=%s AND rule_version=%s
                                       ORDER BY id LIMIT 1""",
                                    (entity["id"], ACTIVITY_ID, RULE_VERSION))
                        prov = cur.fetchone()
                        if not prov:
                            sample["errors"].append("缺少实体 prov_records")
                            sample["status"] = "fail"
                            samples.append(sample)
                            continue
                        payload = json.loads(prov["output_raw"])
                        sample.update({"cell_id": payload.get("cell_id"),
                                       "document_id": prov["source_doc_id"],
                                       "match_method": payload.get("match_method"),
                                       "ordinal": payload.get("ordinal"),
                                       "candidate_count": payload.get("candidate_count"),
                                       "unmatched_reason": payload.get("unmatched_reason")})
                        source_row = sqlite_conn.execute(
                            f'SELECT * FROM "{table}" WHERE id=?', (entity["source_pk"],)).fetchone()
                        if source_row is None:
                            sample["errors"].append("source_pk 无法回查源表")
                        file_id = payload.get("file_id")
                        if file_id is not None:
                            expected_doc = document_id(file_id)
                            if prov["source_doc_id"] != expected_doc:
                                sample["errors"].append("prov.source_doc_id 与 file_id 不一致")
                            cur.execute("""SELECT d.id, d.sha256, d.raw_path, d.properties,
                                                  e.id AS entity_id
                                           FROM documents d LEFT JOIN entities e ON e.id=d.id
                                            AND e.entity_type='lyg:Document' WHERE d.id=%s""",
                                        (expected_doc,))
                            doc = cur.fetchone()
                            if not doc:
                                sample["errors"].append("文档或文档实体镜像缺失")
                            else:
                                if doc["entity_id"] is None:
                                    sample["errors"].append("文档实体镜像缺失")
                                if doc["raw_path"] != payload.get("rel_path"):
                                    sample["errors"].append("rel_path 与 documents.raw_path 不一致")
                                if str(doc["properties"].get("file_id")) != str(file_id):
                                    sample["errors"].append("documents.file_id 不一致")
                                file_row = sqlite_conn.execute(
                                    "SELECT * FROM dim_file WHERE id=?", (file_id,)).fetchone()
                                if file_row is None:
                                    sample["errors"].append("dim_file 源记录缺失")
                                else:
                                    metadata = document_metadata(dict(file_row))
                                    if doc["sha256"] != metadata["sha256"]:
                                        sample["errors"].append("documents.sha256 合成指纹不一致")
                                    for key in ("fingerprint_algorithm", "content_hash_algorithm",
                                                "source_md5"):
                                        if doc["properties"].get(key) != metadata[key]:
                                            sample["errors"].append(f"documents.{key} 不一致")
                            cur.execute("""SELECT count(*) AS n FROM relationships
                                           WHERE source_id=%s AND target_id=%s
                                             AND rel_type='lyg-agri:derivedFrom'""",
                                        (entity["id"], expected_doc))
                            if int(cur.fetchone()["n"]) != 1:
                                sample["errors"].append("derivedFrom 文档关系缺失或重复")
                        cell_id = payload.get("cell_id")
                        method = payload.get("match_method")
                        if method == "derived":
                            if source_row is not None and table == "dim_geo":
                                sample["errors"].extend(_validate_derived_payload(
                                    sqlite_conn, source_row, payload))
                            elif source_row is not None and table == "dim_household":
                                sample["errors"].extend(_validate_household_derived_payload(
                                    sqlite_conn, source_row, payload))
                            elif source_row is not None:
                                sample["errors"].append(f"未知 derived 源表：{table}")
                        elif cell_id is None:
                            if method == "record_anchor" and (payload.get("anchor") or {}).get("document"):
                                if source_row is not None:
                                    sample["errors"].extend(_validate_anchor_payload(
                                        sqlite_conn, source_row, payload))
                            else:
                                sample["errors"].append("未精确匹配 cell_id：" +
                                                        str(payload.get("unmatched_reason")))
                        else:
                            cell = sqlite_conn.execute("""
                                SELECT c.*, s.sheet_name FROM fact_cell c
                                JOIN dim_sheet s ON s.id=c.sheet_id WHERE c.id=?
                            """, (cell_id,)).fetchone()
                            if not cell:
                                sample["errors"].append("cell_id 不存在")
                            else:
                                if int(cell["file_id"]) != int(file_id):
                                    sample["errors"].append("cell.file_id 不一致")
                                for key in ("sheet_name", "row_idx", "col_idx", "col_label"):
                                    if cell[key] != payload.get(key):
                                        sample["errors"].append(f"cell.{key} 与 prov 不一致")
                            if method == "record_anchor" and source_row is not None:
                                sample["errors"].extend(_validate_anchor_payload(
                                    sqlite_conn, source_row, payload,
                                    check_cell=not bool(payload.get("validation"))))
                                if payload.get("validation"):
                                    sample["errors"].extend(_validate_ordered_payload(sqlite_conn, payload))
                                field = payload.get("source_field")
                                if field and field in source_row.keys():
                                    actual = payload.get("source_value")
                                    pseudo_cell = {"value_num": actual if isinstance(actual, (int, float)) else None,
                                                   "value_text": actual}
                                    if not _same_value(source_row[field], pseudo_cell):
                                        sample["errors"].append("record_anchor 原始字段值与 SQLite 不一致")
                                elif field:
                                    sample["errors"].append("record_anchor 原始字段不在源表")
                            elif method == "ordered_bijection":
                                sample["errors"].extend(_validate_ordered_payload(sqlite_conn, payload))
                            elif method == "direct_value" and source_row is not None:
                                field = payload.get("source_field")
                                if field not in source_row.keys():
                                    sample["errors"].append("prov.source_field 不在源表")
                                else:
                                    sample["errors"].extend(_validate_unique_cell_rule(
                                        sqlite_conn, file_id, cell_id, source_row[field],
                                        payload.get("evidence_rule") or {}))
                            elif method not in {"record_anchor", "ordered_bijection", "direct_value"}:
                                sample["errors"].append(f"未知 match_method：{method}")
                        if sample["errors"]:
                            sample["status"] = "fail"
                            report.differences.append({"kind": "evidence", "scope": entity["id"],
                                                       "errors": sample["errors"]})
                        samples.append(sample)
                report.require_sample_methods(samples)
                report.compare("samples:table_coverage", len(TABLE_SPECS) - 1,
                               len({item["source_table"] for item in samples}))
                if len(samples) < 20:
                    report.differences.append({"kind": "sample_coverage", "scope": "sample_count",
                                               "expected_min": 20, "actual": len(samples)})
                for method in sorted({item.get("match_method") for item in samples}):
                    counts[f"samples.{method}"] = sum(
                        item.get("match_method") == method for item in samples)
                quarantine_samples = []
                unmatched_tables = sorted({json.loads(record["output_raw"])["source_table"]
                                           for record in unmatched_records})
                for table in unmatched_tables:
                    record = next(record for record in unmatched_records
                                  if json.loads(record["output_raw"])["source_table"] == table)
                    payload = json.loads(record["output_raw"])
                    kind = payload["evidence_stage"]
                    review_id = quarantine_review_id(kind, record["entity_id"])
                    review = next((row for row in review_rows if row["id"] == review_id), None)
                    sample = {"review_id": review_id, "target_id": record["entity_id"],
                              "target_kind": kind, "source_table": table, "status": "pass", "errors": []}
                    if review is None:
                        sample["errors"].append("缺少 review_queue 登记")
                    else:
                        review_payload = review["payload"]
                        required = {"target_id", "target_kind", "source_table", "source_pk",
                                    "source_field", "source_value", "unmatched_reason",
                                    "candidate_cell_ids", "output_raw"}
                        if set(review_payload) != required:
                            sample["errors"].append("隔离样本 review payload 键不完整或含未知键")
                        if review_payload.get("output_raw") != payload:
                            sample["errors"].append("隔离样本未保存完整原 output_raw")
                    if kind == "entity":
                        cur.execute("SELECT trust_tier FROM entities WHERE id=%s", (record["entity_id"],))
                        entity_row = cur.fetchone()
                        if not entity_row or entity_row["trust_tier"] != "quarantine":
                            sample["errors"].append("实体未处于 quarantine")
                    else:
                        cur.execute("""SELECT count(*) AS n,coalesce(bool_or(o.is_preliminary),false) AS preliminary
                                       FROM observations o WHERE o.id=%s""", (record["entity_id"],))
                        observation_row = cur.fetchone()
                        if int(observation_row["n"]) != 1:
                            sample["errors"].append("PostgreSQL 原观测未保留")
                        if observation_row["preliminary"]:
                            sample["errors"].append("隔离不得滥用 is_preliminary")
                    if sample["errors"]:
                        sample["status"] = "fail"
                    quarantine_samples.append(sample)
                report.quarantine_samples = quarantine_samples
                counts["samples.quarantine"] = len(quarantine_samples)
                report.compare("quarantine:sample_table_coverage", 4, len(quarantine_samples))
                for sample in quarantine_samples:
                    if sample["errors"]:
                        report.differences.append({"kind": "quarantine_sample",
                                                   "scope": sample["target_id"], "errors": sample["errors"]})
    finally:
        sqlite_conn.close()

    try:
        expected_digests = _pg_graph_digests(dsn)
        import hashlib
        actual_node_digest = hashlib.sha256()
        actual_rel_digest = hashlib.sha256()
        driver = GraphDatabase.driver(neo4j_uri, auth=(neo4j_user, neo4j_password))
        try:
            with driver.session() as session:
                neo_nodes = 0
                result = session.run("""MATCH (n:Entity)
                    WHERE n.source='postgresql' AND n.agri_source='lyg13'
                    RETURN n.id AS id,n.entity_type AS entity_type,labels(n) AS labels ORDER BY n.id""")
                for row in result:
                    actual_labels = _canonical_agri_labels(row["labels"])
                    line = json.dumps([row["id"], row["entity_type"], actual_labels],
                                      ensure_ascii=False, separators=(",", ":"))
                    actual_node_digest.update(line.encode("utf-8") + b"\n")
                    neo_nodes += 1
                neo_rels = 0
                result = session.run("""MATCH (a)-[r]->(b)
                    WHERE r.source='postgresql' AND r.agri_source='lyg13'
                    RETURN r.id AS id,type(r) AS type,a.id AS source_id,b.id AS target_id
                    ORDER BY r.id""")
                for row in result:
                    line = json.dumps([row["id"], row["type"], row["source_id"], row["target_id"]],
                                      ensure_ascii=False, separators=(",", ":"))
                    actual_rel_digest.update(line.encode("utf-8") + b"\n")
                    neo_rels += 1
                quarantine_samples = getattr(report, "quarantine_samples", [])
                quarantined_sample_entity_ids = [sample["target_id"] for sample in quarantine_samples
                                                 if sample["target_kind"] == "entity"]
                quarantined_sample_target_ids = [sample["target_id"] for sample in quarantine_samples]
                node_hits = [row["id"] for row in session.run("""MATCH (n:Entity)
                    WHERE n.source='postgresql' AND n.agri_source='lyg13' AND n.id IN $ids
                    RETURN n.id AS id""", ids=quarantined_sample_entity_ids)]
                relationship_hits = [dict(row) for row in session.run("""MATCH (a)-[r]->(b)
                    WHERE r.source='postgresql' AND r.agri_source='lyg13'
                      AND (a.id IN $ids OR b.id IN $ids)
                    RETURN r.id AS id,a.id AS source_id,b.id AS target_id""",
                    ids=quarantined_sample_target_ids)]
                relationship_hit_targets = {endpoint for row in relationship_hits
                                            for endpoint in (row["source_id"], row["target_id"])}
                report.compare("quarantine:sample_neo4j_nodes_absent", 0, len(node_hits))
                report.compare("quarantine:sample_neo4j_relationships_absent", 0, len(relationship_hits))
                for sample in quarantine_samples:
                    if sample["target_id"] in node_hits:
                        sample["errors"].append("隔离实体仍在默认 Neo4j 节点集合")
                        sample["status"] = "fail"
                    if sample["target_id"] in relationship_hit_targets:
                        sample["errors"].append("隔离目标仍接触默认 Neo4j 关系")
                        sample["status"] = "fail"
                    if sample["errors"] and sample["status"] == "fail":
                        report.differences.append({"kind": "quarantine_sample_neo4j",
                                                   "scope": sample["target_id"], "errors": sample["errors"]})
        finally:
            driver.close()
        counts["neo4j_nodes"] = neo_nodes
        counts["neo4j_relationships"] = neo_rels
        report.compare("neo4j:nodes", counts.get("accepted_entities", 0), neo_nodes)
        report.compare("neo4j:relationships", counts.get("accepted_relationships", 0), neo_rels)
        report.compare("neo4j:node_id_label_digest", expected_digests["nodes"],
                       actual_node_digest.hexdigest())
        report.checks.append({"scope": "neo4j:label_digest_contract",
                              "included": "Entity + all registered agri type labels",
                              "excluded": "non-agri project labels, which sync preserves"})
        report.compare("neo4j:relationship_id_type_endpoint_digest", expected_digests["relationships"],
                       actual_rel_digest.hexdigest())
    except Exception as exc:
        report.differences.append({"kind": "neo4j_error", "scope": neo4j_uri, "error": str(exc)})

    source_fingerprint_after = source_database_fingerprint(db_path)
    source_db_unchanged = source_fingerprint_before == source_fingerprint_after
    report.source_integrity = {"read_only_uri": read_only_uri,
        "fingerprint_before": source_fingerprint_before, "fingerprint_after": source_fingerprint_after,
        "source_db_unchanged": source_db_unchanged}
    report.compare("source_db_unchanged", source_fingerprint_before, source_fingerprint_after)
    _compare_import_baseline(report, counts, baseline, source_fingerprint_before)
    if previous is not None:
        if not isinstance(previous.get("counts"), dict):
            report.differences.append({"scope": "idempotency:previous_counts", "message": "previous 缺少 counts"})
        else:
            previous_counts = previous["counts"]
            key_difference = set(previous_counts) ^ set(counts)
            report.compare("idempotency:complete_count_key_set", 0, len(key_difference))
            if key_difference:
                report.checks.append({"scope": "idempotency:count_key_set",
                                      "keys": sorted(key_difference)})
            for key in sorted(set(previous_counts) | set(counts)):
                if key not in previous_counts or key not in counts:
                    continue
                report.compare(f"idempotency:{key}", previous_counts[key], counts[key])
    report.unmatched_details = unmatched_details
    return report, counts, samples


def main() -> int:
    if str(BASE_DIR) not in sys.path:
        sys.path.insert(0, str(BASE_DIR))
    from lyg_api.config import settings

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path(os.environ.get("LYG_SOURCE_DB", str(DEFAULT_DB))))
    parser.add_argument("--dsn", default=settings.database_url)
    parser.add_argument("--neo4j-uri", default=settings.neo4j_uri)
    parser.add_argument("--report", type=Path,
                        default=Path(r"c:\semantica rice\artifacts\agri-verify.json"))
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    args = parser.parse_args()
    previous = None
    if args.report.is_file():
        try:
            previous = json.loads(args.report.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            previous = None
    baseline = None
    baseline_error = None
    try:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        baseline_error = str(exc)
    report, counts, samples = verify(args.db, args.dsn, args.neo4j_uri,
                                     settings.neo4j_user, settings.neo4j_password, previous, baseline)
    if baseline_error:
        report.differences.append({"scope": "baseline:read", "error": baseline_error})
    status = "BLOCKED" if not report.ok else (
        "PASS_WITH_QUARANTINE" if counts.get("quarantined_provenance", 0) else "PASS")
    result = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "status": status,
        "ok": report.ok,
        "quarantined_provenance": counts.get("quarantined_provenance", 0),
        "quarantined_entities": counts.get("quarantined_entities", 0),
        "quarantined_observations": counts.get("quarantined_observations", 0),
        "unquarantined_unmatched": counts.get("unquarantined_unmatched", 0),
        "source_db_unchanged": getattr(report, "source_integrity", {}).get("source_db_unchanged", False),
        "source_integrity": getattr(report, "source_integrity", {}),
        "accepted": {"entities": counts.get("accepted_entities", 0),
                     "observations": counts.get("accepted_observations", 0),
                     "relationships": counts.get("accepted_relationships", 0),
                     "neo4j_nodes": counts.get("neo4j_nodes", 0),
                     "neo4j_relationships": counts.get("neo4j_relationships", 0)},
        "review_sha256": REVIEW_SHA256,
        "counts": counts,
        "checks": report.checks,
        "differences": report.differences,
        "unmatched": report.unmatched,
        "unmatched_details": getattr(report, "unmatched_details", []),
        "quarantine_details": getattr(report, "quarantine_details", []),
        "quarantine_samples": getattr(report, "quarantine_samples", []),
        "samples": samples,
        "sample_count": len(samples),
        "sample_table_count": len({item["source_table"] for item in samples}),
        "previous_report_used": previous is not None,
        "baseline_used": baseline is not None,
        "baseline_path": str(args.baseline),
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "counts": counts,
                      "difference_count": len(report.differences),
                      "sample_count": len(samples), "report": str(args.report)},
                     ensure_ascii=False, indent=2))
    if report.differences:
        print("差异（最多显示 80 条）：")
        for item in report.differences[:80]:
            print(json.dumps(item, ensure_ascii=False))
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
