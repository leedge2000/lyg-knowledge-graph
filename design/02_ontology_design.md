# 02 · 本体设计

---

## 1. 设计原则

1. **复用标准**：政策与主体用 OWL，时间用 OWL-Time 语义，溯源直接用 PROV-O，词表用 SKOS，校验用 SHACL。不自造已有标准的轮子。
2. **条款优先**：政策知识的最小单元是条款而非文件。只标到文件级，无法回答"哪一条限制了豆油进口"。
3. **口径显式化**：统计指标必须携带口径（caliber）、单位、频率、来源，否则跨年跨源不可比。
4. **双时间轴**：业务时间与记录时间分离，这是"可追溯"与"可更新"的技术前提。
5. **源头可回指**：每个实例至少有一条指向原始证据（文件指纹 + 页码/字符偏移）的溯源边。

---

## 2. 命名空间与 URI 规范

| 前缀 | URI | 用途 |
| --- | --- | --- |
| `lyg:` | `https://w3id.org/lyg/ontology#` | 本项目类与属性 |
| `lyg-policy:` | `https://w3id.org/lyg/ontology/policy#` | 政策法规子本体 |
| `lyg-econ:` | `https://w3id.org/lyg/ontology/econ#` | 农业经济子本体 |
| `lyg-yearbook:` | `https://w3id.org/lyg/ontology/yearbook#` | 行业年鉴子本体 |
| `lyg-global:` | `https://w3id.org/lyg/ontology/global#` | 全球农业情报子本体 |
| `lyg-vocab:` | `https://w3id.org/lyg/vocab/` | SKOS 受控词表 |
| `lyg-data:` | 部署时确定的数据基址 | 实例 URI |
| `prov:` | `http://www.w3.org/ns/prov#` | 溯源 |
| `skos:` | `http://www.w3.org/2004/02/skos/core#` | 词表 |
| `time:` | `http://www.w3.org/2006/time#` | 时间 |
| `sh:` | `http://www.w3.org/ns/shacl#` | 校验 |
| `owl:` / `rdfs:` / `xsd:` | 标准 | 基础 |

实例 URI 规范：

```
lyg-data:{类型}/{业务主键}
lyg-data:policy/DG-2023-015
lyg-data:policy/DG-2023-015/clause-07
lyg-data:commodity/soybean
lyg-data:observation/soybean-import-2023-CN
lyg-data:tradeflow/2023-BR-CN-soybean
```

URI 中不使用中文与空格；中文名称存 `rdfs:label` 与 `skos:prefLabel`。业务主键的选择必须保证**跨库稳定**，不用自增 ID，避免重建时 URI 漂移。

---

## 3. 顶层通用模型

| 类 | 关键属性 | 说明 |
| --- | --- | --- |
| `lyg:Organization` | `legal_name`, `org_type`, `country`, `unified_code` | 企业、协会、机构 |
| `lyg:Person` | `name`, `title`, `affiliation` | 仅在有公开信息来源时建模 |
| `lyg:Region` | `region_code`, `level`, `parent_region` | 国家/省/市/产区，采用 GB/T 2260 与 ISO 3166 |
| `lyg:Commodity` | `commodity_code`, `category`, `aliases` | 粮油品种，见 §5 词表 |
| `lyg:TimePeriod` | `start`, `end`, `granularity` | 年度/季度/月度/日 |
| `lyg:UnitOfMeasure` | `symbol`, `conversion_to_base` | 万吨、元/吨、蒲式耳等 |
| `lyg:Quantity` | `numeric_value`, `unit`, `qualifier` | 带单位的数值对象 |

`lyg:Quantity` 独立成类的原因：粮油数据中"1200 万吨""1200 万蒲式耳"数值相同但语义不同，把单位和数值绑在一起可避免单位丢失导致的计算错误。

---

## 4. 四大子域本体

### 4.1 政策法规子域

