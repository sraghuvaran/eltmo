import { useEffect, useMemo, useRef, useState } from 'react'
import type { ChartType, Fmt, Plot } from './model'

// The validated categorical palette (fixed order, never cycled)
const COLORS = ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#6a4ce2', '#ec4647']

/** A few round numbers that cover the values. */
function scale(min: number, max: number, about: number): number[] {
  if (min === max) max = min + 1
  const raw = (max - min) / about, p = 10 ** Math.floor(Math.log10(raw))
  const step = [1, 2, 2.5, 5, 10].map((m) => m * p).find((s) => s >= raw)!
  const from = Math.floor(min / step + 1e-9), to = Math.ceil(max / step - 1e-9)
  return Array.from({ length: to - from + 1 }, (_, i) => Number(((from + i) * step).toPrecision(12)))
}
/** A bar whose far end is rounded and whose near end stands flat on the axis. */
function bar(x: number, y: number, w: number, h: number, end: 'top' | 'bottom' | 'right' | 'left' | null) {
  const r = Math.min(4, w / 2, h / 2)
  if (!end || r <= 0) return `M${x} ${y}h${w}v${h}h${-w}z`
  if (end === 'top') return `M${x} ${y + h}v${r - h}a${r} ${r} 0 0 1 ${r} ${-r}h${w - 2 * r}a${r} ${r} 0 0 1 ${r} ${r}v${h - r}z`
  if (end === 'bottom') return `M${x} ${y}v${h - r}a${r} ${r} 0 0 0 ${r} ${r}h${w - 2 * r}a${r} ${r} 0 0 0 ${r} ${-r}v${r - h}z`
  if (end === 'right') return `M${x} ${y}h${w - r}a${r} ${r} 0 0 1 ${r} ${r}v${h - 2 * r}a${r} ${r} 0 0 1 ${-r} ${r}h${r - w}z`
  return `M${x + w} ${y}h${r - w}a${r} ${r} 0 0 0 ${-r} ${r}v${h - 2 * r}a${r} ${r} 0 0 0 ${r} ${r}h${w - r}z`
}
const cut = (s: string, n: number) => (s.length > n ? `${s.slice(0, Math.max(1, n - 1))}…` : s)

