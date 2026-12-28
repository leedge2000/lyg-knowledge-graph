"""批量合并重复实体（一次性数据清理）。

策略：
    1. 用 find_candidates 取高置信与中置信候选；
    2. 按连通关系聚类，处理三元以上重复（如 粮食 / 粮食作物 / grain）；
    3. 每组优先保留英文 slug 作为主实体（与词表 URI 一致），其余合并进来。

运行：
    .venv/Scripts/python.exe lyg_ingest/merge_duplicates.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from lyg_api.entity_resolution import find_candidates, merge_entities  # noqa: E402

DEFAULT_DSN = "postgresql://postgres:grain_kg_local_dev@127.0.0.1:5432/lyg_kg"
CHINESE = re.compile(r"[\u4e00-\u9fa5]")


class UnionFind:
    """简单并查集。"""

    def __init__(self) -> None:
        self.parent: dict = {}

    def find(self, item: str) -> str:
        self.parent.setdefault(item, item)
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def union(self, left: str, right: str) -> None:
        self.parent[self.find(left)] = self.find(right)


def pick_primary(ids: list[str]) -> str:
    """优先选择不含中文的 URI 作为主实体。"""
    ascii_ids = [item for item in ids if not CHINESE.search(item)]
    return sorted(ascii_ids or ids)[0]


def main() -> None:
    """执行批量合并。"""
    dsn = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DSN
    candidates = find_candidates(dsn)
    if not candidates:
        print("没有待合并候选")
        return

    uf = UnionFind()
    for candidate in candidates:
        uf.union(candidate["left"]["id"], candidate["right"]["id"])

    groups: dict = {}
    for candidate in candidates:
        for side in ("left", "right"):
            entity_id = candidate[side]["id"]
            groups.setdefault(uf.find(entity_id), set()).add(entity_id)

    merged_total = 0
    for members in groups.values():
        ids = sorted(members)
        if len(ids) < 2:
            continue
        primary = pick_primary(ids)
        duplicates = [item for item in ids if item != primary]
        try:
            result = merge_entities(dsn, primary, duplicates)
            merged_total += result["entities_superseded"]
            print(f"合并 {len(duplicates)} 个 -> {primary.rsplit('/', 1)[-1]} "
                  f"(关系迁移 {result['relationships_moved']})")
        except Exception as exc:
            print(f"跳过 {ids}: {type(exc).__name__}: {exc}")

    print(f"\n共合并 {merged_total} 个重复实体")


if __name__ == "__main__":
    main()