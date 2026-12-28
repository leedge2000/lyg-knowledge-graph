"""文档接入任务：解析 → 切分 → 抽取 → 入库。

职责边界：
    本模块是可运营的入库链路，与离线脚本的区别在于：
    任务状态可查、步骤可追、失败可隔离、结果带溯源。

LLM 抽取为可选步骤：
    配置了 LLM_API_KEY 才执行；未配置时条款照常入库，clause_type 留空待人工标注，
    不影响文档可检索。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from rdflib import RDF, Graph
from rdflib.namespace import SKOS

from .config import settings
from .document_parser import (
    ParseError,
    detect_category,
    parse_document_native,
    split_clauses,
)

# Semantica 的 LLM provider 不读取 set_provider 的 base_url/model，
# 只能通过 SDK 环境变量注入；此处统一设置，供实体感知切块使用。
if settings.llm_api_key:
    os.environ.setdefault("OPENAI_API_KEY", settings.llm_api_key)
os.environ.setdefault("OPENAI_BASE_URL", settings.llm_base_url)

BASE_DIR = Path(__file__).resolve().parent.parent
VOCAB_DIR = BASE_DIR / "ontology" / "vocab"
SOURCES_DIR = BASE_DIR / "sources"
RULE_VERSION = "ingest-rules-1.0.0"
AGENT_SPLIT = "lyg-splitter-v1"
AGENT_LLM = "lyg-llm-extractor"
PROMPT_VERSION = "clause-labeling-v1"
BATCH_SIZE = 5

STAGES = ("parse", "split", "persist", "extract")


def _now() -> str:
    """当前时间字符串。"""
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _log_step(cur, job_id: str, stage: str, status: str,
              error: str | None = None, started: float | None = None) -> None:
    """记录任务步骤。"""
    cur.execute(
        """INSERT INTO job_steps (job_id, stage, status, started_at, ended_at, error)
           VALUES (%s, %s, %s, now(), now(), %s)""",
        (job_id, stage, status, error))


def save_upload(file_bytes: bytes, original_name: str) -> tuple[Path, str]:
    """按内容指纹归档上传文件，返回（路径, sha256）。"""
    digest = hashlib.sha256(file_bytes).hexdigest()
    suffix = Path(original_name).suffix.lower()
    target_dir = SOURCES_DIR / digest[:2]
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{digest}{suffix}"
    if not target.exists():
        target.write_bytes(file_bytes)
    return target, digest


def ensure_schema() -> None:
    """补齐任务载荷列（幂等）。"""
    with psycopg.connect(settings.database_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "ALTER TABLE ingest_jobs ADD COLUMN IF NOT EXISTS payload jsonb DEFAULT '{}'::jsonb")
        conn.commit()


def create_job(file_path: Path, original_name: str, sha256: str,
               title: str) -> str:
    """登记导入任务，返回任务号。"""
    job_id = f"job-{uuid.uuid4().hex[:10]}"
    with psycopg.connect(settings.database_url, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO ingest_jobs
                       (id, source_type, category, status, progress, payload)
                   VALUES (%s, 'upload', 'policy', 'queued', %s, %s)""",
                (job_id,
                 json.dumps({"stage": "queued", "percent": 0}, ensure_ascii=False),
                 json.dumps({
                     "file_path": str(file_path),
                     "file_name": original_name,
                     "sha256": sha256,
                     "title": title,
                 }, ensure_ascii=False)))
        conn.commit()
    return job_id


def _update_job(cur, job_id: str, status: str, progress: dict,
                error: str | None = None) -> None:
    """更新任务状态。"""
    cur.execute(
        """UPDATE ingest_jobs
           SET status = %s, progress = %s, error = %s,
               finished_at = CASE WHEN %s IN ('succeeded','failed','partial')
                                  THEN now() ELSE finished_at END
           WHERE id = %s""",
        (status, json.dumps(progress, ensure_ascii=False), error, status, job_id))