| 类 | 关键属性 | 说明 |
| --- | --- | --- |
| `lyg-policy:PolicyDocument` | `doc_number`, `title`, `level`, `issued_date`, `effective_date`, `expiry_date`, `status` | 政策文件，`level` 取值国家级/部委级/地方级 |
| `lyg-policy:PolicyClause` | `clause_number`, `clause_text`, `clause_type` | 条款，`clause_type` 取值禁止/要求/鼓励/授权/定义 |
| `lyg-policy:IssuingAuthority` | `authority_name`, `authority_level` | 发文机关，作为 `prov:Agent` 的子类 |
| `lyg-policy:PolicyTarget` | `target_type` | 作用对象：品种、地区、主体、行为 |
| `lyg-policy:PolicyInstrument` | `instrument_type`, `intensity` | 政策工具：收储、补贴、关税、配额、许可、禁限 |

关系：

| 关系 | 定义域 → 值域 | 说明 |
| --- | --- | --- |
| `lyg-policy:issued_by` | PolicyDocument → IssuingAuthority | 发文机关 |
| `lyg-policy:has_clause` | PolicyDocument → PolicyClause | 文件包含条款 |
| `lyg-policy:targets` | PolicyClause → PolicyTarget | 条款作用对象 |
| `lyg-policy:uses_instrument` | PolicyClause → PolicyInstrument | 采用的政策工具 |
| `lyg-policy:supersedes` | PolicyDocument → PolicyDocument | 废止/替代 |
| `lyg-policy:amends` | PolicyDocument → PolicyClause | 修订具体条款 |
| `lyg-policy:cites` | PolicyClause → PolicyDocument | 引用上位文件 |
| `lyg-policy:applies_in` | PolicyClause → Region | 适用地域 |

条款级建模的价值体现在：`supersedes` 与 `amends` 必须落到条款粒度，否则一次修订会让整份文件"失效"，导致历史查询失真。

### 4.2 农业经济子域

| 类 | 关键属性 | 说明 |
| --- | --- | --- |
| `lyg-econ:EconomicIndicator` | `indicator_code`, `name`, `unit`, `caliber`, `frequency` | 指标定义 |
| `lyg-econ:Observation` | `period`, `value`, `is_preliminary`, `is_revised` | 观测值，`is_revised` 标记修订 |
| `lyg-econ:SupplyDemandBalance` | `marketing_year`, `production`, `consumption`, `ending_stocks` | 供需平衡表 |
| `lyg-econ:MarketPrice` | `price_type`, `price_quote`, `trading_venue` | 价格，`price_type` 分现货/期货/到岸价 |
| `lyg-econ:EconomicPolicyLink` | - | 描述性节点，连接政策与经济结果 |

关系：

| 关系 | 定义域 → 值域 |
| --- | --- |
| `lyg-econ:observes` | Observation → EconomicIndicator |
| `lyg-econ:observed_in` | Observation → Region |
| `lyg-econ:about_commodity` | Observation → Commodity |
| `lyg-econ:derived_from` | Observation → Observation |
| `lyg-econ:priced_at` | MarketPrice → Commodity |
| `lyg-econ:quoted_in` | MarketPrice → Region |
| `lyg-econ:balances` | SupplyDemandBalance → Commodity |

**口径（caliber）字段是经济子域的核心**。同一指标"大豆产量"，统计局口径与 USDA 口径不同，若不在模型中显式区分，跨源合并会产生错误结论。口径不一致的观测值之间只允许建立 `derived_from` 或 `comparable_with` 关系，不允许直接合并为一条序列。

### 4.3 行业年鉴子域

| 类 | 关键属性 | 说明 |
| --- | --- | --- |
| `lyg-yearbook:Yearbook` | `year`, `publisher`, `edition`, `isbn` | 年鉴实体 |
| `lyg-yearbook:StatisticalTable` | `table_number`, `title`, `page_range` | 统计表 |
| `lyg-yearbook:TableDimension` | `dimension_name`, `hierarchy` | 表维度：地区、品种、指标 |
| `lyg-yearbook:Measure` | `measure_name`, `unit` | 度量列 |
| `lyg-yearbook:SeriesDefinition` | `series_code`, `definition_text` | 序列定义与口径说明 |

