/** What changed between two texts, line by line. */
export type DiffLine = { kind: 'same' | 'add' | 'del' | 'gap'; text: string }

const CONTEXT = 3
const MOST = 4_000_000 // cells of the table below; past it the middle shows as replaced

export function diffLines(before: string, after: string): DiffLine[] {
  const a = before.split('\n'), b = after.split('\n')
  let top = 0, end = 0
  while (top < a.length && top < b.length && a[top] === b[top]) top++
  while (end < a.length - top && end < b.length - top && a[a.length - 1 - end] === b[b.length - 1 - end]) end++
  const x = a.slice(top, a.length - end), y = b.slice(top, b.length - end)
  const middle: DiffLine[] = []
  if (x.length * y.length <= MOST) {
    // longest common subsequence, filled from the end
    const w = y.length + 1, len = new Uint32Array((x.length + 1) * w)
    for (let i = x.length - 1; i >= 0; i--) for (let j = y.length - 1; j >= 0; j--) len[i * w + j] = x[i] === y[j] ? len[(i + 1) * w + j + 1] + 1 : Math.max(len[(i + 1) * w + j], len[i * w + j + 1])
    let i = 0, j = 0
    while (i < x.length || j < y.length) {
      if (i < x.length && j < y.length && x[i] === y[j]) { middle.push({ kind: 'same', text: x[i] }); i++; j++ }
      else if (i < x.length && (j === y.length || len[(i + 1) * w + j] >= len[i * w + j + 1])) middle.push({ kind: 'del', text: x[i++] })
      else middle.push({ kind: 'add', text: y[j++] })
    }
  } else middle.push(...x.map((text) => ({ kind: 'del' as const, text })), ...y.map((text) => ({ kind: 'add' as const, text })))
  const all: DiffLine[] = [...a.slice(0, top).map((text) => ({ kind: 'same' as const, text })), ...middle, ...a.slice(a.length - end).map((text) => ({ kind: 'same' as const, text }))]
  // only the lines around a change
  const near = all.map(() => false)
  all.forEach((l, i) => { if (l.kind !== 'same') for (let k = Math.max(0, i - CONTEXT); k <= Math.min(all.length - 1, i + CONTEXT); k++) near[k] = true })
  const out: DiffLine[] = []
  let hidden = 0
  const gap = () => { if (hidden) out.push({ kind: 'gap', text: `${hidden} unchanged line${hidden === 1 ? '' : 's'}` }); hidden = 0 }
  all.forEach((l, i) => { if (near[i]) { gap(); out.push(l) } else hidden++ })
  gap()
  return out
}

const SIGN = { same: '  ', add: '+ ', del: '- ', gap: '' }
export function TextDiff({ before, after }: { before: string; after: string }) {
  return (
    <div className="diff">
      {diffLines(before, after).map((l, i) => <div key={i} className={l.kind === 'gap' ? 'hunk' : l.kind === 'same' ? '' : l.kind}>{SIGN[l.kind]}{l.text}</div>)}
    </div>
  )
}
