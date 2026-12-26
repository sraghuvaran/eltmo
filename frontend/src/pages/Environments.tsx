import { useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, getEnv, setEnv, type EnvKind, type Environment } from '../api'
import { useSession } from '../components/auth'
import { ErrorBox, fmtTime, useApi, Loading } from '../components/common'
import EnvVarsEditor, { type EnvVar } from '../components/EnvVarsEditor'
import { ActionBar, MenuButton } from '../components/ui'
import Combobox from '../components/Combobox'

interface Draft {
  id?: number
  name: string
  kind: EnvKind
  branch: string
  target: string
  threads: string
  dbt_vars: string
  env_vars: { name: string; value: string; secret: boolean }[]
  runner_pool: string
  merge_role: string
  develop_run: string
}

const KIND_HELP: Record<EnvKind, string> = {
  development: "Applies to every developer's own workspace: its connection, vars and env vars. Each developer can use their own credentials.",
  staging: 'A step between Development and Production, such as Staging, QA or UAT. Its own checkout of its branch and its own database. Merging a pull request into the branch deploys it; viewing it is read-only. Add as many as you need and set their order with the arrows.',
  production: 'The live environment, where business users read. Its own checkout of its branch and its own database. Merging a pull request into the branch deploys it; viewing it is read-only. A project has one.',
}

const KIND_LABEL: Record<EnvKind, string> = { development: 'Development', staging: 'Pre-production (Staging, QA, UAT…)', production: 'Production' }

const blank = (kind: EnvKind, taken: string[] = []): Draft => ({
  name: kind === 'development' ? 'Development' : kind === 'production' ? 'Production' : taken.includes('Staging') ? '' : 'Staging',
  kind, branch: kind === 'production' ? 'main' : kind === 'staging' && !taken.includes('Staging') ? 'stage' : '', target: '', threads: '',
  dbt_vars: '', env_vars: [], runner_pool: '', merge_role: '', develop_run: '',
})

