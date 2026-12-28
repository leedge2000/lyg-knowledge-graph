# 04 · 数据管道、存储表结构与实施计划

---

## 1. 四类数据的接入链路

不同类别的数据形态差异大，不能共用一条流水线。分列为四条链路，在"落库"环节汇合。

### 1.1 政策法规链路

```
文件登记(指纹) → 版式解析 → 条款切分 → 要素抽取 → 效力判定 → 关联消歧 → 入库 → 复核
```

| 环节 | 关键处理 | 失败处理 |
| --- | --- | --- |
| 文件登记 | sha256 去重；登记来源 URL、抓取时间、HTTP 状态 | 重复文件直接跳过并记录 |
| 版式解析 | 保留页码与字符偏移；表格单独抽取 | 扫描件转光学识别，置信度低于阈值转人工 |
| 条款切分 | 按"第X条"规则切分，识别章节层级 | 无条款编号的文件降级为段落切分并标记 |
| 要素抽取 | 发文机关、文号、日期、品种、地区、政策工具、义务类型；规则未命中时由模型兜底（见 [05 §2](./05_llm_capability.md)） | 文号缺失则不自动发布 |
| 效力判定 | 识别"废止""自X日起施行""有效期至" | 无法判定时置为"待确认"，不默认有效 |
| 关联消歧 | 发文机关与既有机构合并；品种对齐词表 | 置信度低于 0.8 进复核队列 |

政策链路的成败点在**条款切分**。切分错误的条款会在后续所有关联中传播错误，因此该环节必须有抽样质检。

### 1.2 农业经济链路

```
接口/库表拉取 → 指标映射 → 口径校验 → 单位归一 → 观测值入库 → 修订比对
```

| 环节 | 关键处理 |
| --- | --- |
| 指标映射 | 源字段名 → `lyg-vocab:indicator` 概念，无法映射的进待办 |
| 口径校验 | 与既有序列口径比对，不一致则新建序列而非覆盖 |
| 单位归一 | 统一到基准单位（万吨、元/吨），保留原始值与原始单位 |
| 修订比对 | 同一 period 新值与旧值不一致时，旧值置 `superseded_at`，生成 diff 记录 |

单位归一必须保留原值。粮油数据中"蒲式耳/吨"的换算系数按品种不同，归一后丢失原值将无法回溯核对。

### 1.3 行业年鉴链路

```
年鉴登记 → 页面定位 → 表格识别 → 表头语义解析 → 维度展开 → 与指标序列对齐
```

| 环节 | 关键处理 |
| --- | --- |
| 表格识别 | 按页抽取表格，保留表格坐标与页码 |
| 表头语义 | 识别多层表头、合并单元格、跨页续表 |
| 维度展开 | 行列 -> 维度 + 度量，输出长表结构 |
| 序列对齐 | 与既有 `Observation` 比对口径，同口径则并入，否则新建序列 |

年鉴的典型问题是**跨年表结构漂移**（表号变化、指标新增、地区合并）。处理策略是以"序列定义"为锚点而非表结构，表结构变化只影响解析规则版本。

### 1.4 全球情报链路

```
源清单 → 周期抓取 → 语言识别/翻译 → 事件与数值抽取 → 来源分级 → 多源印证 → 入库
```

| 环节 | 关键处理 |
| --- | --- |
| 来源分级 | 官方 / 国际组织 / 研究机构 / 媒体，映射信任等级 |
| 数值抽取 | 抽取产量估计、贸易量、价格，标注预测型/初估/终估 |
| 多源印证 | 同一事实至少两个来源时提升信任等级，冲突时进冲突队列 |
| 时效标注 | 明确 `published_at` 与 `applicable_period` 的区别 |

海外情报的可信度必须有显式分级。把媒体推测与官方终估混在一起，会直接污染供需分析结论。

---

## 2. PostgreSQL 表结构设计

以"业务事实"为中心，而非以"抽取结果"为中心。核心表如下。

### 2.1 接入与原文

| 表 | 关键字段 | 说明 |
| --- | --- | --- |
| `source_registry` | `id`, `source_name`, `authority_level`, `category`, `fetch_url`, `fetch_interval` | 数据源清单 |
| `documents` | `id`, `sha256`(唯一), `file_name`, `mime`, `category`, `source_id`, `retrieved_at`, `status` | 原始文档 |
| `document_contents` | `id`, `document_id`, `page_no`, `text`, `bbox`, `char_offset` | 解析后的文本块 |
| `clauses` | `id`, `document_id`, `clause_no`, `clause_text`, `char_start`, `char_end`, `clause_type` | 条款 |

