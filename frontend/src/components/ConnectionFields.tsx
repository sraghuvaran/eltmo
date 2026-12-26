// The warehouse connection form fields, shared by the Connections page and the setup wizard.
export interface FieldSpec {
  name: string
  label: string
  kind: 'text' | 'number' | 'password' | 'select' | 'json'
  required: boolean
  default: string | number
  help: string | null
  options: string[] | null
  show_when: Record<string, string[]> | null
  secret: boolean
}

export const visible = (f: FieldSpec, values: Record<string, unknown>) =>
  !f.show_when || Object.entries(f.show_when).every(([k, allowed]) => allowed.includes(String(values[k] ?? '')))

/** The field values to send: only the fields that show for the chosen options. */
export const visibleValues = (spec: FieldSpec[], values: Record<string, unknown>) =>
  Object.fromEntries(Object.entries(values).filter(([k]) => {
    const f = spec.find((x) => x.name === k)
    return !f || visible(f, values)
  }))

export default function ConnectionFields({ spec, values, onChange, isNew }: {
  spec: FieldSpec[]
  values: Record<string, unknown>
  onChange: (values: Record<string, unknown>) => void
  isNew: boolean
}) {
  return (
    <>
      {spec.filter((f) => visible(f, values)).map((f) => {
        const value = String(values[f.name] ?? '')
        const set = (v: string) => onChange({ ...values, [f.name]: v })
        const keep = f.secret && !isNew ? 'unchanged' : ''
        return (
          <div className="field" key={f.name}>
            <label>{f.label}{f.required ? ' *' : ''}</label>
            {f.kind === 'select' ? (
              <select value={value} onChange={(e) => set(e.target.value)}>
                {(f.options ?? []).map((o) => <option key={o} value={o}>{o || '(default)'}</option>)}
              </select>
            ) : f.kind === 'json' ? (
              <textarea className="mono" rows={6} value={value} placeholder={keep || '{ "type": "service_account", ... }'}
                onChange={(e) => set(e.target.value)} />
            ) : (
              <input type={f.kind === 'password' ? 'password' : 'text'} value={value} placeholder={keep}
                onChange={(e) => set(e.target.value)} />
            )}
            {f.help && <div className="hint">{f.help}</div>}
            {f.secret && f.kind !== 'json' && <div className="hint">Stored encrypted by Eltmo, never written to profiles.yml. Or give a vault reference: <span className="mono">{'${vault:secret/data/dbt#password}'}</span>, <span className="mono">{'${aws-sm:name#key}'}</span> or <span className="mono">{'${azure-kv:vault/secret}'}</span>.</div>}
          </div>
        )
      })}
    </>
  )
}
