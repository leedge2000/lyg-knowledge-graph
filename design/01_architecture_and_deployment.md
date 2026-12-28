# 01 · 总体架构与部署拓扑

---

## 1. Semantica 能力盘点

设计前先明确哪些能力可直接复用、哪些需要扩展、哪些必须自研。这一节是后续工作量的依据。

### 1.1 可直接复用

| 能力 | Semantica 模块 | 在粮油项目中的用途 |
| --- | --- | --- |
| 文件接入 | `semantica.ingest.file_ingestor` | 政策 PDF/DOCX、年鉴 Excel 批量入库 |
| XML/API 接入 | `semantica.ingest.xml_ingestor`、`api_ingestor`、`public_api_ingestor` | 部委 XML 公告、行情 API 拉取 |
| 关系库接入 | `semantica.ingest.db_ingestor`（含 `db_ingestor` 方言适配） | 对接产业链平台既有业务库 |
| 文档解析与分块 | `semantica.parse`、`semantica.split` | 政策正文解析、条款级切分 |
| 实体/关系/事件抽取 | `semantica.semantic_extract` | 品种、地区、机构、指标名识别 |
| 本体生成与校验 | `semantica.ontology.ontology_generator`、`ontology_validator`、`owl_generator` | 粮油本体生成、SHACL 校验 |
| 词表管理 | `semantica.ontology.vocabulary`（SKOS） | 品种、地区、指标受控词表 |
| 图谱构建 | `semantica.kg.graph_builder`、`schema_mapper` | 抽取结果映射为图节点/边 |
| 实体消歧 | `semantica.kg.entity_resolver` | 企业同名、地区别名、品种异名合并 |
| 时间查询 | `semantica.kg.temporal_query`、`temporal_model` | 年鉴年度切片、行情时点回溯、演化分析 |
| 图分析 | `semantica.kg.centrality_calculator`、`community_detector`、`path_finder` | 品种关联强度、产业集聚、传导路径 |
| 属性图存储 | `semantica.graph_store.neo4j_store` | Neo4j 图副本读写 |
| 向量存储 | `semantica.vector_store.pgvector_store` | PostgreSQL 内 pgvector 向量索引 |
| 三元组存储 | `semantica.triplet_store`（Oxigraph 等） | RDF 导出、SPARQL 查询 |
| 溯源 | `semantica.provenance.ProvenanceManager` | PROV-O 实体/活动/代理三元组 |
| 冲突检测 | `semantica.conflicts.conflict_detector`、`conflict_resolver` | 多源指标值冲突识别 |
| 导出 | `semantica.export.neo4j_csv_exporter`、`rdf_exporter`、`owl_exporter` | 图副本同步、合规导出 |
| 流水线编排 | `semantica.pipeline.PipelineBuilder`、`pipeline_templates` | 导入→抽取→建图任务编排 |
| 后台任务 | `semantica.worker` | 长任务异步执行 |

### 1.2 需要扩展

| 缺口 | 扩展方式 |
| --- | --- |
| 粮油领域适配器（年鉴表头语义、政策条款编号规则） | 基于 `ingest`/`parse` 新增领域子类 |
| 中文分词与粮油术语词典 | 扩充 `semantic_extract` 的 NER 词典与规则 |
| 本体：粮油四子域 | 在 `ontology_generator` 产出基础上人工审定 |
| 时间粒度（年度/月度/日频） | 扩展 `temporal_model` 的时间粒度约定 |
| 增量更新判定 | 在 `conflicts` 之上新增版本比对逻辑 |

### 1.3 必须自研

| 缺口 | 原因 |
| --- | --- |
| `/api/v1` 业务服务层 | 上游 `semantica/server.py` 仅 3 个业务路由，不构成业务 API |
| PostgreSQL 业务库 | `ContextGraph` 是内存实现（`context_graph.py:4`），仅支持 JSON 落盘 |
| 图副本同步器 | 上游有 `neo4j_csv_exporter` 与 `Neo4jStore`，但无 SoR→图副本的增量同步机制 |
| 任务调度与重试 | `worker` 提供循环骨架，无队列、无重试策略 |
| 平台对接网关 | 产业链平台与垂直模型各自的鉴权与限流策略 |

> 结论：Semantica 提供的是"知识加工工具链"，本项目要交付的是"可运营的知识服务"。二者之间需要一个业务服务层，这是自研的主体工作量。

---

## 2. 总体架构

系统分为六层，自下而上：