export default function Environments() {
  const { projectId } = useParams()
  const base = `/api/projects/${projectId}`
  const { can, me } = useSession()
  const isAdmin = can('admin')
  const { data: envs, reload, error } = useApi<Environment[]>(`${base}/environments`)
  const { data: conns } = useApi<{ connections: { name: string; type: string }[] }>(`${base}/connections`)
  const { data: runners } = useApi<{ pools: string[] }>(isAdmin && me.user?.role === 'admin' ? '/api/runners' : null)  // global admins see every pool
  const { data: branches, reload: reloadBranches } = useApi<{ local: string[]; remote_only: string[] }>(`${base}/git/branches`)
  const [draft, setDraft] = useState<Draft | null>(null)
  const [fetching, setFetching] = useState(false)
  const [fetchMsg, setFetchMsg] = useState('')
  const refreshBranches = async () => {
    setFetching(true); setFetchMsg('')
    try { await api.post(`${base}/git/fetch`, {}); await reloadBranches(); setFetchMsg('Branch list updated from the remote.') }
    catch (e) { setFetchMsg(e instanceof Error ? e.message : 'Could not fetch from the remote') }
    finally { setFetching(false) }
  }
  const [formError, setFormError] = useState<string | null>(null)
  const viewing = getEnv(projectId)

  const edit = (e: Environment) => {
    setFormError(null)
    setDraft({
      id: e.id, name: e.name, kind: e.kind, branch: e.branch ?? '', target: e.target ?? '', threads: e.threads ? String(e.threads) : '',
      dbt_vars: e.dbt_vars ?? '', env_vars: e.env_vars.map((v) => ({ ...v })),
      runner_pool: e.runner_pool ?? '', merge_role: e.merge_role ?? '',
      develop_run: e.develop_run ?? '',
    })
  }
  const save = async (ev: React.FormEvent) => {
    ev.preventDefault()
    if (!draft) return
    const body = {
      ...draft, branch: draft.branch || null, target: draft.target || null, threads: draft.threads ? Number(draft.threads) : null,
      dbt_vars: draft.dbt_vars || null,
      env_vars: draft.env_vars.filter((v) => v.name.trim()),
      runner_pool: draft.runner_pool.trim() || null, merge_role: draft.merge_role || null,
      develop_run: draft.develop_run || null,
    }
    try {
      if (draft.id) await api.put(`/api/environments/${draft.id}`, body)
      else await api.post(`${base}/environments`, body)
      setDraft(null)
      reload()
    } catch (e) {
      setFormError((e as Error).message)
    }
  }
  // the environments between Development and Production, in the order code is promoted through them
  const between = (envs ?? []).filter((x) => x.kind === 'staging')
  const move = async (e: Environment, dir: -1 | 1) => {
    const ids = between.map((x) => x.id)
    const i = ids.indexOf(e.id)
    if (i < 0 || i + dir < 0 || i + dir >= ids.length) return
    ;[ids[i], ids[i + dir]] = [ids[i + dir], ids[i]]
    try { await api.put(`${base}/environments/order`, { ids }); reload() } catch (err) { setFormError((err as Error).message) }
  }
  const remove = async (e: Environment) => {
    if (!window.confirm(`Delete the ${e.name} environment? Its checkout and saved state are removed; its database is not touched.${e.kind === 'development' ? '' : ' Jobs defined by files leave Eltmo with their run history; the files stay on the branch.'}`)) return
    try {
      await api.del(`/api/environments/${e.id}`)
      if (viewing === String(e.id)) setEnv(projectId!, '')
      reload()
    } catch (err) {
      setFormError((err as Error).message)
    }
  }
  const kinds = new Set(envs?.map((e) => e.kind))
  const set = (patch: Partial<Draft>) => setDraft((d) => (d ? { ...d, ...patch } : d))
  const allBranches = [...(branches?.local ?? []), ...(branches?.remote_only ?? [])]

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Environments</h1>
          <div className="sub">Each environment pairs a git branch with its own database. Merging a pull request moves code into the environment's branch; jobs build it there. Pick the layout that fits your team: Development and Production, or add Staging, QA, UAT and so on in between. Developers build in their own workspaces.</div>
        </div>
        {isAdmin && !draft && (
          <ActionBar>
            <MenuButton label="New environment" icon="plus" variant="primary" items={(['development', 'staging', 'production'] as EnvKind[]).filter((k) => (k !== 'development' && k !== 'production') || !kinds.has(k)).map((k) => ({ label: KIND_LABEL[k], onClick: () => { setFormError(null); setDraft(blank(k, (envs ?? []).map((x) => x.name))) } }))} />
          </ActionBar>
        )}
      </div>
      <ErrorBox error={error || (!draft ? formError : null)} />
      {!envs && !error && <Loading />}

      {draft && (
        <form className="panel" onSubmit={save} style={{ marginBottom: 16 }}>
          <h2>{draft.id ? `Edit ${draft.name}` : 'New environment'}</h2>
          <p className="hint" style={{ marginTop: -6 }}>{KIND_HELP[draft.kind]}</p>
          <ErrorBox error={formError} />
          <div className="grid g3">
            <div className="field"><label>Name</label><input value={draft.name} onChange={(e) => set({ name: e.target.value })} /></div>
            <div className="field">
              <label>Kind</label>
              <select value={draft.kind} onChange={(e) => set({ kind: e.target.value as EnvKind })}>
                <option value="development">Development</option><option value="staging">Pre-production (Staging, QA, UAT…)</option><option value="production">Production</option>
              </select>
            </div>
            <div className="field">
              <label>Git branch{draft.kind === 'development' ? ' (not used)' : ''}</label>
              <div style={{ display: 'flex', gap: 8 }}>
                <select className="mono" style={{ flex: 1 }} value={draft.branch} disabled={draft.kind === 'development'} onChange={(e) => set({ branch: e.target.value })}>
                  <option value="">{draft.kind === 'development' ? 'Not used' : 'Select a branch'}</option>
                  {[...new Set([...(draft.branch ? [draft.branch] : []), ...allBranches])].map((b) => <option key={b} value={b}>{b}</option>)}
                </select>
                <button type="button" className="ghost" disabled={fetching} title="Fetch new branches from the remote" onClick={refreshBranches}>{fetching ? 'Fetching…' : 'Refresh'}</button>
              </div>
              {fetchMsg && <div className="hint" role="status">{fetchMsg}</div>}
              {draft.kind === 'development' && <div className="hint">Developers pick their own branch in Git.</div>}
            </div>
            <div className="field">
              <label>Connection (dbt target)</label>
              <select value={draft.target} onChange={(e) => set({ target: e.target.value })}>
                <option value="">Project default</option>
                {conns?.connections.map((c) => <option key={c.name} value={c.name}>{c.name} ({c.type})</option>)}
              </select>
              <div className="hint">Its database. Add one under <Link to={`/p/${projectId}/connections`}>Connections</Link>.</div>
            </div>
            <div className="field">
              <label>Runner pool</label>
              <Combobox freeText whole ariaLabel="Runner pool" value={draft.runner_pool} placeholder="Pick a pool, or leave empty for this server" onChange={(v) => set({ runner_pool: v.toLowerCase() })}
                options={(runners?.pools ?? []).map((p) => ({ value: p, label: p }))} />
              <div className="hint">Which runners build it. Leave empty for the Eltmo server itself; name a pool (e.g. prod) for a runner inside that network.</div>
            </div>
            {draft.kind !== 'development' && (
              <div className="field">
                <label>Who may merge</label>
                <select value={draft.merge_role || (draft.kind === 'production' ? 'admin' : 'developer')} onChange={(e) => set({ merge_role: e.target.value })}>
                  <option value="developer">Developers and admins</option>
                  <option value="admin">Admins only</option>
                </select>
                <div className="hint">Who may merge a pull request into this branch from Eltmo. GitHub's branch rules (required reviews) still apply.</div>
              </div>
            )}
            {draft.kind !== 'development' && (
              <div className="field">
                <label>Run from Develop</label>
                <select value={draft.develop_run || (draft.kind === 'production' ? 'off' : 'admin')} onChange={(e) => set({ develop_run: e.target.value })}>
                  <option value="off">Off: only this environment's jobs change it</option>
                  <option value="admin">Admins may run dbt commands against it</option>
                  <option value="developer">Developers and admins may run dbt commands against it</option>
                </select>
                <div className="hint">With this environment's branch (e.g. {draft.branch || 'its branch'}) checked out in Develop, the Run dbt panel runs against this environment's database instead of Development's, to debug with its real data. On any other branch it uses Development. Every such run is in the audit log with who ran what.</div>
              </div>
            )}
            <div className="field"><label>Threads</label><input value={draft.threads} placeholder="from the connection" onChange={(e) => set({ threads: e.target.value.replace(/\D/g, '') })} /></div>
          </div>
          <div className="field">
            <label>dbt vars (YAML)</label>
            <textarea className="mono" rows={3} value={draft.dbt_vars} placeholder={'start_date: "2024-01-01"\nregion: eu'} onChange={(e) => set({ dbt_vars: e.target.value })} />
          </div>
          <div className="field">
            <label>Environment variables and secrets</label>
            <EnvVarsEditor value={draft.env_vars} onChange={(env_vars) => set({ env_vars })} />
          </div>
          {draft.id && <PackagesEditor envId={draft.id} projectId={projectId} />}
          {draft.kind !== 'development' && (
            <div className="field">
              <div className="hint">Code reaches <span className="mono">{draft.branch || 'the branch'}</span> through merged pull requests (protect it on GitHub to require reviews). Nothing runs on a merge: this environment's <a href={`/p/${projectId}/jobs`}>jobs</a> run its latest code. Give it a connection of its own: two environments can't write to one database.</div>
            </div>
          )}
          <div className="row" style={{ marginTop: 12 }}>
            <button className="primary" type="submit">{draft.id ? 'Save' : 'Create environment'}</button>
            <button type="button" className="ghost" onClick={() => setDraft(null)}>Cancel</button>
          </div>
        </form>
      )}

      {envs && envs.length > 0 && !kinds.has('development') && !me.locked_environment && (
        <div className="notice" style={{ marginBottom: 12 }}>
          There is no Development environment yet, so the environment picker opens on a read-only one and no job can be tried out first.
          {isAdmin ? ' Add one with New environment.' : ' An admin can add one.'}
        </div>
      )}
      <div className="panel" style={{ padding: 0 }}>
        {envs && envs.length === 0 ? (
          <div className="empty" style={{ padding: 24 }}>
            No environments yet, so everyone builds with the project's default connection.
            {isAdmin ? ' Add Production (branch main, its own database), then Staging, and point jobs at them.' : ' An admin can add them.'}
          </div>
        ) : (
          <table>
            <thead><tr><th>Environment</th><th>Branch</th><th>Connection</th><th>Variables</th><th>Last deployed</th><th /></tr></thead>
            <tbody>
              {envs?.map((e) => (
                <tr key={e.id}>
                  <td style={{ whiteSpace: 'nowrap' }}><b>{e.name}</b> <span className={'badge kind-badge ' + e.kind}>{e.kind === 'staging' ? 'pre-prod' : e.kind}</span></td>
                  <td className="mono">{e.kind === 'development' ? <span className="sub">each developer's own</span> : e.branch ?? 'main checkout'}</td>
                  <td className="mono">{e.target ?? <span className="sub">project default</span>}{e.runner_pool && <div className="hint">runner pool {e.runner_pool}</div>}</td>
                  <td>{e.env_vars.length + (e.dbt_vars ? 1 : 0) ? `${e.env_vars.length} env var${e.env_vars.length === 1 ? '' : 's'}${e.dbt_vars ? ', dbt vars' : ''}` : <span className="sub">none</span>}</td>
                  <td>{e.kind === 'development' ? <span className="sub">n/a</span> : e.state_at ? <>{fmtTime(e.state_at)} <Link to={`/p/${projectId}/deployments?env=${e.id}`}>History</Link></> : <span className="sub">not yet; run a job</span>}</td>
                  <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                    {e.kind !== 'development' && (
                      viewing === String(e.id)
                        ? <button onClick={() => setEnv(projectId!, '')}>Stop viewing</button>
                        : <button onClick={() => setEnv(projectId!, String(e.id))}>View</button>
                    )}
                    {isAdmin && e.kind === 'staging' && between.length > 1 && <>
                      <button className="ghost" aria-label={`Move ${e.name} earlier`} title="Earlier in the chain" disabled={between[0].id === e.id} onClick={() => move(e, -1)}>↑</button>
                      <button className="ghost" aria-label={`Move ${e.name} later`} title="Later in the chain" disabled={between[between.length - 1].id === e.id} onClick={() => move(e, 1)}>↓</button>{' '}
                    </>}
                    {isAdmin && <> <button onClick={() => edit(e)}>Edit</button> <button className="ghost" onClick={() => remove(e)}>Delete</button></>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
      <p className="hint">
        Developers rebuild the models they select in Development, each in a schema of their own once they set one under Your development credentials. The recommended setup is that each environment loads its own raw data
        (dlt runs in Development, Staging and Production; Development can load a sample), so every database is self-contained.
        Where the warehouse allows it (Snowflake, BigQuery, Redshift, DuckDB with <span className="mono">attach</span>), dev sources can instead point at the Production database.
        PostgreSQL cannot query across databases.
      </p>

      {me.auth_enabled && can('developer') && <MyCredentials base={base} />}
      {me.auth_enabled && can('developer') && <MyEnvCredentials base={base} />}
      {me.auth_enabled && can('developer') && <MyVars base={base} />}
    </>
  )
}

interface Creds { target: string | null; type: string | null; fields: Record<string, string>; allowed: string[]; suggested_schema: string }

function PackagesEditor({ envId, projectId }: { envId: number; projectId?: string }) {
  const { data, error } = useApi<{ packages: string }>(`/api/environments/${envId}/packages`)
  const [text, setText] = useState<string | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [runId, setRunId] = useState<number | null>(null)
  if (!data) return <ErrorBox error={error} />
  const value = text ?? data.packages
  const save = async () => {
    setErr(null); setMsg(null)
    try {
      const r = await api.put<{ packages: string }>(`/api/environments/${envId}/packages`, { packages: value })
      setText(r.packages); setMsg('Saved. Run "Install now" to prepare the runner, or let the next pipeline run install it.')
    } catch (e) { setErr((e as Error).message) }
  }
  const install = async () => {
    setErr(null); setMsg(null)
    try {
      const r = await api.post<{ id: number }>(`/api/environments/${envId}/packages/install`)
      setRunId(r.id)
    } catch (e) { setErr((e as Error).message) }
  }
  return (
    <div className="field">
      <label>Python packages for ingestion (shared by every dlt pipeline here)</label>
      <textarea className="mono" rows={4} value={value} placeholder={'requests==2.32.3\npandas>=2.2'} onChange={(e) => { setText(e.target.value); setMsg(null) }} />
      <div className="hint">Installed once per runner into a shared environment; a pipeline can add its own in <code>ingest/&lt;name&gt;.requirements.txt</code>. Uses the runner pool above.</div>
      <div className="row" style={{ marginTop: 6 }}>
        <button type="button" onClick={save}>Save packages</button>
        <button type="button" onClick={install}>Install now</button>
        {runId && projectId && <Link to={`/p/${projectId}/runs/${runId}`}>See the install</Link>}
      </div>
      {msg && <div className="notice" style={{ marginTop: 6 }}>{msg}</div>}
      <ErrorBox error={err} />
    </div>
  )
}

function MyCredentials({ base }: { base: string }) {
  const { data, setData, error } = useApi<Creds>(`${base}/dev-credentials`)
  const [form, setForm] = useState<Record<string, string> | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  if (!data) return <ErrorBox error={error} />
  const values = form ?? data.fields
  const save = async (ev: React.FormEvent) => {
    ev.preventDefault()
    try {
      setData(await api.put<Creds>(`${base}/dev-credentials`, values))
      setForm(null); setErr(null); setMsg('Saved. Your next build uses these.')
    } catch (e) { setErr((e as Error).message); setMsg(null) }
  }
  const clear = async () => {
    await api.del(`${base}/dev-credentials`)
    setData({ ...data, fields: {} }); setForm(null); setMsg('Cleared. You build with the shared development connection.')
  }
  return (
    <form className="panel" onSubmit={save} style={{ marginTop: 16 }}>
      <h2>Your development credentials</h2>
      <p className="hint" style={{ marginTop: -6 }}>
        Used only for your own builds, on the <span className="mono">{data.target ?? 'default'}</span> connection ({data.type ?? 'unknown'}).
        Use your own schema so you never overwrite a teammate's tables. Passwords are encrypted and passed to dbt as environment variables.
      </p>
      <ErrorBox error={err} />
      <div className="grid g3">
        {data.allowed.map((f) => (
          <div className="field" key={f}>
            <label>{f === 'user' ? 'Warehouse user' : f === 'password' ? 'Password' : 'Schema'}</label>
            <input
              className="mono" type={f === 'password' ? 'password' : 'text'} value={values[f] ?? ''}
              placeholder={f === 'schema' ? data.suggested_schema : f === 'password' ? 'unchanged if blank' : ''}
              onChange={(e) => setForm({ ...values, [f]: e.target.value })}
            />
          </div>
        ))}
      </div>
      <div className="row">
        <button className="primary" type="submit" disabled={!form}>Save</button>
        {Object.keys(data.fields).length > 0 && <button type="button" className="ghost" onClick={clear}>Use the shared connection</button>}
        {msg && <span className="sub">{msg}</span>}
      </div>
    </form>
  )
}

interface RunTarget { id: number; name: string; target: string; denied: string | null; personal: boolean }

/** A person's own login for each Staging or Production environment they may run dbt against from Develop. */
function MyEnvCredentials({ base }: { base: string }) {
  const { data } = useApi<RunTarget[]>(`${base}/runs/targets`)
  const open = (data ?? []).filter((t) => !t.denied)
  if (!open.length) return null
  return (
    <div className="panel" style={{ marginTop: 16 }}>
      <h2>Your logins for other environments</h2>
      <p className="hint" style={{ marginTop: -6 }}>
        Where an admin allows running dbt from Develop, you can use your own warehouse login instead of the environment's shared one.
        The warehouse's own grants then decide what you can change. Leave empty to use the shared connection.
      </p>
      {open.map((t) => <EnvCredentialsForm key={t.id} base={base} env={t} />)}
    </div>
  )
}

function EnvCredentialsForm({ base, env }: { base: string; env: RunTarget }) {
  const { data, setData, error } = useApi<Omit<Creds, "suggested_schema"> & { environment: string }>(`${base}/env-credentials/${env.id}`)
  const [form, setForm] = useState<Record<string, string> | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  if (!data) return <ErrorBox error={error} />
  const values = form ?? data.fields
  const save = async (ev: React.FormEvent) => {
    ev.preventDefault()
    try { setData(await api.put<Omit<Creds, "suggested_schema"> & { environment: string }>(`${base}/env-credentials/${env.id}`, values)); setForm(null); setErr(null); setMsg('Saved. Your next run there uses these.') }
    catch (e) { setErr((e as Error).message); setMsg(null) }
  }
  const clear = async () => {
    await api.del(`${base}/env-credentials/${env.id}`)
    setData({ ...data, fields: {} }); setForm(null); setMsg('Cleared. You use the shared connection.')
  }
  return (
    <form onSubmit={save} style={{ marginTop: 10 }}>
      <h3 style={{ margin: '4px 0' }}>{data.environment} <span className="hint mono">{data.target} ({data.type ?? 'unknown'})</span></h3>
      <ErrorBox error={err} />
      <div className="grid g3">
        {data.allowed.map((f) => (
          <div className="field" key={f}>
            <label>{f === 'user' ? 'Warehouse user' : f === 'password' ? 'Password' : 'Schema'}</label>
            <input className="mono" type={f === 'password' ? 'password' : 'text'} value={values[f] ?? ''}
              placeholder={f === 'password' ? 'unchanged if blank' : ''} onChange={(e) => setForm({ ...values, [f]: e.target.value })} />
          </div>
        ))}
      </div>
      <div className="row">
        <button className="primary" type="submit" disabled={!form}>Save</button>
        {Object.keys(data.fields).length > 0 && <button type="button" className="ghost" onClick={clear}>Use the shared connection</button>}
        {msg && <span className="sub">{msg}</span>}
      </div>
    </form>
  )
}

interface MyVarsData { dbt_vars: string; env_vars: EnvVar[]; environment_dbt_vars: string; environment_env_vars: string[] }

function MyVars({ base }: { base: string }) {
  const { data, setData, error } = useApi<MyVarsData>(`${base}/my-vars`)
  const [form, setForm] = useState<{ dbt_vars: string; env_vars: EnvVar[] } | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  if (!data) return <ErrorBox error={error} />
  const values = form ?? { dbt_vars: data.dbt_vars, env_vars: data.env_vars }
  const save = async (ev: React.FormEvent) => {
    ev.preventDefault()
    try {
      setData(await api.put<MyVarsData>(`${base}/my-vars`, { dbt_vars: values.dbt_vars || null, env_vars: values.env_vars.filter((v) => v.name.trim()) }))
      setForm(null); setErr(null); setMsg('Saved. Your next run and preview use these.')
    } catch (e) { setErr((e as Error).message); setMsg(null) }
  }
  return (
    <form className="panel" onSubmit={save} style={{ marginTop: 16 }}>
      <h2>Your dbt vars and environment variables</h2>
      <p className="hint" style={{ marginTop: -6 }}>
        Applied only to your own runs and previews in the IDE, on top of the Development environment's. They win over it key by key,
        and an ad hoc run's own vars win over yours. Jobs never use them.
        {data.environment_env_vars.length > 0 && <> The environment sets <span className="mono">{data.environment_env_vars.join(', ')}</span>.</>}
      </p>
      <ErrorBox error={err} />
      <div className="field">
        <label>dbt vars (YAML)</label>
        <textarea className="mono" rows={3} value={values.dbt_vars} placeholder={'start_date: "2024-01-01"'} onChange={(e) => setForm({ ...values, dbt_vars: e.target.value })} />
        {data.environment_dbt_vars && <div className="hint">Environment: <span className="mono">{data.environment_dbt_vars.replace(/\n/g, ' ')}</span></div>}
      </div>
      <div className="field">
        <label>Environment variables and secrets</label>
        <EnvVarsEditor value={values.env_vars} onChange={(env_vars) => setForm({ ...values, env_vars })} />
      </div>
      <div className="row">
        <button className="primary" type="submit" disabled={!form}>Save</button>
        {msg && <span className="sub">{msg}</span>}
      </div>
    </form>
  )
}
