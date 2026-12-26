import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, type Project } from '../api'
import { ROLE_HELP, useSession } from '../components/auth'
import { Empty, ErrorBox, useApi, Pending } from '../components/common'

export default function Projects() {
  const { can, user } = useSession()
  const { data: projects, error: loadError, reload } = useApi<Project[]>('/api/projects')
  const navigate = useNavigate()
  const { data: setup } = useApi<{ dismissed: boolean; fresh: boolean; projects: { connections: number; environments: string[] }[] }>(can('admin') ? '/api/onboarding' : null)
  // a brand-new install goes straight to the setup guide
  useEffect(() => {
    if (setup?.fresh && !setup.dismissed) navigate('/welcome', { replace: true })
  }, [setup, navigate])
  // only admins see this page: anyone else goes straight into their project (the first one, if several)
  useEffect(() => {
    if (!can('admin') && projects?.length) navigate(`/p/${projects[0].id}/overview`, { replace: true })
  }, [projects, can, navigate])
  const unfinished = !!setup && !setup.dismissed && !setup.fresh && setup.projects.some((p) => !p.connections || !p.environments.length)
  const [mode, setMode] = useState<'path' | 'git'>('path')
  const [form, setForm] = useState({ name: '', path: '', git_url: '', git_branch: '', subdir: '', executable: 'dbt' })
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [branches, setBranches] = useState<string[] | null>(null)
  const [key, setKey] = useState<{ repo: string; public_key: string; settings_url: string } | null>(null)
  const makeKey = async (replace = false) => {
    setError(null)
    try {
      setKey(await api.post(`/api/git/deploy-key`, { url: form.git_url, replace }))
    } catch (e) {
      setError(String(e instanceof Error ? e.message : e))
    }
  }
  const loadBranches = async () => {
    setError(null)
    try {
      const b = await api.post<string[]>('/api/git/remote-branches', { url: form.git_url })
      setBranches(b)
      if (!form.git_branch) setForm({ ...form, git_branch: b.includes('main') ? 'main' : b[0] ?? '' })
    } catch (err) {
      setError((err as Error).message)
    }
  }
  const set = (k: string) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    setForm({ ...form, [k]: e.target.value })

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const body = { ...form, path: mode === 'path' ? form.path : null, git_url: mode === 'git' ? form.git_url : null }
      const p = await api.post<Project>('/api/projects', body)
      reload()
      navigate(`/p/${p.id}/connections`)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }

  if (!can('admin') && projects && projects.length === 0) {
    return (
      <div className="panel" style={{ maxWidth: 560, margin: '48px auto', textAlign: 'center' }}>
        <h2>You don't have access to any project yet</h2>
        <p>You're signed in as <b>{user.username}</b>. Ask an admin to add you to a project, then reload this page.</p>
      </div>
    )
  }

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Projects</h1>
          <div className="sub">Connect a dbt project, then build, explore and monitor it.</div>
        </div>
      </div>
      {unfinished && (
        <div className="notice" style={{ marginBottom: 16 }}>
          <div className="spread"><span>Setup is not finished: a project still needs a warehouse connection or environments.</span><Link className="button" to="/welcome">Continue setup</Link></div>
        </div>
      )}
      <div className="grid g2">
        <div className="panel">
          <h2>Your projects</h2>
          {!projects ? <Pending error={loadError} /> : projects.length ? (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr><th>Name</th><th>Engine</th><th>Warehouse</th><th>Source</th>{can('admin') && <th></th>}</tr>
                </thead>
                <tbody>
                  {projects.map((p) => (
                    <tr key={p.id} className="click" onClick={() => navigate(`/p/${p.id}/overview`)}>
                      <td><Link to={`/p/${p.id}/overview`}>{p.name}</Link></td>
                      <td>Core</td>
                      <td>{p.artifacts.adapter_type ?? <span className="sub">not built</span>}</td>
                      <td className="mono" style={{ fontSize: 12 }}>{p.git_url ?? p.path}</td>
                      {can('admin') && <td>
                        <button className="ghost danger" onClick={async (e) => {
                          e.stopPropagation()
                          if (!window.confirm(`Remove ${p.name} from Eltmo? Files on disk and in git are kept.`)) return
                          setError(null)
                          try { await api.del(`/api/projects/${p.id}`); reload() } catch (err) { setError(String(err instanceof Error ? err.message : err)) }
                        }}>Remove</button>
                      </td>}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty>No projects yet.{can('admin') ? ' Add one on the right.' : ' An admin needs to add one.'}</Empty>
          )}
        </div>
        {can('admin') ? <form className="panel" onSubmit={submit}>
          <h2>Add a project</h2>
          <div className="tabs">
            <button type="button" className={mode === 'path' ? 'on' : ''} onClick={() => setMode('path')}>Local folder</button>
            <button type="button" className={mode === 'git' ? 'on' : ''} onClick={() => setMode('git')}>GitHub or git URL</button>
          </div>
          <ErrorBox error={error} />
          {mode === 'path' ? (
            <div className="field">
              <label>Folder on the server</label>
              <input required placeholder="/home/me/analytics" value={form.path} onChange={set('path')} />
              <div className="hint">The folder with dbt_project.yml, or a parent folder that contains one.</div>
            </div>
          ) : (
            <>
              <div className="field">
                <label>Repository URL</label>
                <div className="row" style={{ flexWrap: 'nowrap' }}>
                  <input required style={{ flex: 1 }} placeholder="https://github.com/acme/analytics.git" value={form.git_url} onChange={(e) => { setForm({ ...form, git_url: e.target.value }); setBranches(null); setKey(null) }} />
                  <button type="button" disabled={!form.git_url} onClick={loadBranches}>Load branches</button>
                </div>
                <div className="hint">Private GitHub repos: create a deploy key below, or use a token in <Link to="/settings">Settings</Link>.</div>
                {/github\.com/i.test(form.git_url) && <div className="row" style={{ marginTop: 6 }}>
                  <button type="button" onClick={() => makeKey(false)}>{key ? 'Show deploy key again' : 'Create deploy key'}</button>
                </div>}
                {key && <div className="notice" style={{ marginTop: 8 }}>
                  <div>Add this key to <b>{key.repo}</b> on GitHub (<a href={key.settings_url} target="_blank" rel="noreferrer">Settings &gt; Deploy keys &gt; Add</a>; tick "Allow write access"), then press Load branches or Add project.</div>
                  <textarea readOnly rows={3} style={{ width: '100%', fontFamily: 'monospace', fontSize: 12, marginTop: 6 }} value={key.public_key} onFocus={(e) => e.currentTarget.select()} />
                </div>}
              </div>
              <div className="grid g2">
                <div className="field">
                  <label>Branch</label>
                  {branches ? (
                    <select value={form.git_branch} onChange={set('git_branch')}>{branches.map((b) => <option key={b}>{b}</option>)}</select>
                  ) : (
                    <input placeholder="default branch" value={form.git_branch} onChange={set('git_branch')} />
                  )}
                </div>
                <div className="field"><label>Subfolder</label><input placeholder="transform/" value={form.subdir} onChange={set('subdir')} /></div>
              </div>
            </>
          )}
          <div className="grid g2">
            <div className="field"><label>Display name</label><input placeholder="From dbt_project.yml" value={form.name} onChange={set('name')} /></div>
          </div>
          <button className="primary" disabled={busy}>{busy ? 'Adding…' : 'Add project'}</button>
        </form> : (
          <div className="panel">
            <h2>Your access</h2>
            <p>You're signed in as a <b>{user.role}</b>. {ROLE_HELP[user.role]}.</p>
            <p className="hint">Admins add projects and connections. Ask one if you need access to another project or a different role.</p>
          </div>
        )}
      </div>
    </>
  )
}