`documents.sha256` 唯一约束是去重的第一道闸门，任何重复抓取都不会产生重复知识。

### 2.2 知识主体

| 表 | 关键字段 | 说明 |
| --- | --- | --- |
| `entities` | `id`(URI), `entity_type`, `pref_label`, `properties`(jsonb), `valid_from`, `valid_until`, `recorded_at`, `version`, `status` | 实体统一表 |
| `relationships` | `id`, `source_id`, `target_id`, `rel_type`, `weight`, `properties`(jsonb), `valid_from`, `valid_until`, `recorded_at` | 关系统一表 |
| `observations` | `id`, `indicator_code`, `region_id`, `commodity_id`, `period`, `value`, `unit`, `caliber`, `is_preliminary`, `superseded_at` | 观测值 |
| `policies` | `id`, `doc_no`, `level`, `issued_date`, `effective_date`, `expiry_date`, `status`, `supersedes_id` | 政策扩展属性 |
| `trade_flows` | `id`, `commodity_id`, `exporter_id`, `importer_id`, `period`, `volume`, `value`, `flow_type` | 贸易流 |

实体与关系采用"统一表 + jsonb 属性"而非每类一张表。理由是粮油领域类目会持续演进，每类建表会导致迁移成本失控；代价是复杂属性的约束需要依赖 SHACL 校验而非数据库约束。

### 2.3 治理与追溯

| 表 | 关键字段 | 说明 |
| --- | --- | --- |
| `ingest_jobs` | `id`, `source_type`, `category`, `status`, `progress`, `created_at`, `finished_at`, `idempotency_key` | 导入任务 |
| `job_steps` | `id`, `job_id`, `stage`, `status`, `started_at`, `ended_at`, `error` | 任务分步，支持断点续跑 |
| `prov_records` | `id`, `entity_id`, `activity_id`, `agent_id`, `source_doc_id`, `page_no`, `char_offset`, `rule_version`, `recorded_at` | PROV-O 落地 |
| `entity_versions` | `id`, `entity_id`, `version`, `snapshot`(jsonb), `changed_at`, `changed_by`, `change_reason` | 版本快照 |
| `audit_log` | `id`, `actor`, `action`, `target_type`, `target_id`, `before`(jsonb), `after`(jsonb), `at` | 操作审计 |
| `conflicts` | `id`, `entity_type`, `subject_key`, `values`(jsonb), `suggested_resolution`, `status`, `resolved_by` | 冲突记录 |
| `review_queue` | `id`, `entity_type`, `payload`(jsonb), `reason`, `status`, `reviewer`, `reviewed_at` | 人工复核 |
| `ontology_versions` | `id`, `version`, `published_at`, `notes` | 本体版本 |

### 2.4 索引设计要点

| 索引 | 目的 |
| --- | --- |
| `documents(sha256)` 唯一 | 去重 |
| `entities(entity_type, recorded_at)` | 按类型分页与增量抽取 |
| `observations(indicator_code, region_id, period)` 复合 | 时间序列查询主力索引 |
| `relationships(source_id)`, `relationships(target_id)` | 双向遍历 |
| `prov_records(entity_id)` | 溯源查询 |
| `entities.properties` GIN | jsonb 属性过滤 |
| `document_contents` 全文索引（中文分词） | 关键词检索 |

`observations` 的复合索引是性能关键：指标序列查询占业务查询量的大头，没有该索引会在数据量上百万后出现秒级延迟。

### 2.5 SoR 与图副本的同步规则

| 规则 | 内容 |
| --- | --- |
| 写入顺序 | 先 PG 事务提交，再异步同步 Neo4j |
| 同步单位 | 按 `entity_id` 增量，携带 `version` |
| 幂等 | Neo4j 节点以 `id` 作为唯一键，重复同步覆盖同版本 |
| 校验 | 每夜抽样比对 PG 与 Neo4j 的节点/边计数与版本号 |
| 重建 | 提供全量重建命令，按 PG 分页批量写入 |
| 失败 | 同步失败不影响 PG 事务；进入 `sync_retry` 队列并告警 |

核心原则：**PG 提交即成功，图副本滞后可接受**。反过来（先写图再写库）会导致数据丢失且无法重建。

---

