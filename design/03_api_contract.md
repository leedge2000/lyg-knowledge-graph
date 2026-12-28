# 03 · REST 接口契约

---

## 1. 通用约定

| 项 | 约定 |
| --- | --- |
| 基础路径 | `http://{host}:8080/api/v1` |
| 版本策略 | 路径版本；破坏性变更升 v2，v1 保留至少两个大版本周期 |
| 传输 | HTTPS（生产强制），JSON UTF-8 |
| 鉴权 | `X-API-Key`（服务间）或 `Authorization: Bearer <JWT>`（用户态） |
| 幂等 | 写操作接受 `Idempotency-Key` 头 |
| 追踪 | 响应返回 `X-Request-Id`，全链路日志可查 |
| 时间格式 | ISO 8601，带时区；仅日期用 `YYYY-MM-DD` |
| 分页 | `page`（从 1 起）+ `page_size`（默认 20，上限 200） |

### 1.1 统一响应包络

```json
{
  "code": 0,
  "message": "ok",
  "data": {},
  "request_id": "req-7f3a9c",
  "elapsed_ms": 42
}
```

- `code = 0` 表示成功；非 0 为业务错误码。
- 分页结果放在 `data.items`，附带 `data.page`、`data.total`。
- 出错时 `data` 为 `null`，`message` 为可读原因，不返回堆栈。

### 1.2 错误码

| code | HTTP | 含义 |
| --- | --- | --- |
| 0 | 200 | 成功 |
| 1001 | 400 | 参数校验失败 |
| 1002 | 401 | 未认证 |
| 1003 | 403 | 无权限 |
| 1004 | 404 | 资源不存在 |
| 1005 | 409 | 冲突（重复主键、版本冲突） |
| 1006 | 422 | 本体/SHACL 校验失败 |
| 2001 | 503 | 依赖不可用（Neo4j/LLM） |
| 2002 | 429 | 限流 |
| 5000 | 500 | 内部错误 |

`2001` 与 `5000` 的区别很重要：前者是**可降级**的外部依赖问题，调用方应重试或切换检索方式；后者是系统缺陷。

### 1.3 统一资源形态

所有实体遵循同一结构，便于前端与模型统一消费：

```json
{
  "id": "lyg-data:policy/DG-2023-015/clause-07",
  "type": "lyg-policy:PolicyClause",
  "labels": {"zh": "第七条", "en": null},
  "properties": {"clause_type": "要求", "clause_text": "..."},
  "valid_from": "2023-07-01T00:00:00+08:00",
  "valid_until": null,
  "recorded_at": "2023-06-28T10:12:00+08:00",
  "version": 3,
  "provenance_ref": "prov:activity/extract-20230628-001"
}
```

`version` 与 `provenance_ref` 是必返字段，调用方据此判断数据新鲜度与可追溯性。

---

## 2. 接口清单

| 分组 | 路径 | 方法 | 说明 |
| --- | --- | --- | --- |
| 元数据 | `/meta/ontology` | GET | 本体版本与命名空间 |
| 元数据 | `/meta/stats` | GET | 图谱规模统计 |
| 元数据 | `/meta/health` | GET | 依赖健康状态 |
| 实体 | `/entities/{id}` | GET | 单实体详情 |
| 实体 | `/entities` | GET | 按类型/属性检索实体 |
| 实体 | `/entities` | POST | 新建实体（内部管理用） |
| 实体 | `/entities/{id}` | PATCH | 更新实体 |
| 关系 | `/relationships` | GET | 关系检索 |
| 关系 | `/relationships` | POST | 新建关系 |
| 图 | `/graph/neighbors` | GET | N 跳邻域 |
| 图 | `/graph/paths` | GET | 两实体间路径 |
| 图 | `/graph/subgraph` | POST | 条件子图抽取 |
| 检索 | `/search` | POST | 混合检索 |
| 政策 | `/policies` | GET | 政策列表（按类型筛选） |
| 政策 | `/policies/{id}/clauses` | GET | 条款列表 |
| 指标 | `/indicators` | GET | 指标字典 |
| 指标 | `/indicators/{code}/series` | GET | 指标时间序列 |
| 时序 | `/temporal/snapshot` | GET | 业务时点快照 |
| 时序 | `/temporal/diff` | GET | 两版本差异 |
| 溯源 | `/provenance/{id}` | GET | 实体溯源链 |
| 追溯 | `/provenance/{id}/trace` | GET | 证据原文回指 |
| 导入 | `/ingest/jobs` | POST | 提交导入任务 |
| 导入 | `/ingest/jobs/{id}` | GET | 任务状态 |
| 导入 | `/ingest/jobs/{id}/retry` | POST | 重试失败任务 |
| 治理 | `/review/queue` | GET | 待人工复核队列 |
| 治理 | `/review/{id}/approve` | POST | 审核通过 |
| 治理 | `/conflicts` | GET | 冲突列表 |
| 上下文 | `/context/retrieve` | POST | 面向 AI 模型的结构化检索 |
| 导出 | `/export/rdf` | POST | 导出 RDF/OWL |

