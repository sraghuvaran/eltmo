import { useState } from 'react'
import { useParams } from 'react-router-dom'
import { api } from '../api'
import ConnectionFields, { visibleValues, type FieldSpec } from '../components/ConnectionFields'
import { ErrorBox, useApi, Pending } from '../components/common'
import ProfilePanel from '../components/ProfilePanel'
import { ActionBar, MenuButton } from '../components/ui'

interface WarehouseType { type: string; label: string; dialect: string }
interface Conn { name: string; type: string; supported: boolean; fields: Record<string, unknown>; plaintext_secrets?: string[] }
interface ConnList {
  profiles_dir: string
  profile: string
  default_target: string | null
  active_target: string | null
  connections: Conn[]
  field_spec: Record<string, FieldSpec[]>
  types: WarehouseType[]
}

const DEFAULT_TARGET: Record<string, string> = { duckdb: 'dev', postgres: 'postgres', redshift: 'redshift', bigquery: 'bigquery', snowflake: 'snowflake', databricks: 'databricks' }

export default function Connections() {
  const { projectId } = useParams()
  const { data, reload, error, setData } = useApi<ConnList>(`/api/projects/${projectId}/connections`)
  const [editing, setEditing] = useState<{ target: string; type: string; fields: Record<string, unknown>; isNew: boolean; copyFrom?: string } | null>(null)
  const [tests, setTests] = useState<Record<string, { ok: boolean; version?: string; error?: string } | 'running'>>({})
  const [actionError, setActionError] = useState<string | null>(null)
  const [formError, setFormError] = useState<string | null>(null)

  if (!data) return <Pending error={error} />

  const startNew = (type: string) => {
    const fields: Record<string, unknown> = {}
    data.field_spec[type].forEach((f) => (fields[f.name] = f.default))
    const taken = new Set(data.connections.map((c) => c.name))
    let target = DEFAULT_TARGET[type] ?? type
    for (let i = 2; taken.has(target); i++) target = `${DEFAULT_TARGET[type] ?? type}_${i}`
    setEditing({ target, type, fields, isNew: true })
    setFormError(null)
  }
  const formFields = (c: Conn) => {
    const fields: Record<string, unknown> = { ...c.fields }
    data.field_spec[c.type].forEach((f) => {
      if (f.secret) fields[f.name] = ''  // blank keeps the stored secret
      else if (f.kind === 'json' && fields[f.name] && typeof fields[f.name] === 'object') fields[f.name] = JSON.stringify(fields[f.name], null, 2)
      else if (fields[f.name] === undefined && f.kind === 'select') fields[f.name] = f.default
    })
    return fields
  }
  const edit = (c: Conn) => {
    setEditing({ target: c.name, type: c.type, fields: formFields(c), isNew: false })
    setFormError(null)
  }
  // A copy keeps every setting and the stored password, so pointing it at another database
  // (say one per environment) means changing only the database name.
  const copy = (c: Conn) => {
    const taken = new Set(data.connections.map((x) => x.name))
    let target = `${c.name}_copy`
    for (let i = 2; taken.has(target); i++) target = `${c.name}_copy${i}`
    setEditing({ target, type: c.type, fields: formFields(c), isNew: true, copyFrom: c.name })
    setFormError(null)
  }
  const save = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!editing) return
    const spec = data.field_spec[editing.type]
    const fields = visibleValues(spec, editing.fields)
    try {
      const res = await api.put<ConnList>(`/api/projects/${projectId}/connections/${editing.target}`, {
        type: editing.type, fields, make_default: !data.default_target, copy_from: editing.copyFrom,
      })
      setData(res)
      setEditing(null)
    } catch (err) {
      setFormError((err as Error).message)
    }
  }
  const test = async (name: string) => {
    setTests({ ...tests, [name]: 'running' })
    const r = await api.post<{ ok: boolean; version?: string; error?: string }>(`/api/projects/${projectId}/connections/${name}/test`)
      .catch((e) => ({ ok: false, error: (e as Error).message }))
    setTests((t) => ({ ...t, [name]: r }))
  }
  const makeDefault = async (c: Conn) => {
    setActionError(null)
    try { setData(await api.put<ConnList>(`/api/projects/${projectId}/connections/${c.name}`, { type: c.type, fields: c.fields, make_default: true })) } catch (e) { setActionError((e as Error).message) }
  }
  const remove = async (name: string) => {
    if (!window.confirm(`Delete target ${name} from profiles.yml?`)) return
    setActionError(null)
    try { await api.del(`/api/projects/${projectId}/connections/${name}`); reload() } catch (e) { setActionError((e as Error).message) }
  }

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Connections</h1>
          <div className="sub">
            Profile <b>{data.profile}</b> in <span className="mono">{data.profiles_dir}/profiles.yml</span>
          </div>
        </div>
        <ActionBar>
          <MenuButton label="New connection" icon="plus" variant="primary" items={data.types.map((t) => ({ label: t.label, onClick: () => startNew(t.type) }))} />
        </ActionBar>
      </div>
      <ProfilePanel projectId={projectId!} onChanged={reload} />
      {data.connections.some((c) => c.plaintext_secrets?.length) && (
        <div className="error" style={{ marginBottom: 12 }}>
          <div className="spread">
            <span>
              profiles.yml holds passwords or keys in plain text ({data.connections.filter((c) => c.plaintext_secrets?.length).map((c) => `${c.name}: ${c.plaintext_secrets!.join(', ')}`).join('; ')}).
              Move them into Eltmo's encrypted store; the file keeps only <span className="mono">env_var()</span> names, so it is safe to commit.
            </span>
            <button className="primary" onClick={async () => setData(await api.post<ConnList>(`/api/projects/${projectId}/connections/secure`))}>Secure secrets</button>
          </div>
        </div>
      )}
      <div className="grid g2">
        <div className="stack">
          <ErrorBox error={actionError} />
          {data.connections.length === 0 && (
            <div className="panel empty">No targets yet. Add a warehouse connection to get started.</div>
          )}
          {data.connections.map((c) => {
            const t = tests[c.name]
            return (
              <div key={c.name} className="panel">
                <div className="spread">
                  <div className="row">
                    <b>{c.name}</b>
                    <span className="badge b-info">{c.type}</span>
                    {data.default_target === c.name && <span className="badge b-accent">default</span>}
                    {data.active_target === c.name && data.default_target !== c.name && <span className="badge b-accent">active</span>}
                  </div>
                  <div className="row">
                    <button onClick={() => test(c.name)} disabled={!c.supported}>Test</button>
                    <button onClick={() => edit(c)} disabled={!c.supported}>Edit</button>
                    <button onClick={() => copy(c)} disabled={!c.supported} title="New connection with the same settings and password">Copy</button>
                    {data.default_target !== c.name && <button className="ghost" onClick={() => makeDefault(c)} disabled={!c.supported}>Make default</button>}
                    <button className="ghost danger" onClick={() => remove(c.name)}>Delete</button>
                  </div>
                </div>
                <dl className="kv" style={{ marginTop: 10 }}>
                  {Object.entries(c.fields).filter(([k]) => k !== 'type').map(([k, v]) => (
                    <div key={k} style={{ display: 'contents' }}><dt>{k}</dt><dd className="mono">{typeof v === 'object' ? JSON.stringify(v) : String(v)}</dd></div>
                  ))}
                </dl>
                {!c.supported && <p className="hint">{c.type} targets can't be edited here yet. Supported: {data.types.map((t) => t.label).join(', ')}.</p>}
                {t === 'running' && <p className="sub">Testing…</p>}
                {t && t !== 'running' && (
                  <div className={t.ok ? 'notice' : 'error'} style={{ marginTop: 10, marginBottom: 0 }}>
                    {t.ok ? `Connected · ${t.version}` : t.error}
                  </div>
                )}
              </div>
            )
          })}
        </div>
        {editing && (
          <form className="panel" onSubmit={save}>
            <h2>{editing.isNew ? 'New' : 'Edit'} {data.types.find((t) => t.type === editing.type)?.label ?? editing.type} target</h2>
            {editing.copyFrom && <p className="hint">Copy of {editing.copyFrom}. Secrets left blank are copied from it, so you can change just the database.</p>}
            <ErrorBox error={formError} />
            <div className="field">
              <label>Target name</label>
              <input value={editing.target} disabled={!editing.isNew} onChange={(e) => setEditing({ ...editing, target: e.target.value })} />
            </div>
            <ConnectionFields spec={data.field_spec[editing.type]} values={editing.fields} isNew={editing.isNew && !editing.copyFrom}
              onChange={(fields) => setEditing({ ...editing, fields })} />
            <div className="row">
              <button className="primary">Save connection</button>
              <button type="button" onClick={() => setEditing(null)}>Cancel</button>
            </div>
          </form>
        )}
      </div>
    </>
  )
}
