import CodeMirror from '@uiw/react-codemirror'
import { editorTheme } from './editorTheme'
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, qs } from '../api'
import { RunConsole } from './RunConsole'
import { useSession } from './auth'
import { ErrorBox, Status, fmtSecs, fmtTime, useApi } from './common'

// ---- what the server says about an open Python file --------------------------------------------------

export interface PyViolation {
  line: number; col?: number; end_line?: number | null; end_col?: number | null
  code: string; message: string; warning: boolean; fixable: boolean; explain: string; hint: string; docs?: string | null
  package?: string
}
export interface PyResource {
  name: string; kind: string; function: string | null; line: number
  write_disposition: string | null; primary_key: string | string[] | null; incremental: string | null
}
export interface PyKey { key: string; env: string; kind: 'secret' | 'config'; line: number; via: string | null; present: boolean; where: string[] }
export interface PyIncremental { source: string; resource: string; cursor: string; last_value: string | null; initial_value: string | null }
export interface PyRequirements {
  path: string; exists: boolean; content: string; shared: boolean; used_by: string[]; configured: boolean; default_path: string
  problems: { line: number; level: 'error' | 'warning'; message: string; text: string }[]
  venv: { needed: boolean; ready: boolean | null }
  central: string; error: string | null
}
export interface PyAnalysis {
  path: string
  violations: PyViolation[]
  resources: PyResource[]
  keys: PyKey[]
  incremental: PyIncremental[]
  syntax_error?: boolean
  ruff: { available: boolean; version: string | null; own_config: boolean; error?: string }
  pipeline: { name: string; is_pipeline: boolean; pipeline_name: string; dataset: string | null; loaded_at: string | null
    settings: { timeout_minutes: number | null; memory_mb: number | null; requirements: string | null; error: string | null } } | null
  requirements: PyRequirements | null
}

interface Props { base: string; projectId: string }

// ---- problems ---------------------------------------------------------------------------------------

export function PyProblems({ analysis, busy, onGo, onFormat, onAddPackage, onFixAll, canEdit }: {
  analysis: PyAnalysis | null; busy: boolean; onGo: (line: number) => void; onFormat?: () => void
  onAddPackage?: (pkg: string) => void; onFixAll?: (pkgs: string[]) => void; canEdit: boolean
}) {
  const [open, setOpen] = useState<number | null>(null)
  if (!analysis) return <p className="sub">{busy ? 'Checking…' : 'Open a Python file to see its problems here.'}</p>
  const head = (
    <div className="sub" style={{ marginBottom: 6 }}>
      {analysis.ruff.available
        ? <>Syntax and style by {analysis.ruff.version ?? 'Ruff'}, {analysis.ruff.own_config ? "using the project's Ruff settings" : 'with Eltmo defaults (add ruff.toml to change them)'}{analysis.pipeline ? ", plus Eltmo's pipeline checks" : ''}.</>
        : <>Ruff is not installed on the server, so only syntax errors are checked. Install it with <code>pip install ruff</code>.</>}
      {analysis.ruff.error && <> {analysis.ruff.error}</>}
    </div>
  )
  if (!analysis.violations.length) return <>{head}<p style={{ margin: 0 }}>No problems found.</p></>
  const missing = [...new Set(analysis.violations.filter((v) => v.package).map((v) => v.package!))]
  return (
    <>
      {head}
      {canEdit && onFixAll && missing.length > 0 && (
        <div className="warn-box" style={{ marginBottom: 8 }}>
          {missing.length} package{missing.length === 1 ? ' is' : 's are'} not installed for this pipeline: <span className="mono">{missing.join(', ')}</span>.{' '}
          <button className="primary" onClick={() => onFixAll(missing)}>Add to requirements and install</button>
        </div>
      )}
      <table className="lint-table">
        <tbody>
          {analysis.violations.map((v, i) => (
            <FragmentRow key={i} v={v} open={open === i} onToggle={() => { setOpen(open === i ? null : i); onGo(v.line) }}
              onFormat={v.fixable && canEdit ? onFormat : undefined} onAddPackage={v.package && canEdit ? () => onAddPackage?.(v.package!) : undefined} />
          ))}
        </tbody>
      </table>
    </>
  )
}

