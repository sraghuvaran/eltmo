import { useCallback, useEffect, useRef, useState } from 'react'

// Dragging that works with a mouse, a pen and a finger (the browser's own drag and drop ignores touch). A finger holds
// for a moment first, so that swiping still scrolls the page. Places to drop have data-drop="name"; the things in
// them that keep an order have data-item.

export interface Over { drop: string; at: number }
interface Active<T> { item: T; label: string; x: number; y: number; over: Over | null }
const HOLD = 260

function under(x: number, y: number): Over | null {
  const zone = document.elementFromPoint(x, y)?.closest<HTMLElement>('[data-drop]')
  if (!zone) return null
  const items = [...zone.querySelectorAll<HTMLElement>('[data-item]')]
  const at = items.findIndex((el) => { const b = el.getBoundingClientRect(); return y < b.top || (y <= b.bottom && x < b.left + b.width / 2) })
  return { drop: zone.dataset.drop!, at: at < 0 ? items.length : at }
}

export function useDrag<T>(onDrop: (item: T, over: Over | null) => void) {
  const [active, setActive] = useState<Active<T> | null>(null)
  const drop = useRef(onDrop)
  useEffect(() => { drop.current = onDrop })
  const stop = useRef<() => void>(() => {})
  useEffect(() => () => stop.current(), [])

  const start = useCallback((e: React.PointerEvent, item: T, label: string) => {
    if (e.button !== 0) return
    stop.current()
    const from = { x: e.clientX, y: e.clientY }, finger = e.pointerType === 'touch', id = e.pointerId
    let on = false, last: Over | null = null, timer = 0
    const begin = (x: number, y: number) => { on = true; last = under(x, y); window.getSelection()?.removeAllRanges(); setActive({ item, label, x, y, over: last }) }
    const move = (m: PointerEvent) => {
      if (m.pointerId !== id) return
      const far = Math.hypot(m.clientX - from.x, m.clientY - from.y)
      if (!on) { if (finger) { if (far > 8) stop.current() } else if (far > 5) begin(m.clientX, m.clientY); return }
      m.preventDefault()
      last = under(m.clientX, m.clientY)
      setActive({ item, label, x: m.clientX, y: m.clientY, over: last })
    }
    const up = (u: PointerEvent) => {
      if (u.pointerId !== id) return
      const was = on, where = last
      stop.current()
      if (!was) return
      // the click that ends a drag is not a click on the thing dragged
      const swallow = (c: MouseEvent) => { c.stopPropagation(); c.preventDefault() }
      window.addEventListener('click', swallow, { capture: true, once: true })
      setTimeout(() => window.removeEventListener('click', swallow, true), 50)
      drop.current(item, where)
    }
    const cancel = (c: PointerEvent) => { if (c.pointerId === id) stop.current() }
    const key = (k: KeyboardEvent) => { if (k.key === 'Escape' && on) { k.stopPropagation(); stop.current() } }
    const still = (t: Event) => { if (on && t.cancelable) t.preventDefault() }
    if (finger) timer = window.setTimeout(() => { begin(from.x, from.y); navigator.vibrate?.(10) }, HOLD)
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
    window.addEventListener('pointercancel', cancel)
    window.addEventListener('keydown', key, true)
    window.addEventListener('touchmove', still, { passive: false })
    window.addEventListener('contextmenu', still)
    stop.current = () => {
      clearTimeout(timer)
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
      window.removeEventListener('pointercancel', cancel)
      window.removeEventListener('keydown', key, true)
      window.removeEventListener('touchmove', still)
      window.removeEventListener('contextmenu', still)
      stop.current = () => {}
      on = false
      setActive(null)
    }
  }, [])

  const ghost = active && <div className="xp-ghost" style={{ transform: `translate(${active.x + 10}px, ${active.y + 10}px)` }} aria-hidden="true">{active.label}</div>
  return { active, start, ghost }
}
