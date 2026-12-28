from __future__ import annotations

import sqlite3
from decimal import Decimal

from lyg13_ingest.verify_agri import (
    VerificationReport,
    _sqlite_decimal_sum,
    _validate_anchor_payload,
    _audit_global_order_payloads, _compare_import_baseline,
    _validate_derived_payload,
    _validate_household_derived_payload,
    _validate_ordered_payload,
)


def test_import_baseline_is_mandatory_and_compares_complete_keys_and_fingerprint():
    from lyg13_ingest.import_agri import (
        ACTIVITY_ID, RULE_VERSION, expected_baseline_count_keys)
    counts = {key: 0 for key in expected_baseline_count_keys()}
    def build():
        return {"activity_id": ACTIVITY_ID, "rule_version": RULE_VERSION,
                "source_fingerprint": "abc", "generated_at": "2026-12-25T12:00:00+08:00",
                "counts": dict(counts), "idempotency_proof": {
                    "previous_generated_at": "2026-12-25T11:00:00+08:00",
                    "source_fingerprint": "abc", "previous_source_fingerprint": "abc",
                    "compared_keys": sorted(counts), "matched": True, "differences": []}}
    baseline = build()
    report = VerificationReport()
    _compare_import_baseline(report, counts, baseline, "abc")
    assert report.ok
    for mutate in (
        lambda value: value["counts"].pop("observations.dim_geo.household_cnt"),
        lambda value: value.update(source_fingerprint="stale"),
        lambda value: value.update(idempotency_proof={}),
        lambda value: value["idempotency_proof"].update(matched=False),
        lambda value: value["idempotency_proof"].update(differences=[{"scope": "documents"}]),
        lambda value: value["idempotency_proof"].update(previous_generated_at=""),
        lambda value: value["idempotency_proof"].update(compared_keys=["documents"]),
        lambda value: value["idempotency_proof"].update(previous_source_fingerprint="stale"),
    ):
        broken = build()
        mutate(broken)
        report = VerificationReport()
        _compare_import_baseline(report, counts, broken, "abc")
        assert not report.ok
    report = VerificationReport()
    _compare_import_baseline(report, counts, None, "abc")
    assert not report.ok


def test_quarantine_registry_is_mandatory_exact_and_rejects_evidence_renaming():
    from lyg13_ingest.import_agri import make_quarantine_entry
    from lyg13_ingest.verify_agri import _validate_quarantine_registry
    original = {"source_table": "fact_fertilizer_use", "source_pk": "59", "source_field": "value",
                "source_value": 0, "evidence_stage": "entity", "match_method": None,
                "cell_id": 450358, "unmatched_reason": "global_proof 无效"}
    unmatched = [{"entity_id": "entity-59", "output_raw": original}]
    assert _validate_quarantine_registry(unmatched, [])
    entry = make_quarantine_entry("entity-59", original, "lyg-agri:FertilizerUseRecord")
    assert _validate_quarantine_registry(unmatched, [entry]) == []
    renamed = {"entity_id": "entity-59", "output_raw": {**original, "match_method": "direct_value"}}
    assert any("match_method" in error for error in _validate_quarantine_registry([renamed], [entry]))
    unrelated = {"id": "other-review", "status": "pending", "entity_type": "other",
                 "reason": "other", "payload": "{}"}
    assert _validate_quarantine_registry(unmatched, [entry, unrelated]) == []


def test_neo4j_label_digest_rejects_stale_agri_label_and_preserves_other_project_label():
    from lyg13_ingest.verify_agri import _canonical_agri_labels
    expected = _canonical_agri_labels(["Entity", "Commodity", "NanoProject"])
    actual = _canonical_agri_labels(["Entity", "Commodity", "Region", "NanoProject"])
    assert expected == ["Commodity", "Entity"]
    assert actual == ["Commodity", "Entity", "Region"]
    assert actual != expected


def test_unmatched_provenance_prevents_zero_difference_success():
    report = VerificationReport()
    report.compare("fact_soil_moisture", 2148, 2148)
    assert report.ok
    report.add_unmatched("dim_geo", 1, "source row has no file_id")
    assert not report.ok
    assert report.differences[0]["kind"] == "unmatched_cell"


def test_count_and_sum_differences_are_explicit():
    report = VerificationReport()
    report.compare("fact_disaster_summary", 195175, 195174)
    report.compare_sum("fact_disaster_summary", "value", 10.25, 10.0)
    assert len(report.differences) == 2
    assert {item["kind"] for item in report.differences} == {"count", "sum"}


