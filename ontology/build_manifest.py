"""生成本体导入清单：来源、指纹、规模统计。

运行：
    .venv/Scripts/python.exe ontology/build_manifest.py
"""

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from rdflib import Graph, OWL

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent
EXTERNAL_DIR = BASE_DIR / "external"

ITEMS = [
    ("foodon", "foodon/foodon.owl", "xml", "FoodOn 粮油食品本体",
     "https://github.com/FoodOntology/foodon",
     "OWL 全量，覆盖加工链路与溯源；实测无中文标签，中文层需由 AGROVOC 提供"),
    ("apto", "apto/apto.ttl", "turtle", "APTO 农产品商品类型本体",
     "https://w3id.org/APTO",
     "区分原粮/油料/加工品/副产品，适配价格与商品分类建模"),
    ("valueflows", "valueflows/major-release-doc/VF-Release-1-0-0/all_vf.TTL", "turtle",
     "Valueflows 价值流本体", "https://github.com/valueflows/valueflows",
     "供应链交易、库存与价值流转，补齐购销调拨经济层"),
    ("agrovoc", "agrovoc/agrovoc_grain_oil_subset.ttl", "turtle",
     "AGROVOC 粮油术语子集", "https://agrovoc.fao.org/sparql",
     "按粮油术语清单从 SPARQL 端点抽取，中英文标签齐全"),
]

EXCLUDED = {
    "name": "kgap",
    "title": "KGAP 农产品价格知识图谱",
    "source": "https://github.com/AlmesCore/KGAP",
    "status": "excluded",
    "reason": "经确认仓库不可用，本轮及后续均不采用；价格实例层改为基于 APTO 分类与自有抓取数据构建",
}


def describe(name: str, rel_path: str, fmt: str, title: str,
             source: str, note: str) -> dict:
    """解析单个本体并汇总统计信息。"""
    path = EXTERNAL_DIR / rel_path
    raw = path.read_bytes()
    graph = Graph()
    graph.parse(data=raw, format=fmt)
    return {
        "name": name,
        "title": title,
        "source": source,
        "file": str(path).replace("\\", "/"),
        "format": fmt,
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "triples": len(graph),
        "classes": len(set(graph.subjects(None, OWL.Class))),
        "note": note,
    }


def main() -> None:
    """写出 ontology/manifest.json。"""
    entries = []
    for name, rel_path, fmt, title, source, note in ITEMS:
        path = EXTERNAL_DIR / rel_path
        if not path.exists():
            print(f"缺失 {path}，跳过")
            continue
        entry = describe(name, rel_path, fmt, title, source, note)
        entries.append(entry)
        print(f"{name}: {entry['triples']} 三元组, {entry['classes']} 类, "
              f"{entry['bytes'] / 1024:.0f} KB")

    manifest = {
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "items": entries + [EXCLUDED],
    }
    output = BASE_DIR / "manifest.json"
    output.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"清单已写入 {output}")


if __name__ == "__main__":
    main()