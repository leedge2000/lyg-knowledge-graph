import { useEffect, useMemo, useState } from 'react'

/**
 * 指标数据工作台。
 * 数据来自业务服务 /api/v1/indicators 与 /api/v1/indicators/{code}/series。
 * 图表用 SVG 绘制，避免为一张折线图引入图表库。
 */

const API_BASE = (import.meta.env.VITE_LYG_API as string | undefined) ?? 'http://127.0.0.1:8080'

type Indicator = {
  id: string
  code: string
  pref_label: string
  unit: string | null
  caliber: string | null
  observation_count: number
}

type Point = {
  id: string
  period: string
  value: number
  unit: string
  caliber: string
  is_revised: boolean
}

type Series = {
  indicator_code: string
  unit: string
  caliber: string
  points: Point[]
  count: number
  revision_count: number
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

function LineChart({ points, unit }: { points: Point[]; unit: string }) {
  const width = 920
  const height = 320
  const padding = { top: 20, right: 24, bottom: 44, left: 64 }

  const geometry = useMemo(() => {
    const values = points.map((point) => point.value)
    const min = Math.min(...values)
    const max = Math.max(...values)
    const span = max - min || 1
    const innerWidth = width - padding.left - padding.right
    const innerHeight = height - padding.top - padding.bottom
    const step = points.length > 1 ? innerWidth / (points.length - 1) : 0

    const coords = points.map((point, index) => ({
      x: padding.left + index * step,
      y: padding.top + innerHeight - ((point.value - min) / span) * innerHeight,
      point,
    }))
    return { coords, min, max, innerHeight }
  }, [points])

  const path = geometry.coords.map((item, index) =>
    `${index === 0 ? 'M' : 'L'}${item.x.toFixed(1)},${item.y.toFixed(1)}`).join(' ')

  const ticks = [geometry.max, (geometry.max + geometry.min) / 2, geometry.min]

  return (
    <svg viewBox={`0 0 ${width} ${height}`} style={{ width: '100%', height: 'auto' }}>
      <rect x={0} y={0} width={width} height={height} fill="transparent" />
      {ticks.map((tick, index) => {
        const y = padding.top + geometry.innerHeight - ((tick - geometry.min) / (geometry.max - geometry.min || 1)) * geometry.innerHeight
        return (
          <g key={`tick-${index}`}>
            <line x1={padding.left} x2={width - padding.right} y1={y} y2={y} stroke="#1e2a3d" strokeDasharray="4 6" />
            <text x={padding.left - 10} y={y + 4} fill="#8fa3bf" fontSize={11} textAnchor="end">
              {tick.toFixed(1)}
            </text>
          </g>
        )
      })}

      <path d={path} fill="none" stroke="#38bdf8" strokeWidth={2.5} strokeLinejoin="round" />

      {geometry.coords.map((item) => (
        <g key={item.point.id}>
          <circle cx={item.x} cy={item.y} r={3.5} fill="#22d3ee" />
          <title>{`${item.point.period}: ${item.point.value} ${unit}`}</title>
        </g>
      ))}

      {geometry.coords.map((item, index) => (
        index % Math.ceil(points.length / 10) === 0 ? (
          <text
            key={`label-${item.point.id}`}
            x={item.x}
            y={height - 16}
            fill="#8fa3bf"
            fontSize={11}
            textAnchor="middle"
          >
            {item.point.period}
          </text>
        ) : null
      ))}

      <text x={padding.left} y={14} fill="#8fa3bf" fontSize={11}>
        单位：{unit}
      </text>
    </svg>
  )
}

export function IndicatorWorkspace() {
  const [indicators, setIndicators] = useState<Indicator[]>([])
  const [code, setCode] = useState('')
  const [series, setSeries] = useState<Series | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  useEffect(() => {
    let cancelled = false
    fetchJson<{ items: Indicator[] }>('/api/v1/indicators')
      .then((data) => {
        if (cancelled) return
        setIndicators(data.items)
        if (data.items.length) setCode(data.items[0].code)
      })
      .catch((err: Error) => !cancelled && setError(err.message))
      .finally(() => !cancelled && setLoading(false))
    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    if (!code) return
    let cancelled = false
    setLoading(true)
    fetchJson<Series>(`/api/v1/indicators/${code}/series`)
      .then((data) => !cancelled && setSeries(data))
      .catch((err: Error) => !cancelled && setError(err.message))
      .finally(() => !cancelled && setLoading(false))
    return () => {
      cancelled = true
    }
  }, [code])

  return (
    <div style={{ display: 'grid', gap: 16 }}>
      <section style={panelStyle}>
        <header style={headerStyle}>
          <div>
            <h3 style={titleStyle}>农业经济指标</h3>
            <p style={subtitleStyle}>
              不同来源口径独立展示，不做跨口径合并
            </p>
          </div>
          <select
            value={code}
            onChange={(event) => setCode(event.target.value)}
            style={selectStyle}
          >
            {indicators.map((indicator) => (
              <option key={indicator.id} value={indicator.code}>
                {indicator.pref_label}（{indicator.unit || '—'}）
              </option>
            ))}
          </select>
        </header>

        {error ? <p style={{ color: '#f87171' }}>{error}</p> : null}
        {loading && !series ? <p style={subtitleStyle}>加载中…</p> : null}

        {series ? (
          <>
            <p style={subtitleStyle}>
              口径：{series.caliber} · 观测 {series.count} 个 · 修订 {series.revision_count} 次
            </p>
            {series.points.length > 1 ? (
              <LineChart points={series.points} unit={series.unit} />
            ) : (
              <p style={subtitleStyle}>该指标仅 1 个观测值，无法绘制趋势。</p>
            )}
          </>
        ) : null}
      </section>

      {series ? (
        <section style={panelStyle}>
          <table style={tableStyle}>
            <thead>
              <tr>
                <th style={thStyle}>期间</th>
                <th style={thStyle}>数值</th>
                <th style={thStyle}>单位</th>
                <th style={thStyle}>状态</th>
              </tr>
            </thead>
            <tbody>
              {series.points.map((point) => (
                <tr key={point.id}>
                  <td style={tdStyle}>{point.period}</td>
                  <td style={tdStyle}>{point.value}</td>
                  <td style={{ ...tdStyle, color: '#8fa3bf' }}>{point.unit}</td>
                  <td style={tdStyle}>
                    <span style={{
                      ...tagStyle,
                      color: point.is_revised ? '#fbbf24' : '#34d399',
                      borderColor: point.is_revised ? '#4a3a16' : '#173d2e',
                    }}>
                      {point.is_revised ? '已修订' : '原始'}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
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
  flexWrap: 'wrap',
  marginBottom: 12,
}
const titleStyle: React.CSSProperties = { margin: 0, fontSize: 16, color: '#e6edf7' }
const subtitleStyle: React.CSSProperties = { margin: '4px 0 0', fontSize: 12, color: '#8fa3bf' }
const selectStyle: React.CSSProperties = {
  background: '#0e1725',
  border: '1px solid #2c3a52',
  color: '#dbe6f5',
  borderRadius: 8,
  padding: '8px 12px',
  fontSize: 13,
  minWidth: 260,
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