import Icon from './Icon'
import { useMemo, useState } from 'react'
import { api, qs } from '../api'
import { ErrorBox, useApi } from './common'
import Combobox from './Combobox'

type Spec = Record<string, unknown>
interface Ref { label: string; insert: string; type: string }

/** Staging models for every table in a schema or dlt load: pick the schema, tick the tables. */
export function StagingAllWizard({ projectId, spec, setSpec }: { projectId: string; spec: Spec; setSpec: (s: Spec) => void }) {
  const { data: schemas } = useApi<string[]>(`/api/projects/${projectId}/scaffold/schemas`)
  const [tables, setTables] = useState<{ name: string; columns: number; skipped: boolean }[] | null>(null)
  const [dlt, setDlt] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const schema = String(spec.schema ?? '')
  const ticked = (spec.tables as string[] | undefined) ?? []
  const load = async (sch: string) => {
    setErr(null)
    setTables(null)
    if (!sch) return
    setBusy(true)
    try {
      const out = await api.get<{ dlt: boolean; tables: { name: string; columns: number; skipped: boolean }[] }>(
        `/api/projects/${projectId}/scaffold/schema-tables${qs({ schema: sch, database: String(spec.database ?? '') })}`)
      setTables(out.tables)
      setDlt(out.dlt)
      const next: Spec = { ...spec, schema: sch, tables: out.tables.filter((t) => !t.skipped).map((t) => t.name) }
      if (!spec.source_name) next.source_name = sch.replace(/^raw_?/, '').replace(/[^a-z0-9]+/g, '_') || sch
      setSpec(next)
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  const toggle = (name: string) => setSpec({ ...spec, tables: ticked.includes(name) ? ticked.filter((t) => t !== name) : [...ticked, name] })
  const usable = (tables ?? []).filter((t) => !t.skipped)
  return (
    <div>
      <ErrorBox error={err} />
      <div className="grid g2">
        <div className="field"><label>Warehouse schema</label>
          <Combobox freeText whole ariaLabel="Warehouse schema" value={schema} placeholder="e.g. raw_github"
            options={(schemas ?? []).map((v) => ({ value: v, label: v }))} onChange={(v) => setSpec({ ...spec, schema: v })} />
          <div className="hint">The schema your data lands in. For dlt, that is the pipeline's dataset name.</div>
        </div>
        <div className="field"><label>Source name</label>
          <input value={String(spec.source_name ?? '')} placeholder="e.g. github" onChange={(e) => setSpec({ ...spec, source_name: e.target.value })} /></div>
        <div className="field"><label>Database (optional)</label>
          <input value={String(spec.database ?? '')} onChange={(e) => setSpec({ ...spec, database: e.target.value })} /></div>
      </div>
      <div className="row" style={{ marginBottom: 8 }}>
        <button onClick={() => load(schema)} disabled={busy || !schema}>{tables ? 'Reload tables' : 'Find tables'}</button>
        {dlt && <span className="badge">dlt load</span>}
      </div>
      {tables && (
        <div className="field">
          <label>Tables to stage ({ticked.length} of {usable.length})</label>
          {dlt && <div className="hint">dlt's own tables (<span className="mono">_dlt_loads</span>, <span className="mono">_dlt_version</span>…) and the <span className="mono">_dlt_load_id</span> column are left out.</div>}
          <div className="row" style={{ marginBottom: 4 }}>
            <button className="ghost" onClick={() => setSpec({ ...spec, tables: usable.map((t) => t.name) })}>Tick all</button>
            <button className="ghost" onClick={() => setSpec({ ...spec, tables: [] })}>Clear</button>
          </div>
          <div className="env-checks" style={{ maxHeight: 220, overflow: 'auto' }}>
            {usable.map((t) => (
              <label key={t.name} className="chk"><input type="checkbox" checked={ticked.includes(t.name)} onChange={() => toggle(t.name)} />
                <span className="mono">{t.name}</span> <span className="hint">{t.columns} columns</span></label>
            ))}
          </div>
        </div>
      )}
      <p className="hint">Writes the source YAML and, per table, a <code>stg_{'<source>'}__{'<table>'}</code> model with its YAML (key tested). Run it again after new tables arrive: only what is new is added, nothing is overwritten.</p>
    </div>
  )
}

interface Grid { columns: string[]; rows: Record<string, string>[] }
interface GivenGrid extends Grid { input: string; label: string }
interface TestState { name: string; description: string; is_incremental: boolean; given: GivenGrid[]; current: Grid; expect: Grid }
interface Inputs { model: string; incremental: boolean; columns: string[]; inputs: { input: string; label: string; columns: string[] }[] }

const blank = (columns: string[]): Grid => ({ columns, rows: [{}] })

function GridEditor({ grid, onChange, title, hint }: { grid: Grid; onChange: (g: Grid) => void; title: string; hint?: string }) {
  const [newCol, setNewCol] = useState('')
  const setCell = (r: number, c: string, v: string) => onChange({ ...grid, rows: grid.rows.map((row, i) => (i === r ? { ...row, [c]: v } : row)) })
  return (
    <div className="field">
      <label>{title}</label>
      {hint && <div className="hint">{hint}</div>}
      <div style={{ overflow: 'auto' }}>
        <table className="tbl">
          <thead><tr>{grid.columns.map((c) => <th key={c} className="mono" style={{ textTransform: 'none' }}>{c}</th>)}<th /></tr></thead>
          <tbody>
            {grid.rows.map((row, r) => (
              <tr key={r}>
                {grid.columns.map((c) => (
                  <td key={c}><input aria-label={`${title} row ${r + 1} ${c}`} value={row[c] ?? ''} style={{ minWidth: 90 }} onChange={(e) => setCell(r, c, e.target.value)} /></td>
                ))}
                <td><button className="ghost" aria-label="Remove row" onClick={() => onChange({ ...grid, rows: grid.rows.filter((_, i) => i !== r) })}><Icon name="x" size={14} /></button></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="row" style={{ marginTop: 4 }}>
        <button className="ghost" onClick={() => onChange({ ...grid, rows: [...grid.rows, {}] })}><Icon name="plus" size={14} /> Row</button>
        <input aria-label="New column name" placeholder="add a column" style={{ maxWidth: 160 }} value={newCol} onChange={(e) => setNewCol(e.target.value)} />
        <button className="ghost" disabled={!newCol.trim() || grid.columns.includes(newCol.trim())}
          onClick={() => { onChange({ ...grid, columns: [...grid.columns, newCol.trim()] }); setNewCol('') }}>Add column</button>
      </div>
    </div>
  )
}

/** A grid of mock rows for each input and the rows the model should return: writes a dbt unit test. */
export function UnitTestBuilder({ projectId, spec, setSpec }: { projectId: string; spec: Spec; setSpec: (s: Spec) => void }) {
  const { data: refs } = useApi<Ref[]>(`/api/projects/${projectId}/refs`)
  const models = useMemo(() => (refs ?? []).filter((r) => r.type === 'model').map((r) => r.label), [refs])
  const [info, setInfo] = useState<Inputs | null>(null)
  const [tests, setTests] = useState<TestState[]>([])
  const [err, setErr] = useState<string | null>(null)
  const model = String(spec.model ?? '')

  const fresh = (i: Inputs, n: number): TestState => ({
    name: n === 1 ? 'returns_expected_rows' : `case_${n}`, description: '', is_incremental: false,
    given: i.inputs.map((x) => ({ input: x.input, label: x.label, ...blank(x.columns) })), current: blank(i.columns), expect: blank(i.columns),
  })
  const commit = (next: TestState[], m = model) => {
    setTests(next)
    setSpec({
      model: m,
      tests: next.map((t) => ({
        name: t.name, description: t.description, is_incremental: t.is_incremental,
        given: [...t.given.map((g) => ({ input: g.input, rows: g.rows })), ...(t.is_incremental ? [{ input: 'this', rows: t.current.rows }] : [])],
        expect: { rows: t.expect.rows },
      })),
    })
  }
  const pick = async (m: string) => {
    setErr(null)
    setInfo(null)
    setSpec({ model: m, tests: [] })
    setTests([])
    if (!m) return
    try {
      const i = await api.get<Inputs>(`/api/projects/${projectId}/scaffold/unit-test-inputs${qs({ model: m })}`)
      setInfo(i)
      const t = [fresh(i, 1)]
      setTests(t)
      setSpec({ model: m, tests: t.map((x) => ({ name: x.name, given: [], expect: { rows: [] } })) })
    } catch (e) {
      setErr((e as Error).message)
    }
  }
  const upd = (i: number, patch: Partial<TestState>) => commit(tests.map((t, k) => (k === i ? { ...t, ...patch } : t)))
  return (
    <div>
      <ErrorBox error={err} />
      <div className="field"><label>Model to test</label>
        <Combobox freeText whole ariaLabel="Model to test" value={model} placeholder="e.g. stg_customers"
          options={models.map((v) => ({ value: v, label: v }))} onChange={pick} />
        <div className="hint">Unit tests run on the mock rows you type, not on warehouse data, so they are fast and can cover edge cases. Needs dbt 1.8 or newer.</div>
      </div>
      {info && tests.map((t, i) => (
        <div className="panel" key={i} style={{ marginTop: 8 }}>
          <div className="spread">
            <div className="row" style={{ flex: 1 }}>
              <div className="field" style={{ flex: 1 }}><label>Test name</label><input value={t.name} onChange={(e) => upd(i, { name: e.target.value })} /></div>
              <div className="field" style={{ flex: 2 }}><label>What it checks</label><input value={t.description} placeholder="optional" onChange={(e) => upd(i, { description: e.target.value })} /></div>
            </div>
            {tests.length > 1 && <button className="ghost" aria-label="Remove test" onClick={() => commit(tests.filter((_, k) => k !== i))}><Icon name="x" size={14} /></button>}
          </div>
          {info.incremental && (
            <div className="env-checks"><label className="chk"><input type="checkbox" checked={t.is_incremental} onChange={(e) => upd(i, { is_incremental: e.target.checked })} /> Test the incremental run (the table already exists)</label></div>
          )}
          {t.is_incremental && <GridEditor grid={t.current} title="Rows already in the table (this)" onChange={(ng) => upd(i, { current: ng })} />}
          {t.given.map((g, k) => (
            <GridEditor key={g.input} grid={g} title={`Input ${g.label}`} hint={g.columns.length ? undefined : 'No columns known yet: add the ones this test needs.'}
              onChange={(ng) => upd(i, { given: t.given.map((x, j) => (j === k ? { ...x, ...ng } : x)) })} />
          ))}
          <GridEditor grid={t.expect} title="Expected output" hint="Only the columns you fill in are compared. Leave a cell empty to skip it, type null for a null."
            onChange={(ng) => upd(i, { expect: ng })} />
        </div>
      ))}
      {info && <div className="row" style={{ marginTop: 8 }}><button className="ghost" onClick={() => commit([...tests, fresh(info, tests.length + 1)])}><Icon name="plus" size={14} /> Another test</button></div>}
    </div>
  )
}
