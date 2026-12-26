import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'
import { AiAsk, AiHow, AiNote, useAi, useAsk } from './ai'
import { Empty, ErrorBox } from './common'
import ExplorePicture, { ExploreNumbers, usePicture } from './explore/ExplorePicture'
import ExploreTable from './explore/ExploreTable'
import { EMPTY, Fields, sayFilter, type Catalog, type Result, type Spec } from './explore/model'

const today = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}` }

/** A question about one data product. The AI picks from the product's own metrics; the numbers come from the same query as
 *  in Explore, with what this person may see. */
export default function ProductAsk({ projectId, name, metrics, questions = [] }: { projectId: string; name: string; questions?: string[]; metrics: { name: string; label: string }[] }) {
  const base = `/api/projects/${projectId}`
  const ai = useAi(projectId)
  const { ask, reset, busy, done, error, how } = useAsk<{ spec?: Spec; says?: string; cannot?: string }>()
  const [text, setText] = useState('')
  const [cat, setCat] = useState<Catalog | null>(null)
  const [result, setResult] = useState<Result | null>(null)
  const [counting, setCounting] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [table, setTable] = useState(false)
  const fields = useMemo(() => (cat ? new Fields(cat) : null), [cat])
  const pic = usePicture(result, fields, done?.spec?.chart ?? {})
  const spec = done?.spec
  const send = (question: string) => { setText(question); setTable(false); void ask(`${base}/ai/explore`, { question, today: today(), product: name }) }
  useEffect(() => {
    setResult(null); setErr(null); setCounting(false)
    if (!spec) return
    let alive = true
    setCounting(true)
    Promise.all([api.get<Catalog>(`${base}/metrics/explore`), api.post<Result>(`${base}/metrics/explore`, { spec: { ...EMPTY, ...spec }, today: today() })])
      .then(([c, r]) => { if (alive) { setCat(c); setResult(r) } })
      .catch((e) => { if (alive) setErr((e as Error).message) })
      .finally(() => { if (alive) setCounting(false) })
    return () => { alive = false }
  }, [spec, base])
  useEffect(() => { // another environment has other numbers
    window.addEventListener('eltmo:env', reset)
    return () => window.removeEventListener('eltmo:env', reset)
  }, [reset])
  if (!ai?.features.explore || !metrics.length) return null
  const explore = `/p/${projectId}/metrics`
  const flat = !!result && !result.spec.rows.length && !result.spec.columns.length
  const pictured = !!result && !flat && pic.chart !== 'none' && pic.shown.length > 0
  return (
    <section className="panel product-ask" aria-label="Ask this product">
      <h2>Ask this product</h2>
      <AiAsk label="Ask about this data product" placeholder={`Ask about its numbers, like: ${metrics[0].label.toLowerCase()} per month this year`} button="Ask" busy={busy || counting} value={text} onChange={setText} onAsk={() => send(text)} />
      {!done && !busy && !error && <p className="hint">It can answer with {metrics.slice(0, 8).map((m) => m.label).join(', ')}{metrics.length > 8 ? ` and ${metrics.length - 8} more metrics` : ''}.</p>}
      {!done && !busy && !error && questions.length > 0 && <div className="row product-try">{questions.slice(0, 4).map((q) => <button key={q} type="button" className="sm" onClick={() => send(q)}>{q}</button>)}</div>}
      <ErrorBox error={error ?? err} />
      {done && <p className="sub" role="status">{done.cannot ? <>{done.cannot} <Link to={explore}>Explore</Link> has the metrics of the whole project.</> : <>{done.says} <AiNote ai={ai} /></>}</p>}
      {counting && <p className="sub" role="status">Working out the numbers…</p>}
      {result && fields && (
        <div className="xp-result">
          {result.masked.length > 0 && <div className="notice">Hidden because it is sensitive: {result.masked.map((m) => fields.full(m)).join(', ')}.</div>}
          {result.spec.filters.length > 0 && <p className="hint">{result.spec.filters.map((f) => sayFilter(f, fields)).join(' · ')}</p>}
          {!result.rows.length ? <Empty>Nothing matches this question.</Empty> : flat ? <ExploreNumbers result={result} fields={fields} /> : <>
            {pictured && <div><ExplorePicture pic={pic} fields={fields} /></div>}
            {(table || !pictured) && <div className="table-wrap"><ExploreTable result={result} fields={fields} /></div>}
          </>}
          {result.truncated && (table || !pictured) && <p className="hint">Only the first {result.spec.limit.toLocaleString()} rows are here.</p>}
          <div className="row">
            {pictured && result.rows.length > 0 && <button type="button" aria-expanded={table} onClick={() => setTable(!table)}>{table ? 'Hide the table' : 'Show the table'}</button>}
            <Link className="btn" to={`${explore}?${new URLSearchParams({ q: JSON.stringify(result.spec) })}`}>Open in Explore</Link>
          </div>
        </div>
      )}
      <AiHow how={how} />
    </section>
  )
}
