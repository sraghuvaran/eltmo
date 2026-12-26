import { useState } from 'react'
import { qs } from '../api'
import { useSession } from '../components/auth'
import { Empty, ErrorBox, Pending, fmtTime, useApi } from '../components/common'
import { Button, ActionBar } from '../components/ui'

interface Meta { id: string; title: string; description: string; period: boolean }
interface Report {
  id: string; title: string; description: string; since: string | null; until: string | null
  generated_at: string; columns: { key: string; label: string }[]; rows: Record<string, string | number | null>[]
  summary: { label: string; value: string | number }[]
}

const PERIODS: [string, string][] = [['7', 'Last 7 days'], ['30', 'Last 30 days'], ['90', 'Last 90 days'], ['365', 'Last year'], ['custom', 'Pick dates']]
const day = (offset: number) => new Date(Date.now() - offset * 86400000).toISOString().slice(0, 10)
const TIMES = ['at', 'last_sign_in', 'token_last_used']
const WRAP = ['query', 'project_access', 'what', 'detail', 'from']
const BAD = /^(refused|failed|disabled|no sign-in|never)/i

export default function Compliance() {
  const { can } = useSession()
  const admin = can('admin')
  const { data: metas, error: metaError } = useApi<Meta[]>(admin ? '/api/compliance/reports' : null)
  const [id, setId] = useState('access_review')
  const [span, setSpan] = useState('30')
  const [from, setFrom] = useState(day(30))
  const [to, setTo] = useState(day(0))
  const meta = metas?.find((m) => m.id === id)
  const range = span === 'custom' ? { since: from, until: to } : { since: day(Number(span)), until: day(0) }
  const query = meta?.period ? range : {}
  const url = admin && meta ? `/api/compliance/reports/${id}${qs(query)}` : null
  const { data, error, loading, reload } = useApi<Report>(url)
  if (!admin) return <Empty>Only admins can see compliance reports.</Empty>
  const file = (format: 'csv' | 'pdf') => `/api/compliance/reports/${id}${qs({ ...query, format })}`

  return (
    <>
      <div className="page-head">
        <div><h1>Compliance reports</h1><div className="sub">Evidence for access reviews and audits, built from the audit log, users, deployments and your data tags. Every export is itself recorded in the audit log.</div></div>
        <ActionBar>
          <Button onClick={reload}>Refresh</Button>
          <Button icon="download" href={file('csv')} download="report.csv">CSV</Button>
          <Button variant="primary" icon="download" href={file('pdf')} download="report.pdf">PDF</Button>
        </ActionBar>
      </div>
      <ErrorBox error={metaError} />
      <div className="row" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 12 }}>
        {metas?.map((m) => (
          <button key={m.id} className={m.id === id ? 'primary' : 'ghost'} onClick={() => setId(m.id)}>{m.title}</button>
        ))}
      </div>
      {meta && <p className="hint" style={{ marginTop: 0 }}>{meta.description}</p>}
      {meta?.period && (
        <div className="row" style={{ alignItems: 'flex-end', marginBottom: 12 }}>
          <div className="field"><label>Period</label>
            <select value={span} onChange={(e) => setSpan(e.target.value)}>{PERIODS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></div>
          {span === 'custom' && <>
            <div className="field"><label>From</label><input type="date" value={from} max={to} onChange={(e) => setFrom(e.target.value)} /></div>
            <div className="field"><label>To</label><input type="date" value={to} min={from} onChange={(e) => setTo(e.target.value)} /></div>
          </>}
        </div>
      )}
      <ErrorBox error={error} />
      {!data && !error && <Pending />}
      {data && (
        <>
          <div className="row" style={{ gap: 12, flexWrap: 'wrap', marginBottom: 12 }}>
            {data.summary.map((s, i) => (
              <div className="panel" key={i} style={{ margin: 0, minWidth: 120, padding: '8px 14px', opacity: loading ? 0.6 : 1 }}>
                <div className="hint">{s.label}</div><b style={{ fontSize: typeof s.value === 'number' ? 20 : 13 }}>{s.value}</b>
              </div>
            ))}
          </div>
          {data.rows.length ? (
            <div className="table-wrap panel">
              <table>
                <thead><tr>{data.columns.map((c) => <th key={c.key}>{c.label}</th>)}</tr></thead>
                <tbody>
                  {data.rows.slice(0, 500).map((r, i) => (
                    <tr key={i}>
                      {data.columns.map((c) => {
                        const v = r[c.key]
                        const text = v === null || v === undefined || v === '' ? '–' : TIMES.includes(c.key) ? fmtTime(String(v)) : String(v)
                        return <td key={c.key} style={WRAP.includes(c.key) ? { maxWidth: 420, wordBreak: 'break-word' } : { whiteSpace: 'nowrap' }}>
                          {['result', 'review', 'status'].includes(c.key) && v ? <span className={`badge ${BAD.test(text) ? 'b-bad' : 'b-ok'}`}>{text}</span> : text}
                        </td>
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
              {data.rows.length > 500 && <p className="hint" style={{ padding: 8 }}>Showing the first 500 of {data.rows.length} rows. The CSV and PDF hold all of them.</p>}
            </div>
          ) : <Empty>Nothing to report for this period.</Empty>}
        </>
      )}
    </>
  )
}
