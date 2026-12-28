import { useEffect, useState } from 'react'

/**
 * 政策法规工作台。
 * 数据来自业务服务 /api/v1/policies 与 /api/v1/policies/{id}/clauses。
 */

const API_BASE = (import.meta.env.VITE_LYG_API as string | undefined) ?? 'http://127.0.0.1:8080'

type Policy = {
  id: string
  title: string
  doc_number: string | null
  level: string | null
  issued_date: string | null
  status: string | null
  clause_count: number
}

type Clause = {
  id: string
  clause_no: string
  clause_text: string
  clause_type: string | null
}

type Envelope<T> = { code: number; message: string; data: T }

async function fetchJson<T>(path: string): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`)
  const payload = (await response.json()) as Envelope<T>
  if (!response.ok || payload.code !== 0) {
    throw new Error(payload.message || `请求失败（HTTP ${response.status}）`)
  }
  return payload.data
}

const TYPE_COLORS: Record<string, string> = {
  禁止: '#f87171',
  要求: '#38bdf8',
  鼓励: '#34d399',
  授权: '#fbbf24',
  定义: '#8fa3bf',
}

export function PolicyWorkspace() {
  const [policies, setPolicies] = useState<Policy[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [selected, setSelected] = useState<Policy | null>(null)
  const [clauses, setClauses] = useState<Clause[]>([])
  const [loading, setLoading] = useState(true)
  const [clauseLoading, setClauseLoading] = useState(false)
  const [error, setError] = useState('')

  const pageSize = 10

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    fetchJson<{ items: Policy[]; total: number }>(
      `/api/v1/policies?page=${page}&page_size=${pageSize}`,
    )
      .then((data) => {
        if (cancelled) return
        setPolicies(data.items)
        setTotal(data.total)
        setError('')
      })
      .catch((err: Error) => !cancelled && setError(err.message))
      .finally(() => !cancelled && setLoading(false))
    return () => {
      cancelled = true
    }
  }, [page])

  const openPolicy = async (policy: Policy) => {
    setSelected(policy)
    setClauseLoading(true)
    setClauses([])
    try {
      const data = await fetchJson<{ items: Clause[] }>(
        `/api/v1/policies/${policy.id}/clauses`,
      )
      setClauses(data.items)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setClauseLoading(false)
    }
  }

  const pages = Math.max(1, Math.ceil(total / pageSize))

  return (
    <div style={{ display: 'grid', gap: 16 }}>
      <section style={panelStyle}>
        <header style={headerStyle}>
          <div>
            <h3 style={titleStyle}>政策法规库</h3>
            <p style={subtitleStyle}>
              共 {total} 份政策文件 · 数据源：国家粮食和物资储备局
            </p>
          </div>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            <button style={ghostButton} disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>
              上一页
            </button>
            <span style={{ color: '#8fa3bf', fontSize: 12 }}>
              {page} / {pages}
            </span>
            <button style={ghostButton} disabled={page >= pages} onClick={() => setPage((p) => p + 1)}>
              下一页
            </button>
          </div>
        </header>

        {error ? <p style={{ color: '#f87171' }}>{error}</p> : null}
        {loading ? <p style={subtitleStyle}>加载中…</p> : null}

        {!loading && (
          <table style={tableStyle}>
            <thead>
              <tr>
                <th style={thStyle}>政策标题</th>
                <th style={thStyle}>文号</th>
                <th style={thStyle}>层级</th>
                <th style={thStyle}>发布日期</th>
                <th style={thStyle}>条款</th>
                <th style={thStyle} />
              </tr>
            </thead>
            <tbody>
              {policies.map((policy) => (
                <tr key={policy.id}>
                  <td style={tdStyle}>{policy.title}</td>
                  <td style={{ ...tdStyle, color: '#8fa3bf' }}>{policy.doc_number || '—'}</td>
                  <td style={tdStyle}>
                    <span style={tagStyle}>{policy.level || '未标注'}</span>
                  </td>
                  <td style={{ ...tdStyle, color: '#8fa3bf' }}>{policy.issued_date || '—'}</td>
                  <td style={tdStyle}>{policy.clause_count}</td>
                  <td style={tdStyle}>
                    <button style={ghostButton} onClick={() => openPolicy(policy)}>
                      查看条款
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      {selected ? (
        <section style={panelStyle}>
          <header style={headerStyle}>
            <div>
              <h3 style={titleStyle}>{selected.title}</h3>
              <p style={subtitleStyle}>
                文号 {selected.doc_number || '未标注'} · 状态 {selected.status || '待确认'}
                · 条款 {selected.clause_count} 条
              </p>
            </div>
            <a
              href={`http://127.0.0.1:8080/docs#/provenance`}
              style={{ color: '#38bdf8', fontSize: 12 }}
              target="_blank"
              rel="noreferrer"
            >
              接口文档
            </a>
          </header>

          {clauseLoading ? <p style={subtitleStyle}>加载条款…</p> : null}

          <div style={{ display: 'grid', gap: 10 }}>
            {clauses.map((clause) => (
              <article key={clause.id} style={clauseStyle}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                  <strong style={{ fontSize: 13 }}>{clause.clause_no}</strong>
                  <span
                    style={{
                      ...tagStyle,
                      color: TYPE_COLORS[clause.clause_type || ''] || '#8fa3bf',
                      borderColor: TYPE_COLORS[clause.clause_type || ''] || '#2c3a52',
                    }}
                  >
                    {clause.clause_type || '未标注'}
                  </span>
                </div>
                <p style={{ margin: '8px 0 0', color: '#b9c8dc', lineHeight: 1.7, fontSize: 13 }}>
                  {clause.clause_text}
                </p>
              </article>
            ))}
          </div>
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
  color: '#8fa3bf',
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