<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts'
import { listEntities, getNeighbors, recommendRelated } from '../api'

const chartRef = ref(null)
const entities = ref([])
const entityId = ref('')
const depth = ref(2)
const loading = ref(false)
const error = ref('')
const summary = ref(null)
const recommendations = ref([])
const loadingRec = ref(false)

let chart = null

const typeColors = {
  'lyg-policy:PolicyClause': '#38bdf8',
  'lyg:Commodity': '#34d399',
  'lyg-policy:PolicyInstrument': '#fbbf24',
  'lyg-econ:Observation': '#a78bfa',
  'lyg-econ:EconomicIndicator': '#f472b6',
  'lyg:Region': '#22d3ee',
}

// 边类型 → 中文标签 + 颜色
const edgeStyle = {
  'lyg:about_commodity': { label: '关联', color: '#5b6b8c' },
  'lyg:located_in': { label: '位于', color: '#3aa6c9' },
  'lyg-agri:derivedFrom': { label: '源自', color: '#8b9dc3' },
  'lyg-agri:belongsTo': { label: '归属', color: '#c3a36b' },
  'lyg-agri:monitoredBy': { label: '监测', color: '#6bcf9e' },
  'lyg-agri:reportedBy': { label: '上报', color: '#6bcf9e' },
  'lyg-agri-alignment:affectsCrop': { label: '受灾影响', color: '#f87171' },
  'lyg-agri-alignment:hasObservation': { label: '观测记录', color: '#fbbf24' },
  'lyg-agri-alignment:instanceOf': { label: '归属于概念', color: '#a78bfa' },
  'lyg-agri-alignment:conducts': { label: '生产行为', color: '#f472b6' },
}
const defaultEdge = { label: '关系', color: '#3a4a66' }

function render(data) {
  const categories = [...new Set(data.nodes.map((node) => node.entity_type))]
  const nodes = data.nodes.map((node) => ({
    id: node.id,
    name: node.pref_label || node.id.split('/').pop(),
    category: categories.indexOf(node.entity_type),
    symbolSize: node.id === data.center ? 26 : 14,
    itemStyle: {
      color: typeColors[node.entity_type] || '#8fa3bf',
      borderColor: node.id === data.center ? '#ffffff' : 'transparent',
      borderWidth: node.id === data.center ? 2 : 0,
    },
  }))
  const links = data.edges.map((edge) => {
    const st = edgeStyle[edge.rel_type] || defaultEdge
    return {
      source: edge.source,
      target: edge.target,
      value: st.label,
      rel_type: edge.rel_type,
      lineStyle: { color: st.color, width: edge.rel_type && edge.rel_type.includes('alignment') ? 1.8 : 1.2, curveness: 0.12 },
    }
  })

  chart.setOption({
    backgroundColor: 'transparent',
    tooltip: {
      formatter: (params) => {
        if (params.dataType === 'edge') return params.data.value || ''
        return `${params.name}<br/><span style="color:#8fa3bf">${params.data.id}</span>`
      },
    },
    legend: [{
      data: categories,
      textStyle: { color: '#8fa3bf', fontSize: 12 },
      top: 6,
    }],
    series: [{
      type: 'graph',
      layout: 'force',
      roam: true,
      draggable: true,
      categories: categories.map((name) => ({ name })),
      data: nodes,
      links,
      force: { repulsion: 220, edgeLength: 130, gravity: 0.08 },
      label: { show: true, color: '#e5edf8', fontSize: 11, position: 'bottom' },
      edgeLabel: { show: true, fontSize: 9, color: '#9fb3d1', formatter: (p) => p.data.value },
      emphasis: { focus: 'adjacency' },
    }],
  }, true)
}

async function loadNeighbors() {
  if (!entityId.value) return
  loading.value = true
  error.value = ''
  try {
    const data = await getNeighbors(entityId.value, depth.value)
    summary.value = { nodes: data.nodes.length, edges: data.edges.length, truncated: data.truncated }
    render(data)
    loadRecommendations()
  } catch (err) {
    error.value = err.message
  } finally {
    loading.value = false
  }
}

async function loadRecommendations() {
  if (!entityId.value) return
  loadingRec.value = true
  try {
    const data = await recommendRelated(entityId.value, 8)
    recommendations.value = data.items || []
  } catch (_) {
    recommendations.value = []
  } finally {
    loadingRec.value = false
  }
}

function onNodeClick(params) {
  if (params.dataType === 'node' && params.data.id) {
    entityId.value = params.data.id
    loadNeighbors()
  }
}

onMounted(async () => {
  chart = echarts.init(chartRef.value)
  chart.on('click', onNodeClick)
  window.addEventListener('resize', () => chart && chart.resize())

  try {
    const commodity = await listEntities({ entity_type: 'lyg:Commodity', page_size: 20 })
    entities.value = commodity.items
    if (entities.value.length) {
      entityId.value = entities.value[0].id
      await loadNeighbors()
    }
  } catch (err) {
    error.value = err.message
  }
})

onBeforeUnmount(() => {
  if (chart) { chart.dispose(); chart = null }
})

watch(depth, loadNeighbors)
</script>

<template>
  <div class="panel" style="margin-bottom: 16px">
    <div class="toolbar" style="margin-bottom: 0">
      <select v-model="entityId" style="min-width: 320px" @change="loadNeighbors">
        <option v-for="entity in entities" :key="entity.id" :value="entity.id">
          {{ entity.pref_label }} · {{ entity.id }}
        </option>
      </select>
      <select v-model.number="depth">
        <option :value="1">1 跳</option>
        <option :value="2">2 跳</option>
        <option :value="3">3 跳</option>
      </select>
      <button :disabled="loading" @click="loadNeighbors">
        {{ loading ? '加载中…' : '刷新图谱' }}
      </button>
      <span v-if="summary" class="muted">
        节点 {{ summary.nodes }} · 关系 {{ summary.edges }}
        <span v-if="summary.truncated">（已达上限）</span>
      </span>
    </div>
  </div>

  <div v-if="error" class="panel error">{{ error }}</div>

  <div class="panel">
    <div ref="chartRef" class="chart"></div>
    <p class="muted" style="text-align: center; margin: 6px 0 0">
      点击节点可切换中心实体；颜色代表 entity_type
    </p>
  </div>

  <!-- 关联推荐 -->
  <div class="panel" style="margin-top: 16px">
    <div class="panel-head">
      <h3>你可能还想查</h3>
      <span class="muted" style="font-size: 12px">基于共现关系推荐</span>
    </div>
    <div v-if="loadingRec" class="muted">推荐计算中…</div>
    <div v-else-if="recommendations.length" style="display: flex; gap: 8px; flex-wrap: wrap">
      <button v-for="rec in recommendations" :key="rec.id"
              class="tag" style="cursor: pointer; padding: 6px 12px; background: var(--bg-secondary); border: 1px solid var(--border); border-radius: 16px"
              @click="entityId = rec.id; loadNeighbors()">
        {{ rec.pref_label }}
        <span class="muted" style="font-size: 11px; margin-left: 4px">
          {{ rec.entity_type }} · {{ rec.shared_neighbors }} 个共同关联
        </span>
      </button>
    </div>
    <div v-else class="muted">暂无推荐（该实体关联较少）</div>
  </div>
</template>