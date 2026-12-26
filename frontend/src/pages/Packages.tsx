import { useEffect, useState } from 'react'
import { Link, useOutletContext, useParams } from 'react-router-dom'
import { api, type Project } from '../api'
import { useSession } from '../components/auth'
import { ErrorBox, useApi, Loading } from '../components/common'
import Icon from '../components/Icon'
import { ActionBar } from '../components/ui'

interface Pkg { kind: 'hub' | 'git' | 'local' | 'other'; name: string; version: string | string[] | null; subdirectory?: string | null; installed?: string | null }
interface PackagesInfo { file: string; exists: boolean; packages: Pkg[]; installed_folders: string[]; lock: boolean }
interface Hit { package: string; latest?: string; description?: string; version?: string[] | null }

const vtext = (v: Pkg['version']) => (Array.isArray(v) ? v.join(', ') : v ?? '')

export default function Packages() {
  const { projectId } = useParams()
  const base = `/api/projects/${projectId}`
  const { can } = useSession()
  const { project } = useOutletContext<{ project?: Project }>()
  const canEdit = can('developer') && !project?.read_only
  const { data, reload, error } = useApi<PackagesInfo>(`${base}/packages`)
  const [rows, setRows] = useState<Pkg[]>([])
  const [dirty, setDirty] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const [q, setQ] = useState('')
  const [hits, setHits] = useState<{ source: string; results: Hit[]; note?: string } | null>(null)
  const [runId, setRunId] = useState<number | null>(null)

  useEffect(() => { if (data) { setRows(data.packages.map((p) => ({ ...p, version: vtext(p.version) }))); setDirty(false) } }, [data])
  useEffect(() => {
    const t = setTimeout(() => { api.get<{ source: string; results: Hit[]; note?: string }>(`/api/packages/search?q=${encodeURIComponent(q)}`).then(setHits).catch(() => setHits(null)) }, 250)
    return () => clearTimeout(t)
  }, [q])

  const edit = (i: number, patch: Partial<Pkg>) => { setRows((r) => r.map((x, j) => (j === i ? { ...x, ...patch } : x))); setDirty(true) }
  const add = (p: Pkg) => { setRows((r) => [...r.filter((x) => x.name !== p.name), p]); setDirty(true) }
  const save = async () => {
    setErr(null); setNote(null)
    try {
      await api.put(`${base}/packages`, { packages: rows.map((r) => ({ ...r, version: vtext(r.version) })) })
      setNote(`Saved ${data?.file ?? 'packages.yml'}. Install to download them (dbt deps), then commit the file and package-lock.yml.`)
      reload()
    } catch (e) { setErr((e as Error).message) }
  }
  const install = async () => {
    setErr(null)
    try {
      const r = await api.post<{ id: number }>(`${base}/runs`, { command: 'deps' })
      setRunId(r.id)
    } catch (e) { setErr((e as Error).message) }
  }

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Packages</h1>
          <div className="sub">The dbt packages this project uses, from <span className="mono">{data?.file ?? 'packages.yml'}</span>. Changes are made in your workspace; commit them in Git.</div>
          <div className="hint">Shown for <b>{project?.environment?.name ?? 'your workspace'}</b>: packages are per environment, so use the Environment picker in the top bar to see another.</div>
        </div>
        {canEdit && (
          <ActionBar>
            <button disabled={!dirty} className="primary" onClick={save}>Save</button>
            <button disabled={dirty} onClick={install} title="Runs dbt deps"><Icon name="download" /> Install</button>
          </ActionBar>
        )}
      </div>
      <ErrorBox error={error || err} />
      {!data && !error && <Loading />}
      {note && <div className="notice" style={{ marginBottom: 12 }}>{note}</div>}
      {runId && <div className="notice" style={{ marginBottom: 12 }}>Installing. <Link to={`/p/${projectId}/runs/${runId}`}>Follow dbt deps (run #{runId})</Link>. dbt Hub must be reachable from the server.</div>}

      <div className="grid" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 460px), 1fr))' }}>
        <div className="panel" style={{ padding: 0, overflowX: 'auto' }}>
          <table style={{ minWidth: 520 }}>
            <thead><tr><th style={{ whiteSpace: 'nowrap' }}>Package</th><th>Kind</th><th style={{ whiteSpace: 'nowrap' }}>Version or revision</th><th>Installed</th><th /></tr></thead>
            <tbody>
              {rows.length === 0 && <tr><td colSpan={5} className="sub">No packages yet. Add one from the right.</td></tr>}
              {rows.map((p, i) => (
                <tr key={i}>
                  <td><input className="mono" style={{ width: '100%', minWidth: 140 }} value={p.name} disabled={!canEdit} onChange={(e) => edit(i, { name: e.target.value })} /></td>
                  <td>
                    <select value={p.kind} disabled={!canEdit} onChange={(e) => edit(i, { kind: e.target.value as Pkg['kind'] })}>
                      <option value="hub">dbt Hub</option><option value="git">git</option><option value="local">local</option>
                    </select>
                  </td>
                  <td><input className="mono" style={{ width: '100%', minWidth: 120 }} value={vtext(p.version)} disabled={!canEdit || p.kind === 'local'} placeholder={p.kind === 'git' ? 'tag or branch' : '>=1.0.0, <2.0.0'} onChange={(e) => edit(i, { version: e.target.value })} /></td>
                  <td className="mono sub" style={{ whiteSpace: 'nowrap' }}>{p.installed ?? '–'}</td>
                  <td>{canEdit && <button className="ghost" onClick={() => { setRows((r) => r.filter((_, j) => j !== i)); setDirty(true) }}>✕</button>}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {canEdit && <div style={{ padding: 12 }}><button onClick={() => add({ kind: 'git', name: 'https://github.com/', version: 'main' })}><Icon name="plus" size={14} /> Git package</button></div>}
          {data && data.installed_folders.length > 0 && <p className="hint" style={{ padding: '0 14px 12px' }}>In dbt_packages: {data.installed_folders.join(', ')}</p>}
        </div>
        <div className="panel">
          <h3>Find a package</h3>
          <input style={{ width: '100%' }} placeholder="Search dbt Hub, e.g. utils" value={q} onChange={(e) => setQ(e.target.value)} />
          {hits?.note && <p className="hint">{hits.note}</p>}
          <div style={{ marginTop: 8 }}>
            {hits?.results.map((h) => (
              <div key={h.package} className="spread" style={{ padding: '8px 0', borderBottom: '1px solid var(--line)' }}>
                <div style={{ minWidth: 0 }}>
                  <div className="mono ellipsis">{h.package}</div>
                  <div className="hint">{h.description}{h.latest ? ` · latest ${h.latest}` : ''}</div>
                </div>
                {canEdit && <button disabled={rows.some((r) => r.name === h.package)} onClick={() => add({ kind: 'hub', name: h.package, version: h.version?.join(', ') ?? '' })}>Add</button>}
              </div>
            ))}
          </div>
        </div>
      </div>
    </>
  )
}
