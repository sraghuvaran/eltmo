import { sql } from '@codemirror/lang-sql'
import { EditorState, Prec } from '@codemirror/state'
import { EditorView, keymap } from '@codemirror/view'
import CodeMirror from '@uiw/react-codemirror'
import { useEffect, useMemo, useRef, useState } from 'react'
import { useParams } from 'react-router-dom'
import { api, qs } from '../api'
import { useSession } from '../components/auth'
import { ErrorBox, fmtSecs, useApi } from '../components/common'
import { Splitter, usePane } from '../components/panes'
import { editorTheme } from '../components/editorTheme'
import { dbtCompletions, type CompletionData } from '../components/dbtComplete'
import { AiAsk, AiHow, AiNote, useAi, useAsk } from '../components/ai'

interface Relation { schema: string; name: string; kind: 'table' | 'view'; dbt: { name: string; type: string } | null }
interface SchemaInfo { environment: string; target: string; type: string; relations: Relation[] }
interface Column { name: string; type: string }
interface Result {
  columns: string[]; rows: unknown[][]; row_count: number; limit: number; truncated: boolean; masked?: string[]
  elapsed: number; compiled: string | null; environment: string
}
interface Saved { id: number; name: string; sql: string; shared: boolean; owner: string | null }
interface HistoryItem { id: number; at: string; username: string; status: number; detail: string | null }

const START = '-- Double-click a table on the left to start with it\nselect 1 as example\n'
const cell = (v: unknown) => (v === null || v === undefined ? '∅' : typeof v === 'object' ? JSON.stringify(v) : String(v))
const csvEsc = (v: unknown) => {
  const s = v === null || v === undefined ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v)
  return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
}
const EMPTY_QUERY = (t: string) => !t.trim() || /^select \*\nfrom \{\{ ref\('\w*'\) \}\}\nlimit 100\n$/.test(t)
const quote = (r: Relation) => `${r.schema}.${r.name}`