```
┌───────────────────────────────────────────────────────────────┐
│ L6 应用层                                                      │
│   粮油全产业链平台   垂直领域 AI 模型   分析看板                │
└───────────────────────────┬───────────────────────────────────┘
                            │ REST / MCP
┌───────────────────────────┴───────────────────────────────────┐
│ L5 服务层（自研）                                               │
│   业务 API(/api/v1)   上下文检索   鉴权/限流   任务管理          │
│   Semantica Explorer(图谱工作台)   OpenAPI 文档                 │
└───────────────────────────┬───────────────────────────────────┘
                            │
┌───────────────────────────┴───────────────────────────────────┐
│ L4 知识存储层                                                   │
│   PostgreSQL（SoR：业务表/文档/抽取结果/版本/审计）              │
│   Neo4j（图副本）   pgvector（向量）   Oxigraph（RDF 导出）      │
└───────────────────────────┬───────────────────────────────────┘
                            │
┌───────────────────────────┴───────────────────────────────────┐
│ L3 知识加工层                                                   │
│   实体消歧  schema 映射  本体校验(SHACL)  冲突检测  溯源记录     │
└───────────────────────────┬───────────────────────────────────┘
                            │
┌───────────────────────────┴───────────────────────────────────┐
│ L2 抽取层                                                       │
│   文档解析  条款切分  NER  关系抽取  事件抽取  表格语义识别       │
│   （规则 + 词典为主，LLM 为可选增强）                            │
└───────────────────────────┬───────────────────────────────────┘
                            │
┌───────────────────────────┴───────────────────────────────────┐
│ L1 接入层                                                       │
│   文件(PDF/DOCX/Excel)  网页  部委API  业务库  情报源            │
└───────────────────────────────────────────────────────────────┘
```

### 2.1 为什么抽取以规则为主、LLM 为可选

- 政策条款、年鉴表头、指标口径属于**强结构化**内容，规则与词典的准确率高于通用 LLM；
- 抽取结果需要可复现、可审计，规则版本可版本化，LLM 输出受采样影响；
- 项目约束中"可追溯"要求每个事实指向证据原文，规则抽取天然带字符偏移；
- LLM 用于规则无法覆盖的长尾（如海外情报的语义摘要），并保留原文证据链。

### 2.2 存储职责划分

| 存储 | 角色 | 是否权威 | 丢失后果 |
| --- | --- | --- | --- |
| PostgreSQL | 系统记录，含文档原文、抽取结果、图谱结构、版本、审计 | **是** | 数据永久丢失 |
| Neo4j | 图查询副本，支撑多跳遍历与路径分析 | 否 | 可按 PG 重建 |
| pgvector | 向量索引，可按 PG 重建 | 否 | 可按 PG 重建 |
| Oxigraph | RDF 导出物，供 SPARQL 与对外交换 | 否 | 可按 PG 重建 |

**关键决策**：只有 PostgreSQL 是权威源。Neo4j 中的每个节点携带 `source_row_id`，同步器可据此校验一致性并全量重建。这样避免"两张图各说各话"的经典问题，也满足"可更新"。

---

## 3. 数据流

以一条政策文档为例，端到端链路：

```
1. 接入     下载/上传 → 计算文件指纹(sha256) → 登记 document 表
2. 解析     PDF/DOCX → 纯文本 + 页码/坐标 → 存入 document_content
3. 切分     按条款编号切分 → clause 表(含字符偏移)
4. 抽取     NER/规则 → 机构、品种、地区、指标、金额、时间
5. 映射     schema_mapper → 本体类与属性
6. 校验     SHACL 校验 → 不合规进入 review 队列
7. 消歧     entity_resolver → 与既有实体合并或新建
8. 落库     写入 entity / relationship / observation 表
9. 溯源     ProvenanceManager → 写入 prov 表(实体→活动→来源)
10. 同步    增量同步器 → 写 Neo4j 副本 + pgvector 向量
11. 发布     版本号递增 → 更新 current_version → 通知订阅方
```

每一步的中间产物都落 PG，因此任一步失败可断点续跑，这也是"可运行"与"可更新"的基础。

---

## 4. 检索设计

三类检索并联，由服务层编排：

| 检索方式 | 实现 | 适用问题 |
| --- | --- | --- |
| 关键词/全文 | PG `tsvector` + 中文分词 | "查找 2023 年大豆进口相关政策" |
| 向量语义 | pgvector（`PgVectorStore`） | "哪些政策涉及油脂加工产能约束" |
| 图遍历 | Neo4j 多跳查询 | "某品种的价格受哪些政策和事件影响" |

混合策略：先用图谱定位实体集合，再用向量在实体关联文档中排序，最后按证据完整度重排。返回结果必须带 `provenance_ref`，保证可追溯。

---

## 5. 部署拓扑

### 5.1 容器组成

| 容器 | 镜像/来源 | 端口 | 作用 |
| --- | --- | --- | --- |
| `api` | 本项目镜像（基于 semantica） | 8080 | 业务 REST 服务 |
| `worker` | 同一镜像，不同入口 | - | 抽取/建图/同步异步任务 |
| `explorer` | 同一镜像，`semantica-explorer` 入口 | 8123 | 图谱工作台（只读为主） |
| `postgres` | `pgvector/pgvector:pg16` | 5432 | SoR + 向量 |
| `neo4j` | `neo4j:5-community` | 7474/7687 | 图副本 |
| `scheduler` | 同一镜像（可选） | - | 周期抓取与增量同步 |

