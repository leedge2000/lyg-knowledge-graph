"""SHACL 约束的可执行验证用例。

目的：证明 lyg-shapes.ttl 能在入库前拦截坏数据，而不是只在文档里声明。

用例设计：
    正例 —— 完整的政策文件，应通过校验；
    反例 —— 缺文号、效力状态非法的政策文件，应被拦截并给出中文提示。

运行：
    .venv/Scripts/python.exe ontology/validate_shapes_demo.py
"""

import sys
from pathlib import Path

from pyshacl import validate
from rdflib import Graph

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent

PREFIXES = """
@prefix lyg:        <https://w3id.org/lyg/ontology#> .
@prefix lyg-policy: <https://w3id.org/lyg/ontology/policy#> .
@prefix xsd:        <http://www.w3.org/2001/XMLSchema#> .
"""

VALID_DATA = PREFIXES + """
lyg-policy:doc-valid
    a lyg-policy:PolicyDocument ;
    lyg-policy:doc_number "国粮发〔2026〕209号" ;
    lyg-policy:issued_date "2026-07-23"^^xsd:date ;
    lyg-policy:status "现行" .
"""

INVALID_DATA = PREFIXES + """
lyg-policy:doc-invalid
    a lyg-policy:PolicyDocument ;
    lyg-policy:status "生效中" .
"""


def load_ontology() -> Graph:
    """加载全部 lyg 本体，供类别推断使用。"""
    graph = Graph()
    for path in sorted(BASE_DIR.glob("lyg-*.ttl")):
        if path.name == "lyg-shapes.ttl":
            continue
        graph.parse(path, format="turtle")
    return graph


def run_case(name: str, data_turtle: str, shapes: Graph,
             ontology: Graph, expect_conforms: bool) -> bool:
    """执行单个用例并比对预期。"""
    data = Graph()
    data.parse(data=data_turtle, format="turtle")
    conforms, _, report = validate(
        data, shacl_graph=shapes, ont_graph=ontology, inference="rdfs", abort_on_first=False
    )
    passed = conforms == expect_conforms
    print(f"[{'通过' if passed else '失败'}] {name}: conforms={conforms}，预期={expect_conforms}")
    if not conforms:
        for line in report.splitlines():
            if "Message" in line or "Constraint" in line:
                print("    ", line.strip()[:160])
    return passed


def main() -> None:
    """运行正反两个用例。"""
    shapes = Graph()
    shapes.parse(BASE_DIR / "lyg-shapes.ttl", format="turtle")
    ontology = load_ontology()

    results = [
        run_case("正例：合规政策文件", VALID_DATA, shapes, ontology, True),
        run_case("反例：缺文号且状态非法", INVALID_DATA, shapes, ontology, False),
    ]
    print(f"\n通过 {sum(results)}/{len(results)}")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()