---

## 3. 核心接口定义

### 3.1 实体详情

`GET /entities/{id}`

```json
{
  "code": 0,
  "data": {
    "id": "lyg-data:commodity/soybean",
    "type": "lyg:Commodity",
    "labels": {"zh": "大豆", "en": "soybean"},
    "properties": {"commodity_code": "CN-SOY-01", "category": "油料"},
    "valid_from": null,
    "valid_until": null,
    "recorded_at": "2023-01-10T08:00:00+08:00",
    "version": 2,
    "provenance_ref": "prov:activity/init-vocab-001",
    "same_as": ["https://agrovoc.fao.org/.../c_7213"]
  },
  "request_id": "req-a1b2c3",
  "elapsed_ms": 12
}
```

`same_as` 暴露外部词表对齐，供调用方做跨库关联。

### 3.2 邻域查询

`GET /graph/neighbors?id={id}&depth=2&rel_types=lyg-policy:targets,lyg-econ:about_commodity&limit=200`

```json
{
  "code": 0,
  "data": {
    "center": "lyg-data:commodity/soybean",
    "nodes": [
      {"id": "lyg-data:policy/DG-2023-015/clause-07", "type": "lyg-policy:PolicyClause"},
      {"id": "lyg-data:commodity/soybean", "type": "lyg:Commodity"}
    ],
    "edges": [
      {"source": "lyg-data:policy/DG-2023-015/clause-07",
       "target": "lyg-data:commodity/soybean",
       "type": "lyg-policy:targets",
       "weight": 1.0}
    ],
    "truncated": false
  },
  "request_id": "req-d4e5f6",
  "elapsed_ms": 28
}
```

`depth` 上限 4。超过上限返回 `1001`，避免一次查询拖垮图副本。`truncated=true` 表示触及 `limit`，调用方应缩小范围。

### 3.3 指标时间序列

`GET /indicators/{code}/series?region=CN&commodity=soybean&from=2018-01&to=2024-12&include_revisions=true`

```json
{
  "code": 0,
  "data": {
    "indicator": {"code": "IMPORT_VOLUME", "name": "进口量", "unit": "万吨"},
    "caliber": "海关统计",
    "points": [
      {"period": "2023-01", "value": 912.4, "is_revised": false,
       "provenance_ref": "prov:activity/import-2024-02-01"},
      {"period": "2023-01", "value": 908.1, "is_revised": true,
       "superseded_at": "2024-03-15T00:00:00+08:00",
       "provenance_ref": "prov:activity/revise-2024-03-15"}
    ],
    "revision_count": 1
  },
  "request_id": "req-g7h8i9",
  "elapsed_ms": 35
}
```

`include_revisions=true` 时同一 period 可出现多条，按 `superseded_at` 区分新旧。默认只返回最新值。这是"可追溯"在接口层的直接体现。

### 3.4 业务时点快照

`GET /temporal/snapshot?as_of=2023-08-01T00:00:00%2B08:00&entity_type=lyg-policy:PolicyDocument&region=CN`

返回该业务时点下有效的全部实体。语义是"假如站在 2023 年 8 月看，图谱是什么样"。

### 3.5 版本差异

`GET /temporal/diff?entity_id={id}&from_version=2&to_version=3`

```json
{
  "code": 0,
  "data": {
    "entity_id": "lyg-data:observation/soybean-import-2023-CN",
    "changes": [
      {"field": "value", "old": 912.4, "new": 908.1,
       "changed_at": "2024-03-15T00:00:00+08:00",
       "changed_by": "revise-2024-03-15",
       "reason": "海关数据修订"}
    ]
  }
}
```

