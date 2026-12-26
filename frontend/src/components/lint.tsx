import { Fragment, useEffect, useState } from 'react'
import { api } from '../api'
import { ErrorBox, useApi } from './common'

export interface LintViolation {
  line: number; col?: number; end_line?: number | null; end_col?: number | null
  code: string; name?: string; message: string; warning: boolean; fixable: boolean
  explain: string; hint: string; docs?: string
}
export interface LintFile { file: string; count: number; fixable: number; violations: LintViolation[] }
export interface LintRuleCount { code: string; count: number; fixable: number; explain: string; hint: string; name?: string; docs?: string }
export interface LintSummary {
  files: LintFile[]; total: number; checked: number; fixable: number; by_rule: LintRuleCount[]
  dialect?: string; own_config?: boolean; error?: string
}

/** One violation, explained: what it is, why it matters, how to fix it. Click a row to read more. */
export function ViolationRows({ file, violations, onGo, onFixRule, colSpan = 4 }: {
  file?: string
  violations: LintViolation[]
  onGo?: (v: LintViolation) => void
  onFixRule?: (code: string) => void
  colSpan?: number
}) {
  const [open, setOpen] = useState<string | null>(null)
  return (
    <>
      {violations.map((v, i) => {
        const id = `${file}:${i}`
        return (
          <Fragment key={id}>
            <tr className="clickable" onClick={() => { setOpen(open === id ? null : id); onGo?.(v) }}>
              <td className="mono sub" style={{ width: 70 }}>{v.line}:{v.col ?? 1}</td>
              <td style={{ width: 70 }}><span className={`badge ${v.warning ? 'b-warn' : 'b-bad'}`}>{v.code}</span></td>
              <td>{v.message}</td>
              <td className="sub" style={{ width: 70 }}>{v.fixable ? 'fixable' : ''}</td>
            </tr>
            {open === id && (
              <tr className="lint-why">
                <td />
                <td colSpan={colSpan - 1}>
                  <div><b>What it means:</b> {v.explain}</div>
                  <div><b>How to fix:</b> {v.hint}</div>
                  <div className="row" style={{ gap: 12, marginTop: 4 }}>
                    {v.fixable && onFixRule && <button onClick={(e) => { e.stopPropagation(); onFixRule(v.code) }}>Fix every {v.code} here</button>}
                    {v.docs && <a href={v.docs} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()}>SQLFluff docs for {v.code}</a>}
                  </div>
                </td>
              </tr>
            )}
          </Fragment>
        )
      })}
    </>
  )
}

/** The rules behind a lint run, most common first, each with its explanation. */
export function RuleSummary({ rules, onFix }: { rules: LintRuleCount[]; onFix?: (code: string) => void }) {
  return (
    <table>
      <thead><tr><th>Rule</th><th>Count</th><th>What it means and how to fix it</th>{onFix && <th />}</tr></thead>
      <tbody>
        {rules.map((r) => (
          <tr key={r.code}>
            <td className="mono">{r.code}</td><td>{r.count}</td>
            <td><div>{r.explain}</div><div className="sub">{r.hint}</div></td>
            {onFix && <td>{r.fixable > 0 && <button onClick={() => onFix(r.code)}>Fix {r.fixable}</button>}</td>}
          </tr>
        ))}
      </tbody>
    </table>
  )
}

