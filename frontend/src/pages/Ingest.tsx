import { useState } from 'react'
import { Link, useNavigate, useOutletContext, useParams } from 'react-router-dom'
import { api, type IngestOverview, type Pipeline, type Project } from '../api'
import Icon from '../components/Icon'
import { RunConsole } from '../components/RunConsole'
import { useSession } from '../components/auth'
import { Empty, ErrorBox, Status, fmtTime, useApi, Loading } from '../components/common'
import { ActionBar } from '../components/ui'
import { IngestGallery, ScheduleLoad } from '../components/IngestGallery'
import SyncHealth from '../components/SyncHealth'

const TEMPLATES: Record<string, [string, string]> = {
  rest_api: ['REST API', "Any JSON API, with dlt's declarative REST API source: paging, auth and incremental loads."],
  sql_database: ['SQL database', 'Copy tables from an application database (PostgreSQL, MySQL, SQL Server...).'],
  python: ['Python', 'Your own Python generator that yields rows, with incremental merge loading.'],
}

function NewPipeline({ base, projectId, onCancel }: { base: string; projectId: string; onCancel: () => void }) {
  const navigate = useNavigate()
  const [form, setForm] = useState({ name: '', template: 'rest_api', dataset: '', base_url: '', description: '' })
  const [error, setError] = useState<string | null>(null)
  const set = (patch: Partial<typeof form>) => setForm((f) => ({ ...f, ...patch }))
  const create = async (e: React.FormEvent) => {
    e.preventDefault()
    try {
      const r = await api.post<{ path: string }>(`${base}/ingest`, form)
      navigate(`/p/${projectId}/develop?file=${encodeURIComponent(r.path)}`)
    } catch (err) {
      setError((err as Error).message)
    }
  }
  return (
    <form className="panel" onSubmit={create} style={{ marginBottom: 16 }}>
      <h2>New dlt pipeline</h2>
      <ErrorBox error={error} />
      <div className="field">
        <label>Template</label>
        <div className="row" style={{ alignItems: 'stretch' }}>
          {Object.entries(TEMPLATES).map(([key, [label, help]]) => (
            <label key={key} className={`choice ${form.template === key ? 'on' : ''}`}>
              <input type="radio" name="template" checked={form.template === key} onChange={() => set({ template: key })} />
              <b>{label}</b><span className="hint">{help}</span>
            </label>
          ))}
        </div>
      </div>
      <div className="row">
        <div className="field" style={{ flex: 1 }}>
          <label>Name</label>
          <input className="mono" value={form.name} placeholder="github_issues" autoFocus
            onChange={(e) => set({ name: e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, '_') })} />
          <div className="hint">Becomes <code>ingest/{form.name || 'name'}.py</code> in your workspace.</div>
        </div>
        <div className="field" style={{ flex: 1 }}>
          <label>Load into schema (dataset)</label>
          <input className="mono" value={form.dataset} placeholder={`raw_${form.name || 'name'}`} onChange={(e) => set({ dataset: e.target.value })} />
          <div className="hint">The same schema in every environment's own database.</div>
        </div>
      </div>
      {form.template === 'rest_api' && (
        <div className="field"><label>API base URL</label><input className="mono" value={form.base_url} placeholder="https://api.example.com/v1/" onChange={(e) => set({ base_url: e.target.value })} /></div>
      )}
      <div className="field"><label>What it loads</label><input value={form.description} placeholder="e.g. GitHub issues and pull requests" onChange={(e) => set({ description: e.target.value })} /><div className="hint">Shown as the source in lineage.</div></div>
      <div className="row">
        <button className="primary" disabled={!form.name}>Create and open in the IDE</button>
        <button type="button" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  )
}