export default function SqlPage() {
  const treePane = usePane('sql-tree', 260, 160, 640)
  const bottomPane = usePane('sql-bottom', 300, 90, 2000)
  const bottomMax = () => Math.max(120, window.innerHeight - 280)
  const { projectId } = useParams()
  const base = `/api/projects/${projectId}/sql`
  const [text, setText] = useState(() => localStorage.getItem(`eltmo.sql.${projectId}`) ?? START)
  const [limit, setLimit] = useState(1000)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<Result | null>(null)
  const [showCompiled, setShowCompiled] = useState(false)
  const [side, setSide] = useState<'schema' | 'saved' | 'history'>('schema')
  const [filter, setFilter] = useState('')
  const [open, setOpen] = useState<Record<string, Column[] | 'loading'>>({})
  const [current, setCurrent] = useState<Saved | null>(null)
  const { can, user } = useSession()
  const canSave = can('viewer')  // consumers run queries and open shared ones, nothing else
  const view = useRef<EditorView | null>(null)

  const schema = useApi<SchemaInfo>(`${base}/schema`)
  // the first query names a table that exists, so Run works before anything is typed
  const firstModel = schema.data?.relations.find((r) => r.dbt?.type === 'model')?.dbt?.name
  useEffect(() => { if (firstModel) setText((t) => (t === START ? START.replace("''", `'${firstModel}'`) : t)) }, [firstModel])
  const saved = useApi<Saved[]>(`${base}/saved`)
  const history = useApi<HistoryItem[]>(side === 'history' ? `${base}/history` : null, [result, error])
  const completion = useApi<CompletionData>(`/api/projects/${projectId}/ide/completions`)
  const dataRef = useRef<CompletionData | null>(null)
  dataRef.current = completion.data

  useEffect(() => { localStorage.setItem(`eltmo.sql.${projectId}`, text) }, [text, projectId])

  const ai = useAi(projectId)
  const words = useAsk<{ sql: string | null; says: string }>()
  const [question, setQuestion] = useState('')
  const [replaced, setReplaced] = useState<{ before: string; after: string } | null>(null)
  const writeSql = async () => {
    const sent = text
    setReplaced(null)
    const got = await words.ask(`/api/projects/${projectId}/ai/sql`, { question, sql: EMPTY_QUERY(sent) ? '' : sent })
    if (got?.sql) { setText(got.sql); setReplaced({ before: view.current?.state.doc.toString() ?? sent, after: got.sql }) }
  }

  const run = async () => {
    const v = view.current
    const sel = v ? v.state.sliceDoc(v.state.selection.main.from, v.state.selection.main.to) : ''
    setBusy(true); setError(null)
    try {
      setResult(await api.post<Result>(`${base}/run`, { sql: sel.trim() ? sel : text, limit }))
    } catch (e) {
      setResult(null); setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  const runRef = useRef(run)
  runRef.current = run

  const extensions = useMemo(() => [
    sql(),
    editorTheme,
    EditorState.languageData.of(() => [{ autocomplete: dbtCompletions(() => dataRef.current) }]),
    Prec.highest(keymap.of([{ key: 'Mod-Enter', run: () => { runRef.current(); return true } }])),
  ], [])

  const insert = (snippet: string, table = false) => {
    const v = view.current
    if (v && table && EMPTY_QUERY(v.state.doc.toString())) {  // nothing written yet: a query that runs, not a name on its own
      v.dispatch({ changes: { from: 0, to: v.state.doc.length, insert: `select *\nfrom ${snippet}\nlimit 100\n` } })
      v.focus()
      return
    }
    if (!v) { setText((t) => t + snippet); return }
    const at = v.state.selection.main
    v.dispatch({ changes: { from: at.from, to: at.to, insert: snippet }, selection: { anchor: at.from + snippet.length } })
    v.focus()
  }

  const toggle = async (r: Relation) => {
    const key = quote(r)
    if (open[key]) { setOpen(({ [key]: _, ...rest }) => rest); return }
    setOpen((o) => ({ ...o, [key]: 'loading' }))
    try {
      setOpen((o) => ({ ...o, [key]: [] }))
      const cols = await api.get<Column[]>(`${base}/columns${qs({ schema: r.schema, table: r.name })}`)
      setOpen((o) => ({ ...o, [key]: cols }))
    } catch (e) {
      setOpen(({ [key]: _, ...rest }) => rest); setError((e as Error).message)
    }
  }

  const relations = (schema.data?.relations ?? []).filter((r) => quote(r).toLowerCase().includes(filter.toLowerCase()))
  const grouped = relations.reduce<Record<string, Relation[]>>((acc, r) => { (acc[r.schema] ??= []).push(r); return acc }, {})

  const saveQuery = async () => {
    try {
      if (current) {
        const q = await api.put<Saved>(`/api/sql/saved/${current.id}`, { name: current.name, sql: text, shared: current.shared })
        setCurrent(q)
      } else {
        const name = window.prompt('Name this query')
        if (!name?.trim()) return
        setCurrent(await api.post<Saved>(`${base}/saved`, { name, sql: text, shared: false }))
      }
      saved.reload()
    } catch (e) { setError((e as Error).message) }
  }
  const toggleShared = async (q: Saved) => {
    try { await api.put(`/api/sql/saved/${q.id}`, { name: q.name, sql: q.sql, shared: !q.shared }); saved.reload(); if (current?.id === q.id) setCurrent({ ...q, shared: !q.shared }) }
    catch (e) { setError((e as Error).message) }
  }
  const remove = async (q: Saved) => {
    if (!window.confirm(`Delete "${q.name}"?`)) return
    try { await api.del(`/api/sql/saved/${q.id}`); if (current?.id === q.id) setCurrent(null); saved.reload() }
    catch (e) { setError((e as Error).message) }
  }
  const load = (q: Saved) => { setCurrent(q); setText(q.sql); view.current?.focus() }

  const download = () => {
    if (!result) return
    const body = [result.columns.map(csvEsc).join(','), ...result.rows.map((r) => r.map(csvEsc).join(','))].join('\n')
    const a = document.createElement('a')
    a.href = URL.createObjectURL(new Blob([body], { type: 'text/csv' }))
    a.download = `${(current?.name ?? 'query').replace(/[^\w-]+/g, '_')}.csv`
    a.click()
    URL.revokeObjectURL(a.href)
  }

  const env = schema.data?.environment
  return (
    <div className="ide">
      <div className="ide-head">
        <div>
          <h1>SQL</h1>
          <div className="sub">
            Read-only queries on <b>{env ?? 'the selected environment'}</b>{schema.data ? ` (${schema.data.type}, target ${schema.data.target})` : ''}.
            {' '}Use <code>{'{{ ref() }}'}</code> and <code>{'{{ source() }}'}</code>. <kbd>Ctrl</kbd>+<kbd>Enter</kbd> runs the selection, or everything. Every run is audited.
          </div>
        </div>
      </div>
      <div className="ide-body" style={{ gridTemplateColumns: treePane.collapsed ? '0 9px minmax(0, 1fr)' : `${treePane.size}px 9px minmax(0, 1fr)` }}>
        <div className="ide-tree">
          <div className="ide-tree-head">
            <div className="seg">
              {(['schema', 'saved', 'history'] as const).filter((s) => s !== 'history' || canSave).map((s) => (
                <button key={s} className={side === s ? 'on' : ''} onClick={() => setSide(s)}>{s === 'schema' ? 'Tables' : s === 'saved' ? 'Saved' : 'History'}</button>
              ))}
            </div>
            {side === 'schema' && <button className="icon" onClick={schema.reload} title="Reload tables">↻</button>}
          </div>
          {side === 'schema' && (
            <>
              <input className="tree-filter" placeholder="Filter tables" value={filter} onChange={(e) => setFilter(e.target.value)} />
              <div className="tree-list">
                {schema.loading && !schema.data && <p className="sub" style={{ padding: 8 }}>Loading tables…</p>}
                {schema.error && <p className="sub" style={{ padding: 8 }}>{schema.error}</p>}
                {Object.entries(grouped).map(([name, rels]) => (
                  <div key={name}>
                    <div className="sub" style={{ padding: '6px 6px 2px', fontWeight: 600 }}>{name}</div>
                    {rels.map((r) => {
                      const key = quote(r)
                      const cols = open[key]
                      return (
                        <div key={key}>
                          <div className="tree-row" title="Click to see columns, double-click to insert" onClick={() => toggle(r)}
                            onDoubleClick={() => insert(r.dbt?.type === 'model' || r.dbt?.type === 'seed' ? `{{ ref('${r.dbt.name}') }}` : key, true)}>
                            <span className="caret">{cols ? '▾' : '▸'}</span>
                            <span className="name mono">{r.name}</span>
                            {r.dbt && <span className="badge b-info" title={`dbt ${r.dbt.type}`}>{r.dbt.type}</span>}
                            {r.kind === 'view' && <span className="sub" style={{ fontSize: 11 }}>view</span>}
                          </div>
                          {cols === 'loading' && <div className="sub" style={{ padding: '0 0 0 26px' }}>…</div>}
                          {Array.isArray(cols) && cols.map((c) => (
                            <div key={c.name} className="tree-row file" style={{ paddingLeft: 26 }} onClick={() => insert(c.name)} title="Click to insert">
                              <span className="name">{c.name}</span><span className="sub" style={{ fontSize: 11 }}>{c.type}</span>
                            </div>
                          ))}
                        </div>
                      )
                    })}
                  </div>
                ))}
                {schema.data && !relations.length && <p className="sub" style={{ padding: 8 }}>{filter ? 'No matches.' : 'No tables yet. Run the project first.'}</p>}
              </div>
            </>
          )}
          {side === 'saved' && (
            <div className="tree-list">
              {!saved.data?.length && <p className="sub" style={{ padding: 8 }}>{canSave ? 'Nothing saved yet. Write a query and press Save.' : 'No shared queries yet.'}</p>}
              {saved.data?.map((q) => (
                <div key={q.id} className={'tree-row' + (current?.id === q.id ? ' on' : '')} onClick={() => load(q)}>
                  <span className="name">{q.name}</span>
                  {q.shared && <span className="badge b-info" title={`Shared by ${q.owner ?? 'someone'}`}>shared</span>}
                  {canSave && (q.owner === user.username || can('admin')) && <span className="tree-acts">
                    <button onClick={(e) => { e.stopPropagation(); toggleShared(q) }} title={q.shared ? 'Make private' : 'Share with the project'}>{q.shared ? '🔒' : '↗'}</button>
                    <button onClick={(e) => { e.stopPropagation(); remove(q) }} title="Delete">✕</button>
                  </span>}
                </div>
              ))}
            </div>
          )}
          {side === 'history' && (
            <div className="tree-list">
              {!history.data?.length && <p className="sub" style={{ padding: 8 }}>No queries run yet.</p>}
              {history.data?.map((h) => {
                const q = /sql=(.*?)(?: \| |$)/.exec(h.detail ?? '')?.[1] ?? ''
                const stats = /\| (.*)$/.exec(h.detail ?? '')?.[1]
                return (
                  <div key={h.id} className="hit" title={q} onClick={() => { setCurrent(null); setText(q) }}>
                    <div className="hit-path">{new Date(h.at).toLocaleString()} · {h.username}{h.status >= 400 ? ' · failed' : ''}</div>
                    <div className="hit-text mono">{q}</div>
                    {stats && <div className="hit-text">{stats}</div>}
                  </div>
                )
              })}
            </div>
          )}
        </div>
        <Splitter dir="col" size={treePane.size} min={treePane.min} max={treePane.max} collapsed={treePane.collapsed}
          onChange={treePane.setSize} onToggle={treePane.toggle} onReset={treePane.reset} label="Resize the schema panel" />
        <div className="ide-main">
          <div className="ide-toolbar">
            <span className="mono path">{current ? current.name : 'Untitled query'}</span>
            <div className="row">
              {canSave && <button onClick={saveQuery} title={current ? 'Update this saved query' : 'Save this query'}>{current ? 'Save' : 'Save as…'}</button>}
              {current && <button onClick={() => setCurrent(null)}>New</button>}
              <select value={limit} onChange={(e) => setLimit(Number(e.target.value))} title="Row limit">
                {[100, 1000, 5000, 10000].map((n) => <option key={n} value={n}>{n} rows</option>)}
              </select>
              <button className="primary" onClick={run} disabled={busy}>{busy ? 'Running…' : 'Run'}</button>
            </div>
          </div>
          {ai?.features.sql && (
            <div className="sql-words">
              <AiAsk label="Describe the query you want" placeholder={EMPTY_QUERY(text) ? 'Describe what you want to see' : 'Describe what you want to see, or how to change this query'} button="Write" busy={words.busy} value={question} onChange={setQuestion} onAsk={() => void writeSql()} />
              <ErrorBox error={words.error} />
              {words.done && <div className="sub" role="status">{words.done.says} {replaced && text === replaced.after && <button className="link" onClick={() => { setText(replaced.before); setReplaced(null); words.reset() }}>Undo</button>} <AiNote ai={ai} /></div>}
              <AiHow how={words.how} />
            </div>
          )}
          <div className="ide-editor">
            <CodeMirror value={text} height="100%" extensions={extensions} onChange={setText}
              onCreateEditor={(v) => { view.current = v }} />
          </div>
          <Splitter dir="row" invert size={bottomPane.size} min={bottomPane.min} max={bottomMax} collapsed={bottomPane.collapsed}
            onChange={bottomPane.setSize} onToggle={bottomPane.toggle} onReset={bottomPane.reset} label="Resize the results pane" />
          <div className="ide-bottom" style={{ flex: `0 0 ${bottomPane.collapsed ? 30 : Math.min(bottomPane.size, bottomMax())}px`, minHeight: 0 }}>
            {bottomPane.collapsed && <button className="link" style={{ padding: '4px 12px' }} onClick={bottomPane.toggle}>Show results</button>}
            <div className="ide-bottom-body" style={bottomPane.collapsed ? { display: 'none' } : undefined}>
              <ErrorBox error={error} />
              {busy && <p className="sub">Running…</p>}
              {!busy && !error && !result && <p className="sub">Results appear here. Queries are read-only, capped at the row limit, and stopped if they run too long.</p>}
              {result && !busy && (
                <div>
                  <div className="spread" style={{ marginBottom: 6 }}>
                    <span className="sub">
                      {result.row_count} row{result.row_count === 1 ? '' : 's'}{result.truncated ? ` (limited to ${result.limit}; add filters or raise the limit)` : ''} · {result.columns.length} columns · {fmtSecs(result.elapsed)} · {result.environment}
                    </span>
                    <span className="row">
                      {result.compiled && <button className="ghost" onClick={() => setShowCompiled((s) => !s)}>{showCompiled ? 'Hide' : 'Show'} compiled SQL</button>}
                      <button className="ghost" onClick={download} disabled={!result.rows.length}>Download CSV</button>
                    </span>
                  </div>
                  {!!result.masked?.length && <div className="notice" style={{ marginBottom: 8 }}>Values of {result.masked.join(', ')} are masked: they are tagged sensitive and you do not have access to see them. Ask a project admin if you need them.</div>}
                  {showCompiled && result.compiled && <pre className="mono" style={{ margin: '0 0 8px', whiteSpace: 'pre-wrap' }}>{result.compiled}</pre>}
                  <div className="grid-wrap">
                    <table className="results">
                      <thead><tr><th className="rn">#</th>{result.columns.map((c, i) => <th key={i}>{c}</th>)}</tr></thead>
                      <tbody>
                        {result.rows.map((r, i) => (
                          <tr key={i}><td className="rn">{i + 1}</td>{r.map((v, j) => <td key={j} className={typeof v === 'number' ? 'num' : ''}>{cell(v)}</td>)}</tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
