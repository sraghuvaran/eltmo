import { useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api, type Project } from '../api'
import { useSession } from '../components/auth'
import { ErrorBox, useApi, Pending } from '../components/common'
import { PublicUrlPanel } from '../components/publicurl'
import { GithubAccess } from '../components/githubaccess'
import { ServerSection, TurnOnSignIn } from '../components/ServerSettings'
import { ProjectAi } from '../components/AiConnection'

interface Settings { git_author_name: string; git_author_email: string; has_github_token: boolean; executables: Record<string, string | null> }

export default function SettingsPage() {
  const { projectId } = useParams()
  const navigate = useNavigate()
  const { me, can } = useSession()
  const developer = can('developer')
  const projectAdmin = can('admin')
  const admin = !me.auth_enabled || me.user?.role === 'admin' // these fields reach beyond one project: a project admin may not change them
  const { data: s, error: sErr, setData } = useApi<Settings>('/api/settings')
  const { data: p, reload: reloadOwn } = useApi<Project>(projectId ? `/api/projects/${projectId}` : null)
  // these settings are the project's: the detail above has the target and profiles folder of the environment being viewed
  const { data: all, reload: reloadAll } = useApi<Project[]>(projectId ? '/api/projects' : null)
  const main = all?.find((x) => String(x.id) === projectId)
  const reload = () => { reloadOwn(); reloadAll() }
  const { data: prof } = useApi<{ targets: string[] }>(projectId ? `/api/projects/${projectId}/profile` : null)
  const targets = prof?.targets ?? []
  const [token, setToken] = useState('')
  const [saved, setSaved] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  if (!s) return <Pending error={sErr} />

  const saveGlobal = async (body: Partial<Settings> & { github_token?: string }) => {
    try {
      setData(await api.put<Settings>('/api/settings', body))
      setSaved('Saved.')
      setToken('')
    } catch (e) {
      setError((e as Error).message)
    }
  }
  const patch = async (body: Record<string, string>) => {
    await api.patch(`/api/projects/${projectId}`, body)
    reload()
    setSaved('Project settings saved.')
  }
  const remove = async () => {
    if (!p || !window.confirm(`Remove ${p.name} from Eltmo? Files on disk and in git are kept.`)) return
    await api.del(`/api/projects/${p.id}`)
    navigate('/')
  }

  return (
    <>
      <div className="page-head"><div><h1>Settings</h1><div className="sub">{projectId ? 'Project options and your Git identity.' : 'Settings of this Eltmo, for all projects.'}</div></div></div>
      <ErrorBox error={error} />
      {saved && <div className="notice" style={{ marginBottom: 12 }}>{saved}</div>}
      <div className="grid g2">
        {(!me.auth_enabled || admin) && <PublicUrlPanel />}
        {(admin || projectAdmin) && <GithubAccess projectId={projectId} admin={projectAdmin} serverAdmin={admin} />}
        {p && main && (
          <fieldset className="panel" disabled={!admin} style={{ margin: 0 }}>
            <h2>This project</h2>
            {!admin && <p className="hint">Only admins of this Eltmo can change these.</p>}
            <div className="field"><label>Display name</label><input defaultValue={p.name} onBlur={(e) => e.target.value !== p.name && patch({ name: e.target.value })} /></div>
            <div className="field">
              <label>Target</label>
              <select value={main.target ?? ''} onChange={(e) => patch({ target: e.target.value }).catch((err) => setError((err as Error).message))}>
                <option value="">Profile default</option>
                {targets.map((t) => <option key={t} value={t}>{t}</option>)}
                {main.target && !targets.includes(main.target) && <option value={main.target}>{main.target} (not in profile)</option>}
              </select>
              <div className="hint">Which target of the profile developer workspaces use, unless the Development environment has a connection. Environments and jobs have their own; see Connections for the full picture.</div>
            </div>
            <div className="field">
              <label>Profiles folder</label>
              <input defaultValue={main.profiles_dir ?? ''} placeholder="auto: project folder, then ~/.dbt" onBlur={(e) => e.target.value !== (main.profiles_dir ?? '') && patch({ profiles_dir: e.target.value })} />
            </div>
            <div className="field"><label>Location</label><div className="mono" style={{ fontSize: 12 }}>{p.main_path ?? p.path}</div></div>
            {developer && p.workspace && p.workspace !== 'main' && !p.workspace.startsWith('env:') && (
              <div className="field"><label>Your workspace</label><div className="mono" style={{ fontSize: 12 }}>{p.path}</div>
                <div className="row" style={{ marginTop: 6 }}>
                  <button className="ghost danger" onClick={async () => {
                    if (!window.confirm('Delete your workspace, including uncommitted changes and unpushed branches? A fresh copy of the main checkout is made next time.')) return
                    await api.post(`/api/projects/${p.id}/workspace/reset`)
                    navigate(`/p/${p.id}/overview`)
                  }}>Start over from main</button>
                </div>
              </div>
            )}
            {admin && (
              <>
                <h3 style={{ marginTop: 20, color: 'var(--bad)' }}>Danger zone</h3>
                <button className="danger" onClick={remove}>Remove project from Eltmo</button>
              </>
            )}
          </fieldset>
        )}
        {projectId && (admin || projectAdmin) && <ProjectAi projectId={projectId} />}
        {(!me.auth_enabled || admin) && <div className="panel">
          <h2>{me.auth_enabled ? 'Service account for jobs (all projects)' : 'Git and GitHub (all projects)'}</h2>
          {me.auth_enabled && <p className="hint">Scheduled jobs pull with this identity and token. People use their own GitHub account from their Account page.</p>}
          <div className="field"><label>{me.auth_enabled ? 'Name for commits' : 'Your name for commits'}</label><input defaultValue={s.git_author_name} onBlur={(e) => saveGlobal({ git_author_name: e.target.value })} /></div>
          <div className="field"><label>{me.auth_enabled ? 'Email for commits' : 'Your email for commits'}</label><input defaultValue={s.git_author_email} onBlur={(e) => saveGlobal({ git_author_email: e.target.value })} /></div>
          <div className="field">
            <label>GitHub token {s.has_github_token && <span className="badge b-ok">saved</span>}</label>
            <div className="row" style={{ flexWrap: 'nowrap' }}>
              <input type="password" style={{ flex: 1 }} placeholder={s.has_github_token ? 'Paste a new token to replace it' : 'github_pat_…'} value={token} onChange={(e) => setToken(e.target.value)} />
              <button disabled={!token} onClick={() => saveGlobal({ github_token: token })}>Save</button>
              {s.has_github_token && <button className="ghost danger" onClick={() => saveGlobal({ github_token: '' })}>Remove</button>}
            </div>
            <div className="hint">
              Needed to clone or push private repos over HTTPS and to open pull requests. Use a fine-grained token with
              Contents and Pull requests read/write. It's stored encrypted on this server.
            </div>
          </div>
        </div>}
        {!projectId && !me.auth_enabled && <TurnOnSignIn />}
        {!projectId && admin && <>
          <ServerSection id="email" />
          <ServerSection id="queries" />
          <ServerSection id="system" />
        </>}
      </div>
    </>
  )
}
