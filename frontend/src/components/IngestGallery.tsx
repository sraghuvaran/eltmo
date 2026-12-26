import { useEffect, useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api } from '../api'
import { ErrorBox, useApi } from './common'

interface Field {
  key: string
  label: string
  type: 'text' | 'password' | 'number' | 'select' | 'lines' | 'checks'
  required?: boolean
  secret?: boolean
  default?: unknown
  placeholder?: string
  help?: string
  options?: string[]
  labels?: Record<string, string>
  show_if?: Record<string, string[]>
}
interface Source { id: string; label: string; group: string; blurb: string; notes?: string[]; fields: Field[] }
interface GalleryEnv { id: number; name: string; kind: string }
interface Gallery { sources: Source[]; environments: GalleryEnv[] }
interface Created {
  path: string; name: string; dataset: string; secrets: string[]; saved_to: { id: number; name: string }[]; requirements: string[]
}

const GROUPS = ['Databases', 'SaaS apps', 'Other']
const SOURCE_MARK: Record<string, string> = {
  postgres: 'PG', postgres_cdc: 'CDC', mysql: 'My', sql_url: 'SQL', stripe: 'St', hubspot: 'Hu', salesforce: 'SF', rest_api: '{ }',
}

function FieldInput({ f, value, onChange }: { f: Field; value: unknown; onChange: (v: unknown) => void }) {
  if (f.type === 'select') {
    return (
      <select value={String(value ?? f.default ?? '')} onChange={(e) => onChange(e.target.value)}>
        {f.options!.map((o) => <option key={o} value={o}>{f.labels?.[o] ?? o}</option>)}
      </select>
    )
  }
  if (f.type === 'lines') {
    return <textarea className="mono" rows={4} value={String(value ?? '')} placeholder={f.placeholder} onChange={(e) => onChange(e.target.value)} />
  }
  if (f.type === 'checks') {
    const picked = (value as string[] | undefined) ?? (f.default as string[]) ?? []
    return (
      <div className="row" style={{ gap: 12, flexWrap: 'wrap' }}>
        {f.options!.map((o) => (
          <label key={o} className="row chk" style={{ flexDirection: 'row', alignItems: 'center' }}>
            <input type="checkbox" checked={picked.includes(o)}
              onChange={(e) => onChange(e.target.checked ? [...picked, o] : picked.filter((x) => x !== o))} /> {o}
          </label>
        ))}
      </div>
    )
  }
  return (
    <input className={f.type === 'password' ? 'mono' : undefined} type={f.type === 'password' ? 'password' : f.type === 'number' ? 'number' : 'text'}
      autoComplete="off" value={String(value ?? f.default ?? '')} placeholder={f.placeholder}
      onChange={(e) => onChange(f.type === 'number' ? e.target.value : e.target.value)} />
  )
}

