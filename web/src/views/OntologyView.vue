<template>
  <div>
    <h1 class="page-title">水稻经济产业链本体</h1>
    <p class="page-subtitle">6 层 · {{ count }} 个概念类 · 293 个同义词 · 力导向图谱</p>

    <div v-if="error" class="status-card danger">
      <span class="status-dot"></span>
      <span>加载失败：{{ error }}</span>
    </div>

    <div v-else-if="loading" class="status-card">
      <span class="status-dot"></span>
      <span>正在从 Neo4j 加载概念节点…</span>
    </div>

    <div v-else>
      <div class="panel">
        <div ref="chartRef" class="chart"></div>
        <p class="muted" style="text-align:center;margin:6px 0 0">
          节点颜色代表六层归属；拖拽可调整布局，滚轮缩放
        </p>
      </div>

      <div class="layer-legend">
        <div v-for="(color, name) in layerColors" :key="name" class="legend-item">
          <span class="legend-dot" :style="{ background: color }"></span>
          <span>{{ name }}</span>
        </div>
      </div>

      <h2 style="margin-top:24px">层级关系（SUBCLASS_OF）</h2>
      <div class="layer-list">
        <div v-for="e in edges" :key="e.source + e.target" class="layer-row">
          <strong>{{ labelOf(e.source) }}</strong>
          <span class="arrow">→</span>
          <span>{{ labelOf(e.target) }}</span>
        </div>
      </div>

      <h2 v-if="typeStats.length" style="margin-top:24px">实体类型（Top 20）</h2>
      <div v-if="typeStats.length" class="type-tags">
        <span v-for="t in typeStats" :key="t" class="type-tag">{{ t }}</span>
      </div>

      <!-- 本体版本历史 -->
      <h2 style="margin-top:24px">本体版本历史</h2>
      <div class="panel" style="margin-bottom: 16px">
        <table v-if="versions.length">
          <thead>
            <tr><th>版本</th><th>说明</th><th>发布时间</th><th>Base IRI</th></tr>
          </thead>
          <tbody>
            <tr v-for="v in versions" :key="v.id">
              <td><strong>{{ v.version }}</strong></td>
              <td class="muted">{{ v.notes || '-' }}</td>
              <td class="muted">{{ v.published_at || '-' }}</td>
              <td class="muted" style="font-size:12px">{{ v.base_iri || '-' }}</td>
            </tr>
          </tbody>
        </table>
        <div v-else class="muted">暂无版本记录</div>
      </div>

      <!-- SHACL 约束 -->
      <h2 style="margin-top:24px">SHACL 数据约束</h2>
      <div class="panel">
        <div v-if="shaclShapes.length">
          <div v-for="s in shaclShapes" :key="s.target_class" class="shacl-item">
            <strong>{{ s.target_class }}</strong>
            <span class="muted">（{{ s.property_count }} 条约束）</span>
            <div class="shacl-props">
              <span v-for="p in s.properties" :key="p" class="shacl-prop">{{ p.split('/').pop()?.split('#').pop() }}</span>
            </div>
          </div>
        </div>
        <div v-else class="muted">暂无 SHACL 约束</div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted, onBeforeUnmount, nextTick } from 'vue'
import * as echarts from 'echarts'
import { getOntologyGraph, getStats, listOntologyVersions, listShaclShapes } from '../api'

const nodes = ref([])
const edges = ref([])
const count = ref(0)
const loading = ref(true)
const error = ref('')
const chartRef = ref(null)
const typeStats = ref([])
const versions = ref([])
const shaclShapes = ref([])
let chart = null

// 六层配色
const layerColors = {
  '主体层': '#e74c3c',
  '生产层': '#27ae60',
  '流通层': '#f39c12',
  '加工层': '#9b59b6',
  '市场政策与环境层': '#3498db',
  '指标与溯源层': '#1abc9c',
}

// 按节点 local name 映射到六层
function layerOf(local) {
  const agent = ['Agent','Farmer','FamilyFarm','Cooperative','AgriServiceOrg','Enterprise','GovernmentAgency','ResearchInstitute','StorageEnterprise','Processor','Trader']
  const prod = ['Region','Variety','RiceSeason','Plot','PlantingScale','ProductionBatch','FarmingActivity','GrowthStage','InputMaterial','MechanizedOp','HarvestProgress','RiceYield','YieldComponent','ProductionCost','CostBenefit']
  const circ = ['TradeContract','PurchaseSale','PurchaseProgress','PaymentSettlement','Drying','StorageBatch','ReserveRotation','TransportBatch','RegionalTransfer','TradeBatch','TradeValue']
  const proc = ['ProcessingBatch','Product','Paddy','MillingProcess','ProcessingCapacity','InputOutput','BrownRice','WhiteRice','ByProduct','DeepProcessing','ProcessingQuality','RiceQuality']
  const market = ['MarketQuote','PurchasePrice','DeliveredPrice','DealPrice','RicePrice','WholesaleRetailSpread','IntlRicePrice','PriceTrend','MarketTransaction','TotalSupply','InventoryLevel','StockConsumptionRatio','ConsumptionUse','FoodConsumption','FeedConsumption','IndustrialConsumption','SeedConsumption','GrainLoss','SupplyDemandRecord','PolicyStandard','MinimumPurchasePrice','GrainSubsidy','AgriInsurance','QualityStandard','MeteorologicalCondition','ClimateEvent','DisasterLoss','PestOccurrence','SoilWater']
  if (agent.includes(local)) return '主体层'
  if (prod.includes(local)) return '生产层'
  if (circ.includes(local)) return '流通层'
  if (proc.includes(local)) return '加工层'
  if (market.includes(local)) return '市场政策与环境层'
  return '指标与溯源层'
}