def _load_vocab(prefix: str) -> tuple[dict, dict]:
    """加载词表：返回（标签集合, 别名到规范名）。"""
    from lyg_api.vocab_loader import load_all_concepts

    files = {
        "https://w3id.org/lyg/vocab/commodity/": "commodity.skos.ttl",
        "https://w3id.org/lyg/vocab/instrument/": "policy_instrument.skos.ttl",
        "https://w3id.org/lyg/vocab/clause_type/": "policy_instrument.skos.ttl",
    }
    filename = files.get(prefix)
    if not filename:
        return set(), {}

    accepted: set = set()
    alias: dict = {}
    for concept in load_all_concepts([filename], prefix=prefix):
        primaries = concept["pref_labels"]
        accepted |= set(primaries)
        canonical = sorted(primaries)[0] if primaries else None
        for label in concept["alt_labels"]:
            accepted.add(label)
            if canonical:
                alias.setdefault(label, canonical)
    return accepted, alias


def _entity_slug(label: str) -> str:
    """中文标签转稳定 slug（使用拼音不可行，改用标签本身的安全形式）。"""
    return re.sub(r"[^\w\u4e00-\u9fa5]", "", label)


def _call_llm(payload: list[dict], api_key: str, system_prompt: str) -> tuple[str, dict]:
    """调用兼容 OpenAI 的对话接口。"""
    body = {
        "model": settings.llm_model,
        "max_tokens": 2048,
        "temperature": 0,
        "thinking": {"type": "disabled"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
    }
    request = urllib.request.Request(
        f"{settings.llm_base_url}/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        data = json.loads(response.read())
    return data["choices"][0]["message"]["content"], {"model": data.get("model")}


def _parse_json_array(text: str) -> list[dict] | None:
    """解析模型输出中的 JSON 数组。"""
    cleaned = re.sub(r"^```(?:json)?\s*", "", text.strip())
    cleaned = re.sub(r"\s*```$", "", cleaned)
    start, end = cleaned.find("["), cleaned.rfind("]")
    if start < 0 or end < 0:
        return None
    try:
        parsed = json.loads(cleaned[start:end + 1])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, list) else None


def run_job(job_id: str) -> None:
    """执行导入任务。由后台任务调用，不抛异常给请求方。"""
    dsn = settings.database_url
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT payload FROM ingest_jobs WHERE id = %s", (job_id,))
            row = cur.fetchone()
        conn.commit()

    if not row:
        return

    payload = row["payload"] or {}
    file_path = Path(payload.get("file_path", ""))
    file_name = payload.get("file_name", file_path.name)
    sha256 = payload.get("sha256", "")
    title = payload.get("title") or file_name

    try:
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                _update_job(cur, job_id, "running", {"stage": "parse", "percent": 10})
            conn.commit()

        # ── 解析（原生优先，按格式择优）──
        text, blocks, parser_name = parse_document_native(file_path)
        category = detect_category(text, file_name)
        started = time.perf_counter()

        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                _log_step(cur, job_id, "parse", "succeeded")
                _update_job(cur, job_id, "running",
                            {"stage": "split", "percent": 30,
                             "chars": len(text), "category": category,
                             "parser": parser_name})
            conn.commit()

        # ── 切分：有条款编号用结构切分，否则用实体感知切块 ──
        clauses = split_clauses(text, blocks)
        split_mode = "clause"
        if clauses and not clauses[0]["clause_no"].startswith("第"):
            entity_chunks = _split_entity_aware(text)
            if entity_chunks:
                clauses = entity_chunks
                split_mode = "entity_aware"
            else:
                split_mode = "paragraph"
        if not clauses:
            raise ParseError("未切分出任何内容")

        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                _log_step(cur, job_id, "split", "succeeded")
                _update_job(cur, job_id, "running",
                            {"stage": "persist", "percent": 50,
                             "clauses": len(clauses), "category": category,
                             "parser": parser_name, "split_mode": split_mode})
            conn.commit()

        # ── 入库 ──
        doc_id = f"lyg-data:{category}/{sha256[:16]}"
        stats = {"documents": 0, "clauses": 0, "contents": 0, "prov": 0}
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO source_registry (id, source_name, authority_level, category)
                       VALUES ('src-upload', '用户上传', 'official', %s)
                       ON CONFLICT (id) DO NOTHING""", (category,))

                cur.execute("SELECT id FROM documents WHERE sha256 = %s", (sha256,))
                existing = cur.fetchone()
                if existing:
                    doc_id = existing["id"]
                    stats["duplicate"] = 1
                else:
                    cur.execute(
                        """INSERT INTO documents
                               (id, sha256, file_name, mime, category, source_id, title,
                                publisher, status, raw_path, properties)
                           VALUES (%s, %s, %s, %s, %s, 'src-upload', %s, '用户上传',
                                   '待确认', %s, %s)""",
                        (doc_id, sha256, file_name, file_path.suffix,
                         category, title, str(file_path),
                         json.dumps({"uploaded_at": _now(),
                                     "parse_chars": len(text)}, ensure_ascii=False)))
                    stats["documents"] = 1

                offset = 0
                # 重复上传时不再写入文本块，避免脏数据累积
                for block in ([] if stats.get("duplicate") else blocks):
                    cur.execute(
                        """INSERT INTO document_contents
                               (document_id, page_no, char_offset, text)
                           VALUES (%s, %s, %s, %s)""",
                        (doc_id, block["page"], offset, block["text"][:5000]))
                    offset += len(block["text"]) + 1
                    stats["contents"] += 1

                for index, clause in enumerate(clauses, start=1):
                    clause_id = f"{doc_id}/clause-{index:02d}"
                    cur.execute(
                        """INSERT INTO clauses
                               (id, document_id, clause_no, clause_text, clause_type,
                                char_start, char_end, page_no, review_state)
                           VALUES (%s, %s, %s, %s, NULL, %s, %s, %s, 'pending')
                           ON CONFLICT (id) DO NOTHING""",
                        (clause_id, doc_id, clause["clause_no"], clause["clause_text"],
                         clause["char_start"], clause["char_end"], clause["page"]))
                    if cur.rowcount:
                        stats["clauses"] += 1
                        cur.execute(
                            """INSERT INTO prov_records
                                   (entity_id, activity_id, agent_id, source_doc_id,
                                    page_no, char_offset, rule_version)
                               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                            (clause_id, job_id, AGENT_SPLIT, doc_id,
                             clause["page"], clause["char_start"], RULE_VERSION))
                        stats["prov"] += 1

                _log_step(cur, job_id, "persist", "succeeded")
                _update_job(cur, job_id, "running",
                            {"stage": "extract", "percent": 70,
                             "clauses": stats["clauses"], "category": category})
            conn.commit()

        # ── 可选：模型抽取 ──
        api_key = settings.llm_api_key
        extracted = {"labeled": 0, "rejected": 0, "skipped": 0}
        if api_key:
            extracted = _extract_clauses(dsn, job_id, doc_id, api_key)

        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                _log_step(cur, job_id, "extract",
                          "succeeded" if api_key else "skipped")
                _update_job(cur, job_id, "succeeded", {
                    "stage": "done", "percent": 100,
                    "category": category,
                    "parser": parser_name,
                    "split_mode": split_mode,
                    "documents": stats["documents"],
                    "clauses": stats["clauses"],
                    "contents": stats["contents"],
                    "labeled": extracted["labeled"],
                    "elapsed_ms": int((time.perf_counter() - started) * 1000),
                })
            conn.commit()

    except Exception as exc:  # 任务失败不抛给调用方
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                _log_step(cur, job_id, "failed", "failed", error=str(exc)[:400])
                _update_job(cur, job_id, "failed",
                            {"stage": "failed", "percent": 0},
                            error=f"{type(exc).__name__}: {exc}"[:400])
            conn.commit()