## 3. 更新机制

### 3.1 增量更新的判定

| 场景 | 判定依据 | 处理 |
| --- | --- | --- |
| 新文件 | sha256 不存在 | 全量处理 |
| 文件更新 | 同一 URL 但 sha256 变化 | 新旧版本并存，旧版标记失效时间 |
| 数值修订 | 同 period 值不同 | 旧值 `superseded_at`，保留修订链 |
| 条款修订 | 政策文号相同但内容变化 | 新建版本，`amends` 指向被修订条款 |
| 政策废止 | 出现废止文号 | 原文件 `valid_until` 置为该日期，不删除 |
| 词表变更 | 概念合并/废弃 | 迁移实例 URI，保留 `owl:deprecated` 与替代指向 |

"不删除"是硬性规则。任何知识更新都是新增版本加时间边界，物理删除会破坏历史查询能力。

### 3.2 版本发布流程

```
抽取 → 校验 → 复核 → 落库(draft) → 全量一致性检查 → 发布(current) → 同步图副本 → 通知订阅方
```

| 闸门 | 检查内容 | 不通过后果 |
| --- | --- | --- |
| 校验 | SHACL 约束 | 拒绝入库 |
| 复核 | 人工确认关键字段 | 停留 draft |
| 一致性 | 引用完整性、循环引用、时间倒挂 | 阻止发布 |
| 发布后 | 图副本同步结果 | 告警并重试 |

"时间倒挂"指 `valid_from` 晚于 `valid_until`，或修订记录的 `recorded_at` 早于被修订记录的 `recorded_at`。这类错误在人工录入中高频出现，必须自动拦截。

---

## 4. 实施计划

### 阶段 0：环境与骨架（1-2 周）

| 交付物 | 验收标准 |
| --- | --- |
| 容器编排（api/worker/postgres/neo4j/explorer） | `docker compose up` 后健康检查全部通过 |
| PG 建库脚本与迁移机制 | 空库可一键初始化为最新版本 |
| 粮油本体 v0.1 | 通过本体校验器；四大子域类与关系齐备 |
| 接口骨架与鉴权 | OpenAPI 可访问，鉴权用例通过 |

阶段 0 的完成标志是"空图谱能跑通一次写入与查询"，而不是"容器起来了"。

### 阶段 1：样例数据与纵向闭环（3-4 周）

| 交付物 | 验收标准 |
| --- | --- |
| 公开样例数据集（政策 30 篇、年鉴 2 册、指标序列 20 条、情报 50 条） | 数据来源可追溯，含抓取记录 |
| 政策法规全链路 | 文档→条款→实体→图→检索→溯源端到端可用 |
| 图谱工作台可用 | 可浏览政策条款与其关联品种、地区 |
| 溯源查询闭环 | 任一实体可回指到原文页码与字符位置 |

本阶段选择政策法规作为纵向样板，因为它的结构化程度适中、关联价值最高，且最能检验"条款级建模"这一关键设计。

### 阶段 2：三大类横向扩展（4-6 周）

| 交付物 | 验收标准 |
| --- | --- |
| 农业经济链路 | 指标序列可查、修订可追溯 |
| 行业年鉴链路 | 表格解析准确率达标，与指标序列对齐 |
| 全球情报链路 | 来源分级生效，多源冲突可检出 |
| 跨子域关联查询 | 政策→品种→价格传导链路可查 |

### 阶段 3：治理与更新（3-4 周）

| 交付物 | 验收标准 |
| --- | --- |
| 增量更新机制 | 同一数据源第二次导入不产生重复知识 |
| 冲突检测与复核流程 | 冲突可检出、可裁决、留痕 |
| 版本快照与时点查询 | 业务时点与记录时点查询结果符合预期 |
| 图副本重建 | 删除 Neo4j 数据后可全量重建且校验一致 |

### 阶段 4：平台与模型对接（3-4 周）

| 交付物 | 验收标准 |
| --- | --- |
| 产业链平台对接 | 平台侧完成一次真实查询调用并与既有业务数据对照 |
| 垂直模型上下文接口 | 模型可基于上下文包回答，且答案可追溯到证据 |
| MCP 工具接入 | 至少一个模型客户端通过 MCP 完成检索 |
| 接口压测报告 | 查询类 P95 达标 |

### 阶段 5：示范与验收（2 周）

