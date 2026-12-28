<script setup>
import { onMounted, ref } from 'vue'
import { listPolicies, listClauses } from '../api'

const policies = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = 12

const selected = ref(null)
const clauses = ref([])
const loading = ref(true)
const clauseLoading = ref(false)
const error = ref('')

const typeClass = {
  禁止: 'danger',
  要求: 'info',
  鼓励: 'ok',
  授权: 'warn',
  定义: 'muted',
}

async function loadPolicies() {
  loading.value = true
  try {
    const data = await listPolicies(page.value, pageSize)
    policies.value = data.items
    total.value = data.total
  } catch (err) {
    error.value = err.message
  } finally {
    loading.value = false
  }
}

async function openPolicy(policy) {
  selected.value = policy
  clauseLoading.value = true
  clauses.value = []
  try {
    const data = await listClauses(policy.id)
    clauses.value = data.items
  } catch (err) {
    error.value = err.message
  } finally {
    clauseLoading.value = false
  }
}

function prevPage() {
  if (page.value > 1) { page.value -= 1; loadPolicies() }
}

function nextPage() {
  if (page.value * pageSize < total.value) { page.value += 1; loadPolicies() }
}

onMounted(loadPolicies)
</script>

<template>
  <div class="panel">
    <div class="toolbar">
      <span class="muted">共 {{ total }} 份政策</span>
      <button class="ghost" :disabled="page === 1" @click="prevPage">上一页</button>
      <span class="muted">第 {{ page }} 页</span>
      <button class="ghost" :disabled="page * pageSize >= total" @click="nextPage">下一页</button>
    </div>

    <div v-if="loading" class="loading">加载中…</div>
    <div v-else-if="error" class="error">{{ error }}</div>
    <table v-else>
      <thead>
        <tr>
          <th style="width: 46%">政策标题</th>
          <th>文号</th>
          <th>层级</th>
          <th>发布日期</th>
          <th>条款</th>
          <th></th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="policy in policies" :key="policy.id">
          <td>{{ policy.title }}</td>
          <td class="muted">{{ policy.doc_number || '—' }}</td>
          <td><span class="tag info">{{ policy.level || '未标注' }}</span></td>
          <td class="muted">{{ policy.issued_date || '—' }}</td>
          <td>{{ policy.clause_count }}</td>
          <td>
            <button class="ghost" @click="openPolicy(policy)">查看条款</button>
          </td>
        </tr>
      </tbody>
    </table>
  </div>

  <div v-if="selected" class="panel" style="margin-top: 16px">
    <h3 style="margin-top: 0">{{ selected.title }}</h3>
    <p class="muted" style="margin-top: -6px">
      文号 {{ selected.doc_number || '未标注' }} · 状态 {{ selected.status || '待确认' }}
    </p>

    <div v-if="clauseLoading" class="loading">加载条款…</div>
    <table v-else>
      <thead>
        <tr><th style="width: 90px">条款</th><th style="width: 90px">类型</th><th>正文</th><th style="width: 80px"></th></tr>
      </thead>
      <tbody>
        <tr v-for="clause in clauses" :key="clause.id">
          <td>{{ clause.clause_no }}</td>
          <td>
            <span class="tag" :class="typeClass[clause.clause_type] || 'muted'">
              {{ clause.clause_type || '未标注' }}
            </span>
          </td>
          <td class="snippet">{{ clause.clause_text }}</td>
          <td>
            <RouterLink :to="{ name: 'provenance', query: { id: clause.id } }">溯源</RouterLink>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.tag.danger { color: var(--danger); border-color: rgba(248, 113, 113, 0.4); }
.tag.warn { color: var(--warn); border-color: rgba(251, 191, 36, 0.4); }
.tag.ok { color: var(--ok); border-color: rgba(52, 211, 153, 0.4); }
.tag.muted { color: var(--muted); }
</style>