import { useCallback, useEffect, useRef, useState } from 'react'

/**
 * 文档接入工作台。
 * 对接业务服务：上传、任务列表、任务详情、条款预览。
 */

const API_BASE = (import.meta.env.VITE_LYG_API as string | undefined) ?? 'http://127.0.0.1:8080'

type Job = {
  id: string
  category: string
  status: string
  progress: Record<string, unknown>
  error: string | null
  created_at: string
  finished_at: string | null
  file_name: string | null
}

type Step = {
  stage: string
  status: string
  error: string | null
}

type Detail = {
  job: Job
  steps: Step[]
  file_name: string | null
  sha256: string | null
}

type Clause = {
  id: string
  clause_no: string
  clause_text: string
  clause_type: string | null
}

type Envelope<T> = { code: number; message: string; data: T }

const STATUS_LABEL: Record<string, string> = {
  queued: '排队中',
  running: '处理中',
  succeeded: '已完成',
  partial: '部分完成',
  failed: '失败',
  cancelled: '已取消',
}

const STATUS_COLOR: Record<string, string> = {
  queued: '#8fa3bf',
  running: '#38bdf8',
  succeeded: '#34d399',
  partial: '#fbbf24',
  failed: '#f87171',
}

async function fetchJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, init)
  const payload = (await response.json()) as Envelope<T>
  if (!response.ok || payload.code !== 0) {
    throw new Error(payload.message || `请求失败（HTTP ${response.status}）`)
  }
  return payload.data
}