def test_decimal_sum_difference_is_not_hidden_by_quantization():
    report = VerificationReport()
    report.compare_sum("observations:precise", "value", Decimal("0.0000004"), Decimal("0"))
    assert not report.ok
    assert Decimal(report.differences[0]["difference"]) == Decimal("-0.0000004")


def test_evidence_samples_must_cover_all_three_proof_classes():
    report = VerificationReport()
    report.require_sample_methods([
        {"match_method": "direct_value"},
        {"match_method": "record_anchor"},
    ])
    assert not report.ok
    assert report.differences[0]["kind"] == "sample_coverage"
    assert "derived" in report.differences[0]["missing_methods"]

    passing = VerificationReport()
    passing.require_sample_methods([
        {"match_method": "direct_value"},
        {"match_method": "record_anchor"},
        {"match_method": "derived"},
    ])
    assert passing.ok


def test_sqlite_sum_uses_decimal_source_values_not_float_accumulation():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE sample(value REAL)")
    values = [4879018313742527000.0, 0.6494, -3512.0]
    conn.executemany("INSERT INTO sample(value) VALUES (?)", [(value,) for value in values])
    expected = sum((Decimal(str(value)) for value in values), Decimal(0))
    assert _sqlite_decimal_sum(conn, "sample", "value") == expected


def _proof_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE dim_sheet (id INTEGER, file_id INTEGER, sheet_name TEXT)")
    conn.execute("""CREATE TABLE fact_cell (
        id INTEGER, sheet_id INTEGER, file_id INTEGER, row_idx INTEGER, col_idx INTEGER,
        row_label TEXT, col_label TEXT, value_text TEXT, value_num REAL)""")
    conn.execute("INSERT INTO dim_sheet VALUES (1, 1, 'Sheet0')")
    return conn


def test_ordered_sample_validation_reexecutes_group_queries():
    conn = _proof_db()
    conn.execute("""CREATE TABLE fact_report_value (
        id INTEGER, file_id INTEGER, report_name TEXT, indicator TEXT,
        actual_text TEXT, last_year_text TEXT, diff_text TEXT)""")
    conn.executemany("INSERT INTO fact_report_value VALUES (?,?,?,?,?,?,?)", [
        (4, 1, "R", "台风", "0.00", "0.00", "0"),
        (10, 1, "R", "台风", "0.00", "0.00", "0"),
    ])
    cells = []
    for row_idx, first in ((4, 100), (10, 110)):
        for offset, (label, text) in enumerate((("当年实际", "0.00"), ("上年同期", "0.00"),
                                                ("增减数", "0"))):
            cells.append((first + offset, 1, 1, row_idx, offset + 1, "台风", label, text, 0.0))
    conn.executemany("INSERT INTO fact_cell VALUES (?,?,?,?,?,?,?,?,?)", cells)
    source_query = "SELECT * FROM fact_report_value WHERE file_id=? AND report_name=? AND indicator=? ORDER BY id"
    cell_query = """SELECT c.*,s.sheet_name FROM fact_cell c JOIN dim_sheet s ON s.id=c.sheet_id
        WHERE c.file_id=? AND s.sheet_name=? AND c.row_label=? ORDER BY c.sheet_id,c.row_idx,c.col_idx,c.id"""
    payload = {"source_pk": "10", "cell_id": 110, "ordinal": 2, "candidate_count": 2,
               "validation": {"source_query": source_query, "source_params": [1, "R", "台风"],
                              "cell_query": cell_query, "cell_params": [1, "Sheet0", "台风"],
                              "fields": {"actual_text": "当年实际", "last_year_text": "上年同期",
                                         "diff_text": "增减数"}, "target_field": "actual_text"}}
    assert _validate_ordered_payload(conn, payload) == []
    payload["ordinal"] = 1
    assert any("ordinal" in error for error in _validate_ordered_payload(conn, payload))


