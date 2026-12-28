<script setup>
import { ref, onMounted } from 'vue'
import { uploadDocument, listIngestJobs, getIngestJob, getResolutionCandidates, previewMerge, mergeEntities, listAuditLog, listConflicts, listEntityVersions, listOutliers } from '../api'

// 上传
const file = ref(null)
const uploadResult = ref(null)
const uploading = ref(false)
const uploadError = ref('')

// 任务列表
const jobs = ref([])
const jobDetail = ref(null)
const loadingJobs = ref(false)

// 消歧
const candidates = ref([])
const preview = ref(null)
const resolutionError = ref('')
const resolving = ref(false)
const mergingKey = ref('')

// 治理数据
const auditLog = ref([])
const conflicts = ref([])
const entityVersions = ref([])
const loadingGov = ref(false)

// 离群检测
const outliers = ref([])
const loadingOutliers = ref(false)

async function loadOutliers() {
  loadingOutliers.value = true
  try {
    const data = await listOutliers(2, 15)
    outliers.value = data.items || []
  } catch (_) {
    outliers.value = []
  } finally {
    loadingOutliers.value = false
  }
}

// 导出
const exportType = ref('')
const exportFmt = ref('csv')
const exporting = ref(false)

function doExport() {
  exporting.value = true
  const typeParam = exportType.value ? `&entity_type=${encodeURIComponent(exportType.value)}` : ''
  window.open(`/api/v1/export/entities.${exportFmt.value}?limit=10000${typeParam}`, '_blank')
  setTimeout(() => { exporting.value = false }, 1500)
}

function onFileChange(e) {
  file.value = e.target.files[0]
}

async function doUpload() {
  if (!file.value) return
  uploading.value = true
  uploadError.value = ''
  uploadResult.value = null
  try {
    uploadResult.value = await uploadDocument(file.value)
    await loadJobs()
  } catch (err) {
    uploadError.value = err.message
  } finally {
    uploading.value = false
  }
}

async function loadJobs() {
  loadingJobs.value = true
  try {
    const data = await listIngestJobs(1, 10)
    jobs.value = data.items || []
  } catch (_) {
    /* ignore */
  } finally {
    loadingJobs.value = false
  }
}

async function loadJobDetail(jobId) {
  try {
    jobDetail.value = await getIngestJob(jobId)
  } catch (err) {
    jobDetail.value = { error: err.message }
  }
}

async function loadCandidates() {
  resolving.value = true
  resolutionError.value = ''
  try {
    const data = await getResolutionCandidates({ limit: 20 })
    candidates.value = data.items || data.candidates || []
  } catch (err) {
    resolutionError.value = err.message
  } finally {
    resolving.value = false
  }
}

async function doPreview(item) {
  try {
    preview.value = await previewMerge({
      primary_id: item.suggested_primary,
      duplicate_ids: [item.right.id],
    })
  } catch (err) {
    resolutionError.value = err.message
  }
}

async function doMerge(item) {
  const primaryId = item.suggested_primary
  const dupId = item.right.id
  mergingKey.value = `${primaryId}|${dupId}`
  resolutionError.value = ''
  preview.value = null
  try {
    await mergeEntities({ primary_id: primaryId, duplicate_ids: [dupId] })
    await loadCandidates()
  } catch (err) {
    resolutionError.value = err.message
  } finally {
    mergingKey.value = ''
  }
}

onMounted(() => {
  loadJobs()
  loadGovernance()
  loadOutliers()
})

async function loadGovernance() {
  loadingGov.value = true
  try {
    const [a, c, v] = await Promise.all([
      listAuditLog(10),
      listConflicts(10),
      listEntityVersions(10),
    ])
    auditLog.value = a.items || []
    conflicts.value = c.items || []
    entityVersions.value = v.items || []
  } catch (_) {
    /* ignore */
  } finally {
    loadingGov.value = false
  }
}
</script>

