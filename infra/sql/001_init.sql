-- 粮油产业多维知识图谱 · PostgreSQL 初始化脚本
-- 目标库：lyg_kg（与既有 grain_kg 隔离，互不影响）
-- 设计依据：design/04_pipeline_and_plan.md §2
-- 说明：向量列暂用 real[]，待 pgvector 扩展可用后迁移

BEGIN;

-- ── 1. 数据源登记 ────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS source_registry (
    id               text PRIMARY KEY,
    source_name      text NOT NULL,
    authority_level  text NOT NULL DEFAULT 'official'
                     CHECK (authority_level IN ('official','international','research','media','association')),
    category         text NOT NULL
                     CHECK (category IN ('policy','econ','yearbook','global')),
    fetch_url        text,
    fetch_interval   text,
    enabled          boolean NOT NULL DEFAULT true,
    created_at       timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE source_registry IS '权威数据源清单，来源分级决定冲突采信优先级';

-- ── 2. 文档 ──────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS documents (
    id               text PRIMARY KEY,
    sha256           text NOT NULL UNIQUE,
    file_name        text,
    mime             text,
    category         text NOT NULL
                     CHECK (category IN ('policy','econ','yearbook','global')),
    source_id        text REFERENCES source_registry(id),
    doc_number       text,
    title            text,
    publisher        text,
    issued_date      date,
    effective_date   date,
    expiry_date      date,
    status           text,
    retrieved_at     timestamptz NOT NULL DEFAULT now(),
    recorded_at      timestamptz NOT NULL DEFAULT now(),
    raw_path         text,
    properties       jsonb NOT NULL DEFAULT '{}'::jsonb
);
COMMENT ON TABLE documents IS '原始文档登记。sha256 唯一约束是去重的第一道闸门';

-- ── 3. 文档文本块 ────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS document_contents (
    id               bigserial PRIMARY KEY,
    document_id      text NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_no          integer,
    char_offset      integer,
    text             text NOT NULL,
    bbox             jsonb
);
COMMENT ON TABLE document_contents IS '解析后的文本块，保留页码与字符偏移用于原文回指';

-- ── 4. 条款 ──────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS clauses (
    id               text PRIMARY KEY,
    document_id      text NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    clause_no        text NOT NULL,
    clause_text      text NOT NULL,
    clause_type      text CHECK (clause_type IS NULL OR clause_type IN ('禁止','要求','鼓励','授权','定义')),
    char_start       integer,
    char_end         integer,
    page_no          integer,
    review_state     text NOT NULL DEFAULT 'pending'
                     CHECK (review_state IN ('pending','approved','rejected','needs_review')),
    created_at       timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE clauses IS '政策条款。政策知识的最小粒度，clause_type 受 CHECK 约束强制枚举';

-- ── 5. 实体 ──────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS entities (
    id               text PRIMARY KEY,
    entity_type      text NOT NULL,
    pref_label       text,
    properties       jsonb NOT NULL DEFAULT '{}'::jsonb,
    valid_from       timestamptz,
    valid_until      timestamptz,
    recorded_at      timestamptz NOT NULL DEFAULT now(),
    version          integer NOT NULL DEFAULT 1,
    status           text NOT NULL DEFAULT 'active'
                     CHECK (status IN ('active','superseded','deprecated','draft')),
    trust_tier       text NOT NULL DEFAULT 'bronze'
                     CHECK (trust_tier IN ('quarantine','bronze','silver','gold'))
);
COMMENT ON TABLE entities IS '实体统一表。id 为 URI，属性放 jsonb 以支持类目演进';

-- ── 6. 关系 ──────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS relationships (
    id               text PRIMARY KEY,
    source_id        text NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    target_id        text NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    rel_type         text NOT NULL,
    weight           numeric NOT NULL DEFAULT 1.0,
    properties       jsonb NOT NULL DEFAULT '{}'::jsonb,
    valid_from       timestamptz,
    valid_until      timestamptz,
    recorded_at      timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE relationships IS '关系统一表，rel_type 取值对应 lyg 本体中的对象属性';

-- ── 7. 观测值 ────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS observations (
    id                  text PRIMARY KEY,
    indicator_code      text NOT NULL,
    region_id           text,
    commodity_id        text,
    period              text NOT NULL,
    value               numeric NOT NULL,
    unit                text,
    caliber             text NOT NULL,
    is_preliminary      boolean NOT NULL DEFAULT false,
    is_revised          boolean NOT NULL DEFAULT false,
    superseded_at       timestamptz,
    source_document_id  text REFERENCES documents(id),
    derived_from        text,
    recorded_at         timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE observations IS '指标观测值。caliber 必填，口径不明的数据不得入库';

-- ── 8. 政策扩展属性 ──────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS policies (
    id                   text PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
    doc_no               text,
    level                text CHECK (level IS NULL OR level IN ('国家级','部委级','地方级')),
    issued_date          date,
    effective_date       date,
    expiry_date          date,
    status               text CHECK (status IS NULL OR status IN ('现行','废止','修订','待确认')),
    supersedes_id        text,
    issuing_authority_id text
);
COMMENT ON TABLE policies IS '政策文件的扩展属性，与 documents 一对一';

-- ── 9. 贸易流 ────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS trade_flows (
    id                  text PRIMARY KEY,
    commodity_id        text,
    exporter_id         text,
    importer_id         text,
    period              text NOT NULL,
    volume              numeric NOT NULL CHECK (volume >= 0),
    value               numeric,
    flow_type           text NOT NULL DEFAULT 'import'
                        CHECK (flow_type IN ('import','export','re-export')),
    source_document_id  text REFERENCES documents(id),
    recorded_at         timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE trade_flows IS '全球贸易流，数量非负由 CHECK 强制';

-- ── 10. 导入任务 ─────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS ingest_jobs (
    id                text PRIMARY KEY,
    source_type       text NOT NULL,
    category          text NOT NULL,
    status            text NOT NULL DEFAULT 'queued'
                      CHECK (status IN ('queued','running','partial','succeeded','failed','cancelled')),
    progress          jsonb NOT NULL DEFAULT '{}'::jsonb,
    idempotency_key   text UNIQUE,
    error             text,
    created_at        timestamptz NOT NULL DEFAULT now(),
    started_at        timestamptz,
    finished_at       timestamptz
);
COMMENT ON TABLE ingest_jobs IS '导入任务。idempotency_key 保证重复提交不产生重复数据';

-- ── 11. 任务步骤 ─────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS job_steps (
    id               bigserial PRIMARY KEY,
    job_id           text NOT NULL REFERENCES ingest_jobs(id) ON DELETE CASCADE,
    stage            text NOT NULL,
    status           text NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending','running','succeeded','failed','skipped')),
    started_at       timestamptz,
    ended_at         timestamptz,
    error            text,
    attempt          integer NOT NULL DEFAULT 1
);
COMMENT ON TABLE job_steps IS '任务分步记录，支持断点续跑';

-- ── 12. 溯源 ─────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS prov_records (
    id               bigserial PRIMARY KEY,
    entity_id        text NOT NULL,
    activity_id      text,
    agent_id         text,
    source_doc_id    text,
    page_no          integer,
    char_offset      integer,
    rule_version     text,
    prompt_version   text,
    model            text,
    output_raw       text,
    confidence       numeric,
    recorded_at      timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE prov_records IS 'PROV-O 落地。模型调用亦记录 prompt 版本与原始输出，可完整复盘';

-- ── 13. 实体版本 ─────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS entity_versions (
    id               bigserial PRIMARY KEY,
    entity_id        text NOT NULL,
    version          integer NOT NULL,
    snapshot         jsonb NOT NULL,
    changed_at       timestamptz NOT NULL DEFAULT now(),
    changed_by       text,
    change_reason    text,
    UNIQUE (entity_id, version)
);
COMMENT ON TABLE entity_versions IS '版本快照。更新一律新增版本并设置时间边界，不做物理删除';

-- ── 14. 审计 ─────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS audit_log (
    id               bigserial PRIMARY KEY,
    actor            text,
    action           text NOT NULL,
    target_type      text,
    target_id        text,
    before           jsonb,
    after            jsonb,
    at               timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE audit_log IS '操作审计，记录字段级前后值';

-- ── 15. 冲突 ─────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS conflicts (
    id                    text PRIMARY KEY,
    entity_type           text,
    subject_key           text NOT NULL,
    values                jsonb NOT NULL,
    suggested_resolution  text,
    status                text NOT NULL DEFAULT 'open'
                          CHECK (status IN ('open','resolved','dismissed')),
    resolved_by           text,
    resolved_at           timestamptz,
    created_at            timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE conflicts IS '多源冲突记录。系统给建议不自动裁决，最终以人工确认为准';

-- ── 16. 复核队列 ─────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS review_queue (
    id               text PRIMARY KEY,
    entity_type      text,
    payload          jsonb NOT NULL,
    reason           text,
    status           text NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending','approved','rejected')),
    reviewer         text,
    reviewed_at      timestamptz,
    created_at       timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE review_queue IS '待人工复核。SHACL 校验失败与低置信度抽取进入此队列';

-- ── 17. 本体版本 ─────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS ontology_versions (
    id               text PRIMARY KEY,
    version          text NOT NULL,
    base_iri         text,
    published_at     timestamptz NOT NULL DEFAULT now(),
    notes            text,
    manifest         jsonb
);
COMMENT ON TABLE ontology_versions IS '本体版本登记，图谱数据记录其遵循的本体版本';

-- ── 索引 ─────────────────────────────────────────────────────────────────────
CREATE INDEX IF NOT EXISTS idx_documents_category_time ON documents (category, retrieved_at DESC);
CREATE INDEX IF NOT EXISTS idx_document_contents_doc ON document_contents (document_id, page_no);
CREATE INDEX IF NOT EXISTS idx_clauses_document ON clauses (document_id, clause_no);
CREATE INDEX IF NOT EXISTS idx_clauses_type ON clauses (clause_type);
CREATE INDEX IF NOT EXISTS idx_entities_type_time ON entities (entity_type, recorded_at DESC);
CREATE INDEX IF NOT EXISTS idx_entities_properties ON entities USING gin (properties);
CREATE INDEX IF NOT EXISTS idx_relationships_source ON relationships (source_id, rel_type);
CREATE INDEX IF NOT EXISTS idx_relationships_target ON relationships (target_id, rel_type);
CREATE INDEX IF NOT EXISTS idx_observations_series ON observations (indicator_code, region_id, period);
CREATE INDEX IF NOT EXISTS idx_observations_commodity ON observations (commodity_id, period);
CREATE INDEX IF NOT EXISTS idx_prov_entity ON prov_records (entity_id);
CREATE INDEX IF NOT EXISTS idx_ingest_jobs_status ON ingest_jobs (status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_review_queue_status ON review_queue (status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_conflicts_status ON conflicts (status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_target ON audit_log (target_type, target_id);

-- ── 初始本体版本 ─────────────────────────────────────────────────────────────
INSERT INTO ontology_versions (id, version, base_iri, notes, manifest)
VALUES ('lyg-ontology-0.1.0', '0.1.0', 'https://w3id.org/lyg/ontology',
        '六个核心本体 + 四个受控词表 + 四套外部对齐', NULL)
ON CONFLICT (id) DO NOTHING;

COMMIT;