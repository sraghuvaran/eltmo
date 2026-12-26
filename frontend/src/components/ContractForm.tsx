import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import Combobox from './Combobox'
import { ErrorBox, Loading } from './common'
import { opts, ownerOptions, usePickLists } from './pickLists'

interface Rule { at?: number; locked?: boolean; text?: string; metric?: string; operator?: string; value?: unknown; unit?: string | null; valid?: string[] }
interface Col { was?: string; name: string; type: string; warehouse_type?: string; description: string; required: boolean; unique: boolean; key: boolean; sensitivity: string; rules: Rule[] }
export interface Form {
  name: string; version: string; status: string; domain: string; owner: string; team: string; purpose: string; limitations: string
  support: { at?: number; channel: string; url: string }[]; freshness: { value: string; unit: string } | null
  tables: { name: string; description: string; rules: Rule[]; columns: Col[] }[]
}

const STATUSES: [string, string][] = [['proposed', 'Proposed'], ['draft', 'Draft'], ['active', 'Active: people rely on it'], ['deprecated', 'Deprecated'], ['retired', 'Retired']]
const TYPES = ['string', 'integer', 'number', 'boolean', 'date', 'object', 'array']
const LEVELS = ['public', 'internal', 'confidential', 'restricted', 'pii']
const METRICS: [string, string][] = [['nullValues', 'Empty values'], ['missingValues', 'Missing values'], ['duplicateValues', 'Duplicates'], ['invalidValues', 'Values not in the list'], ['rowCount', 'Number of rows']]
const OPERATORS: [string, string][] = [['mustBe', 'exactly'], ['mustBeLessThan', 'less than'], ['mustBeLessOrEqualTo', 'at most'], ['mustBeGreaterThan', 'more than'], ['mustBeGreaterOrEqualTo', 'at least'], ['mustNotBe', 'not']]

function Rules({ rules, onChange, table, of }: { rules: Rule[]; onChange: (r: Rule[]) => void; table?: boolean; of: string }) {
  const set = (i: number, patch: Partial<Rule>) => onChange(rules.map((r, j) => (j === i ? { ...r, ...patch } : r)))
  const known = table ? METRICS.filter(([m]) => m === 'rowCount' || m === 'duplicateValues') : METRICS.filter(([m]) => m !== 'rowCount')
  return (
    <div className="cf-rules">
      {rules.map((r, i) => r.locked ? <div key={i} className="sub">{r.text} <span className="badge">changed in the file</span></div> : (
        <div key={i} className="row">
          <select aria-label={`Rule ${i + 1} of ${of}`} value={r.metric} onChange={(e) => set(i, { metric: e.target.value })}>{[...known, ...METRICS.filter(([m]) => m === r.metric && !known.some(([k]) => k === m))].map(([m, l]) => <option key={m} value={m}>{l}</option>)}</select>
          <select aria-label="Compare" value={r.operator} onChange={(e) => set(i, { operator: e.target.value })}>{[...OPERATORS, ...(OPERATORS.some(([o]) => o === r.operator) ? [] : [[r.operator!, r.operator!] as [string, string]])].map(([o, l]) => <option key={o} value={o}>{l}</option>)}</select>
          <input aria-label="Number" inputMode="decimal" style={{ width: 90 }} value={String(r.value ?? '')} onChange={(e) => set(i, { value: e.target.value })} />
          {r.metric !== 'rowCount' && <select aria-label="Counted in" value={r.unit || 'rows'} onChange={(e) => set(i, { unit: e.target.value })}><option value="rows">rows</option><option value="percent">percent</option></select>}
          {r.metric === 'invalidValues' && <div style={{ flex: 1, minWidth: 180 }}><Combobox multiple create ariaLabel="Allowed values" placeholder="Allowed values: type and press Enter" value={r.valid ?? []} onChange={(v) => set(i, { valid: v })} options={(r.valid ?? []).map((v) => ({ value: v, label: v }))} /></div>}
          <button type="button" className="ghost" aria-label={`Remove rule ${i + 1} of ${of}`} onClick={() => onChange(rules.filter((_, j) => j !== i))}>×</button>
        </div>
      ))}
      <button type="button" className="link" onClick={() => onChange([...rules, table ? { metric: 'rowCount', operator: 'mustBeGreaterThan', value: '0' } : { metric: 'nullValues', operator: 'mustBe', value: '0', unit: 'rows' }])}>Add a rule{table ? ' for the table' : ''}</button>
    </div>
  )
}

/** A contract as a form over its file. The file stays the truth: each change is put into the YAML, and what the form
 *  does not show is left as it is. */