关系：

| 关系 | 定义域 → 值域 |
| --- | --- |
| `lyg-yearbook:published_by` | Yearbook → Organization |
| `lyg-yearbook:contains_table` | Yearbook → StatisticalTable |
| `lyg-yearbook:has_dimension` | StatisticalTable → TableDimension |
| `lyg-yearbook:has_measure` | StatisticalTable → Measure |
| `lyg-yearbook:yields_observation` | StatisticalTable → Observation |

年鉴处理的实质是把二维表格还原为"维度 + 度量 + 观测值"三元结构，再与 `lyg-econ:Observation` 对齐。这样年鉴数据与经济指标数据进入同一个时间序列体系，而不是两套孤立数据。

### 4.4 全球农业情报子域

| 类 | 关键属性 | 说明 |
| --- | --- | --- |
| `lyg-global:IntelligenceSource` | `source_name`, `authority_level`, `country`, `update_frequency` | 情报源，`authority_level` 分官方/国际组织/研究机构/媒体 |
| `lyg-global:CountryProfile` | `country_code`, `production_share`, `export_capacity` | 国别画像 |
| `lyg-global:ProductionEstimate` | `marketing_year`, `estimate_value`, `estimate_type` | 产量估计，区分预测/初估/终估 |
| `lyg-global:TradeFlow` | `volume`, `value`, `period`, `flow_type` | 贸易流 |
| `lyg-global:MarketEvent` | `event_type`, `start_date`, `end_date`, `severity` | 事件：干旱、出口禁令、关税调整、物流中断 |

关系：

| 关系 | 定义域 → 值域 |
| --- | --- |
| `lyg-global:reports_on` | IntelligenceSource → Observation / MarketEvent |
| `lyg-global:estimates` | ProductionEstimate → Commodity |
| `lyg-global:exports_from` | TradeFlow → Region |
| `lyg-global:imports_to` | TradeFlow → Region |
| `lyg-global:affects` | MarketEvent → Commodity / MarketPrice / TradeFlow |
| `lyg-global:corroborated_by` | Observation → IntelligenceSource | 多源印证 |

`authority_level` 直接映射到 Semantica 的信任分级（quarantine/bronze/silver/gold），用于检索时的可信度加权。

---

## 5. 跨子域关联模型

"可关联"是本课题的核心诉求，因此跨子域边必须是一等公民，而不是事后补的关联表。

```
政策法规                  农业经济                全球情报
PolicyClause ──targets──▶ Commodity ◀──estimates── ProductionEstimate
     │                       ▲                        │
     │ uses_instrument       │ about_commodity        │ affects
     ▼                       │                        ▼
PolicyInstrument        Observation ──observes──▶ MarketEvent
     │                       │                        │
     │ applies_in            │ observed_in            │ imports_to
     ▼                       ▼                        ▼
   Region ◀───────────── Region ◀─────────────── TradeFlow
```

典型可回答的问题：

| 问题 | 路径 |
| --- | --- |
| 某进口限制政策影响了哪些品种和地区 | PolicyClause → targets → Commodity → about_commodity → Observation → observed_in → Region |
| 某国干旱如何传导至国内价格 | MarketEvent → affects → TradeFlow → imports_to → Region → MarketPrice |
| 某指标的历史修订轨迹 | Observation → derived_from → Observation（按 recorded_at 排序） |
| 年鉴数据与经济指标是否同源 | StatisticalTable → yields_observation → Observation → observes → EconomicIndicator |

---

## 6. 双时间轴建模

粮油数据的特点是"事实会变"：产量初值会修订，政策会延期，价格会回补。因此每个实例携带两组时间：

