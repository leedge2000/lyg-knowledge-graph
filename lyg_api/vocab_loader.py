"""SKOS 词表公共解析模块。

三处重复逻辑（search.py / ingest_service.py / entity_resolution.py）统一抽取到此。
输入 TTL 文件，输出概念列表，由调用方各自组装所需格式。
"""
from pathlib import Path

from rdflib import Graph, RDF
from rdflib.namespace import SKOS

VOCAB_DIR = Path(__file__).resolve().parents[1] / "ontology" / "vocab"


def parse_skos_concepts(filename: str, prefix: str | None = None) -> list[dict]:
    """解析 SKOS TTL 文件，返回概念列表。

    每个元素：
        {
            "uri": str,           # 概念 URI
            "slug": str,          # URI 末段 slug
            "pref_labels": [str], # 中文首选标签
            "alt_labels": [str],  # 中文别名标签
        }

    prefix: 若指定，只保留 URI 以该前缀开头的概念（如 "https://w3id.org/lyg/vocab/commodity/"）
    """
    path = VOCAB_DIR / filename
    if not path.exists():
        return []

    graph = Graph()
    graph.parse(path, format="turtle")

    results: list[dict] = []
    for concept in graph.subjects(RDF.type, SKOS.Concept):
        uri = str(concept)
        if prefix and not uri.startswith(prefix):
            continue

        pref_labels = [
            str(label) for label in graph.objects(concept, SKOS.prefLabel)
            if getattr(label, "language", None) == "zh"
        ]
        alt_labels = [
            str(label) for label in graph.objects(concept, SKOS.altLabel)
            if getattr(label, "language", None) in ("zh", None)
        ]
        slug = uri.rstrip("/").rsplit("/", 1)[-1]
        results.append({
            "uri": uri,
            "slug": slug,
            "pref_labels": pref_labels,
            "alt_labels": alt_labels,
        })
    return results


def load_all_concepts(filenames: list[str], prefix: str | None = None) -> list[dict]:
    """批量解析多个 TTL 文件，合并返回。"""
    all_concepts: list[dict] = []
    for fn in filenames:
        all_concepts.extend(parse_skos_concepts(fn, prefix=prefix))
    return all_concepts
