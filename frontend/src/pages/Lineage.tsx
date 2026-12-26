import dagre from '@dagrejs/dagre'
import {
  Background, Controls, Handle, type NodeChange, MarkerType, MiniMap, Position, ReactFlow,
  type Edge, type Node, type NodeProps, type ReactFlowInstance,
} from '@xyflow/react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { qs, type ColumnEdge, type NodeSummary } from '../api'
import Icon from '../components/Icon'
import { ColumnList, ExpandButton, columnsHeight, type Sens } from '../components/LineageColumns'
import { ErrorBox, HealthBadge, NeedsArtifacts, Status, TypeBadge, healthDot, shortId, statusDot, useApi, Loading } from '../components/common'
import { ResizableGrid } from '../components/panes'
import { safeUrl } from '../components/safeUrl'

type GraphNode = NodeSummary & { columns?: string[] }
interface ModelGraph { nodes: GraphNode[]; edges: { source: string; target: string }[] }
interface ColumnGraph { reports?: { id: string; name: string; url: string; columns: string[] }[]; dashboards?: { id: number; name: string; url: string | null; columns: string[]; kind: string }[]; focus: { unique_id: string; column: string }; nodes: GraphNode[]; edges: ColumnEdge[]; warnings: Record<string, string> }
interface ColumnMap { columns: Record<string, string[]>; edges: ColumnEdge[]; warnings: Record<string, string> }

type Sel = { uid: string; col: string }
type CardData = {
  node: GraphNode; focus: boolean
  // Column expansion (kept apart from the header/body so other node badges merge cleanly)
  expandable: boolean; expanded: boolean; columns?: string[]; colsLoading: boolean
  active: string | null; traced: Set<string> | null; sens?: Record<string, Sens>
  onToggle: (uid: string) => void; onPick: (uid: string, col: string) => void
}

const NO_COLUMNS = new Set(['bi_dashboard', 'report', 'exposure', 'metric', 'semantic_model'])

function Card({ data }: NodeProps<Node<CardData>>) {
  const n = data.node
  return (
    <div className={`lnode t-${n.resource_type} ${data.focus ? 'focus' : ''} ${data.expanded ? 'open' : ''} ${n.health && n.health.status !== 'healthy' && n.health.status !== 'unknown' ? 'h-' + n.health.status : ''}`}>
      <div className="h">
        {n.health
          ? <span className={healthDot(n.health)} title={`${n.health.upstream_only ? 'Upstream failing' : n.health.status}${n.health.reason ? ': ' + n.health.reason : ''}`} />
          : <span className={statusDot(n.last_run?.status)} title={n.last_run?.status ?? 'never run'} />}
        <span className="n" title={`${n.source_name ? `${n.source_name}.` : ''}${n.label ?? n.name}`}>{n.source_name ? `${n.source_name}.` : ''}{n.label ?? n.name}</span>
        <span className="sub ntype">{n.resource_type.replace('_', ' ')}</span>
        {data.expandable && <ExpandButton open={data.expanded} onClick={() => data.onToggle(n.unique_id)} />}
      </div>
      {data.expanded ? (
        <ColumnList nodeId={n.unique_id} columns={data.columns} loading={data.colsLoading} active={data.active}
          traced={data.traced} sens={data.sens} onPick={(c) => data.onPick(n.unique_id, c)} />
      ) : (
        <>
          <Handle type="target" position={Position.Left} />
          <div style={{ padding: '4px 10px', color: 'var(--muted)', fontSize: 11 }}>
            {n.materialized ?? n.schema ?? ''}{n.group ? ` · ${n.group}` : ''}
          </div>
          <Handle type="source" position={Position.Right} />
        </>
      )}
    </div>
  )
}

const nodeTypes = { card: Card }

function layout(nodes: Node<CardData>[], edges: Edge[]) {
  const g = new dagre.graphlib.Graph()
  g.setGraph({ rankdir: 'LR', nodesep: 24, ranksep: 90 })
  g.setDefaultEdgeLabel(() => ({}))
  nodes.forEach((n) => g.setNode(n.id, { width: 220, height: n.data.expanded ? 34 + columnsHeight(n.data.columns?.length ?? 0) : 56 }))
  edges.forEach((e) => g.setEdge(e.source, e.target))
  dagre.layout(g)
  return nodes.map((n) => {
    const p = g.node(n.id)
    return { ...n, position: { x: p.x - p.width / 2, y: p.y - p.height / 2 } }
  })
}

