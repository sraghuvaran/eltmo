import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api, qs, type Column, type LabelSetting, type NodeLabels } from '../api'
import { ErrorBox, useApi } from './common'
import Combobox from './Combobox'
import { opts, ownerOptions, usePickLists } from './pickLists'

const LEVELS = ['', 'public', 'internal', 'confidential', 'restricted', 'pii']

interface Props {
  base: string
  uid: string
  name: string
  columns: Column[]
  initial: { owner?: string | null; steward?: string | null; team?: string | null; domain?: string | null; certification?: string | null; deprecation_date?: string | null }
  canCertify: boolean
  /** 'app': a steward's change, kept in the app on top of the YAML (works in Production, no pull request). 'yaml': written into the model's file. */
  mode?: 'yaml' | 'app'
  /** Seeds and snapshots have no certification here, only models do. */
  isModel?: boolean
  /** A source table: its owner, team, domain and column sensitivity, but no tags, group, access or status. */
  isSource?: boolean
  gaps: string[]
  onSaved: (file: string) => void
  onCancel: () => void
}

const ACCESS_HELP: Record<string, string> = {
  private: 'Private: only models of the same group may read it',
  protected: 'Protected: any model of this project may read it (dbt\'s default)',
  public: 'Public: meant for others to build on',
}

/** Edit what describes a model: status, tags, group, access, owner, team, domain and column sensitivity. In Development
 *  it is saved into the YAML file. In 'app' mode only the governance fields can change; tags, group and access are code. */
