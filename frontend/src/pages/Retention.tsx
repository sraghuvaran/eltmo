import { useEffect, useState } from 'react'
import { api, qs } from '../api'
import Combobox from '../components/Combobox'
import { useSession } from '../components/auth'
import { Empty, ErrorBox, fmtTime, useApi, Loading } from '../components/common'

interface Kind { key: string; label: string; help: string }
interface Rule {
  id: number; project_id: number; project: string; environment_id: number | null; schema: string; table: string; column: string
  keep_days: number; max_delete_pct: number; enabled: boolean; reason?: string
  last_run?: { ran_at: string; by: string; deleted: number; percent: number; error?: string | null }
}
interface Retention {
  settings: Record<string, number | boolean | string>; kinds: Kind[]; min_audit_days: number
  history: { at: string; by: string; scope: string; deleted: Record<string, number>; error?: string | null }[]
  rules: Rule[]; projects: { id: number; name: string; environments: { id: number; name: string; kind: string }[] }[]
}
interface Preview { kinds: { key: string; days: number; would_delete: number }[] }
interface RulePreview { total_rows: number; would_delete: number; percent: number; over_limit: boolean }
const BLANK = { project_id: 0, environment_id: null as number | null, schema: '', table: '', column: '', keep_days: 90, max_delete_pct: 50, enabled: true }

