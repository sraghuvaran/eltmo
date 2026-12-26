import { useEffect, useMemo, useRef, useState } from 'react'
import { api, qs, type Column } from '../api'
import { ErrorBox, useApi } from './common'
import Markdown from './Markdown'
import Icon from './Icon'
import { AiHow, AiNote, AiWait, useAi, useAsk } from './ai'

interface Raw { file: string; description: string; in_yaml: boolean; columns: Record<string, string> }
interface Docs { blocks: { name: string; file: string | null; content: string; used_by: string[] }[]; assets: { path: string; size: number }[] }

const toBase64 = (file: File) => new Promise<string>((resolve, reject) => {
  const r = new FileReader()
  r.onload = () => resolve(String(r.result))
  r.onerror = () => reject(new Error('Could not read the file'))
  r.readAsDataURL(file)
})

/** Edit a model's description and column descriptions as markdown, with doc blocks and images. Saved into the YAML. */
export default function DescriptionEditor({ base, projectId, uid, name, columns, draftNow, onSaved, onCancel }: {
  base: string; projectId: string; uid: string; name: string; columns: Column[]; draftNow?: boolean; onSaved: (file: string, shown: { description: string; columns: Record<string, string> }) => void; onCancel: () => void
}) {
  const { data: raw, error } = useApi<Raw>(`${base}/catalog/node/description${qs({ uid })}`)
  const { data: docs, reload: reloadDocs } = useApi<Docs>(`${base}/catalog/docs`)
  const [text, setText] = useState<string | null>(null)
  const [cols, setCols] = useState<Record<string, string>>({})
  const [active, setActive] = useState<string>('')   // '' = the model, otherwise a column
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [block, setBlock] = useState<{ name: string; content: string } | null>(null)
  const ref = useRef<HTMLTextAreaElement>(null)
  const ai = useAi(projectId)
  const draft = useAsk<{ description: string; columns: Record<string, string> }>()
  const [filled, setFilled] = useState<string | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)

  useEffect(() => { if (raw && text === null) { setText(raw.description); setCols(raw.columns) } }, [raw, text])

  const value = active ? cols[active] ?? '' : text ?? ''
  const setValue = (v: string) => (active ? setCols((c) => ({ ...c, [active]: v })) : setText(v))

  // show doc() references the way dbt will render them
  const resolve = useMemo(() => {
    const byName = new Map((docs?.blocks ?? []).map((b) => [b.name, b.content]))
    return (t: string) => t.replace(/\{\{\s*doc\(\s*['"]([A-Za-z0-9_]+)['"]\s*\)\s*\}\}/g, (all, n) => byName.get(n) ?? all)
  }, [docs])
  const preview = resolve(value)

  // Fills what is still empty, so that nothing somebody wrote is lost. Asked for one text, it replaces that one.
  const write = async (all: boolean) => {
    setFilled(null)
    const got = await draft.ask(`${base}/ai/docs`, { uid })
    if (!got) return
    const mine = (name: string) => got.columns[name] ?? ''
    if (!all) {
      const next = active ? mine(active) : got.description
      if (next) { if (active) setCols((c) => ({ ...c, [active]: next })); else setText(next) }
      setFilled(next ? 'The draft is in the box below. Change what is not right, then save.' : 'It had nothing to say about this column.')
      return
    }
    const empty = columns.filter((c) => !cols[c.name]?.trim() && mine(c.name)).map((c) => c.name)
    const top = !text?.trim()
    if (top) setText((t) => (t?.trim() ? t : got.description))
    setCols((c) => ({ ...c, ...Object.fromEntries(empty.filter((n) => !c[n]?.trim()).map((n) => [n, mine(n)])) }))
    setFilled(top || empty.length ? `Drafted ${[top && 'the model', empty.length && `${empty.length} column${empty.length === 1 ? '' : 's'} (${empty.join(', ')})`].filter(Boolean).join(' and ')}. Read them under Editing, then save.` : 'Everything has a description already.')
  }

  const begun = useRef(false)
  useEffect(() => { if (draftNow && text !== null && ai?.features.docs && !begun.current) { begun.current = true; void write(true) } }) // write() needs the texts that are there already

  const wrap = (before: string, after = before, placeholder = 'text') => {
    const el = ref.current
    const s = el?.selectionStart ?? value.length
    const e = el?.selectionEnd ?? value.length
    const sel = value.slice(s, e) || placeholder
    setValue(value.slice(0, s) + before + sel + after + value.slice(e))
    requestAnimationFrame(() => { el?.focus(); el?.setSelectionRange(s + before.length, s + before.length + sel.length) })
  }
  const insert = (snippet: string) => {
    const el = ref.current
    const s = el?.selectionStart ?? value.length
    const e = el?.selectionEnd ?? value.length
    setValue(value.slice(0, s) + snippet + value.slice(e))
    requestAnimationFrame(() => { el?.focus(); el?.setSelectionRange(s + snippet.length, s + snippet.length) })
  }

  const upload = async (file: File) => {
    setErr(null)
    try {
      const res = await api.post<{ markdown: string }>(`${base}/catalog/assets`, { name: file.name, data: await toBase64(file) })
      insert(res.markdown)
      reloadDocs()
    } catch (e) {
      setErr((e as Error).message)
    }
  }

  const save = async () => {
    if (!raw || text === null) return
    setBusy(true)
    setErr(null)
    const changed: Record<string, string> = {}
    for (const c of columns) if ((cols[c.name] ?? '') !== (raw.columns[c.name] ?? '')) changed[c.name] = cols[c.name] ?? ''
    try {
      const res = await api.put<{ file: string }>(`${base}/catalog/node/description${qs({ uid })}`, {
        description: text !== raw.description ? text : undefined, columns: changed,
      })
      onSaved(res.file, { description: resolve(text), columns: Object.fromEntries(Object.entries(cols).map(([k, v]) => [k, resolve(v)])) })
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const saveBlock = async () => {
    if (!block) return
    setErr(null)
    try {
      await api.put(`${base}/catalog/docs/${encodeURIComponent(block.name)}`, { content: block.content })
      insert(`{{ doc('${block.name}') }}`)
      setBlock(null)
      reloadDocs()
    } catch (e) {
      setErr((e as Error).message)
    }
  }

  if (error) return <ErrorBox error={error} />
  if (!raw || text === null) return <div className="panel">Loading…</div>

  return (
    <div className="panel" style={{ marginBottom: 16 }}>
      <h3>Edit documentation for {name}</h3>
      <p className="hint">Markdown: **bold**, lists, tables, links and images. Saved into <span className="mono">{raw.file}</span>, so it goes through Git. Commit it from the Git page.</p>
      <div className="row" style={{ gap: 6, flexWrap: 'wrap', margin: '8px 0' }}>
        <label style={{ margin: 0 }}>Editing
          <select value={active} onChange={(e) => setActive(e.target.value)} style={{ marginLeft: 6 }}>
            <option value="">The model</option>
            {columns.map((c) => <option key={c.name} value={c.name}>Column {c.name}{cols[c.name] ? '' : ' (no description)'}</option>)}
          </select>
        </label>
        <button className="ghost" type="button" onClick={() => wrap('**')}><b>B</b></button>
        <button className="ghost" type="button" onClick={() => wrap('*')}><i>I</i></button>
        <button className="ghost" type="button" onClick={() => wrap('`')}>Code</button>
        <button className="ghost" type="button" onClick={() => wrap('[', '](https://)', 'link text')}>Link</button>
        <button className="ghost" type="button" onClick={() => insert('\n- item one\n- item two\n')}>List</button>
        <button className="ghost" type="button" onClick={() => insert('\n| column | meaning |\n| --- | --- |\n| a | first |\n')}>Table</button>
        <button className="ghost" type="button" onClick={() => fileRef.current?.click()}>Image…</button>
        <input ref={fileRef} type="file" accept="image/png,image/jpeg,image/gif,image/webp,image/svg+xml" style={{ display: 'none' }}
          onChange={(e) => { const f = e.target.files?.[0]; if (f) upload(f); e.target.value = '' }} />
        <select value="" onChange={(e) => {
          const v = e.target.value
          if (v === '+new') setBlock({ name: '', content: '' })
          else if (v) insert(`{{ doc('${v}') }}`)
        }} aria-label="Insert doc block">
          <option value="">Doc block…</option>
          {(docs?.blocks ?? []).map((b) => <option key={b.name} value={b.name}>{b.name}</option>)}
          <option value="+new">New doc block…</option>
        </select>
        {!!docs?.assets.length && (
          <select value="" onChange={(e) => { if (e.target.value) insert(`![${e.target.value.split('/').pop()?.replace(/\.\w+$/, '')}](${e.target.value})`) }} aria-label="Insert existing image">
            <option value="">Existing image…</option>
            {docs.assets.map((a) => <option key={a.path} value={a.path}>{a.path}</option>)}
          </select>
        )}
      </div>
      {ai?.features.docs && (
        <div className="row" style={{ marginBottom: 8 }}>
          <button type="button" disabled={draft.busy} onClick={() => void write(true)}><Icon name="sparkle" size={14} />Draft what is missing</button>
          <button type="button" className="ghost" disabled={draft.busy} onClick={() => void write(false)}>Rewrite {active || 'the model'}</button>
          {draft.busy ? <AiWait onStop={draft.reset}>{draft.step || (draft.how.thinking ? 'Thinking' : 'Reading the model')}</AiWait> : <AiNote ai={ai} />}
        </div>
      )}
      <AiHow how={draft.how} />
      <ErrorBox error={draft.error} />
      {filled && <div className="notice" role="status" style={{ marginBottom: 8 }}>{filled}</div>}
      {block && (
        <div className="panel" style={{ background: 'var(--bg)', marginBottom: 10 }}>
          <b>{docs?.blocks.some((b) => b.name === block.name) ? 'Edit' : 'New'} doc block</b>
          <div className="hint">A doc block is reusable text kept in a .md file; reference it from any description with <code>{'{{ doc(\'name\') }}'}</code>.</div>
          <label>Name<input value={block.name} onChange={(e) => {
            const n = e.target.value
            const existing = docs?.blocks.find((b) => b.name === n)
            setBlock({ name: n, content: existing ? existing.content : block.content })
          }} placeholder="order_status" /></label>
          <label>Text<textarea rows={4} value={block.content} onChange={(e) => setBlock({ ...block, content: e.target.value })} /></label>
          <div className="row" style={{ gap: 8, marginTop: 8 }}>
            <button className="primary" type="button" disabled={!block.name || !block.content.trim()} onClick={saveBlock}>Save and insert</button>
            <button className="ghost" type="button" onClick={() => setBlock(null)}>Cancel</button>
          </div>
        </div>
      )}
      <div className="md-edit">
        <textarea ref={ref} rows={12} value={value} onChange={(e) => setValue(e.target.value)} placeholder="Describe what this is, who uses it and how it is built." style={{ width: '100%', fontFamily: 'var(--mono)', fontSize: 13 }} />
        <div className="md-preview" aria-label="Preview">
          {preview.trim() ? <Markdown text={preview} projectId={projectId} /> : <span className="sub">Preview shows here.</span>}
        </div>
      </div>
      {err && <ErrorBox error={err} />}
      <div className="row" style={{ gap: 8, marginTop: 10 }}>
        <button className="primary" disabled={busy} onClick={save}>{busy ? 'Saving…' : 'Save'}</button>
        <button className="ghost" onClick={onCancel}>Cancel</button>
      </div>
    </div>
  )
}
