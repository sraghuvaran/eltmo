import { useCallback, useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { useSession } from './auth'

// Drag-to-resize panes. Sizes (and collapsed state) are remembered in this browser, per signed-in user.

type Saved = { size: number; collapsed: boolean }
const clamp = (n: number, lo: number, hi: number) => Math.min(Math.max(n, lo), Math.max(lo, hi))

export function usePane(key: string, def: number, min: number, max: number) {
  const { user } = useSession()
  const storeKey = `eltmo:pane:${user?.username ?? 'local'}:${key}`
  const read = (): Saved => {
    try {
      const j = JSON.parse(localStorage.getItem(storeKey) ?? 'null')
      if (j && typeof j.size === 'number') return { size: clamp(j.size, min, max), collapsed: !!j.collapsed }
    } catch { /* ignore a corrupt value */ }
    return { size: def, collapsed: false }
  }
  const [state, setState] = useState<Saved>(read)
  useEffect(() => { setState(read()) }, [storeKey]) // eslint-disable-line
  const save = (s: Saved) => {
    setState(s)
    try { localStorage.setItem(storeKey, JSON.stringify(s)) } catch { /* private mode */ }
  }
  return {
    size: state.size,
    collapsed: state.collapsed,
    setSize: (n: number) => save({ size: clamp(n, min, max), collapsed: false }),
    setCollapsed: (c: boolean) => save({ ...state, collapsed: c }),
    toggle: () => save({ ...state, collapsed: !state.collapsed }),
    reset: () => save({ size: def, collapsed: false }),
    min, max,
  }
}

type SplitterProps = {
  dir: 'col' | 'row' // col = vertical bar that resizes widths, row = horizontal bar that resizes heights
  size: number
  min: number
  max: number | (() => number)
  onChange: (n: number) => void
  invert?: boolean // true when the sized pane is after (right of / below) the bar
  onToggle?: () => void // double-click collapses; without it, double-click resets
  onReset?: () => void
  label: string
  collapsed?: boolean
  style?: CSSProperties
  className?: string
}

export function Splitter({ dir, size, min, max, onChange, invert, onToggle, onReset, label, collapsed, style, className }: SplitterProps) {
  const [drag, setDrag] = useState(false)
  const start = useRef({ pos: 0, size: 0 })
  const limit = () => (typeof max === 'function' ? max() : max)
  const down = (e: React.PointerEvent) => {
    e.preventDefault()
    ;(e.target as HTMLElement).setPointerCapture(e.pointerId)
    start.current = { pos: dir === 'col' ? e.clientX : e.clientY, size }
    setDrag(true)
  }
  const move = (e: React.PointerEvent) => {
    if (!drag) return
    const d = ((dir === 'col' ? e.clientX : e.clientY) - start.current.pos) * (invert ? -1 : 1)
    onChange(clamp(start.current.size + d, min, limit()))
  }
  const key = (e: React.KeyboardEvent) => {
    const step = e.shiftKey ? 64 : 16
    const grow = dir === 'col' ? (invert ? 'ArrowLeft' : 'ArrowRight') : (invert ? 'ArrowUp' : 'ArrowDown')
    const shrink = dir === 'col' ? (invert ? 'ArrowRight' : 'ArrowLeft') : (invert ? 'ArrowDown' : 'ArrowUp')
    if (e.key === grow) { e.preventDefault(); onChange(clamp(size + step, min, limit())) }
    else if (e.key === shrink) { e.preventDefault(); onChange(clamp(size - step, min, limit())) }
    else if (e.key === 'Home') { e.preventDefault(); onChange(min) }
    else if (e.key === 'End') { e.preventDefault(); onChange(limit()) }
    else if (e.key === 'Enter') { e.preventDefault(); (onToggle ?? onReset)?.() }
  }
  return (
    <div
      className={`splitter ${dir}${className ? ' ' + className : ''}${drag ? ' drag' : ''}${collapsed ? ' collapsed' : ''}`}
      role="separator"
      aria-orientation={dir === 'col' ? 'vertical' : 'horizontal'}
      aria-label={label}
      aria-valuenow={Math.round(size)}
      aria-valuemin={min}
      tabIndex={0}
      title={`Drag to resize. Double-click to ${onToggle ? 'collapse or expand' : 'reset'}.`}
      style={style}
      onPointerDown={down}
      onPointerMove={move}
      onPointerUp={() => setDrag(false)}
      onPointerCancel={() => setDrag(false)}
      onDoubleClick={() => (onToggle ?? onReset)?.()}
      onKeyDown={key}
    />
  )
}

// Two columns with a draggable bar between them. `side` says which column has the remembered width.
export function ResizableGrid({ id, side, def, min, max = 640, collapsible, align, children }: {
  id: string; side: 'left' | 'right'; def: number; min: number; max?: number; collapsible?: boolean
  align?: 'start'; children: [ReactNode, ReactNode]
}) {
  const p = usePane(id, def, min, max)
  const w = p.collapsed ? 0 : p.size
  const cols = side === 'left' ? `${w}px 12px minmax(0, 1fr)` : `minmax(0, 1fr) 12px ${w}px`
  if (!children[1]) return <div className="rgrid" style={{ gridTemplateColumns: 'minmax(0, 1fr)', alignItems: align }}>{children[0]}</div>
  const sized = <div className="rg-pane" style={{ display: p.collapsed ? 'none' : undefined, minWidth: 0 }}>{children[side === 'left' ? 0 : 1]}</div>
  const rest = <div style={{ minWidth: 0 }}>{children[side === 'left' ? 1 : 0]}</div>
  return (
    <div className="rgrid" style={{ gridTemplateColumns: cols, alignItems: align }}>
      {side === 'left' ? sized : rest}
      <Splitter dir="col" size={p.size} min={min} max={p.max} invert={side === 'right'} collapsed={p.collapsed}
        onChange={p.setSize} onToggle={collapsible ? p.toggle : undefined} onReset={p.reset}
        label="Resize panel" />
      {side === 'left' ? rest : sized}
    </div>
  )
}

export function useViewportMax(offset: number) {
  return useCallback(() => Math.max(200, window.innerHeight - offset), [offset])
}
