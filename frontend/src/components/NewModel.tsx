import Icon from './Icon'
import { sql } from '@codemirror/lang-sql'
import CodeMirror from '@uiw/react-codemirror'
import { editorTheme } from './editorTheme'
import { useState } from 'react'
import { api } from '../api'
import { ErrorBox, useApi } from './common'

interface TestDef { name: string; package: string; args: string[] }
interface ColDraft { name: string; description: string; tests: { name: string; args: Record<string, unknown> }[] }

/** Form that scaffolds a model's SQL and schema yml, with column and model tests. */
export function NewModel({ projectId, onCreated, onCancel }: { projectId: string; onCreated: (path: string) => void; onCancel: () => void }) {
  const base = `/api/projects/${projectId}`
  const { data: refs } = useApi<{ label: string; insert: string; type: string }[]>(`${base}/refs`)
  const { data: lib } = useApi<{ column: TestDef[]; model: TestDef[] }>('/api/test-library')
  const [m, setM] = useState({ name: '', folder: '', materialized: 'view', description: '', sql: 'select\n    *\nfrom ' })
  const [cols, setCols] = useState<ColDraft[]>([{ name: '', description: '', tests: [] }])
  const [modelTests, setModelTests] = useState<{ name: string; args: Record<string, unknown> }[]>([])
  const [error, setError] = useState<string | null>(null)

  const parseArg = (v: string): unknown => {
    if (v.includes(',')) return v.split(',').map((x) => x.trim()).map((x) => (isNaN(Number(x)) ? x : Number(x)))
    if (v !== '' && !isNaN(Number(v))) return Number(v)
    return v
  }
  const submit = async () => {
    try {
      const r = await api.post<{ sql_path: string }>(`${base}/models`, { ...m, columns: cols.filter((c) => c.name), tests: modelTests })
      onCreated(r.sql_path)
    } catch (e) {
      setError((e as Error).message)
    }
  }
  const testPicker = (current: { name: string; args: Record<string, unknown> }[], defs: TestDef[], update: (t: { name: string; args: Record<string, unknown> }[]) => void) => (
    <div className="stack" style={{ marginTop: 6 }}>
      {current.map((t, i) => {
        const def = defs.find((d) => d.name === t.name)
        return (
          <div key={i} className="row">
            <span className="badge b-accent">{t.name}</span>
            {def?.args.map((a) => (
              <input key={a} placeholder={a} style={{ width: 130 }} onChange={(e) => {
                const next = [...current]; next[i] = { ...t, args: { ...t.args, [a]: parseArg(e.target.value) } }; update(next)
              }} />
            ))}
            <button className="ghost" onClick={() => update(current.filter((_, j) => j !== i))}>✕</button>
          </div>
        )
      })}
      <select value="" onChange={(e) => e.target.value && update([...current, { name: e.target.value, args: {} }])} style={{ width: 'fit-content' }}>
        <option value="">+ add test…</option>
        {defs.map((d) => <option key={d.name} value={d.name}>{d.name}{d.package !== 'dbt' ? ` (${d.package})` : ''}</option>)}
      </select>
    </div>
  )

  return (
    <div className="panel">
      <div className="spread"><h2>New model</h2><button className="ghost" onClick={onCancel}>Cancel</button></div>
      <ErrorBox error={error} />
      <div className="grid g3">
        <div className="field"><label>Name *</label><input placeholder="fct_daily_revenue" value={m.name} onChange={(e) => setM({ ...m, name: e.target.value })} /></div>
        <div className="field"><label>Folder under models/</label><input placeholder="marts" value={m.folder} onChange={(e) => setM({ ...m, folder: e.target.value })} /></div>
        <div className="field">
          <label>Materialization</label>
          <select value={m.materialized} onChange={(e) => setM({ ...m, materialized: e.target.value })}>
            {['view', 'table', 'incremental', 'ephemeral'].map((x) => <option key={x}>{x}</option>)}
          </select>
        </div>
      </div>
      <div className="field"><label>Description</label><input value={m.description} onChange={(e) => setM({ ...m, description: e.target.value })} /></div>
      <div className="field">
        <div className="spread">
          <label>SQL</label>
          <select value="" onChange={(e) => e.target.value && setM({ ...m, sql: m.sql + e.target.value })} style={{ marginBottom: 4 }}>
            <option value="">Insert ref / source…</option>
            {refs?.map((r) => <option key={r.label} value={r.insert}>{r.type}: {r.label}</option>)}
          </select>
        </div>
        <CodeMirror value={m.sql} height="200px" extensions={[sql(), editorTheme]} onChange={(v) => setM({ ...m, sql: v })} />
      </div>
      <h3>Columns and tests</h3>
      {cols.map((c, i) => (
        <div key={i} className="panel" style={{ padding: 10, marginBottom: 8 }}>
          <div className="row">
            <input placeholder="column name" value={c.name} onChange={(e) => { const n = [...cols]; n[i] = { ...c, name: e.target.value }; setCols(n) }} />
            <input placeholder="description" style={{ flex: 1 }} value={c.description} onChange={(e) => { const n = [...cols]; n[i] = { ...c, description: e.target.value }; setCols(n) }} />
            <button className="ghost" onClick={() => setCols(cols.filter((_, j) => j !== i))}>✕</button>
          </div>
          {lib && testPicker(c.tests, lib.column, (t) => { const n = [...cols]; n[i] = { ...c, tests: t }; setCols(n) })}
        </div>
      ))}
      <button onClick={() => setCols([...cols, { name: '', description: '', tests: [] }])}><Icon name="plus" size={14} /> Column</button>
      <h3 style={{ marginTop: 16 }}>Model-level tests (Elementary anomaly detection, row counts)</h3>
      {lib && testPicker(modelTests, lib.model, setModelTests)}
      <p className="hint">Elementary and dbt_expectations tests need those packages in packages.yml (see Observability for setup).</p>
      <div className="row" style={{ marginTop: 12 }}>
        <button className="primary" onClick={submit} disabled={!m.name}>Create model</button>
      </div>
    </div>
  )
}
