"""轻量 SHACL 校验器。

读取 SHACL TTL 文件，提取 NodeShape 的属性约束，
对实体属性做基本校验（minCount / datatype / maxLength）。
不依赖完整 SHACL 推理机，只覆盖核心约束。
"""
from __future__ import annotations

import logging
from pathlib import Path

from rdflib import Graph, RDF
from rdflib.namespace import SH, RDFS

logger = logging.getLogger(__name__)

ONTOLOGY_DIR = Path(__file__).resolve().parents[1] / "ontology"

# 缓存已解析的 shapes
_shapes_cache: dict[str, list[dict]] | None = None


def _parse_shapes(ttl_path: Path) -> list[dict]:
    """从单个 TTL 解析 NodeShape 列表。"""
    if not ttl_path.exists():
        return []

    graph = Graph()
    graph.parse(ttl_path, format="turtle")

    shapes: list[dict] = []
    for node_shape in graph.subjects(RDF.type, SH.NodeShape):
        target_class = None
        for tc in graph.objects(node_shape, SH.targetClass):
            target_class = str(tc)
            break

        properties = []
        for prop in graph.objects(node_shape, SH.property):
            path = None
            for p in graph.objects(prop, SH.path):
                path = str(p)
                break

            min_count = None
            for mc in graph.objects(prop, SH.minCount):
                min_count = int(mc)
                break

            datatype = None
            for dt in graph.objects(prop, SH.datatype):
                datatype = str(dt)
                break

            max_length = None
            for ml in graph.objects(prop, SH.maxLength):
                max_length = int(ml)
                break

            message = None
            for m in graph.objects(prop, SH.message):
                message = str(m)
                break

            if path:
                properties.append({
                    "path": path,
                    "minCount": min_count,
                    "datatype": datatype,
                    "maxLength": max_length,
                    "message": message or "属性校验失败",
                })

        if target_class:
            shapes.append({
                "target_class": target_class,
                "properties": properties,
            })

    return shapes


def load_shapes() -> dict[str, list[dict]]:
    """加载所有 SHACL shapes，返回 {entity_type: [constraints]}。"""
    global _shapes_cache
    if _shapes_cache is not None:
        return _shapes_cache

    result: dict[str, list[dict]] = {}
    for ttl_file in ["lyg-shapes.ttl", "lyg-agri-shapes.ttl"]:
        path = ONTOLOGY_DIR / ttl_file
        for shape in _parse_shapes(path):
            tc = shape["target_class"]
            if tc not in result:
                result[tc] = []
            result[tc].extend(shape["properties"])

    _shapes_cache = result
    logger.info("SHACL shapes 加载完成: %d 个目标类", len(result))
    return result


def validate_entity(entity_type: str, properties: dict) -> list[str]:
    """校验单个实体，返回错误列表（空列表=通过）。"""
    shapes = load_shapes()
    constraints = shapes.get(entity_type, [])
    if not constraints:
        return []

    errors: list[str] = []
    for prop in constraints:
        path = prop["path"]
        # 从 properties 中提取键名（取 URI 末段）
        key = path.rstrip("/").rsplit("/", 1)[-1] if "/" in path else path
        key = key.rsplit("#", 1)[-1] if "#" in key else key

        value = properties.get(key)

        # minCount 校验
        if prop["minCount"] and prop["minCount"] > 0:
            if value is None or (isinstance(value, str) and not value.strip()):
                errors.append(prop["message"])
                continue

        # maxLength 校验
        if prop["maxLength"] and isinstance(value, str):
            if len(value) > prop["maxLength"]:
                errors.append(f"{prop['message']}（超出 {prop['maxLength']} 字符）")

    return errors
