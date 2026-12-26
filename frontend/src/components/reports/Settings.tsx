import { useEffect, useState } from 'react'
import Combobox from '../Combobox'
import { fieldName, optionsOf, type Attribute, type Catalog, type Field, type Shape } from './model'

type Change = (v: unknown) => void

const isColor = (name: string) => /(^|_)color$/.test(name)
const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b)

/** Anything without a form of its own: the value as JSON. */
function Json({ value, onChange, label }: { value: unknown; onChange: Change; label: string }) {
  const [text, setText] = useState(value === undefined ? '' : JSON.stringify(value, null, 1))
  const [bad, setBad] = useState(false)
  const [seen, setSeen] = useState(value)
  if (!same(seen, value)) { setSeen(value); if (!bad) setText(value === undefined ? '' : JSON.stringify(value, null, 1)) }
  const edit = (t: string) => {
    setText(t)
    try { const v = t.trim() ? JSON.parse(t) : undefined; setBad(false); setSeen(v); onChange(v) } catch { setBad(true) }
  }
  return <><textarea className="mono" aria-label={label} rows={2} value={text} placeholder='{"name": "value"}' onChange={(e) => edit(e.target.value)} />{bad && <div className="sub cb-bad">This is not finished JSON yet.</div>}</>
}

/** A short list as comma-separated text. Kept as typed until it changes from outside. */
function Words({ value, onChange, label, number }: { value: unknown; onChange: Change; label: string; number: boolean }) {
  const show = (v: unknown) => (Array.isArray(v) ? v.map(String).join(', ') : v === undefined ? '' : String(v))
  const [text, setText] = useState(show(value))
  const read = (t: string) => { const l = t.split(',').map((x) => x.trim()).filter(Boolean).map((x) => (number && x !== '' && !isNaN(+x) ? +x : x)); return l.length ? l : undefined }
  useEffect(() => { setText((t) => (same(read(t), value) ? t : show(value))) }, [value]) // eslint-disable-line react-hooks/exhaustive-deps
  return <input aria-label={label} value={text} placeholder="a, b, c" onChange={(e) => { setText(e.target.value); onChange(read(e.target.value)) }} />
}

