import Icon from '../components/Icon'
import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, type Environment, type Project } from '../api'
import { useSession } from '../components/auth'
import ConnectionFields, { visibleValues, type FieldSpec } from '../components/ConnectionFields'
import { ErrorBox, Pending, useApi } from '../components/common'
import { DOCS_BASE } from '../components/help'
import { ActionBar } from '../components/ui'
import { PublicUrlPanel } from '../components/publicurl'
import Combobox from '../components/Combobox'

interface OnboardingStatus {
  dismissed: boolean
  fresh: boolean
  github: { shared_token: boolean; user_linked: boolean; login: string | null }
  executables: Record<string, string | null>
  git_author: boolean
  sample_available: boolean
  projects: { id: number; name: string; git_url: string | null; connections: number; default_target: string | null; environments: string[] }[]
}
interface ConnList {
  default_target: string | null
  connections: { name: string; type: string; supported: boolean }[]
  field_spec: Record<string, FieldSpec[]>
  types: { type: string; label: string }[]
}
type Test = { ok: boolean; version?: string; error?: string }

const STEPS = ['Welcome', 'GitHub', 'Project', 'Warehouse', 'Environments', 'Done'] as const
const DEFAULT_TARGET: Record<string, string> = { duckdb: 'dev', postgres: 'postgres', redshift: 'redshift', bigquery: 'bigquery', snowflake: 'snowflake', databricks: 'databricks' }

export default function Onboarding() {
  const { can, me } = useSession()
  const navigate = useNavigate()
  const { data: status, error: statusErr, reload } = useApi<OnboardingStatus>('/api/onboarding')
  const [step, setStep] = useState<number | null>(null)
  const [projectId, setProjectId] = useState<number | null>(null)

  // pick up where the last session left off
  useEffect(() => {
    if (!status || step !== null) return
    const last = status.projects[status.projects.length - 1]
    if (!last) { setStep(0); return }
    setProjectId(last.id)
    setStep(!last.connections ? 3 : !last.environments.length ? 4 : 5)
  }, [status, step])

  if (statusErr && !status) return <Pending error={statusErr} />
  if (!status || step === null) return <Pending />
  if (!can('admin')) {
    return (
      <div className="panel">
        <h1>Setup guide</h1>
        <p>An admin sets up GitHub, projects, warehouses and environments. Ask one to run through this guide, or to give you the role you need.</p>
        <Link to="/">Back to projects</Link>
      </div>
    )
  }
  const go = (n: number) => { setStep(n); reload() }
  const finish = async () => {
    await api.post('/api/onboarding/dismiss', { dismissed: true })
    navigate(projectId ? `/p/${projectId}/overview` : '/')
  }

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Set up Eltmo</h1>
          <div className="sub">Connect GitHub, add your dbt project, point it at a warehouse and create its environments. You can skip a step and come back any time.</div>
        </div>
        <ActionBar><button onClick={finish}>Skip the guide</button></ActionBar>
      </div>
      <ol className="wizard-steps" aria-label="Setup progress">
        {STEPS.map((label, i) => (
          <li key={label} className={i === step ? 'on' : i < step ? 'done' : ''}>
            <button type="button" disabled={i > 2 && !projectId && i !== 5} onClick={() => go(i)}>
              <span className="n">{i < step ? '✓' : i + 1}</span> {label}
            </button>
          </li>
        ))}
      </ol>
      {step === 0 && <Welcome status={status} onNext={() => go(1)} onSample={(id) => { setProjectId(id); go(3) }} />}
      {step === 1 && <GitHub status={status} authEnabled={me.auth_enabled} providers={me.providers.map((p) => p.id)} onBack={() => go(0)} onNext={() => go(2)} />}
      {step === 2 && <AddProject status={status} onBack={() => go(1)} onNext={() => go(3)} onPick={setProjectId} onAdded={(id) => { setProjectId(id); go(3) }} />}
      {step === 3 && projectId && <Warehouse projectId={projectId} onBack={() => go(2)} onNext={() => go(4)} />}
      {step === 4 && projectId && <Environments projectId={projectId} onBack={() => go(3)} onNext={() => go(5)} />}
      {step === 5 && <Done projectId={projectId} onFinish={finish} />}
      {(step === 3 || step === 4) && !projectId && (
        <div className="panel"><p>Add a project first.</p><button onClick={() => go(2)}>Go to Project</button></div>
      )}
    </>
  )
}

