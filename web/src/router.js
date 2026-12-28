import { createRouter, createWebHashHistory } from 'vue-router'

import DashboardView from './views/DashboardView.vue'
import PolicyView from './views/PolicyView.vue'
import SearchView from './views/SearchView.vue'
import GraphView from './views/GraphView.vue'
import IndicatorView from './views/IndicatorView.vue'
import ProvenanceView from './views/ProvenanceView.vue'
import OntologyView from './views/OntologyView.vue'
import GovernanceView from './views/GovernanceView.vue'

// 使用 hash 模式，无需服务端做 SPA fallback，部署更稳
export default createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/', name: 'dashboard', component: DashboardView, meta: { title: '总览' } },
    { path: '/policies', name: 'policies', component: PolicyView, meta: { title: '政策法规' } },
    { path: '/search', name: 'search', component: SearchView, meta: { title: '知识检索' } },
    { path: '/graph', name: 'graph', component: GraphView, meta: { title: '图谱浏览' } },
    { path: '/indicators', name: 'indicators', component: IndicatorView, meta: { title: '指标数据' } },
    { path: '/provenance', name: 'provenance', component: ProvenanceView, meta: { title: '溯源追踪' } },
    { path: '/ontology', name: 'ontology', component: OntologyView, meta: { title: '产业链本体' } },
    { path: '/governance', name: 'governance', component: GovernanceView, meta: { title: '数据治理' } },
  ],
})