| 属性 | 含义 | 示例 |
| --- | --- | --- |
| `lyg:valid_from` | 业务生效时间 | 政策 2023-07-01 生效 |
| `lyg:valid_until` | 业务失效时间 | 2025-06-30 到期 |
| `lyg:recorded_at` | 系统写入时间 | 2023-06-28T10:12:00+08:00 |
| `lyg:superseded_at` | 被新版本取代的系统时间 | 2024-01-05T09:00:00+08:00 |

基于此支持两类查询：

| 查询类型 | 语义 | 用途 |
| --- | --- | --- |
| `as_of_business` | 按业务时间切片 | "2023 年 8 月时，该政策是否有效" |
| `as_of_recorded` | 按系统时间回溯 | "2023 年底系统里记录的大豆产量是多少" |

两者差异正是"可追溯"的证明：能回答"当时我们依据的是什么数据"，而不只是"现在数据是什么"。

Semantica 的 `kg/temporal_query.py` 已提供 `query_at_time`、`query_time_range`、`analyze_evolution`、`find_temporal_paths`，本设计的时间粒度约定在其之上扩展（年度/季度/月度/日频）。

---

## 7. 溯源模型（PROV-O）

每个事实都必须能回答四个问题：谁、何时、从哪、经何处理。直接采用 PROV-O：

| PROV 概念 | 本项目映射 |
| --- | --- |
| `prov:Entity` | 政策、条款、观测值、图谱节点 |
| `prov:Activity` | 一次抽取任务、一次同步任务、一次修订 |
| `prov:Agent` | 发文机关、数据发布机构、系统账号 |
| `prov:wasGeneratedBy` | 观测值 → 抽取任务 |
| `prov:wasDerivedFrom` | 修订值 → 原值；图副本节点 → PG 行 |
| `prov:wasAttributedTo` | 观测值 → 发布机构 |
| `prov:generatedAtTime` | 记录时间 |
| `prov:invalidatedAtTime` | 被取代的时间 |

溯源记录的粒度要求：

- 文件级：文件指纹、下载 URL、抓取时间、HTTP 状态；
- 段落级：页码、字符偏移、原文片段哈希；
- 抽取级：规则集版本、模型版本、置信度；
- 变更级：字段旧值、新值、操作人、审批单号。

`ProvenanceManager` 提供 `track_entity`、`track_relationship`、`track_chunk`、`track_property_source` 四个入口，正好覆盖上述四级。

---

## 8. SHACL 约束

约束的作用是"在入库前拦住坏数据"，而不是事后报告。最小约束集：

### 8.1 政策条款

```turtle
lyg-policy:PolicyClauseShape
    a sh:NodeShape ;
    sh:targetClass lyg-policy:PolicyClause ;
    sh:property [
        sh:path lyg-policy:clause_number ;
        sh:minCount 1 ;
        sh:datatype xsd:string ;
        sh:maxLength 32 ;
    ] ;
    sh:property [
        sh:path lyg-policy:belongs_to_document ;
        sh:minCount 1 ;
        sh:class lyg-policy:PolicyDocument ;
    ] ;
    sh:property [
        sh:path lyg-policy:clause_text ;
        sh:minCount 1 ;
        sh:minLength 5 ;
    ] .
```

### 8.2 观测值

```turtle
lyg-econ:ObservationShape
    a sh:NodeShape ;
    sh:targetClass lyg-econ:Observation ;
    sh:property [
        sh:path lyg-econ:observes ;
        sh:minCount 1 ;
        sh:class lyg-econ:EconomicIndicator ;
    ] ;
    sh:property [
        sh:path lyg-econ:observed_in ;
        sh:minCount 1 ;
        sh:class lyg:Region ;
    ] ;
    sh:property [
        sh:path lyg-econ:period ;
        sh:minCount 1 ;
        sh:datatype xsd:gYearMonth ;
    ] ;
    sh:property [
        sh:path lyg-econ:value ;
        sh:minCount 1 ;
        sh:datatype xsd:decimal ;
    ] ;
    sh:property [
        sh:path lyg:unit ;
        sh:minCount 1 ;
        sh:class lyg:UnitOfMeasure ;
    ] .
```