function PipelineCard({ p, base, projectId, canRun, envs, onRun, onChanged }: {
  p: Pipeline; base: string; projectId: string; canRun: boolean; envs: { id: number; name: string; kind: string }[]; onRun: (name: string, test?: boolean) => void; onChanged: () => void
}) {
  const [staging, setStaging] = useState(true)
  const [msg, setMsg] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const generate = async () => {
    setError(null)
    try {
      const r = await api.post<{ written: string[]; skipped: string[] }>(`${base}/ingest/${p.name}/dbt`, { staging })
      setMsg(r.written.length
        ? `Wrote ${r.written.length} file${r.written.length > 1 ? 's' : ''}: ${r.written.join(', ')}${r.skipped.length ? ` (kept ${r.skipped.length} that already exist)` : ''}. Build them from Develop.`
        : 'Those files already exist; nothing was changed.')
      onChanged()
    } catch (e) {
      setError((e as Error).message)
    }
  }
  const remove = async () => {
    if (!window.confirm(`Delete the pipeline ${p.name}? ${p.path} is removed from your workspace (commit it from the Git page). Tables it already loaded stay in the warehouse, and any job step that runs it will fail until you remove the step.`)) return
    setError(null)
    try { await api.del(`${base}/ingest/${p.name}`); onChanged() } catch (e) { setError((e as Error).message) }
  }
  const top = p.tables.filter((t) => !t.parent)
  return (
    <div className="panel">
      <div className="spread">
        <div>
          <h2 style={{ margin: 0 }}>{p.name} <span className="sub" style={{ fontWeight: 400 }}>· {p.source}</span></h2>
          <div className="sub">
            <Link className="mono" to={`/p/${projectId}/develop?file=${encodeURIComponent(p.path)}`}>{p.path}</Link>
            {' → '}schema <b className="mono">{p.dataset ?? '?'}</b>
            {p.loaded_at && <> · last loaded {fmtTime(p.loaded_at)}</>}
          </div>
        </div>
        <div className="row">
          {p.last_run && <Link to={`/p/${projectId}/runs/${p.last_run.id}`}><Status value={p.last_run.status} /></Link>}
          <Link to={`/p/${projectId}/lineage?focus=${encodeURIComponent('dlt.' + p.name)}`}><button className="ghost"><Icon name="graph" size={14} /> Lineage</button></Link>
          {canRun && <Link to={`/p/${projectId}/develop?file=${encodeURIComponent(p.path)}`}><button>Edit</button></Link>}
          {canRun && <button className="ghost danger" onClick={remove}>Delete</button>}
          {canRun && <button title="Loads a sample into a throwaway DuckDB file; your warehouse is not touched" onClick={() => onRun(p.name, true)} disabled={!!p.error}>Test</button>}
          {canRun && <button className="primary" onClick={() => onRun(p.name)} disabled={!!p.error}><Icon name="play" size={14} /> Run</button>}
        </div>
      </div>
      {p.error && <div className="error" style={{ marginTop: 8 }}>{p.error}</div>}
      {p.settings.error && <div className="error" style={{ marginTop: 8 }}>{p.settings.error}</div>}
      {(p.settings.requirements || p.settings.timeout_minutes || p.settings.memory_mb) && (
        <div className="row" style={{ marginTop: 8, gap: 6 }}>
          {p.settings.requirements && <span className="badge" title="Installed once into its own environment, reused by later runs"><code>{p.settings.requirements}</code></span>}
          {p.settings.timeout_minutes && <span className="badge">stops after {p.settings.timeout_minutes} min</span>}
          {p.settings.memory_mb && <span className="badge">{p.settings.memory_mb} MB memory limit</span>}
        </div>
      )}
      {p.secrets.some((s) => !s.present) && (
        <div className="notice" style={{ marginTop: 8 }}>
          Not set in this environment: {p.secrets.filter((s) => !s.present).map((s) => <code key={s.env} style={{ marginRight: 6 }}>{s.env}</code>)}
          (add under <Link to={`/p/${projectId}/environments`}>Environments</Link>).
        </div>
      )}
      {p.incremental.length > 0 && (
        <div className="hint" style={{ marginTop: 8 }}>
          Incremental state:{' '}
          {p.incremental.map((i) => <span key={`${i.resource}.${i.cursor}`} style={{ marginRight: 10 }}><code>{i.resource}.{i.cursor}</code> continues from <code>{i.last_value ?? i.initial_value ?? '?'}</code></span>)}
        </div>
      )}
      {p.hardcoded_destination && (
        <div className="notice" style={{ marginTop: 8 }}>This file passes <code>destination=</code> to <code>dlt.pipeline()</code>. Remove it so each environment loads into its own connection.</div>
      )}
      {top.length ? (
        <>
          <div className="row" style={{ marginTop: 10, gap: 6 }}>
            {top.map((t) => <span key={t.name} className="badge" title={t.columns.map((c) => c.name).join(', ')}>{t.name} · {t.columns.length} cols</span>)}
            {p.tables.length > top.length && <span className="hint">+ {p.tables.length - top.length} nested tables</span>}
          </div>
          {canRun && (
            <div className="row" style={{ marginTop: 10 }}>
              <button onClick={generate}>Generate dbt sources</button>
              <label className="row chk"><input type="checkbox" checked={staging} onChange={(e) => setStaging(e.target.checked)} /> and a staging model per table</label>
            </div>
          )}
        </>
      ) : (
        <p className="hint" style={{ marginTop: 10 }}>No tables yet: run it once and its tables appear here, in lineage, and can become dbt sources.</p>
      )}
      {msg && <div className="notice" style={{ marginTop: 8 }}>{msg}</div>}
      <ErrorBox error={error} />
      {canRun && envs.length > 0 && <div style={{ marginTop: 10 }}><ScheduleLoad base={base} projectId={projectId} pipeline={p.name} envs={envs} /></div>}
    </div>
  )
}