export default function ContractForm({ projectId, yaml, onYaml, onBusy, disabled, initial }: { projectId: string; yaml: string; onYaml: (yaml: string) => void; onBusy: (busy: boolean) => void; disabled?: boolean; initial?: { yaml: string; form: Form } }) {
  const known = initial?.yaml === yaml ? initial.form : null // came with the page, so people who may only read see it too
  const [form, setForm] = useState<Form | null>(known)
  const [err, setErr] = useState<string | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  const picks = usePickLists(projectId)
  const from = useRef(yaml) // the file the form was read from; the changes are always put into that one
  const written = useRef<string | null>(null)
  const turn = useRef(0)
  const url = `/api/projects/${projectId}/contracts/form`

  useEffect(() => {
    if (yaml === written.current) return
    from.current = yaml
    const mine = ++turn.current
    if (known) { setForm(known); setErr(null); onBusy(false); return }
    api.post<{ form: Form }>(url, { yaml }).then((r) => { if (mine === turn.current) { setForm(r.form); setErr(null); onBusy(false) } }, (e) => { if (mine === turn.current) setErr((e as Error).message) })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [yaml, url])

  const timer = useRef<number | undefined>(undefined)
  const put = (next: Form) => {
    setForm(next)
    onBusy(true) // until the change is in the file, or for as long as it cannot be
    const mine = ++turn.current
    window.clearTimeout(timer.current)
    timer.current = window.setTimeout(async () => {
      try {
        const r = await api.post<{ yaml: string }>(url, { yaml: from.current, form: next })
        if (mine !== turn.current) return
        written.current = r.yaml
        setErr(null)
        onYaml(r.yaml)
        onBusy(false)
      } catch (e) { if (mine === turn.current) setErr((e as Error).message) }
    }, 300)
  }
  useEffect(() => () => window.clearTimeout(timer.current), [])

  if (!form) return err ? <ErrorBox error={err} /> : <Loading />
  const set = (patch: Partial<Form>) => put({ ...form, ...patch })
  const setTable = (t: number, patch: Partial<Form['tables'][number]>) => set({ tables: form.tables.map((x, i) => (i === t ? { ...x, ...patch } : x)) })
  const setCol = (t: number, c: number, patch: Partial<Col>) => setTable(t, { columns: form.tables[t].columns.map((x, i) => (i === c ? { ...x, ...patch } : x)) })
  const says = (r: Rule) => (r.locked ? r.text : `${METRICS.find(([m]) => m === r.metric)?.[1] ?? r.metric} ${OPERATORS.find(([o]) => o === r.operator)?.[1] ?? r.operator} ${r.value}${r.unit === 'percent' ? '%' : ''}`)
  return (
    <fieldset className="cf" disabled={disabled}>
      <ErrorBox error={err && `Not taken over yet: ${err}`} />
      <div className="grid g3">
        <label>Status<select value={form.status} onChange={(e) => set({ status: e.target.value })}>{[...STATUSES, ...(STATUSES.some(([s]) => s === form.status) ? [] : [[form.status, form.status || 'Choose']])].map(([s, l]) => <option key={s} value={s}>{l}</option>)}</select></label>
        <label>Version<input value={form.version} onChange={(e) => set({ version: e.target.value })} placeholder="1.0.0" /></label>
        <label>Domain<Combobox freeText whole ariaLabel="Domain" value={form.domain} onChange={(v) => set({ domain: v })} options={opts(picks?.domains)} placeholder="Pick or type a domain" /></label>
        <label>Owner<Combobox freeText whole ariaLabel="Owner" value={form.owner} onChange={(v) => set({ owner: v })} options={ownerOptions(picks)} placeholder="Who answers for it" /></label>
        <label>Team<Combobox freeText whole ariaLabel="Team" value={form.team} onChange={(v) => set({ team: v })} options={opts(picks?.teams)} placeholder="Pick or type a team" /></label>
        <div><span className="cf-label">Data is never older than</span>
          <div className="row" style={{ flexWrap: 'nowrap' }}>
            <input aria-label="Data is never older than" inputMode="numeric" value={form.freshness?.value ?? ''} placeholder="No promise" onChange={(e) => set({ freshness: e.target.value.trim() ? { value: e.target.value.trim(), unit: form.freshness?.unit ?? 'h' } : null })} />
            <select aria-label="Unit" value={form.freshness?.unit ?? 'h'} disabled={!form.freshness} onChange={(e) => set({ freshness: { value: form.freshness!.value, unit: e.target.value } })}>{[['m', 'minutes'], ['h', 'hours'], ['d', 'days'], ...(form.freshness && !['m', 'h', 'd'].includes(form.freshness.unit) ? [[form.freshness.unit, form.freshness.unit]] : [])].map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>
          </div></div>
      </div>
      <label>What the data is for<textarea rows={2} value={form.purpose} onChange={(e) => set({ purpose: e.target.value })} /></label>
      <label>Known limits<textarea rows={2} value={form.limitations} onChange={(e) => set({ limitations: e.target.value })} placeholder="For example: refunds arrive a day later" /></label>
      <div><span className="cf-label">Where to ask for help</span>
        {form.support.map((s, i) => (
          <div key={i} className="row" style={{ marginBottom: 6 }}>
            <input style={{ flex: 1 }} aria-label="Channel" value={s.channel} placeholder="#data-help or a name" onChange={(e) => set({ support: form.support.map((x, j) => (j === i ? { ...x, channel: e.target.value } : x)) })} />
            <input style={{ flex: 2 }} aria-label="Address" value={s.url} placeholder="https://… or mailto:…" onChange={(e) => set({ support: form.support.map((x, j) => (j === i ? { ...x, url: e.target.value } : x)) })} />
            <button type="button" className="ghost" aria-label="Remove this place" onClick={() => set({ support: form.support.filter((_, j) => j !== i) })}>×</button>
          </div>
        ))}
        <button type="button" className="link" onClick={() => set({ support: [...form.support, { channel: '', url: '' }] })}>Add a place to ask</button></div>
      {form.tables.map((t, ti) => (
        <div key={ti}>
          <h3>{t.name}</h3>
          <div className="table-wrap"><table>
            <thead><tr><th>Column</th><th>Type</th><th>Always filled</th><th>Unique</th><th>Sensitivity</th><th>Rules</th><th /></tr></thead>
            <tbody>{t.columns.map((c, ci) => {
              const id = `${ti}.${ci}`, on = open === id
              return [
                <tr key={id}>
                  <td><input aria-label={`Name of column ${ci + 1}`} className="mono" value={c.name} onChange={(e) => setCol(ti, ci, { name: e.target.value })} /></td>
                  <td><select aria-label={`Type of ${c.name}`} value={c.type} title={c.warehouse_type} onChange={(e) => setCol(ti, ci, { type: e.target.value })}><option value="">{c.warehouse_type || 'not set'}</option>{TYPES.map((x) => <option key={x}>{x}</option>)}</select></td>
                  <td><input type="checkbox" aria-label={`${c.name} is always filled`} checked={c.required} onChange={(e) => setCol(ti, ci, { required: e.target.checked })} /></td>
                  <td><input type="checkbox" aria-label={`${c.name} is unique`} checked={c.unique} onChange={(e) => setCol(ti, ci, { unique: e.target.checked })} /></td>
                  <td><select aria-label={`Sensitivity of ${c.name}`} value={c.sensitivity} onChange={(e) => setCol(ti, ci, { sensitivity: e.target.value })}><option value="">none</option>{[...LEVELS, ...(c.sensitivity && !LEVELS.includes(c.sensitivity) ? [c.sensitivity] : [])].map((l) => <option key={l}>{l}</option>)}</select></td>
                  <td>{c.rules.length ? c.rules.map((r, i) => <div key={i} className="sub">{says(r)}</div>) : <span className="sub">–</span>}</td>
                  <td style={{ whiteSpace: 'nowrap' }}><button type="button" className="link" aria-expanded={on} aria-label={`Meaning and rules of ${c.name}`} onClick={() => setOpen(on ? null : id)}>{on ? 'Close' : 'More'}</button>
                    <button type="button" className="ghost" aria-label={`Remove column ${c.name}`} onClick={() => { setOpen(null); setTable(ti, { columns: t.columns.filter((_, i) => i !== ci) }) }}>×</button></td>
                </tr>,
                on && <tr key={`${id}+`}><td colSpan={7}>
                  <label>What it means<input value={c.description} onChange={(e) => setCol(ti, ci, { description: e.target.value })} /></label>
                  <Rules of={c.name} rules={c.rules} onChange={(rules) => setCol(ti, ci, { rules })} />
                </td></tr>,
              ]
            })}</tbody>
          </table></div>
          <button type="button" className="link" onClick={() => setTable(ti, { columns: [...t.columns, { name: '', type: 'string', description: '', required: false, unique: false, key: false, sensitivity: '', rules: [] }] })}>Add a column</button>
          <Rules table of={t.name} rules={t.rules} onChange={(rules) => setTable(ti, { rules })} />
        </div>
      ))}
    </fieldset>
  )
}