### 8.3 贸易流

```turtle
lyg-global:TradeFlowShape
    a sh:NodeShape ;
    sh:targetClass lyg-global:TradeFlow ;
    sh:property [
        sh:path lyg-global:volume ;
        sh:minCount 1 ;
        sh:datatype xsd:decimal ;
        sh:minInclusive 0 ;
    ] ;
    sh:property [
        sh:path lyg-global:exports_from ;
        sh:minCount 1 ;
    ] ;
    sh:property [
        sh:path lyg-global:imports_to ;
        sh:minCount 1 ;
    ] ;
    sh:property [
        sh:path lyg-global:flow_period ;
        sh:minCount 1 ;
    ] .
```

### 8.4 约束的落点

| 时机 | 行为 |
| --- | --- |
| 抽取后、入库前 | 校验失败则不写图谱，写入 `review_queue`，附校验报告 |
| 更新后、发布前 | 全量校验当前版本，失败则阻止版本发布 |
| 周期性 | 每夜全量校验，生成数据质量报告 |

---

## 9. 词表设计（SKOS）

| 词表 | 规模（设计基线） | 内容 |
| --- | --- | --- |
| `lyg-vocab:commodity` | 40-60 | 小麦、玉米、稻谷、大豆、油菜籽、花生、葵花籽、棉籽；及其加工品：豆油、菜籽油、花生油、棕榈油、葵花籽油、豆粕、菜粕 |
| `lyg-vocab:region` | 300+ | 国家（ISO 3166）、中国省级（GB/T 2260）、主要产区 |
| `lyg-vocab:indicator` | 150+ | 播种面积、单产、产量、进口量、出口量、消费量、库存、价格指数 |
| `lyg-vocab:policy_instrument` | 20 | 收储、轮换、补贴、关税、配额、许可证、禁限、标准 |
| `lyg-vocab:event_type` | 15 | 干旱、洪涝、霜冻、出口禁令、关税调整、物流中断、罢工 |

词表管理要求：

- 每个概念具有 `skos:prefLabel`（中文）、`skos:altLabel`（别名/英文/缩写）、`skos:broader`（层级）；
- 概念变更走提案—审批—发布流程（`ontology` 模块已有 `propose`/`approve`/`publish` 接口可直接复用）；
- 废弃概念保留 URI，标记 `owl:deprecated`，并指向替代概念，避免历史数据断链。

---

## 10. 本体文件组织

```
ontology/
├── lyg-core.ttl              顶层通用模型
├── lyg-policy.ttl            政策法规
├── lyg-econ.ttl              农业经济
├── lyg-yearbook.ttl          行业年鉴
├── lyg-global.ttl            全球情报
├── lyg-shapes.ttl            SHACL 约束
├── vocab/
│   ├── commodity.skos.ttl
│   ├── region.skos.ttl
│   ├── indicator.skos.ttl
│   └── policy_instrument.skos.ttl
├── alignments/
│   ├── agrovoc.ttl           AGROVOC 对齐
│   ├── apto.ttl              APTO 对齐
│   ├── valueflows.ttl        Valueflows 对齐
│   └── foodon.ttl            FoodOn 对齐
└── external/                 外部权威本体（不入版本库，由脚本下载）
    ├── foodon/foodon.owl
    ├── apto/apto.ttl
    ├── valueflows/.../all_vf.TTL
    └── agrovoc/agrovoc_grain_oil_subset.{json,ttl}
```

### 10.1 外部本体分工（已导入并验证）

