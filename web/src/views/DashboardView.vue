<script setup>
import { onMounted, ref, computed } from 'vue'
import { getStats, getHealth, listPolicies, listIndicators } from '../api'

const stats = ref(null)
const health = ref(null)
const policies = ref([])
const indicators = ref([])
const loading = ref(true)
const error = ref('')

const cards = [
  { key: 'documents', label: '采集文件', hint: '农情 Excel 等原始文件登记' },
  { key: 'entities', label: '知识实体', hint: '主体 / 作物 / 灾损 / 观测值' },
  { key: 'relationships', label: '关系边', hint: '跨子域关联' },
  { key: 'observations', label: '经济观测值', hint: '统计局与世行指标' },
  { key: 'prov_records', label: '溯源记录', hint: '规则切分 + 模型抽取' },
]

// 治理健康度卡片
const govCards = [
  { key: 'ingest_jobs', label: '导入任务', hint: '文档上传后的解析任务' },
  { key: 'conflicts', label: '冲突已解决', hint: '实体合并登记的冲突' },
  { key: 'entity_versions', label: '版本快照', hint: '合并前的实体快照' },
  { key: 'audit_log', label: '审计日志', hint: '写操作全量审计' },
]

// 条形图最大值（归一化用）
const maxTable = computed(() => {
  if (!stats.value?.tables) return 1
  return Math.max(...cards.map(c => stats.value.tables[c.key] || 0), 1)
})

onMounted(async () => {
  try {
    const [statsData, healthData, policyData, indicatorData] = await Promise.all([
      getStats(), getHealth(), listPolicies(1, 6), listIndicators(),
    ])
    stats.value = statsData
    health.value = healthData
    policies.value = policyData.items
    indicators.value = indicatorData.items
  } catch (err) {
    error.value = err.message
  } finally {
    loading.value = false
  }
})
</script>

<template>
  <div v-if="loading" class="loading">加载中…</div>
  <div v-else-if="error" class="panel error">加载失败：{{ error }}</div>

  <template v-else>
    <div class="panel" style="margin-bottom: 16px">
      <div class="toolbar" style="margin-bottom: 0">
        <span class="muted">服务状态</span>
        <span class="tag" :class="health.status === 'ok' ? 'ok' : 'warn'">
          {{ health.status === 'ok' ? '正常' : '降级' }}
        </span>
        <span class="muted">
          PostgreSQL {{ health.postgres?.latency_ms }}ms ·
          Neo4j {{ health.neo4j?.latency_ms }}ms
        </span>
        <span class="muted" style="margin-left: auto">版本 {{ stats.service_version }}</span>
      </div>
    </div>

    <div class="card-grid" style="margin-bottom: 18px">
      <div v-for="card in cards" :key="card.key" class="stat-card">
        <div class="stat-label">{{ card.label }}</div>
        <div class="stat-value">{{ stats.tables[card.key] ?? 0 }}</div>
        <div class="stat-hint">{{ card.hint }}</div>
      </div>
    </div>

    <!-- 治理健康度 -->
    <div class="panel" style="margin-bottom: 18px">
      <div class="panel-head">
        <h3>数据治理健康度</h3>
        <RouterLink to="/governance">进入治理台 →</RouterLink>
      </div>
      <div class="card-grid" style="margin-bottom: 0">
        <div v-for="card in govCards" :key="card.key" class="stat-card" style="border-left: 3px solid #10b981">
          <div class="stat-label">{{ card.label }}</div>
          <div class="stat-value">{{ stats.tables[card.key] ?? 0 }}</div>
          <div class="stat-hint">{{ card.hint }}</div>
        </div>
      </div>
    </div>

    <!-- 数据分布条形图（纯 CSS，无依赖） -->
    <div class="panel" style="margin-bottom: 18px">
      <div class="panel-head">
        <h3>数据分布概览</h3>
      </div>
      <div class="bar-chart">
        <div v-for="card in cards" :key="'bar-' + card.key" class="bar-row">
          <span class="bar-label">{{ card.label }}</span>
          <div class="bar-track">
            <div
              class="bar-fill"
              :style="{ width: Math.max(2, (stats.tables[card.key] ?? 0) / maxTable * 100) + '%' }"
            ></div>
          </div>
          <span class="bar-value">{{ (stats.tables[card.key] ?? 0).toLocaleString() }}</span>
        </div>
      </div>
    </div>

    <div class="split">
      <div class="panel">
        <div class="panel-head">
          <h3>最近入库采集表</h3>
          <RouterLink to="/policies">查看全部 →</RouterLink>
        </div>
        <table>
          <thead>
            <tr><th>标题</th><th>层级</th><th>条款</th></tr>
          </thead>
          <tbody>
            <tr v-for="policy in policies" :key="policy.id">
              <td>{{ policy.title }}</td>
              <td><span class="tag info">{{ policy.level || '未标注' }}</span></td>
              <td>{{ policy.clause_count }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="panel">
        <div class="panel-head">
          <h3>指标概览</h3>
          <RouterLink to="/indicators">查看趋势 →</RouterLink>
        </div>
        <table>
          <thead>
            <tr><th>指标</th><th>单位</th><th>观测数</th></tr>
          </thead>
          <tbody>
            <tr v-for="indicator in indicators" :key="indicator.id">
              <td>{{ indicator.pref_label }}</td>
              <td><span class="tag">{{ indicator.unit }}</span></td>
              <td>{{ indicator.observation_count }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </template>
</template>

<style scoped>
.split {
  display: grid;
  grid-template-columns: 1.4fr 1fr;
  gap: 16px;
}

@media (max-width: 900px) {
  .split { grid-template-columns: 1fr; }
}

.panel-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}

.panel-head h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
}

/* 条形图样式 */
.bar-chart {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.bar-row {
  display: grid;
  grid-template-columns: 100px 1fr 120px;
  align-items: center;
  gap: 12px;
}

.bar-label {
  font-size: 13px;
  color: var(--text-secondary);
  text-align: right;
}

.bar-track {
  height: 20px;
  background: var(--bg-secondary);
  border-radius: 4px;
  overflow: hidden;
}

.bar-fill {
  height: 100%;
  background: linear-gradient(90deg, #3b82f6, #2563eb);
  border-radius: 4px;
  transition: width 0.6s ease;
}

.bar-value {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
  font-variant-numeric: tabular-nums;
}
</style>