def test_pest_ordered_sample_validation_reselects_unique_week_sheet():
    conn = _proof_db()
    conn.execute("""CREATE TABLE fact_pest_weekly (
        id INTEGER, file_id INTEGER, crop TEXT, period_start TEXT, period_end TEXT,
        pest TEXT, area_cum REAL)""")
    conn.execute("INSERT INTO fact_pest_weekly VALUES (1,1,'大春','2026-05-04','2026-05-10','稻飞虱',0.8)")
    conn.execute("INSERT INTO dim_sheet VALUES (2,1,'第19期')")
    conn.executemany("INSERT INTO fact_cell VALUES (?,?,?,?,?,?,?,?,?)", [
        (10, 1, 1, 2, 0, "稻飞虱", "病虫名称", "稻飞虱", None),
        (11, 1, 1, 2, 1, "稻飞虱", "累计发生面积（万亩）", "0.8", 0.8),
        (20, 2, 1, 2, 0, "稻飞虱", "病虫名称", "稻飞虱", None),
        (21, 2, 1, 2, 1, "稻飞虱", "累计发生面积（万亩）", "2.23", 2.23),
    ])
    payload = {"source_pk": "1", "cell_id": 11, "ordinal": 1, "candidate_count": 1,
               "validation": {"mode": "pest_sheet_bijection",
                              "source_query": "SELECT * FROM fact_pest_weekly WHERE file_id=? AND crop IS ? AND period_start IS ? AND period_end IS ? ORDER BY id",
                              "source_params": [1, "大春", "2026-05-04", "2026-05-10"],
                              "cell_query": "SELECT c.*,s.sheet_name FROM fact_cell c JOIN dim_sheet s ON s.id=c.sheet_id WHERE c.file_id=? ORDER BY c.sheet_id,c.row_idx,c.col_idx,c.id",
                              "cell_params": [1], "target_field": "area_cum"}}
    assert _validate_ordered_payload(conn, payload) == []


def test_anchor_sample_validation_checks_real_source_field_and_unique_rule():
    conn = _proof_db()
    conn.executemany("INSERT INTO fact_cell VALUES (?,?,?,?,?,?,?,?,?)", [
        (20, 1, 1, 1, 3, "渝中", "站点编号", "CQ001", None),
        (21, 1, 1, 1, 9, "渝中", "2025-01:墒情状态", "干旱", None),
        (22, 1, 1, 2, 9, "渝南", "2025-01:墒情状态", "干旱", None),
    ])
    payload = {"file_id": 1, "cell_id": 21, "anchor": {
        "source_field": "status", "source_value": "干旱",
        "rule": {"col_label_suffix": ":墒情状态", "context_values": ["CQ001"]}}}
    assert _validate_anchor_payload(conn, {"status": "干旱"}, payload) == []
    assert _validate_anchor_payload(conn, {"status": "适宜"}, payload)


def test_wildcard_ordered_replay_keeps_query_scoped_columns_and_rejects_swap():
    conn = _proof_db()
    conn.execute("CREATE TABLE fact_fertilizer_use (id INTEGER,value REAL)")
    conn.executemany("INSERT INTO fact_fertilizer_use VALUES (?,?)", [(1, 3.0), (2, 4.0)])
    conn.executemany("INSERT INTO fact_cell VALUES (?,?,?,?,?,?,?,?,?)", [
        (50, 1, 1, 5, 2, "合计", "S/水稻/上期", "3", 3.0),
        (51, 1, 1, 5, 3, "合计", "S/水稻/上期", "4", 4.0),
    ])
    payload = {"source_pk": "1", "source_field": "value", "source_value": 3.0, "cell_id": 50,
               "ordinal": 1, "candidate_count": 2, "match_method": "ordered_bijection", "validation": {
        "source_query": "SELECT * FROM fact_fertilizer_use ORDER BY id", "source_params": [],
        "cell_query": "SELECT * FROM fact_cell WHERE file_id=? ORDER BY sheet_id,row_idx,col_idx,id",
        "cell_params": [1], "fields": {"value": None}, "target_field": "value",
        "anchor_eligible": True, "local_solution_count": 1}}
    assert _validate_ordered_payload(conn, payload) == []
    payload["cell_id"] = 51
    assert _validate_ordered_payload(conn, payload)


def test_record_row_projection_requires_parent_row_and_actual_value():
    conn = _proof_db()
    conn.execute("INSERT INTO fact_cell VALUES (50,1,1,5,2,'企业','当年实际','3',3.0)")
    payload = {"source_pk": "1", "source_field": "input_amount", "source_value": 3.0,
               "cell_id": 50, "match_method": "ordered_bijection",
               "validation": {"mode": "record_row_projection", "parent_entity_id": "monthly-1",
                              "parent_cell_id": 40, "parent_sheet_id": 1, "parent_row_idx": 5,
                              "expected_col_label": "当年实际"}}
    assert _validate_ordered_payload(conn, payload) == []
    payload["validation"]["parent_row_idx"] = 6
    assert any("同一行" in error for error in _validate_ordered_payload(conn, payload))
    payload["validation"]["parent_row_idx"] = 5
    payload["source_value"] = 4.0
    assert any("数值" in error for error in _validate_ordered_payload(conn, payload))