_ENTITY_PATTERN_CACHE: dict | None = None

DEFAULT_ORGANIZATIONS = {
    "国家粮食和物资储备局", "农业农村部", "国家统计局", "财政部",
    "海关总署", "国家发展改革委", "国家林业和草原局", "国家市场监督管理总局",
}


def _build_entity_patterns() -> dict:
    """用受控词表构造中文实体正则，供原生 regex NER 使用。

    原生 regex 方法默认使用英文正则，对中文识别为 0 实体；
    传入领域词典后，路名、机构、品种可被毫秒级识别，且不产生模型调用开销。
    """
    global _ENTITY_PATTERN_CACHE
    if _ENTITY_PATTERN_CACHE is not None:
        return _ENTITY_PATTERN_CACHE

    def alternation(labels: set) -> str:
        escaped = sorted((re.escape(label) for label in labels if label),
                         key=len, reverse=True)
        return "|".join(escaped)

    commodities, _ = _load_vocab("https://w3id.org/lyg/vocab/commodity/")
    instruments, _ = _load_vocab("https://w3id.org/lyg/vocab/instrument/")

    patterns = {}
    if commodities:
        patterns["COMMODITY"] = alternation(commodities)
    if instruments:
        patterns["INSTRUMENT"] = alternation(instruments)
    patterns["ORG"] = alternation(DEFAULT_ORGANIZATIONS)
    _ENTITY_PATTERN_CACHE = patterns
    return patterns