export default function GovernanceEditor({ base, uid, name, columns, initial, canCertify, gaps, mode = 'yaml', isModel = true, isSource = false, onSaved, onCancel }: Props) {
  const [owner, setOwner] = useState(initial.owner ?? '')
  const [steward, setSteward] = useState(initial.steward ?? '')
  const [team, setTeam] = useState(initial.team ?? '')
  const [domain, setDomain] = useState(initial.domain ?? '')
  const [cert, setCert] = useState(initial.certification ?? 'draft')
  const [until, setUntil] = useState(initial.deprecation_date ?? '')
  const [levels, setLevels] = useState<Record<string, string>>(Object.fromEntries(columns.map((c) => [c.name, c.sensitivity ?? ''])))
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const projectId = base.split('/')[3]
  const picks = usePickLists(projectId)
  const { data: labels, error: labelsErr } = useApi<NodeLabels>(mode === 'yaml' && !isSource ? `${base}/catalog/node/labels${qs({ uid })}` : null)
  // null until the person changes it: then only what changed is sent
  const [tags, setTags] = useState<string[] | null>(null)
  const [group, setGroup] = useState<string | null>(null)
  const [access, setAccess] = useState<string | null>(null)
  const mine = labels?.tags.filter((t) => t.from === 'yaml').map((t) => t.name) ?? []
  const elsewhere = labels?.tags.filter((t) => t.from !== 'yaml') ?? []
  const inYaml = (s?: LabelSetting | null) => (s?.from === 'yaml' ? s.value ?? '' : '')
  const sqlLink = labels?.sql_file && <Link to={`/p/${projectId}/develop${qs({ file: labels.sql_file })}`}>SQL file</Link>

  // an owner typed in this same edit counts, so the warning matches what the server will check
  const liveGaps = gaps.filter((g) => !(g === 'has no owner' && owner.trim()))

  const save = async () => {
    setBusy(true)
    setErr(null)
    const changed: Record<string, string | null> = {}
    columns.forEach((c) => { if ((c.sensitivity ?? '') !== levels[c.name]) changed[c.name] = levels[c.name] || null })
    try {
      const diff = (now: string, was?: string | null) => (now.trim() !== (was ?? '') ? now : undefined)
      const payload = {
        owner: diff(owner, initial.owner), team: diff(team, initial.team), domain: diff(domain, initial.domain),
        certification: cert !== (initial.certification ?? 'draft') ? cert : undefined,
        deprecation_date: cert === 'deprecated' ? until : initial.certification === 'deprecated' ? '' : undefined,
        columns: changed,
        tags: tags && tags.join('\n') !== mine.join('\n') ? tags : undefined,
        group: group !== null && group !== inYaml(labels?.group) ? group : undefined,
        access: access !== null && access !== inYaml(labels?.access) ? access : undefined,
      }
      if (mode === 'yaml' && !Object.keys(changed).length && Object.entries(payload).every(([k, v]) => k === 'columns' || v === undefined)) return onCancel()
      if (mode === 'app') {
        const res = await api.put<{ changed: string[] }>(`${base}/metadata/node`, { uid, ...payload, steward: diff(steward, initial.steward) })
        onSaved(res.changed.length ? `Changed ${res.changed.join(', ')}` : 'Nothing changed')
      } else {
        const res = await api.put<{ file: string }>(`${base}/catalog/node/governance${qs({ uid })}`, payload)
        onSaved(res.file)
      }
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const certField = (
    <>
      <label className="gov-field">Status
        <select aria-label="Status" value={cert} onChange={(e) => setCert(e.target.value)}>
          <option value="draft">Draft</option>
          <option value="certified" disabled={!canCertify}>Certified{canCertify ? '' : ' (stewards and admins only)'}</option>
          <option value="deprecated">Deprecated</option>
        </select>
      </label>
      {cert === 'deprecated' && <label className="gov-field">Retire on<input type="date" value={until} onChange={(e) => setUntil(e.target.value)} /></label>}
    </>
  )

  return (
    <div className="panel" style={{ marginBottom: 16 }}>
      <h3>Details of {name}</h3>
      {mode === 'app'
        ? <p className="hint">Saved in the app, on top of the YAML, and recorded in the audit log. It takes effect now in every environment, with no pull request. Revert a field to go back to what the YAML says.{!isSource && ' Tags, group and access are part of the code: change them in Development and send them with a pull request.'}</p>
        : <p className="hint">Saved into {labels ? <span className="mono">{labels.file}</span> : isSource ? 'the YAML file that declares the source' : 'the YAML file'}, so it goes through Git like any other change.</p>}
      {mode === 'yaml' && !isSource && !labels && !labelsErr && <p className="sub">Reading its tags…</p>}
      <ErrorBox error={labelsErr} />
      {labels && !labels.editable && <p className="hint">This comes from a dbt package, so its tags and group cannot be changed here.</p>}
      {labels?.editable && (
        <>
          <div className="grid g3">
            {isModel && certField}
            <label className="gov-field">Group
              <select aria-label="Group" value={group ?? inYaml(labels.group)} disabled={labels.group.from === 'sql'} onChange={(e) => setGroup(e.target.value)}>
                <option value="">{labels.group.from === 'sql' ? `${labels.group.value ?? 'set'} (from the SQL file)` : labels.group.fallback ? `${labels.group.fallback} (from dbt_project.yml)` : 'No group'}</option>
                {[...new Set([...labels.groups, ...(inYaml(labels.group) ? [inYaml(labels.group)] : [])])].map((g) => <option key={g} value={g}>{g}</option>)}
              </select>
              {labels.group.from === 'sql' ? <span className="hint">Change it in the {sqlLink}.</span>
                : !labels.groups.length && <span className="hint">This project has no groups yet. Add one under <code>groups:</code> in a YAML file in Develop.</span>}
            </label>
            {labels.access && (
              <label className="gov-field">Access
                <select aria-label="Access" value={access ?? inYaml(labels.access)} disabled={labels.access.from === 'sql'} onChange={(e) => setAccess(e.target.value)}>
                  <option value="">{labels.access.from === 'sql' ? `${labels.access.value} (from the SQL file)` : `${labels.access.fallback ?? 'protected'} (${labels.access.fallback ? 'from dbt_project.yml' : 'default'})`}</option>
                  {Object.keys(ACCESS_HELP).map((a) => <option key={a} value={a}>{a}</option>)}
                </select>
                <span className="hint">{labels.access.from === 'sql' ? <>Change it in the {sqlLink}.</> : ACCESS_HELP[access || inYaml(labels.access) || labels.access.fallback || 'protected']}</span>
              </label>
            )}
          </div>
          <div className="field" style={{ marginTop: 10 }}>
            <label>Tags<Combobox multiple create ariaLabel="Tags" value={tags ?? mine} onChange={setTags} placeholder="Pick a tag or type a new one"
              options={labels.known_tags.filter((t) => !elsewhere.some((e) => e.name === t)).map((t) => ({ value: t, label: t }))} /></label>
            {elsewhere.length > 0 && (
              <div className="hint">Also tagged, set elsewhere: {elsewhere.map((t) => <span key={t.name} className="badge" style={{ marginRight: 5 }} title={t.from === 'sql' ? labels.sql_file : 'dbt_project.yml'}>#{t.name} · {t.from === 'sql' ? 'SQL file' : 'dbt_project.yml'}</span>)}
                {elsewhere.some((t) => t.from === 'sql') && <>To remove one, open the {sqlLink}.</>}</div>
            )}
            {labels.tags_from_expression && <div className="hint">The {sqlLink} adds more tags with an expression.</div>}
            <div className="hint">Jobs can pick models by tag, so changing a tag can change what runs.</div>
          </div>
        </>
      )}
      <div className="grid g3">
        <label>Owner<Combobox freeText whole ariaLabel="Owner" value={owner} onChange={setOwner} options={ownerOptions(picks)} placeholder="Pick a person or type an email" /></label>
        <label>Team<Combobox freeText whole ariaLabel="Team" value={team} onChange={setTeam} options={opts(picks?.teams)} placeholder="Pick or type a team" /></label>
        <label>Domain<Combobox freeText whole ariaLabel="Domain" value={domain} onChange={setDomain} options={opts(picks?.domains)} placeholder="Pick or type a domain, e.g. sales" /></label>
        {mode === 'app' && <label>Data steward<Combobox freeText whole ariaLabel="Data steward" value={steward} onChange={setSteward} options={ownerOptions(picks)} placeholder="Who looks after this data" /></label>}
      </div>
      {isModel && !labels?.editable && <div className="grid g3" style={{ marginTop: 10 }}>{certField}</div>}
      {cert === 'certified' && liveGaps.length > 0 && <div className="error" style={{ marginTop: 8 }}>It cannot be certified yet: it {liveGaps.join(' and ')}.</div>}
      {columns.length > 0 && (
        <>
          <h3 style={{ marginTop: 14 }}>Column sensitivity</h3>
          <div className="table-wrap" style={{ maxHeight: 260 }}>
            <table>
              <tbody>
                {columns.map((c) => (
                  <tr key={c.name}>
                    <td className="mono">{c.name}</td>
                    <td>
                      <select aria-label={`Sensitivity of ${c.name}`} value={levels[c.name]} onChange={(e) => setLevels({ ...levels, [c.name]: e.target.value })}>
                        {LEVELS.map((l) => <option key={l} value={l}>{l || 'not sensitive'}</option>)}
                      </select>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      <ErrorBox error={err} />
      <div className="row" style={{ marginTop: 12 }}>
        <button className="primary" onClick={save} disabled={busy || (mode === 'yaml' && !isSource && !labels && !labelsErr)}>{busy ? 'Saving…' : mode === 'app' ? 'Save' : 'Save to YAML'}</button>
        <button className="ghost" onClick={onCancel}>Cancel</button>
      </div>
    </div>
  )
}
