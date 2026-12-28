"""基于已导入的外部本体，生成受控词表与外部概念的对齐文件。

对齐原则：
    1. 只写可验证的映射，不做语义猜测；
    2. 等价关系用 skos:exactMatch，近似关系用 skos:closeMatch，
       语义相关但不等价用 skos:relatedMatch；
    3. AGROVOC 按中文标签匹配（中文术语层最可靠）；
       APTO 与 FoodOn 按英文标签精确匹配；
       Valueflows 为类级映射，采用 relatedMatch，因其面向交易而非品种。

输出：
    ontology/alignments/agrovoc.ttl
    ontology/alignments/apto.ttl
    ontology/alignments/foodon.ttl
    ontology/alignments/valueflows.ttl

运行：
    .venv/Scripts/python.exe ontology/build_alignments.py
"""

import json
import sys
from pathlib import Path

from rdflib import Graph, RDF, RDFS, URIRef
from rdflib.namespace import SKOS

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent
VOCAB_DIR = BASE_DIR / "vocab"
EXTERNAL_DIR = BASE_DIR / "external"
ALIGN_DIR = BASE_DIR / "alignments"

PREFIXES = {
    "lyg-vocab": "https://w3id.org/lyg/vocab/",
    "skos": "http://www.w3.org/2004/02/skos/core#",
    "owl": "http://www.w3.org/2002/07/owl#",
    "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
    "dct": "http://purl.org/dc/terms/",
    "xsd": "http://www.w3.org/2001/XMLSchema#",
}

VALUEFLOWS_MAPPINGS = [
    ("lyg-econ:MarketPrice", "skos:relatedMatch",
     "https://w3id.org/valueflows/ont/vf#EconomicEvent",
     "价格成交属于经济事件，但不等价"),
    ("lyg-econ:SupplyDemandBalance", "skos:relatedMatch",
     "https://w3id.org/valueflows/ont/vf#EconomicResource",
     "库存与资源存量相关，但不构成等价"),
    ("lyg:Organization", "skos:closeMatch",
     "https://w3id.org/valueflows/ont/vf#Agent",
     "双方都表示参与经济活动的组织或主体"),
]


def load_vocab_concepts(vocab_file: Path) -> dict:
    """读取词表概念，返回 URI -> 标签集合。"""
    graph = Graph()
    graph.parse(vocab_file, format="turtle")
    concepts = {}
    for subject in graph.subjects(RDF.type, SKOS.Concept):
        record = {"zh": set(), "en": set(), "alt": set()}
        for label in graph.objects(subject, SKOS.prefLabel):
            if label.language == "zh":
                record["zh"].add(str(label).strip())
            elif label.language == "en":
                record["en"].add(str(label).strip().lower())
        for label in graph.objects(subject, SKOS.altLabel):
            record["alt"].add(str(label).strip())
        concepts[str(subject)] = record
    return concepts


def build_agrovoc_alignment(concepts: dict) -> tuple:
    """按中文标签匹配 AGROVOC 概念。"""
    subset_path = EXTERNAL_DIR / "agrovoc" / "agrovoc_grain_oil_subset.json"
    subset = json.loads(subset_path.read_text(encoding="utf-8"))
    triples = []
    matched = 0
    for concept in subset["concepts"]:
        agrovoc_uri = concept["uri"]
        agrovoc_zh = set(concept["labels_zh"])
        for lyg_uri, labels in concepts.items():
            if (labels["zh"] & agrovoc_zh) or (labels["alt"] & agrovoc_zh):
                triples.append((lyg_uri, "skos:exactMatch", agrovoc_uri,
                                f"中文标签一致: {'/'.join(sorted(labels['zh'] & agrovoc_zh)) or '别名匹配'}"))
                matched += 1
    return triples, matched


def build_label_alignment(concepts: dict, ontology_path: Path,
                          namespace_hint: str,
                          predicate: str = "skos:exactMatch") -> tuple:
    """按英文标签精确匹配外部本体概念。"""
    graph = Graph()
    graph.parse(ontology_path, format="turtle" if ontology_path.suffix.lower() in (".ttl", ".TTL") else "xml")
    label_index = {}
    for subject, label in graph.subject_objects(RDFS.label):
        if getattr(label, "language", None) in ("en", None):
            key = str(label).strip().lower()
            label_index.setdefault(key, set()).add(str(subject))

    triples = []
    matched = 0
    for lyg_uri, labels in concepts.items():
        candidates = set()
        for english in labels["en"]:
            candidates |= label_index.get(english, set())
            candidates |= label_index.get(f"{english} food product", set())
        for external_uri in candidates:
            if namespace_hint in external_uri:
                triples.append((lyg_uri, predicate, external_uri,
                                "英文标签匹配"))
                matched += 1
    return triples, matched


def write_alignment(filename: str, note: str, triples: list) -> None:
    """写出对齐文件。"""
    ALIGN_DIR.mkdir(parents=True, exist_ok=True)
    lines = [f"@prefix {prefix}: <{uri}> ." for prefix, uri in PREFIXES.items()]
    lines += ["@prefix lyg-econ: <https://w3id.org/lyg/ontology/econ#> .",
              "@prefix lyg: <https://w3id.org/lyg/ontology#> .", ""]
    lines.append(f"<https://w3id.org/lyg/alignments/{filename}>")
    lines.append("    a owl:Ontology ;")
    lines.append(f'    rdfs:label "{note}"@zh ;')
    lines.append('    dct:created "2026-11-19"^^xsd:date .')
    lines.append("")
    for subject, predicate, obj, reason in triples:
        subject_ref = f"<{subject}>" if subject.startswith("http") else subject
        lines.append(f"{subject_ref} {predicate} <{obj}> .")
    lines.append("")
    lines.append("# 映射依据：")
    for _, _, _, reason in triples:
        if reason:
            lines.append(f"# - {reason}")
            break
    output = ALIGN_DIR / f"{filename}.ttl"
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    """生成四套对齐文件。"""
    commodity = load_vocab_concepts(VOCAB_DIR / "commodity.skos.ttl")
    indicator = load_vocab_concepts(VOCAB_DIR / "indicator.skos.ttl")
    region = load_vocab_concepts(VOCAB_DIR / "region.skos.ttl")
    all_concepts = {**commodity, **indicator, **region}

    agrovoc_triples, agrovoc_matched = build_agrovoc_alignment(all_concepts)
    write_alignment("agrovoc", "AGROVOC 粮油术语对齐", agrovoc_triples)
    print(f"AGROVOC 对齐 {agrovoc_matched} 条")

    apto_triples, apto_matched = build_label_alignment(
        commodity, EXTERNAL_DIR / "apto" / "apto.ttl", "w3id.org/APTO")
    write_alignment("apto", "APTO 商品分类对齐", apto_triples)
    print(f"APTO 对齐 {apto_matched} 条")

    foodon_triples, foodon_matched = build_label_alignment(
        commodity, EXTERNAL_DIR / "foodon" / "foodon.owl",
        "purl.obolibrary.org/obo/FOODON_", predicate="skos:closeMatch")
    write_alignment("foodon", "FoodOn 食品本体对齐", foodon_triples)
    print(f"FoodOn 对齐 {foodon_matched} 条")

    write_alignment("valueflows", "Valueflows 经济关系对齐", VALUEFLOWS_MAPPINGS)
    print(f"Valueflows 对齐 {len(VALUEFLOWS_MAPPINGS)} 条")


if __name__ == "__main__":
    main()