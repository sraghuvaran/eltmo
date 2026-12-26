import { useState } from 'react'
import { api } from '../api'
import { useSession } from './auth'
import Combobox from './Combobox'
import { ErrorBox, useApi } from './common'
import { opts, ownerOptions, usePickLists } from './pickLists'

const STATUSES = ['draft', 'active', 'deprecated']

export interface Override { kind: string; key: string; label: string; field: string; value: string; yaml_value: string | null; updated_by: string | null; updated_at: string }

/** A data steward changes a product's status and contacts in any environment: kept in the app, on top of the YAML. */
export function ProductStewardPanel({ projectId, name, initial, onSaved }: {
  projectId: string; name: string; onSaved: () => void
  initial: { status: string; owner?: string | null; steward?: string | null; team?: string | null; domain?: string | null }
}) {
  const base = `/api/projects/${projectId}`
  const picks = usePickLists(projectId)
  const [open, setOpen] = useState(false)
  const [f, setF] = useState({ status: initial.status, owner: initial.owner ?? '', steward: initial.steward ?? '', team: initial.team ?? '', domain: initial.domain ?? '' })
  const [err, setErr] = useState<string | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const save = async () => {
    setErr(null)
    try {
      const res = await api.put<{ changed: string[] }>(`${base}/metadata/product`, { name, ...f })
      setMsg(res.changed.length ? `Changed ${res.changed.join(', ')}.` : 'Nothing changed.')
      setOpen(false)
      onSaved()
    } catch (e) {
      setErr((e as Error).message)
    }
  }
  if (!open) return <div className="row" style={{ marginBottom: 12 }}><button onClick={() => setOpen(true)}>Edit status and contacts</button>{msg && <span className="sub">{msg}</span>}</div>
  return (
    <div className="panel" style={{ marginBottom: 16 }}>
      <h3>Status and contacts</h3>
      <p className="hint">Saved in the app on top of the product's YAML, and recorded in the audit log. No pull request needed, in any environment.</p>
      <div className="grid g3">
        <label>Status<select value={f.status} onChange={(e) => setF({ ...f, status: e.target.value })}>{STATUSES.map((s) => <option key={s}>{s}</option>)}</select></label>
        <label>Owner<Combobox freeText whole ariaLabel="Owner" value={f.owner} onChange={(v) => setF({ ...f, owner: v })} options={ownerOptions(picks)} placeholder="Pick a person or type an email" /></label>
        <label>Data steward<Combobox freeText whole ariaLabel="Data steward" value={f.steward} onChange={(v) => setF({ ...f, steward: v })} options={ownerOptions(picks)} placeholder="Who looks after this data" /></label>
        <label>Team<Combobox freeText whole ariaLabel="Team" value={f.team} onChange={(v) => setF({ ...f, team: v })} options={opts(picks?.teams)} placeholder="Pick or type a team" /></label>
        <label>Domain<Combobox freeText whole ariaLabel="Domain" value={f.domain} onChange={(v) => setF({ ...f, domain: v })} options={opts(picks?.domains)} placeholder="Pick or type a domain" /></label>
      </div>
      <ErrorBox error={err} />
      <div className="row" style={{ marginTop: 12 }}><button className="primary" onClick={save}>Save</button><button className="ghost" onClick={() => setOpen(false)}>Cancel</button></div>
    </div>
  )
}

/** Everything set in the app that overrides the YAML, with a way back; and (for admins) which domains or teams each steward looks after. */
export function StewardshipPanel({ projectId }: { projectId: string }) {
  const base = `/api/projects/${projectId}`
  const { can, canProject } = useSession()
  const { data: over, reload } = useApi<Override[]>(can('viewer') ? `${base}/metadata/overrides` : null)
  const { data: st, reload: reloadSt } = useApi<{ assignments: Record<string, { domains: string[]; teams: string[] }>; stewards: { username: string; name: string }[] }>(can('viewer') ? `${base}/stewards` : null)
  const picks = usePickLists(projectId)
  const [err, setErr] = useState<string | null>(null)
  const admin = canProject('admin')
  const revert = async (o: Override) => {
    try { await api.post(`${base}/metadata/clear`, { kind: o.kind, key: o.key, field: o.field }); reload() } catch (e) { setErr((e as Error).message) }
  }
  const saveScope = async (username: string, scope: { domains: string[]; teams: string[] }) => {
    try { await api.put(`${base}/stewards`, { ...(st?.assignments ?? {}), [username]: scope }); reloadSt() } catch (e) { setErr((e as Error).message) }
  }
  return (
    <div className="panel" style={{ marginBottom: 16 }}>
      <h2>Data stewards</h2>
      <p className="hint">Stewards change owners, certification, PII tags, product status and the glossary in any environment, Production included, without a pull request and without access to code. What they set is kept in the app on top of the YAML and recorded in the audit log. Contracts, models and checks still go through a pull request.</p>
      <ErrorBox error={err} />
      {!!st?.stewards.length && (
        <div className="table-wrap">
          <table>
            <thead><tr><th>Steward</th><th>Domains</th><th>Teams</th></tr></thead>
            <tbody>
              {st.stewards.map((s) => {
                const scope = st.assignments[s.username] ?? { domains: [], teams: [] }
                return (
                  <tr key={s.username}>
                    <td>{s.name}</td>
                    <td><Combobox multiple ariaLabel={`Domains of ${s.username}`} value={scope.domains} disabled={!admin} onChange={(v) => saveScope(s.username, { ...scope, domains: v })} options={opts(picks?.domains)} placeholder="All domains" /></td>
                    <td><Combobox multiple ariaLabel={`Teams of ${s.username}`} value={scope.teams} disabled={!admin} onChange={(v) => saveScope(s.username, { ...scope, teams: v })} options={opts(picks?.teams)} placeholder="All teams" /></td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
      {st && !st.stewards.length && <p className="sub">Nobody is a data steward yet. Give someone the steward role on the Access page.</p>}
      <h3 style={{ marginTop: 14 }}>Set in the app (overrides the YAML)</h3>
      {over && !over.length && <p className="sub">Nothing. Every governance field comes from the YAML.</p>}
      {!!over?.length && (
        <div className="table-wrap" style={{ maxHeight: 280 }}>
          <table>
            <thead><tr><th>What</th><th>Field</th><th>Now</th><th>YAML says</th><th>Set by</th><th /></tr></thead>
            <tbody>
              {over.map((o) => (
                <tr key={o.kind + o.key + o.field}>
                  <td>{o.label}</td><td>{o.kind === 'column' ? 'sensitivity' : o.field.replace('_', ' ')}</td><td><b>{o.value || 'none'}</b></td>
                  <td>{o.yaml_value || <span className="sub">nothing</span>}</td>
                  <td>{o.updated_by ?? ''}<div className="hint">{new Date(o.updated_at).toLocaleString()}</div></td>
                  <td>{can('steward') && <button className="ghost" onClick={() => revert(o)}>Revert</button>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
