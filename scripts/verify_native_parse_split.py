"""验证 Semantica 原生文档解析与实体感知切块能力。

对照对象：
    原生：semantica.parse.DocumentParser + semantica.split.EntityAwareChunker
    自研：lyg_api.document_parser（本项目为接入业务自写的解析与条款切分）

验证内容：
    1. 两者能否解析同一份 DOCX / HTML；
    2. 原生 EntityAwareChunker 在 pattern/regex NER 下是否可用；
    3. 分块粒度与实体边界保留效果的差异。

运行：
    .venv/Scripts/python.exe scripts/verify_native_parse_split.py
"""

from __future__ import annotations

import sys
import traceback
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
DOCX_PATH = BASE_DIR / "samples" / "test" / "upload_test.docx"
HTML_PATH = BASE_DIR / "samples" / "raw" / "policy" / "policy_01.html"


def section(title: str) -> None:
    print(f"\n{'=' * 70}\n{title}\n{'=' * 70}")


def verify_native_parse() -> None:
    """验证原生解析能力。"""
    section("1. 原生解析：semantica.parse.DocumentParser")
    try:
        from semantica.parse.document_parser import DocumentParser
    except Exception as exc:
        print(f"[失败] 无法导入 DocumentParser: {type(exc).__name__}: {exc}")
        return

    parser = DocumentParser()
    for path in (DOCX_PATH, HTML_PATH):
        if not path.exists():
            print(f"[跳过] 样本不存在: {path}")
            continue
        try:
            result = parser.parse_document(path)
            data = result if isinstance(result, dict) else vars(result)
            keys = list(data.keys())
            text = data.get("full_text") or data.get("text") or data.get("content") or ""
            blocks = data.get("blocks") or data.get("pages") or []
            print(f"[成功] {path.name}")
            print(f"   返回字段: {keys}")
            print(f"   文本长度: {len(str(text))} 字符，分块/分页: {len(blocks)}")
            preview = str(text)[:120].replace("\n", " ")
            print(f"   文本开头: {preview}")
        except Exception as exc:
            print(f"[失败] {path.name}: {type(exc).__name__}: {exc}")
            traceback.print_exc(limit=2)


def verify_entity_aware_chunking(text: str) -> None:
    """验证实体感知切块。"""
    section("2. 原生切块：semantica.split.EntityAwareChunker")
    try:
        from semantica.split.kg_chunkers import EntityAwareChunker
    except Exception as exc:
        print(f"[失败] 无法导入 EntityAwareChunker: {type(exc).__name__}: {exc}")
        return

    import os

    api_key = os.environ.get("ARK_API_KEY", "").strip()
    if api_key:
        try:
            from semantica.semantic_extract.config import config as sem_config
            sem_config.set_provider(
                "openai", api_key=api_key,
                model="doubao-seed-2-1-pro-260915",
                base_url="https://ark.cn-beijing.volces.com/api/plan/v3")
            print("[配置] 已注入 openai provider，供 llm NER 使用")
        except Exception as exc:
            print(f"[配置失败] {type(exc).__name__}: {exc}")
    else:
        print("[提示] 未设置 ARK_API_KEY，llm NER 分支可能不可用")

    for method in ("regex", "llm"):
        try:
            chunker = EntityAwareChunker(chunk_size=600, ner_method=method,
                                         preserve_entities=True,
                                         model="doubao-seed-2-1-pro-260915",
                                         provider="openai")
            chunks = chunker.chunk(text)
            print(f"[成功] ner_method={method}: 生成 {len(chunks)} 个块")
            for index, chunk in enumerate(chunks[:3], start=1):
                body = chunk.text.replace("\n", " ")
                print(f"   块{index}: 长度{len(chunk.text)} 位置{chunk.start_index}-{chunk.end_index}")
                print(f"         {body[:90]}")
                if chunk.metadata:
                    print(f"         metadata: {str(chunk.metadata)[:120]}")

        except Exception as exc:
            print(f"[失败] ner_method={method}: {type(exc).__name__}: {exc}")


def verify_own_pipeline(text: str) -> None:
    """对照自研实现。"""
    section("3. 自研对照：lyg_api.document_parser")
    try:
        from lyg_api.document_parser import split_clauses

        blocks = [{"page": None, "text": line.strip()}
                  for line in text.splitlines() if line.strip()]
        clauses = split_clauses(text, blocks)
        print(f"[自研] 切出 {len(clauses)} 个条款/段落")
        for clause in clauses[:3]:
            body = clause["clause_text"].replace("\n", " ")
            print(f"   {clause['clause_no']}: 长度{len(clause['clause_text'])} "
                  f"位置{clause['char_start']}-{clause['char_end']}")
            print(f"         {body[:90]}")
    except Exception as exc:
        print(f"[失败] 自研实现异常: {type(exc).__name__}: {exc}")


def main() -> None:
    """执行验证。"""
    verify_native_parse()

    text = ""
    if DOCX_PATH.exists():
        try:
            from semantica.parse.document_parser import DocumentParser

            result = DocumentParser().parse_document(DOCX_PATH)
            data = result if isinstance(result, dict) else vars(result)
            text = str(data.get("full_text") or data.get("text") or data.get("content") or "")
        except Exception:
            pass

    if not text:
        from lyg_api.document_parser import parse_document

        text, _ = parse_document(DOCX_PATH)
        print("\n[说明] 原生解析未产出文本，切块验证改用自研解析结果")

    if text:
        verify_entity_aware_chunking(text)
        verify_own_pipeline(text)


if __name__ == "__main__":
    main()