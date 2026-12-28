"""业务 REST 服务入口。

接口契约见 design/03_api_contract.md：
    统一包络 code/message/data/request_id/elapsed_ms；
    依赖不可用返回业务码 2001 而非 500；
    未配置 Key 且未允许匿名时，受保护接口 fail-closed。
"""

from __future__ import annotations

import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import (BackgroundTasks, Depends, FastAPI, File, Header,
                     HTTPException, Query, Request, UploadFile)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .config import settings
from .db import (
    Database, accepted_entity_condition, accepted_observation_condition,
    accepted_provenance_condition,
)
from .entity_resolution import find_candidates, merge_entities, preview_merge
from .ingest_service import create_job, ensure_schema, run_job, save_upload
from .neo4j_client import Neo4jClient
from .search import SearchRequest, run_search

database = Database(settings.database_url)
graph = Neo4jClient(settings.neo4j_uri, settings.neo4j_user, settings.neo4j_password)

BUSINESS_TABLES = [
    "source_registry", "documents", "document_contents", "clauses",
    "entities", "relationships", "observations", "policies", "trade_flows",
    "ingest_jobs", "job_steps", "prov_records", "entity_versions",
    "audit_log", "conflicts", "review_queue", "ontology_versions",
]


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动时打开连接池，关闭时释放资源。"""
    database.open()
    graph.open()
    try:
        ensure_schema()
    except Exception:  # 迁移失败不应阻塞服务启动，上传时会再次尝试
        pass
    try:
        yield
    finally:
        graph.close()
        database.close()


app = FastAPI(
    title=settings.title,
    version=settings.version,
    description="粮油产业多维知识图谱业务服务，提供元数据、健康检查与图谱检索接口。",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
)

# FastAPI 默认输出 OpenAPI 3.1，本地化 Swagger UI 4.x 仅支持 3.0.x，
# 不降级会导致文档页报 "does not specify a valid version field"
app.openapi_version = "3.0.3"

# Explorer 前端（8123）与业务服务（8080）分属不同端口，需显式允许跨域
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:8123",
        "http://localhost:8123",
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    ],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/docs", include_in_schema=False)
def swagger_ui():
    """离线 Swagger UI：静态资源随服务提供，不依赖外部 CDN。"""
    return get_swagger_ui_html(
        openapi_url=app.openapi_url,
        title=f"{settings.title} - 接口文档",
        swagger_js_url="/static/swagger/swagger-ui-bundle.js",
        swagger_css_url="/static/swagger/swagger-ui.css",
        swagger_favicon_url="/static/swagger/favicon-32x32.png",
    )


@app.middleware("http")
async def request_context(request: Request, call_next):
    """注入请求号与计时，响应头回传 X-Request-Id；写操作自动审计。"""
    request.state.request_id = uuid.uuid4().hex[:12]
    request.state.started = time.perf_counter()
    response = await call_next(request)
    response.headers["X-Request-Id"] = request.state.request_id

    # 写操作自动审计（POST/PUT/DELETE）
    if request.method in ("POST", "PUT", "DELETE") and response.status_code < 400:
        try:
            import psycopg
            from psycopg.rows import dict_row as _dict_row
            with psycopg.connect(settings.database_url, row_factory=_dict_row,
                                 autocommit=True) as _conn:
                with _conn.cursor() as _cur:
                    _cur.execute(
                        """INSERT INTO audit_log (actor, action, target_type, target_id, at)
                           VALUES (%s, %s, %s, %s, now())""",
                        (request.client.host if request.client else "unknown",
                         request.method,
                         str(request.url.path),
                         request.state.request_id),
                    )
        except Exception:
            pass  # 审计失败不阻塞请求

    return response


def envelope(request: Request, data, code: int = 0, message: str = "ok") -> dict:
    """构造统一响应包络。"""
    elapsed = (time.perf_counter() - request.state.started) * 1000
    return {
        "code": code,
        "message": message,
        "data": data,
        "request_id": request.state.request_id,
        "elapsed_ms": round(elapsed, 2),
    }


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    """把框架异常也纳入统一包络。"""
    mapping = {401: 1002, 403: 1003, 404: 1004, 422: 1006, 429: 2002, 503: 2001}
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "code": mapping.get(exc.status_code, 5000),
            "message": str(exc.detail),
            "data": None,
            "request_id": getattr(request.state, "request_id", ""),
            "elapsed_ms": 0,
        },
    )


def require_api_key(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> None:
    """校验服务凭证。

    未配置 Key 且未显式允许匿名时拒绝访问，避免默认开放。
    """
    if settings.api_key:
        if x_api_key != settings.api_key:
            raise HTTPException(status_code=401, detail="未认证：X-API-Key 缺失或错误")
        return
    if not settings.allow_anonymous:
        raise HTTPException(
            status_code=503,
            detail="未配置 SEMANTICA_API_KEY，且未允许匿名访问；受保护接口已拒绝服务",
        )


@app.get("/api/v1/meta/health", summary="依赖健康检查")
def health(request: Request):
    """探测 PostgreSQL 与 Neo4j，任一不可用则状态降级。"""
    checks: dict = {}
    try:
        checks["postgres"] = database.ping()
    except Exception as exc:  # 依赖故障不应抛出 500
        checks["postgres"] = {"ok": False, "error": type(exc).__name__, "detail": str(exc)[:200]}
    try:
        checks["neo4j"] = graph.ping()
    except Exception as exc:
        checks["neo4j"] = {"ok": False, "error": type(exc).__name__, "detail": str(exc)[:200]}

    healthy = all(check.get("ok") for check in checks.values())
    checks["status"] = "ok" if healthy else "degraded"
    return envelope(request, checks)


@app.get("/api/v1/meta/stats", summary="图谱规模统计",
         dependencies=[Depends(require_api_key)])
def stats(request: Request):
    """统计业务表行数与图副本规模。"""
    try:
        counts = database.table_counts(BUSINESS_TABLES)
        quarantine = database.quarantine_counts()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL 不可用: {type(exc).__name__}")

    graph_stats: dict
    try:
        graph_stats = {"available": True, **graph.stats()}
    except Exception as exc:
        graph_stats = {"available": False, "error": type(exc).__name__}

    return envelope(request, {
        "tables": counts,
        "total_rows": sum(counts.values()),
        "quarantine": quarantine,
        "graph": graph_stats,
        "service_version": __version__,
    })


@app.get("/api/v1/meta/ontology", summary="本体版本",
         dependencies=[Depends(require_api_key)])
def ontology(request: Request):
    """返回已登记的本体版本。"""
    try:
        rows = database.fetch_all(
            "SELECT id, version, base_iri, published_at, notes "
            "FROM ontology_versions ORDER BY published_at DESC"
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL 不可用: {type(exc).__name__}")
    return envelope(request, {"items": rows, "count": len(rows)})

@app.get("/api/v1/meta/ontology/graph", summary="本体概念图谱",
         dependencies=[Depends(require_api_key)])
def ontology_graph(request: Request):
    """返回 Neo4j 中水稻经济本体概念节点（90类）与 SUBCLASS_OF 层级边。"""
    try:
        data = graph.ontology_graph()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Neo4j 不可用: {type(exc).__name__}")
    return envelope(request, data)

@app.get("/api/v1/entities", summary="实体检索",
         dependencies=[Depends(require_api_key)])
def list_entities(request: Request, entity_type: str | None = None,
                  page: int = 1, page_size: int = 20):
    """按类型分页检索实体。"""
    page = max(1, page)
    page_size = max(1, min(page_size, 200))
    offset = (page - 1) * page_size
    conditions = [accepted_entity_condition("e")]
    params_list: list = []
    if entity_type:
        conditions.append("e.entity_type = %s")
        params_list.append(entity_type)
    where = "WHERE " + " AND ".join(conditions)
    params = tuple(params_list)
    try:
        items = database.fetch_all(
            f"""SELECT e.id, e.entity_type, e.pref_label, e.properties, e.recorded_at, e.version, e.trust_tier
                FROM entities e {where} ORDER BY e.id LIMIT %s OFFSET %s""",
            params + (page_size, offset))
        total = database.fetch_one(
            f"SELECT count(*) AS n FROM entities e {where}", params)["n"]
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL 不可用: {type(exc).__name__}")
    return envelope(request, {"items": items, "page": page,
                              "page_size": page_size, "total": total})


@app.get("/api/v1/entities/{entity_id:path}", summary="实体详情",
         dependencies=[Depends(require_api_key)])
def get_entity(entity_id: str, request: Request):
    """返回单个实体及其溯源指针。"""
    try:
        row = database.fetch_one(
            f"""SELECT e.id, e.entity_type, e.pref_label, e.properties, e.valid_from, e.valid_until,
                      e.recorded_at, e.version, e.status, e.trust_tier
               FROM entities e WHERE e.id = %s AND {accepted_entity_condition('e')}""", (entity_id,))
        if row is None:
            raise HTTPException(status_code=404, detail="实体不存在")
        provenance = database.fetch_all(
            f"""SELECT activity_id, agent_id, source_doc_id, char_offset, rule_version,
                      prompt_version, model, recorded_at
               FROM prov_records p WHERE p.entity_id = %s
                 AND {accepted_provenance_condition('p')} ORDER BY p.id""", (entity_id,))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL 不可用: {type(exc).__name__}")
    return envelope(request, {"entity": row, "provenance": provenance})


@app.get("/api/v1/graph/neighbors", summary="邻域查询",
         dependencies=[Depends(require_api_key)])
def graph_neighbors(request: Request, entity_id: str = Query(alias="id"),
                    depth: int = 1, limit: int = 100):
    """从 Neo4j 图副本查询 N 跳邻域，depth 上限 3。"""
    if depth < 1 or depth > 3:
        raise HTTPException(status_code=400, detail="depth 必须为 1-3")
    limit = max(1, min(limit, 500))
    try:
        data = graph.neighbors(entity_id, depth=depth, limit=limit)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Neo4j 不可用: {type(exc).__name__}")
    if not data.get("found"):
        raise HTTPException(status_code=404, detail="实体不存在于图副本")
    return envelope(request, data)


@app.get("/api/v1/policies", summary="政策列表",
         dependencies=[Depends(require_api_key)])
def list_policies(request: Request, page: int = 1, page_size: int = 20):
    """列出已入库政策文件及其条款数。"""
    page = max(1, page)
    page_size = max(1, min(page_size, 200))
    offset = (page - 1) * page_size
    try:
        items = database.fetch_all(
            """SELECT d.id, d.title, d.doc_number, d.issued_date, d.status,
                      p.level,
                      (SELECT count(*) FROM clauses c WHERE c.document_id = d.id) AS clause_count
               FROM documents d
               LEFT JOIN policies p ON p.id = d.id
               WHERE d.category = 'policy'
               ORDER BY d.issued_date DESC NULLS LAST, d.id
               LIMIT %s OFFSET %s""", (page_size, offset))
        total = database.fetch_one(
            "SELECT count(*) AS n FROM documents WHERE category = 'policy'")["n"]
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL 不可用: {type(exc).__name__}")
    return envelope(request, {"items": items, "page": page,
                              "page_size": page_size, "total": total})


@app.get("/api/v1/policies/{doc_id:path}/clauses", summary="政策条款",
         dependencies=[Depends(require_api_key)])
def list_policy_clauses(doc_id: str, request: Request):
    """返回某份政策的全部条款及标注类型。"""
    try:
        rows = database.fetch_all(
            """SELECT id, clause_no, clause_text, clause_type, review_state
               FROM clauses WHERE document_id = %s ORDER BY id""", (doc_id,))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL 不可用: {type(exc).__name__}")
    if not rows:
        raise HTTPException(status_code=404, detail="政策不存在或无条款")
    return envelope(request, {"document_id": doc_id, "items": rows, "count": len(rows)})


@app.get("/api/v1/provenance/{entity_id:path}", summary="溯源链",
         dependencies=[Depends(require_api_key)])
def get_provenance(entity_id: str, request: Request):
    """返回某实体的全部溯源记录，含规则版本、模型与字符偏移。"""
    try:
        rows = database.fetch_all(
            f"""SELECT activity_id, agent_id, source_doc_id, page_no, char_offset,
                      rule_version, prompt_version, model, recorded_at
               FROM prov_records p WHERE p.entity_id = %s
                 AND {accepted_provenance_condition('p')} ORDER BY p.id""", (entity_id,))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL 不可用: {type(exc).__name__}")
    if not rows:
        raise HTTPException(status_code=404, detail="无溯源记录")
    return envelope(request, {"entity_id": entity_id, "items": rows, "count": len(rows)})

@app.post("/api/v1/search", summary="混合检索",
          dependencies=[Depends(require_api_key)])
def search(request: Request, payload: SearchRequest):
    """关键词 + 实体 + 图关联度融合检索，返回可解释的打分明细与原文片段。"""
    try:
        result = run_search(database, payload)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"检索失败: {type(exc).__name__}")
    return envelope(request, result)

@app.get("/api/v1/indicators", summary="指标字典",
         dependencies=[Depends(require_api_key)])
def list_indicators(request: Request):
    """从 observations 聚合指标列表（按 indicator_code 分组）。"""
    try:
        rows = database.fetch_all(
            f"""SELECT o.indicator_code AS code,
                      o.indicator_code AS id,
                      split_part(o.indicator_code, '.', 3) AS pref_label,
                      max(o.unit) AS unit,
                      max(o.caliber) AS caliber,
                      count(*) AS observation_count
               FROM observations o
               WHERE {accepted_observation_condition('o')}
               GROUP BY o.indicator_code
               HAVING count(*) >= 5
               ORDER BY observation_count DESC
               LIMIT 50""")
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL 不可用: {type(exc).__name__}")
    return envelope(request, {"items": rows, "count": len(rows)})


@app.get("/api/v1/indicators/{code}/series", summary="指标时间序列",
         dependencies=[Depends(require_api_key)])
def indicator_series(code: str, request: Request,
                     period_from: str | None = Query(default=None, alias="from"),
                     period_to: str | None = Query(default=None, alias="to"),
                     region: str | None = None):
    """返回指标时间序列，携带口径与修订标记。"""
    conditions = ["o.indicator_code = %s", accepted_observation_condition("o")]
    params: list = [code]
    if period_from:
        conditions.append("period >= %s")
        params.append(period_from)
    if period_to:
        conditions.append("period <= %s")
        params.append(period_to)
    if region:
        conditions.append("region_id = %s")
        params.append(region)

    sql = (f"SELECT id, period, value, unit, caliber, is_preliminary, is_revised, "
           f"superseded_at FROM observations o WHERE {' AND '.join(conditions)} ORDER BY period")
    try:
        rows = database.fetch_all(sql, tuple(params))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL 不可用: {type(exc).__name__}")
    if not rows:
        raise HTTPException(status_code=404, detail="指标不存在或无观测值")
    return envelope(request, {
        "indicator_code": code,
        "unit": rows[0]["unit"],
        "caliber": rows[0]["caliber"],
        "points": rows,
        "count": len(rows),
        "revision_count": sum(1 for row in rows if row["is_revised"]),
    })

MAX_UPLOAD_BYTES = 50 * 1024 * 1024


@app.post("/api/v1/ingest/upload", summary="上传文档并入库",
          dependencies=[Depends(require_api_key)])
async def upload_document(request: Request, background: BackgroundTasks,
                          file: UploadFile = File(...),
                          title: str | None = Query(default=None)):
    """接收文档并登记导入任务，解析与入库在后台执行。

    支持 pdf、docx、xlsx、html、txt、md。任务状态通过
    /api/v1/ingest/jobs/{job_id} 轮询。
    """
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="文件内容为空")
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="文件超过 50MB 上限")
    if not file.filename:
        raise HTTPException(status_code=400, detail="缺少文件名")

    try:
        path, sha256 = save_upload(content, file.filename)
        job_id = create_job(path, file.filename, sha256, title or file.filename)
    except Exception as exc:
        raise HTTPException(status_code=503,
                            detail=f"任务创建失败: {type(exc).__name__}")

    background.add_task(run_job, job_id)
    return envelope(request, {
        "job_id": job_id,
        "file_name": file.filename,
        "sha256": sha256,
        "size": len(content),
        "status": "queued",
    })


@app.get("/api/v1/ingest/jobs", summary="导入任务列表",
         dependencies=[Depends(require_api_key)])
def list_ingest_jobs(request: Request, page: int = 1, page_size: int = 20):
    """按时间倒序列出导入任务。"""
    page = max(1, page)
    page_size = max(1, min(page_size, 100))
    offset = (page - 1) * page_size
    try:
        items = database.fetch_all(
            """SELECT id, source_type, category, status, progress, error,
                      created_at, started_at, finished_at, payload ->> 'file_name' AS file_name
               FROM ingest_jobs
               ORDER BY created_at DESC
               LIMIT %s OFFSET %s""", (page_size, offset))
        total = database.fetch_one("SELECT count(*) AS n FROM ingest_jobs")["n"]
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL 不可用: {type(exc).__name__}")
    return envelope(request, {"items": items, "page": page,
                              "page_size": page_size, "total": total})


@app.get("/api/v1/ingest/jobs/{job_id}", summary="导入任务详情",
         dependencies=[Depends(require_api_key)])
def get_ingest_job(job_id: str, request: Request):
    """返回任务状态、进度与各步骤执行记录。"""
    try:
        job = database.fetch_one(
            """SELECT id, source_type, category, status, progress, error, payload,
                      created_at, started_at, finished_at
               FROM ingest_jobs WHERE id = %s""", (job_id,))
        if job is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        steps = database.fetch_all(
            """SELECT stage, status, started_at, ended_at, error
               FROM job_steps WHERE job_id = %s ORDER BY id""", (job_id,))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL 不可用: {type(exc).__name__}")

    payload = job.pop("payload", None) or {}
    return envelope(request, {
        "job": job,
        "steps": steps,
        "file_name": payload.get("file_name"),
        "sha256": payload.get("sha256"),
    })

class MergeRequest(BaseModel):
    """合并请求。"""

    primary_id: str
    duplicate_ids: list[str]


class PreviewRequest(BaseModel):
    """合并预览请求。"""

    primary_id: str
    duplicate_ids: list[str]


@app.get("/api/v1/entity-resolution/candidates", summary="重复实体候选",
         dependencies=[Depends(require_api_key)])
def list_merge_candidates(request: Request):
    """扫描同类型实体，返回疑似重复对及其置信依据。"""
    try:
        items = find_candidates(settings.database_url)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"候选扫描失败: {type(exc).__name__}")
    return envelope(request, {"items": items, "count": len(items)})


@app.post("/api/v1/entity-resolution/preview", summary="合并预览",
          dependencies=[Depends(require_api_key)])
def preview_entity_merge(request: Request, payload: PreviewRequest):
    """合并前查看两端的属性与关系数量。"""
    try:
        result = preview_merge(settings.database_url, payload.primary_id, payload.duplicate_ids)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"预览失败: {type(exc).__name__}")
    return envelope(request, result)


@app.post("/api/v1/entity-resolution/merge", summary="执行合并",
          dependencies=[Depends(require_api_key)])
def merge_entity(request: Request, payload: MergeRequest):
    """把重复实体合并到主实体，关系与业务外键一并重定向，操作可审计。"""
    if not payload.duplicate_ids:
        raise HTTPException(status_code=400, detail="缺少待合并实体")
    try:
        result = merge_entities(settings.database_url, payload.primary_id,
                                payload.duplicate_ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"合并失败: {type(exc).__name__}")
    return envelope(request, result)


# ============================================================
# 聚合分析端点
# ============================================================

@app.get("/api/v1/aggregate/by-region", summary="按区域聚合实体数",
         dependencies=[Depends(require_api_key)])
def aggregate_by_region(request: Request, limit: int = 50):
    """按区域（located_in 关系）分组统计实体数。"""
    limit = max(1, min(limit, 200))
    try:
        rows = database.fetch_all(
            """SELECT r.target_id AS region_id,
                      count(DISTINCT r.source_id) AS entity_count
               FROM relationships r
               WHERE r.rel_type = 'lyg:located_in'
               GROUP BY r.target_id
               ORDER BY entity_count DESC
               LIMIT %s""", (limit,))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"聚合查询失败: {type(exc).__name__}")
    return envelope(request, {"items": rows, "count": len(rows)})


@app.get("/api/v1/aggregate/by-type", summary="按实体类型统计",
         dependencies=[Depends(require_api_key)])
def aggregate_by_type(request: Request):
    """按 entity_type 分组统计实体数。"""
    try:
        rows = database.fetch_all(
            """SELECT entity_type, count(*) AS entity_count
               FROM entities
               GROUP BY entity_type
               ORDER BY entity_count DESC""")
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"类型统计失败: {type(exc).__name__}")
    return envelope(request, {"items": rows, "count": len(rows)})


@app.get("/api/v1/aggregate/disaster-summary", summary="灾害统计",
         dependencies=[Depends(require_api_key)])
def disaster_summary(request: Request):
    """按灾害类型统计受灾事件数。"""
    try:
        rows = database.fetch_all(
            """SELECT properties ->> 'disaster_type' AS disaster_type,
                      count(*) AS event_count
               FROM entities
               WHERE entity_type = 'lyg-agri:DisasterEvent'
               GROUP BY properties ->> 'disaster_type'
               ORDER BY event_count DESC""")
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"灾害统计失败: {type(exc).__name__}")
    return envelope(request, {"items": rows, "count": len(rows)})


# ============================================================
# 本体版本与 SHACL 校验端点
# ============================================================

@app.get("/api/v1/ontology/versions", summary="本体版本列表",
         dependencies=[Depends(require_api_key)])
def list_ontology_versions(request: Request):
    """返回本体版本历史。"""
    try:
        rows = database.fetch_all(
            """SELECT id, version, base_iri, published_at, notes
               FROM ontology_versions
               ORDER BY published_at DESC""")
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"版本查询失败: {type(exc).__name__}")
    return envelope(request, {"items": rows, "count": len(rows)})


@app.get("/api/v1/ontology/shacl-shapes", summary="SHACL 约束列表",
         dependencies=[Depends(require_api_key)])
def list_shacl_shapes(request: Request):
    """返回已加载的 SHACL shapes 约束摘要。"""
    from lyg_api.shacl_validator import load_shapes
    try:
        shapes = load_shapes()
        items = [
            {
                "target_class": tc,
                "property_count": len(props),
                "properties": [p["path"] for p in props],
            }
            for tc, props in sorted(shapes.items())
        ]
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"SHACL 加载失败: {type(exc).__name__}")
    return envelope(request, {"items": items, "count": len(items)})


# ============================================================
# 治理数据只读端点（audit_log / conflicts / entity_versions）
# ============================================================

@app.get("/api/v1/governance/audit-log", summary="审计日志列表",
         dependencies=[Depends(require_api_key)])
def list_audit_log(request: Request, limit: int = 50):
    """返回最近的写操作审计日志。"""
    sql = ("SELECT id, actor, action, target_type, target_id, at "
           "FROM audit_log ORDER BY at DESC LIMIT %s")
    try:
        rows = database.fetch_all(sql, (limit,))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL 不可用: {type(exc).__name__}")
    return envelope(request, {"items": rows, "count": len(rows)})


@app.get("/api/v1/governance/conflicts", summary="冲突记录列表",
         dependencies=[Depends(require_api_key)])
def list_conflicts(request: Request, limit: int = 50):
    """返回冲突记录（含已解决）。"""
    sql = ("SELECT id, entity_type, subject_key, values, suggested_resolution, "
           "status, resolved_by, resolved_at, created_at "
           "FROM conflicts ORDER BY resolved_at DESC NULLS LAST, created_at DESC LIMIT %s")
    try:
        rows = database.fetch_all(sql, (limit,))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL 不可用: {type(exc).__name__}")
    return envelope(request, {"items": rows, "count": len(rows)})


@app.get("/api/v1/governance/entity-versions", summary="实体版本快照列表",
         dependencies=[Depends(require_api_key)])
def list_entity_versions(request: Request, limit: int = 50):
    """返回实体合并前的版本快照。"""
    sql = ("SELECT id, entity_id, version, snapshot, change_reason, changed_at "
           "FROM entity_versions ORDER BY changed_at DESC LIMIT %s")
    try:
        rows = database.fetch_all(sql, (limit,))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL 不可用: {type(exc).__name__}")
    return envelope(request, {"items": rows, "count": len(rows)})


# ============================================================
# 数据导出端点（JSON / CSV 下载）
# ============================================================

import csv as _csv
import io as _io
import json as _json


def _download_headers(filename: str, media_type: str) -> dict:
    """构造带 UTF-8 文件名的下载响应头（RFC 5987，避免中文乱码）。"""
    from urllib.parse import quote
    return {
        "Content-Type": media_type,
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
    }


@app.get("/api/v1/export/entities.{ext}", summary="导出实体",
         dependencies=[Depends(require_api_key)])
def export_entities(ext: str, request: Request, entity_type: str | None = None,
                    limit: int = 5000):
    """导出实体为 JSON 或 CSV（默认 accepted 数据）。"""
    if ext not in ("json", "csv"):
        raise HTTPException(status_code=400, detail="仅支持 json 或 csv")
    limit = max(1, min(limit, 50000))
    conditions = [accepted_entity_condition("e")]
    params_list: list = []
    if entity_type:
        conditions.append("e.entity_type = %s")
        params_list.append(entity_type)
    where = "WHERE " + " AND ".join(conditions)
    try:
        rows = database.fetch_all(
            f"""SELECT e.id, e.entity_type, e.pref_label, e.properties,
                       e.recorded_at, e.version, e.trust_tier
                FROM entities e {where} ORDER BY e.id LIMIT %s""",
            tuple(params_list) + (limit,))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL 不可用: {type(exc).__name__}")

    if ext == "json":
        payload = _json.dumps(rows, ensure_ascii=False, default=str)
        return Response(content=payload,
                        headers=_download_headers("entities.json", "application/json; charset=utf-8"))

    # CSV：properties 序列化为字符串列，加 BOM 让 Excel 正确识别中文
    buf = _io.StringIO()
    writer = _csv.writer(buf)
    writer.writerow(["id", "entity_type", "pref_label", "properties", "recorded_at", "version", "trust_tier"])
    for r in rows:
        writer.writerow([
            r["id"], r["entity_type"], r["pref_label"],
            _json.dumps(r["properties"], ensure_ascii=False, default=str),
            r["recorded_at"], r["version"], r["trust_tier"],
        ])
    return Response(content=buf.getvalue().encode("utf-8-sig"),
                    headers=_download_headers("entities.csv", "text/csv; charset=utf-8"))


@app.get("/api/v1/export/graph.{ext}", summary="导出子图",
         dependencies=[Depends(require_api_key)])
def export_graph(ext: str, request: Request, entity_id: str = Query(...),
                 depth: int = 1, limit: int = 2000):
    """导出指定实体的邻域子图为 JSON（nodes + edges）。"""
    if ext != "json":
        raise HTTPException(status_code=400, detail="子图仅支持 json")
    depth = max(1, min(depth, 3))
    limit = max(1, min(limit, 5000))
    try:
        nodes = database.fetch_all(
            """WITH RECURSIVE walk AS (
                   SELECT e.id, e.entity_type, e.pref_label, 1 AS lvl
                   FROM entities e WHERE e.id = %s
                   UNION
                   SELECT e.id, e.entity_type, e.pref_label, w.lvl + 1
                   FROM walk w JOIN relationships r ON (r.source_id = w.id OR r.target_id = w.id)
                   JOIN entities e ON e.id = CASE WHEN r.source_id = w.id THEN r.target_id ELSE r.source_id END
                   WHERE w.lvl < %s
               )
               SELECT DISTINCT id, entity_type, pref_label FROM walk LIMIT %s""",
            (entity_id, depth, limit))
        ids = [n["id"] for n in nodes]
        edges = []
        if len(ids) > 1:
            placeholders = ",".join(["%s"] * len(ids))
            edges = database.fetch_all(
                f"""SELECT r.source_id, r.rel_type AS predicate, r.target_id, r.weight AS confidence
                    FROM relationships r
                    WHERE r.source_id IN ({placeholders}) AND r.target_id IN ({placeholders})
                    LIMIT %s""",
                tuple(ids) + tuple(ids) + (limit,))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL 不可用: {type(exc).__name__}")

    payload = _json.dumps({"nodes": nodes, "edges": edges}, ensure_ascii=False, default=str)
    return Response(content=payload,
                    headers=_download_headers(f"graph_{entity_id[-12:]}.json", "application/json; charset=utf-8"))


# ============================================================
# 异常检测（观测值离群分析）
# ============================================================

@app.get("/api/v1/analytics/outliers", summary="离群值检测",
         dependencies=[Depends(require_api_key)])
def detect_outliers(request: Request, threshold: float = 2.0, limit: int = 50):
    """基于 Z-score（|z| > threshold）检测观测值离群点。

    对每个指标计算均值与标准差，再标出偏离超过 threshold 个标准差的观测值。
    """
    threshold = max(1.0, min(threshold, 5.0))
    limit = max(1, min(limit, 200))
    try:
        # 按指标分组统计均值/标准差/数量
        stats = database.fetch_all(
            f"""SELECT indicator_code,
                       avg(value)::float AS mean,
                       stddev(value)::float AS std,
                       count(*) AS n
                FROM observations o
                WHERE {accepted_observation_condition('o')}
                GROUP BY indicator_code
                HAVING count(*) >= 5 AND stddev(value) > 0""")
        outliers = []
        for s in stats:
            mean = float(s["mean"])
            std = float(s["std"])
            if std <= 0:
                continue
            # 查该指标下的离群点
            rows = database.fetch_all(
                f"""SELECT id, indicator_code, period, value::float AS value, unit, region_id
                    FROM observations o
                    WHERE {accepted_observation_condition('o')}
                      AND indicator_code = %s
                      AND abs((value - %s) / %s) > %s
                    ORDER BY abs((value - %s) / %s) DESC
                    LIMIT %s""",
                (s["indicator_code"], mean, std, threshold,
                 mean, std, 5))
            for r in rows:
                r["z_score"] = round((float(r["value"]) - mean) / std, 2)
                r["mean"] = round(mean, 4)
                r["std"] = round(std, 4)
                outliers.append(r)
        outliers.sort(key=lambda x: abs(x["z_score"]), reverse=True)
        outliers = outliers[:limit]
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL 不可用: {type(exc).__name__}")
    return envelope(request, {"items": outliers, "count": len(outliers),
                              "threshold": threshold})


# ============================================================
# 关联推荐（共现分析：与当前实体共享邻居最多的实体）
# ============================================================

@app.get("/api/v1/recommend/related", summary="相关实体推荐",
         dependencies=[Depends(require_api_key)])
def recommend_related(request: Request, entity_id: str = Query(...),
                      limit: int = 10):
    """基于共现关系推荐与当前实体关联度最高的其他实体。

    算法：找出当前实体的所有邻居，再找出与这些邻居相连的其他实体，
    按共享邻居数排序——共享越多说明关联越紧密。
    """
    limit = max(1, min(limit, 30))
    try:
        # 第一步：找出当前实体的所有邻居
        neighbors = database.fetch_all(
            """SELECT DISTINCT
                   CASE WHEN r.source_id = %s THEN r.target_id ELSE r.source_id END AS neighbor_id
               FROM relationships r
               WHERE r.source_id = %s OR r.target_id = %s""",
            (entity_id, entity_id, entity_id))
        if not neighbors:
            return envelope(request, {"items": [], "count": 0})

        neighbor_ids = [n["neighbor_id"] for n in neighbors]
        # 第二步：找出与这些邻居相连的其他实体（排除自己和直接邻居）
        placeholders = ",".join(["%s"] * len(neighbor_ids))
        recommendations = database.fetch_all(
            f"""SELECT e.id, e.pref_label, e.entity_type,
                      count(DISTINCT r2.source_id) AS shared_neighbors
               FROM relationships r2
               JOIN entities e ON e.id = CASE
                   WHEN r2.source_id IN ({placeholders}) THEN r2.target_id
                   ELSE r2.source_id END
               WHERE (r2.source_id IN ({placeholders}) OR r2.target_id IN ({placeholders}))
                 AND e.id != %s
                 AND e.id NOT IN ({placeholders})
                 AND e.status = 'active'
               GROUP BY e.id, e.pref_label, e.entity_type
               ORDER BY shared_neighbors DESC
               LIMIT %s""",
            tuple(neighbor_ids) + tuple(neighbor_ids) + tuple(neighbor_ids) +
            (entity_id,) + tuple(neighbor_ids) + (limit,))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL 不可用: {type(exc).__name__}")
    return envelope(request, {"items": recommendations, "count": len(recommendations),
                              "seed": entity_id})