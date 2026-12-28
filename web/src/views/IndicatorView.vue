<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import * as echarts from 'echarts'
import { listIndicators, getSeries } from '../api'

const chartRef = ref(null)
const indicators = ref([])
const code = ref('')
const series = ref(null)
const loading = ref(false)
const error = ref('')

let chart = null

function render(data) {
  chart.setOption({
    backgroundColor: 'transparent',
    grid: { left: 60, right: 30, top: 40, bottom: 50 },
    tooltip: { trigger: 'axis' },
    xAxis: {
      type: 'category',
      data: data.points.map((point) => point.period),
      axisLine: { lineStyle: { color: '#26344b' } },
      axisLabel: { color: '#8fa3bf' },
    },
    yAxis: {
      type: 'value',
      name: data.unit,
      nameTextStyle: { color: '#8fa3bf' },
      axisLabel: { color: '#8fa3bf' },
      splitLine: { lineStyle: { color: '#1b2638' } },
    },
    series: [{
      type: 'line',
      smooth: true,
      symbolSize: 8,
      data: data.points.map((point) => point.value),
      lineStyle: { width: 3, color: '#38bdf8' },
      itemStyle: { color: '#22d3ee' },
      areaStyle: {
        color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
          { offset: 0, color: 'rgba(56,189,248,0.35)' },
          { offset: 1, color: 'rgba(56,189,248,0.02)' },
        ]),
      },
    }],
  }, true)
}

async function loadSeries() {
  if (!code.value) return
  loading.value = true
  error.value = ''
  try {
    series.value = await getSeries(code.value)
    render(series.value)
  } catch (err) {
    error.value = err.message
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  chart = echarts.init(chartRef.value)
  window.addEventListener('resize', () => chart && chart.resize())
  try {
    const data = await listIndicators()
    indicators.value = data.items
    if (indicators.value.length) {
      code.value = indicators.value[0].code
      await loadSeries()
    }
  } catch (err) {
    error.value = err.message
  }
})

onBeforeUnmount(() => {
  if (chart) { chart.dispose(); chart = null }
})
</script>

<template>
  <div class="panel" style="margin-bottom: 16px">
    <div class="toolbar" style="margin-bottom: 0">
      <select v-model="code" style="min-width: 320px" @change="loadSeries">
        <option v-for="indicator in indicators" :key="indicator.id" :value="indicator.code">
          {{ indicator.pref_label }}（{{ indicator.unit }}）
        </option>
      </select>
      <button :disabled="loading" @click="loadSeries">
        {{ loading ? '加载中…' : '加载序列' }}
      </button>
      <span v-if="series" class="muted">
        口径：{{ series.caliber }} · 共 {{ series.count }} 个观测值 · 修订 {{ series.revision_count }} 次
      </span>
    </div>
  </div>

  <div v-if="error" class="panel error">{{ error }}</div>

  <div class="panel">
    <div ref="chartRef" class="chart"></div>
  </div>

  <div v-if="series" class="panel" style="margin-top: 16px">
    <table>
      <thead>
        <tr><th>期间</th><th>数值</th><th>单位</th><th>口径</th><th>修订</th></tr>
      </thead>
      <tbody>
        <tr v-for="point in series.points" :key="point.id">
          <td>{{ point.period }}</td>
          <td>{{ point.value }}</td>
          <td class="muted">{{ point.unit }}</td>
          <td class="muted">{{ point.caliber }}</td>
          <td>
            <span class="tag" :class="point.is_revised ? 'warn' : 'ok'">
              {{ point.is_revised ? '已修订' : '原始' }}
            </span>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>