### 3.6 混合检索

`POST /search`

```json
{
  "query": "影响豆油进口的政策",
  "mode": "hybrid",
  "filters": {
    "types": ["lyg-policy:PolicyClause"],
    "region": "CN",
    "valid_at": "2023-08-01"
  },
  "top_k": 10,
  "min_score": 0.3
}
```

响应按可解释性组织：

```json
{
  "code": 0,
  "data": {
    "items": [
      {
        "entity": {"id": "lyg-data:policy/DG-2023-015/clause-07", "type": "lyg-policy:PolicyClause"},
        "score": 0.86,
        "score_detail": {"keyword": 0.72, "vector": 0.91, "graph": 0.80},
        "evidence": {"snippet": "对大豆进口实行关税配额管理……",
                     "source": "国发〔2023〕15号 第3页"},
        "provenance_ref": "prov:activity/extract-20230628-001"
      }
    ],
    "total": 1,
    "mode_used": "hybrid"
  }
}
```

`score_detail` 与 `evidence` 是硬性要求。只给一个分数不叫可解释检索。

### 3.7 溯源链

`GET /provenance/{id}`

```json
{
  "code": 0,
  "data": {
    "entity": "lyg-data:policy/DG-2023-015/clause-07",
    "chain": [
      {"type": "source", "id": "lyg-data:source/doc-9f2a",
       "file_name": "国发2023-15号.pdf", "sha256": "9f2a...",
       "retrieved_at": "2023-06-21T09:00:00+08:00",
       "url": "https://www.gov.cn/..."},
      {"type": "activity", "id": "prov:activity/extract-20230628-001",
       "rule_version": "extract-rules-1.4.2",
       "started_at": "2023-06-28T10:10:00+08:00",
       "ended_at": "2023-06-28T10:12:00+08:00"},
      {"type": "agent", "id": "prov:agent/extractor-v1", "role": "自动抽取"},
      {"type": "review", "id": "review/2023-0721", "reviewer": "业务审核组",
       "approved_at": "2023-07-21T15:30:00+08:00"}
    ]
  }
}
```

人工复核记录必须出现在链中。仅有机器抽取的记录，在合规场景下不足以采信。

### 3.8 资料原文回指

`GET /provenance/{id}/trace?page=3&offset=1240`

```json
{
  "code": 0,
  "data": {
    "source_id": "lyg-data:source/doc-9f2a",
    "page": 3,
    "offset": 1240,
    "length": 86,
    "text": "对大豆进口实行关税配额管理，配额内税率为1%……",
    "context_before": "……",
    "context_after": "……",
    "highlight_url": "/sources/doc-9f2a#page=3&offset=1240"
  }
}
```

该接口是"可追溯"的最终凭证：任何一条图谱结论都能回退到原文的具体位置。

### 3.9 导入任务

`POST /ingest/jobs`

```json
{
  "source_type": "file",
  "category": "policy",
  "files": [
    {"name": "国发2023-15号.pdf", "sha256": "9f2a...", "size": 184320}
  ],
  "options": {
    "split_strategy": "by_clause",
    "extract_profile": "policy_v2",
    "auto_publish": false
  }
}
```

`auto_publish=false` 是默认值：抽取结果先进复核队列，人工确认后才发布。自动化率再高，也不能让错误政策结论直接进入图谱。

响应返回 `job_id`，通过 `GET /ingest/jobs/{id}` 轮询：

```json
{
  "code": 0,
  "data": {
    "job_id": "job-20261119-0001",
    "status": "running",
    "progress": {"stage": "extract", "percent": 62},
    "counts": {"documents": 1, "clauses": 0, "entities": 0},
    "errors": []
  }
}
```

`status` 取值：`queued` / `running` / `partial` / `succeeded` / `failed` / `cancelled`。`partial` 表示部分文件失败，其余成功且已入库。

### 3.10 冲突与复核

`GET /conflicts?status=open`

```json
{
  "code": 0,
  "data": {
    "items": [
      {
        "conflict_id": "cfl-20261118-003",
        "entity_type": "lyg-econ:Observation",
        "subject": "soybean import volume 2023-01 CN",
        "values": [
          {"value": 912.4, "source": "海关统计", "authority_level": "official"},
          {"value": 905.0, "source": "行业协会", "authority_level": "association"}
        ],
        "suggested_resolution": "adopt_higher_authority",
        "status": "open"
      }
    ]
  }
}
```