export default function Ingest() {
  const { projectId } = useParams()
  const { project } = useOutletContext<{ project?: Project }>()
  const { can } = useSession()
  const base = `/api/projects/${projectId}`
  const { data, error, reload } = useApi<IngestOverview>(`${base}/ingest`)
  const [showNew, setShowNew] = useState(false)
  const [showGallery, setShowGallery] = useState(false)
  const { data: gal } = useApi<{ environments: { id: number; name: string; kind: string }[] }>(`${base}/ingest/gallery`)
  const scheduleEnvs = (gal?.environments ?? []).filter((e) => e.kind !== 'personal')
  const [runId, setRunId] = useState<number | null>(null)
  const [runError, setRunError] = useState<string | null>(null)
  const canRun = can('developer') && !project?.read_only && !data?.read_only

  const run = async (name: string, test = false) => {
    setRunError(null)
    try {
      const r = await api.post<{ id: number }>(`${base}/ingest/${name}/${test ? 'test' : 'run'}`)
      setRunId(r.id)
    } catch (e) {
      setRunError((e as Error).message)
    }
  }
  const dest = data?.destination

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Ingestion</h1>
          <div className="sub">
            Extract and load pipelines built with <a href="https://dlthub.com/docs" target="_blank" rel="noreferrer">dlt</a>, kept in <code>ingest/</code> next to your dbt models.
            {dest && <> They load into <b>{dest.target}</b> ({dest.type}{dest.where ? `, ${dest.where}` : ''}){project?.read_only ? '' : ' when you run them here'}; jobs load each environment's own database.</>}
          </div>
        </div>
        <ActionBar>
          <button onClick={() => { reload() }}>Refresh</button>
          {canRun && <button onClick={() => { setShowNew(true); setShowGallery(false) }}>Custom pipeline</button>}
          {canRun && <button className="primary" onClick={() => { setShowGallery(true); setShowNew(false) }}><Icon name="plus" size={14} /> Add source</button>}
        </ActionBar>
      </div>
      <ErrorBox error={error ?? runError} />
      {!data && !error && <Loading />}
      {data && !data.dlt_version && (
        <div className="notice" style={{ marginBottom: 12 }}>
          dlt is not installed with the server. Install it with <code>pip install "dlt[duckdb,postgres]"</code> (add <code>redshift</code>, <code>bigquery</code>, <code>snowflake</code> or <code>databricks</code> as needed), or point <code>ELTMO_DLT_PYTHON</code> at a Python that has it.
        </div>
      )}
      {data?.destination_error && <div className="error">Can't load with this connection: {data.destination_error}</div>}
      {showGallery && (
        <IngestGallery base={base} projectId={projectId!} onCancel={() => setShowGallery(false)} onCreated={() => { reload() }}
          onCustom={() => { setShowGallery(false); setShowNew(true) }} />
      )}
      {showNew && <NewPipeline base={base} projectId={projectId!} onCancel={() => setShowNew(false)} />}
      {runId && (
        <div className="panel" style={{ marginBottom: 16 }}>
          <RunConsole runId={runId} projectId={projectId!} onDone={() => { reload() }} />
        </div>
      )}
      {data && data.pipelines.length === 0 && !showNew && !showGallery && (
        <Empty>
          <p>No pipelines yet. A pipeline is a Python file in <code>ingest/</code> that builds a dlt pipeline without naming a destination:</p>
          <pre className="mono" style={{ textAlign: 'left', display: 'inline-block' }}>{'pipeline = dlt.pipeline(pipeline_name="github", dataset_name="raw_github")\npipeline.run(source)'}</pre>
          <p>Eltmo runs it against the connection of the workspace or environment, so dev, staging and production each load their own database. Add it to a job as a <b>dlt pipeline</b> step before <code>build</code>.</p>
          {canRun && <button className="primary" onClick={() => setShowGallery(true)}>Add your first source</button>}
        </Empty>
      )}
      {data && <SyncHealth base={base} reloadKey={data} />}
      <div className="stack">
        {data?.pipelines.map((p) => (
          <PipelineCard key={p.name} p={p} base={base} projectId={projectId!} canRun={canRun} envs={scheduleEnvs}
            onRun={run} onChanged={() => { reload() }} />
        ))}
      </div>
      {data && data.pipelines.length > 0 && (
        <p className="hint" style={{ marginTop: 16 }}>
          Secrets such as API tokens go in the environment's variables, named the dlt way (for example <code>SOURCES__GITHUB__TOKEN</code>). <Link to={`/p/${projectId}/environments`}>Environments</Link> · <Link to={`/p/${projectId}/jobs/new`}>New job</Link>
        </p>
      )}
    </>
  )
}
