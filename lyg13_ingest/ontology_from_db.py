"""从 DBIngestor 数据画像构造语义证据，调用 Semantica 生成农情本体候选。

候选仅写入 ontology/review/，未经人工审核不会进入正式本体或 manifest。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml
from semantica.ontology import OntologyGenerator, OntologyQualityGate, OWLGenerator

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent.parent
REVIEW_DIR = BASE_DIR / "ontology" / "review"
BASE_IRI = "https://w3id.org/lyg/ontology/agri#"

# 表 ->（候选类、中文名、直接映射置信度、建议父类、复用建议）
CLASS_SPECS = {
    "dim_subject": ("CropSubject", "粮油规模种植主体", 0.98, None, None),
    "dim_household": ("Household", "农情监测户", 0.98, None, None),
    "dim_big_grower": ("BigGrower", "种粮大户", 0.98, "CropSubject", None),
    "dim_geo": ("AdministrativeRegion", "行政区域", 0.96, None, "lyg:Region"),
    "dim_file": ("SourceDocument", "原始数据文件", 0.99, None, "lyg:Document"),
    "dim_pesticide_enterprise": ("AgriInputEnterprise", "农资生产企业", 0.97, "lyg:Organization", None),
    "fact_soil_moisture": ("SoilMoistureRecord", "土壤墒情记录", 0.95, "lyg-econ:Observation", None),
    "fact_report_value": ("ReportValueRecord", "农情报表指标记录", 0.94, "lyg-econ:Observation", None),
    "fact_disaster_summary": ("DisasterEvent", "农业灾害期次", 0.88, None, None),
    "fact_pest_weekly": ("PestOccurrence", "病虫发生周报", 0.95, None, None),
    "fact_pesticide_store": ("AgriInputStore", "农资经营门店", 0.98, "lyg:Organization", None),
    "fact_pesticide_monthly": ("EnterpriseReport", "农资企业填报记录", 0.91, "lyg-econ:Observation", None),
    "fact_fertilizer_reg": ("FertilizerRegistration", "肥料登记记录", 0.97, None, None),
    "fact_fertilizer_use": ("FertilizerUseRecord", "施肥监测记录", 0.91, "lyg-econ:Observation", None),
    "fact_density": ("DensityRecord", "种植密度记录", 0.94, "lyg-econ:Observation", None),
    "fact_yield_project": ("YieldProject", "单产提升项目", 0.98, None, None),
    "fact_subject_indicator": ("SubjectIndicatorRecord", "规模主体监测指标记录", 0.94, "lyg-econ:Observation", None),
    "fact_household_crop": ("HouseholdCropRecord", "监测户作物记录", 0.95, "lyg-econ:Observation", None),
    "fact_big_grower_crop": ("GrowerCropRecord", "种粮大户作物记录", 0.95, "lyg-econ:Observation", None),
}

TECHNICAL_PROPERTIES = {
    "id", "file_id", "sheet_name", "category_code", "duplicate_of", "extra_json",
    "actual_text", "last_year_text", "diff_text", "indent_level", "name",
}

PROPERTY_REUSE = {
    "locatedIn": "lyg:located_in",
    "aboutCommodity": "lyg:about_commodity",
    "observedIn": "lyg-econ:observed_in",
}


def safe_part(value: Any) -> str:
    text = re.sub(r"\s+", "", str(value or "unknown"))
    return text[:160]


def build_semantic_evidence(profile: dict) -> tuple[list[dict], list[dict], dict]:
    """把数据库行样本与业务外键转成 OntologyGenerator 的实体/关系输入。"""
    tables = {table["name"]: table for table in profile["tables"]}
    entities: list[dict] = []
    relationships: list[dict] = []
    entity_keys: set[tuple[str, str]] = set()
    provenance: dict[str, set[str]] = defaultdict(set)

    def add_entity(class_name: str, entity_name: str, source: str, **attributes) -> dict:
        key = (class_name, entity_name)
        if key in entity_keys:
            return next(item for item in entities
                        if item["type"] == class_name and item["name"] == entity_name)
        entity = {"type": class_name, "name": entity_name, **attributes}
        entities.append(entity)
        entity_keys.add(key)
        provenance[class_name].add(source)
        for attribute in attributes:
            provenance[attribute].add(source)
        return entity

    def add_relation(source: dict | None, rel_type: str, target: dict | None,
                     table: str) -> None:
        if not source or not target or source["name"] == target["name"] and source is target:
            return
        relationships.append({
            "source": source["name"], "type": rel_type, "target": target["name"],
            "source_type": source["type"], "target_type": target["type"],
            "confidence": 0.9,
        })
        provenance[rel_type].add(table)

    row_entities: dict[str, list[dict]] = defaultdict(list)
    for table_name, (class_name, *_rest) in CLASS_SPECS.items():
        table = tables.get(table_name)
        if not table:
            continue
        for index, row in enumerate(table["sample_rows"], start=1):
            row_id = row.get("id", index)
            name = f"{table_name}:{row_id}"
            attributes = {key: value for key, value in row.items() if key != "id"}
            entity = add_entity(class_name, name, table_name, **attributes)
            row_entities[table_name].append(entity)

            file_id = row.get("file_id")
            if table_name != "dim_file" and file_id not in (None, ""):
                document = add_entity("SourceDocument", f"dim_file:{file_id}",
                                      "dim_file", file_id=str(file_id))
                add_relation(entity, "derivedFrom", document, table_name)

            region_value = row.get("county") or row.get("region")
            if region_value and str(region_value) not in {"合计", "总计"}:
                region = add_entity("AdministrativeRegion", f"region:{safe_part(region_value)}",
                                    "dim_geo", region_name=str(region_value))
                relation = ("occurredIn" if class_name == "DisasterEvent"
                            else "observedIn" if "Record" in class_name
                            else "locatedIn")
                add_relation(entity, relation, region, table_name)

            crop_value = row.get("crop") or row.get("crop_type")
            if crop_value and str(crop_value) not in {"上期", "本期", "合计", "总计"}:
                commodity = add_entity("Commodity", f"commodity:{safe_part(crop_value)}",
                                       table_name, commodity_name=str(crop_value))
                add_relation(entity, "aboutCommodity", commodity, table_name)

    # 墒情站是事实表中反复出现的维度，不由单行观测代替。
    for row in tables["fact_soil_moisture"]["sample_rows"]:
        if not row.get("station_code"):
            continue
        station = add_entity(
            "MonitorStation", f"station:{row['station_code']}", "fact_soil_moisture",
            station_code=row["station_code"], station_name=row.get("station_name"),
            station_addr=row.get("station_addr"), county=row.get("county"))
        region = add_entity("AdministrativeRegion", f"region:{safe_part(row.get('county'))}",
                            "dim_geo", region_name=row.get("county"))
        add_relation(station, "locatedIn", region, "fact_soil_moisture")
    for record in row_entities["fact_soil_moisture"]:
        station = next((item for item in entities if item["type"] == "MonitorStation"
                        and item.get("station_code") == record.get("station_code")), None)
        add_relation(record, "monitoredBy", station, "fact_soil_moisture")

    for table_name, class_name, id_field, rel_type in (
            ("fact_subject_indicator", "CropSubject", "subject_id", "belongsTo"),
            ("fact_household_crop", "Household", "household_id", "belongsTo"),
            ("fact_big_grower_crop", "BigGrower", "grower_id", "belongsTo")):
        for record in row_entities[table_name]:
            parent = add_entity(class_name, f"{CLASS_SPECS[table_name][0]}:{record.get(id_field)}",
                                table_name)
            # 优先关联同画像中的稳定维度 URI；缺失时保留明确的外键证据。
            expected_name = {
                "CropSubject": f"dim_subject:{record.get(id_field)}",
                "Household": f"dim_household:{record.get(id_field)}",
                "BigGrower": f"dim_big_grower:{record.get(id_field)}",
            }[class_name]
            existing = next((item for item in entities if item["type"] == class_name
                             and item["name"] == expected_name), None)
            add_relation(record, rel_type, existing or parent, table_name)

    for report in row_entities["fact_pesticide_monthly"]:
        enterprise_name = report.get("enterprise")
        if enterprise_name:
            enterprise = add_entity("AgriInputEnterprise", f"enterprise:{safe_part(enterprise_name)}",
                                    "fact_pesticide_monthly", enterprise_name=enterprise_name)
            add_relation(report, "reportedBy", enterprise, "fact_pesticide_monthly")

    return entities, relationships, {key: sorted(value) for key, value in provenance.items()}


def annotate_candidates(ontology: dict, profile: dict, provenance: dict) -> dict:
    tables = {table["name"]: table for table in profile["tables"]}
    class_specs = {spec[0].lower(): spec for spec in CLASS_SPECS.values()}
    class_specs["monitorstation"] = (None, "土壤墒情监测站", 0.96, None, None)
    class_specs["commodity"] = (None, "粮油作物", 0.95, None, "lyg:Commodity")
    canonical_names = {key: (value[0] or key.capitalize()) for key, value in class_specs.items()}
    canonical_names.update({"monitorstation": "MonitorStation", "commodity": "Commodity"})

    for cls in ontology["classes"]:
        original_name = cls["name"]
        name = canonical_names.get(original_name.lower(), original_name)
        cls.update({"name": name, "label": name, "uri": f"{BASE_IRI}{name}"})
        spec = class_specs.get(original_name.lower(), (None, name, 0.75, None, None))
        cls["review"] = {
            "label_zh": spec[1], "confidence": spec[2],
            "suggested_parent": spec[3], "reuse_suggestion": spec[4],
            "source_tables": provenance.get(name, []),
        }
    for prop in ontology["properties"]:
        # urljoin 会把以 # 结尾的基 URI 当作片段而丢失 agri 命名空间，显式固定。
        prop["uri"] = f"{BASE_IRI}{prop['name']}"
        for endpoint in ("domain", "range"):
            values = prop.get(endpoint)
            if isinstance(values, list):
                prop[endpoint] = [canonical_names.get(str(value).lower(), value) for value in values]
            elif values is not None:
                prop[endpoint] = canonical_names.get(str(values).lower(), values)
    for prop in ontology["properties"]:
        inferred_from = prop.get("metadata", {}).get("inferred_from", prop["name"])
        source_tables = provenance.get(inferred_from, [])
        if not source_tables and prop.get("type") == "data":
            source_tables = [name for name, table in tables.items()
                             if any(col["name"] == inferred_from for col in table["columns"])]
        null_rates = [col["null_rate"] for name in source_tables for col in tables[name]["columns"]
                      if col["name"] == inferred_from]
        confidence = 0.96 if prop["type"] == "object" else 0.92
        if null_rates:
            confidence -= min(0.25, sum(null_rates) / len(null_rates) * 0.25)
        prop["review"] = {
            "source_field": inferred_from, "source_tables": sorted(set(source_tables)),
            "confidence": round(confidence, 3),
            "reuse_suggestion": PROPERTY_REUSE.get(prop["name"]),
            "technical": inferred_from in TECHNICAL_PROPERTIES,
        }
    ontology["metadata"]["generation_mode"] = "Semantica DBIngestor + OntologyGenerator"
    ontology["metadata"]["human_review"] = "pending"
    return ontology


def write_review(ontology: dict, quality: dict) -> None:
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    (REVIEW_DIR / "lyg-agri-candidates.yaml").write_text(
        yaml.safe_dump(ontology, allow_unicode=True, sort_keys=False), encoding="utf-8")
    ttl = OWLGenerator(base_uri=BASE_IRI).generate_owl(ontology, format="turtle")
    (REVIEW_DIR / "lyg-agri-candidates.ttl").write_text(str(ttl), encoding="utf-8")

    decisions = {
        "ontology": {"uri": BASE_IRI, "version": "0.2.0", "status": "pending"},
        "instructions": "将 decision 从 pending 改为 keep/merge/rename/drop；merge 时填写 target。",
        "classes": [], "properties": [],
    }
    for cls in ontology["classes"]:
        review = cls["review"]
        suggestion = "merge" if review["reuse_suggestion"] else "keep"
        decisions["classes"].append({
            "name": cls["name"], "decision": "pending", "suggestion": suggestion,
            "target": review["reuse_suggestion"], "label_zh": review["label_zh"],
            "parent": review["suggested_parent"], "source_tables": review["source_tables"],
        })
    for prop in ontology["properties"]:
        review = prop["review"]
        suggestion = ("drop" if review["technical"] else
                      "merge" if review["reuse_suggestion"] else "keep")
        decisions["properties"].append({
            "name": prop["name"], "decision": "pending", "suggestion": suggestion,
            "target": review["reuse_suggestion"], "source_field": review["source_field"],
            "source_tables": review["source_tables"],
        })
    (REVIEW_DIR / "lyg-agri-review.yaml").write_text(
        yaml.safe_dump(decisions, allow_unicode=True, sort_keys=False), encoding="utf-8")

    lines = [
        "# 农情本体候选人工审核清单", "",
        "> 当前状态：**待人工审核**。候选不会自动进入正式本体。", "",
        f"- 生成方式：{ontology['metadata']['generation_mode']}",
        f"- 候选类：{len(ontology['classes'])}；候选属性：{len(ontology['properties'])}",
        f"- 结构质量门：{'通过' if quality['passed'] else '未通过'}；错误 {quality['stats']['errors']}，警告 {quality['stats']['warnings']}",
        "- 审核操作：`keep` 保留、`merge` 合并到既有类/属性、`rename` 改名、`drop` 丢弃。",
        "- 机器可读审核文件：`ontology/review/lyg-agri-review.yaml`。", "",
        "## 候选类", "",
        "| 类 | 中文名 | 来源表 | 样例数 | 置信度 | AI 建议 | 审核决定 |",
        "|---|---|---|---:|---:|---|---|",
    ]
    for cls in ontology["classes"]:
        review = cls["review"]
        suggestion = (f"合并到 {review['reuse_suggestion']}" if review["reuse_suggestion"]
                      else "保留" + (f"，父类 {review['suggested_parent']}" if review["suggested_parent"] else ""))
        lines.append(f"| {cls['name']} | {review['label_zh']} | {', '.join(review['source_tables'])} "
                     f"| {cls.get('entity_count', 0)} | {review['confidence']:.2f} | {suggestion} | 待审核 |")
    lines.extend(["", "## 候选属性", "",
                  "| 属性 | 类型 | 来源字段 | 来源表 | 置信度 | AI 建议 | 审核决定 |",
                  "|---|---|---|---|---:|---|---|"])
    for prop in ontology["properties"]:
        review = prop["review"]
        suggestion = ("丢弃技术/冗余字段" if review["technical"] else
                      f"复用 {review['reuse_suggestion']}" if review["reuse_suggestion"] else "保留")
        lines.append(f"| {prop['name']} | {prop['type']} | {review['source_field']} "
                     f"| {', '.join(review['source_tables'])} | {review['confidence']:.3f} "
                     f"| {suggestion} | 待审核 |")
    lines.extend(["", "## 数据质量注意事项", "",
                  "- `dim_subject.county` 缺失 21/111；保留为空，不推测归属。",
                  "- `fact_soil_moisture.value` 缺失 537/2148，均允许可空；状态行与数值行分开处理。",
                  "- `fact_pesticide_monthly.reg_capital` 样例呈 Excel 日期样式，只保留原文并进入复核，不解释为注册资金。",
                  "- 遥感测量没有源文件，不生成遥感实体或观测。", "",
                  "审核完成后执行 `.venv/Scripts/python.exe lyg13_ingest/apply_review.py`。"])
    (REVIEW_DIR / "lyg-agri-review.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, default=REVIEW_DIR / "agri-db-profile.json")
    args = parser.parse_args()
    profile = json.loads(args.profile.read_text(encoding="utf-8"))
    entities, relationships, provenance = build_semantic_evidence(profile)
    generator = OntologyGenerator(base_uri=BASE_IRI, min_occurrences=2)
    ontology = generator.generate_ontology(
        {"entities": entities, "relationships": relationships},
        name="ChongqingAgriMonitoring", validate=True, build_hierarchy=True)
    ontology = annotate_candidates(ontology, profile, provenance)
    quality = OntologyQualityGate().check(ontology).to_dict()
    ontology["quality"] = quality
    write_review(ontology, quality)
    print(f"语义证据：{len(entities)} 个实体样本，{len(relationships)} 条关系证据")
    print(f"候选：{len(ontology['classes'])} 类，{len(ontology['properties'])} 属性")
    print(f"质量门：passed={quality['passed']}，errors={quality['stats']['errors']}，warnings={quality['stats']['warnings']}")
    print(f"人工审核清单：{REVIEW_DIR / 'lyg-agri-review.md'}")


if __name__ == "__main__":
    main()