function Welcome({ status, onNext, onSample }: { status: OnboardingStatus; onNext: () => void; onSample: (id: number) => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const engines = Object.entries(status.executables)
  const sample = async () => {
    setBusy(true); setError(null)
    try {
      const p = await api.post<Project>('/api/onboarding/sample')
      onSample(p.id)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="grid g2">
      <div className="panel">
        <h2>Bring your own project</h2>
        <p>We will connect GitHub (for private repositories, commits and pull requests), add your dbt project, set up its warehouse connection, and create your deploy environments, each on its own branch and database.</p>
        <button className="primary" onClick={onNext}>Start setup</button>
        <h3 style={{ marginTop: 20 }}>On this server</h3>
        <ul className="checks">
          {engines.map(([k, path]) => (
            <li key={k} className={path ? 'ok' : 'miss'}>
              dbt Core: {path ? <span className="mono">{path}</span> : 'not installed'}
            </li>
          ))}
        </ul>
        {!engines.some(([, p]) => p) && <div className="error">No dbt was found on this server, so runs will fail. See <a href={DOCS_BASE + 'install.md'} target="_blank" rel="noreferrer">the install guide</a>.</div>}
      </div>
      <PublicUrlPanel />
      {status.sample_available && (
        <div className="panel">
          <h2>Or try the sample</h2>
          <p>Adds a retail dbt project of about 100 models that runs on DuckDB, so you need no warehouse. It is built in the background; the catalog and lineage fill in when it finishes.</p>
          <ErrorBox error={error} />
          <button disabled={busy} onClick={sample}>{busy ? 'Adding…' : 'Add the sample project'}</button>
        </div>
      )}
    </div>
  )
}

function GitHub({ status, authEnabled, providers, onBack, onNext }: {
  status: OnboardingStatus; authEnabled: boolean; providers: string[]; onBack: () => void; onNext: () => void
}) {
  const [token, setToken] = useState('')
  const [name, setName] = useState('')
  const [email, setEmail] = useState('')
  const [who, setWho] = useState<string | null>(status.github.login)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const connected = status.github.shared_token || status.github.user_linked
  const save = async () => {
    setBusy(true); setError(null)
    try {
      if (token) {
        const r = await api.post<{ login: string }>('/api/onboarding/github/check', { token })
        setWho(r.login)
      }
      await api.put('/api/settings', {
        ...(token ? { github_token: token } : {}),
        ...(name ? { git_author_name: name } : {}),
        ...(email ? { git_author_email: email } : {}),
      })
      setToken('')
      onNext()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="grid g2">
      <div className="panel">
        <h2>Connect GitHub</h2>
        {connected && <div className="notice" style={{ marginBottom: 12 }}>GitHub is connected{who ? <> as <b>{who}</b></> : ''}. You can replace the token below.</div>}
        <ErrorBox error={error} />
        <div className="field">
          <label>Personal access token</label>
          <input type="password" autoComplete="off" placeholder={status.github.shared_token ? 'unchanged' : 'ghp_… or github_pat_…'} value={token} onChange={(e) => setToken(e.target.value)} />
          <div className="hint">Needs read and write access to <b>Contents</b> and <b>Pull requests</b> on your dbt repository. We check it with GitHub before saving, and store it encrypted.</div>
        </div>
        {!status.git_author && (
          <div className="grid g2">
            <div className="field"><label>Commit name</label><input value={name} onChange={(e) => setName(e.target.value)} placeholder="Ada Lovelace" /></div>
            <div className="field"><label>Commit email</label><input value={email} onChange={(e) => setEmail(e.target.value)} placeholder="ada@acme.com" /></div>
          </div>
        )}
        <div className="row">
          <button onClick={onBack}>Back</button>
          <button className="primary" disabled={busy} onClick={save}>{busy ? 'Checking…' : token ? 'Save and continue' : 'Continue'}</button>
        </div>
      </div>
      <div className="panel">
        <h2>Why connect GitHub?</h2>
        <ul>
          <li>Clone private repositories.</li>
          <li>Commit, push and open pull requests from the app.</li>
          <li>Run pull request checks and comment on them.</li>
        </ul>
        {authEnabled && providers.includes('github') && (
          <p>Each person can also connect their own account so their commits carry their name: <a className="button" href="/api/auth/oauth/github/start?link=true">Connect my GitHub account</a></p>
        )}
        <p className="hint">Public repositories need no token. Skip this step to continue without one.</p>
      </div>
    </div>
  )
}

function AddProject({ status, onBack, onNext, onPick, onAdded }: {
  status: OnboardingStatus; onBack: () => void; onNext: () => void; onPick: (id: number) => void; onAdded: (id: number) => void
}) {
  const [mode, setMode] = useState<'git' | 'path'>('git')
  const [form, setForm] = useState({ name: '', path: '', git_url: '', git_branch: '', subdir: '', executable: 'dbt' })
  const [branches, setBranches] = useState<string[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const set = (k: string) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setForm({ ...form, [k]: e.target.value })
  const loadBranches = async () => {
    setError(null)
    try {
      const b = await api.post<string[]>('/api/git/remote-branches', { url: form.git_url })
      setBranches(b)
      if (!form.git_branch) setForm({ ...form, git_branch: b.includes('main') ? 'main' : b[0] ?? '' })
    } catch (e) {
      setError((e as Error).message)
    }
  }
  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true); setError(null)
    try {
      const p = await api.post<Project>('/api/projects', { ...form, path: mode === 'path' ? form.path : null, git_url: mode === 'git' ? form.git_url : null })
      onAdded(p.id)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="grid g2">
      <form className="panel" onSubmit={submit}>
        <h2>Add your dbt project</h2>
        <div className="tabs">
          <button type="button" className={mode === 'git' ? 'on' : ''} onClick={() => setMode('git')}>GitHub or git URL</button>
          <button type="button" className={mode === 'path' ? 'on' : ''} onClick={() => setMode('path')}>Folder on the server</button>
        </div>
        <ErrorBox error={error} />
        {mode === 'git' ? (
          <>
            <div className="field">
              <label>Repository URL</label>
              <div className="row" style={{ flexWrap: 'nowrap' }}>
                <input required style={{ flex: 1 }} placeholder="https://github.com/acme/analytics.git" value={form.git_url} onChange={(e) => { setForm({ ...form, git_url: e.target.value }); setBranches(null) }} />
                <button type="button" disabled={!form.git_url} onClick={loadBranches}>Load branches</button>
              </div>
              <div className="hint">Loading branches also checks that Eltmo can reach the repository.</div>
            </div>
            <div className="grid g2">
              <div className="field">
                <label>Branch</label>
                {branches ? <select value={form.git_branch} onChange={set('git_branch')}>{branches.map((b) => <option key={b}>{b}</option>)}</select>
                  : <input placeholder="default branch" value={form.git_branch} onChange={set('git_branch')} />}
              </div>
              <div className="field"><label>Subfolder</label><input placeholder="only if dbt_project.yml is not at the top" value={form.subdir} onChange={set('subdir')} /></div>
            </div>
          </>
        ) : (
          <div className="field">
            <label>Folder on the server</label>
            <input required placeholder="/home/me/analytics" value={form.path} onChange={set('path')} />
          </div>
        )}
        <div className="grid g2">
          <div className="field"><label>Display name</label><input placeholder="From dbt_project.yml" value={form.name} onChange={set('name')} /></div>
        </div>
        <div className="row">
          <button type="button" onClick={onBack}>Back</button>
          <button className="primary" disabled={busy}>{busy ? 'Cloning…' : 'Add project'}</button>
        </div>
      </form>
      <div className="panel">
        <h2>Already added</h2>
        {status.projects.length === 0 && <p className="sub">Nothing yet.</p>}
        {status.projects.map((p) => (
          <div key={p.id} className="spread" style={{ marginBottom: 8 }}>
            <span><b>{p.name}</b> <span className="sub">{p.connections} connection{p.connections === 1 ? '' : 's'}</span></span>
            <button onClick={() => { onPick(p.id); onNext() }}>Continue with this</button>
          </div>
        ))}
        <p className="hint">One Eltmo install serves many projects. Add the others from the Projects page later.</p>
      </div>
    </div>
  )
}

function Warehouse({ projectId, onBack, onNext }: { projectId: number; onBack: () => void; onNext: () => void }) {
  const { data, error: loadErr, setData } = useApi<ConnList>(`/api/projects/${projectId}/connections`)
  const [draft, setDraft] = useState<{ target: string; type: string; fields: Record<string, unknown> } | null>(null)
  const [tests, setTests] = useState<Record<string, Test | 'running'>>({})
  const [error, setError] = useState<string | null>(null)
  if (!data) return <Pending error={loadErr} />
  const start = (type: string) => {
    const fields: Record<string, unknown> = {}
    data.field_spec[type].forEach((f) => (fields[f.name] = f.default))
    const taken = new Set(data.connections.map((c) => c.name))
    let target = DEFAULT_TARGET[type] ?? type
    for (let i = 2; taken.has(target); i++) target = `${DEFAULT_TARGET[type] ?? type}_${i}`
    setDraft({ target, type, fields })
    setError(null)
  }
  const test = async (name: string) => {
    setTests((t) => ({ ...t, [name]: 'running' }))
    const r = await api.post<Test>(`/api/projects/${projectId}/connections/${name}/test`).catch((e: Error): Test => ({ ok: false, error: e.message }))
    setTests((t) => ({ ...t, [name]: r }))
  }
  const save = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!draft) return
    setError(null)
    try {
      const res = await api.put<ConnList>(`/api/projects/${projectId}/connections/${draft.target}`, {
        type: draft.type, fields: visibleValues(data.field_spec[draft.type], draft.fields), make_default: !data.default_target,
      })
      setData(res)
      setDraft(null)
      test(draft.target)
    } catch (err) {
      setError((err as Error).message)
    }
  }
  return (
    <div className="grid g2">
      <div className="panel">
        <h2>Warehouse connections</h2>
        <p className="sub">Create one connection (target) per environment, for example a development, a staging and a production database. You will pick them in the next step.</p>
        {data.connections.length === 0 && <p>No connections yet. Add one:</p>}
        {data.connections.map((c) => {
          const t = tests[c.name]
          return (
            <div key={c.name} style={{ marginBottom: 10 }}>
              <div className="spread">
                <span><b>{c.name}</b> <span className="badge b-info">{c.type}</span> {data.default_target === c.name && <span className="badge b-accent">default</span>}</span>
                <button onClick={() => test(c.name)} disabled={!c.supported}>Test</button>
              </div>
              {t === 'running' && <div className="sub">Testing…</div>}
              {t && t !== 'running' && <div className={t.ok ? 'notice' : 'error'} style={{ marginTop: 6 }}>{t.ok ? `Connected · ${t.version}` : t.error}</div>}
            </div>
          )
        })}
        <div className="row" style={{ marginTop: 8 }}>
          {data.types.map((t) => <button key={t.type} onClick={() => start(t.type)}><Icon name="plus" size={14} /> {t.label}</button>)}
        </div>
        <div className="row" style={{ marginTop: 20 }}>
          <button onClick={onBack}>Back</button>
          <button className="primary" disabled={!data.connections.length} onClick={onNext}>Continue</button>
          <button className="ghost" onClick={onNext}>Skip</button>
        </div>
      </div>
      {draft ? (
        <form className="panel" onSubmit={save}>
          <h2>New {data.types.find((t) => t.type === draft.type)?.label} connection</h2>
          <ErrorBox error={error} />
          <div className="field">
            <label>Target name</label>
            <input value={draft.target} onChange={(e) => setDraft({ ...draft, target: e.target.value })} />
          </div>
          <ConnectionFields spec={data.field_spec[draft.type]} values={draft.fields} isNew onChange={(fields) => setDraft({ ...draft, fields })} />
          <div className="row">
            <button className="primary">Save and test</button>
            <button type="button" onClick={() => setDraft(null)}>Cancel</button>
          </div>
        </form>
      ) : (
        <div className="panel">
          <h2>Tips</h2>
          <ul>
            <li>Passwords and keys are encrypted by Eltmo and never written to <span className="mono">profiles.yml</span>.</li>
            <li>DuckDB needs no server: it is a good first target for development.</li>
            <li>Give production its own database and a service account that can write only there.</li>
          </ul>
          <p><a href={DOCS_BASE + 'warehouses.md'} target="_blank" rel="noreferrer">Warehouse setup guide</a></p>
        </div>
      )}
    </div>
  )
}

function Environments({ projectId, onBack, onNext }: { projectId: number; onBack: () => void; onNext: () => void }) {
  const { me } = useSession()
  const base = `/api/projects/${projectId}`
  const { data: conns, error: connsErr } = useApi<ConnList>(`${base}/connections`)
  const { data: branches } = useApi<{ local: string[]; remote_only: string[] }>(`${base}/git/branches`)
  const { data: envs, error: envsErr, reload } = useApi<Environment[]>(`${base}/environments`)
  type Row = { key: number; name: string; kind: 'staging' | 'production'; branch: string; target: string }
  const [draft, setRows] = useState<Row[] | null>(null)
  const [devTarget, setDevTarget] = useState('')
  const [nextKey, setNextKey] = useState(2)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  if (!conns || !envs) return <Pending error={connsErr ?? envsErr} />
  const names = conns.connections.map((c) => c.name)
  const known = [...(branches?.local ?? []), ...(branches?.remote_only ?? [])]
  // suggest the branch and the connection that carry the environment's name, where there are any
  const pickName = (from: string[], wanted: string[]) => wanted.find((w) => from.includes(w)) ?? ''
  const prodDraft = (key: number): Row => ({ key, name: 'Production', kind: 'production', branch: pickName(known, ['prod', 'production']) || 'main', target: pickName(names, ['prod', 'production']) })
  const stageDraft = (key: number): Row => ({ key, name: 'Staging', kind: 'staging', branch: pickName(known, ['stage', 'staging']) || 'stage', target: pickName(names, ['stage', 'staging']) })
  // an install locked to one environment (ELTMO_ENVIRONMENT) is not offered the others
  const lock = me.locked_environment
  const hasDev = envs.some((e) => e.kind === 'development') || (!!lock && lock !== 'development')
  const hasProd = envs.some((e) => e.kind === 'production')
  const rows = draft ?? (lock && lock !== 'development' && lock !== 'production' && !envs.length ? [stageDraft(1)] : hasProd || (!!lock && lock !== 'production') ? [] : [prodDraft(1)])
  const setRow = (key: number, v: Partial<Row>) => setRows(rows.map((r) => (r.key === key ? { ...r, ...v } : r)))
  const prodRow = rows.find((r) => r.kind === 'production')
  const between = rows.filter((r) => r.kind === 'staging')
  const addBetween = (name = '', branch = '') => {
    setRows([...rows.filter((r) => r.kind === 'staging'), { key: nextKey, name, kind: 'staging', branch, target: '' }, ...rows.filter((r) => r.kind === 'production')])
    setNextKey(nextKey + 1)
  }
  // layouts: Development + Production, or Development + Staging + Production; add QA, UAT and so on freely
  const preset = (withStaging: boolean) => {
    const out: Row[] = []
    if (withStaging && !envs.some((e) => e.name === 'Staging')) out.push(stageDraft(nextKey))
    if (!hasProd) out.push(prodDraft(nextKey + 1))
    setNextKey(nextKey + 2)
    setRows(out)
  }
  const create = async () => {
    setBusy(true); setError(null)
    let left = rows
    try {
      if (!hasDev) await api.post(`${base}/environments`, { name: 'Development', kind: 'development', target: devTarget || conns.default_target || null })
      for (const r of [...between, ...(prodRow ? [prodRow] : [])]) {  // in promotion order: Production last
        await api.post(`${base}/environments`, {
          name: r.name.trim(), kind: r.kind, branch: r.branch || null, target: r.target || conns.default_target || null,
        })
        left = left.filter((x) => x.key !== r.key)
      }
      onNext()
    } catch (e) {
      // what was made before the problem stays: only the rest is left to fix and try again
      setRows(left)
      setError((e as Error).message)
    } finally {
      reload()
      setBusy(false)
    }
  }
  return (
    <div className="grid g2">
      <div className="panel">
        <h2>Environments</h2>
        <p className="sub">Each environment deploys its own git branch into its own database. In Development every developer gets a workspace on their own branch, and can use their own credentials.</p>
        <ErrorBox error={error} />
        {envs.map((e) => (
          <div key={e.id} className="notice" style={{ marginBottom: 8 }}><b>{e.name}</b> exists: branch {e.kind === 'development' ? "each developer's own" : <span className="mono">{e.branch ?? 'main checkout'}</span>}, connection <span className="mono">{e.target ?? 'default'}</span></div>
        ))}
        <div className="row" style={{ marginBottom: 8 }}>
          <span className="hint">Layout:</span>
          <button className="ghost" onClick={() => preset(false)}>Development + Production</button>
          <button className="ghost" onClick={() => preset(true)}>Development + Staging + Production</button>
        </div>
        {!hasDev && (
          <div className="env-row">
            <b>Development</b>
            <div className="grid g2">
              <div className="field"><label>Git branch</label><div className="hint">Each developer's own</div></div>
              <div className="field">
                <label>Connection</label>
                <select aria-label="Development connection" value={devTarget} onChange={(e) => setDevTarget(e.target.value)}>
                  <option value="">Default{conns.default_target ? ` (${conns.default_target})` : ''}</option>
                  {names.map((n) => <option key={n}>{n}</option>)}
                </select>
              </div>
            </div>
          </div>
        )}
        {rows.map((r) => (
          <div key={r.key} className="env-row">
            <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
              {r.kind === 'production' ? <b>Production</b> : <input aria-label="Environment name" placeholder="Name, e.g. Staging, QA, UAT" value={r.name} onChange={(e) => setRow(r.key, { name: e.target.value })} />}
              {r.kind === 'staging' && <button className="ghost" onClick={() => setRows(rows.filter((x) => x.key !== r.key))}>Remove</button>}
            </div>
            <div className="grid g2">
              <div className="field">
                <label>Git branch</label>
                <Combobox freeText whole ariaLabel="Git branch" value={r.branch} onChange={(v) => setRow(r.key, { branch: v })} placeholder="Pick or type a branch"
                  options={known.map((b) => ({ value: b, label: b }))} />
              </div>
              <div className="field">
                <label>Connection</label>
                <select value={r.target} onChange={(e) => setRow(r.key, { target: e.target.value })}>
                  <option value="">Default{conns.default_target ? ` (${conns.default_target})` : ''}</option>
                  {names.map((n) => <option key={n}>{n}</option>)}
                </select>
              </div>
            </div>
          </div>
        ))}
        <button className="ghost" onClick={() => addBetween()}>+ Add an environment between Development and Production</button>
        <div className="row" style={{ marginTop: 16 }}>
          <button onClick={onBack}>Back</button>
          <button className="primary" disabled={busy || (hasDev && !rows.length) || rows.some((r) => !r.name.trim())} onClick={create}>{busy ? 'Creating…' : 'Create environments'}</button>
          <button className="ghost" onClick={onNext}>Skip</button>
        </div>
      </div>
      <div className="panel">
        <h2>Good to know</h2>
        <ul>
          <li>Code reaches Production through a pull request; protect the prod branch on GitHub to require a review. Only admins run Production jobs by hand.</li>
          <li>Every environment except Development is read-only in the app; changes go through git and jobs. Environments are promoted in the order listed, with Production last.</li>
          <li>Tune variables and secrets later on the Environments page.</li>
        </ul>
        <p><a href={DOCS_BASE + 'variables.md'} target="_blank" rel="noreferrer">Variables and secrets</a></p>
      </div>
    </div>
  )
}

function Done({ projectId, onFinish }: { projectId: number | null; onFinish: () => void }) {
  const p = (path: string) => (projectId ? `/p/${projectId}/${path}` : '/')
  return (
    <div className="panel">
      <h2>You are set up</h2>
      <p>Here is where to go next.</p>
      <div className="grid g3 next-cards">
        <Link to={p('develop')}><b>Build a model</b><span>Edit, run and preview in the IDE.</span></Link>
        <Link to={p('jobs')}><b>Schedule a job</b><span>Deploy production on a schedule.</span></Link>
        <Link to={p('catalog')}><b>Explore the catalog</b><span>Models, columns and lineage.</span></Link>
        <Link to={p('access')}><b>Invite the team</b><span>Roles and per-environment access.</span></Link>
        <Link to={p('alerts')}><b>Set up alerts</b><span>Slack, email and SLAs.</span></Link>
        <a href={DOCS_BASE + 'install.md'} target="_blank" rel="noreferrer"><b>Read the docs</b><span>Install, deploy and operate.</span></a>
      </div>
      <button className="primary" style={{ marginTop: 16 }} onClick={onFinish}>Finish</button>
    </div>
  )
}