| 交付物 | 验收标准 |
| --- | --- |
| 应用示范场景 | 至少 2 个可演示的业务场景 |
| 六可验收报告 | 逐条给出证据与截图 |
| 运维手册与数据字典 | 可交接给运维与业务方 |

---

## 5. 验收指标

### 5.1 六可量化标准

| 目标 | 指标 | 目标值 |
| --- | --- | --- |
| 可运行 | 全新环境部署耗时 | < 30 分钟，健康检查 100% 通过 |
| 可检索 | 混合检索 P95 响应时间 | < 300ms（10 万级实体） |
| 可检索 | 样例集检索准确率（人工标注 100 条） | 前 5 条命中率 ≥ 85% |
| 可关联 | 跨子域关联查询覆盖 | 四类间至少 6 种关联路径可查 |
| 可追溯 | 实体溯源覆盖率 | 100% 实体具备 PROV 记录 |
| 可追溯 | 原文回指可用率 | ≥ 98% 可定位到页码与字符偏移 |
| 可更新 | 重复导入去重率 | 100% |
| 可更新 | 增量更新后一致性校验 | 通过率 100% |
| 可接口调用 | OpenAPI 端点可用率 | 100% |
| 可接口调用 | 第三方调用示例 | 至少 2 个外部系统调用成功 |

### 5.2 数据质量指标

| 指标 | 目标值 | 测量方式 |
| --- | --- | --- |
| 条款切分准确率 | ≥ 95% | 抽样 100 份文件人工核对 |
| 实体识别准确率（品种/地区/机构） | ≥ 90% | 标注集评估 |
| 实体消歧合并准确率 | ≥ 95% | 抽样核对合并结果 |
| 指标口径冲突检出率 | 100% | 构造冲突用例 |
| 年鉴表格解析准确率 | ≥ 90% | 抽样核对单元格 |

口径冲突检出率设为 100% 而非百分比阈值，因为口径混用会导致分析结论错误，属于不可接受的错误类型。

---

## 6. 风险与对策

| 风险 | 影响 | 对策 |
| --- | --- | --- |
| 数据授权不清 | 无法合法使用原始资料 | 阶段 0 即完成数据合规清单，仅使用公开或已授权来源 |
| 条款切分规则覆盖不足 | 关联结论错误 | 规则版本化 + 抽样质检 + 低置信度转人工 |
| 多源口径不一致 | 分析结论失真 | 口径字段显式化，不一致不合并 |
| 中文分词与术语歧义 | 检索召回低 | 领域词典 + 同义词表 + 检索结果人工校准 |
| Neo4j 与 PG 不一致 | 查询结果与权威源不符 | 单向写入 + 每夜校验 + 可全量重建 |
| LLM 输出不稳定 | 抽取结果不可复现 | 默认规则链路，LLM 仅作增强并固化版本 |
| 图规模增长导致查询退化 | 响应超时 | 复合索引 + 查询深度上限 + 热点子图缓存 |
| 外部行情接口不可用 | 数据断更 | 保留上次成功数据 + 任务标记 partial + 告警 |

---

## 7. 与 Semantica 的具体衔接点

| 环节 | 调用方式 |
| --- | --- |
| 文件与 API 接入 | `semantica.ingest` 各 ingestor，领域适配器继承扩展 |
| 解析与切分 | `semantica.parse` + `semantica.split` |
| 抽取 | `semantica.semantic_extract`（规则/词典为主，LLM 可选） |
| 本体校验 | `semantica.ontology.ontology_validator`（SHACL） |
| 图谱构建 | `semantica.kg.graph_builder` + `schema_mapper` |
| 消歧 | `semantica.kg.entity_resolver` |
| 时间查询 | `semantica.kg.temporal_query` |
| 溯源 | `semantica.provenance.ProvenanceManager` |
| 冲突 | `semantica.conflicts.conflict_detector` / `conflict_resolver` |
| 图副本写入 | `semantica.graph_store.Neo4jStore` + `export.neo4j_csv_exporter` |
| 向量索引 | `semantica.vector_store.PgVectorStore` |
| RDF 导出 | `semantica.export.rdf_exporter` / `owl_exporter` |
| 任务编排 | `semantica.pipeline.PipelineBuilder` + `semantica.worker` |
| 工作台 | `semantica.explorer` |
| 模型接入 | `semantica_mcp` |

衔接原则：Semantica 负责"加工"，业务层负责"存储、契约、治理"。二者通过明确的数据边界解耦，Semantica 升级不影响业务契约。