def test_derived_validation_recomputes_contributions_and_count():
    from lyg13_ingest.import_agri import geo_derivation
    conn = _proof_db()
    conn.execute("CREATE TABLE dim_household (id INTEGER, file_id INTEGER, county TEXT, town TEXT, village TEXT)")
    conn.execute("CREATE TABLE dim_subject (id INTEGER, file_id INTEGER, county TEXT, town TEXT, village TEXT)")
    conn.execute("INSERT INTO dim_household VALUES (7, 1698, '巴南区', '接龙镇', '塘边村')")
    row = {"county": "巴南区", "town": "接龙镇", "village": "塘边村", "household_cnt": 1}
    payload = {"source_field": "household_cnt", "source_value": 1,
               "derivation": geo_derivation(conn, row, "household_cnt")}
    assert _validate_derived_payload(conn, row, payload) == []
    row["household_cnt"] = 2
    assert any("计数" in error for error in _validate_derived_payload(conn, row, payload))


def test_global_order_audit_independently_rejects_duplicate_coordinate_swap():
    from lyg13_ingest.import_agri import attach_global_order_proofs
    records = []
    coordinates = [(11, 10), (12, 20), (13, 30), (14, 40)]
    for index, (cell_id, row_idx) in enumerate(coordinates, 1):
        records.append({"payload": {"source_table": "fact_fertilizer_use", "file_id": 1,
            "source_pk": str(index), "source_field": "value", "match_method": "ordered_bijection",
            "sheet_id": 1, "row_idx": row_idx, "col_idx": 4, "cell_id": cell_id,
            "validation": {"anchor_eligible": index in {1, 4}, "local_solution_count": 2},
            "unmatched_reason": None}})
    attach_global_order_proofs(records)
    assert _audit_global_order_payloads(records) == []
    for key in ("cell_id", "row_idx"):
        records[1]["payload"][key], records[2]["payload"][key] = (
            records[2]["payload"][key], records[1]["payload"][key])
    findings = _audit_global_order_payloads(records)
    assert findings
    assert any("严格递增" in error or "摘要" in error
               for finding in findings for error in finding["errors"])


def _zero_geo_case():
    conn = _proof_db()
    conn.execute("CREATE TABLE dim_household (id INTEGER, file_id INTEGER, county TEXT, town TEXT, village TEXT)")
    row = {"id": 1, "county": "巴南区", "town": "接龙镇", "village": "塘边村",
           "household_cnt": 0}
    path = [row["county"], row["town"], row["village"]]
    query = ("SELECT id, file_id FROM dim_household "
             "WHERE county IS ? AND town IS ? AND village IS ? ORDER BY id")
    payload = {"source_pk": "1", "source_field": "household_cnt", "source_value": 0,
               "evidence_kind": "derived", "match_method": "derived",
               "file_id": None, "cell_id": None,
               "derivation": {"derivation_kind": "zero_contributor_count",
                              "query": query, "params": path,
                              "queries": [{"source_table": "dim_household", "query": query,
                                           "params": path}],
                              "region_path": path, "contributions": [], "contributor_pks": [],
                              "contribution_count": 0, "expected_count": 0}}
    return conn, row, payload


def test_zero_contributor_count_validation_replays_empty_query():
    from copy import deepcopy
    conn, row, payload = _zero_geo_case()
    assert _validate_derived_payload(conn, row, payload) == []
    for mutate, expected in [
        (lambda item: item["derivation"].update(expected_count=1), "expected_count"),
        (lambda item: item["derivation"].update(contributor_pks=["7"]), "contributor_pks"),
        (lambda item: item.update(evidence_kind="direct_value"), "evidence_kind"),
        (lambda item: item.update(file_id=48), "file_id"),
        (lambda item: item.update(cell_id=99), "cell_id"),
    ]:
        changed = deepcopy(payload)
        mutate(changed)
        assert any(expected in error for error in _validate_derived_payload(conn, row, changed))


