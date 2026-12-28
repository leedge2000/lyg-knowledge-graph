"""下载四类外部权威本体到 ontology/external/。

说明：
    FoodOn 与 APTO 通过 ghproxy 镜像访问 GitHub raw（直连受限）；
    Valueflows 用 release 归档包解压；
    AGROVOC 不下载全量，改由 fetch_agrovoc_subset.py 按需抽取。

运行：
    .venv/Scripts/python.exe ontology/fetch_external_ontologies.py
"""

import subprocess
import sys
import urllib.request
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent
EXTERNAL_DIR = BASE_DIR / "external"
MIRROR = "https://ghproxy.net/"

SOURCES = [
    ("foodon", "https://raw.githubusercontent.com/FoodOntology/foodon/master/foodon.owl",
     "foodon/foodon.owl"),
    ("apto", "https://raw.githubusercontent.com/AlmesCore/APTO/main/apto.ttl",
     "apto/apto.ttl"),
]
VALUEFLOWS_ARCHIVE = (
    "https://github.com/valueflows/valueflows/archive/refs/heads/master.tar.gz"
)
DOWNLOAD_TIMEOUT_SECONDS = 900


def download(name: str, url: str, target_rel: str) -> bool:
    """下载并写入目标文件，返回是否成功。"""
    target = EXTERNAL_DIR / target_rel
    target.parent.mkdir(parents=True, exist_ok=True)
    full_url = url if url.startswith(MIRROR) else f"{MIRROR}{url}"
    try:
        request = urllib.request.Request(full_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
            payload = response.read()
        target.write_bytes(payload)
        print(f"[{name}] {len(payload) / 1024 / 1024:.1f} MB -> {target}")
        return True
    except Exception as exc:
        print(f"[{name}] 失败: {type(exc).__name__}: {exc}")
        return False


def fetch_valueflows() -> bool:
    """下载并解压 Valueflows 归档。"""
    archive_path = EXTERNAL_DIR / "valueflows.tar.gz"
    target_dir = EXTERNAL_DIR / "valueflows"
    if not download("valueflows", VALUEFLOWS_ARCHIVE, "valueflows.tar.gz"):
        return False
    target_dir.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        ["tar", "-xzf", str(archive_path), "-C", str(target_dir), "--strip-components=1"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        print(f"[valueflows] 解压告警: {result.stderr.strip()[:200]}")
    archive_path.unlink(missing_ok=True)
    print(f"[valueflows] 已解压 -> {target_dir}")
    return True


def main() -> None:
    """依次下载全部外部本体。"""
    EXTERNAL_DIR.mkdir(parents=True, exist_ok=True)
    for name, url, target_rel in SOURCES:
        download(name, url, target_rel)
    fetch_valueflows()
    print("\nAGROVOC 子集请运行: python ontology/fetch_agrovoc_subset.py")
    print("清单请运行: python ontology/build_manifest.py")


if __name__ == "__main__":
    main()