function labelOf(id) {
  const n = nodes.value.find(x => x.id === id)
  return n ? n.label : id
}

function render() {
  const layers = Object.keys(layerColors)
  const categories = layers.map(name => ({ name }))

  // 每个概念节点
  const chartNodes = nodes.value.map(n => {
    const layer = layerOf(n.local)
    return {
      id: n.id,
      name: n.label,
      category: layers.indexOf(layer),
      symbolSize: 16,
      itemStyle: { color: layerColors[layer] },
    }
  })

  // 六层父节点（大节点）
  layers.forEach(layer => {
    chartNodes.push({
      id: `__layer_${layer}`,
      name: layer,
      category: layers.indexOf(layer),
      symbolSize: 40,
      itemStyle: { color: layerColors[layer], borderColor: '#fff', borderWidth: 2 },
    })
  })

  // 概念→所属层父节点的边
  const chartLinks = nodes.value.map(n => ({
    source: n.id,
    target: `__layer_${layerOf(n.local)}`,
  }))

  // 原 SUBCLASS_OF + OBJECT_PROPERTY 边
  edges.value.forEach(e => {
    chartLinks.push({
      source: e.source,
      target: e.target,
      label: e.label || e.rel_type,
      rel_type: e.rel_type,
    })
  })

  chart.setOption({
    backgroundColor: 'transparent',
    tooltip: {
      formatter: (p) => {
        if (p.dataType === 'edge') return `${p.data.source} —${p.data.label}→ ${p.data.target}`
        return `${p.data.name}<br/><span style="color:#8fa3bf">${p.data.id}</span>`
      },
    },
    legend: [{ data: layers, textStyle: { color: '#8fa3bf', fontSize: 12 }, top: 6 }],
    series: [{
      type: 'graph',
      layout: 'force',
      roam: true,
      draggable: true,
      categories,
      data: chartNodes,
      links: chartLinks,
      force: { repulsion: 150, edgeLength: [40, 100], gravity: 0.12 },
      label: { show: true, color: '#e5edf8', fontSize: 10, position: 'bottom' },
      lineStyle: { color: '#38bdf8', width: 1.2, curveness: 0.15 },
      emphasis: { focus: 'adjacency', lineStyle: { color: '#fbbf24', width: 2.5 } },
    }],
  }, true)
}

onMounted(async () => {
  try {
    const data = await getOntologyGraph()
    nodes.value = data.nodes
    edges.value = data.edges
    count.value = data.count
    loading.value = false
    // 加载实体类型统计
    try {
      const statsData = await getStats()
      if (statsData?.graph?.labels) {
        typeStats.value = statsData.graph.labels.slice(0, 20)
      }
    } catch (_) { /* 类型统计非关键，失败忽略 */ }
    // 加载本体版本和 SHACL 约束
    try {
      const vData = await listOntologyVersions()
      versions.value = vData.items || []
    } catch (_) { /* ignore */ }
    try {
      const sData = await listShaclShapes()
      shaclShapes.value = sData.items || []
    } catch (_) { /* ignore */ }
    await nextTick()
    chart = echarts.init(chartRef.value)
    window.addEventListener('resize', () => chart && chart.resize())
    render()
  } catch (e) {
    error.value = e.message
    loading.value = false
  }
})

onBeforeUnmount(() => {
  if (chart) { chart.dispose(); chart = null }
})
</script>

<style scoped>
.page-title { font-size: 26px; font-weight: 700; color: #1a2a3a; }
.page-subtitle { color: #6b7c8f; margin: 6px 0 24px; font-size: 14px; }
.status-card { display:flex; align-items:center; gap:10px; padding:16px 20px; border-radius:12px; background:#eef4fb; color:#4a5a6a; }
.status-card.danger { background:#fdecea; color:#c0392b; }
.status-dot { width:10px; height:10px; border-radius:50%; background:#3498db; }
.panel { background:#1a2332; border-radius:12px; padding:16px; box-shadow:0 1px 3px rgba(0,0,0,.1); }
.chart { width:100%; height:520px; }
.muted { color:#6b7c8f; font-size:12px; }
.layer-legend { display:flex; gap:16px; margin-top:16px; flex-wrap:wrap; }
.legend-item { display:flex; align-items:center; gap:6px; font-size:13px; color:#4a5a6a; }
.legend-dot { width:12px; height:12px; border-radius:3px; }
.layer-list { background:#fff; border-radius:12px; padding:16px 20px; box-shadow:0 1px 3px rgba(0,0,0,.06); }
.layer-row { padding:6px 0; border-bottom:1px solid #f0f2f5; font-size:14px; color:#4a5a6a; }
.arrow { margin:0 10px; color:#3498db; font-weight:700; }

/* 实体类型标签 */
.type-tags { display:flex; flex-wrap:wrap; gap:8px; }
.type-tag { padding:4px 12px; border-radius:6px; background:#eef4fb; color:#3498db; font-size:13px; font-weight:500; }

/* SHACL 约束 */
.shacl-item { padding: 10px 0; border-bottom: 1px solid #f0f2f5; }
.shacl-props { margin-top: 6px; display: flex; flex-wrap: wrap; gap: 6px; }
.shacl-prop { padding: 2px 8px; border-radius: 4px; background: #fef3c7; color: #92400e; font-size: 12px; font-family: monospace; }
</style>
