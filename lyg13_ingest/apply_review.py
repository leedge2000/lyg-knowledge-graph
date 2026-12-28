"""按人工审核决定发布农情本体、映射与 manifest，并执行 RDF/SHACL 验证。"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

import psycopg
import yaml
from pyshacl import validate
from rdflib import DCTERMS, OWL, RDF, RDFS, XSD, BNode, Graph, Literal, Namespace, URIRef
from rdflib.collection import Collection
from rdflib.namespace import SKOS

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
from lyg_api.config import settings

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ONTOLOGY_DIR = BASE_DIR / "ontology"
REVIEW_DIR = ONTOLOGY_DIR / "review"
AGRI = Namespace("https://w3id.org/lyg/ontology/agri#")
LYG = Namespace("https://w3id.org/lyg/ontology#")
ECON = Namespace("https://w3id.org/lyg/ontology/econ#")
PREFIXES = {"lyg": LYG, "lyg-econ": ECON, "lyg-agri": AGRI}
VALID_DECISIONS = {"keep", "merge", "rename", "drop"}
NEW_ARTIFACTS = [
    "ontology/lyg-agri.ttl", "ontology/lyg-agri-shapes.ttl",
    "ontology/vocab/crop.skos.ttl", "ontology/vocab/disaster_type.skos.ttl",
    "ontology/vocab/moisture_status.skos.ttl", "ontology/vocab/monitor_indicator.skos.ttl",
    "ontology/alignments/agri-agrovoc.ttl",
]

VALID_DATA = """
@prefix lyg: <https://w3id.org/lyg/ontology#> .
@prefix agri: <https://w3id.org/lyg/ontology/agri#> .
@prefix data: <https://w3id.org/lyg/data/agri/> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
data:document-1 a lyg:Document .
data:subject-1 a agri:CropSubject ; lyg:pref_label "合规示例主体" ; agri:derivedFrom data:document-1 .
data:household-1 a agri:Household ; lyg:pref_label "合规示例农户" ; agri:derivedFrom data:document-1 .
data:station-1 a agri:MonitorStation ; agri:stationCode "CQ001" ; agri:stationName "示例监测站" .
data:soil-1 a agri:SoilMoistureRecord ; agri:period "2026.1" ; agri:status "适宜" ; agri:monitoredBy data:station-1 .
data:disaster-1 a agri:DisasterEvent ; agri:period "2026-全年" ; agri:disaster "洪涝" .
data:pest-1 a agri:PestOccurrence ; agri:pest "稻飞虱" ; agri:periodStart "2026-07-01"^^xsd:date ; agri:periodEnd "2026-07-07"^^xsd:date .
data:store-1 a agri:AgriInputStore ; lyg:pref_label "合规示例门店" .
"""

INVALID_DATA = """
@prefix agri: <https://w3id.org/lyg/ontology/agri#> .
@prefix data: <https://w3id.org/lyg/data/agri/> .
data:station-invalid a agri:MonitorStation ; agri:stationName "缺站点编码" .
"""


def resolve_iri(value: str | None, local_classes: dict[str, str]) -> URIRef | None:
    if not value:
        return None
    if value.startswith(("http://", "https://")):
        return URIRef(value)
    if ":" in value:
        prefix, local = value.split(":", 1)
        if prefix in PREFIXES:
            return PREFIXES[prefix][local]
    if value in local_classes:
        return URIRef(local_classes[value])
    return AGRI[value]


def add_class_constraint(graph: Graph, prop_uri: URIRef, predicate: URIRef,
                         values: list, local_classes: dict[str, str]) -> None:
    """多 domain/range 使用并集；并列声明在 RDFS 中会被解释为交集。"""
    iris = [resolve_iri(value, local_classes) for value in values]
    iris = [iri for iri in iris if iri is not None]
    if len(iris) == 1:
        graph.add((prop_uri, predicate, iris[0]))
    elif iris:
        union = BNode()
        members = BNode()
        Collection(graph, members, iris)
        graph.add((union, RDF.type, OWL.Class))
        graph.add((union, OWL.unionOf, members))
        graph.add((prop_uri, predicate, union))


def load_decisions(accept_suggestions: bool, reviewer: str) -> tuple[dict, dict]:
    review_path = REVIEW_DIR / "lyg-agri-review.yaml"
    review = yaml.safe_load(review_path.read_text(encoding="utf-8"))
    candidates = yaml.safe_load((REVIEW_DIR / "lyg-agri-candidates.yaml").read_text(encoding="utf-8"))
    if accept_suggestions:
        for entry in review["classes"] + review["properties"]:
            if entry["decision"] == "pending":
                entry["decision"] = entry["suggestion"]
        review["ontology"]["status"] = "approved"
        review["reviewed_by"] = reviewer
        review["reviewed_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        review_path.write_text(yaml.safe_dump(review, allow_unicode=True, sort_keys=False),
                               encoding="utf-8")
        review_md = REVIEW_DIR / "lyg-agri-review.md"
        text = review_md.read_text(encoding="utf-8")
        text = text.replace("当前状态：**待人工审核**", "当前状态：**已按 AI 建议人工确认**")
        text = text.replace("| 待审核 |", "| 按 AI 建议 |")
        text += f"\n审核人：{reviewer}；审核时间：{review['reviewed_at']}。\n"
        review_md.write_text(text, encoding="utf-8")

    pending = [entry["name"] for entry in review["classes"] + review["properties"]
               if entry["decision"] == "pending"]
    if pending:
        raise ValueError(f"仍有 {len(pending)} 条候选待审核，禁止发布：{pending[:8]}")
    invalid = [entry["name"] for entry in review["classes"] + review["properties"]
               if entry["decision"] not in VALID_DECISIONS]
    if invalid:
        raise ValueError(f"存在非法审核决定：{invalid}")
    return review, candidates


def publish_ontology(review: dict, candidates: dict) -> dict:
    class_decisions = {entry["name"]: entry for entry in review["classes"]}
    property_decisions = {entry["name"]: entry for entry in review["properties"]}
    local_classes = {}
    entity_mapping = {}
    for cls in candidates["classes"]:
        name = cls["name"]
        decision = class_decisions[name]
        action = decision["decision"]
        if action == "drop":
            continue
        if action == "merge":
            target = decision.get("target")
            if not target:
                raise ValueError(f"类 {name} 选择 merge 但未填 target")
            entity_mapping[name] = target
            continue
        final_name = decision.get("new_name") or (decision.get("target") if action == "rename" else name)
        final_uri = f"{AGRI}{final_name}"
        local_classes[name] = final_uri
        entity_mapping[name] = f"lyg-agri:{final_name}"

    graph = Graph()
    for prefix, namespace in {**PREFIXES, "dct": DCTERMS, "skos": SKOS}.items():
        graph.bind(prefix, namespace)
    ontology_iri = URIRef(str(AGRI).rstrip("#"))
    graph.add((ontology_iri, RDF.type, OWL.Ontology))
    graph.add((ontology_iri, RDFS.label, Literal("重庆市粮油农情监测子本体", lang="zh")))
    graph.add((ontology_iri, RDFS.label, Literal("Chongqing Grain and Oil Agri-monitoring Ontology", lang="en")))
    graph.add((ontology_iri, OWL.versionInfo, Literal(review["ontology"]["version"])))
    graph.add((ontology_iri, DCTERMS.created, Literal("2026-12-25", datatype=XSD.date)))
    graph.add((ontology_iri, OWL.imports, URIRef(str(LYG).rstrip("#"))))
    graph.add((ontology_iri, OWL.imports, URIRef(str(ECON).rstrip("#"))))
    graph.add((ontology_iri, RDFS.comment, Literal(
        "由 Semantica DBIngestor 与 OntologyGenerator 从粮油处13项数据生成，经人工审核发布。", lang="zh")))

    for cls in candidates["classes"]:
        name = cls["name"]
        decision = class_decisions[name]
        if decision["decision"] not in {"keep", "rename"}:
            continue
        class_uri = URIRef(local_classes[name])
        final_name = class_uri.rsplit("#", 1)[-1]
        graph.add((class_uri, RDF.type, OWL.Class))
        graph.add((class_uri, RDFS.label, Literal(final_name, lang="en")))
        graph.add((class_uri, RDFS.label, Literal(decision.get("label_zh") or final_name, lang="zh")))
        graph.add((class_uri, RDFS.comment, Literal(
            f"来源表：{', '.join(cls['review']['source_tables'])}；生成置信度 {cls['review']['confidence']}。", lang="zh")))
        parent = decision.get("parent")
        parent_uri = resolve_iri(parent, local_classes)
        if parent_uri:
            graph.add((class_uri, RDFS.subClassOf, parent_uri))

    relation_mapping = {}
    for prop in candidates["properties"]:
        name = prop["name"]
        decision = property_decisions[name]
        action = decision["decision"]
        if action == "drop":
            continue
        if action == "merge":
            target = decision.get("target")
            if not target:
                raise ValueError(f"属性 {name} 选择 merge 但未填 target")
            relation_mapping[name] = target
            continue
        final_name = decision.get("new_name") or (decision.get("target") if action == "rename" else name)
        prop_uri = AGRI[final_name]
        relation_mapping[name] = f"lyg-agri:{final_name}"
        graph.add((prop_uri, RDF.type, OWL.ObjectProperty if prop["type"] == "object" else OWL.DatatypeProperty))
        graph.add((prop_uri, RDFS.label, Literal(final_name, lang="en")))
        graph.add((prop_uri, RDFS.comment, Literal(
            f"来源字段：{decision.get('source_field')}；来源表：{', '.join(decision.get('source_tables') or [])}。", lang="zh")))
        domains = prop.get("domain") or []
        add_class_constraint(graph, prop_uri, RDFS.domain,
                             domains if isinstance(domains, list) else [domains], local_classes)
        if prop["type"] == "object":
            ranges = prop.get("range") or []
            add_class_constraint(graph, prop_uri, RDFS.range,
                                 ranges if isinstance(ranges, list) else [ranges], local_classes)
        else:
            range_value = prop.get("range") or "xsd:string"
            if isinstance(range_value, list):
                range_value = range_value[0]
            graph.add((prop_uri, RDFS.range, XSD[str(range_value).split(":")[-1]]))

    target_path = ONTOLOGY_DIR / "lyg-agri.ttl"
    graph.serialize(destination=target_path, format="turtle")
    mapping = {
        "version": review["ontology"]["version"],
        "review_sha256": hashlib.sha256((REVIEW_DIR / "lyg-agri-review.yaml").read_bytes()).hexdigest(),
        "entity_types": entity_mapping,
        "relation_types": relation_mapping,
    }
    (ONTOLOGY_DIR / "lyg-agri-mapping.json").write_text(
        json.dumps(mapping, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"graph": graph, "classes": len(local_classes),
            "properties": len([p for p in relation_mapping.values() if p.startswith("lyg-agri:")]),
            "mapping": mapping}


def verify_shacl() -> None:
    shapes = Graph().parse(ONTOLOGY_DIR / "lyg-agri-shapes.ttl", format="turtle")
    ontology = Graph()
    for path in ONTOLOGY_DIR.glob("lyg-*.ttl"):
        if path.name not in {"lyg-shapes.ttl", "lyg-agri-shapes.ttl"}:
            ontology.parse(path, format="turtle")
    valid_data = Graph().parse(data=VALID_DATA, format="turtle")
    conforms, _, report = validate(valid_data, shacl_graph=shapes, ont_graph=ontology,
                                   inference="rdfs", abort_on_first=False)
    if not conforms:
        raise ValueError(f"正式农情 SHACL 正例校验失败：\n{report}")
    invalid_data = Graph().parse(data=INVALID_DATA, format="turtle")
    invalid_conforms, _, _ = validate(invalid_data, shacl_graph=shapes, ont_graph=ontology,
                                      inference="rdfs", abort_on_first=False)
    if invalid_conforms:
        raise ValueError("SHACL 反例未被拦截：监测站缺少 stationCode")
    print("SHACL：有效样例 0 violation；缺站点编码反例已拦截")


def update_manifest() -> dict:
    manifest_path = ONTOLOGY_DIR / "lyg-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    new_normalized = {str(Path(path)).replace("\\", "/") for path in NEW_ARTIFACTS}
    items = [item for item in manifest["items"]
             if str(Path(item["file"])).replace("\\", "/") not in new_normalized]
    for relative in NEW_ARTIFACTS:
        path = BASE_DIR / relative
        graph = Graph().parse(path, format="turtle")
        layer = ("vocab" if "/vocab/" in relative else
                 "alignment" if "/alignments/" in relative else "agri")
        items.append({
            "layer": layer, "file": relative, "triples": len(graph),
            "classes": len(set(graph.subjects(RDF.type, OWL.Class))),
            "concepts": len(set(graph.subjects(RDF.type, SKOS.Concept))),
            "bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        })
    refreshed = []
    for item in items:
        path = BASE_DIR / item["file"]
        graph = Graph().parse(path, format="turtle")
        item.update({
            "triples": len(graph),
            "classes": len(set(graph.subjects(RDF.type, OWL.Class))),
            "concepts": len(set(graph.subjects(RDF.type, SKOS.Concept))),
            "bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        })
        refreshed.append(item)
    manifest["generated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    manifest["total_files"] = len(refreshed)
    manifest["items"] = refreshed
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with psycopg.connect(settings.database_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO ontology_versions (id, version, base_iri, notes, manifest)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (id) DO UPDATE SET version = EXCLUDED.version,
                       published_at = now(), notes = EXCLUDED.notes, manifest = EXCLUDED.manifest""",
                ("lyg-agri-ontology-0.2.0", "0.2.0", str(AGRI),
                 "Semantica 连库生成，经人工审核的农情本体与4套词表",
                 json.dumps(mapping_summary(manifest), ensure_ascii=False)))
        conn.commit()
    return manifest


def mapping_summary(manifest: dict) -> dict:
    return {"generated_at": manifest["generated_at"], "total_files": manifest["total_files"],
            "agri_files": [item for item in manifest["items"] if item["layer"] in {"agri", "vocab", "alignment"}
                           and ("agri" in item["file"] or any(word in item["file"] for word in
                               ("crop.skos", "disaster_type", "moisture_status", "monitor_indicator")))]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--accept-suggestions", action="store_true",
                        help="在用户已明确确认后，把 pending 一次性置为对应 AI 建议")
    parser.add_argument("--reviewer", default="用户确认")
    args = parser.parse_args()
    review, candidates = load_decisions(args.accept_suggestions, args.reviewer)
    result = publish_ontology(review, candidates)
    # 所有正式 TTL 先逐个解析，再运行 SHACL，避免损坏文件进入 manifest。
    for relative in NEW_ARTIFACTS:
        Graph().parse(BASE_DIR / relative, format="turtle")
    verify_shacl()
    manifest = update_manifest()
    print(f"正式本体：{result['classes']} 个本地类，{result['properties']} 个本地属性")
    print(f"Manifest：{manifest['total_files']} 个文件，agri 层 sha256 已登记")


if __name__ == "__main__":
    main()
