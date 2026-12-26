import Icon from './Icon'
import { useMemo, useState } from 'react'
import { api, qs } from '../api'
import { useSession } from './auth'
import { ErrorBox, useApi } from './common'
import Combobox from './Combobox'
import { StagingAllWizard, UnitTestBuilder } from './ScaffoldWizards'

interface Template { wizard?: boolean; id: string; label: string; description: string; fields: string[]; custom?: boolean; custom_id?: number; sql?: string; folder?: string; prefix?: string; materialized?: string; test_key?: boolean }
interface FileOut { path: string; content: string; exists: boolean; merge?: boolean; skip_existing?: boolean }
interface Ref { label: string; insert: string; type: string }

const LABELS: Record<string, [string, string]> = {
  name: ['Name', 'lower_snake_case'],
  source: ['Source table', 'source_name.table_name'],
  from: ['Reads from', 'a model, seed or source'],
  key: ['Key column', 'e.g. order_id'],
  updated_at: ['Updated-at column', 'e.g. updated_at'],
  check_cols: ['Or compare these columns', 'status, amount, or all'],
  folder: ['Folder under models/', 'marts'],
  source_name: ['Source name', 'e.g. shop'],
  schema: ['Warehouse schema', 'e.g. raw'],
  database: ['Database (optional)', ''],
  description: ['Description', ''],
  strategy: ['How rows are added', ''],
  lookback_days: ['Re-read the last N days', '0 = only newer rows'],
  on_schema_change: ['When columns change', ''],
  hard_deletes: ['Rows deleted at the source', ''],
  target_schema: ['Snapshot schema', 'snapshots'],
}
const CHOICES: Record<string, [string, string][]> = {
  strategy: [['', 'Adapter default'], ['merge', 'merge: update changed rows, insert new ones'], ['delete+insert', 'delete+insert: replace rows with the same key'], ['append', 'append: only add rows (no key)'], ['insert_overwrite', 'insert_overwrite: replace whole partitions']],
  on_schema_change: [['append_new_columns', 'Add new columns'], ['sync_all_columns', 'Add new, drop removed columns'], ['ignore', 'Ignore'], ['fail', 'Fail the run']],
  hard_deletes: [['', 'Leave history as is (default)'], ['invalidate', 'Close the row (set valid-to)'], ['new_record', 'Add a "deleted" row'], ['ignore', 'Ignore']],
}
interface Described { columns: { name: string; type: string | null }[]; key: string | null; updated_at: string | null }

function TeamTemplateForm({ projectId, tpl, onDone }: { projectId: string; tpl?: Template; onDone: () => void }) {
  const [f, setF] = useState({ label: tpl?.label ?? '', description: tpl?.description ?? '', prefix: tpl?.prefix ?? 'int_', folder: tpl?.folder ?? 'intermediate',
    materialized: tpl?.materialized ?? 'view', test_key: tpl?.test_key ?? true, sql: tpl?.sql ?? 'with source as (\n\n    select * from ${from}\n\n)\n\nselect * from source\n' })
  const [err, setErr] = useState<string | null>(null)
  const save = async () => {
    try {
      if (tpl?.custom_id) await api.put(`/api/templates/${tpl.custom_id}`, f)
      else await api.post(`/api/projects/${projectId}/templates`, f)
      onDone()
    } catch (e) {
      setErr((e as Error).message)
    }
  }
  return (
    <div className="panel" style={{ marginTop: 10 }}>
      <ErrorBox error={err} />
      <div className="row">
        <div className="field" style={{ flex: 2 }}><label>Template name</label><input value={f.label} onChange={(e) => setF({ ...f, label: e.target.value })} placeholder="Intermediate model" /></div>
        <div className="field" style={{ flex: 1 }}><label>Name prefix</label><input value={f.prefix} onChange={(e) => setF({ ...f, prefix: e.target.value })} /></div>
        <div className="field" style={{ flex: 1 }}><label>Folder</label><input value={f.folder} onChange={(e) => setF({ ...f, folder: e.target.value })} /></div>
        <div className="field" style={{ flex: 1 }}><label>Materialized</label><select value={f.materialized} onChange={(e) => setF({ ...f, materialized: e.target.value })}>{['view', 'table', 'incremental', 'ephemeral'].map((m) => <option key={m}>{m}</option>)}</select></div>
      </div>
      <div className="field"><label>Description</label><input value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} /></div>
      <div className="field">
        <label>SQL</label>
        <textarea className="mono" rows={8} value={f.sql} onChange={(e) => setF({ ...f, sql: e.target.value })} />
        <div className="hint">Use <span className="mono">{'${from}'}</span> for the model or source it reads, <span className="mono">{'${name}'}</span> and <span className="mono">{'${key}'}</span>. dbt Jinja such as <span className="mono">{'{{ ref() }}'}</span> works as usual.</div>
      </div>
      <label className="row chk"><input type="checkbox" checked={f.test_key} onChange={(e) => setF({ ...f, test_key: e.target.checked })} /> Test the key column unique and not null</label>
      <div className="row" style={{ marginTop: 8 }}><button className="primary" onClick={save}>Save template</button><button className="ghost" onClick={onDone}>Cancel</button></div>
    </div>
  )
}