function FragmentRow({ v, open, onToggle, onFormat, onAddPackage }: {
  v: PyViolation; open: boolean; onToggle: () => void; onFormat?: () => void; onAddPackage?: () => void
}) {
  return (
    <>
      <tr className="clickable" onClick={onToggle}>
        <td className="mono sub" style={{ width: 70 }}>{v.line}:{v.col ?? 1}</td>
        <td style={{ width: 70 }}><span className={`badge ${v.warning ? 'b-warn' : 'b-bad'}`}>{v.code}</span></td>
        <td>{v.message}</td>
        <td className="sub" style={{ width: 70 }}>{v.fixable ? 'fixable' : ''}</td>
      </tr>
      {open && (
        <tr className="lint-why">
          <td />
          <td colSpan={3}>
            <div><b>What it means:</b> {v.explain}</div>
            <div><b>How to fix:</b> {v.hint}</div>
            <div className="row" style={{ gap: 12, marginTop: 4 }}>
              {onFormat && <button onClick={(e) => { e.stopPropagation(); onFormat() }}>Format the file</button>}
              {onAddPackage && <button onClick={(e) => { e.stopPropagation(); onAddPackage() }}>Add {v.package} to requirements</button>}
              {v.docs && <a href={v.docs} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()}>Docs for {v.code}</a>}
            </div>
          </td>
        </tr>
      )}
    </>
  )
}

// ---- console ----------------------------------------------------------------------------------------

interface PipelineRun { id: number; command: string; status: string; started_at: string; elapsed: number | null; username: string | null }

