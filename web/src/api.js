/**
 * 后端接口封装。
 * 统一处理响应包络：code=0 为成功，其余按错误抛出。
 */

const BASE = '/api/v1'

async function request(path, options = {}) {
  const response = await fetch(`${BASE}${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  })
  let payload
  try {
    payload = await response.json()
  } catch (error) {
    throw new Error(`响应解析失败（HTTP ${response.status}）`)
  }
  if (!response.ok || payload.code !== 0) {
    throw new Error(payload.message || `请求失败（HTTP ${response.status}）`)
  }
  return payload.data
}

/** 健康检查与规模统计 */
export const getHealth = () => request('/meta/health')
export const getStats = () => request('/meta/stats')
export const getOntology = () => request('/meta/ontology')
export const getOntologyGraph = () => request('/meta/ontology/graph')

/** 政策 */
export const listPolicies = (page = 1, pageSize = 20) =>
  request(`/policies?page=${page}&page_size=${pageSize}`)
export const listClauses = (docId) =>
  request(`/policies/${docId}/clauses`)

/** 实体与图 */
export const listEntities = (params = {}) => {
  const query = new URLSearchParams(params).toString()
  return request(`/entities${query ? `?${query}` : ''}`)
}
export const getEntity = (entityId) => request(`/entities/${entityId}`)
export const getNeighbors = (entityId, depth = 1, limit = 120) =>
  request(`/graph/neighbors?id=${encodeURIComponent(entityId)}&depth=${depth}&limit=${limit}`)

/** 检索 */
export const search = (payload) =>
  request('/search', { method: 'POST', body: JSON.stringify(payload) })

/** 指标 */
export const listIndicators = () => request('/indicators')
export const getSeries = (code) => request(`/indicators/${code}/series`)

/** 溯源 */
export const getProvenance = (entityId) => request(`/provenance/${entityId}`)

/** 文档上传与导入任务 */
export const uploadDocument = (file) => {
  const form = new FormData()
  form.append('file', file)
  return fetch(`${BASE}/ingest/upload`, { method: 'POST', body: form }).then(async (res) => {
    const payload = await res.json()
    if (!res.ok || payload.code !== 0) throw new Error(payload.message || '上传失败')
    return payload.data
  })
}
export const listIngestJobs = (page = 1, pageSize = 20) =>
  request(`/ingest/jobs?page=${page}&page_size=${pageSize}`)
export const getIngestJob = (jobId) => request(`/ingest/jobs/${jobId}`)

/** 实体消歧 */
export const getResolutionCandidates = (params = {}) => {
  const query = new URLSearchParams(params).toString()
  return request(`/entity-resolution/candidates${query ? `?${query}` : ''}`)
}
export const previewMerge = (payload) =>
  request('/entity-resolution/preview', { method: 'POST', body: JSON.stringify(payload) })
export const mergeEntities = (payload) =>
  request('/entity-resolution/merge', { method: 'POST', body: JSON.stringify(payload) })

/** 治理数据只读 */
export const listAuditLog = (limit = 50) => request(`/governance/audit-log?limit=${limit}`)
export const listConflicts = (limit = 50) => request(`/governance/conflicts?limit=${limit}`)
export const listEntityVersions = (limit = 50) => request(`/governance/entity-versions?limit=${limit}`)
export const listOutliers = (threshold = 2, limit = 20) =>
  request(`/analytics/outliers?threshold=${threshold}&limit=${limit}`)

/** 关联推荐 */
export const recommendRelated = (entityId, limit = 10) =>
  request(`/recommend/related?entity_id=${encodeURIComponent(entityId)}&limit=${limit}`)

/** 聚合分析 */
export const aggregateByRegion = (limit = 50) => request(`/aggregate/by-region?limit=${limit}`)
export const aggregateByType = () => request('/aggregate/by-type')
export const aggregateDisaster = () => request('/aggregate/disaster-summary')

/** 本体版本与 SHACL */
export const listOntologyVersions = () => request('/ontology/versions')
export const listShaclShapes = () => request('/ontology/shacl-shapes')