export function IngestWorkspace() {
  const [jobs, setJobs] = useState<Job[]>([])
  const [detail, setDetail] = useState<Detail | null>(null)
  const [clauses, setClauses] = useState<Clause[]>([])
  const [title, setTitle] = useState('')
  const [uploading, setUploading] = useState(false)
  const [dragging, setDragging] = useState(false)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const fileRef = useRef<HTMLInputElement>(null)

  const loadJobs = useCallback(async () => {
    try {
      const data = await fetchJson<{ items: Job[] }>('/api/v1/ingest/jobs?page_size=20')
      setJobs(data.items)
      setError('')
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    loadJobs()
  }, [loadJobs])

  // 有未完成任务时轮询，完成后自动停止
  useEffect(() => {
    const pending = jobs.some((job) => ['queued', 'running'].includes(job.status))
    if (!pending) return undefined
    const timer = setInterval(loadJobs, 3000)
    return () => clearInterval(timer)
  }, [jobs, loadJobs])

  const openJob = useCallback(async (jobId: string) => {
    try {
      const data = await fetchJson<Detail>(`/api/v1/ingest/jobs/${jobId}`)
      setDetail(data)
      setClauses([])
      const category = data.job.category
      const sha = data.sha256
      if (category && sha && data.job.status === 'succeeded') {
        const docId = `lyg-data:${category}/${sha.slice(0, 16)}`
        try {
          const result = await fetchJson<{ items: Clause[] }>(
            `/api/v1/policies/${docId}/clauses`)
          setClauses(result.items)
        } catch {
          // 该文档尚未产出条款时忽略
        }
      }
    } catch (err) {
      setError((err as Error).message)
    }
  }, [])

  const upload = useCallback(async (file: File) => {
    setUploading(true)
    setError('')
    try {
      const form = new FormData()
      form.append('file', file)
      const query = title.trim() ? `?title=${encodeURIComponent(title.trim())}` : ''
      const result = await fetchJson<{ job_id: string }>(
        `/api/v1/ingest/upload${query}`, { method: 'POST', body: form })
      setTitle('')
      await loadJobs()
      await openJob(result.job_id)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setUploading(false)
    }
  }, [title, loadJobs, openJob])

  const onDrop = (event: React.DragEvent<HTMLDivElement>) => {
    event.preventDefault()
    setDragging(false)
    const file = event.dataTransfer.files?.[0]
    if (file) upload(file)
  }

  const progressText = (job: Job) => {
    const progress = job.progress || {}
    const parts: string[] = []
    if (progress.parser) parts.push(`解析: ${progress.parser}`)
    if (progress.split_mode) parts.push(`切分: ${progress.split_mode}`)
    if (progress.clauses !== undefined) parts.push(`条款: ${progress.clauses}`)
    if (progress.labeled !== undefined) parts.push(`标注: ${progress.labeled}`)
    if (progress.elapsed_ms) parts.push(`${progress.elapsed_ms} ms`)
    return parts.join(' · ')
  }

  return (
    <div style={{ display: 'grid', gap: 16 }}>
      <section style={panelStyle}>
        <header style={headerStyle}>
          <div>
            <h3 style={titleStyle}>文档接入</h3>
            <p style={subtitleStyle}>
              支持 PDF、DOCX、XLSX、HTML、TXT、MD；上传后自动解析、切分、抽取并入库
            </p>
          </div>
        </header>

        <div
          style={{
            ...dropZoneStyle,
            borderColor: dragging ? '#38bdf8' : '#2c3a52',
            background: dragging ? 'rgba(56,189,248,0.08)' : '#0e1725',
          }}
          onDragOver={(event) => { event.preventDefault(); setDragging(true) }}
          onDragLeave={() => setDragging(false)}
          onDrop={onDrop}
          onClick={() => fileRef.current?.click()}
        >
          <input
            ref={fileRef}
            type="file"
            accept=".pdf,.docx,.xlsx,.html,.htm,.txt,.md"
            style={{ display: 'none' }}
            onChange={(event) => {
              const file = event.target.files?.[0]
              if (file) upload(file)
              event.target.value = ''
            }}
          />
          <p style={{ margin: 0, fontSize: 15, color: '#dbe6f5' }}>
            {uploading ? '上传中…' : '拖拽文件到此处，或点击选择文件'}
          </p>
          <p style={{ margin: '6px 0 0', fontSize: 12, color: '#8fa3bf' }}>
            单文件上限 50MB，按内容指纹自动去重
          </p>
        </div>

        <div style={{ marginTop: 12, display: 'flex', gap: 10, alignItems: 'center' }}>
          <input
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            placeholder="可选：文档标题（不填则用文件名）"
            style={inputStyle}
          />
        </div>

        {error ? <p style={{ color: '#f87171', marginTop: 10 }}>{error}</p> : null}
      </section>

      <section style={panelStyle}>
        <header style={headerStyle}>
          <h3 style={titleStyle}>导入任务</h3>
          <span style={{ fontSize: 12, color: '#8fa3bf' }}>共 {jobs.length} 条</span>
        </header>

        {loading ? <p style={subtitleStyle}>加载中…</p> : null}
        {!loading && !jobs.length ? <p style={subtitleStyle}>暂无任务</p> : null}

        {jobs.length ? (
          <table style={tableStyle}>
            <thead>
              <tr>
                <th style={thStyle}>文件</th>
                <th style={thStyle}>状态</th>
                <th style={thStyle}>处理摘要</th>
                <th style={thStyle}>创建时间</th>
                <th style={thStyle} />
              </tr>
            </thead>
            <tbody>
              {jobs.map((job) => (
                <tr key={job.id}>
                  <td style={tdStyle}>{job.file_name || job.id}</td>
                  <td style={tdStyle}>
                    <span style={{ ...tagStyle, color: STATUS_COLOR[job.status] || '#8fa3bf' }}>
                      {STATUS_LABEL[job.status] || job.status}
                    </span>
                  </td>
                  <td style={{ ...tdStyle, fontSize: 12, color: '#8fa3bf' }}>
                    {progressText(job) || (job.error ? job.error.slice(0, 60) : '—')}
                  </td>
                  <td style={{ ...tdStyle, fontSize: 12, color: '#8fa3bf' }}>
                    {job.created_at?.replace('T', ' ').slice(0, 19)}
                  </td>
                  <td style={tdStyle}>
                    <button style={ghostButton} onClick={() => openJob(job.id)}>详情</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : null}
      </section>

      {detail ? (
        <section style={panelStyle}>
          <header style={headerStyle}>
            <div>
              <h3 style={titleStyle}>{detail.file_name || detail.job.id}</h3>
              <p style={subtitleStyle}>
                状态 {STATUS_LABEL[detail.job.status] || detail.job.status}
                {` · 分类 ${detail.job.category}`}
                {detail.sha256 ? ` · 指纹 ${detail.sha256.slice(0, 16)}` : ''}
              </p>
            </div>
            <button style={ghostButton} onClick={() => setDetail(null)}>收起</button>
          </header>

          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 12 }}>
            {detail.steps.map((step, index) => (
              <span key={`${step.stage}-${index}`} style={{
                ...tagStyle,
                color: step.status === 'succeeded' ? '#34d399'
                  : step.status === 'failed' ? '#f87171' : '#8fa3bf',
              }}>
                {step.stage} · {step.status}
              </span>
            ))}
          </div>

          {detail.job.error ? (
            <p style={{ color: '#f87171', fontSize: 12 }}>{detail.job.error}</p>
          ) : null}

          {clauses.length ? (
            <>
              <p style={{ ...subtitleStyle, margin: '4px 0 10px' }}>
                已入库 {clauses.length} 条条款
              </p>
              <div style={{ display: 'grid', gap: 10 }}>
                {clauses.map((clause) => (
                  <article key={clause.id} style={clauseStyle}>
                    <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
                      <strong style={{ fontSize: 13 }}>{clause.clause_no}</strong>
                      <span style={tagStyle}>{clause.clause_type || '未标注'}</span>
                    </div>
                    <p style={{ margin: '8px 0 0', fontSize: 13, color: '#b9c8dc', lineHeight: 1.7 }}>
                      {clause.clause_text}
                    </p>
                  </article>
                ))}
              </div>
            </>
          ) : (
            <p style={subtitleStyle}>
              {detail.job.status === 'succeeded'
                ? '暂无条款明细（可能为无条款结构文本，可在图谱浏览中查看）'
                : '任务完成后显示条款'}
            </p>
          )}
        </section>
      ) : null}
    </div>
  )
}

const panelStyle: React.CSSProperties = {
  background: '#111a29',
  border: '1px solid #24324a',
  borderRadius: 14,
  padding: '18px 20px',
}
const headerStyle: React.CSSProperties = {
  display: 'flex',
  justifyContent: 'space-between',
  alignItems: 'flex-start',
  gap: 12,
  marginBottom: 14,
}
const titleStyle: React.CSSProperties = { margin: 0, fontSize: 16, color: '#e6edf7' }
const subtitleStyle: React.CSSProperties = { margin: '4px 0 0', fontSize: 12, color: '#8fa3bf' }
const dropZoneStyle: React.CSSProperties = {
  border: '1px dashed #2c3a52',
  borderRadius: 12,
  padding: '28px 20px',
  textAlign: 'center',
  cursor: 'pointer',
}
const inputStyle: React.CSSProperties = {
  flex: 1,
  background: '#0e1725',
  border: '1px solid #2c3a52',
  borderRadius: 8,
  padding: '8px 12px',
  color: '#dbe6f5',
  fontSize: 13,
}
const tableStyle: React.CSSProperties = { width: '100%', borderCollapse: 'collapse', fontSize: 13 }
const thStyle: React.CSSProperties = {
  textAlign: 'left',
  padding: '8px 10px',
  color: '#8fa3bf',
  fontWeight: 500,
  borderBottom: '1px solid #24324a',
  fontSize: 12,
}
const tdStyle: React.CSSProperties = {
  padding: '9px 10px',
  borderBottom: '1px solid #1b2638',
  color: '#dbe6f5',
}
const tagStyle: React.CSSProperties = {
  display: 'inline-block',
  padding: '1px 9px',
  borderRadius: 999,
  border: '1px solid #2c3a52',
  fontSize: 12,
}
const ghostButton: React.CSSProperties = {
  background: 'transparent',
  border: '1px solid #2c3a52',
  color: '#7dd3fc',
  borderRadius: 8,
  padding: '5px 12px',
  fontSize: 12,
  cursor: 'pointer',
}
const clauseStyle: React.CSSProperties = {
  background: '#0e1725',
  border: '1px solid #1e2a3d',
  borderRadius: 10,
  padding: '12px 14px',
}