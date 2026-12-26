import { useState } from 'react'
import { api } from '../api'
import { ErrorBox, useApi } from './common'

interface DeployKey { configured: boolean; public_key: string | null; fingerprint: string | null; settings_url: string }
interface Access {
  repo: string | null
  app: { configured: boolean; slug?: string; install_url?: string; html_url?: string; owner?: string }
  deploy_key: DeployKey | null
  app_installed: boolean | null
}

/** How Eltmo reaches GitHub: one deploy key per repository for git, one GitHub App for pull requests. */
export function GithubAccess({ projectId, admin, serverAdmin = admin }: { projectId?: string; admin: boolean; serverAdmin?: boolean }) {
  const { data, error, reload } = useApi<Access>(projectId ? `/api/projects/${projectId}/github-access` : '/api/github-access')
  const [org, setOrg] = useState('')
  const [msg, setMsg] = useState<string | null>(() => {
    const q = new URLSearchParams(window.location.search)
    return q.get('github_app_error') ? `GitHub setup did not finish: ${q.get('github_app_error')}`
      : q.get('github_app') === 'installed' ? 'GitHub App installed.' : null
  })
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  if (!data) return <div className="panel"><h2>Connect GitHub</h2><ErrorBox error={error} /></div>

  const run = async (fn: () => Promise<string | void>) => {
    setBusy(true); setErr(null); setMsg(null)
    try { const m = await fn(); if (m) setMsg(m); reload() } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const connectApp = () => run(async () => {
    const r = await api.post<{ post_url: string; manifest: unknown }>('/api/github-app/manifest', { org: org.trim() || null })
    const form = document.createElement('form')
    form.method = 'post'; form.action = r.post_url
    const input = document.createElement('input')
    input.type = 'hidden'; input.name = 'manifest'; input.value = JSON.stringify(r.manifest)
    form.appendChild(input); document.body.appendChild(form); form.submit()
  })
  const dk = data.deploy_key

  return (
    <div className="panel" style={{ margin: 0 }}>
      <h2>Connect GitHub</h2>
      <p className="hint">Nobody needs a personal GitHub token. Git push and pull use a deploy key for the repository, and pull requests use a GitHub App that your admin creates here in two clicks.</p>
      <ErrorBox error={err} />
      {msg && <div className="notice" style={{ marginBottom: 12 }}>{msg}</div>}
      <fieldset disabled={!admin || busy} style={{ border: 0, padding: 0, margin: 0 }}>
        <h3>GitHub App (pull requests, merging, checks) {data.app.configured && <span className="badge b-ok">connected</span>}</h3>
        {!data.app.configured && !serverAdmin ? (
          <p className="hint">Not connected yet. An admin of this Eltmo connects it, for all projects.</p>
        ) : !data.app.configured ? (
          <>
            <div className="field"><label>GitHub organization (leave empty for your own account)</label>
              <input value={org} onChange={(e) => setOrg(e.target.value)} placeholder="my-company" /></div>
            <button className="primary" onClick={connectApp}>Connect GitHub App</button>
            <div className="hint">GitHub asks you to confirm the App, then to pick the repositories it may use. Eltmo keeps the App's key encrypted on this server.</div>
          </>
        ) : (
          <>
            <p className="hint">App <b>{data.app.slug}</b>. Approving a pull request still happens on GitHub, from the reviewer's own account.</p>
            <div className="row">
              <a className="button" href={data.app.install_url} target="_blank" rel="noreferrer">Add repositories</a>
              {serverAdmin && <button className="ghost danger" onClick={() => window.confirm('Disconnect the GitHub App from Eltmo? It stays on GitHub until you delete it there.') && run(async () => { await api.del('/api/github-app'); return 'GitHub App disconnected.' })}>Disconnect</button>}
            </div>
            {data.repo && data.app_installed === false && <p className="hint">The App is not installed on {data.repo} yet. Use “Add repositories”.</p>}
            {data.repo && data.app_installed && <p className="hint">Installed on {data.repo}.</p>}
          </>
        )}
        {data.repo && dk && (
          <>
            <h3 style={{ marginTop: 18 }}>Deploy key for {data.repo} (git push and pull) {dk.configured && <span className="badge b-ok">created</span>}</h3>
            {!dk.configured ? (
              <button onClick={() => run(async () => { await api.post(`/api/projects/${projectId}/deploy-key`, {}); return 'Key created. Add it on GitHub, then test.' })}>Create deploy key</button>
            ) : (
              <>
                <p className="hint">Add this public key on GitHub under the repository's Settings, Deploy keys, and tick “Allow write access”.</p>
                <textarea readOnly rows={3} style={{ width: '100%', fontFamily: 'monospace', fontSize: 12 }} value={dk.public_key ?? ''} onFocus={(e) => e.target.select()} />
                <div className="hint">Fingerprint {dk.fingerprint}</div>
                <div className="row">
                  <a className="button" href={dk.settings_url} target="_blank" rel="noreferrer">Open GitHub deploy keys</a>
                  <button onClick={() => run(async () => { const r = await api.post<{ method: string }>(`/api/projects/${projectId}/github-access/test`, {}); return `Connected to GitHub using the ${r.method}.` })}>Test connection</button>
                  <button onClick={() => window.confirm('Make a new key? The old one stops working, so add the new one on GitHub right after.') && run(async () => { await api.post(`/api/projects/${projectId}/deploy-key?replace=true`, {}); return 'New key created. Replace it on GitHub.' })}>Replace</button>
                  <button className="ghost danger" onClick={() => window.confirm('Remove the deploy key from Eltmo?') && run(async () => { await api.del(`/api/projects/${projectId}/deploy-key`); return 'Deploy key removed.' })}>Remove</button>
                </div>
              </>
            )}
          </>
        )}
        {!admin && <p className="hint">Only admins can change this.</p>}
      </fieldset>
    </div>
  )
}
