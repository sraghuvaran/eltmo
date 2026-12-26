import { useState } from 'react'
import { api } from '../api'
import { useSession } from '../components/auth'
import { Empty, ErrorBox, fmtTime, useApi, Loading } from '../components/common'
import Icon from '../components/Icon'
import { ActionBar } from '../components/ui'
import UpgradePanel from '../components/UpgradePanel'

interface Tool { name: string; kind: 'dbt' | 'dlt'; installed: string | null; latest: string | null; outdated: boolean }
interface Pkg { name: string; line: string; spec: string; pinned: string | null; latest: string | null; outdated: boolean }
interface Hist { index: number; at: string; by: string | null; lines: number }
interface Pins { file: string; path: string; pinned: boolean; checkout: boolean; branch: string | null; dbt: string | null; built?: boolean }
interface Env { id: number; pins: Pins; project: string; name: string; kind: string; dlt_spec: string | null; dlt_pinned: string | null; packages: Pkg[]; history: Hist[] }
interface Versions { tools: Tool[]; environments: Env[]; latest_known: boolean }
interface HubPkg { name: string; range: string | string[] | null; installed: string | null; latest: string | null; outdated: boolean }

export default function VersionsPage() {
  const { me, can } = useSession()
  const ok = can('admin') && me.auth_enabled
  const { data, reload, error } = useApi<Versions>(ok ? '/api/versions' : null)
  const [err, setErr] = useState<string | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  if (!me.auth_enabled) return <Empty>Sign-in is turned off on this server.</Empty>
  if (!ok) return <Empty>Only admins can manage versions.</Empty>

  const act = async (key: string, fn: () => Promise<unknown>, done: string) => {
    setErr(null); setMsg(null); setBusy(key)
    try { await fn(); setMsg(done); reload() } catch (e) { setErr((e as Error).message) } finally { setBusy(null) }
  }
  const pin = (env: Env, name: string, version: string | null) =>
    act(`${env.id}:${name}`, () => api.put(`/api/versions/environments/${env.id}/pin/${name}`, { version }),
      version ? `Pinned ${name}==${version} in ${env.name}. Use Install on the Environments page to build it now; otherwise the next run does.` : `Removed the ${name} pin in ${env.name}.`)
  const dlt = data?.tools.find((t) => t.name === 'dlt')

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Versions and upgrades</h1>
          <div className="sub">What is installed, what is newer, and one click to move an environment. Changes are recorded in the audit log.</div>
        </div>
        <ActionBar><button onClick={reload}><Icon name="refresh" size={14} /> Check again</button></ActionBar>
      </div>
      <ErrorBox error={error || err} />
      {!data && !error && <Loading />}
      {msg && <div className="notice" style={{ marginBottom: 12 }}>{msg}</div>}
      {data && !data.latest_known && <div className="notice" style={{ marginBottom: 12 }}>PyPI cannot be reached from the server, so newer versions are not shown. Installed versions are.</div>}

      <UpgradePanel />

      <div className="panel" style={{ padding: 0, marginBottom: 16 }}>
        <h3 style={{ padding: '12px 14px 0' }}>dbt and dlt in this install</h3>
        <table>
          <thead><tr><th>Tool</th><th>Installed</th><th>Latest</th><th /></tr></thead>
          <tbody>
            {data?.tools.map((t) => (
              <tr key={t.name}>
                <td className="mono">{t.name}</td><td className="mono">{t.installed ?? '–'}</td>
                <td className="mono">{t.latest ?? '–'} {t.outdated && <span className="badge warn">update available</span>}</td>
                <td className="sub">{t.kind === 'dbt' ? 'Part of the image' : 'Default for environments without a pin'}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="hint" style={{ padding: '0 14px 12px' }}>
          The image's dbt is the default. An environment can run another version by pinning it in the repo (below), so a version bump
          travels with the code fixes it needs.
        </p>
      </div>

      <h3>Versions by environment</h3>
      <p className="hint">Pins live in <span className="mono">.eltmo/versions.txt</span> in the dbt repo (<span className="mono">.datakiln/</span> in repos from before the rename), one file per branch. Upgrade Development first, fix anything that breaks, commit, and the bump reaches Staging and Production when their branches are merged, together with the fixes. Nothing here changes Staging or Production directly.</p>
      <div className="panel" style={{ padding: 0, marginBottom: 12 }}>
        <table>
          <thead><tr><th>Environment</th><th>Branch</th><th>dbt Core</th><th>Pinned in repo</th></tr></thead>
          <tbody>
            {data?.environments.map((e) => (
              <tr key={e.id}>
                <td>{e.project} · {e.name}</td><td className="mono">{e.pins.branch ?? '–'}</td>
                <td className="mono">{e.pins.dbt ?? '–'} {!e.pins.pinned && <span className="sub">(image default)</span>}{e.pins.pinned && e.pins.built === false && <span className="sub">(installs on next run)</span>}</td>
                <td className="mono">{e.pins.file.trim() ? e.pins.file.trim().split('\n').join(', ') : e.pins.checkout ? 'none' : 'checkout not created yet'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {data?.environments.filter((e) => e.kind === 'development').map((env) => <PinEditor key={env.id} env={env} dbt={data.tools.find((t) => t.name === 'dbt-core')} act={act} />)}

      <h3>dlt and Python packages by environment</h3>
      {data?.environments.length === 0 && <Empty>No environments yet.</Empty>}
      {data?.environments.map((env) => (
        <div className="panel" key={env.id} style={{ marginBottom: 12 }}>
          <div className="spread">
            <div><b>{env.project}</b> · {env.name} <span className="sub">({env.kind})</span></div>
            <div className="row">
              <span className="sub">dlt: <span className="mono">{env.dlt_pinned ? `pinned ${env.dlt_pinned}` : env.dlt_spec ? env.dlt_spec : `default ${dlt?.installed ?? '?'}`}</span></span>
              {dlt?.latest && env.dlt_pinned !== dlt.latest && (
                <button disabled={busy === `${env.id}:dlt`} onClick={() => pin(env, 'dlt', dlt.latest)}>Pin dlt {dlt.latest}</button>
              )}
              {dlt?.installed && env.dlt_pinned !== dlt.installed && (
                <button className="ghost" disabled={busy === `${env.id}:dlt`} onClick={() => pin(env, 'dlt', dlt.installed)}>Pin to installed {dlt.installed}</button>
              )}
              {env.dlt_spec && <button className="ghost" onClick={() => pin(env, 'dlt', null)}>Use default</button>}
            </div>
          </div>
          {env.packages.length > 0 && (
            <table style={{ marginTop: 8 }}>
              <thead><tr><th>Package</th><th>Requirement</th><th>Latest</th><th /></tr></thead>
              <tbody>
                {env.packages.map((p) => (
                  <tr key={p.name}>
                    <td className="mono">{p.name}</td><td className="mono">{p.spec || 'any'}</td>
                    <td className="mono">{p.latest ?? '–'}</td>
                    <td className="row">
                      {p.latest && p.pinned !== p.latest && p.pinned && <button disabled={busy === `${env.id}:${p.name}`} onClick={() => pin(env, p.name, p.latest)}>Upgrade</button>}
                      <button className="ghost" onClick={() => pin(env, p.name, null)}>Remove</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {env.history.length > 0 && (
            <details style={{ marginTop: 8 }}>
              <summary className="sub">Roll back ({env.history.length} earlier version{env.history.length === 1 ? '' : 's'})</summary>
              {env.history.map((h) => (
                <div key={h.index} className="spread" style={{ padding: '6px 0' }}>
                  <span className="sub">{fmtTime(h.at)}{h.by ? ` · by ${h.by}` : ''} · {h.lines} package{h.lines === 1 ? '' : 's'}</span>
                  <button onClick={() => act(`${env.id}:rb`, () => api.post(`/api/versions/environments/${env.id}/rollback`, { index: h.index }), `Restored the earlier list in ${env.name}.`)}>Restore</button>
                </div>
              ))}
            </details>
          )}
        </div>
      ))}

      <h3>dbt packages (packages.yml)</h3>
      <p className="hint">Elementary, dbt-expectations and the rest. Each environment shows the packages.yml of its own branch. Upgrade in Development, run <span className="mono">dbt deps</span>, fix anything that breaks, commit; Staging and Production get the new versions when their branches are merged. Git is the rollback.</p>
      {data && <ProjectPackages envs={data.environments} act={act} />}
    </>
  )
}

function ProjectPackages({ envs, act }: { envs: Env[]; act: (k: string, f: () => Promise<unknown>, d: string) => Promise<void> }) {
  return <>{envs.map((e) => <EnvPackages key={e.id} env={e} act={act} />)}</>
}

function EnvPackages({ env, act }: { env: Env; act: (k: string, f: () => Promise<unknown>, d: string) => Promise<void> }) {
  const { data, reload } = useApi<{ packages: HubPkg[]; checkout: boolean }>(`/api/versions/environments/${env.id}/dbt-packages`)
  const dev = env.kind === 'development'
  if (!data) return null
  return (
    <div className="panel" style={{ marginBottom: 12, padding: 0 }}>
      <h3 style={{ padding: '12px 14px 0' }}>{env.project} · {env.name} <span className="sub">{env.pins.branch ?? ''}</span></h3>
      {!data.checkout && <p className="hint" style={{ padding: '0 14px 12px' }}>This environment has no checkout yet. It appears after its first deploy or run.</p>}
      {data.checkout && data.packages.length === 0 && <p className="hint" style={{ padding: '0 14px 12px' }}>No dbt Hub packages in this branch's packages.yml.</p>}
      {data.packages.length > 0 && (
        <table>
          <thead><tr><th>Package</th><th>Range</th><th>Installed</th><th>Latest</th><th /></tr></thead>
          <tbody>
            {data.packages.map((p) => (
              <tr key={p.name}>
                <td className="mono">{p.name}</td>
                <td className="mono">{Array.isArray(p.range) ? p.range.join(', ') : p.range}</td>
                <td className="mono">{p.installed ?? '–'}</td>
                <td className="mono">{p.latest ?? '–'} {p.outdated && <span className="badge warn">update available</span>}</td>
                <td>{dev && p.latest && <button onClick={async () => { await act(`pk:${env.id}:${p.name}`, () => api.post(`/api/versions/environments/${env.id}/dbt-packages`, { package: p.name }), `Moved ${p.name} to ${p.latest} in packages.yml in your Development workspace. Run dbt deps, fix anything that breaks, then commit and promote.`); reload() }}>Upgrade to {p.latest}</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  )
}

function PinEditor({ env, dbt, act }: { env: Env; dbt?: Tool; act: (k: string, f: () => Promise<unknown>, d: string) => Promise<void> }) {
  const [text, setText] = useState(env.pins.file)
  const dirty = text !== env.pins.file
  return (
    <div className="panel" style={{ marginBottom: 12 }}>
      <div><b>Upgrade in Development</b> <span className="sub">({env.project} · {env.name})</span></div>
      <p className="hint">One requirement per line, for example <span className="mono">dbt-core==1.12.8</span>, <span className="mono">dbt-postgres==1.10.0</span> or <span className="mono">dlt==1.5.0</span>. Save, run your project, fix what breaks, then commit and promote on the Git and Deploy pages. {dbt?.latest && <>Latest dbt-core: <span className="mono">{dbt.latest}</span>.</>}</p>
      <textarea className="mono" rows={4} style={{ width: '100%' }} value={text} onChange={(e) => setText(e.target.value)} placeholder="dbt-core==1.12.8" />
      <div className="row" style={{ marginTop: 8 }}>
        <button disabled={!dirty} onClick={() => act(`${env.id}:file`, () => api.put(`/api/versions/environments/${env.id}/pin-file`, { text }), `Saved ${env.pins.path} in your Development workspace. The next run installs these versions; commit it to promote.`)}>Save pins</button>
        {dbt?.latest && <button className="ghost" onClick={() => setText((t) => t.split('\n').filter((l) => !/^dbt-core\b/i.test(l.trim())).concat(`dbt-core==${dbt.latest}`).filter(Boolean).join('\n'))}>Use latest dbt-core</button>}
      </div>
    </div>
  )
}

