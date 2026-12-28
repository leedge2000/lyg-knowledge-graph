<script setup>
import { ref } from 'vue'
import { search } from '../api'

const query = ref('大豆进口')
const mode = ref('hybrid')
const topK = ref(8)
const result = ref(null)
const loading = ref(false)
const error = ref('')

const samples = ['粮食经营台账', '储备轮换', '行政处罚', '大豆进口', '粮食收购资格']

async function runSearch() {
  if (!query.value.trim()) return
  loading.value = true
  error.value = ''
  try {
    result.value = await search({ query: query.value, mode: mode.value, top_k: topK.value })
  } catch (err) {
    error.value = err.message
  } finally {
    loading.value = false
  }
}

function pick(sample) {
  query.value = sample
  runSearch()
}

function percent(value) {
  return `${Math.round((value || 0) * 100)}%`
}
</script>

<template>
  <div class="panel">
    <div class="toolbar">
      <input
        v-model="query"
        placeholder="输入问题，例如：粮食经营台账"
        style="flex: 1; min-width: 260px"
        @keyup.enter="runSearch"
      />
      <select v-model="mode">
        <option value="hybrid">混合检索</option>
        <option value="keyword">仅关键词</option>
      </select>
      <select v-model.number="topK">
        <option :value="5">前 5 条</option>
        <option :value="8">前 8 条</option>
        <option :value="15">前 15 条</option>
      </select>
      <button :disabled="loading" @click="runSearch">
        {{ loading ? '检索中…' : '检索' }}
      </button>
    </div>

    <div class="muted" style="margin-bottom: 12px">
      示例：
      <a v-for="sample in samples" :key="sample" href="#" style="margin-right: 12px" @click.prevent="pick(sample)">
        {{ sample }}
      </a>
    </div>

    <div v-if="error" class="error">{{ error }}</div>

    <div v-if="result">
      <p class="muted">
        命中 {{ result.total }} 条 ·
        识别实体
        <span class="tag info" v-for="entity in result.query_analysis.entities" :key="entity">{{ entity }}</span>
        <span v-if="!result.query_analysis.entities.length">无</span>
      </p>

      <div v-if="!result.items.length" class="empty">没有匹配结果</div>

      <div v-for="item in result.items" :key="item.entity.id" class="hit">
        <div class="hit-head">
          <div>
            <strong>{{ item.entity.document_title }}</strong>
            <span class="tag" style="margin-left: 8px">{{ item.entity.clause_no }}</span>
            <span class="tag info">{{ item.entity.clause_type || '未标注' }}</span>
          </div>
          <div class="score">{{ item.score }}</div>
        </div>

        <p class="snippet">{{ item.evidence.snippet }}</p>

        <div class="detail">
          <div v-for="(value, key) in item.score_detail" :key="key" class="detail-item">
            <span class="muted">{{ key }}</span>
            <span>{{ percent(value) }}</span>
            <div class="bar"><span :style="{ width: percent(value) }"></span></div>
          </div>
        </div>

        <div class="hit-foot">
          <span class="muted">关联：{{ item.entity.related_entities.join('、') || '无' }}</span>
          <RouterLink :to="{ name: 'provenance', query: { id: item.entity.id } }">查看溯源</RouterLink>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.hit {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 16px;
  margin-bottom: 12px;
  background: var(--panel-2);
}

.hit-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.score {
  font-size: 22px;
  font-weight: 700;
  color: var(--accent);
}

.detail {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
  gap: 10px;
  margin: 10px 0;
}

.detail-item {
  font-size: 12px;
}

.hit-foot {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
}
</style>