/** SQL style results of a CI run. */
export function LintReport({ lint }: { lint: LintSummary }) {
  if (lint.error) return <div className="error">The SQL style check could not run: {lint.error}</div>
  if (!lint.total) return <p style={{ margin: 0 }}>No SQL style problems in the {lint.checked} changed models.</p>
  return (
    <div className="stack">
      <div className="sub">{lint.total} problems in {lint.files.length} files ({lint.fixable} fixable automatically). Check out the branch in Eltmo and use Code quality, Fix all fixable.</div>
      <RuleSummary rules={lint.by_rule} />
      <table className="lint-table">
        <tbody>
          {lint.files.map((f) => (
            <Fragment key={f.file}>
              <tr><td colSpan={4} className="mono"><b>{f.file}</b> <span className="sub">({f.count})</span></td></tr>
              <ViolationRows file={f.file} violations={f.violations} />
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  )
}

// ---- the team's rules --------------------------------------------------------------------------------

interface RuleInfo { code: string; name: string; summary: string; group: string; explain: string; hint: string }
interface Form { dialect: string; templater: string; max_line_length: number; tab_space_size: number; keyword_case: string; exclude_rules: string[]; rules: string[] }
interface Config {
  exists: boolean; text: string; form: Form | null; form_error: string | null; ignore: string; other_config: string[]
  dialects: string[]; templaters: string[]; keyword_cases: string[]; rules: RuleInfo[]; default_text: string
}

/** Edit the project's .sqlfluff: the rules every developer, CI run and job lints with. */
export function LintRules({ base, canEdit, onSaved }: { base: string; canEdit: boolean; onSaved?: () => void }) {
  const { data, error, reload } = useApi<Config>(`${base}/lint/config`)
  const [form, setForm] = useState<Form | null>(null)
  const [text, setText] = useState('')
  const [ignore, setIgnore] = useState('')
  const [mode, setMode] = useState<'form' | 'text'>('form')
  const [filter, setFilter] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)

  useEffect(() => {
    if (!data) return
    setForm(data.form); setText(data.text); setIgnore(data.ignore)
    if (!data.form) setMode('text')
  }, [data])
  if (!data) return <ErrorBox error={error} />

  const save = async (payload: Record<string, unknown>) => {
    setBusy(true); setErr(null); setNote(null)
    try {
      await api.put(`${base}/lint/config`, { ...payload, ignore })
      setNote('Saved to .sqlfluff in your workspace. Commit it from the Git page so the whole team gets these rules.')
      reload(); onSaved?.()
    } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const reset = async () => {
    if (!window.confirm('Delete the project .sqlfluff and go back to Eltmo defaults?')) return
    setBusy(true); setErr(null)
    try { await api.del(`${base}/lint/config`); setNote('Back to the defaults.'); reload(); onSaved?.() } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const off = new Set(form?.exclude_rules ?? [])
  const only = form?.rules ?? []
  const toggle = (code: string) => {
    if (!form) return
    const next = new Set(form.exclude_rules)
    if (next.has(code)) next.delete(code); else next.add(code)
    setForm({ ...form, exclude_rules: [...next] })
  }
  const set = (patch: Partial<Form>) => form && setForm({ ...form, ...patch })
  const rules = data.rules.filter((r) => !filter || (r.code + r.name + r.summary).toLowerCase().includes(filter.toLowerCase()))

  return (
    <div>
      <p className="hint" style={{ marginTop: 0 }}>
        {data.exists ? 'These rules are saved in the project\'s .sqlfluff, so every developer, pull request check and job uses them.' : 'The project has no .sqlfluff yet, so Eltmo\'s defaults apply. Change anything below and save to create one in the repo.'}
        {data.other_config.length > 0 && <> SQLFluff settings were also found in {data.other_config.join(', ')}; a .sqlfluff overrides them.</>}
      </p>
      <div className="tabs" style={{ marginBottom: 10 }}>
        <button className={mode === 'form' ? 'on' : ''} disabled={!data.form} onClick={() => setMode('form')}>Settings</button>
        <button className={mode === 'text' ? 'on' : ''} onClick={() => setMode('text')}>.sqlfluff text</button>
      </div>
      {mode === 'form' && form && (
        <>
          <div className="grid" style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(190px, 1fr))', gap: 12 }}>
            <div className="field"><label>SQL dialect</label>
              <select disabled={!canEdit} value={form.dialect} onChange={(e) => set({ dialect: e.target.value })}>
                {!form.dialect && <option value="">(warehouse default)</option>}
                {data.dialects.map((d) => <option key={d}>{d}</option>)}
              </select></div>
            <div className="field"><label>Templater</label>
              <select disabled={!canEdit} value={form.templater} onChange={(e) => set({ templater: e.target.value })}>
                {data.templaters.map((d) => <option key={d}>{d}</option>)}
              </select>
              <div className="hint">jinja is fast and needs no warehouse. dbt gives exact compiled SQL but needs sqlfluff-templater-dbt and a connection.</div></div>
            <div className="field"><label>Keyword case</label>
              <select disabled={!canEdit} value={form.keyword_case} onChange={(e) => set({ keyword_case: e.target.value })}>
                {data.keyword_cases.map((d) => <option key={d}>{d}</option>)}
              </select></div>
            <div className="field"><label>Max line length</label>
              <input disabled={!canEdit} value={form.max_line_length} onChange={(e) => set({ max_line_length: Number(e.target.value.replace(/\D/g, '') || 0) })} /></div>
            <div className="field"><label>Indent size (spaces)</label>
              <input disabled={!canEdit} value={form.tab_space_size} onChange={(e) => set({ tab_space_size: Number(e.target.value.replace(/\D/g, '') || 0) })} /></div>
          </div>
          <h3 style={{ marginBottom: 4 }}>Rules</h3>
          <div className="hint" style={{ marginBottom: 6 }}>Untick a rule to switch it off for the team. {only.length > 0 && <>This project limits linting to: <span className="mono">{only.join(', ')}</span>. Edit that in the text view.</>}</div>
          <input placeholder="Filter rules, e.g. LT or capitalisation" value={filter} onChange={(e) => setFilter(e.target.value)} style={{ marginBottom: 6 }} />
          <div style={{ maxHeight: 320, overflow: 'auto' }}>
            <table>
              <tbody>
                {rules.map((r) => (
                  <tr key={r.code}>
                    <td style={{ width: 28 }}><input type="checkbox" disabled={!canEdit} checked={!off.has(r.code)} onChange={() => toggle(r.code)} /></td>
                    <td className="mono" style={{ width: 60 }}>{r.code}</td>
                    <td><div>{r.summary}</div><div className="sub">{r.hint}</div></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      {mode === 'text' && (
        <textarea className="mono" rows={16} style={{ width: '100%' }} disabled={!canEdit} value={text} onChange={(e) => setText(e.target.value)} spellCheck={false} />
      )}
      <div className="field" style={{ marginTop: 10 }}>
        <label>Files to skip (.sqlfluffignore)</label>
        <textarea className="mono" rows={3} style={{ width: '100%' }} disabled={!canEdit} placeholder={'one pattern per line, e.g.\nmodels/legacy/'} value={ignore} onChange={(e) => setIgnore(e.target.value)} />
      </div>
      {err && <div className="error" style={{ margin: '8px 0' }}>{err}</div>}
      {note && <div className="notice" style={{ margin: '8px 0' }}>{note}</div>}
      {canEdit && (
        <div className="row" style={{ gap: 8 }}>
          <button className="primary" disabled={busy} onClick={() => save(mode === 'form' && form ? { form } : { text })}>{busy ? 'Saving…' : 'Save rules'}</button>
          {data.exists && <button disabled={busy} onClick={reset}>Reset to defaults</button>}
          {mode === 'form' && <span className="hint">Saving from Settings keeps other sections of the file but drops comments.</span>}
        </div>
      )}
    </div>
  )
}