export default function Lineage({ embeddedUid }: { embeddedUid?: string } = {}) {
  const { projectId } = useParams()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const focus = embeddedUid ?? params.get('focus') ?? ''
  const column = embeddedUid ? '' : params.get('column') ?? ''
  const [depth, setDepth] = useState(3)
  const [hidden, setHidden] = useState<Set<string>>(new Set(['seed']))
  const [findText, setFindText] = useState('')
  const [showAll, setShowAll] = useState(false)
  const [selected, setSelected] = useState<GraphNode | null>(null)
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const [sel, setSel] = useState<Sel | null>(focus && column ? { uid: focus, col: column.toLowerCase() } : null)
  const flow = useRef<ReactFlowInstance<Node<CardData>, Edge> | null>(null)
  // Where the user dragged tables to; anything not here keeps its automatic position.
  const [moved, setMoved] = useState<Record<string, { x: number; y: number }>>({})
  const lastToggled = useRef<string | null>(null)
  const prevPos = useRef<Record<string, { x: number; y: number }>>({})
  const base = `/api/projects/${projectId}`
  const { data: all } = useApi<ModelGraph>(`${base}/lineage`)
  const modelUrl = focus ? `${base}/lineage${qs({ focus, upstream: depth, downstream: depth })}` : `${base}/lineage`
  const { data: graph, error } = useApi<ModelGraph>(modelUrl)
  const { data: colGraphRaw, error: colError } = useApi<ColumnGraph>(sel ? `${base}/lineage/column${qs({ uid: sel.uid, column: sel.col })}` : null)
  const colGraph = sel && colGraphRaw && colGraphRaw.focus.unique_id === sel.uid && colGraphRaw.focus.column === sel.col ? colGraphRaw : null
  const expandedKey = [...expanded].sort().join(',')
  const { data: colMap, loading: mapLoading } = useApi<ColumnMap>(expandedKey ? `${base}/lineage/column-map${qs({ uids: expandedKey })}` : null)
  const { data: sensData } = useApi<{ columns: { unique_id: string; column: string; level: string; declared: boolean; derived: boolean }[] }>(expanded.size ? `${base}/lineage/sensitivity` : null)
  const sensBy = useMemo(() => {
    const out: Record<string, Record<string, Sens>> = {}
    sensData?.columns.forEach((s) => { (out[s.unique_id] ??= {})[s.column] = s })
    return out
  }, [sensData])
  const focusNode = all?.nodes.find((n) => n.unique_id === focus)

  // A column in the address (from the catalog or a link) starts a trace.
  useEffect(() => { setSel(focus && column ? { uid: focus, col: column.toLowerCase() } : null) }, [focus, column])
  // Tracing a column opens every table on its path so the column edges can be drawn.
  useEffect(() => {
    if (!colGraph) return
    const ids = new Set<string>([colGraph.focus.unique_id])
    colGraph.edges.forEach((e) => { ids.add(e.source); ids.add(e.target) })
    setExpanded((cur) => (cur.size === 0 || [...ids].some((i) => !cur.has(i)) ? new Set([...cur, ...ids]) : cur))
  }, [colGraph])

  // Once a trace arrives, frame the tables it touches.
  useEffect(() => {
    if (!colGraph) return
    const ids = new Set<string>([colGraph.focus.unique_id])
    colGraph.edges.forEach((e) => { ids.add(e.source); ids.add(e.target) })
    const t = setTimeout(() => flow.current?.fitView({ nodes: [...ids].map((id) => ({ id })), padding: 0.15, maxZoom: 1.2, duration: 400 }), 350)
    return () => clearTimeout(t)
  }, [colGraph])

  const toggle = useCallback((uid: string) => {
    lastToggled.current = uid
    setExpanded((cur) => { const n = new Set(cur); if (n.has(uid)) n.delete(uid); else n.add(uid); return n })
  }, [])
  const pick = useCallback((uid: string, col: string) => {
    setSel((cur) => (cur && cur.uid === uid && cur.col === col ? null : { uid, col }))
    setParams((p) => { const n = new URLSearchParams(p); n.delete('column'); return n }, { replace: true })
  }, [setParams])

  const { nodes, edges } = useMemo(() => {
    if (!graph) return { nodes: [], edges: [] }
    // What the trace covers, per node and per edge
    const tracedCols: Record<string, Set<string>> = {}
    const tracedEdge = new Set<string>()
    const ek = (e: ColumnEdge) => `${e.source}.${e.source_column}->${e.target}.${e.target_column}`
    if (colGraph) {
      const add = (u: string, c: string) => (tracedCols[u] ??= new Set()).add(c)
      add(colGraph.focus.unique_id, colGraph.focus.column)
      colGraph.edges.forEach((e) => { add(e.source, e.source_column); add(e.target, e.target_column); tracedEdge.add(ek(e)) })
    }
    // Nodes: the model graph, plus anything the trace reaches that is outside the current depth
    const byId = new Map(graph.nodes.map((n) => [n.unique_id, n]))
    colGraph?.nodes.forEach((n) => { if (!byId.has(n.unique_id) && !hidden.has(n.resource_type)) byId.set(n.unique_id, n) })
    // While a column is traced, show only the tables on its path, each with just its traced columns.
    const visible = [...byId.values()].filter((n) => colGraph ? !!tracedCols[n.unique_id] : (n.unique_id === focus || sel?.uid === n.unique_id || !hidden.has(n.resource_type)))
    const ids = new Set(visible.map((n) => n.unique_id))
    const allCols = (uid: string) => colMap?.columns[uid] ?? colGraph?.nodes.find((n) => n.unique_id === uid)?.columns
    const colsOf = (uid: string) => { const c = allCols(uid); return colGraph && tracedCols[uid] ? c?.filter((x) => tracedCols[uid].has(x)) : c }
    const ns: Node<CardData>[] = visible.map((n) => ({
      id: n.unique_id, type: 'card', position: { x: 0, y: 0 },
      data: {
        node: n, focus: n.unique_id === focus,
        expandable: !NO_COLUMNS.has(n.resource_type), expanded: expanded.has(n.unique_id) && !NO_COLUMNS.has(n.resource_type),
        columns: colsOf(n.unique_id), colsLoading: mapLoading,
        active: sel?.uid === n.unique_id ? sel.col : null, traced: colGraph ? tracedCols[n.unique_id] ?? new Set() : null,
        sens: sensBy[n.unique_id], onToggle: toggle, onPick: pick,
      },
    }))
    const open = (u: string) => ns.find((x) => x.id === u)?.data.expanded ?? false
    // Edges: model edges, replaced by column edges where both tables are open
    const pairs = new Map<string, { source: string; target: string }>()
    graph.edges.forEach((e) => pairs.set(`${e.source}->${e.target}`, e))
    colGraph?.edges.forEach((e) => pairs.set(`${e.source}->${e.target}`, { source: e.source, target: e.target }))
    const colEdges = new Map<string, ColumnEdge>()
    colMap?.edges.forEach((e) => colEdges.set(ek(e), e))
    colGraph?.edges.forEach((e) => colEdges.set(ek(e), e))
    const es: Edge[] = []
    const dim = !!colGraph
    for (const [key, pr] of pairs) {
      if (!ids.has(pr.source) || !ids.has(pr.target)) continue
      const cols = open(pr.source) && open(pr.target) ? [...colEdges.values()].filter((e) => e.source === pr.source && e.target === pr.target) : []
      if (cols.length === 0) {
        es.push({
          id: key, source: pr.source, target: pr.target,
          style: { stroke: '#a9b8af', opacity: dim ? 0.25 : 1 }, markerEnd: { type: MarkerType.ArrowClosed, color: '#a9b8af' },
        })
        continue
      }
      for (const e of cols) {
        const on = tracedEdge.has(ek(e))
        const color = e.transformation === 'transformed' ? '#c9691f' : '#17694f'
        es.push({
          id: ek(e), source: e.source, target: e.target, sourceHandle: `${e.source_column}-out`, targetHandle: `${e.target_column}-in`,
          animated: on && e.transformation === 'transformed', zIndex: on ? 10 : 0,
          style: { stroke: color, strokeWidth: on ? 2 : 1.2, opacity: dim && !on ? 0.12 : 0.9 },
          markerEnd: { type: MarkerType.ArrowClosed, color },
        })
      }
    }
    // Layout with the real heights, then pin the table that was just toggled so the page does not jump.
    let laid = layout(ns, es)
    const t = lastToggled.current
    const was = t ? prevPos.current[t] : undefined
    const now = t ? laid.find((n) => n.id === t) : undefined
    if (was && now) { const dy = was.y - now.position.y; laid = laid.map((n) => ({ ...n, position: { x: n.position.x, y: n.position.y + dy } })) }
    return { nodes: laid, edges: es }
  }, [graph, colGraph, colMap, mapLoading, sel, focus, hidden, sensBy, expanded, toggle, pick])
  const shown = useMemo(() => nodes.map((n) => (moved[n.id] ? { ...n, position: moved[n.id] } : n)), [nodes, moved])
  const onNodesChange = useCallback((raw: unknown) => {
    // Typed loosely: the array vs changeset shape differs between @xyflow/react releases.
    const changes = Array.from(raw as Iterable<NodeChange<Node<CardData>>>)
    const moves = changes.filter((c) => c.type === 'position' && c.position)
    if (moves.length === 0) return
    setMoved((cur) => { const n = { ...cur }; moves.forEach((c) => { if (c.type === 'position' && c.position) n[c.id] = c.position }); return n })
  }, [])
  useEffect(() => { prevPos.current = Object.fromEntries(nodes.map((n) => [n.id, n.position])); lastToggled.current = null }, [nodes])

  if (all && all.nodes.length === 0) return <NeedsArtifacts projectId={Number(projectId)} />
  const large = !focus && !showAll && (all?.nodes.length ?? 0) > 60
  const starts = (all?.nodes ?? []).filter((n) => n.resource_type === 'exposure' || n.resource_type === 'bi_dashboard' || n.resource_type === 'report' || n.resource_type === 'dlt_pipeline' || (n.resource_type === 'model' && n.access === 'public' && /^(dim|fct|exec|fin|mkt)_/.test(n.name))).slice(0, 18)
  const setFocus = (uid: string) => {
    setSel(null)
    if (embeddedUid) { const report = all?.nodes.find((n) => n.unique_id === uid && n.resource_type === 'report'); if (report?.url) navigate(report.url); else if (uid && uid !== embeddedUid) navigate(`/p/${projectId}/catalog/${encodeURIComponent(uid)}`); return }
    setParams(uid ? { focus: uid } : {})
  }

  return (
    <>
      <div className="page-head" style={{ marginBottom: 12, display: embeddedUid ? 'none' : undefined }}>
        <div>
          <h1>Lineage</h1>
          <div className="sub">
            {sel
              ? <>Tracing <b className="mono">{shortId(sel.uid)}.{sel.col}</b> · green = passed through, orange = transformed · 🔒 tagged sensitive, 🔓 carries sensitive data untagged, ◔ derived from it. Click the column again to clear.</>
              : <>{focus ? <>Around <b>{focusNode?.name ?? shortId(focus)}</b>, {depth} levels each way. </> : 'The whole project. Search for a model to focus on it, or double-click any node. '}Click <b>+</b> on a table to list its columns, then click a column to trace it.</>}
          </div>
        </div>
      </div>
      <div className="toolbar">
        <div className="row" style={{ flexWrap: 'nowrap', background: '#fff', border: '1px solid var(--line)', borderRadius: 7, padding: '0 10px', minWidth: 300 }}>
          <Icon name="search" />
          <input
            list="lineage-nodes"
            style={{ border: 'none', outline: 'none', flex: 1 }}
            placeholder={focusNode ? `Focused: ${focusNode.name}` : 'Find a model, source or metric…'}
            value={findText}
            onChange={(e) => {
              const v = e.target.value
              setFindText(v)
              const hit = all?.nodes.find((n) => n.name === v || `${n.source_name}.${n.name}` === v)
              if (hit) { setFocus(hit.unique_id); setFindText('') }
            }}
          />
          <datalist id="lineage-nodes">
            {all?.nodes.map((n) => <option key={n.unique_id} value={n.source_name ? `${n.source_name}.${n.name}` : n.name}>{n.resource_type}</option>)}
          </datalist>
          {focus && <button className="ghost" title="Show whole project" onClick={() => setFocus('')}><Icon name="x" size={14} /></button>}
        </div>
        {focus && (
          <label className="row" style={{ margin: 0 }}>
            Depth <input type="range" min={1} max={10} value={depth} onChange={(e) => setDepth(Number(e.target.value))} /> {depth}
          </label>
        )}
        {sel && <button onClick={() => pick(sel.uid, sel.col)}>Clear column trace</button>}
        {Object.keys(moved).length > 0 && <button className="ghost" onClick={() => setMoved({})}>Reset layout</button>}
        {expanded.size > 0 && <button className="ghost" onClick={() => setExpanded(new Set())}>Collapse all</button>}
        {(
          <div className="row" style={{ marginLeft: 'auto', gap: 4 }}>
            {['dlt_pipeline', 'source', 'seed', 'model', 'exposure', 'bi_dashboard', 'report', 'metric', 'semantic_model'].map((t) => (
              <button key={t} className={`ghost legend t-${t}`} style={{ opacity: hidden.has(t) ? 0.4 : 1 }}
                onClick={() => setHidden((h) => { const n = new Set(h); if (n.has(t)) n.delete(t); else n.add(t); return n })}>
                {t === 'dlt_pipeline' ? 'dlt pipelines' : t === 'bi_dashboard' ? 'dashboards' : `${t.replace('_', ' ')}s`}
              </button>
            ))}
          </div>
        )}
      </div>
      <ErrorBox error={error ?? colError} />
      {sel && !colGraph && !colError && <div className="notice">Tracing <b className="mono">{sel.col}</b> through the compiled SQL…</div>}
      {colGraph && sel && (() => {
        const tables = new Set<string>([colGraph.focus.unique_id]); colGraph.edges.forEach((e) => { tables.add(e.source); tables.add(e.target) })
        const warn = colGraph.warnings[sel.uid]
        return colGraph.edges.length === 0
          ? <div className="notice">No upstream or downstream columns found for <b className="mono">{sel.col}</b>.{warn ? <> {warn}</> : ' The SQL may not be compiled yet, or the column is not derived from another column.'}</div>
          : <div className="notice">Traced <b className="mono">{sel.col}</b> across {tables.size} tables and {colGraph.edges.length} column links.</div>
      })()}
      {colGraph?.dashboards && colGraph.dashboards.length > 0 && (
        <div className="notice">
          <b>Dashboards that read this column or what it feeds:</b>{' '}
          {colGraph.dashboards.map((d, i) => (
            <span key={d.id}>{i > 0 && ', '}{d.url ? <a href={safeUrl(d.url)} target="_blank" rel="noreferrer">{d.name} ↗</a> : d.name} <span className="sub">({d.columns.slice(0, 3).join(', ')})</span></span>
          ))}
        </div>
      )}
      {!!colGraph?.reports?.length && (
        <div className="notice">
          <b>Reports that read this column or what it feeds:</b>{' '}
          {colGraph.reports.map((r, i) => <span key={r.id}>{i > 0 && ', '}<Link to={r.url}>{r.name}</Link> <span className="sub">({r.columns.slice(0, 3).join(', ')})</span></span>)}
        </div>
      )}
      <ResizableGrid id="lineage-detail" side="right" def={300} min={240} max={640} collapsible>
        <div className="flow-wrap">
          {!graph ? !error && <Loading /> : large ? (
            <div className="empty-state">
              <h2>{all?.nodes.length} nodes is a lot to see at once</h2>
              <p className="sub">Pick a starting point, or search above. You'll see what feeds it and what depends on it.</p>
              <div className="row" style={{ justifyContent: 'center', maxWidth: 820, margin: '16px auto' }}>
                {starts.map((n) => (
                  <button key={n.unique_id} onClick={() => setFocus(n.unique_id)}>
                    <TypeBadge value={n.resource_type} /> {n.label ?? n.name}
                  </button>
                ))}
              </div>
              <button className="ghost" onClick={() => setShowAll(true)}>Show the whole graph anyway</button>
            </div>
          ) : (
          <ReactFlow
            nodes={shown}
            onNodesChange={onNodesChange}
            nodesDraggable
            edges={edges}
            nodeTypes={nodeTypes}
            fitView
            onInit={(i) => { flow.current = i }}
            fitViewOptions={{ maxZoom: 1.2 }}
            minZoom={0.1}
            nodesConnectable={false}
            onNodeClick={(_, n) => setSelected((n.data as CardData).node)}
            onNodeDoubleClick={(_, n) => setFocus(n.id)}
            proOptions={{ hideAttribution: true }}
          >
            <Background gap={20} color="#dfe6e0" />
            <Controls showInteractive={false} />
            <MiniMap pannable zoomable />
          </ReactFlow>
          )}
        </div>
        {selected && (
          <div className="panel">
            <div className="spread"><TypeBadge value={selected.resource_type} /><button className="ghost" onClick={() => setSelected(null)}>✕</button></div>
            <h2 style={{ marginTop: 8 }}>{selected.label ?? selected.name}</h2>
            <p className="sub">{selected.description || 'No description.'}</p>
            <dl className="kv">
              {selected.resource_type === 'bi_dashboard'
                ? <><dt>Status</dt><dd>{selected.materialized}</dd>{selected.url && <><dt>Open in</dt><dd><a href={safeUrl(selected.url)} target="_blank" rel="noreferrer">{selected.label ?? 'the BI tool'} ↗</a></dd></>}</>
                : selected.resource_type === 'report'
                ? <><dt>File</dt><dd className="mono" style={{ fontSize: 11.5 }}>{selected.path}</dd></>
                : selected.resource_type === 'dlt_pipeline' || selected.resource_type === 'raw_table'
                ? <><dt>Schema</dt><dd className="mono" style={{ fontSize: 11.5 }}>{selected.schema ?? '–'}</dd><dt>File</dt><dd className="mono" style={{ fontSize: 11.5 }}>{selected.path}</dd></>
                : <><dt>Relation</dt><dd className="mono" style={{ fontSize: 11.5 }}>{selected.relation_name ?? '–'}</dd></>}
              {selected.resource_type !== 'report' && <><dt>Data health</dt><dd><HealthBadge value={selected.health} />{selected.health?.reason && <div className="sub" style={{ fontSize: 11.5 }}>{selected.health.reason}</div>}</dd>
              <dt>Last run</dt><dd><Status value={selected.last_run?.status} /></dd></>}
              {selected.owner && (<><dt>Owner</dt><dd>{selected.owner}</dd></>)}
            </dl>
            <div className="row" style={{ marginTop: 12 }}>
              <button onClick={() => setFocus(selected.unique_id)}>Focus</button>
              {selected.resource_type === 'bi_dashboard'
                ? <button onClick={() => navigate(`/p/${projectId}/dashboards`)}>Open in Dashboards</button>
                : selected.resource_type === 'report'
                ? <button onClick={() => navigate(selected.url!)}>Open report</button>
                : ['dlt_pipeline', 'raw_table'].includes(selected.resource_type)
                ? <button onClick={() => navigate(`/p/${projectId}/ingest`)}>Open in Ingestion</button>
                : <button onClick={() => navigate(`/p/${projectId}/catalog/${encodeURIComponent(selected.unique_id)}`)}>Open</button>}
            </div>
            {colGraph?.warnings[selected.unique_id] && <p className="hint">{colGraph.warnings[selected.unique_id]}</p>}
            <p className="hint">Double-click a node to focus on it. <Link to={`/p/${projectId}/catalog`}>Browse catalog</Link></p>
          </div>
        )}
      </ResizableGrid>
    </>
  )
}