| 本体 | 承担职责 | 不承担 |
| --- | --- | --- |
| FoodOn | 产品分类、加工工艺、从田间到餐桌的链路 | 中文术语（实测无 `zh` 标签） |
| AGROVOC | 中文术语层、多语标签、上层概念体系 | 加工工艺细节 |
| APTO | 原粮/油料/加工品/副产品分类，价格建模 | 政策与交易关系 |
| Valueflows | 交易、库存、合约、价值流转 | 产品与品种分类 |

四者互补而非替代：FoodOn 缺中文标签，必须由 AGROVOC 补；APTO 缺工艺层级，必须由 FoodOn 补；两者都缺经济关系，由 Valueflows 补。

外部本体的获取与校验通过 `ontology/fetch_external_ontologies.py`、`ontology/fetch_agrovoc_subset.py`、`ontology/build_manifest.py` 三个脚本完成，清单记录 sha256，可复现。

KGAP 经确认仓库不可用，不纳入实施；价格实例层基于 APTO 商品分类与自有抓取的统计公报、行情数据构建。

对齐文件的意义：粮油本体不追求自我封闭，与 AGROVOC 等国际词表建立 `skos:exactMatch`/`skos:closeMatch`，才能使全球情报数据与国内数据在同一语义下比较。

版本管理：本体采用语义化版本（`0.1` → `1.0`），每次变更记录变更说明与影响范围；图谱数据记录其遵循的本体版本，升级时按版本差异执行迁移。

---

## 11. 建模示例：一条政策条款的完整表达

以"某年度大豆进口关税配额管理"条款为例，图谱中的完整体现：

```turtle
lyg-data:policy/DG-2023-015
    a lyg-policy:PolicyDocument ;
    lyg-policy:doc_number "国发〔2023〕15号" ;
    rdfs:label "关于完善大豆进口管理的通知" ;
    lyg-policy:level "国家级" ;
    lyg-policy:issued_date "2023-06-20"^^xsd:date ;
    lyg-policy:effective_date "2023-07-01"^^xsd:date ;
    lyg-policy:status "现行" ;
    lyg-policy:issued_by lyg-data:authority/MOA ;
    lyg-policy:has_clause lyg-data:policy/DG-2023-015/clause-07 .

lyg-data:policy/DG-2023-015/clause-07
    a lyg-policy:PolicyClause ;
    lyg-policy:clause_number "第七条" ;
    lyg-policy:clause_text "对大豆进口实行关税配额管理……" ;
    lyg-policy:clause_type "要求" ;
    lyg-policy:belongs_to_document lyg-data:policy/DG-2023-015 ;
    lyg-policy:targets lyg-data:target/soybean-import ;
    lyg-policy:uses_instrument lyg-data:instrument/tariff-quota ;
    lyg-policy:applies_in lyg-data:region/CN ;
    lyg:valid_from "2023-07-01T00:00:00+08:00"^^xsd:dateTime ;
    lyg:recorded_at "2023-06-28T10:12:00+08:00"^^xsd:dateTime .

lyg-data:target/soybean-import
    a lyg-policy:PolicyTarget ;
    lyg-policy:target_type "品种" ;
    lyg:refers_to lyg-data:commodity/soybean .

lyg-data:commodity/soybean
    a lyg:Commodity ;
    skos:prefLabel "大豆" ;
    skos:altLabel "黄豆"@zh, "soybean"@en .
```

同时该条款产生一条溯源链：

```turtle
lyg-data:policy/DG-2023-015/clause-07
    prov:wasGeneratedBy lyg-data:activity/extract-20230628-001 ;
    prov:wasDerivedFrom lyg-data:source/doc-9f2a.../page-3 .

lyg-data:activity/extract-20230628-001
    a prov:Activity ;
    prov:used lyg-data:source/doc-9f2a... ;
    prov:wasAssociatedWith lyg-data:agent/extractor-v1 ;
    prov:endedAtTime "2023-06-28T10:12:00+08:00"^^xsd:dateTime .
```

这三段合起来，才构成一条"可关联、可追溯、可更新"的知识。缺任何一段，都只是普通文本检索。