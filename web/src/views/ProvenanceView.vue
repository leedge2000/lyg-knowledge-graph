<script setup>
import { ref } from 'vue'
import { getProvenance } from '../api'

const entityId = ref('')
const chain = ref(null)
const loading = ref(false)
const error = ref('')

// 快捷示例实体（有溯源数据的）
const quickExamples = [
  { label: '江小白（主体）', id: 'lyg-data:agri/dim_subject/21' },
  { label: '铭羽辉（农户）', id: 'lyg-data:agri/dim_household/72' },
  { label: '规模种植户', id: 'lyg-agri:BigGrower/1' },
  { label: '化肥使用记录', id: 'lyg-agri:FertilizerUseRecord/1' },
]

function pickExample(ex) {
  entityId.value = ex.id
  load()
}

async function load() {
  if (!entityId.value) return
  loading.value = true
  error.value = ''
  chain.value = null
  try {
    chain.value = await getProvenance(entityId.value.trim())
  } catch (err) {
    error.value = err.message
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="panel" style="margin-bottom: 16px">
    <div class="toolbar" style="margin-bottom: 0">
      <input
        v-model="entityId"
        style="min-width: 360px"
        placeholder="输入实体 ID，例如 lyg-agri:FertilizerUseRecord/..."
        @keyup.enter="load"
      />
      <button :disabled="loading" @click="load">
        {{ loading ? '查询中…' : '查询溯源链' }}
      </button>
      <span class="muted">默认仅返回 accepted 证据；隔离实体或证据将返回 404</span>
    </div>
    <div style="margin-top: 12px; display: flex; gap: 8px; flex-wrap: wrap">
      <span class="muted" style="align-self: center">快捷示例：</span>
      <button
        v-for="ex in quickExamples"
        :key="ex.id"
        class="btn-quick"
        style="padding: 4px 12px; font-size: 13px"
        @click="pickExample(ex)"
      >{{ ex.label }}</button>
    </div>
  </div>

  <div v-if="error" class="panel error">{{ error }}</div>

  <div v-if="chain" class="panel">
    <table>
      <thead>
        <tr><th>证据类型</th><th>来源</th><th>目标</th><th>置信度</th><th>备注</th></tr>
      </thead>
      <tbody>
        <tr v-for="(item, idx) in (chain.items || chain || [])" :key="idx">
          <td>{{ item.kind || item.relation_type || '-' }}</td>
          <td class="muted">{{ item.source_id || item.subject || '-' }}</td>
          <td class="muted">{{ item.target_id || item.object || '-' }}</td>
          <td>
            <span class="tag" :class="item.confident !== false ? 'ok' : 'warn'">
              {{ item.confident !== false ? '已锚定' : '未锚定' }}
            </span>
          </td>
          <td class="muted">{{ item.note || item.proof || '-' }}</td>
        </tr>
      </tbody>
    </table>
  </div>
</template>