export default function RetentionPage() {
  const { can } = useSession()
  const admin = can('admin')
  const { data, error: loadError, reload } = useApi<Retention>(admin ? '/api/retention' : null)
  const [days, setDays] = useState<Record<string, number>>({})
  const [hold, setHold] = useState(false)
  const [reason, setReason] = useState('')
  const [prev, setPrev] = useState<Preview | null>(null)
  const [form, setForm] = useState<(typeof BLANK & { id?: number }) | null>(null)
  const [rulePrev, setRulePrev] = useState<Record<number, RulePreview | string>>({})
  const [error, setError] = useState<string | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    if (!data) return
    setDays(Object.fromEntries(data.kinds.map((k) => [k.key, Number(data.settings[k.key] ?? 0)])))
    setHold(!!data.settings.hold)
    setReason(String(data.settings.hold_reason ?? ''))
  }, [data])

  const act = async (fn: () => Promise<unknown>, done?: string) => {
    setError(null); setMsg(null); setBusy(true)
    try { await fn(); if (done) setMsg(done); reload() } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const envName = (r: Rule) => data?.projects.find((p) => p.id === r.project_id)?.environments.find((e) => e.id === r.environment_id)?.name ?? 'Project connection'
  const project = data?.projects.find((p) => p.id === form?.project_id)
  // tables and columns of the chosen project and environment, so a rule names something that exists
  const [rels, setRels] = useState<{ schema: string; name: string }[]>([])
  const [cols, setCols] = useState<string[]>([])
  const relKey = form ? `${form.project_id}:${form.environment_id ?? ''}` : ''
  const getIn = async <T,>(url: string, envId: number | null): Promise<T> => {
    const headers: Record<string, string> = { 'X-Requested-With': 'eltmo', 'X-Eltmo-Environment': envId ? String(envId) : 'dev' }
    const res = await fetch(url, { headers, credentials: 'same-origin' })
    if (!res.ok) throw new Error(res.statusText)
    return res.json() as Promise<T>
  }
  useEffect(() => {
    setRels([])
    if (!form?.project_id) return
    getIn<{ relations: { schema: string; name: string }[] }>(`/api/projects/${form.project_id}/sql/schema`, form.environment_id)
      .then((r) => setRels(r.relations)).catch(() => setRels([]))
  }, [relKey])  // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    setCols([])
    if (!form?.project_id || !form.schema || !form.table) return
    getIn<{ name: string }[]>(`/api/projects/${form.project_id}/sql/columns${qs({ schema: form.schema, table: form.table })}`, form.environment_id)
      .then((c) => setCols(c.map((x) => x.name))).catch(() => setCols([]))
  }, [relKey, form?.schema, form?.table])  // eslint-disable-line react-hooks/exhaustive-deps
  if (!admin) return <Empty>Only admins can set retention.</Empty>
  const would = (key: string) => prev?.kinds.find((k) => k.key === key)?.would_delete

  return (
    <>
      <div className="page-head"><div><h1>Data retention</h1><div className="sub">Delete what you no longer need to keep: Eltmo's own records, and old rows in warehouse tables. Runs once a day. 0 keeps something forever.</div></div></div>
      <ErrorBox error={error ?? loadError} />
      {!data && !loadError && <Loading />}
      {msg && <div className="notice" style={{ marginBottom: 12 }}>{msg}</div>}
      {data && <>
        <div className="panel" style={{ marginBottom: 16 }}>
          <h2>Eltmo records</h2>
          <p className="hint">Keep the audit log at least {data.min_audit_days} days. Backups are kept by their own schedule (Runners and backups).</p>
          <table>
            <thead><tr><th>Record</th><th>Keep for (days)</th><th>Would delete now</th></tr></thead>
            <tbody>
              {data.kinds.map((k) => (
                <tr key={k.key}>
                  <td>{k.label}<div className="hint">{k.help}</div></td>
                  <td><input type="number" min={0} style={{ width: 110 }} value={days[k.key] || ''} placeholder="forever"
                    onChange={(e) => setDays({ ...days, [k.key]: e.target.value === '' ? 0 : Number(e.target.value) })} /></td>
                  <td>{prev ? (days[k.key] === prev.kinds.find((x) => x.key === k.key)?.days ? (would(k.key) ?? 0).toLocaleString() : 'save to recount') : '–'}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="row" style={{ gap: 8, marginTop: 12, alignItems: 'flex-end', flexWrap: 'wrap' }}>
            <button className="primary" disabled={busy} onClick={() => act(() => api.put('/api/retention', { ...days, hold, hold_reason: reason }), 'Retention policy saved.')}>Save policy</button>
            <button disabled={busy} onClick={() => act(async () => setPrev(await api.post<Preview>('/api/retention/preview')))}>Count what would be deleted</button>
            <button className="ghost danger" disabled={busy || hold} onClick={() => window.confirm('Delete everything older than the saved policy now? This cannot be undone.') && act(async () => {
              const out = await api.post<{ deleted: Record<string, number>; skipped?: string }>('/api/retention/run')
              setMsg(out.skipped ?? (Object.keys(out.deleted).length ? 'Deleted: ' + Object.entries(out.deleted).map(([k, n]) => `${data.kinds.find((x) => x.key === k)?.label} ${n}`).join(', ') : 'Nothing was old enough to delete.'))
              setPrev(null)
            })}>Purge now</button>
          </div>
        </div>

        <div className="panel" style={{ marginBottom: 16 }}>
          <h2>Legal hold</h2>
          <p className="hint">While a hold is on, nothing is deleted, by the daily run, by table rules, or by hand.</p>
          <div className="row" style={{ gap: 12, alignItems: 'flex-end' }}>
            <label style={{ display: 'flex', gap: 6, alignItems: 'center' }}><input type="checkbox" checked={hold} onChange={(e) => setHold(e.target.checked)} /> Hold all deletion</label>
            <input style={{ flex: 1, maxWidth: 420 }} placeholder="Why (case or ticket)" value={reason} onChange={(e) => setReason(e.target.value)} />
            <button disabled={busy} onClick={() => act(() => api.put('/api/retention', { hold, hold_reason: reason }), hold ? 'Legal hold is on.' : 'Legal hold lifted.')}>Save hold</button>
          </div>
        </div>

        <div className="panel" style={{ marginBottom: 16 }}>
          <div className="row" style={{ justifyContent: 'space-between' }}>
            <h2 style={{ margin: 0 }}>Warehouse table rules</h2>
            <button className="primary" disabled={!data.projects.length} title={data.projects.length ? undefined : 'Add a project first'} onClick={() => setForm({ ...BLANK, project_id: data.projects[0]?.id ?? 0, environment_id: data.projects[0]?.environments.find((e) => e.kind === 'production')?.id ?? null })}>Add rule</button>
          </div>
          <p className="hint">Delete rows older than N days from tables that Eltmo does not rebuild, such as raw tables loaded by dlt. The date column must be a date or timestamp. Tables that a dbt model builds are rebuilt in full, so use dbt for those.</p>
          {form && (
            <div className="row" style={{ alignItems: 'flex-end', gap: 8, flexWrap: 'wrap', marginBottom: 12 }}>
              <div className="field"><label>Project</label>
                <select value={form.project_id} onChange={(e) => setForm({ ...form, project_id: Number(e.target.value), environment_id: null })}>
                  {data.projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select></div>
              <div className="field"><label>Environment</label>
                <select value={form.environment_id ?? ''} onChange={(e) => setForm({ ...form, environment_id: e.target.value ? Number(e.target.value) : null })}>
                  <option value="">Project connection</option>
                  {project?.environments.map((e) => <option key={e.id} value={e.id}>{e.name}</option>)}</select></div>
              <div className="field"><label>Schema</label><Combobox freeText whole ariaLabel="Schema" value={form.schema} onChange={(v) => setForm({ ...form, schema: v, table: '', column: '' })} placeholder="Pick a schema" options={[...new Set(rels.map((r) => r.schema))].map((v) => ({ value: v, label: v }))} /></div>
              <div className="field"><label>Table</label><Combobox freeText whole ariaLabel="Table" value={form.table} onChange={(v) => setForm({ ...form, table: v, column: '' })} placeholder="Pick a table" options={rels.filter((r) => !form.schema || r.schema === form.schema).map((r) => ({ value: r.name, label: r.name, hint: r.schema }))} /></div>
              <div className="field"><label>Date column</label><Combobox freeText whole ariaLabel="Date column" value={form.column} onChange={(v) => setForm({ ...form, column: v })} placeholder="Pick the date column" options={cols.map((v) => ({ value: v, label: v }))} /></div>
              <div className="field"><label>Keep for (days)</label><input type="number" min={1} style={{ width: 90 }} value={form.keep_days} onChange={(e) => setForm({ ...form, keep_days: Number(e.target.value) })} /></div>
              <div className="field"><label>Safety limit (%)</label><input type="number" min={1} max={100} style={{ width: 90 }} value={form.max_delete_pct} onChange={(e) => setForm({ ...form, max_delete_pct: Number(e.target.value) })} /></div>
              <button className="primary" disabled={busy} onClick={() => act(async () => { await (form.id ? api.put(`/api/retention/rules/${form.id}`, form) : api.post('/api/retention/rules', form)); setForm(null) }, 'Rule saved.')}>Save rule</button>
              <button className="ghost" onClick={() => setForm(null)}>Cancel</button>
            </div>
          )}
          {data.rules.length ? (
            <table>
              <thead><tr><th>Table</th><th>Where</th><th>Keep</th><th>Last run</th><th /></tr></thead>
              <tbody>
                {data.rules.map((r) => {
                  const p = rulePrev[r.id]
                  return (
                    <tr key={r.id}>
                      <td><span className="mono">{r.schema}.{r.table}</span> {!r.enabled && <span className="badge b-warn">off</span>}<div className="hint">by {r.column}</div></td>
                      <td>{r.project}<div className="hint">{envName(r)}</div></td>
                      <td>{r.keep_days} days<div className="hint">stops at {r.max_delete_pct}% of rows</div></td>
                      <td>{r.last_run ? <>{fmtTime(r.last_run.ran_at)} · {r.last_run.deleted.toLocaleString()} rows{r.last_run.error && <div className="hint" style={{ color: 'var(--bad)' }}>{r.last_run.error}</div>}</> : 'never'}
                        {p && <div className="hint">{typeof p === 'string' ? p : `Now: ${p.would_delete.toLocaleString()} of ${p.total_rows.toLocaleString()} rows (${p.percent}%)${p.over_limit ? ', over the safety limit' : ''}`}</div>}</td>
                      <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                        <button className="ghost" disabled={busy} onClick={() => act(async () => {
                          try { setRulePrev({ ...rulePrev, [r.id]: await api.post<RulePreview>(`/api/retention/rules/${r.id}/preview`) }) } catch (e) { setRulePrev({ ...rulePrev, [r.id]: (e as Error).message }) }
                        })}>Preview</button>
                        <button className="ghost danger" disabled={busy} onClick={() => {
                          const over = typeof p === 'object' && p.over_limit
                          if (window.confirm(`Delete rows older than ${r.keep_days} days from ${r.schema}.${r.table}?${over ? ' This is over the safety limit.' : ''} This cannot be undone.`))
                            act(async () => {
                              const out = await api.post<{ deleted: number; error?: string }>(`/api/retention/rules/${r.id}/run?force=true`)
                              setMsg(out.error ? `${r.schema}.${r.table}: ${out.error}` : `Deleted ${out.deleted.toLocaleString()} rows from ${r.schema}.${r.table}.`)
                            })
                        }}>Run now</button>
                        <button className="ghost" onClick={() => setForm({ ...r })}>Edit</button>
                        <button className="ghost danger" disabled={busy} onClick={() => window.confirm(`Delete the rule for ${r.schema}.${r.table}? The table's rows stay.`) && act(() => api.del(`/api/retention/rules/${r.id}`))}>Delete</button>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          ) : <p className="hint">No rules yet.</p>}
        </div>

        <div className="panel">
          <h2>Recent purges</h2>
          {data.history.length ? (
            <table>
              <thead><tr><th>When</th><th>What</th><th>Deleted</th><th>By</th></tr></thead>
              <tbody>{data.history.map((h, i) => (
                <tr key={i}><td>{fmtTime(h.at)}</td><td>{h.scope}</td>
                  <td>{Object.entries(h.deleted).map(([k, n]) => `${data.kinds.find((x) => x.key === k)?.label ?? k}: ${n}`).join(', ') || '–'}{h.error && <div className="hint">{h.error}</div>}</td><td>{h.by}</td></tr>
              ))}</tbody>
            </table>
          ) : <p className="hint">Nothing has been purged yet.</p>}
        </div>
      </>}
    </>
  )
}