系统给出建议但不自动裁决，最终以人工确认为准，并留下审批记录。这是知识治理与"自动合并"的界线。

---

## 4. 面向 AI 模型的上下文接口

垂直领域模型不应直接查 Cypher 或 SPARQL。提供一个语义化的上下文包接口：

`POST /context/retrieve`

```json
{
  "task": "分析大豆进口政策对压榨利润的影响",
  "entities": ["lyg-data:commodity/soybean"],
  "time_window": {"from": "2022-01", "to": "2024-12"},
  "token_budget": 4000,
  "include": ["policies", "observations", "events"],
  "require_provenance": true
}
```

响应：

```json
{
  "code": 0,
  "data": {
    "context_pack": {
      "summary": "2023 年起对大豆进口实行关税配额管理，同期进口量先升后降……",
      "entities": [{"id": "...", "label": "大豆", "type": "lyg:Commodity"}],
      "facts": [
        {"subject": "lyg-data:policy/DG-2023-015/clause-07",
         "predicate": "lyg-policy:targets",
         "object": "lyg-data:commodity/soybean",
         "evidence": "对大豆进口实行关税配额管理……",
         "provenance_ref": "prov:activity/extract-20230628-001"}
      ],
      "evidence": [
        {"source_id": "lyg-data:source/doc-9f2a", "page": 3,
         "snippet": "……配额内税率为1%……", "published_at": "2023-06-20"}
      ],
      "token_estimate": 3180
    },
    "coverage": {"entities_found": 12, "entities_requested": 1, "complete": true}
  }
}
```

设计要点：

| 要点 | 原因 |
| --- | --- |
| `token_budget` 由调用方给定 | 不同模型上下文窗口不同，服务端按预算裁剪并按证据强度排序 |
| 每条 fact 必带 `evidence` 与 `provenance_ref` | 模型输出需要可核验，否则无法用于严肃决策 |
| `coverage.complete=false` 时明确告知 | 避免模型在信息不全时给出确定结论 |
| 不做自然语言生成 | 该接口只提供结构化事实，生成由垂直模型完成，职责边界清晰 |

---

## 5. MCP 对接

Semantica 自带 MCP 服务（`semantica-mcp`）。面向垂直模型提供以下工具映射：

| MCP 工具 | 底层接口 | 用途 |
| --- | --- | --- |
| `search_knowledge` | `POST /search` | 混合检索 |
| `get_entity` | `GET /entities/{id}` | 实体详情 |
| `get_context` | `POST /context/retrieve` | 上下文包 |
| `trace_provenance` | `GET /provenance/{id}` | 溯源链 |

MCP 工具与 REST 接口共用同一鉴权与限流策略，不另开旁路，避免权限模型分裂。

---

## 6. 与产业链平台的对接约定

| 事项 | 约定 |
| --- | --- |
| 网络 | 平台与图谱服务同 VPC 内网互通，不经过公网 |
| 鉴权 | 平台以服务账号身份申请 `X-API-Key`，按季度轮换 |
| 数据流向 | 平台→图谱：业务库增量同步（只读账号）；图谱→平台：REST 查询 |
| 时效要求 | 查询类 P95 < 300ms；导入类异步，任务状态可查 |
| 失败处理 | 平台侧对 `2001` 做指数退避重试，对 `1004` 不重试 |
| 契约变更 | 新增字段向后兼容；删除/改义必须升版本并提前通知 |

---

## 7. 接口验收清单

| 编号 | 验收项 | 判定标准 |
| --- | --- | --- |
| A1 | OpenAPI 文档可访问 | `/docs` 返回完整 schema，无未描述端点 |
| A2 | 鉴权生效 | 无 Key 访问受保护接口返回 1002 |
| A3 | 统一包络 | 所有接口返回 `code/message/data/request_id` |
| A4 | 可追溯 | 任一实体查询返回非空 `provenance_ref` |
| A5 | 时序可用 | 指标序列接口返回修订记录 |
| A6 | 降级可用 | 关闭 Neo4j 后图查询返回 2001 而非 500 |
| A7 | 上下文包 | 返回 token 估算且不超过预算 ±10% |
| A8 | 幂等 | 相同 `Idempotency-Key` 重复提交不产生重复数据 |