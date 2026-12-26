import { Fragment, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, qs } from '../api'
import { useSession } from '../components/auth'
import { Empty, ErrorBox, NeedsArtifacts, useApi, Loading } from '../components/common'
import Icon from '../components/Icon'
import { LintRules, RuleSummary, ViolationRows, type LintSummary } from '../components/lint'

interface Finding { rule: string; category: string; severity: 'error' | 'warn' | 'info'; unique_id: string; name: string; path: string | null; message: string }
interface Checks {
  available: boolean
  summary: { models: number; sources: number; doc_coverage: number; test_coverage: number; column_doc_coverage: number | null; errors: number; warnings: number; infos: number }
  by_rule: { rule: string; count: number; category: string; severity: string; message: string }[]
  findings: Finding[]
}
const SEV: Record<string, string> = { error: 'b-bad', warn: 'b-warn', info: 'b-info' }

export default function Quality() {
  const { projectId } = useParams()
  const base = `/api/projects/${projectId}`
  const { can } = useSession()
  const { data: checks, error } = useApi<Checks>(`${base}/checks`)
  const [rule, setRule] = useState('')
  const [lint, setLint] = useState<LintSummary | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [open, setOpen] = useState<string | null>(null)

  const [showRules, setShowRules] = useState(false)
  const [fixMsg, setFixMsg] = useState<string | null>(null)
  const fix = async (rules?: string[]) => {
    const what = rules ? `every fixable ${rules.join(', ')} problem` : 'every fixable problem'
    if (!window.confirm(`Apply SQLFluff's fixes for ${what} to the model files in your workspace? Review the diff on the Git page before you commit.`)) return
    setBusy(true); setErr(null); setFixMsg(null)
    try {
      const r = await api.post<{ changed: string[]; checked: number }>(`${base}/lint/fix/project`, { rules })
      setFixMsg(r.changed.length ? `Fixed ${r.changed.length} files. Review them on the Git page.` : 'Nothing to fix.')
      setLint(await api.get<LintSummary>(`${base}/lint/project`))
    } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const runLint = async () => {
    setBusy(true); setErr(null)
    try { setLint(await api.get<LintSummary>(`${base}/lint/project`)) } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const shown = checks?.findings.filter((f) => !rule || f.rule === rule) ?? []
  const s = checks?.summary

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Code quality</h1>
          <div className="sub">Best-practice checks on the project's structure, docs and tests, and SQL style with SQLFluff.</div>
        </div>
      </div>
      <ErrorBox error={error || err} />
      {!checks && !error && <Loading />}
      {checks && !checks.available && <NeedsArtifacts projectId={Number(projectId)} />}
      {s && checks?.available && (
        <>
          <div className="impact-stats" style={{ marginBottom: 16 }}>
            <div><b>{s.models}</b><span>models</span></div>
            <div><b>{s.doc_coverage}%</b><span>models documented</span></div>
            <div><b>{s.column_doc_coverage ?? '–'}{s.column_doc_coverage !== null && '%'}</b><span>columns documented</span></div>
            <div><b>{s.test_coverage}%</b><span>models tested</span></div>
            <div><b style={{ color: s.errors ? 'var(--bad)' : undefined }}>{s.errors}</b><span>errors</span></div>
            <div><b>{s.warnings}</b><span>warnings</span></div>
            <div><b>{s.infos}</b><span>suggestions</span></div>
          </div>
          <div className="grid" style={{ gridTemplateColumns: '300px 1fr', marginBottom: 16 }}>
            <div className="panel" style={{ padding: 0, alignSelf: 'start' }}>
              <h3 style={{ padding: '12px 14px 0' }}>Rules</h3>
              <table>
                <tbody>
                  <tr className={'clickable' + (!rule ? ' on' : '')} onClick={() => setRule('')}><td><b>All findings</b></td><td>{checks.findings.length}</td></tr>
                  {checks.by_rule.map((r) => (
                    <tr key={r.rule} className={'clickable' + (rule === r.rule ? ' on' : '')} onClick={() => setRule(r.rule)} title={r.message}>
                      <td><span className={`badge ${SEV[r.severity]}`} style={{ marginRight: 6 }}>{r.severity}</span>{r.message}</td>
                      <td>{r.count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="panel" style={{ padding: 0, minWidth: 0, maxHeight: 560, overflow: 'auto' }}>
              {shown.length === 0 ? <Empty>No findings. Nice.</Empty> : (
                <table>
                  <thead><tr><th>Node</th><th>Finding</th><th>Category</th><th /></tr></thead>
                  <tbody>
                    {shown.slice(0, 300).map((f, i) => (
                      <tr key={i}>
                        <td><Link className="mono" to={`/p/${projectId}/catalog/${encodeURIComponent(f.unique_id)}`}>{f.name}</Link></td>
                        <td><span className={`badge ${SEV[f.severity]}`} style={{ marginRight: 6 }}>{f.severity}</span>{f.message}</td>
                        <td className="sub" style={{ whiteSpace: 'nowrap' }}>{f.category}</td>
                        <td style={{ whiteSpace: 'nowrap' }}>{f.path && can('developer') && <Link to={`/p/${projectId}/develop${qs({ file: f.path })}`}>Open</Link>}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </div>
        </>
      )}

      <div className="panel">
        <div className="spread">
          <div>
            <h2 style={{ margin: 0 }}>SQL style (SQLFluff)</h2>
            <div className="hint">{lint ? `${lint.checked} files checked in the ${lint.dialect} dialect with ${lint.own_config ? "the project's .sqlfluff" : 'Eltmo defaults'}.` : 'Lint every model in your workspace. Fix a file from the editor with Format.'}</div>
          </div>
          <div className="row" style={{ gap: 8 }}>
            <button onClick={() => setShowRules(!showRules)}>{showRules ? 'Hide rules' : 'Team rules'}</button>
            {can('developer') && !!lint?.fixable && <button disabled={busy} onClick={() => fix()}>Fix all fixable ({lint.fixable})</button>}
          {can('developer') && <button className="primary" disabled={busy} onClick={runLint}><Icon name="check" /> {busy ? 'Working…' : lint ? 'Lint again' : 'Lint project'}</button>}
          </div>
        </div>
        {showRules && <div style={{ marginTop: 12 }}><LintRules base={base} canEdit={can('developer')} onSaved={() => setLint(null)} /></div>}
        {fixMsg && <div className="notice" style={{ marginTop: 8 }}>{fixMsg}</div>}
        {err && <div className="error" style={{ marginTop: 8 }}>{err}</div>}
        {lint && (
          lint.total === 0 ? <p>No SQL style problems.</p> : (
            <div className="grid" style={{ gridTemplateColumns: '1.1fr 1fr', marginTop: 12, maxHeight: 520, overflow: 'auto', alignItems: 'start' }}>
              <RuleSummary rules={lint.by_rule} onFix={can('developer') ? (c) => fix([c]) : undefined} />
              <table>
                <thead><tr><th>File</th><th>Problems</th><th /></tr></thead>
                <tbody>
                  {lint.files.map((f) => (
                    <Fragment key={f.file}>
                      <tr className="clickable" onClick={() => setOpen(open === f.file ? null : f.file)}>
                        <td className="mono">{f.file}</td><td>{f.count}</td>
                        <td style={{ whiteSpace: 'nowrap' }}>{can('developer') && <Link onClick={(e) => e.stopPropagation()} to={`/p/${projectId}/develop${qs({ file: f.file })}`}>Open</Link>}</td>
                      </tr>
                      {open === f.file && <ViolationRows file={f.file} violations={f.violations} colSpan={3} />}
                    </Fragment>
                  ))}
                </tbody>
              </table>
            </div>
          )
        )}
      </div>
    </>
  )
}