网络的划分：外部仅暴露 `api`（8080）与 `explorer`（8123）；`postgres`、`neo4j` 只在内部网络可达。

### 5.2 持久化卷

| 卷 | 挂载点 | 内容 |
| --- | --- | --- |
| `pgdata` | `/var/lib/postgresql/data` | 权威数据，必须备份 |
| `neo4jdata` | `/data` | 图副本，可重建 |
| `artifacts` | `/app/artifacts` | 解析中间产物、导出的 RDF/CSV |
| `sources` | `/app/sources` | 原始文件归档，按指纹分目录 |

备份策略：`pgdata` 每日全量 + 每小时 WAL 归档；`sources` 与 `artifacts` 纳入对象存储；`neo4jdata` 不备份（重建即可）。

### 5.3 资源建议（设计基线）

| 容器 | CPU | 内存 | 磁盘 |
| --- | --- | --- | --- |
| api | 2 核 | 2 GB | - |
| worker | 4 核 | 8 GB | - |
| postgres | 2 核 | 4 GB | 200 GB 起 |
| neo4j | 2 核 | 8 GB | 100 GB 起 |

worker 内存高于 api，因为文档解析与批量抽取是内存密集环节。

### 5.4 端口说明

本机当前 8000 端口已被其他程序占用（这是本地环境事实），因此设计统一采用：

- 业务 API：`8080`
- Explorer：`8123`
- Neo4j Browser：`7474`
- Neo4j Bolt：`7687`
- PostgreSQL：`5432`（仅内网）

---

## 6. 关键配置项

配置项按"为什么需要"分类，避免出现无人知道用途的开关。

| 配置项 | 作用 | 为什么需要 |
| --- | --- | --- |
| `SEMANTICA_API_KEY` | Explorer 与业务 API 的 `X-API-Key` 校验 | 上游 0.6.5 起受保护路由 fail-closed，不配置则全部 503 |
| `SEMANTICA_ALLOW_ANONYMOUS` | 允许匿名访问 | 仅限本地开发；生产必须关闭 |
| `DATABASE_URL` | PostgreSQL 连接串 | SoR 连接 |
| `NEO4J_URI` / `NEO4J_USER` / `NEO4J_PASSWORD` | 图副本连接 | 同步器与图查询 |
| `PGVECTOR_DIM` | 向量维度 | 必须与所选嵌入模型一致，否则索引失效 |
| `EMBEDDING_PROVIDER` / `EMBEDDING_MODEL` | 嵌入来源 | 决定是否依赖外部模型服务 |
| `LLM_PROTOCOL` / `LLM_BASE_URL` / `LLM_MODEL` | 模型接入协议、端点、模型标识 | 见 [05 §3](./05_llm_capability.md)，OpenAI 兼容协议换供应商不改代码 |
| `LLM_API_KEY` | 模型凭证 | 仅环境变量注入，不入库不入仓；未配置时降级为纯规则链路 |
| `LLM_THINKING` | 深度思考开关 | 抽取任务必须 `disabled`：实测开启时延 32.4s、关闭 2.6s，相差 12 倍 |
| `LLM_TEMPERATURE` | 生成温度 | 抽取任务固定为 0，保证结果可复现 |
| `EXTRACT_RULE_VERSION` | 规则集版本号 | 抽取结果可复现，版本变更需重跑并比对 |
| `SYNC_BATCH_SIZE` | 同步批大小 | 控制 Neo4j 写入事务规模 |
| `ALLOWED_ORIGINS` | CORS 白名单 | Explorer 与前端联调 |

### 6.1 降级策略

| 依赖缺失 | 系统行为 |
| --- | --- |
| 无 LLM Key | 仅规则抽取，事件摘要功能关闭，其余正常 |
| 无嵌入模型 | 关闭向量检索，保留关键词与图遍历 |
| Neo4j 不可用 | 图查询降级为 PG 递归查询，写入排队重试 |
| 外部行情 API 超时 | 任务标记 `partial`，保留上次成功数据并告警 |

这一节的意义在于：课题验收时若现场缺少外部模型服务，系统仍可运行并演示核心链路。

---

## 7. 与 Semantica 上游的关系

| 事项 | 约定 |
| --- | --- |
| 代码组织 | 业务代码置于独立目录，不修改 `semantica/` 包内文件 |
| 升级路径 | Semantica 版本升级只需回归工具链层用例，业务层不受影响 |
| 复用方式 | 以库方式调用（`from semantica.kg import ...`），不 fork |
| Explorer | 作为运维与演示工具保留，不作为业务数据入口 |

不修改上游包内文件，是为了避免后续升级时产生大范围冲突；领域逻辑全部通过继承与组合实现。