export function Setting({ catalog, field, value, onChange, label = fieldName(field.name) }: { catalog: Catalog; field: Field & Partial<Attribute>; value: unknown; onChange: Change; label?: string }) {
  const options = optionsOf(catalog, field)
  const plain = value === undefined || typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean'
  const variable = typeof value === 'object' && value !== null && '$raw' in value ? String((value as { $raw: string }).$raw) : null
  if (variable) return <div className="row"><code style={{ flex: 1 }}>{variable}</code><button className="icon" aria-label={`Clear ${label}`} onClick={() => onChange(undefined)}>✕</button></div>
  if (field.kind === 'bool' && (plain || value === null)) {
    const usual = field.default === undefined ? 'Default' : field.default ? 'Default (yes)' : 'Default (no)'
    const extra = typeof value === 'string' ? value : null
    return <select aria-label={label} value={value === undefined ? '' : String(value)} onChange={(e) => onChange(e.target.value === '' ? undefined : e.target.value === 'true' ? true : e.target.value === 'false' ? false : e.target.value)}>
      <option value="">{usual}</option><option value="true">Yes</option><option value="false">No</option>{field.name === 'stacked' && <option value="100%">As 100%</option>}{extra && extra !== '100%' && <option>{extra}</option>}</select>
  }
  if (options && field.kind !== 'list' && field.kind !== 'object' && plain) {
    const all = options.map(String)
    if (field.kind === 'enum' || (all.length <= 12 && (value === undefined || all.includes(String(value))))) return (
      <select aria-label={label} value={value === undefined ? '' : String(value)} onChange={(e) => onChange(e.target.value === '' ? undefined : options[all.indexOf(e.target.value)] ?? e.target.value)}>
        <option value="">{field.default !== undefined ? `Default (${String(field.default).replace(/_/g, ' ')})` : 'Default'}</option>
        {value !== undefined && !all.includes(String(value)) && <option>{String(value)}</option>}
        {all.map((o) => <option key={o} value={o}>{o.replace(/_/g, ' ')}</option>)}
      </select>
    )
    return <Combobox freeText whole ariaLabel={label} placeholder={field.default !== undefined ? String(field.default) : 'Default'} value={value === undefined ? '' : String(value)} onChange={(v) => onChange(v || undefined)} options={all.map((o) => ({ value: o, label: o }))} />
  }
  if (field.kind === 'number' && plain) return <input type="number" step="any" aria-label={label} value={value === undefined ? '' : String(value)} placeholder={field.default !== undefined ? String(field.default) : ''} onChange={(e) => onChange(e.target.value === '' ? undefined : +e.target.value)} />
  if (field.kind === 'text' && plain) {
    const text = value === undefined ? '' : String(value)
    if (isColor(field.name)) return <div className="row"><input type="color" className="cb-swatch" aria-label={`${label}: pick`} value={/^#[0-9a-f]{6}$/i.test(text) ? text : '#17694f'} onChange={(e) => onChange(e.target.value)} /><input aria-label={label} value={text} placeholder={field.default !== undefined ? String(field.default) : 'Default'} onChange={(e) => onChange(e.target.value || undefined)} /></div>
    return <input aria-label={label} value={text} placeholder={field.default !== undefined ? String(field.default) : ''} onChange={(e) => onChange(e.target.value || undefined)} />
  }
  if (field.kind === 'object' && (value === undefined || (typeof value === 'object' && !Array.isArray(value)))) return <Group catalog={catalog} fields={field.fields!} value={value as Record<string, unknown> | undefined} onChange={onChange} label={label} />
  if (field.kind === 'list' && (value === undefined || Array.isArray(value))) {
    const of = field.of as Shape
    if (of.kind === 'object') return <Many catalog={catalog} fields={of.fields!} value={(value as Record<string, unknown>[]) ?? []} onChange={onChange} label={label} />
    if (value === undefined || (value as unknown[]).every((v) => typeof v === 'string' || typeof v === 'number')) return <Words value={value} onChange={onChange} label={label} number={of.kind === 'number'} />
  }
  if (field.kind === 'list' && options && typeof value === 'string') return <Words value={value} onChange={(v) => onChange(Array.isArray(v) && v.length === 1 && options.includes(v[0]) ? v[0] : v)} label={label} number={false} />
  if (field.kind === 'any' && plain) return <input aria-label={label} value={value === undefined ? '' : String(value)} onChange={(e) => onChange(e.target.value || undefined)} />
  return <Json value={value} onChange={onChange} label={label} />
}

function Group({ catalog, fields, value, onChange, label }: { catalog: Catalog; fields: Field[]; value: Record<string, unknown> | undefined; onChange: Change; label: string }) {
  const set = (name: string, v: unknown) => {
    const next = { ...value, [name]: v }
    for (const k of Object.keys(next)) if (next[k] === undefined) delete next[k]
    onChange(Object.keys(next).length ? next : undefined)
  }
  return (
    <details className="cb-group" open={value !== undefined || undefined}>
      <summary>{value === undefined ? 'Not set' : `${Object.keys(value).length} set`}</summary>
      {fields.map((f) => <Labelled key={f.name} field={f}><Setting catalog={catalog} field={f} value={value?.[f.name]} onChange={(v) => set(f.name, v)} label={`${label}: ${fieldName(f.name)}`} /></Labelled>)}
    </details>
  )
}

function Many({ catalog, fields, value, onChange, label }: { catalog: Catalog; fields: Field[]; value: Record<string, unknown>[]; onChange: Change; label: string }) {
  return (
    <div>
      {value.map((one, i) => (
        <div className="cb-part" key={i}>
          <div className="spread"><b>{i + 1}</b><button className="icon" aria-label={`Remove ${label} ${i + 1}`} onClick={() => { const n = value.filter((_, j) => j !== i); onChange(n.length ? n : undefined) }}>✕</button></div>
          {fields.map((f) => <Labelled key={f.name} field={f}><Setting catalog={catalog} field={f} value={one[f.name]} label={`${label} ${i + 1}: ${fieldName(f.name)}`}
            onChange={(v) => onChange(value.map((x, j) => { if (j !== i) return x; const n = { ...x, [f.name]: v }; if (v === undefined) delete n[f.name]; return n }))} /></Labelled>)}
        </div>
      ))}
      <button className="link" onClick={() => onChange([...value, {}])}>Add one</button>
    </div>
  )
}

export function Labelled({ field, children }: { field: Field; children: React.ReactNode }) {
  return <div className="cb-set"><div className="cb-name" title={field.help}>{fieldName(field.name)}{field.help && <span className="cb-help" aria-hidden> ?</span>}</div><div className="cb-value">{children}</div></div>
}
