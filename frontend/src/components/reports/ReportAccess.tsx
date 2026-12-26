import { useState } from 'react'
import { api } from '../../api'
import Combobox, { type ComboOption } from '../Combobox'
import { ErrorBox, useApi } from '../common'

export interface Target { kind: 'page' | 'folder' | 'project'; path: string; title: string }
export interface Rule {
  kind: Target['kind']; path: string; inherit: boolean; viewers: string[]
  set_here: boolean; by: string | null; at: string | null; in_git: { inherit: boolean; viewers: string[] } | null
}
export interface AccessInfo {
  problem: string | null; warnings: string[]; can_set: boolean
  audience: Record<string, string[]>; folders: Record<string, string[]>; why: Record<string, { kind: Target['kind']; path: string }[]>; rules: Rule[]
}
export interface Folder { path: string; title: string }
export interface Page { slug: string; path: string; title: string }

const EVERYONE = '$org'

/** "Everyone", or the teams and people the rules name. */
export function audienceText(names: string[] | undefined) {
  if (!names || names.includes(EVERYONE)) return 'everyone who can open Reports'
  return names.length ? names.join(', ') : 'developers and admins only'
}
const parentOf = (path: string) => path.split('/').slice(0, -1).join('/')
export const ruleOf = (access: AccessInfo, t: Pick<Target, 'kind' | 'path'>) => access.rules.find((r) => r.kind === t.kind && r.path === t.path.toLowerCase())
function above(access: AccessInfo, t: Target): string[] | undefined {
  const parent = parentOf(t.path)
  return parent ? access.folders[parent] ?? ruleOf(access, { kind: 'project', path: '' })?.viewers : ruleOf(access, { kind: 'project', path: '' })?.viewers
}

type Mode = 'same' | 'only' | 'also'

/** Who may open a report, a folder or everything. In Development it is a change to reports/access.yaml, reviewed like
 *  any other; in another environment an admin's choice counts at once. */
export default function ReportAccess({ projectId, target, access, environment, development, onDone }: {
  projectId: string; target: Target; access: AccessInfo; environment: string; development: boolean; onDone: (saved: boolean) => void
}) {
  const url = `/api/projects/${projectId}/reports/access`
  const { data: choices, error: loadError } = useApi<ComboOption[]>(url)
  const rule = ruleOf(access, target)
  const all = target.kind === 'project'
  const [mode, setMode] = useState<Mode>(all ? (!rule || rule.viewers.includes(EVERYONE) ? 'same' : 'only') : !rule || (rule.inherit && !rule.viewers.length) ? 'same' : rule.inherit ? 'also' : 'only')
  const [viewers, setViewers] = useState<string[]>(rule?.viewers.filter((v) => v !== EVERYONE) ?? [])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const may = development || access.can_set
  const send = async (value: string[] | null, inherit = mode === 'also') => {
    setBusy(true); setError(null)
    try { await api.put(development ? url : `${url}/now`, { report: target.path, kind: target.kind, viewers: value, inherit }); onDone(true) }
    catch (e) { setError((e as Error).message); setBusy(false) }
  }
  const save = () => {
    if (all) return send(mode === 'same' ? [EVERYONE] : viewers)
    // Following what is above: in Development the rule goes; elsewhere it must also stand in for a rule in git
    if (mode === 'same') return !development && ruleInGit ? send([], true) : send(null)
    return send(viewers)
  }
  const ruleInGit = rule && (rule.set_here ? rule.in_git : rule)
  const upper = audienceText(above(access, target))
  const known = new Set(choices?.map((c) => c.value))
  const choice = (value: Mode, label: React.ReactNode) => <label className="cb-check"><input type="radio" name="audience" disabled={!may} checked={mode === value} onChange={() => setMode(value)} /> <span>{label}</span></label>
  const parent = target.path.includes('/') ? 'the folder it is in' : 'all reports'
  return (
    <div className="panel" role="region" aria-label="Share" style={{ marginBottom: 12 }}>
      <b>{all ? 'Who can see reports' : `Who can see ${target.title}`}</b>{target.kind === 'folder' && <span className="sub"> and everything in this folder</span>}
      <ErrorBox error={loadError || error} />
      <div className="field" style={{ marginTop: 10 }}>
        {all ? choice('same', 'Everyone who can open Reports') : choice('same', <>The same as {parent} <span className="sub">({upper})</span></>)}
        {choice('only', 'Only these teams and people')}
        {!all && !above(access, target)?.includes(EVERYONE) && access.rules.length > 0 && choice('also', <>These as well as those of {parent}</>)}
        {mode !== 'same' && <div style={{ marginTop: 6 }}>{may ? <Combobox multiple ariaLabel="Teams and people" placeholder="Pick teams or people" value={viewers} onChange={setViewers}
          options={[...(choices ?? []), ...viewers.filter((v) => !known.has(v)).map((v) => ({ value: v, label: v }))]} /> : <span>{viewers.join(', ') || 'Nobody but developers and admins'}</span>}</div>}
      </div>
      {may && choices?.length === 0 && <p className="sub">There is no team yet, and no user has an email address. An admin adds them on the Users page.</p>}
      {rule?.set_here && <p className="sub">Set in {environment} by {rule.by || 'an admin'}{rule.at ? ` on ${rule.at.slice(0, 10)}` : ''}. In git: {rule.in_git ? (rule.in_git.viewers.includes(EVERYONE) ? 'everyone' : audienceText(rule.in_git.viewers) + (rule.in_git.inherit && !all ? ', and those above it' : '')) : 'nothing of its own'}.</p>}
      <p className="sub">{development ? <>Saved in <code>reports/access.yaml</code> on your branch. It applies in the other environments once it is merged there.</>
        : access.can_set ? <>This counts in {environment} right away, without a pull request, and is written to the audit log. The file in git does not change.</>
          : <>To change this, switch to Development, change it there and send it through a pull request. An admin of {environment} can change it here at once.</>} Developers and admins always see every report. This covers the report, not the tables behind it: those follow roles and masking.</p>
      <div className="row" style={{ flexWrap: 'wrap' }}>
        {may && <button className="primary" disabled={busy || !choices} onClick={save}>{busy ? 'Saving…' : development ? 'Save' : `Change it in ${environment} now`}</button>}
        {may && rule?.set_here && <button disabled={busy} onClick={() => send(null)}>Go back to the version in git</button>}
        <button onClick={() => onDone(false)}>{may ? 'Cancel' : 'Close'}</button>
      </div>
    </div>
  )
}