/** One chart on one axis. Drawn at the width it has, so that text keeps its size on a phone. */
export default function ExploreChart({ plot, type, label, fmt, apart }: {
  plot: Plot; type: Exclude<ChartType, 'none'>; label: string; fmt: Fmt; apart?: boolean // the parts do not add up, so they are never stacked
}) {
  const box = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(0)
  const [hover, setHover] = useState<number | null>(null)
  useEffect(() => {
    const el = box.current
    if (!el) return
    const watch = new ResizeObserver(() => setWidth(el.clientWidth))
    watch.observe(el)
    setWidth(el.clientWidth)
    return () => watch.disconnect()
  }, [])
  // a series keeps its color while others come and go
  const slots = useRef(new Map<string, number>())
  const color = useMemo(() => {
    const names = plot.series.map((s) => s.name), now = new Map([...slots.current].filter(([n]) => names.includes(n)))
    for (const n of names) if (!now.has(n)) { let i = 0; while ([...now.values()].includes(i)) i++; now.set(n, i) }
    slots.current = now
    return (n: string) => COLORS[now.get(n)! % COLORS.length]
  }, [plot])

  const { x: xs, series } = plot, n = xs.length
  const stacked = !apart && series.length > 1 && (type === 'stacked' || type === 'area' || type === 'bar')
  const flat = type === 'bar', bars = flat || type === 'column' || type === 'stacked'
  // [from, to] of every piece, stacked away from zero on both sides
  const pieces = useMemo(() => {
    const up = xs.map(() => 0), down = xs.map(() => 0)
    return series.map((s) => s.values.map((v, i): [number, number] | null => {
      if (v === null) return null
      if (!stacked) return [0, v]
      const side = v >= 0 ? up : down, from = side[i]
      side[i] += v
      return [from, side[i]]
    }))
  }, [series, xs, stacked])
  const ends = pieces.flatMap((p) => p.flatMap((q) => (q ? q : [])))
  const ticks = scale(Math.min(0, ...ends), Math.max(0, ...ends), flat ? Math.max(2, Math.min(6, width / 130)) : 4)
  const lo = ticks[0], hi = ticks[ticks.length - 1]

  const tip = hover !== null && hover < n && (
    <div className="xp-tip" role="status">
      <b>{xs[hover]}</b>
      {series.map((s) => s.values[hover] !== null && <div key={s.name}><i style={{ background: color(s.name) }} /><span>{s.name}</span><b>{fmt(s.values[hover])}</b></div>)}
      {stacked && series.length > 1 && <div className="sum"><i /><span>Total</span><b>{fmt(series.reduce((a, s) => a + (s.values[hover] ?? 0), 0))}</b></div>}
    </div>
  )
  const legend = series.length > 1 && <div className="chart-legend">{series.map((s) => <span key={s.name}><i style={{ background: color(s.name) }} />{s.name}</span>)}</div>
  const said = `${label}${series.length > 1 ? `, ${series.length} series` : ''}`

  let body = null, tipAt: React.CSSProperties = {}
  if (width > 0 && flat) {
    const group = stacked ? 1 : series.length, thick = Math.max(10, Math.min(20, 34 / group)), rowH = group * (thick + 2) + 10
    const L = Math.min(width * 0.36, Math.max(...xs.map((v) => v.length)) * 6.8 + 14), R = 58, H = n * rowH + 26
    const px = (v: number) => L + ((v - lo) / (hi - lo)) * (width - L - R)
    tipAt = hover === null ? {} : { top: Math.min(hover * rowH + 4, H - 40), left: L + 12 }
    body = (
      <svg width={width} height={H} role="img" aria-label={said} onPointerLeave={() => setHover(null)}
        onPointerMove={(e) => { const i = Math.floor((e.clientY - e.currentTarget.getBoundingClientRect().top) / rowH); setHover(i >= 0 && i < n ? i : null) }}
        onPointerDown={(e) => { const i = Math.floor((e.clientY - e.currentTarget.getBoundingClientRect().top) / rowH); setHover(i >= 0 && i < n ? i : null) }}>
        {ticks.map((t) => <g key={t}><line x1={px(t)} x2={px(t)} y1={0} y2={H - 24} className="chart-grid" /><text x={px(t)} y={H - 6} textAnchor="middle" className="chart-axis">{fmt(t, true)}</text></g>)}
        {hover !== null && <rect x={0} y={hover * rowH} width={width} height={rowH} fill="var(--hover)" style={{ mixBlendMode: 'multiply' }} />}
        {xs.map((name, i) => {
          const sum = stacked ? series.reduce((a, s) => a + (s.values[i] ?? 0), 0) : series[0].values[i], end = stacked ? Math.max(0, ...pieces.map((p) => p[i]?.[1] ?? 0)) : Math.max(0, pieces[0][i]?.[1] ?? 0)
          return (
            <g key={i}>
              <text x={L - 8} y={i * rowH + rowH / 2 + 4} textAnchor="end" className="chart-label">{cut(name, Math.floor((L - 14) / 6.4))}<title>{name}</title></text>
              {pieces.map((p, k) => {
                const q = p[i]
                if (!q || q[0] === q[1]) return null
                const a = Math.min(px(q[0]), px(q[1])), w = Math.abs(px(q[1]) - px(q[0])), outer = !stacked || !pieces.slice(k + 1).some((o) => o[i] && Math.sign(o[i]![1] - o[i]![0]) === Math.sign(q[1] - q[0]))
                return <path key={k} d={bar(a, i * rowH + 5 + (stacked ? 0 : k * (thick + 2)), Math.max(1, w - (stacked && !outer ? 2 : 0)), thick, outer ? (q[1] >= q[0] ? 'right' : 'left') : null)} fill={color(series[k].name)} />
              })}
              {(stacked || series.length === 1) && sum !== null && <text x={px(end) + 6} y={i * rowH + 5 + thick / 2 + 4} className="chart-value">{fmt(sum, true)}</text>}
            </g>
          )
        })}
        <line x1={px(0)} x2={px(0)} y1={0} y2={H - 24} className="xp-zero" />
      </svg>
    )
  } else if (width > 0) {
    const H = 290, T = 10, B = 26, R = 12, L = Math.max(...ticks.map((t) => fmt(t, true).length)) * 6.6 + 14
    const pw = width - L - R, ph = H - T - B, band = pw / Math.max(n, 1)
    const px = (i: number) => (bars ? L + band * (i + 0.5) : L + (n <= 1 ? pw / 2 : (i / (n - 1)) * pw))
    const py = (v: number) => T + ph - ((v - lo) / (hi - lo)) * ph
    const near = (e: React.PointerEvent<SVGSVGElement>) => {
      const at = e.clientX - e.currentTarget.getBoundingClientRect().left - L
      setHover(Math.max(0, Math.min(n - 1, bars ? Math.floor(at / band) : Math.round((at / pw) * (n - 1)))))
    }
    const room = Math.max(...xs.map((v) => Math.min(v.length, 14))) * 6.4 + 14, every = Math.max(1, Math.ceil(room / (bars ? band : pw / Math.max(n - 1, 1))))
    // the first and last names of a line stay inside the picture, so they lean towards their neighbour: centre the first where
    // the scale beside it leaves room, and leave out a last one that would run into the name before it
    const long = (i: number) => Math.min(xs[i].length, 14) * 6.4
    const lean = (i: number) => (bars || n < 2 ? 'middle' : i === 0 && long(0) / 2 > L ? 'start' : i === n - 1 ? 'end' : 'middle')
    const named = (i: number) => i % every === 0 && !(lean(i) === 'end' && i >= every && px(i) - long(i) < px(i - every) + long(i - every) / 2 + 8)
    tipAt = hover === null ? {} : px(hover) > width / 2 ? { right: width - px(hover) + 12, top: 4 } : { left: px(hover) + 12, top: 4 }
    // a line stops where there is no number
    const runs = (k: number) => {
      const out: number[][] = [[]]
      pieces[k].forEach((q, i) => { if (q) out[out.length - 1].push(i); else if (out[out.length - 1].length) out.push([]) })
      return out.filter((r) => r.length)
    }
    const group = stacked ? 1 : series.length, thick = Math.max(1, Math.min(stacked || group === 1 ? 44 : 26, (band * 0.76) / group - (group > 1 ? 2 : 0)))
    body = (
      <svg width={width} height={H} role="img" aria-label={said} onPointerMove={near} onPointerDown={near} onPointerLeave={() => setHover(null)}>
        {ticks.map((t) => <g key={t}><line x1={L} x2={width - R} y1={py(t)} y2={py(t)} className="chart-grid" /><text x={L - 8} y={py(t) + 4} textAnchor="end" className="chart-axis">{fmt(t, true)}</text></g>)}
        {xs.map((v, i) => named(i) && <text key={i} x={px(i)} y={H - 6} textAnchor={lean(i)} className="chart-axis">{cut(v, 14)}</text>)}
        {hover !== null && (bars ? <rect x={L + band * hover} y={T} width={band} height={ph} fill="var(--hover)" style={{ mixBlendMode: 'multiply' }} /> : <line x1={px(hover)} x2={px(hover)} y1={T} y2={T + ph} className="chart-cross" />)}
        {bars && pieces.map((p, k) => p.map((q, i) => {
          if (!q || q[0] === q[1]) return null
          const y = Math.min(py(q[0]), py(q[1])), h = Math.abs(py(q[1]) - py(q[0])), up = q[1] >= q[0]
          const outer = !stacked || !pieces.slice(k + 1).some((o) => o[i] && Math.sign(o[i]![1] - o[i]![0]) === Math.sign(q[1] - q[0])), gap = stacked && !outer && h > 4 ? 2 : 0
          const left = px(i) - (group * thick + (group - 1) * 2) / 2 + (stacked ? 0 : k * (thick + 2))
          return <path key={`${k}-${i}`} d={bar(left, y + (up ? gap : 0), thick, Math.max(1, h - gap), outer ? (up ? 'top' : 'bottom') : null)} fill={color(series[k].name)} />
        }))}
        {!bars && pieces.map((p, k) => runs(k).map((run) => {
          const top = run.map((i) => `${px(i)},${py(p[i]![1])}`), c = color(series[k].name)
          return (
            <g key={`${k}-${run[0]}`}>
              {type === 'area' && run.length > 1 && <path d={`M${top.join('L')}L${[...run].reverse().map((i) => `${px(i)},${py(p[i]![0])}`).join('L')}z`} fill={c} opacity={stacked ? 0.8 : 0.16} />}
              {run.length > 1 ? <polyline points={top.join(' ')} fill="none" stroke={type === 'area' && stacked ? '#fff' : c} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" /> : <circle cx={px(run[0])} cy={py(p[run[0]]![1])} r={4} fill={c} />}
            </g>
          )
        }))}
        {!bars && hover !== null && pieces.map((p, k) => p[hover] && <circle key={k} cx={px(hover)} cy={py(p[hover]![1])} r={4.5} fill={color(series[k].name)} stroke="var(--panel)" strokeWidth={2} />)}
        <line x1={L} x2={width - R} y1={py(0)} y2={py(0)} className="xp-zero" />
      </svg>
    )
  }
  return <div className="xp-chart">{legend}<div ref={box} className="xp-plot">{body}{tip && <div className="xp-tip-at" style={tipAt}>{tip}</div>}</div></div>
}