def _to_chunks(chunks) -> list[dict]:
    """把原生 Chunk 列表转为入库结构。"""
    results = []
    for index, chunk in enumerate(chunks, start=1):
        metadata = chunk.metadata or {}
        results.append({
            "clause_no": f"块{index}",
            "clause_text": chunk.text[:4000],
            "char_start": chunk.start_index,
            "char_end": chunk.end_index,
            "page": None,
            "entity_count": metadata.get("entity_count", 0),
        })
    return results


def _split_entity_aware(text: str) -> list[dict]:
    """实体感知切块：默认走词典 regex，毫秒级完成。

    LLM NER 实测单篇 1098 字需 89-116 秒（provider 走 instructor 重试），
    不适合作为默认路径。需要更强召回时，设置 LYG_ENTITY_CHUNK_MODE=llm 切换。
    """
    try:
        from semantica.split.kg_chunkers import EntityAwareChunker

        mode = os.environ.get("LYG_ENTITY_CHUNK_MODE", "regex").lower()
        if mode == "llm" and settings.llm_api_key:
            chunker = EntityAwareChunker(
                chunk_size=800,
                ner_method="llm",
                preserve_entities=True,
                provider="openai",
                model=settings.llm_model,
                # 必须显式传 base_url：provider 拿不到它时会走 instructor 的 TOOLS 模式，
                # 兼容端点普遍不支持该模式，表现为超时重试
                base_url=settings.llm_base_url,
            )
        else:
            chunker = EntityAwareChunker(
                chunk_size=800,
                ner_method="regex",
                preserve_entities=True,
                patterns=_build_entity_patterns(),
            )

        chunks = chunker.chunk(text)
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("实体感知切块失败，退化为段落切分: %s", exc)
        return []

    if not chunks:
        return []
    # 词典未命中任何实体时，切块退化为普通分段，交给调用方的段落聚合处理
    if not any((chunk.metadata or {}).get("entity_count") for chunk in chunks):
        return []
    return _to_chunks(chunks)


