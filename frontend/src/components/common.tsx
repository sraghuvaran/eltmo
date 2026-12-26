import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api'

export function useApi<T>(url: string | null, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const latest = useRef(0)
  const load = useCallback(async () => {
    if (!url) return
    const mine = ++latest.current
    setLoading(true)
    try {
      const result = await api.get<T>(url)
      if (mine !== latest.current) return // a newer request (another project, branch or filter) took over
      setData(result)
      setError(null)
    } catch (e) {
      if (mine !== latest.current) return
      setError((e as Error).message)
    } finally {
      if (mine === latest.current) setLoading(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [url, ...deps])
  useEffect(() => {
    load()
  }, [load])
  return { data, error, loading, reload: load, setData }
}

const STATUS: Record<string, string> = {
  success: 'b-ok', pass: 'b-ok', error: 'b-bad', fail: 'b-bad', 'runtime error': 'b-bad',
  warn: 'b-warn', skipped: 'b-warn', running: 'b-info', queued: 'b-info', cancelled: 'b-warn', failed: 'b-bad',
  awaiting_approval: 'b-warn', rejected: 'b-bad', breached: 'b-bad', ok: 'b-ok',
}

export function Status({ value }: { value?: string | null }) {
  if (!value) return <span className="badge">never run</span>
  return <span className={`badge ${STATUS[value] ?? ''}`}>{value === 'awaiting_approval' ? 'needs approval' : value}</span>
}

const HEALTH: Record<string, [string, string]> = {
  healthy: ['b-ok', 'Healthy'], warning: ['b-warn', 'Warning'], failing: ['b-bad', 'Failing'], unknown: ['', 'Unknown'],
}

/** One data health status for an entity: healthy, warning, failing or unknown. */
export function HealthBadge({ value }: { value?: { status: string; reason?: string; upstream_only?: boolean } | null }) {
  if (!value) return null
  const [cls, label] = HEALTH[value.status] ?? ['', value.status]
  return (
    <span className={`badge ${cls}`} title={value.reason || label}>
      {value.upstream_only ? 'Upstream failing' : label}
    </span>
  )
}

export function healthDot(value?: { status: string } | null) {
  if (!value) return 'dot'
  return { healthy: 'dot ok', warning: 'dot warn', failing: 'dot bad' }[value.status] ?? 'dot'
}

export function statusDot(value?: string | null) {
  if (!value) return 'dot'
  if (['success', 'pass'].includes(value)) return 'dot ok'
  if (['error', 'fail', 'runtime error'].includes(value)) return 'dot bad'
  if (value === 'running' || value === 'queued') return 'dot run'
  return 'dot warn'
}

const TYPE: Record<string, string> = {
  model: 'b-accent', source: 'b-info', seed: 'b-warn', test: '', metric: 'b-info', semantic_model: 'b-info',
}

export function TypeBadge({ value }: { value: string | null | undefined }) {
  return <span className={`badge ${TYPE[value ?? ''] ?? ''}`}>{(value ?? '').replace('_', ' ')}</span>
}

export function ErrorBox({ error }: { error: string | null }) {
  return error ? <div className="error">{error}</div> : null
}

// The pieces of the logo (public/mark.svg), in the order they light up
const E_DARK = { fill: '#0F3B2E', stroke: '#0F3B2E', strokeWidth: 4, strokeLinejoin: 'round' } as const

/** The logo, built piece by piece, while a page gets its data. It waits a moment before it shows, so a quick page does not flicker. */
export function Loading() {
  return (
    <div className="page-loading" role="status">
      <svg width={48} height={48} viewBox="0 0 64 64" aria-hidden="true">
        <path d="M10 21A13 13 0 0 1 23 8H25V21Z" {...E_DARK} />
        <rect x={31} y={6} width={27} height={17} rx={5} fill="#0F3B2E" />
        <rect x={8} y={26} width={37} height={12} rx={5} fill="#FF8A4A" />
        <path d="M10 43H25V56H23A13 13 0 0 1 10 43Z" {...E_DARK} />
        <rect x={31} y={41} width={27} height={17} rx={5} fill="#8ED2B0" />
      </svg>
      Loading…
    </div>
  )
}

/** What a page shows until its data arrives: the loading mark, or the error if the request failed (never a blank page). */
export function Pending({ error }: { error?: string | null }) {
  return error ? <div className="error" style={{ margin: 16 }}>Could not load this page: {error}</div> : <Loading />
}

export function Empty({ children }: { children: React.ReactNode }) {
  return <div className="empty">{children}</div>
}

export function fmtTime(s?: string | null) {
  if (!s) return '–'
  const d = new Date(/(?:Z|[+-]\d\d:?\d\d)$/i.test(s) ? s : s + 'Z')
  return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}

/** A calendar day, such as 3 Mar 2027. A plain date is that day everywhere, whatever the time zone. */
export const fmtDay = (s: string) => new Date(s.length === 10 ? `${s}T12:00:00` : s).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })

export function fmtSecs(n?: number | null) {
  if (n === null || n === undefined) return '–'
  if (n < 1) return `${Math.round(n * 1000)} ms`
  if (n < 60) return `${n.toFixed(1)} s`
  return `${Math.floor(n / 60)}m ${Math.round(n % 60)}s`
}

export const shortId = (uid: string) => uid.split('.').slice(2).join('.') || uid

export function NeedsArtifacts({ projectId }: { projectId: number }) {
  const { data: b } = useApi<{ environment: string | null; last_run: { id: number; job_id: number; job: string; status: string; error: string } | null }>(`/api/projects/${projectId}/env-build`)
  if (b?.environment) {
    const r = b.last_run
    return (
      <Empty>
        <p>{b.environment} has no <code>manifest.json</code> yet.</p>
        {r
          ? <p>Its latest job run, <a href={`/p/${projectId}/jobs/${r.job_id}`}>{r.job}</a>, {r.status === 'success' ? 'finished but left no manifest. Run it again.' : `${r.status}${r.error ? `: ${r.error}` : ''}`}</p>
          : <p>No job has run in {b.environment} yet. Run one of its jobs from the Jobs page and its models will show here.</p>}
      </Empty>
    )
  }
  return (
    <Empty>
      <p>This project has no <code>manifest.json</code> yet.</p>
      <p>
        Go to <a href={`/p/${projectId}/develop`}>Develop</a> and run <code>build</code> (or <code>parse</code>) to
        generate it.
      </p>
    </Empty>
  )
}

const CERT: Record<string, string> = { certified: 'b-ok', draft: '', deprecated: 'b-bad' }

/** Certified / Draft / Deprecated, as a small badge. */
export function CertBadge({ value }: { value?: string | null }) {
  if (!value) return null
  const text = value === 'certified' ? '✓ certified' : value
  return <span className={`badge ${CERT[value] ?? ''}`} title={value === 'certified' ? 'Vouched for by an admin' : value === 'deprecated' ? 'Do not build new things on this' : 'Not certified yet'}>{text}</span>
}

const SENS: Record<string, string> = { pii: 'b-bad', restricted: 'b-bad', confidential: 'b-warn', internal: 'b-info', public: '' }

export function SensitivityBadge({ level, inherited, derived }: { level?: string | null; inherited?: boolean; derived?: boolean }) {
  if (!level) return null
  const how = derived ? 'derived from ' : inherited ? 'carries ' : ''
  return <span className={`badge ${SENS[level] ?? ''}`} title={derived ? 'Calculated from a sensitive column; may no longer be sensitive' : inherited ? 'Not tagged here, but fed unchanged by a sensitive column' : 'Tagged in the YAML'} style={derived ? { opacity: 0.7 } : undefined}>{how}{level}</span>
}
