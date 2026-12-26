import Icon from './Icon'
export interface EnvVar { name: string; value: string; secret: boolean }

/** Rows of NAME / value / secret, used for environments, jobs and a developer's own variables. */
export default function EnvVarsEditor({ value, onChange, hint }: { value: EnvVar[]; onChange: (v: EnvVar[]) => void; hint?: string }) {
  const patch = (i: number, p: Partial<EnvVar>) => onChange(value.map((x, j) => (j === i ? { ...x, ...p } : x)))
  return (
    <div>
      <div className="hint" style={{ marginBottom: 6 }}>
        {hint ?? <>Read in dbt with <span className="mono">{"{{ env_var('NAME') }}"}</span>.</>} Secrets are encrypted, never shown again, and hidden in run logs.
      </div>
      {value.length > 0 && (
        <div className="envvars">
          {value.map((v, i) => (
            <div key={i} style={{ display: 'contents' }}>
              <input className="mono" placeholder="NAME" value={v.name} onChange={(e) => patch(i, { name: e.target.value.toUpperCase() })} />
              <input className="mono" type={v.secret ? 'password' : 'text'} placeholder="value" value={v.value} onChange={(e) => patch(i, { value: e.target.value })} />
              <label className="row chk"><input type="checkbox" checked={v.secret} onChange={(e) => patch(i, { secret: e.target.checked })} /> secret</label>
              <button type="button" className="ghost" onClick={() => onChange(value.filter((_, j) => j !== i))}>✕</button>
            </div>
          ))}
        </div>
      )}
      <button type="button" style={{ marginTop: 6 }} onClick={() => onChange([...value, { name: '', value: '', secret: false }])}><Icon name="plus" size={14} /> Variable</button>
    </div>
  )
}