def _extract_clauses(dsn: str, job_id: str, doc_id: str, api_key: str) -> dict:
    """对本次入库的条款做模型标注，写入条款类型与关联实体。"""
    clause_types, clause_alias = _load_vocab("https://w3id.org/lyg/vocab/clause_type/")
    commodities, _ = _load_vocab("https://w3id.org/lyg/vocab/commodity/")
    instruments, _ = _load_vocab("https://w3id.org/lyg/vocab/instrument/")
    if not clause_types:
        return {"labeled": 0, "rejected": 0, "skipped": 0}

    system_prompt = (
        "你是粮油政策条款标注器。对每条条款输出 JSON 对象，字段：id、"
        "clause_type（只能取：" + "、".join(sorted(clause_types)) + "）、"
        "commodities（只能取：" + "、".join(sorted(commodities)) + "）、"
        "instruments（只能取：" + "、".join(sorted(instruments)) + "）。"
        "未涉及则空数组。只输出 JSON 数组。"
    )

    result = {"labeled": 0, "rejected": 0, "skipped": 0}
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT id, clause_no, clause_text FROM clauses
                   WHERE document_id = %s AND clause_type IS NULL ORDER BY id""",
                (doc_id,))
            rows = cur.fetchall()

    for start in range(0, len(rows), BATCH_SIZE):
        batch = rows[start:start + BATCH_SIZE]
        payload = [{"id": row["id"], "clause_no": row["clause_no"],
                    "text": row["clause_text"][:800]} for row in batch]
        try:
            text, meta = _call_llm(payload, api_key, system_prompt)
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning("LLM 标注批次失败，跳过 %d 条: %s", len(batch), exc)
            result["skipped"] += len(batch)
            continue
        items = _parse_json_array(text)
        if items is None:
            result["skipped"] += len(batch)
            continue

        by_id = {str(item.get("id")): item for item in items}
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                for row in batch:
                    item = by_id.get(row["id"])
                    if not item:
                        result["skipped"] += 1
                        continue
                    raw_type = item.get("clause_type")
                    clause_type = clause_alias.get(raw_type, raw_type)
                    if clause_type not in clause_types:
                        result["rejected"] += 1
                        continue
                    cur.execute("UPDATE clauses SET clause_type = %s WHERE id = %s",
                                (clause_type, row["id"]))
                    result["labeled"] += 1

                    cur.execute(
                        """INSERT INTO entities (id, entity_type, pref_label, properties)
                           VALUES (%s, 'lyg-policy:PolicyClause', %s, '{}'::jsonb)
                           ON CONFLICT (id) DO NOTHING""",
                        (row["id"], row["clause_text"][:60]))

                    for label, kind, rel_type in (
                            *[(value, "commodity", "lyg-policy:targets")
                              for value in (item.get("commodities") or [])],
                            *[(value, "instrument", "lyg-policy:uses_instrument")
                              for value in (item.get("instruments") or [])]):
                        entity_type = ("lyg:Commodity" if kind == "commodity"
                                       else "lyg-policy:PolicyInstrument")
                        target_id = f"lyg-data:{kind}/{_entity_slug(label)}"
                        cur.execute(
                            """INSERT INTO entities (id, entity_type, pref_label, properties)
                               VALUES (%s, %s, %s, '{}'::jsonb)
                               ON CONFLICT (id) DO NOTHING""",
                            (target_id, entity_type, label))
                        cur.execute(
                            """INSERT INTO relationships (id, source_id, target_id, rel_type)
                               VALUES (%s, %s, %s, %s)
                               ON CONFLICT (id) DO NOTHING""",
                            (f"{row['id']}--{rel_type.split(':')[-1]}--{target_id.rsplit('/', 1)[-1]}",
                             row["id"], target_id, rel_type))

                    cur.execute(
                        """INSERT INTO prov_records
                               (entity_id, activity_id, agent_id, source_doc_id,
                                prompt_version, model, output_raw)
                           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                        (row["id"], f"llm-{job_id}", AGENT_LLM, doc_id,
                         PROMPT_VERSION, settings.llm_model,
                         json.dumps(item, ensure_ascii=False)))
            conn.commit()

    return result