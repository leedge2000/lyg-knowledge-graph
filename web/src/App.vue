<script setup>
import { computed } from 'vue'
import { useRoute } from 'vue-router'

const route = useRoute()

const navItems = [
  { name: 'dashboard', label: '总览', icon: '📊' },
  { name: 'policies', label: '政策法规', icon: '📜' },
  { name: 'search', label: '知识检索', icon: '🔍' },
  { name: 'graph', label: '图谱浏览', icon: '🕸️' },
  { name: 'indicators', label: '指标数据', icon: '📈' },
  { name: 'provenance', label: '溯源追踪', icon: '🔗' },
  { name: 'ontology', label: '产业链本体', icon: '🧩' },
  { name: 'governance', label: '数据治理', icon: '🛠️' },
]

const currentTitle = computed(() => route.meta.title || '总览')
</script>

<template>
  <div class="layout">
    <!-- 左侧边栏 -->
    <aside class="sidebar">
      <div class="brand">
        <div class="brand-icon">🌾</div>
        <div class="brand-text">
          <div class="brand-title">粮油产业</div>
          <div class="brand-sub">多维知识图谱</div>
        </div>
      </div>

      <nav class="nav">
        <RouterLink
          v-for="item in navItems"
          :key="item.name"
          :to="{ name: item.name }"
          class="nav-item"
          :class="{ active: route.name === item.name }"
        >
          <span class="nav-icon">{{ item.icon }}</span>
          <span class="nav-label">{{ item.label }}</span>
        </RouterLink>
      </nav>

      <div class="sidebar-footer">
        <div class="footer-line"></div>
        <p class="footer-text">数据来源：国家粮食和物资储备局 · 国家统计局 · 世界银行 · FAO</p>
      </div>
    </aside>

    <!-- 右侧主内容 -->
    <div class="content-wrapper">
      <header class="topbar">
        <h2 class="page-title">{{ currentTitle }}</h2>
      </header>

      <main class="main">
        <RouterView />
      </main>
    </div>
  </div>
</template>

<style scoped>
.layout {
  min-height: 100vh;
  display: flex;
}

/* === 左侧边栏 === */
.sidebar {
  width: 220px;
  min-width: 220px;
  background: var(--panel);
  border-right: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  padding: 20px 0;
  position: sticky;
  top: 0;
  height: 100vh;
}

.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 0 20px 20px;
  border-bottom: 1px solid var(--border);
  margin-bottom: 16px;
}

.brand-icon {
  font-size: 28px;
}

.brand-title {
  font-size: 16px;
  font-weight: 700;
  color: var(--text);
  line-height: 1.2;
}

.brand-sub {
  font-size: 12px;
  color: var(--muted);
  letter-spacing: 1px;
}

.nav {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 0 12px;
}

.nav-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 14px;
  border-radius: 8px;
  color: var(--muted);
  font-size: 14px;
  transition: all 0.15s;
}

.nav-item:hover {
  color: var(--text);
  background: var(--panel-2);
}

.nav-item.active {
  color: var(--accent);
  background: rgba(37, 99, 235, 0.08);
  font-weight: 600;
}

.nav-icon {
  font-size: 16px;
  width: 22px;
  text-align: center;
}

.nav-label {
  flex: 1;
}

.sidebar-footer {
  padding: 16px 20px 0;
}

.footer-line {
  height: 1px;
  background: var(--border);
  margin-bottom: 12px;
}

.footer-text {
  font-size: 11px;
  color: var(--muted);
  line-height: 1.6;
  margin: 0;
}

/* === 右侧主内容 === */
.content-wrapper {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.topbar {
  background: var(--panel);
  border-bottom: 1px solid var(--border);
  padding: 16px 32px;
}

.page-title {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  color: var(--text);
}

.main {
  flex: 1;
  padding: 24px 32px;
  max-width: 1280px;
  width: 100%;
}
</style>