/** Create models, snapshots and sources from a template, with a preview of every file first. */
export function FromTemplate({ projectId, onCreated, onCancel }: { projectId: string; onCreated: (path: string) => void; onCancel: () => void }) {
  const { canProject } = useSession()
  const { data: list, reload } = useApi<Template[]>(`/api/projects/${projectId}/templates`)
  const { data: refs } = useApi<Ref[]>(`/api/projects/${projectId}/refs`)
  const [pick, setPick] = useState<string>('staging')
  const [spec, setSpec] = useState<Record<string, any>>({})
  const [described, setDescribed] = useState<Described | null>(null)
  const [joins, setJoins] = useState<{ model: string; on: string }[]>([])
  const [preview, setPreview] = useState<FileOut[] | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [editing, setEditing] = useState<Template | 'new' | null>(null)
  const tpl = list?.find((t) => t.id === pick)
  const sources = useMemo(() => (refs ?? []).filter((r) => r.type === 'source').map((r) => r.label), [refs])
  const all = useMemo(() => (refs ?? []).map((r) => r.label), [refs])
  const pickFrom = async (v: string) => {
    setSpec((cur) => ({ ...cur, from: v }))
    setPreview(null)
    setDescribed(null)
    if (!['incremental', 'snapshot', 'dimension', 'fact'].includes(pick) || !v || !all.includes(v)) return
    try {
      const d = await api.get<Described>(`/api/projects/${projectId}/scaffold/describe${qs({ name: v })}`)
      setDescribed(d)
      setSpec((cur) => ({ ...cur, from: v, key: cur.key || d.key || '', ...(pick === 'incremental' || pick === 'snapshot' ? { updated_at: cur.updated_at || (pick === 'incremental' ? d.updated_at || '' : '') } : {}) }))
    } catch { /* the columns are typed by hand */ }
  }
  const colOptions = (described?.columns ?? []).map((c) => ({ value: c.name, label: c.name, hint: c.type ?? undefined }))
  const body = () => ({ template: pick, spec: { ...spec, ...(pick === 'fact' ? { joins: joins.filter((j) => j.model && j.on) } : {}) } })
  const run = async (write: boolean) => {
    setErr(null)
    setBusy(true)
    try {
      const out = await api.post<FileOut[]>(`/api/projects/${projectId}/scaffold${write ? '' : '/preview'}`, body())
      if (write) onCreated(out[0].path)
      else setPreview(out)
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  if (!list) return null
  return (
    <div className="panel">
      <div className="spread"><h2>New from a template</h2><button className="ghost" onClick={onCancel}>Cancel</button></div>
      <div className="grid" style={{ gridTemplateColumns: '260px minmax(0, 1fr)', alignItems: 'start', marginTop: 8 }}>
        <div className="stack">
          {list.map((t) => (
            <button key={t.id} className={'choice' + (pick === t.id ? ' on' : '')} style={{ textAlign: 'left', flexDirection: 'column', alignItems: 'flex-start', width: '100%', whiteSpace: 'normal', minWidth: 0 }}
              onClick={() => { setPick(t.id); setPreview(null); setErr(null); setSpec({}); setDescribed(null) }}>
              <b>{t.label}</b>{t.custom && <span className="badge" style={{ marginLeft: 6 }}>team</span>}
              <span className="hint">{t.description}</span>
            </button>
          ))}
          {canProject('admin') && <button className="ghost" onClick={() => setEditing('new')}><Icon name="plus" size={14} /> Team template</button>}
        </div>
        <div>
          {editing ? (
            <TeamTemplateForm projectId={projectId} tpl={editing === 'new' ? undefined : editing} onDone={() => { setEditing(null); reload() }} />
          ) : tpl && (
            <>
              <ErrorBox error={err} />
              {pick === 'staging_all' && <StagingAllWizard projectId={projectId} spec={spec} setSpec={(v) => { setSpec(v); setPreview(null) }} />}
              {pick === 'unit_test' && <UnitTestBuilder projectId={projectId} spec={spec} setSpec={(v) => { setSpec(v); setPreview(null) }} />}
              {!tpl.wizard && <div className="grid g2">
                {tpl.fields.filter((f) => f !== 'joins').map((f) => (
                  <div className="field" key={f}>
                    <label>{LABELS[f]?.[0] ?? f}</label>
                    {f === 'source' || f === 'from'
                      ? <Combobox freeText whole ariaLabel={LABELS[f]?.[0] ?? f} value={spec[f] ?? ''} placeholder={LABELS[f]?.[1]}
                          options={(f === 'source' ? sources : all).map((v) => ({ value: v, label: v }))}
                          onChange={(v) => f === 'from' ? pickFrom(v) : (setSpec({ ...spec, [f]: v }), setPreview(null))} />
                      : CHOICES[f]
                      ? <select aria-label={LABELS[f]?.[0]} value={spec[f] ?? CHOICES[f][0][0]} onChange={(e) => { setSpec({ ...spec, [f]: e.target.value }); setPreview(null) }}>
                          {(f === 'strategy' && pick !== 'incremental' ? [] : CHOICES[f]).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                        </select>
                      : (f === 'key' || f === 'updated_at') && colOptions.length
                      ? <Combobox freeText whole ariaLabel={LABELS[f]?.[0] ?? f} value={spec[f] ?? ''} placeholder={LABELS[f]?.[1]} options={colOptions}
                          onChange={(v) => { setSpec({ ...spec, [f]: v }); setPreview(null) }} />
                      : <input value={spec[f] ?? ''} placeholder={LABELS[f]?.[1]} type={f === 'lookback_days' ? 'number' : 'text'} min={f === 'lookback_days' ? 0 : undefined}
                          onChange={(e) => { setSpec({ ...spec, [f]: e.target.value }); setPreview(null) }} />}
                  </div>
                ))}
              </div>}
              {pick === 'fact' && (
                <div className="field">
                  <label>Join dimensions</label>
                  {[...joins, { model: '', on: '' }].map((j, i) => (
                    <div className="row" key={i} style={{ marginBottom: 4 }}>
                      <Combobox freeText whole ariaLabel="Dimension model" placeholder="dim_customer" value={j.model} options={all.map((v) => ({ value: v, label: v }))} onChange={(v) => { const n = [...joins]; n[i] = { ...j, model: v }; setJoins(n) }} />
                      <input placeholder="on column, e.g. customer_id" value={j.on} onChange={(e) => { const n = [...joins]; n[i] = { ...j, on: e.target.value }; setJoins(n) }} />
                    </div>
                  ))}
                </div>
              )}
              <div className="row">
                <button onClick={() => run(false)} disabled={busy}>Preview files</button>
                <button className="primary" onClick={() => run(true)} disabled={busy || !preview}>Create files</button>
                {tpl.custom && canProject('admin') && <>
                  <button className="ghost" onClick={() => setEditing(tpl)}>Edit template</button>
                  <button className="ghost" onClick={async () => { if (!window.confirm('Delete this template? Models already created from it are not changed.')) return; await api.del(`/api/templates/${tpl.custom_id}`); setPick('staging'); reload() }}>Delete template</button>
                </>}
              </div>
              {preview && preview.map((f) => (
                <div key={f.path} style={{ marginTop: 12 }}>
                  <div className="mono" style={{ fontSize: 12 }}>{f.path} {f.merge ? <span className="badge">adds the new tables</span> : f.exists && (f.skip_existing ? <span className="badge">exists, kept</span> : <span className="badge b-bad">already exists</span>)}</div>
                  <pre className="code" style={{ maxHeight: 320, overflow: 'auto' }}>{f.content}</pre>
                </div>
              ))}
              {!preview && <p className="hint" style={{ marginTop: 10 }}>Preview shows every file before anything is written. Existing files are never overwritten. After creating, parse the project so other templates can use the new model.</p>}
            </>
          )}
        </div>
      </div>
    </div>
  )
}