export function PyConsole({ projectId, base, name, runId, onPick, onDone, refreshKey, onFixMissing }: Props & {
  name: string; runId: number | null; onPick: (id: number) => void; onDone: (status?: string) => void; refreshKey: number
  onFixMissing?: (module: string) => void
}) {
  const { data: runs, reload } = useApi<PipelineRun[]>(`${base}/ingest/${name}/runs`, [refreshKey])
  return (
    <div className="stack" style={{ gap: 10 }}>
      {runId ? <RunConsole runId={runId} projectId={projectId} onDone={(st) => { reload(); onDone(st) }} onFixMissing={onFixMissing} />
        : <p className="sub">Press <b>Test</b> to load a sample into a throwaway DuckDB file, or <b>Run pipeline</b> to load into your development database. The log streams here as it happens.</p>}
      {!!runs?.length && (
        <div>
          <div className="sub" style={{ marginBottom: 4 }}>Recent runs of {name}</div>
          <table className="lint-table">
            <tbody>
              {runs.map((r) => (
                <tr key={r.id} className={'clickable' + (r.id === runId ? ' on' : '')} onClick={() => onPick(r.id)}>
                  <td className="mono" style={{ width: 60 }}>#{r.id}</td>
                  <td>{r.command.replace(/ \w+$/, '').replace('dlt ', '') || r.command}</td>
                  <td style={{ width: 90 }}><Status value={r.status} /></td>
                  <td className="sub">{fmtTime(r.started_at)}</td>
                  <td className="sub">{r.elapsed != null ? fmtSecs(r.elapsed) : ''}</td>
                  <td className="sub">{r.username ?? ''}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

// ---- loaded data --------------------------------------------------------------------------------------

interface PreviewTable { name: string; rows: number; parent: string | null
  columns: { name: string; type: string; nullable: boolean; primary_key: boolean; unique: boolean; dlt_type: string | null }[] }
interface PreviewData {
  available: boolean; dataset?: string; ran_at?: number; tables: PreviewTable[]
  rows: { table: string; columns: string[]; rows: unknown[][]; limit: number; truncated: boolean } | null
}

const cell = (v: unknown) => (v === null || v === undefined ? <span className="null">null</span> : String(v))

export function PyData({ base, name, refreshKey }: { base: string; name: string; refreshKey: number }) {
  const [table, setTable] = useState('')
  const [view, setView] = useState<'rows' | 'schema'>('rows')
  const { data, error } = useApi<PreviewData>(`${base}/ingest/${name}/preview${qs({ table })}`, [refreshKey])
  useEffect(() => setTable(''), [name])
  if (error) return <ErrorBox error={error} />
  if (!data) return <p className="sub">Loading…</p>
  if (!data.available) return <p className="sub">Nothing loaded yet. Press <b>Test</b>: it loads a sample into a throwaway DuckDB file and the tables, columns and rows show up here. Your warehouse is not touched.</p>
  if (!data.tables.length) return <p className="sub">The last test finished without loading any tables. Check the console for what the pipeline yielded.</p>
  const current = data.tables.find((t) => t.name === (data.rows?.table ?? table)) ?? data.tables[0]
  return (
    <div className="py-data">
      <div className="py-tables">
        <div className="sub" style={{ padding: '2px 6px 6px' }}>Schema <b className="mono">{data.dataset}</b>{data.ran_at ? ` · ${fmtTime(new Date(data.ran_at * 1000).toISOString())}` : ''}</div>
        {data.tables.map((t) => (
          <div key={t.name} className={'tree-row file' + (t.name === current.name ? ' on' : '')} style={{ paddingLeft: t.parent ? 22 : 8 }} onClick={() => setTable(t.name)}>
            <span className="name mono">{t.parent ? t.name.slice(t.parent.length + 2) : t.name}</span>
            <span className="count">{t.rows}</span>
          </div>
        ))}
      </div>
      <div className="py-rows">
        <div className="spread" style={{ marginBottom: 6 }}>
          <span className="sub"><b className="mono">{current.name}</b> · {current.rows} row{current.rows === 1 ? '' : 's'} · {current.columns.length} columns{data.rows?.truncated ? ` (showing ${data.rows.limit})` : ''}</span>
          <div className="seg">
            <button className={view === 'rows' ? 'on' : ''} onClick={() => setView('rows')}>Rows</button>
            <button className={view === 'schema' ? 'on' : ''} onClick={() => setView('schema')}>Schema</button>
          </div>
        </div>
        {view === 'rows' && data.rows && (
          <div className="grid-wrap">
            <table className="results">
              <thead><tr><th className="rn">#</th>{data.rows.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
              <tbody>
                {data.rows.rows.map((r, i) => (
                  <tr key={i}><td className="rn">{i + 1}</td>{r.map((v, j) => <td key={j} className={typeof v === 'number' ? 'num' : ''}>{cell(v)}</td>)}</tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {view === 'schema' && (
          <div className="grid-wrap">
            <table className="results">
              <thead><tr><th>Column</th><th>Type in DuckDB</th><th>dlt type</th><th>Nullable</th><th>Key</th></tr></thead>
              <tbody>
                {current.columns.map((c) => (
                  <tr key={c.name}>
                    <td>{c.name}</td><td>{c.type}</td><td>{c.dlt_type ?? ''}</td><td>{c.nullable ? 'yes' : 'no'}</td>
                    <td>{c.primary_key ? 'primary key' : c.unique ? 'unique' : ''}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <p className="hint" style={{ marginTop: 6 }}>From the last test load, which stops each resource after a few pages. <b>Run pipeline</b> loads everything into your development database.</p>
      </div>
    </div>
  )
}

// ---- secrets, config and state ----------------------------------------------------------------------------

export function PyConfig({ base, projectId, name, analysis, canEdit, onGo, onOpen, onReset, onSaved }: Props & {
  name: string; analysis: PyAnalysis | null; canEdit: boolean
  onGo: (line: number) => void; onOpen: (path: string) => void; onReset: (resource: string) => void; onSaved: () => void
}) {
  const { me } = useSession()
  const { data: overview } = useApi<{ destination: { type: string; target: string; where?: string } | null; destination_error: string | null }>(`${base}/ingest`)
  const [editing, setEditing] = useState<string | null>(null)
  const [value, setValue] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  if (!analysis?.pipeline) return <p className="sub">Open a pipeline file in <code>ingest/</code> to see its secrets, config and state.</p>
  const settings = analysis.pipeline.settings

  const save = async (env: string) => {
    setError(null)
    try {
      const cur = await api.get<{ dbt_vars: string; env_vars: { name: string; value: string; secret: boolean }[] }>(`${base}/my-vars`)
      await api.put(`${base}/my-vars`, { dbt_vars: cur.dbt_vars, env_vars: [...cur.env_vars.filter((v) => v.name !== env), { name: env, value, secret: true }] })
      setEditing(null); setValue('')
      setMsg(`${env} is set for your runs. It is encrypted and hidden in logs.`)
      onSaved()
    } catch (e) {
      setError((e as Error).message)
    }
  }

  return (
    <div className="stack" style={{ gap: 14 }}>
      <ErrorBox error={error} />
      {msg && <div className="notice">{msg}</div>}
      <section>
        <h3 className="py-h">Secrets and config this file reads</h3>
        {analysis.keys.length === 0 ? (
          <p className="sub" style={{ margin: 0 }}>None found. Read a secret with <code>dlt.secrets["sources.{name}.token"]</code> or give a function argument the default <code>dlt.secrets.value</code>, and it is listed here with whether this environment has it.</p>
        ) : (
          <table className="lint-table">
            <thead><tr><th>Key</th><th>Environment variable</th><th>Kind</th><th>Status</th><th /></tr></thead>
            <tbody>
              {analysis.keys.map((k) => (
                <tr key={k.key}>
                  <td className="mono"><a href="#line" onClick={(e) => { e.preventDefault(); onGo(k.line) }} title={`line ${k.line}${k.via ? `, argument of ${k.via}()` : ''}`}>{k.key}</a></td>
                  <td className="mono">{k.env}</td>
                  <td><span className={`badge ${k.kind === 'secret' ? 'b-warn' : ''}`}>{k.kind}</span></td>
                  <td>{k.present ? <span className="ok">set · {k.where.join(', ')}</span> : <span className="err">not set</span>}</td>
                  <td>
                    {canEdit && me.auth_enabled && (editing === k.env ? (
                      <span className="row" style={{ gap: 4 }}>
                        <input autoFocus type={k.kind === 'secret' ? 'password' : 'text'} value={value} placeholder="value" onChange={(e) => setValue(e.target.value)}
                          onKeyDown={(e) => { if (e.key === 'Enter' && value) save(k.env); if (e.key === 'Escape') setEditing(null) }} />
                        <button className="primary" disabled={!value} onClick={() => save(k.env)}>Save</button>
                        <button onClick={() => setEditing(null)}>Cancel</button>
                      </span>
                    ) : <button onClick={() => { setEditing(k.env); setValue('') }}>{k.present ? 'Change for me' : 'Set for me'}</button>)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <p className="hint" style={{ marginTop: 6 }}>
          {me.auth_enabled ? <>"Set for me" stores it as your own variable, used only by your runs here. </> : null}
          For jobs and shared environments add it under <Link to={`/p/${projectId}/environments`}>Environments</Link>
          {me.auth_enabled ? '' : ' (sign-in is off, so there is one shared development environment)'}. The value never appears in this page again.
        </p>
      </section>
      <section>
        <h3 className="py-h">Incremental state</h3>
        {analysis.incremental.length === 0 ? (
          <p className="sub" style={{ margin: 0 }}>
            {analysis.resources.some((r) => r.incremental)
              ? 'No state yet: the first real run loads from each resource\'s initial value and records where it stopped.'
              : <>This pipeline has no incremental resources. Add <code>dlt.sources.incremental("updated_at")</code> as a resource argument to load only new rows.</>}
          </p>
        ) : (
          <table className="lint-table">
            <thead><tr><th>Resource</th><th>Cursor</th><th>Continues from</th><th>Started at</th><th /></tr></thead>
            <tbody>
              {analysis.incremental.map((i) => (
                <tr key={`${i.resource}.${i.cursor}`}>
                  <td className="mono">{i.resource}</td><td className="mono">{i.cursor}</td>
                  <td className="mono">{i.last_value ?? '—'}</td><td className="mono sub">{i.initial_value ?? '—'}</td>
                  <td>{canEdit && <button className="ghost danger" title="Drops this resource's tables and incremental state in your development database, then loads it again from the start"
                    onClick={() => onReset(i.resource)}>Reset and reload…</button>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {analysis.pipeline.loaded_at && <p className="hint" style={{ marginTop: 6 }}>Your workspace's state, last updated {fmtTime(analysis.pipeline.loaded_at)}. dlt also keeps it in the destination, so another machine picks up from the same place.</p>}
      </section>
      <section>
        <h3 className="py-h">Where it runs</h3>
        <div className="row wrap" style={{ gap: 8 }}>
          <span className="badge">Run pipeline: {overview?.destination ? `${overview.destination.target} (${overview.destination.type})` : overview?.destination_error ? 'no connection' : '…'}</span>
          <span className="badge">Test: throwaway DuckDB file</span>
          <span className="badge">schema <code>{analysis.pipeline.dataset ?? '?'}</code></span>
          {settings.timeout_minutes ? <span className="badge">stops after {settings.timeout_minutes} min</span> : <span className="badge">no time limit</span>}
          {settings.memory_mb ? <span className="badge">{settings.memory_mb} MB memory limit</span> : <span className="badge">no memory limit</span>}
          <button className="ghost" onClick={() => onOpen('ingest/pipelines.yml')}>Edit limits (pipelines.yml)</button>
        </div>
        {overview?.destination_error && <div className="error" style={{ marginTop: 6 }}>{overview.destination_error}</div>}
      </section>
    </div>
  )
}

// ---- requirements ---------------------------------------------------------------------------------------

export function PyRequirementsPanel({ base, name, canEdit, refreshKey, onInstall, onChanged, onOpen }: {
  base: string; name: string; canEdit: boolean; refreshKey: number; onInstall: () => void; onChanged: () => void; onOpen: (path: string) => void
}) {
  const { data, reload, error } = useApi<PyRequirements>(`${base}/ingest/${name}/requirements`, [refreshKey])
  const [text, setText] = useState('')
  const [saved, setSaved] = useState('')
  const [problems, setProblems] = useState<PyRequirements['problems']>([])
  const [err, setErr] = useState<string | null>(null)
  const [add, setAdd] = useState('')
  useEffect(() => { if (data) { setText(data.content); setSaved(data.content); setProblems(data.problems) } }, [data])
  useEffect(() => {
    if (!data || text === saved) return
    const t = setTimeout(() => api.post<PyRequirements['problems']>(`${base}/ingest/${name}/requirements/check`, { path: data.path, content: text }).then(setProblems).catch(() => {}), 400)
    return () => clearTimeout(t)
  }, [text, saved, base, name, data])
  const exts = editorTheme
  if (error) return <ErrorBox error={error} />
  if (!data) return <p className="sub">Loading…</p>
  const dirty = text !== saved
  const write = async (content: string) => {
    setErr(null)
    try {
      await api.put(`${base}/files/content`, { path: data.path, content })
      setSaved(content); setText(content)
      reload(); onChanged()
    } catch (e) { setErr((e as Error).message) }
  }
  const addLine = () => {
    const line = add.trim()
    if (!line) return
    setText((t) => (t && !t.endsWith('\n') ? t + '\n' : t) + line + '\n')
    setAdd('')
  }
  const venv = data.venv
  return (
    <div className="py-req">
      <div className="py-req-main">
        <div className="spread" style={{ marginBottom: 6 }}>
          <span className="sub">
            <span className="mono">{data.path}</span>{!data.exists && ' (does not exist yet)'}
            {data.shared && <> · shared with {data.used_by.filter((n) => n !== name).join(', ')}</>}
          </span>
          <div className="row">
            {canEdit && <button onClick={() => write(text)} disabled={!dirty && data.exists}>{data.exists ? 'Save' : 'Create file'}</button>}
            {canEdit && <button className="primary" onClick={() => (dirty ? write(text).then(onInstall) : onInstall())} disabled={!text.trim() && !data.central}
              title="Builds the pipeline's own Python environment now, so the first run does not wait for pip">Install deps</button>}
          </div>
        </div>
        <ErrorBox error={err ?? data.error} />
        <div className="py-req-editor">
          <CodeMirror value={text} height="100%" readOnly={!canEdit} extensions={exts} basicSetup={{ foldGutter: false }}
            placeholder={'# one package per line, pinned:\nrequests==2.32.3\nbeautifulsoup4~=4.12'} onChange={setText} />
        </div>
        {canEdit && (
          <div className="row" style={{ marginTop: 6 }}>
            <input className="mono" placeholder="add a package, e.g. pandas==2.2.3" value={add} onChange={(e) => setAdd(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') addLine() }} style={{ width: 280 }} />
            <button onClick={addLine} disabled={!add.trim()}>Add</button>
          </div>
        )}
      </div>
      <div className="py-req-side">
        <div className="py-h">Environment</div>
        {venv.needed
          ? venv.ready === null ? <span className="badge">built on the runner that runs it</span>
            : venv.ready ? <span className="badge b-ok">built on this server</span>
            : <span className="badge b-warn">not built yet: the first run installs it</span>
          : <span className="badge">uses the server's Python (no requirements)</span>}
        <p className="hint" style={{ marginTop: 6 }}>Each distinct set of requirements gets its own virtual environment that also sees dlt, so two pipelines can pin different versions of a library.</p>
        {data.central && (
          <details style={{ marginTop: 6 }}>
            <summary className="sub">Packages this environment adds to every pipeline</summary>
            <pre className="mono" style={{ whiteSpace: 'pre-wrap', margin: '4px 0 0' }}>{data.central}</pre>
          </details>
        )}
        <div className="py-h" style={{ marginTop: 10 }}>Checks</div>
        {problems.length === 0 ? <p className="sub" style={{ margin: 0 }}>{data.exists || dirty ? 'Every line is a valid, pinned requirement.' : 'Nothing to check yet.'}</p> : (
          <ul className="py-problems">
            {problems.map((p, i) => <li key={i} className={p.level === 'error' ? 'err' : 'warn'}><b>line {p.line}</b> {p.message}</li>)}
          </ul>
        )}
        {!data.configured && data.exists && <p className="hint">Found by name: <code>{data.path.replace('ingest/', '')}</code> belongs to this pipeline.</p>}
        <button className="ghost" style={{ marginTop: 8 }} onClick={() => onOpen(data.path)} disabled={!data.exists}>Open as a file tab</button>
      </div>
    </div>
  )
}
