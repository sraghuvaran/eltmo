import type { Completion, CompletionContext, CompletionResult } from '@codemirror/autocomplete'
import { api, qs } from '../api'

interface Member { name: string; kind: string; doc?: string; sig?: string }
interface Target { module: string; attr: string }

const cache = new Map<string, Promise<Member[]>>()

/** Public names of an installed module (or of an attribute path in it), asked of the server once. */
function members(base: string, pipeline: string, module: string, attr = ''): Promise<Member[]> {
  const key = `${base}|${pipeline}|${module}|${attr}`
  let hit = cache.get(key)
  if (!hit) {
    hit = api.get<Member[]>(`${base}/ide/py/members${qs({ module, attr, pipeline })}`).catch(() => [])
    cache.set(key, hit)
    hit.then((m) => { if (!m.length) cache.delete(key) })
  }
  return hit
}

const TYPES: Record<string, string> = { module: 'namespace', class: 'class', function: 'function', variable: 'variable' }
const asOptions = (items: Member[]): Completion[] => items.map((m) => ({
  label: m.name,
  type: TYPES[m.kind] ?? 'variable',
  detail: m.kind === 'function' || m.kind === 'class' ? (m.sig ?? '').slice(0, 60) : m.kind === 'module' ? 'module' : undefined,
  info: m.doc || undefined,
  boost: m.kind === 'module' ? -1 : 0,
}))

/** What each name in the file refers to: `import dlt`, `import x.y as z`, `from a import b as c`. */
export function importsOf(text: string): Map<string, Target> {
  const out = new Map<string, Target>()
  for (const m of text.matchAll(/^[ \t]*import[ \t]+([\w.]+)(?:[ \t]+as[ \t]+(\w+))?/gm)) {
    if (m[2]) out.set(m[2], { module: m[1], attr: '' })
    else out.set(m[1].split('.')[0], { module: m[1].split('.')[0], attr: '' })
  }
  for (const m of text.matchAll(/^[ \t]*from[ \t]+([\w.]+)[ \t]+import[ \t]+([^\n#(]+)/gm)) {
    for (const part of m[2].split(',')) {
      const mm = part.trim().match(/^(\w+)(?:\s+as\s+(\w+))?$/)
      if (mm) out.set(mm[2] ?? mm[1], { module: m[1], attr: mm[1] })
    }
  }
  // pipeline = dlt.pipeline(...) is a dlt Pipeline: offer its methods
  for (const m of text.matchAll(/^(\w+)[ \t]*=[ \t]*(?:dlt\.)?pipeline\(/gm)) {
    out.set(m[1], { module: 'dlt.pipeline.pipeline', attr: 'Pipeline' })
  }
  return out
}

const WRITE_DISPOSITIONS: Completion[] = [
  { label: 'append', type: 'constant', info: 'Add new rows to the end of the table' },
  { label: 'replace', type: 'constant', info: 'Replace the whole table on every load' },
  { label: 'merge', type: 'constant', info: 'Upsert by primary_key / merge_key' },
  { label: 'skip', type: 'constant', info: 'Do not load this resource' },
]

/**
 * Python completion for a file in the IDE: names after `import`, members of installed modules
 * (so dlt's own API and every package in the pipeline's requirements), dlt secret keys, and
 * write_disposition values. CodeMirror's Python mode still supplies the file's own names.
 */
export function pythonCompletions(base: string, getPipeline: () => string, getKeys: () => string[], getStem: () => string) {
  return async (ctx: CompletionContext): Promise<CompletionResult | null> => {
    const line = ctx.state.doc.lineAt(ctx.pos)
    const before = line.text.slice(0, ctx.pos - line.from)
    const pipeline = getPipeline()

    let m = before.match(/write_disposition\s*=\s*["']?(\w*)$/)
    if (m) return { from: ctx.pos - m[1].length, options: WRITE_DISPOSITIONS, validFor: /^\w*$/ }

    m = before.match(/dlt\.(?:secrets|config)(?:\[|\.get\()\s*["']([\w.]*)$/)
    if (m) {
      const stem = getStem()
      const opts: Completion[] = [...new Set([...getKeys(), `sources.${stem}.`])].map((k) => ({ label: k, type: 'text', info: 'dlt key' }))
      return { from: ctx.pos - m[1].length, options: opts, validFor: /^[\w.]*$/ }
    }

    m = before.match(/^\s*from\s+([\w.]+)\s+import\s+(?:[\w\s,]*,\s*)?(\w*)$/)
    if (m) {
      const items = await members(base, pipeline, m[1])
      return { from: ctx.pos - m[2].length, options: asOptions(items), validFor: /^\w*$/ }
    }

    m = before.match(/^\s*(?:import|from)\s+([\w.]*)$/)
    if (m) {
      const prefix = m[1]
      const dot = prefix.lastIndexOf('.')
      const items = await members(base, pipeline, dot < 0 ? '' : prefix.slice(0, dot))
      const partial = dot < 0 ? prefix : prefix.slice(dot + 1)
      return { from: ctx.pos - partial.length, options: asOptions(dot < 0 ? items : items.filter((i) => i.kind === 'module')), validFor: /^\w*$/ }
    }

    m = before.match(/([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\.(\w*)$/)
    if (m) {
      const parts = m[1].split('.')
      const target = importsOf(ctx.state.doc.toString()).get(parts[0])
      if (!target) return null
      const attr = [target.attr, ...parts.slice(1)].filter(Boolean).join('.')
      const items = await members(base, pipeline, target.module, attr)
      return items.length ? { from: ctx.pos - m[2].length, options: asOptions(items), validFor: /^\w*$/ } : null
    }
    return null
  }
}