<template>
  <div style="display: flex; flex-direction: column; gap: 18px">
    <!-- 上传区 -->
    <div class="panel">
      <div class="panel-head"><h3>文档上传入库</h3></div>
      <div style="display: flex; gap: 12px; align-items: center; flex-wrap: wrap">
        <input type="file" @change="onFileChange" />
        <button :disabled="uploading || !file" @click="doUpload">
          {{ uploading ? '上传中…' : '上传并入库' }}
        </button>
        <span v-if="uploadError" style="color: #dc2626">{{ uploadError }}</span>
      </div>
      <div v-if="uploadResult" class="upload-result" style="margin-top: 10px">
        <span class="tag ok">已创建任务</span>
        <span>任务ID: {{ uploadResult.job_id || uploadResult.id }}</span>
        <span class="muted">{{ uploadResult.message || '' }}</span>
      </div>
    </div>

    <!-- 任务列表 -->
    <div class="panel">
      <div class="panel-head">
        <h3>导入任务</h3>
        <button class="btn-small" @click="loadJobs">刷新</button>
      </div>
      <table v-if="jobs.length">
        <thead>
          <tr><th>任务ID</th><th>文件名</th><th>状态</th><th>创建时间</th><th>操作</th></tr>
        </thead>
        <tbody>
          <tr v-for="j in jobs" :key="j.id" @click="loadJobDetail(j.id)" style="cursor: pointer">
            <td>{{ j.id }}</td>
            <td>{{ j.filename || j.source_file }}</td>
            <td><span class="tag" :class="j.status === 'succeeded' ? 'ok' : j.status === 'failed' ? 'err' : 'warn'">{{ j.status }}</span></td>
            <td class="muted">{{ j.created_at || '-' }}</td>
            <td class="muted">点击查看详情</td>
          </tr>
        </tbody>
      </table>
      <div v-else class="muted">暂无任务</div>

      <div v-if="jobDetail" style="margin-top: 12px; padding: 12px; background: var(--bg-secondary); border-radius: 6px">
        <strong>任务详情 #{{ jobDetail.id || jobDetail.job_id }}</strong>
        <pre style="margin-top: 8px; font-size: 12px; overflow: auto; max-height: 200px">{{ JSON.stringify(jobDetail, null, 2) }}</pre>
      </div>
    </div>

    <!-- 实体消歧 -->
    <div class="panel">
      <div class="panel-head">
        <h3>实体消歧</h3>
        <button :disabled="resolving" @click="loadCandidates">
          {{ resolving ? '扫描中…' : '扫描候选' }}
        </button>
      </div>
      <div v-if="resolutionError" style="color: #dc2626; margin-bottom: 8px">{{ resolutionError }}</div>
      <table v-if="candidates.length">
        <thead>
          <tr><th>实体类型</th><th>主实体</th><th>重复实体</th><th>相似度</th><th>置信</th><th>操作</th></tr>
        </thead>
        <tbody>
          <tr v-for="(item, i) in candidates" :key="i">
            <td class="muted">{{ item.entity_type }}</td>
            <td>
              <div>{{ item.left.pref_label }}</div>
              <div class="muted" style="font-size: 11px">{{ item.left.id }}</div>
            </td>
            <td>
              <div>{{ item.right.pref_label }}</div>
              <div class="muted" style="font-size: 11px">{{ item.right.id }}</div>
            </td>
            <td>{{ (item.similarity * 100).toFixed(0) }}%</td>
            <td><span class="tag" :class="item.confidence === 'high' ? 'ok' : 'warn'">{{ item.confidence }}</span></td>
            <td>
              <button class="btn-small" @click="doPreview(item)">预览</button>
              <button class="btn-small" style="margin-left: 4px"
                      :disabled="mergingKey === `${item.suggested_primary}|${item.right.id}`"
                      @click="doMerge(item)">
                {{ mergingKey === `${item.suggested_primary}|${item.right.id}` ? '合并中…' : '合并' }}
              </button>
            </td>
          </tr>
        </tbody>
      </table>
      <div v-else class="muted">点击"扫描候选"查找重复实体</div>

      <div v-if="preview" style="margin-top: 12px; padding: 12px; background: var(--bg-secondary); border-radius: 6px">
        <strong>合并预览</strong>
        <pre style="margin-top: 8px; font-size: 12px; overflow: auto; max-height: 200px">{{ JSON.stringify(preview, null, 2) }}</pre>
      </div>
    </div>

    <!-- 治理数据 -->
    <div class="panel">
      <div class="panel-head">
        <h3>治理记录</h3>
        <button class="btn-small" :disabled="loadingGov" @click="loadGovernance">
          {{ loadingGov ? '刷新中…' : '刷新' }}
        </button>
      </div>

      <!-- 冲突记录 -->
      <h4 style="margin: 8px 0 6px; font-size: 13px">冲突记录 ({{ conflicts.length }})</h4>
      <table v-if="conflicts.length">
        <thead>
          <tr><th>类型</th><th>主体</th><th>状态</th><th>解决人</th><th>解决时间</th></tr>
        </thead>
        <tbody>
          <tr v-for="c in conflicts" :key="c.id">
            <td class="muted">{{ c.entity_type }}</td>
            <td style="font-size: 12px">{{ c.subject_key }}</td>
            <td><span class="tag" :class="c.status === 'resolved' ? 'ok' : 'warn'">{{ c.status }}</span></td>
            <td>{{ c.resolved_by || '-' }}</td>
            <td class="muted" style="font-size: 12px">{{ (c.resolved_at || '').slice(0, 19) }}</td>
          </tr>
        </tbody>
      </table>
      <div v-else class="muted" style="margin-bottom: 12px">暂无冲突记录</div>

      <!-- 实体版本快照 -->
      <h4 style="margin: 12px 0 6px; font-size: 13px">实体版本快照 ({{ entityVersions.length }})</h4>
      <table v-if="entityVersions.length">
        <thead>
          <tr><th>实体</th><th>版本</th><th>变更原因</th><th>时间</th></tr>
        </thead>
        <tbody>
          <tr v-for="v in entityVersions" :key="v.id">
            <td style="font-size: 12px">{{ v.entity_id }}</td>
            <td>v{{ v.version }}</td>
            <td class="muted" style="font-size: 12px">{{ v.change_reason }}</td>
            <td class="muted" style="font-size: 12px">{{ (v.changed_at || '').slice(0, 19) }}</td>
          </tr>
        </tbody>
      </table>
      <div v-else class="muted" style="margin-bottom: 12px">暂无版本快照</div>

      <!-- 审计日志 -->
      <h4 style="margin: 12px 0 6px; font-size: 13px">审计日志 ({{ auditLog.length }})</h4>
      <table v-if="auditLog.length">
        <thead>
          <tr><th>操作</th><th>目标</th><th>来源</th><th>时间</th></tr>
        </thead>
        <tbody>
          <tr v-for="a in auditLog" :key="a.id">
            <td><span class="tag" :class="a.action === 'POST' || a.action === 'merge_entities' ? 'ok' : ''">{{ a.action }}</span></td>
            <td style="font-size: 12px">{{ a.target_type }}<span class="muted">/{{ (a.target_id || '').slice(0, 12) }}</span></td>
            <td class="muted" style="font-size: 12px">{{ a.actor }}</td>
            <td class="muted" style="font-size: 12px">{{ (a.at || '').slice(0, 19) }}</td>
          </tr>
        </tbody>
      </table>
      <div v-else class="muted">暂无审计日志</div>
    </div>

    <!-- 数据导出 -->
    <div class="panel">
      <div class="panel-head"><h3>数据导出</h3></div>
      <div style="display: flex; gap: 12px; align-items: center; flex-wrap: wrap">
        <label class="muted" style="font-size: 13px">实体类型</label>
        <select v-model="exportType" style="padding: 6px 8px; border-radius: 4px; border: 1px solid var(--border)">
          <option value="">全部</option>
          <option value="lyg:Region">Region（地区）</option>
          <option value="lyg:Commodity">Commodity（品种）</option>
          <option value="lyg:DisasterEvent">DisasterEvent（灾损）</option>
        </select>
        <label class="muted" style="font-size: 13px">格式</label>
        <select v-model="exportFmt" style="padding: 6px 8px; border-radius: 4px; border: 1px solid var(--border)">
          <option value="csv">CSV（Excel 可打开）</option>
          <option value="json">JSON</option>
        </select>
        <button :disabled="exporting" @click="doExport">
          {{ exporting ? '导出中…' : '下载实体数据' }}
        </button>
      </div>
      <div class="muted" style="margin-top: 8px; font-size: 12px">
        导出 accepted 状态的实体，最多 1 万条；CSV 已加 BOM，Excel 打开中文不乱码。
      </div>
    </div>

    <!-- 离群值检测 -->
    <div class="panel">
      <div class="panel-head">
        <h3>异常检测 · 离群观测值</h3>
        <button class="btn-small" :disabled="loadingOutliers" @click="loadOutliers">
          {{ loadingOutliers ? '检测中…' : '重新检测' }}
        </button>
      </div>
      <div class="muted" style="font-size: 12px; margin-bottom: 8px">
        基于 Z-score（|z| &gt; 2）自动发现偏离指标均值的观测值，需人工复核是否为数据错误或真实极值。
      </div>
      <table v-if="outliers.length">
        <thead>
          <tr><th>指标</th><th>周期</th><th>观测值</th><th>均值</th><th>Z-score</th></tr>
        </thead>
        <tbody>
          <tr v-for="o in outliers" :key="o.id">
            <td style="font-size: 12px">{{ o.indicator_code }}</td>
            <td class="muted">{{ o.period }}</td>
            <td><strong>{{ Number(o.value).toLocaleString() }}</strong></td>
            <td class="muted" style="font-size: 12px">{{ o.mean }}</td>
            <td>
              <span class="tag" :class="Math.abs(o.z_score) > 50 ? 'warn' : ''">
                {{ o.z_score }}
              </span>
            </td>
          </tr>
        </tbody>
      </table>
      <div v-else class="muted">{{ loadingOutliers ? '检测中…' : '未发现离群值' }}</div>
    </div>
  </div>
</template>

<style scoped>
.panel-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}
.panel-head h3 { margin: 0; font-size: 15px; font-weight: 600; }
.upload-result {
  display: flex;
  gap: 12px;
  align-items: center;
  padding: 8px 12px;
  background: var(--bg-secondary);
  border-radius: 6px;
  font-size: 13px;
}
.btn-small {
  padding: 2px 8px;
  font-size: 12px;
}
</style>
