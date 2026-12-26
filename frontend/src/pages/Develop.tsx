import Icon from '../components/Icon'
import { sql } from '@codemirror/lang-sql'
import { yaml } from '@codemirror/lang-yaml'
import { python } from '@codemirror/lang-python'
import { EditorSelection, EditorState, Prec } from '@codemirror/state'
import { EditorView, keymap } from '@codemirror/view'
import { ViolationRows, type LintViolation } from '../components/lint'
import { setDiagnostics, type Diagnostic } from '@codemirror/lint'
import CodeMirror from '@uiw/react-codemirror'
import { ConflictBanner } from '../components/gitflow'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useOutletContext, useParams, useSearchParams } from 'react-router-dom'
import { api, qs, type Project } from '../api'
import { Runner } from '../components/Runner'
import { CompareProd } from '../components/CompareProd'
import { NewModel } from '../components/NewModel'
import { FromTemplate } from '../components/FromTemplate'
import { ErrorBox, fmtSecs, useApi } from '../components/common'
import { dbtCompletions, type CompletionData } from '../components/dbtComplete'
import { useSession } from '../components/auth'
import { Splitter, usePane } from '../components/panes'
import { editorTheme } from '../components/editorTheme'
import ModelSide from '../components/ModelSide'
import { PyConfig, PyConsole, PyData, PyProblems, PyRequirementsPanel, type PyAnalysis } from '../components/PythonPanels'
import { pythonCompletions } from '../components/pyComplete'
import AiPanel from '../components/AiPanel'
import { takeFix, useAi, type AiFix } from '../components/ai'

interface TreeEntry { path: string; dir: boolean }
interface Tab { path: string; content: string; saved: string }
interface Preview { masked?: string[]; columns: string[]; rows: unknown[][]; row_count: number; limit: number; truncated: boolean; compiled: string | null; elapsed: number }
interface NodeInfo { unique_id: string; name: string; resource_type: string; materialized: string | null; description: string; parents: string[]; children: string[] }
type Violation = LintViolation & { col: number }
interface LintResult { file: string; violations: Violation[]; dialect: string; own_config: boolean; stderr?: string }
type Bottom = 'ai' | 'results' | 'compiled' | 'lint' | 'run' | 'compare' | 'details' | 'py-console' | 'py-data' | 'py-problems' | 'py-config' | 'py-reqs'
type Kind = 'sql' | 'python' | 'reqs' | 'other'
const BOTTOM_FOR: Record<Kind, Bottom[]> = {
  sql: ['results', 'compiled', 'lint', 'run', 'compare', 'details'],
  other: ['run', 'details'],
  reqs: ['py-problems', 'py-console', 'run'],
  python: ['py-console', 'py-data', 'py-problems', 'py-config', 'py-reqs', 'run'],
}
const BOTTOM_LABEL: Record<Bottom, string> = {
  ai: 'AI',
  results: 'Results', compiled: 'Compiled SQL', lint: 'Lint', run: 'Run dbt', compare: 'Compare to Prod', details: 'Lineage & details',
  'py-console': 'Console', 'py-data': 'Loaded data', 'py-problems': 'Problems', 'py-config': 'Secrets & state', 'py-reqs': 'Requirements',
}

const langFor = (path: string) => (path.endsWith('.sql') ? [sql()] : /\.ya?ml$/.test(path) ? [yaml()] : path.endsWith('.py') ? [python()] : [])
/** The dlt pipeline a file is, if it is one: ingest/<name>.py */
const pipelineOf = (path: string) => path.match(/^ingest\/([a-z][a-z0-9_]*)\.py$/)?.[1] ?? ''
const isSql = (path: string) => path.endsWith('.sql')
const isPy = (path: string) => path.endsWith('.py')
const kindOf = (path: string): Kind => (isSql(path) ? 'sql' : isPy(path) ? 'python' : /^ingest\/.*\.txt$/.test(path) ? 'reqs' : 'other')
/** The pipeline whose requirements a file is, if it is: ingest/<name>.requirements.txt */
const reqOwner = (path: string) => path.match(/^ingest\/([a-z][a-z0-9_]*)\.requirements\.txt$/)?.[1] ?? ''
const isDbtPython = (path: string) => isPy(path) && /(^|\/)models\//.test(path)
const baseName = (path: string) => path.split('/').pop() ?? path
const modelOf = (path: string) => (isSql(path) || isDbtPython(path) ? baseName(path).replace(/\.(sql|py)$/, '') : '')