function SourceForm({ src, envs, base, projectId, onCancel, onCreated }: {
  src: Source; envs: GalleryEnv[]; base: string; projectId: string; onCancel: () => void; onCreated: () => void
}) {
  const navigate = useNavigate()
  const [name, setName] = useState('')
  const [dataset, setDataset] = useState('')
  const [values, setValues] = useState<Record<string, unknown>>({})
  const defaultEnv = envs.find((e) => e.kind === 'development') ?? envs[0]
  const [saveTo, setSaveTo] = useState<number[]>(defaultEnv ? [defaultEnv.id] : [])
  const [error, setError] = useState<string | null>(null)
  const [code, setCode] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [created, setCreated] = useState<Created | null>(null)
  const [testRun, setTestRun] = useState<number | null>(null)

  const shown = (f: Field) => !f.show_if || Object.entries(f.show_if).every(([k, allowed]) => {
    const def = src.fields.find((x) => x.key === k)?.default
    return allowed.includes(String(values[k] ?? def ?? ''))
  })
  const body = (preview: boolean) => ({ source: src.id, name, dataset, values, environments: saveTo, preview })

  const showCode = async () => {
    setError(null)
    try {
      const r = await api.post<{ code: string }>(`${base}/ingest/gallery`, body(true))
      setCode(r.code)
    } catch (e) { setError((e as Error).message); setCode(null) }
  }
  const create = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true); setError(null)
    try {
      setCreated(await api.post<Created>(`${base}/ingest/gallery`, body(false)))
      onCreated()
    } catch (err) { setError((err as Error).message) } finally { setBusy(false) }
  }
  const test = async () => {
    setError(null)
    try {
      const r = await api.post<{ id: number }>(`${base}/ingest/${created!.name}/test`)
      setTestRun(r.id)
      navigate(`/p/${projectId}/runs/${r.id}`)
    } catch (err) { setError((err as Error).message) }
  }

  if (created) {
    return (
      <div className="panel" style={{ marginBottom: 16 }}>
        <h2>{src.label} pipeline created</h2>
        <p>
          <code>{created.path}</code> loads into the <b className="mono">{created.dataset}</b> schema.
          {created.saved_to.length > 0
            ? <> Secrets saved (encrypted) for: <b>{created.saved_to.map((s) => s.name).join(', ')}</b>.</>
            : created.secrets.length > 0
              ? <> Add the secret{created.secrets.length > 1 ? 's' : ''} {created.secrets.map((s) => <code key={s} style={{ marginRight: 6 }}>{s}</code>)} under <Link to={`/p/${projectId}/environments`}>Environments</Link> before running.</>
              : null}
        </p>
        <p className="hint">
          Next: run a test load (it loads a small sample into a throwaway file, your warehouse is not touched),
          then run it for real and generate dbt sources from what it loaded.
          {created.requirements.length > 0 && <> The first run installs {created.requirements.map((r) => r.split(/[<>=]/)[0]).join(', ')}, which takes a minute.</>}
        </p>
        <div className="row">
          <button className="primary" onClick={test}>Run a test load</button>
          <Link to={`/p/${projectId}/develop?file=${encodeURIComponent(created.path)}`}><button>Open the code</button></Link>
          <button onClick={onCancel}>Done</button>
        </div>
        {testRun && <div className="hint">Test started.</div>}
        <ErrorBox error={error} />
        <div style={{ marginTop: 16 }}>
          <ScheduleLoad base={base} projectId={projectId} pipeline={created.name} envs={envs.filter((e) => e.kind !== 'personal')} />
        </div>
      </div>
    )
  }

  return (
    <form className="panel" onSubmit={create} style={{ marginBottom: 16 }}>
      <div className="spread"><h2 style={{ margin: 0 }}>{src.label}</h2><button type="button" className="ghost" onClick={onCancel}>Back to sources</button></div>
      <div className="sub" style={{ marginBottom: 8 }}>{src.blurb}</div>
      {src.notes?.map((n) => <div key={n} className="notice" style={{ marginBottom: 6 }}>{n}</div>)}
      <ErrorBox error={error} />
      <div className="row">
        <div className="field" style={{ flex: 1 }}>
          <label>Pipeline name</label>
          <input className="mono" value={name} placeholder={`${src.id.replace('_cdc', '')}_main`} autoFocus
            onChange={(e) => setName(e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, '_'))} />
          <div className="hint">Becomes <code>ingest/{name || 'name'}.py</code>.</div>
        </div>
        <div className="field" style={{ flex: 1 }}>
          <label>Load into schema</label>
          <input className="mono" value={dataset} placeholder={`raw_${name || 'name'}`} onChange={(e) => setDataset(e.target.value)} />
          <div className="hint">The same schema in each environment's own database.</div>
        </div>
      </div>
      {src.fields.filter(shown).map((f) => (
        <div className="field" key={f.key}>
          <label>{f.label}{f.required && ' *'}{f.secret && <span className="badge" style={{ marginLeft: 6 }}>stored encrypted</span>}</label>
          <FieldInput f={f} value={values[f.key]} onChange={(v) => setValues((s) => ({ ...s, [f.key]: v }))} />
          {f.help && <div className="hint">{f.help}</div>}
        </div>
      ))}
      {src.fields.some((f) => f.secret && shown(f)) && envs.length > 0 && (
        <div className="field">
          <label>Save the secrets for</label>
          <div className="row" style={{ gap: 12, flexWrap: 'wrap' }}>
            {envs.map((e) => (
              <label key={e.id} className="row chk" style={{ flexDirection: 'row', alignItems: 'center' }}>
                <input type="checkbox" checked={saveTo.includes(e.id)}
                  onChange={(ev) => setSaveTo((s) => ev.target.checked ? [...s, e.id] : s.filter((x) => x !== e.id))} />
                {e.kind === 'personal' ? 'Only me (my own runs)' : `${e.name} (${e.kind})`}
              </label>
            ))}
          </div>
          <div className="hint">
            The same values go to each one you tick; change them later on the Environments page, for example to give
            production a read replica. Staging and production runs use their own environment's secrets.
          </div>
        </div>
      )}
      {code && <pre className="mono" style={{ whiteSpace: 'pre-wrap', maxHeight: 360, overflow: 'auto', background: 'var(--bg)', padding: 10, borderRadius: 8 }}>{code}</pre>}
      <div className="row">
        <button className="primary" disabled={!name || busy}>{busy ? 'Creating…' : 'Create pipeline'}</button>
        <button type="button" onClick={showCode} disabled={!name}>{code ? 'Refresh code' : 'Show the code'}</button>
        <button type="button" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  )
}