def test_zero_contributor_count_validation_rejects_source_or_replay_mismatch():
    conn, row, payload = _zero_geo_case()
    conn.execute("INSERT INTO dim_household VALUES (7, 1698, '巴南区', '接龙镇', '塘边村')")
    assert any("贡献" in error or "计数" in error for error in
               _validate_derived_payload(conn, row, payload))
    conn.execute("DELETE FROM dim_household")
    row["household_cnt"] = 1
    assert any("计数" in error or "观测值" in error for error in
               _validate_derived_payload(conn, row, payload))
    row["household_cnt"] = 0
    payload["source_value"] = 1
    assert any("观测值" in error or "source_value" in error for error in
               _validate_derived_payload(conn, row, payload))
    payload["source_value"] = 0
    missing_field = {key: value for key, value in row.items() if key != "household_cnt"}
    assert any("source_field" in error for error in
               _validate_derived_payload(conn, missing_field, payload))


def test_household_derived_validation_recomputes_crop_sum():
    from lyg13_ingest.import_agri import household_derivation
    conn = _proof_db()
    conn.execute("""CREATE TABLE fact_household_crop (
        id INTEGER, file_id INTEGER, household_id INTEGER, area REAL, yield REAL)""")
    conn.executemany("INSERT INTO fact_household_crop VALUES (?,?,?,?,?)", [
        (8, 100, 3, 6.5, 2.25), (9, 100, 3, 4.0, 2.0),
    ])
    row = {"id": 3, "file_id": 100, "total_area": 10.5, "total_yield": 4.25}
    payload = {"source_table": "dim_household", "source_pk": "3", "file_id": 100,
               "source_field": "total_yield", "source_value": 4.25,
               "derivation": household_derivation(conn, row, "total_yield")}
    assert _validate_household_derived_payload(conn, row, payload) == []
    payload["source_value"] = 4.2
    assert any("求和" in error or "source_value" in error
               for error in _validate_household_derived_payload(conn, row, payload))


def test_household_derived_validation_binds_real_source_row_and_rejects_pk_switch():
    from lyg13_ingest.import_agri import household_derivation
    conn = _proof_db()
    conn.execute("""CREATE TABLE fact_household_crop (
        id INTEGER, file_id INTEGER, household_id INTEGER, area REAL, yield REAL)""")
    conn.executemany("INSERT INTO fact_household_crop VALUES (?,?,?,?,?)", [
        (8, 100, 3, 6.5, 2.25), (9, 100, 3, 4.0, 2.0),
        (10, 101, 4, 8.0, 4.25),
    ])
    row3 = {"id": 3, "file_id": 100, "total_area": 10.5, "total_yield": 4.25}
    row4 = {"id": 4, "file_id": 101, "total_area": 8.0, "total_yield": 4.25}
    payload = {"source_table": "dim_household", "source_pk": "3",
               "source_field": "total_yield", "source_value": 4.25, "file_id": 100,
               "derivation": household_derivation(conn, row3, "total_yield")}
    assert _validate_household_derived_payload(conn, row3, payload) == []
    payload["source_pk"] = "4"
    payload["file_id"] = 101
    assert any("source_pk" in error or "贡献" in error or "params" in error
               for error in _validate_household_derived_payload(conn, row4, payload))


def test_household_derived_validation_replays_declared_rounding():
    from lyg13_ingest.import_agri import household_derivation
    conn = _proof_db()
    conn.execute("""CREATE TABLE fact_household_crop (
        id INTEGER, file_id INTEGER, household_id INTEGER, area REAL, yield REAL)""")
    conn.execute("INSERT INTO fact_household_crop VALUES (1, 100, 3, 1.2, 0.825)")
    row = {"id": 3, "file_id": 100, "total_area": 0.0, "total_yield": 0.82}
    derivation = household_derivation(conn, row, "total_yield")
    derivation["applied_rounding"] = "ROUND_DOWN:0.01"
    payload = {"source_table": "dim_household", "source_pk": "3", "file_id": 100,
               "source_field": "total_yield", "source_value": 0.82, "derivation": derivation}
    assert _validate_household_derived_payload(conn, row, payload) == []
    derivation["rounded_sum_2dp"] = "0.52"
    assert any("rounded_sum_2dp" in error for error in
               _validate_household_derived_payload(conn, row, payload))


def test_document_anchor_validation_does_not_require_a_cell():
    conn = _proof_db()
    payload = {"file_id": 1977, "cell_id": None,
               "anchor": {"source_field": "file_id", "source_value": 1977, "document": True}}
    assert _validate_anchor_payload(conn, {"file_id": 1977}, payload) == []