export default function Develop() {
  const treePane = usePane('ide-tree', 260, 160, 640)
  const bottomPane = usePane('ide-bottom', 300, 90, 2000)
  const bottomMax = () => Math.max(120, window.innerHeight - 280)
  const { projectId } = useParams()
  const base = `/api/projects/${projectId}`
  const { can } = useSession()
  const { project } = useOutletContext<{ project?: Project }>()
  const canEdit = can('developer') && !project?.read_only
  const [params, setParams] = useSearchParams()
  const storeKey = `eltmo.ide.${projectId}`

  const { data: tree, reload: reloadTreeOnly } = useApi<TreeEntry[]>(`${base}/ide/tree`)
  // git status of the workspace checkout, shown as colours and M/A/D badges in the file tree
  const { data: changes, reload: reloadChanges } = useApi<Record<string, string>>(`${base}/ide/changes`)
  const reloadTree = () => { reloadTreeOnly(); reloadChanges() }
  useEffect(() => {
    const t = setInterval(() => { if (!document.hidden) reloadChanges() }, 8000)
    window.addEventListener('focus', reloadChanges)
    return () => { clearInterval(t); window.removeEventListener('focus', reloadChanges) }
  }, [reloadChanges])
  const { data: completion, reload: reloadCompletion } = useApi<CompletionData>(`${base}/ide/completions`)
  const dataRef = useRef<CompletionData | null>(null)
  useEffect(() => { dataRef.current = completion }, [completion])

  const [tabs, setTabs] = useState<Tab[]>([])
  const [active, setActive] = useState('')
  const [loaded, setLoaded] = useState(false) // the tabs of last time are back
  const [error, setError] = useState<string | null>(null)
  const [showNew, setShowNew] = useState<false | 'blank' | 'template'>(false)
  const [bottom, setBottom] = useState<Bottom>('results')
  const ai = useAi(projectId)
  const [fix, setFix] = useState<AiFix | null>(null) // brought along from a failed run
  const [compareKey, setCompareKey] = useState(0)
  const [busy, setBusy] = useState<'' | 'preview' | 'compile' | 'lint' | 'format'>('')
  const [lint, setLint] = useState<LintResult | null>(null)
  const [preview, setPreview] = useState<Preview | null>(null)
  const [compiled, setCompiled] = useState<{ sql: string; elapsed: number; from: string } | null>(null)
  const [runId, setRunId] = useState<number | null>(null)
  const [limit, setLimit] = useState(500)
  // Python files: what the server found in the open file, and the options for a pipeline run
  const [analysis, setAnalysis] = useState<PyAnalysis | null>(null)
  const [analysing, setAnalysing] = useState(false)
  const [analysisKey, setAnalysisKey] = useState(0)
  const [runsKey, setRunsKey] = useState(0)
  const [dataKey, setDataKey] = useState(0)
  const [reqKey, setReqKey] = useState(0)
  const [resource, setResource] = useState('')
  const [pages, setPages] = useState(5)
  const [pyBusy, setPyBusy] = useState<'' | 'test' | 'run' | 'install' | 'format'>('')
  const [reqProblems, setReqProblems] = useState<{ line: number; level: string; message: string }[]>([])
  const lastAction = useRef<'test' | 'run' | 'install'>('test')
  const viewRef = useRef<EditorView | null>(null)
  const pendingLine = useRef<number | null>(null)

  const tab = tabs.find((t) => t.path === active)
  const dirty = (t?: Tab) => !!t && t.content !== t.saved

  const jumpTo = (line: number) => {
    const view = viewRef.current
    if (!view) return
    const l = view.state.doc.line(Math.min(Math.max(line, 1), view.state.doc.lines))
    view.dispatch({ selection: EditorSelection.cursor(l.from), effects: EditorView.scrollIntoView(l.from, { y: 'center' }) })
    view.focus()
  }
  // ---- tabs ---------------------------------------------------------------------------------
  const open = useCallback(async (path: string, line?: number) => {
    setShowNew(false)
    pendingLine.current = line ?? null
    setActive(path)
    setTabs((ts) => (ts.some((t) => t.path === path) ? ts : [...ts, { path, content: '', saved: '' }]))
    if (!tabs.some((t) => t.path === path)) {
      try {
        const r = await api.get<{ content: string }>(`${base}/files/content${qs({ path })}`)
        setTabs((ts) => ts.map((t) => (t.path === path ? { ...t, content: r.content, saved: r.content } : t)))
      } catch (e) {
        setError((e as Error).message)
        setTabs((ts) => ts.filter((t) => t.path !== path))
      }
    } else if (line) {
      jumpTo(line)
    }
  }, [base, tabs])

  const close = (path: string) => {
    const t = tabs.find((x) => x.path === path)
    if (dirty(t) && !window.confirm(`${baseName(path)} has unsaved changes. Close it anyway?`)) return
    const rest = tabs.filter((x) => x.path !== path)
    setTabs(rest)
    if (active === path) setActive(rest[rest.length - 1]?.path ?? '')
  }

  // Restore open tabs per project, and honor ?file= links from other pages.
  useEffect(() => {
    let saved: { tabs: string[]; active: string } = { tabs: [], active: '' }
    try {
      const j = JSON.parse(localStorage.getItem(storeKey) ?? 'null')
      if (j && Array.isArray(j.tabs)) saved = { tabs: j.tabs.filter((t: unknown) => typeof t === 'string'), active: typeof j.active === 'string' ? j.active : '' }
    } catch { /* a corrupt saved value: start with no tabs */ }
    setTabs([])
    setActive('')
    setLoaded(false)
    const wanted = params.get('file')
    const paths = [...saved.tabs, ...(wanted && !saved.tabs.includes(wanted) ? [wanted] : [])]
    Promise.all(paths.map((path) =>
      api.get<{ content: string }>(`${base}/files/content${qs({ path })}`).then((r) => ({ path, content: r.content, saved: r.content })).catch(() => null),
    )).then((loaded) => {
      const ok = loaded.filter((x): x is Tab => !!x)
      setTabs(ok)
      const pick = wanted ?? saved.active
      setActive(ok.some((t) => t.path === pick) ? pick : ok[0]?.path ?? '')
      setLoaded(true)
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [base])

  useEffect(() => {
    localStorage.setItem(storeKey, JSON.stringify({ tabs: tabs.map((t) => t.path), active }))
    if (active && params.get('file') !== active) setParams({ file: active }, { replace: true })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tabs.length, active])

  useEffect(() => {
    if (pendingLine.current && tab?.saved !== undefined && viewRef.current) {
      const line = pendingLine.current
      pendingLine.current = null
      setTimeout(() => jumpTo(line), 30)
    }
  }, [tab?.saved, active])

  // "Fix in Develop" on a failed run: open the file, with the question ready to send
  useEffect(() => {
    const take = () => {
      const f = takeFix(projectId!)
      if (!f) return
      setFix(f)
      void open(f.path)
      setBottom('ai')
      if (bottomPane.collapsed) bottomPane.setCollapsed(false)
    }
    if (loaded && ai) take()
    window.addEventListener('eltmo:ai-fix', take)
    return () => window.removeEventListener('eltmo:ai-fix', take)
  }, [loaded, ai, projectId, open, bottomPane])
  const applyAi = useCallback((path: string, content: string) => setTabs((ts) => ts.map((t) => (t.path === path ? { ...t, content } : t))), [])
  const fixTaken = useCallback(() => setFix(null), [])

  // ---- actions ------------------------------------------------------------------------------
  const tabsRef = useRef(tabs)
  const activeRef = useRef(active)
  useEffect(() => { tabsRef.current = tabs; activeRef.current = active }, [tabs, active])

  const [savedKey, setSavedKey] = useState(0)
  const save = async (path = activeRef.current) => {
    const t = tabsRef.current.find((x) => x.path === path)
    if (!t || !canEdit) return
    try {
      await api.put(`${base}/files/content`, { path, content: t.content })
      setTabs((ts) => ts.map((x) => (x.path === path ? { ...x, saved: t.content } : x)))
      setError(null)
      setSavedKey((k) => k + 1)
    } catch (e) {
      setError((e as Error).message)
    }
  }
  const saveAll = async () => { for (const t of tabsRef.current) if (dirty(t)) await save(t.path) }

  const sqlForRun = () => {
    const view = viewRef.current
    const t = tabsRef.current.find((x) => x.path === activeRef.current)
    if (!t) return { text: '', from: '' }
    const sel = view?.state.selection.main
    if (view && sel && !sel.empty) return { text: view.state.sliceDoc(sel.from, sel.to), from: 'selection' }
    return { text: t.content, from: baseName(t.path) }
  }
  const runPreview = async () => {
    const { text, from } = sqlForRun()
    if (!text.trim() || !isSql(activeRef.current)) return
    setBusy('preview'); setBottom('results'); setError(null)
    try {
      const r = await api.post<Preview>(`${base}/ide/preview`, { sql: text, limit })
      setPreview(r)
      if (typeof r.compiled === 'string' && r.compiled) setCompiled({ sql: r.compiled, elapsed: r.elapsed, from })
    } catch (e) {
      setPreview(null)
      setError((e as Error).message)
    } finally { setBusy('') }
  }
  const runCompile = async () => {
    const { text, from } = sqlForRun()
    if (!text.trim() || !isSql(activeRef.current)) return
    setBusy('compile'); setBottom('compiled'); setError(null)
    try {
      const r = await api.post<{ compiled: string; elapsed: number }>(`${base}/ide/compile`, { sql: text })
      setCompiled({ sql: r.compiled, elapsed: r.elapsed, from })
    } catch (e) {
      setError((e as Error).message)
    } finally { setBusy('') }
  }
  const showDiagnostics = (r: LintResult | null) => applyDiagnostics(r?.violations ?? [], 'sqlfluff')
  const applyDiagnostics = (violations: (LintViolation & { col?: number })[], source: string) => {
    const view = viewRef.current
    if (!view) return
    const doc = view.state.doc
    const diags: Diagnostic[] = violations.filter((v) => v.line >= 1 && v.line <= doc.lines).map((v) => {
      const line = doc.line(v.line)
      const from = Math.min(line.to, line.from + Math.max(0, (v.col ?? 1) - 1))
      let to = from + 1
      if (v.end_line && v.end_line <= doc.lines) to = Math.min(doc.line(v.end_line).to, doc.line(v.end_line).from + Math.max(0, (v.end_col ?? 1) - 1))
      return { from, to: Math.max(Math.min(to, line.to), from), severity: v.warning ? 'warning' : 'error', message: `${v.code}: ${v.message}\n${v.hint}`, source } as Diagnostic
    })
    view.dispatch(setDiagnostics(view.state, diags))
  }
  const runLint = async (content?: string) => {
    const t = tabsRef.current.find((x) => x.path === activeRef.current)
    if (!t || !isSql(t.path)) return
    setBusy('lint'); setBottom('lint'); setError(null)
    try {
      const r = await api.post<LintResult>(`${base}/lint`, { path: t.path, content: content ?? t.content })
      setLint(r)
      showDiagnostics(r)
    } catch (e) {
      setError((e as Error).message)
    } finally { setBusy('') }
  }
  const runFormat = async (rules?: string[]) => {
    const t = tabsRef.current.find((x) => x.path === activeRef.current)
    if (!t || !isSql(t.path)) return
    setBusy('format'); setError(null)
    try {
      const r = await api.post<{ content: string; changed: boolean }>(`${base}/lint/fix`, { path: t.path, content: t.content, rules })
      if (r.changed) setTabs((ts) => ts.map((x) => (x.path === t.path ? { ...x, content: r.content } : x)))
      setBusy('')
      await runLint(r.content)
    } catch (e) {
      setError((e as Error).message)
      setBusy('')
    }
  }
  const goTo = (line: number) => {
    const view = viewRef.current
    if (!view || line < 1 || line > view.state.doc.lines) return
    const pos = view.state.doc.line(line).from
    view.dispatch({ selection: EditorSelection.cursor(pos), effects: EditorView.scrollIntoView(pos, { y: 'center' }) })
    view.focus()
  }
  useEffect(() => { setLint((l) => (l && l.file !== active ? null : l)) }, [active])
  // One way to run dbt: the Run dbt panel. Right-click on a file sends its command there.
  const [cmdFill, setCmdFill] = useState<{ text: string; n: number } | null>(null)
  const runCommand = async (text: string): Promise<boolean> => {
    setBottom('run')
    if (bottomPane.collapsed) bottomPane.setCollapsed(false)
    setCmdFill((f) => ({ text, n: (f?.n ?? 0) + 1 }))
    return true
  }
  // ---- Python: check, format, run, test, install ---------------------------------------------------
  const missingPkgs = [...new Set((analysis?.violations ?? []).filter((v) => v.package).map((v) => v.package!))]
  const pipelineRun = async (name: string, mode: 'test' | 'run', extra: Record<string, unknown> = {}) => {
    await saveAll()
    setError(null)
    setPyBusy(mode)
    lastAction.current = mode
    try {
      const body = { resources: resource ? [resource] : [], ...(mode === 'test' && pages ? { limit: pages } : {}), ...extra }
      const r = await api.post<{ id: number }>(`${base}/ingest/${name}/${mode}`, body)
      setRunId(r.id)
      setBottom('py-console')
      if (bottomPane.collapsed) bottomPane.setCollapsed(false)
    } catch (e) {
      setError((e as Error).message)
    } finally { setPyBusy('') }
  }
  const pipelineInstall = async (name: string) => {
    await saveAll()
    setError(null)
    setPyBusy('install')
    lastAction.current = 'install'
    try {
      const r = await api.post<{ id: number }>(`${base}/ingest/${name}/install`)
      setRunId(r.id)
      setBottom('py-console')
    } catch (e) {
      setError((e as Error).message)
    } finally { setPyBusy('') }
  }
  const pipelineReset = (name: string, res: string) => {
    if (!window.confirm(`Reset ${res} and reload it?\n\nThis drops the ${res} tables and its incremental state in your development database, then loads it again from the start. Other resources are untouched.`)) return
    setResource(res)
    return pipelineRun(name, 'run', { resources: [res], refresh: 'drop_resources' })
  }
  const pyFormat = async () => {
    const t = tabsRef.current.find((x) => x.path === activeRef.current)
    if (!t || !isPy(t.path)) return
    setPyBusy('format'); setError(null)
    try {
      const r = await api.post<{ content: string; changed: boolean }>(`${base}/ide/py/format`, { path: t.path, content: t.content })
      if (r.changed) setTabs((ts) => ts.map((x) => (x.path === t.path ? { ...x, content: r.content } : x)))
    } catch (e) {
      setError((e as Error).message)
      setBottom('py-problems')
    } finally { setPyBusy('') }
  }
  const addPackage = async (name: string, pkg: string, show = true) => {
    setError(null)
    try {
      await api.post(`${base}/ingest/${name}/requirements/add`, { package: pkg })
      reloadTree(); setReqKey((k) => k + 1); setAnalysisKey((k) => k + 1)
      if (show) setBottom('py-reqs')
      return true
    } catch (e) { setError((e as Error).message); return false }
  }
  // one click: add what is missing to the requirements, build the environment, then repeat what failed
  const rerunAfterInstall = useRef<'test' | 'run' | null>(null)
  const fixPackages = async (name: string, items: { package?: string; module?: string }[]) => {
    await saveAll()
    setError(null)
    try {
      for (const it of items) await api.post(`${base}/ingest/${name}/requirements/add`, it)
      reloadTree(); setReqKey((k) => k + 1); setAnalysisKey((k) => k + 1)
    } catch (e) { setError((e as Error).message); return }
    rerunAfterInstall.current = lastAction.current === 'install' ? null : lastAction.current
    await pipelineInstall(name)
  }
  const onPyRunDone = async (name: string, status?: string) => {
    reloadTree(); setDataKey((k) => k + 1); setAnalysisKey((k) => k + 1); setRunsKey((k) => k + 1); setReqKey((k) => k + 1)
    if (lastAction.current === 'install') {  // the install that a one-click fix started: now repeat the run that failed
      const again = rerunAfterInstall.current
      rerunAfterInstall.current = null
      if (again && status === 'success') await pipelineRun(name, again)
      return
    }
    if (lastAction.current !== 'test') return
    try {  // a test that loaded something goes straight to what it loaded
      const p = await api.get<{ tables: unknown[] }>(`${base}/ingest/${name}/preview`)
      if (p.tables.length) setBottom((b) => (b === 'py-console' ? 'py-data' : b))
    } catch { /* the console already shows what happened */ }
  }
  const actions = useRef({ runPreview, runCompile, save, pyTest: () => {}, pyFormat })
  useEffect(() => { actions.current = { runPreview, runCompile, save, pyTest: () => { const n = pipelineOf(activeRef.current); if (n) pipelineRun(n, 'test') }, pyFormat } })

  // One source instance: a new function per lookup would make CodeMirror restart completion on every keystroke.
  const completionSource = useMemo(() => dbtCompletions(() => dataRef.current), [])
  const analysisRef = useRef<PyAnalysis | null>(null)
  useEffect(() => { analysisRef.current = analysis }, [analysis])
  const pyName = pipelineOf(active)
  const pySource = useMemo(() => pythonCompletions(
    base, () => pipelineOf(activeRef.current), () => (analysisRef.current?.keys ?? []).map((k) => k.key),
    () => baseName(activeRef.current).replace(/\.py$/, '')), [base])
  const editorExtensions = useMemo(() => [
    editorTheme,
    ...langFor(active),
    EditorState.languageData.of(() => [{ autocomplete: isPy(active) ? pySource : completionSource }]),
    Prec.highest(keymap.of(isPy(active) ? [
      { key: 'Mod-Enter', run: () => { actions.current.pyTest(); return true } },
      { key: 'Alt-Shift-f', run: () => { actions.current.pyFormat(); return true }, preventDefault: true },
      { key: 'Mod-s', run: () => { actions.current.save(); return true }, preventDefault: true },
    ] : [
      { key: 'Mod-Enter', run: () => { actions.current.runPreview(); return true } },
      { key: 'Shift-Mod-Enter', run: () => { actions.current.runCompile(); return true } },
      { key: 'Mod-s', run: () => { actions.current.save(); return true }, preventDefault: true },
    ])),
  ], [active, completionSource, pySource])

  const [ranKey, setRanKey] = useState(0)
  const onRunDone = () => { reloadTree(); reloadCompletion(); setRanKey((k) => k + 1) }
  const model = modelOf(active)
  const pipeline = pyName
  const kind = kindOf(active)
  const owner = pipeline || reqOwner(active)  // the pipeline a Python file or its requirements file belongs to
  const ownTabs: Bottom[] = kind === 'python' && !pipeline ? ['py-problems', 'run', 'details'] : kind === 'reqs' && !owner ? ['py-problems', 'run'] : BOTTOM_FOR[kind]
  const bottomTabs: Bottom[] = ai?.features.develop && canEdit ? [...ownTabs, 'ai'] : ownTabs
  useEffect(() => { if (active && !bottomTabs.includes(bottom)) setBottom(bottomTabs[0]) }, [kind, active, !!owner])  // eslint-disable-line react-hooks/exhaustive-deps

  // Python files are analysed as you type: syntax and style, resources, secrets, state
  useEffect(() => {
    if (!tab || !isPy(tab.path)) { setAnalysis(null); return }
    let dead = false
    const t = setTimeout(async () => {
      setAnalysing(true)
      try {
        const r = await api.post<PyAnalysis>(`${base}/ide/py/analyze`, { path: tab.path, content: tab.content })
        if (dead) return
        setAnalysis(r)
        applyDiagnostics(r.violations as never, r.ruff.available ? 'ruff' : 'python')
      } catch { if (!dead) setAnalysis(null) } finally { if (!dead) setAnalysing(false) }
    }, 600)
    return () => { dead = true; clearTimeout(t) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab?.path, tab?.content, base, analysisKey])
  useEffect(() => { setResource('') }, [active])
  // SQL models are linted with SQLFluff as you type (quietly: the Lint tab and the red marks update, nothing jumps)
  useEffect(() => {
    if (!tab || !isSql(tab.path) || kind === 'python' || kind === 'reqs') return
    let dead = false
    const t = setTimeout(async () => {
      try {
        const r = await api.post<LintResult>(`${base}/lint`, { path: tab.path, content: tab.content })
        if (dead || activeRef.current !== tab.path) return
        setLint(r)
        showDiagnostics(r)
      } catch { /* the Lint button shows errors */ }
    }, 1500)
    return () => { dead = true; clearTimeout(t) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab?.path, tab?.content, base])
  // requirements files are checked line by line
  useEffect(() => {
    if (!tab || kind !== 'reqs') { setReqProblems((p) => (p.length ? [] : p)); return }
    let dead = false
    const t = setTimeout(() => api.post<typeof reqProblems>(`${base}/ingest/${owner || 'x'}/requirements/check`, { path: tab.path, content: tab.content })
      .then((r) => { if (!dead) setReqProblems(r) }).catch(() => {}), 400)
    return () => { dead = true; clearTimeout(t) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab?.content, kind, owner])
  const node = useApi<NodeInfo | null>(active ? `${base}/ide/node${qs({ path: active })}` : null)

  return (
    <div className="ide">
      <h1 className="sr-only">Develop</h1>
      <ErrorBox error={error} />
      <div className={'ide-body' + (treePane.collapsed ? ' tree-collapsed' : '') + (model && !showNew ? ' with-side' : '')} style={{ gridTemplateColumns: `${treePane.collapsed ? '0' : `${treePane.size}px`} 9px minmax(0, 1fr) auto` }}>
        <FileTree
          base={base}
          entries={tree ?? []}
          changes={changes ?? {}}
          active={active}
          canEdit={canEdit}
          onNew={setShowNew}
          completion={completion ?? null}
          onCommand={runCommand}
          onOpen={open}
          onChanged={(from, to) => {
            reloadTree()
            if (from && to) setTabs((ts) => ts.map((t) => (t.path === from || t.path.startsWith(from + '/') ? { ...t, path: to + t.path.slice(from.length) } : t)))
            if (from && to && (active === from || active.startsWith(from + '/'))) setActive(to + active.slice(from.length))
            if (from && !to) { setTabs((ts) => ts.filter((t) => t.path !== from)); if (active === from) setActive('') }
          }}
          onError={setError}
        />
        <Splitter dir="col" size={treePane.size} min={treePane.min} max={treePane.max} collapsed={treePane.collapsed}
          onChange={treePane.setSize} onToggle={treePane.toggle} onReset={treePane.reset} label="Resize the file tree" />
        <div className="ide-main">
          {showNew ? (
            <div className="ide-scroll">
              {showNew === 'template'
                ? <FromTemplate projectId={projectId!} onCreated={(path) => { setShowNew(false); reloadTree(); open(path) }} onCancel={() => setShowNew(false)} />
                : <NewModel projectId={projectId!} onCreated={(path) => { setShowNew(false); reloadTree(); open(path) }} onCancel={() => setShowNew(false)} />}
            </div>
          ) : (
            <>
              <div className="ide-tabs">
                {tabs.map((t) => (
                  <div key={t.path} className={'ide-tab' + (t.path === active ? ' on' : '')} title={t.path} onClick={() => setActive(t.path)}>
                    <span>{baseName(t.path)}</span>
                    {dirty(t) ? <span className="dot" title="Unsaved changes">●</span> : null}
                    <button className="x" aria-label={`Close ${t.path}`} onClick={(e) => { e.stopPropagation(); close(t.path) }}>×</button>
                  </div>
                ))}
              </div>
              {tab ? (
                <>
                  <div className="ide-toolbar">
                    <span className="mono path">{tab.path}</span>
                    <div className="row">
                      {canEdit && <button onClick={() => save()} disabled={!dirty(tab)}>Save</button>}
                      {isSql(tab.path) && <>
                        <button className="ghost" onClick={runCompile} disabled={!!busy} title="Ctrl+Shift+Enter. Compiles the selection, or the whole file.">{busy === 'compile' ? 'Compiling…' : 'Compile'}</button>
                        {canEdit && <button className="ghost" onClick={() => runLint()} disabled={!!busy} title="Check the SQL style with SQLFluff">{busy === 'lint' ? 'Linting…' : 'Lint'}</button>}
                        {canEdit && <button className="ghost" onClick={() => runFormat()} disabled={!!busy} title="Fix what SQLFluff can fix. Review, then save.">{busy === 'format' ? 'Formatting…' : 'Format'}</button>}
                        <select value={limit} onChange={(e) => setLimit(Number(e.target.value))} title="Row limit for preview">
                          {[100, 500, 1000, 5000].map((n) => <option key={n} value={n}>{n} rows</option>)}
                        </select>
                        <button onClick={runPreview} disabled={!!busy} title="Ctrl+Enter. Runs the selection, or the whole file, and shows rows.">{busy === 'preview' ? 'Running…' : 'Preview'}</button>
                        {model && <button onClick={() => { setBottom('compare'); if (bottomPane.collapsed) bottomPane.setCollapsed(false); setCompareKey((k) => k + 1) }} title="Compare your table with the same model in Production: rows, columns, values and a profile. Run the model first.">Compare to Prod</button>}
                        {canEdit && model && <button className="primary" onClick={() => runCommand(`run --select ${model}`)} title={`Runs dbt run --select ${model} in the Run dbt panel. Change the command there if you want build, test or upstream models.`}>Run</button>}
                      </>}
                      {kind === 'python' && canEdit && <>
                        <button onClick={pyFormat} disabled={!!pyBusy} title="Alt+Shift+F. Sorts the imports and formats the file with Ruff.">{pyBusy === 'format' ? 'Formatting…' : 'Format'}</button>
                        <button onClick={() => { setAnalysisKey((k) => k + 1); setBottom('py-problems') }} disabled={analysing} title="Check the syntax and style (this also runs as you type)">{analysing ? 'Checking…' : 'Check'}{analysis && !analysing ? ` (${analysis.violations.length})` : ''}</button>
                      </>}
                      {pipeline && <>
                        <select value={resource} onChange={(e) => setResource(e.target.value)} title="Load one resource, or all of them">
                          <option value="">All resources</option>
                          {(analysis?.resources ?? []).filter((r) => r.kind !== 'source').map((r) => <option key={`${r.kind}${r.name}`} value={r.name}>{r.name}</option>)}
                        </select>
                        {canEdit && <>
                          <select value={pages} onChange={(e) => setPages(Number(e.target.value))} title="A test load stops each resource after this many pages of items">
                            {[1, 5, 20, 100].map((n) => <option key={n} value={n}>test: {n} page{n === 1 ? '' : 's'}</option>)}
                            <option value={0}>test: everything</option>
                          </select>
                          <button onClick={() => pipelineRun(pipeline, 'test')} disabled={!!pyBusy || analysis?.syntax_error} title="Ctrl+Enter. Loads a sample into a throwaway DuckDB file and shows the rows. Your warehouse is not touched.">{pyBusy === 'test' ? 'Starting…' : 'Test'}</button>
                          {missingPkgs.length > 0 && (
                            <button className="warn" onClick={() => fixPackages(pipeline, missingPkgs.map((p) => ({ package: p })))} disabled={!!pyBusy}
                              title={`Not installed for this pipeline: ${missingPkgs.join(', ')}. Adds them to its requirements and builds the environment.`}>
                              Fix {missingPkgs.length} missing package{missingPkgs.length === 1 ? '' : 's'}
                            </button>
                          )}
                          {(analysis?.requirements?.exists || analysis?.requirements?.central) && (
                            <button onClick={() => pipelineInstall(pipeline)} disabled={!!pyBusy} title={analysis?.requirements?.venv.ready === false ? "Packages are listed but not installed yet. Builds this pipeline's Python environment now." : "Packages installed. Rebuilds this pipeline's Python environment from its requirements."}>
                              Install deps{analysis?.requirements?.venv.ready === false ? ' •' : ''}
                            </button>
                          )}
                          <button className="primary" onClick={() => pipelineRun(pipeline, 'run')} disabled={!!pyBusy || analysis?.syntax_error} title="Loads into your development database">{pyBusy === 'run' ? 'Starting…' : 'Run pipeline'}</button>
                        </>}
                        <Link to={`/p/${projectId}/ingest`} title="All pipelines">Ingestion</Link>
                        <Link to={`/p/${projectId}/lineage?focus=${encodeURIComponent('dlt.' + pipeline)}`}>Lineage</Link>
                      </>}
                      {kind === 'reqs' && canEdit && owner && (
                        <button className="primary" onClick={() => pipelineInstall(owner)} disabled={!!pyBusy} title="Build the Python environment for this requirements file now">Install deps</button>
                      )}
                    </div>
                  </div>
                  {canEdit && tab.content.includes('<<<<<<<') && (
                    <ConflictBanner projectId={projectId!} path={tab.path} content={tab.content}
                      onChange={(text) => setTabs((ts) => ts.map((t) => (t.path === tab.path ? { ...t, content: text } : t)))} />
                  )}
                  <div className="ide-editor">
                    <CodeMirror
                      key={tab.path}
                      value={tab.content}
                      height="100%"
                      readOnly={!canEdit}
                      extensions={editorExtensions}
                      onCreateEditor={(view) => { viewRef.current = view }}
                      onChange={(v) => setTabs((ts) => ts.map((t) => (t.path === tab.path ? { ...t, content: v } : t)))}
                    />
                  </div>
                </>
              ) : (
                <div className="ide-empty">
                  <p>Open a file from the tree, or search the project.</p>
                  <p className="sub"><kbd>Ctrl</kbd> <kbd>Enter</kbd> previews, <kbd>Ctrl</kbd> <kbd>Shift</kbd> <kbd>Enter</kbd> compiles, <kbd>Ctrl</kbd> <kbd>S</kbd> saves.
                    {completion && !completion.ready ? ' Run "parse" or "build" once to turn on autocomplete.' : ''}</p>
                  {canEdit && <button onClick={() => setShowNew('blank')}>Create a model</button>}
                  {canEdit && <button onClick={() => setShowNew('template')}>Start from a template</button>}
                </div>
              )}
              <Splitter dir="row" invert size={bottomPane.size} min={bottomPane.min} max={bottomMax} collapsed={bottomPane.collapsed}
                onChange={bottomPane.setSize} onToggle={bottomPane.toggle} onReset={bottomPane.reset} label="Resize the results pane" />
              <div className="ide-bottom" style={{ flex: `0 0 ${bottomPane.collapsed ? 34 : Math.min(bottomPane.size, bottomMax())}px`, minHeight: 0 }}>
                <div className="ide-bottom-tabs">
                  {bottomTabs.map((b) => (
                    <button key={b} className={bottom === b ? 'on' : ''} onClick={() => { setBottom(b); if (bottomPane.collapsed) bottomPane.setCollapsed(false) }}>
                      {b === 'lint' && lint ? `Lint (${lint.violations.length})`
                        : b === 'py-problems' ? `Problems${kind === 'reqs' ? (reqProblems.length ? ` (${reqProblems.length})` : '') : analysis ? ` (${analysis.violations.length})` : ''}`
                        : BOTTOM_LABEL[b]}
                      {b === 'results' && preview ? <span className="count">{preview.row_count}</span> : null}
                    </button>
                  ))}
                </div>
                <div className="ide-bottom-body" style={bottomPane.collapsed ? { display: 'none' } : undefined}>
                  {ai && bottomTabs.includes('ai') && (
                    <div style={{ display: bottom === 'ai' ? 'block' : 'none', height: '100%' }}>
                      <AiPanel base={base} ai={ai} path={active} content={tab?.content ?? ''} fix={fix} onFixTaken={fixTaken} onApply={applyAi}
                        onOpen={(p) => void open(p)} onFiles={reloadTree} filesKey={savedKey} />
                    </div>
                  )}
                  {bottom === 'results' && <ResultsGrid preview={preview} busy={busy === 'preview'} />}
                  {bottom === 'compiled' && (compiled ? (
                    <div>
                      <div className="sub" style={{ marginBottom: 6 }}>Compiled from {compiled.from} in {fmtSecs(compiled.elapsed)}</div>
                      <CodeMirror value={compiled.sql ?? ''} readOnly editable={false} extensions={[sql(), editorTheme]} />
                    </div>
                  ) : <p className="sub">{busy === 'compile' ? 'Compiling…' : 'Press Compile to see the SQL dbt will run.'}</p>)}
                  {bottom === 'lint' && <LintPanel lint={lint && lint.file === active ? lint : null} busy={busy === 'lint'} onGo={goTo} onFixRule={canEdit ? (c) => runFormat([c]) : undefined} rulesLink={`/p/${projectId}/quality`} />}
                  <div style={{ display: bottom === 'run' ? 'block' : 'none', height: '100%' }}>
                    <Runner base={base} canRun={canEdit} completion={completion ?? null} model={model} fill={cmdFill} onBeforeRun={saveAll} onFinished={onRunDone} />
                  </div>
                  {bottom === 'py-console' && <PyConsole projectId={projectId!} base={base} name={owner} runId={runId} onPick={setRunId} refreshKey={runsKey} onDone={(st) => onPyRunDone(owner, st)}
                    onFixMissing={canEdit ? (m) => fixPackages(owner, [{ module: m }]) : undefined} />}
                  {bottom === 'py-data' && pipeline && <PyData base={base} name={pipeline} refreshKey={dataKey} />}
                  {bottom === 'py-problems' && (kind === 'reqs' ? (
                    reqProblems.length === 0 ? <p className="sub">Every line is a valid requirement.</p> : (
                      <ul className="py-problems">{reqProblems.map((p, i) => <li key={i} className={p.level === 'error' ? 'err' : 'warn'}><b>line {p.line}</b> {p.message}</li>)}</ul>
                    )
                  ) : <PyProblems analysis={analysis && analysis.path === active ? analysis : null} busy={analysing} onGo={goTo} canEdit={canEdit}
                    onFormat={pyFormat} onAddPackage={(pkg) => owner && addPackage(owner, pkg)}
                    onFixAll={(pkgs) => owner && fixPackages(owner, pkgs.map((p) => ({ package: p })))} />)}
                  {bottom === 'py-config' && pipeline && <PyConfig base={base} projectId={projectId!} name={pipeline} analysis={analysis && analysis.path === active ? analysis : null} canEdit={canEdit}
                    onGo={goTo} onOpen={open} onReset={(r) => pipelineReset(pipeline, r)} onSaved={() => setAnalysisKey((k) => k + 1)} />}
                  {bottom === 'py-reqs' && pipeline && <PyRequirementsPanel base={base} name={pipeline} canEdit={canEdit} refreshKey={reqKey}
                    onInstall={() => pipelineInstall(pipeline)} onChanged={() => { setAnalysisKey((k) => k + 1); reloadTree() }} onOpen={open} />}
                  {bottom === 'compare' && <CompareProd base={base} model={model} refreshKey={compareKey} />}
                  {bottom === 'details' && <Details node={node.data ?? null} completion={completion} projectId={projectId!} onOpen={open} />}
                </div>
              </div>
            </>
          )}
        </div>
        {model && !showNew && (
          <ModelSide projectId={projectId!} node={node.data ?? null} refreshKey={ranKey} onOpen={open}
            pathOf={(uid) => completion?.models.find((m) => uid.endsWith('.' + m.name) && m.path)?.path}
            branch={project?.read_only ? undefined : project?.git?.branch} changed={Object.keys(changes ?? {}).length} />
        )}
      </div>
    </div>
  )
}

// ---- file tree --------------------------------------------------------------------------------

interface Folder { name: string; path: string; folders: Folder[]; files: string[] }
function buildTree(entries: TreeEntry[]): Folder {
  const root: Folder = { name: '', path: '', folders: [], files: [] }
  const folder = (path: string): Folder => {
    if (!path) return root
    const parent = folder(path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '')
    let f = parent.folders.find((x) => x.path === path)
    if (!f) { f = { name: baseName(path), path, folders: [], files: [] }; parent.folders.push(f) }
    return f
  }
  for (const e of entries) {
    if (e.dir) folder(e.path)
    else folder(e.path.includes('/') ? e.path.slice(0, e.path.lastIndexOf('/')) : '').files.push(e.path)
  }
  const sort = (f: Folder) => { f.folders.sort((a, b) => a.name.localeCompare(b.name)); f.files.sort(); f.folders.forEach(sort) }
  sort(root)
  return root
}

type Naming = { kind: 'file' | 'folder' | 'rename'; at: string; value: string } | null

const CHANGE_BADGE: Record<string, string> = { modified: 'M', added: 'A', deleted: 'D', renamed: 'R', conflict: '!' }

function FileTree({ base, entries, changes, active, canEdit, onNew, completion, onCommand, onOpen, onChanged, onError }: {
  base: string; entries: TreeEntry[]; changes: Record<string, string>; active: string; canEdit: boolean; onNew: (kind: 'blank' | 'template') => void
  completion: CompletionData | null; onCommand: (text: string) => Promise<boolean>
  onOpen: (path: string, line?: number) => void
  onChanged: (from?: string, to?: string) => void
  onError: (e: string | null) => void
}) {
  const [mode, setMode] = useState<'files' | 'search'>('files')
  const [filter, setFilter] = useState('')
  const [query, setQuery] = useState('')
  const [hits, setHits] = useState<{ path: string; line: number; text: string }[] | null>(null)
  const [openDirs, setOpenDirs] = useState<Set<string>>(() => new Set(['models']))
  const [naming, setNaming] = useState<Naming>(null)
  const [menu, setMenu] = useState<{ x: number; y: number; path: string; dir: boolean } | null>(null)
  useEffect(() => {
    if (!menu) return
    const close = () => setMenu(null)
    window.addEventListener('click', close); window.addEventListener('keydown', close); window.addEventListener('resize', close)
    return () => { window.removeEventListener('click', close); window.removeEventListener('keydown', close); window.removeEventListener('resize', close) }
  }, [menu])
  // a folder you just made shows at once, without waiting for the tree to reload (empty folders are only on disk, not in git)
  const [newDirs, setNewDirs] = useState<string[]>([])
  // deleted files are gone from disk, so add them back as struck-through rows
  const deleted = useMemo(() => Object.keys(changes).filter((p) => changes[p] === 'deleted'), [changes])
  const root = useMemo(() => {
    const have = new Set(entries.map((e) => e.path))
    return buildTree([...entries, ...newDirs.map((path) => ({ path, dir: true })), ...deleted.filter((p) => !have.has(p)).map((path) => ({ path, dir: false }))])
  }, [entries, newDirs, deleted])
  // folders that contain a change get a dot
  const dirty = useMemo(() => {
    const s = new Set<string>()
    for (const p of Object.keys(changes)) { const parts = p.split('/'); for (let i = 1; i < parts.length; i++) s.add(parts.slice(0, i).join('/')) }
    return s
  }, [changes])

  // Keep the active file's folders open.
  useEffect(() => {
    if (!active.includes('/')) return
    setOpenDirs((s) => {
      const n = new Set(s)
      const parts = active.split('/')
      for (let i = 1; i < parts.length; i++) n.add(parts.slice(0, i).join('/'))
      return n
    })
  }, [active])

  useEffect(() => {
    if (mode !== 'search' || query.length < 2) { setHits(null); return }
    const t = setTimeout(() => api.get<typeof hits>(`${base}/ide/search${qs({ q: query })}`).then(setHits).catch((e) => onError(e.message)), 250)
    return () => clearTimeout(t)
  }, [query, mode, base, onError])

  const toggle = (p: string) => setOpenDirs((s) => { const n = new Set(s); if (n.has(p)) n.delete(p); else n.add(p); return n })
  // A folder you click is the target for new files and folders; opening a file moves the target to its folder.
  const [picked, setPicked] = useState<string | null>(null)
  useEffect(() => setPicked(null), [active])
  const selectedDir = picked ?? (active.includes('/') ? active.slice(0, active.lastIndexOf('/')) : 'models')
  const [dropOn, setDropOn] = useState<string | null>(null)
  const move = async (src: string, target: string) => {
    const dest = target ? `${target}/${baseName(src)}` : baseName(src)
    if (dest === src || target === src || target.startsWith(src + '/')) return
    if (src.includes('/') ? src.slice(0, src.lastIndexOf('/')) === target : target === '') return
    try {
      await api.post(`${base}/ide/rename`, { src, dest })
      setNewDirs((d) => d.map((x) => (x === src || x.startsWith(src + '/') ? dest + x.slice(src.length) : x)))
      if (target) setOpenDirs((o) => new Set(o).add(target))
      setMadeMsg(`Moved ${src} to ${target || 'project root'}`)
      setTimeout(() => setMadeMsg(null), 6000)
      onChanged(src, dest)
      onError(null)
    } catch (e) {
      onError((e as Error).message)
    }
  }
  const dragProps = (path: string) => canEdit ? {
    draggable: true,
    onDragStart: (e: React.DragEvent) => { e.dataTransfer.setData('text/plain', path); e.dataTransfer.effectAllowed = 'move' },
  } : {}
  const dropProps = (target: string) => canEdit ? {
    onDragOver: (e: React.DragEvent) => { e.preventDefault(); e.stopPropagation(); e.dataTransfer.dropEffect = 'move'; if (dropOn !== target) setDropOn(target) },
    onDragLeave: () => setDropOn((d) => (d === target ? null : d)),
    onDrop: (e: React.DragEvent) => { e.preventDefault(); e.stopPropagation(); setDropOn(null); const src = e.dataTransfer.getData('text/plain'); if (src) move(src, target) },
  } : {}

  const submitting = useRef(false)
  const namingRef = useRef(naming)
  namingRef.current = naming
  const submitRef = useRef<() => void>(() => {})
  const [madeMsg, setMadeMsg] = useState<string | null>(null)
  const submitNaming = async () => {
    if (!naming || !naming.value.trim()) { setNaming(null); return }
    if (submitting.current) return
    submitting.current = true
    // a leading / means from the project root; otherwise it goes in the selected folder
    const fromRoot = naming.value.trim().startsWith('/')
    const value = naming.value.trim().replace(/^\/+/, '')
    try {
      if (naming.kind === 'file') {
        const path = naming.at ? `${naming.at}/${value}` : value
        const withExt = /\.\w+$/.test(path) ? path : `${path}.sql`
        await api.put(`${base}/files/content`, { path: withExt, content: '' })
        onChanged()
        onOpen(withExt)
      } else if (naming.kind === 'folder') {
        const path = naming.at && !fromRoot ? `${naming.at}/${value}` : value
        await api.post(`${base}/ide/folder`, { path })
        setNewDirs((d) => [...d, path])
        setOpenDirs((s) => {
          const n = new Set(s).add(path)
          // open every parent so the new folder is on screen
          path.split('/').slice(0, -1).reduce((acc, part) => { const q = acc ? `${acc}/${part}` : part; n.add(q); return q }, '')
          return n
        })
        setMadeMsg(`Created folder ${path}`)
        setTimeout(() => {
          const el = document.querySelector(`[data-dir="${CSS.escape(path)}"]`)
          el?.scrollIntoView({ block: 'nearest' })
        }, 50)
        setTimeout(() => setMadeMsg(null), 6000)
        onChanged()
      } else {
        const parent = naming.at.includes('/') ? naming.at.slice(0, naming.at.lastIndexOf('/')) : ''
        const dest = parent ? `${parent}/${value}` : value
        if (dest !== naming.at) {
          await api.post(`${base}/ide/rename`, { src: naming.at, dest })
          setNewDirs((d) => d.filter((x) => x !== naming.at && !x.startsWith(naming.at + '/')))
          onChanged(naming.at, dest)
        }
      }
      onError(null)
      setNaming(null)
    } catch (e) {
      onError((e as Error).message)
    } finally {
      submitting.current = false
    }
  }
  const remove = async (path: string, dir: boolean) => {
    if (!window.confirm(`Delete ${path}?`)) return
    try {
      if (dir) await api.del(`${base}/ide/folder${qs({ path })}`)
      else await api.del(`${base}/files/content${qs({ path })}`)
      setNewDirs((d) => d.filter((x) => x !== path && !x.startsWith(path + '/')))
      onChanged(path)
      onError(null)
    } catch (e) {
      onError((e as Error).message)
    }
  }

  const nameInput = (
    <input
      autoFocus
      className="tree-input"
      value={naming?.value ?? ''}
      placeholder={naming?.kind === 'folder' ? `new folder in ${naming.at || 'project root'}` : naming?.kind === 'file' ? 'name.sql' : ''}
      onChange={(e) => setNaming((n) => (n ? { ...n, value: e.target.value } : n))}
      onKeyDown={(e) => { if (e.key === 'Enter') submitNaming(); if (e.key === 'Escape') setNaming(null) }}
      onBlur={() => setTimeout(() => { if (namingRef.current?.kind === 'folder' && namingRef.current.value.trim()) submitRef.current(); else setNaming(null) }, 150)}
    />
  )
  submitRef.current = submitNaming
  const rowActions = (path: string, dir: boolean) => canEdit && (
    <span className="tree-acts">
      {dir && <button title="New file here" onClick={(e) => { e.stopPropagation(); setOpenDirs((s) => new Set(s).add(path)); setNaming({ kind: 'file', at: path, value: '' }) }}>+</button>}
      <button title="Rename" onClick={(e) => { e.stopPropagation(); setNaming({ kind: 'rename', at: path, value: baseName(path) }) }}>✎</button>
      <button title={dir ? 'Delete (empty folders only)' : 'Delete'} onClick={(e) => { e.stopPropagation(); remove(path, dir) }}>🗑</button>
    </span>
  )

  const openMenu = (e: React.MouseEvent, path: string, dir: boolean) => {
    const node = dir ? null : completion?.models.find((m) => m.path === path)
    if (!dir && !node) return // not a model, seed or snapshot: keep the browser's menu
    setPicked(dir ? path : null)
    e.preventDefault()
    setMenu({ x: Math.min(e.clientX, window.innerWidth - 230), y: Math.min(e.clientY, window.innerHeight - 260), path, dir })
  }
  const menuItems = (): { label: string; cmd: string; act?: () => void }[] => {
    if (!menu) return []
    if (menu.dir) return [
      { label: 'New folder here', cmd: '', act: () => { setOpenDirs((o) => new Set(o).add(menu.path)); setNaming({ kind: 'folder', at: menu.path, value: '' }) } },
      { label: 'New file here', cmd: '', act: () => { setOpenDirs((o) => new Set(o).add(menu.path)); setNaming({ kind: 'file', at: menu.path, value: '' }) } },
      { label: 'Build this folder', cmd: `build --select path:${menu.path}` }, { label: 'Run this folder', cmd: `run --select path:${menu.path}` },
      { label: 'Test this folder', cmd: `test --select path:${menu.path}` }]
    const n = completion?.models.find((m) => m.path === menu.path)
    if (!n) return []
    const s = `--select ${n.name}`
    if (n.type === 'seed') return [{ label: 'Seed this', cmd: `seed ${s}` }, { label: 'Build this (seed + tests)', cmd: `build ${s}` }, { label: 'Test this', cmd: `test ${s}` }]
    if (n.type === 'snapshot') return [{ label: 'Snapshot this', cmd: `snapshot ${s}` }, { label: 'Build this', cmd: `build ${s}` }]
    return [{ label: 'Build this', cmd: `build ${s}` }, { label: 'Run this', cmd: `run ${s}` }, { label: 'Test this', cmd: `test ${s}` },
      { label: 'Build with upstream', cmd: `build --select +${n.name}` }, { label: 'Build with downstream', cmd: `build --select ${n.name}+` },
      { label: 'Compile this', cmd: `compile ${s}` }, { label: 'Run, rebuilding from scratch', cmd: `run ${s} --full-refresh` }]
  }

  const f = filter.toLowerCase()
  const matches = (folder: Folder): boolean => !f || folder.files.some((p) => p.toLowerCase().includes(f)) || folder.folders.some(matches)
  const render = (folder: Folder, depth: number): React.ReactNode => (
    <>
      {folder.folders.filter(matches).map((d) => {
        const isOpen = !!f || openDirs.has(d.path)
        return (
          <div key={d.path}>
            {naming?.kind === 'rename' && naming.at === d.path ? <div style={{ paddingLeft: depth * 12 + 6 }}>{nameInput}</div> : (
              <div className={'tree-row dir' + (dirty.has(d.path) ? ' has-chg' : '') + (picked === d.path ? ' on' : '') + (dropOn === d.path ? ' drop' : '')} data-dir={d.path} {...dragProps(d.path)} {...dropProps(d.path)} style={{ paddingLeft: depth * 12 + 6 }} onClick={() => { toggle(d.path); setPicked(d.path) }} onContextMenu={(e) => canEdit && openMenu(e, d.path, true)}>
                <span className="caret">{isOpen ? '▾' : '▸'}</span><span className="name">{d.name}</span>{dirty.has(d.path) && <span className="chg-dot" title="Contains changes" />}{rowActions(d.path, true)}
              </div>
            )}
            {isOpen && <>
              {naming && naming.kind !== 'rename' && naming.at === d.path && <div style={{ paddingLeft: (depth + 1) * 12 + 18 }}>{nameInput}</div>}
              {render(d, depth + 1)}
            </>}
          </div>
        )
      })}
      {folder.files.filter((p) => !f || p.toLowerCase().includes(f)).map((p) => (
        naming?.kind === 'rename' && naming.at === p ? <div key={p} style={{ paddingLeft: depth * 12 + 18 }}>{nameInput}</div> : (
          <div key={p} className={'tree-row file' + (p === active ? ' on' : '') + (changes[p] ? ' chg-' + changes[p] : '')} {...dragProps(p)} {...dropProps(p.includes('/') ? p.slice(0, p.lastIndexOf('/')) : '')} style={{ paddingLeft: depth * 12 + 18 }} title={changes[p] ? `${p} (${changes[p]})` : p} onClick={() => onOpen(p)} onContextMenu={(e) => canEdit && openMenu(e, p, false)}>
            <span className={'ficon ' + (p.split('.').pop() ?? '')}>{p.endsWith('.sql') ? '◆' : /\.ya?ml$/.test(p) ? '≡' : '·'}</span>
            <span className="name">{baseName(p)}</span>{changes[p] && <span className="chg-badge">{CHANGE_BADGE[changes[p]] ?? 'M'}</span>}{rowActions(p, false)}
          </div>
        )
      ))}
    </>
  )

  return (
    <div className="ide-tree">
      {menu && (
        <div className="ctx-menu" style={{ left: menu.x, top: menu.y }} role="menu" onClick={(e) => e.stopPropagation()}>
          {menuItems().map((m) => <button key={m.label} role="menuitem" onClick={() => { setMenu(null); if (m.act) m.act(); else onCommand(m.cmd) }}>{m.label}{m.cmd && <span className="hint mono">{m.cmd}</span>}</button>)}
        </div>
      )}
      <div className="ide-tree-head">
        <div className="seg">
          <button className={mode === 'files' ? 'on' : ''} onClick={() => setMode('files')}>Files</button>
          <button className={mode === 'search' ? 'on' : ''} onClick={() => setMode('search')}>Search</button>
        </div>
        {canEdit && mode === 'files' && (
          <div className="row" style={{ gap: 2 }}>
            <button className="ghost icon" title={`New file in ${selectedDir}`} onClick={() => { setOpenDirs((s) => new Set(s).add(selectedDir)); setNaming({ kind: 'file', at: selectedDir, value: '' }) }}>+ file</button>
            <button className="ghost icon" title={`New folder in ${selectedDir}`} onClick={() => { setOpenDirs((s) => new Set(s).add(selectedDir)); setNaming({ kind: 'folder', at: selectedDir, value: '' }) }}>+ folder</button>
          </div>
        )}
      </div>
      {mode === 'files' ? (
        <>
          {madeMsg && <div className="hint" style={{ padding: '0 10px 6px', color: 'var(--accent)' }} role="status">{madeMsg}</div>}
          <input placeholder="Filter files" value={filter} onChange={(e) => setFilter(e.target.value)} className="tree-filter" />
          <div className={'tree-list' + (dropOn === '' ? ' drop' : '')} {...dropProps('')}>
            {naming && naming.kind !== 'rename' && naming.at === '' && <div style={{ paddingLeft: 18 }}>{nameInput}</div>}
            {render(root, 0)}
          </div>
        </>
      ) : (
        <>
          <input autoFocus placeholder="Search text in all files" value={query} onChange={(e) => setQuery(e.target.value)} className="tree-filter" />
          <div className="tree-list">
            {hits === null ? <p className="sub" style={{ padding: 8 }}>Type at least 2 characters.</p>
              : hits.length === 0 ? <p className="sub" style={{ padding: 8 }}>No matches.</p>
              : hits.map((h, i) => (
                <div key={i} className="hit" onClick={() => onOpen(h.path, h.line)}>
                  <div className="mono hit-path">{h.path}:{h.line}</div>
                  <div className="mono hit-text">{h.text}</div>
                </div>
              ))}
          </div>
        </>
      )}
      {canEdit && (
        <div className="tree-foot">
          <button onClick={() => onNew('blank')}><Icon name="plus" size={14} /> New model</button>
          <button className="ghost" onClick={() => onNew('template')}>From template</button>
        </div>
      )}
    </div>
  )
}

// ---- bottom panel -----------------------------------------------------------------------------

function LintPanel({ lint, busy, onGo, onFixRule, rulesLink }: { lint: LintResult | null; busy: boolean; onGo: (line: number) => void; onFixRule?: (code: string) => void; rulesLink: string }) {
  if (busy) return <p className="sub">Linting…</p>
  if (!lint) return <p className="sub">Press Lint to check this model with SQLFluff, or Format to fix what it can.</p>
  const head = <div className="sub" style={{ marginBottom: 6 }}>SQLFluff, {lint.dialect} dialect, {lint.own_config ? "the project's .sqlfluff" : 'Eltmo defaults'}. <Link to={rulesLink}>Change the team rules</Link></div>
  if (!lint.violations.length) return <>{head}<p style={{ margin: 0 }}>No problems found.</p></>
  return (
    <>
      {head}
      <table className="lint-table">
        <tbody>
          <ViolationRows file={lint.file} violations={lint.violations} onGo={(v) => onGo(v.line)} onFixRule={onFixRule} />
        </tbody>
      </table>
    </>
  )
}

function cell(v: unknown) {
  if (v === null || v === undefined) return <span className="null">null</span>
  if (typeof v === 'object') return JSON.stringify(v)
  return String(v)
}

function ResultsGrid({ preview, busy }: { preview: Preview | null; busy: boolean }) {
  if (busy) return <p className="sub">Running query with dbt show…</p>
  if (!preview) return <p className="sub">Press Preview (Ctrl+Enter) to run the file or the selected SQL and see rows here.</p>
  const csv = () => {
    const esc = (v: unknown) => { const s = v === null || v === undefined ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s }
    const text = [preview.columns.map(esc).join(','), ...preview.rows.map((r) => r.map(esc).join(','))].join('\n')
    const a = document.createElement('a')
    a.href = URL.createObjectURL(new Blob([text], { type: 'text/csv' }))
    a.download = 'preview.csv'
    a.click()
    URL.revokeObjectURL(a.href)
  }
  return (
    <div>
      <div className="spread" style={{ marginBottom: 6 }}>
        <span className="sub">
          {preview.row_count} row{preview.row_count === 1 ? '' : 's'}{preview.truncated ? ` (limited to ${preview.limit})` : ''} · {preview.columns.length} columns · {fmtSecs(preview.elapsed)}
        </span>
        <button className="ghost" onClick={csv} disabled={!preview.rows.length}>Download CSV</button>
      </div>
      {!!preview.masked?.length && <div className="notice" style={{ marginBottom: 8 }}>Values of {preview.masked.join(', ')} are masked: they are tagged sensitive and you do not have access to see them.</div>}
      <div className="grid-wrap">
        <table className="results">
          <thead><tr><th className="rn">#</th>{preview.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
          <tbody>
            {preview.rows.map((r, i) => (
              <tr key={i}><td className="rn">{i + 1}</td>{r.map((v, j) => <td key={j} className={typeof v === 'number' ? 'num' : ''}>{cell(v)}</td>)}</tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function Details({ node, completion, projectId, onOpen }: {
  node: NodeInfo | null; completion: CompletionData | null; projectId: string; onOpen: (path: string) => void
}) {
  if (!node) return <p className="sub">Open a model, seed or snapshot to see its parents and children. Run "parse" if a new file isn't listed yet.</p>
  const pathOf = (uid: string) => completion?.models.find((m) => uid.endsWith('.' + m.name) && m.path)?.path
  const item = (uid: string) => {
    const path = pathOf(uid)
    const label = uid.split('.').slice(2).join('.') || uid
    const kind = uid.split('.')[0]
    return (
      <li key={uid}>
        <span className="badge">{kind}</span>{' '}
        {path ? <a href="#" onClick={(e) => { e.preventDefault(); onOpen(path) }}>{label}</a> : <span className="mono">{label}</span>}
      </li>
    )
  }
  return (
    <div className="grid g3 details">
      <div>
        <h3>{node.resource_type}</h3>
        <div className="mono"><b>{node.name}</b></div>
        {node.materialized && <div className="sub">materialized as {node.materialized}</div>}
        <p>{node.description || <span className="sub">No description yet.</span>}</p>
        <Link to={`/p/${projectId}/catalog/${encodeURIComponent(node.unique_id)}`}>Open in catalog</Link>
        {' · '}
        <Link to={`/p/${projectId}/lineage?focus=${encodeURIComponent(node.unique_id)}`}>Lineage</Link>
      </div>
      <div><h3>Parents ({node.parents.length})</h3><ul className="plain">{node.parents.map(item)}</ul></div>
      <div><h3>Children ({node.children.length})</h3><ul className="plain">{node.children.map(item)}</ul></div>
    </div>
  )
}