export function IngestGallery({ base, projectId, onCancel, onCreated, onCustom }: {
  base: string; projectId: string; onCancel: () => void; onCreated: () => void; onCustom: () => void
}) {
  const { data, error } = useApi<Gallery>(`${base}/ingest/gallery`)
  const [pick, setPick] = useState<string | null>(null)
  const groups = useMemo(() => GROUPS.map((g) => ({ g, items: (data?.sources ?? []).filter((s) => s.group === g) })).filter((x) => x.items.length), [data])
  const src = data?.sources.find((s) => s.id === pick)
  if (src && data) {
    return <SourceForm src={src} envs={data.environments} base={base} projectId={projectId} onCancel={() => setPick(null)} onCreated={onCreated} />
  }
  return (
    <div className="panel" style={{ marginBottom: 16 }}>
      <div className="spread">
        <h2 style={{ margin: 0 }}>Add a data source</h2>
        <button className="ghost" onClick={onCancel}>Close</button>
      </div>
      <div className="sub">Pick a source and fill in a form. Eltmo writes the dlt pipeline, saves the secrets and loads it into each environment's own warehouse. No code needed.</div>
      <ErrorBox error={error} />
      {groups.map(({ g, items }) => (
        <div key={g} style={{ marginTop: 14 }}>
          <div className="hint" style={{ fontWeight: 600, marginBottom: 6 }}>{g}</div>
          <div className="gallery-grid">
            {items.map((s) => (
              <button key={s.id} type="button" className="src-card" onClick={() => setPick(s.id)}>
                <span className="src-mark">{SOURCE_MARK[s.id] ?? s.label[0]}</span>
                <span><b>{s.label}</b><span className="hint" style={{ display: 'block' }}>{s.blurb}</span></span>
              </button>
            ))}
          </div>
        </div>
      ))}
      <div className="hint" style={{ marginTop: 14 }}>Need something else? <button className="ghost" type="button" onClick={onCustom}>Start from a Python template</button>.</div>
    </div>
  )
}

// ---- load, then transform -----------------------------------------------------------------------

const PRESETS: Record<string, [string, string]> = {
  hourly: ['Every hour', '0 * * * *'],
  every6: ['Every 6 hours', '0 */6 * * *'],
  daily: ['Every day', '0 6 * * *'],
  weekdays: ['Weekdays', '0 6 * * 1-5'],
}

export function ScheduleLoad({ base, projectId, pipeline, envs }: {
  base: string; projectId: string; pipeline: string; envs: GalleryEnv[]
}) {
  const [open, setOpen] = useState(false)
  const [env, setEnv] = useState<number | ''>('')
  const [preset, setPreset] = useState('daily')
  const [mode, setMode] = useState<'downstream' | 'all'>('downstream')
  const [error, setError] = useState<string | null>(null)
  const [job, setJob] = useState<{ id: number; name: string } | null>(null)
  useEffect(() => { if (env === '' && envs.length) setEnv((envs.find((e) => e.kind === 'development') ?? envs[0]).id) }, [envs, env])
  const create = async () => {
    setError(null)
    try {
      const steps = [{ command: 'dlt', pipeline }, { command: 'build', select: mode === 'downstream' ? `source:${pipeline}+` : '' }]
      const j = await api.post<{ id: number; name: string }>(`${base}/jobs`, {
        name: `Load ${pipeline}, then build`, description: `Loads ${pipeline} with dlt, then builds what depends on it.`,
        steps, environment_id: env === '' ? null : env, schedule: PRESETS[preset][1], timezone: 'UTC', retries: 0,
      })
      setJob(j)
    } catch (e) { setError((e as Error).message) }
  }
  if (job) return <div className="notice">Job <Link to={`/p/${projectId}/jobs/${job.id}/edit`}>{job.name}</Link> created: it loads the data, then runs dbt, on a schedule. It runs merged code, so merge this pipeline's files before its first run.</div>
  if (!open) return <button onClick={() => setOpen(true)}>Schedule load + dbt build</button>
  return (
    <div className="panel" style={{ background: 'var(--bg)' }}>
      <h3 style={{ marginTop: 0 }}>Load, then transform, as one job</h3>
      <div className="hint">Step 1 loads <code>{pipeline}</code> with dlt. Step 2 runs <code>dbt build</code> only when the load succeeded.</div>
      <ErrorBox error={error} />
      <div className="row">
        <div className="field" style={{ flex: 1 }}>
          <label>Runs in</label>
          <select value={env} onChange={(e) => setEnv(Number(e.target.value))}>
            {envs.map((e) => <option key={e.id} value={e.id}>{e.name} ({e.kind})</option>)}
          </select>
        </div>
        <div className="field" style={{ flex: 1 }}>
          <label>How often (UTC)</label>
          <select value={preset} onChange={(e) => setPreset(e.target.value)}>
            {Object.entries(PRESETS).map(([k, [label]]) => <option key={k} value={k}>{label}</option>)}
          </select>
        </div>
        <div className="field" style={{ flex: 1 }}>
          <label>Then build</label>
          <select value={mode} onChange={(e) => setMode(e.target.value as 'downstream' | 'all')}>
            <option value="downstream">Models that read this source</option>
            <option value="all">The whole project</option>
          </select>
        </div>
      </div>
      <div className="hint">
        "Models that read this source" needs a dbt source named <code>{pipeline}</code>: use <b>Generate dbt sources</b> on the pipeline after its first load.
        A job runs merged code: the environment's branch, or the project's main branch in Development. Merge the pipeline's files there first, or the job won't find them.
      </div>
      <div className="row" style={{ marginTop: 8 }}>
        <button className="primary" onClick={create} disabled={env === ''}>Create job</button>
        <button onClick={() => setOpen(false)}>Cancel</button>
      </div>
    </div>
  )
}