/** Every folder and report with who sees it and why, and what one person or team would find. */
export function AccessOverview({ projectId, pages, folders, access, environment, onShare, onClose }: {
  projectId: string; pages: Page[]; folders: Folder[]; access: AccessInfo; environment: string; onShare: (t: Target) => void; onClose: () => void
}) {
  const url = `/api/projects/${projectId}/reports/access`
  const { data: choices } = useApi<ComboOption[]>(url)
  const [who, setWho] = useState('')
  const [seen, setSeen] = useState<{ reports: string[]; note: string } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const look = async (value: string) => {
    setWho(value); setSeen(null); setError(null)
    if (!value) return
    try { setSeen(await api.get(`${url}/as?who=${encodeURIComponent(value)}`)) } catch (e) { setError((e as Error).message) }
  }
  const nameOf = (kind: Target['kind'], path: string) => kind === 'project' ? 'all reports' : kind === 'folder' ? `the folder ${folders.find((f) => f.path.toLowerCase() === path)?.title ?? path}` : 'the report itself'
  const reason = (levels: { kind: Target['kind']; path: string }[] | undefined) => {
    if (!levels?.length) return 'No rules: open to everyone'
    return levels.map((l) => { const r = ruleOf(access, l); return `Set on ${nameOf(l.kind, l.path)}${r?.set_here ? ` by ${r.by || 'an admin'}, here only` : ''}` }).join('; ')
  }
  const rows: React.ReactNode[] = []
  const row = (t: Target, depth: number, names: string[] | undefined, why: string) => rows.push(
    <tr key={t.kind + t.path}>
      <td style={{ paddingLeft: 8 + depth * 18 }}>{t.kind === 'page' ? t.title : <b>{t.title}</b>}</td>
      {who && <td>{t.kind !== 'page' || !seen ? '' : seen.reports.includes(t.path) ? <span className="badge b-ok">Sees it</span> : <span className="sub">Hidden</span>}</td>}
      <td>{audienceText(names)}</td>
      <td className="sub">{why}</td>
      <td><button className="link" aria-label={`Share ${t.title}`} onClick={() => onShare(t)}>Share</button></td>
    </tr>,
  )
  const walk = (parent: string, depth: number) => {
    for (const p of pages.filter((x) => parentOf(x.slug) === parent)) row({ kind: 'page', path: p.slug, title: p.title }, depth, access.audience[p.slug], reason(access.why[p.slug]))
    for (const f of folders.filter((x) => parentOf(x.path) === parent)) {
      const own = ruleOf(access, { kind: 'folder', path: f.path })
      row({ kind: 'folder', path: f.path, title: f.title }, depth, access.folders[f.path], own ? reason([{ kind: 'folder', path: own.path }]) : 'Same as above it')
      walk(f.path, depth + 1)
    }
  }
  row({ kind: 'project', path: '', title: 'All reports' }, 0, ruleOf(access, { kind: 'project', path: '' })?.viewers, access.rules.length ? reason([{ kind: 'project', path: '' }]) : 'No rules: open to everyone')
  walk('', 1)
  return (
    <div className="report-access">
      <div className="spread" style={{ marginBottom: 10 }}><b>Who sees what in {environment}</b><button onClick={onClose}>Close</button></div>
      <div className="field" style={{ maxWidth: 380 }}><label>View as a person or team</label>
        <div className="row"><Combobox ariaLabel="View as a person or team" style={{ flex: 1 }} placeholder="Pick someone" value={who} onChange={look} options={choices ?? []} />{who && <button className="icon" aria-label="Stop viewing as someone else" onClick={() => look('')}>✕</button>}</div></div>
      <ErrorBox error={error} />
      {seen && <div className="notice" style={{ marginBottom: 10 }}>{seen.note}</div>}
      <div style={{ overflowX: 'auto' }}><table><thead><tr><th>Report</th>{who && <th>This person or team</th>}<th>Seen by</th><th>Why</th><th /></tr></thead><tbody>{rows}</tbody></table></div>
      <p className="sub">Developers and admins see every report.</p>
    </div>
  )
}
