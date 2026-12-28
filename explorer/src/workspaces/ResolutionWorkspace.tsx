import { useCallback, useEffect, useState } from 'react'

/**
 * 实体消歧工作台。
 * 对接业务服务：候选扫描、合并预览、执行合并。
 */

const API_BASE = (import.meta.env.VITE_LYG_API as string | undefined) ?? 'http://127.0.0.1:8080'

type Side = { id: string; pref_label: string | null }

type Candidate = {
  entity_type: string
  left: Side
  right: Side
  similarity: number
  confidence: string
  reason: string
  suggested_primary: string
}

type Envelope<T> = { code: number; message: string; data: T }

async function fetchJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, init)
  const payload = (await response.json()) as Envelope<T>
  if (!response.ok || payload.code !== 0) {
    throw new Error(payload.message || `请求失败（HTTP ${response.status}）`)
  }
  return payload.data
}

const TYPE_LABEL: Record<string, string> = {
  'lyg:Commodity': '粮油品种',
  'lyg-policy:PolicyInstrument': '政策工具',
  'lyg:Region': '地区',
  'lyg:Organization': '组织',
  'lyg-global:IntelligenceSource': '情报源',
}

export function ResolutionWorkspace() {
  const [candidates, setCandidates] = useState<Candidate[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const data = await fetchJson<{ items: Candidate[] }>(
        '/api/v1/entity-resolution/candidates')
      setCandidates(data.items)
      setError('')
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])

  const merge = useCallback(async (candidate: Candidate, primary: Side, duplicate: Side) => {
    const label = duplicate.pref_label || duplicate.id
    if (!window.confirm(`确认把「${label}」合并到「${primary.pref_label || primary.id}」？此操作会重定向关系并保留审计。`)) {
      return
    }
    setBusy(candidate.left.id + candidate.right.id)
    setMessage('')
    try {
      const result = await fetchJson<{ relationships_moved: number; entities_superseded: number }>(
        '/api/v1/entity-resolution/merge',
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ primary_id: primary.id, duplicate_ids: [duplicate.id] }),
        })
      setMessage(`已合并：迁移关系 ${result.relationships_moved} 条，标记 ${result.entities_superseded} 个实体`)
      await load()
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy('')
    }
  }, [load])

  return (
    <div style={{ display: 'grid', gap: 16 }}>
      <section style={panelStyle}>
        <header style={headerStyle}>
          <div>
            <h3 style={titleStyle}>重复实体候选</h3>
            <p style={subtitleStyle}>
              同类型实体中标签归一后指向同一词表概念（高置信）或名称高度相似（中置信）的组合
            </p>
          </div>
          <button style={ghostButton} onClick={load} disabled={loading}>
            {loading ? '扫描中…' : '重新扫描'}
          </button>
        </header>

        {error ? <p style={{ color: '#f87171' }}>{error}</p> : null}
        {message ? <p style={{ color: '#34d399' }}>{message}</p> : null}

        {loading ? <p style={subtitleStyle}>扫描中…</p> : null}
        {!loading && !candidates.length ? (
          <p style={subtitleStyle}>当前没有待处理的重复实体</p>
        ) : null}

        {candidates.length ? (
          <table style={tableStyle}>
            <thead>
              <tr>
                <th style={thStyle}>类型</th>
                <th style={thStyle}>实体 A</th>
                <th style={thStyle}>实体 B</th>
                <th style={thStyle}>相似度</th>
                <th style={thStyle}>置信</th>
                <th style={thStyle}>操作</th>
              </tr>
            </thead>
            <tbody>
              {candidates.map((candidate, index) => {
                const key = `${candidate.left.id}-${candidate.right.id}-${index}`
                const disabled = busy === candidate.left.id + candidate.right.id
                return (
                  <tr key={key}>
                    <td style={tdStyle}>
                      <span style={tagStyle}>
                        {TYPE_LABEL[candidate.entity_type] || candidate.entity_type.split(':').pop()}
                      </span>
                    </td>
                    <td style={tdStyle}>
                      <div>{candidate.left.pref_label || '—'}</div>
                      <div style={{ fontSize: 11, color: '#8fa3bf' }}>
                        {candidate.left.id.split('/').pop()}
                      </div>
                    </td>
                    <td style={tdStyle}>
                      <div>{candidate.right.pref_label || '—'}</div>
                      <div style={{ fontSize: 11, color: '#8fa3bf' }}>
                        {candidate.right.id.split('/').pop()}
                      </div>
                    </td>
                    <td style={tdStyle}>{candidate.similarity.toFixed(2)}</td>
                    <td style={tdStyle}>
                      <span style={{
                        ...tagStyle,
                        color: candidate.confidence === 'high' ? '#fbbf24' : '#8fa3bf',
                        borderColor: candidate.confidence === 'high' ? '#4a3a16' : '#2c3a52',
                      }}>
                        {candidate.confidence === 'high' ? '高' : '中'}
                      </span>
                      <div style={{ fontSize: 11, color: '#8fa3bf', marginTop: 4 }}>
                        {candidate.reason}
                      </div>
                    </td>
                    <td style={tdStyle}>
                      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                        <button
                          style={ghostButton}
                          disabled={disabled}
                          onClick={() => merge(candidate, candidate.left, candidate.right)}
                        >
                          A 为主
                        </button>
                        <button
                          style={ghostButton}
                          disabled={disabled}
                          onClick={() => merge(candidate, candidate.right, candidate.left)}
                        >
                          B 为主
                        </button>
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        ) : null}
      </section>

      <section style={panelStyle}>
        <h3 style={titleStyle}>合并规则说明</h3>
        <ul style={{ ...subtitleStyle, margin: '10px 0 0 18px', lineHeight: 1.9 }}>
          <li>仅同类型实体参与合并，跨类型永不合并</li>
          <li>被合并实体标记为 superseded，保留 ID 与合并去向，不做物理删除</li>
          <li>关系与观测值外键自动重定向，合并前写入版本快照与审计日志</li>
          <li>指标按 indicator_code 唯一、条款按文档 ID 唯一，均不参与名称消歧</li>
        </ul>
      </section>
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
  padding: '10px',
  borderBottom: '1px solid #1b2638',
  color: '#dbe6f5',
  verticalAlign: 'top',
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