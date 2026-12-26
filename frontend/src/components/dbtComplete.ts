import type { Completion, CompletionContext, CompletionResult } from '@codemirror/autocomplete'

export interface CompletionData {
  ready: boolean
  models: { name: string; type: string; package: string; description: string; columns: Col[]; path?: string }[]
  sources: { source: string; name: string; description: string; columns: Col[] }[]
  macros: { name: string; package: string; args: string[]; description: string }[]
  jinja: string[]
  config: string[]
}
interface Col { name: string; type: string; description?: string }

const colOptions = (cols: Col[], from: string): Completion[] =>
  cols.map((c) => ({ label: c.name, type: 'property', detail: `${c.type || ''} · ${from}`.replace(/^ · /, ''), info: c.description }))

/** Models and sources a file reads from, keyed by alias, for column suggestions. */
function relationsInFile(text: string, data: CompletionData) {
  const byAlias = new Map<string, Col[]>()
  const all: { cols: Col[]; from: string }[] = []
  const add = (cols: Col[] | undefined, from: string, alias?: string) => {
    if (!cols) return
    all.push({ cols, from })
    if (alias) byAlias.set(alias.toLowerCase(), cols)
  }
  const after = String.raw`\s*\}\}\s*(?:as\s+)?([A-Za-z_][\w]*)?`
  for (const m of text.matchAll(new RegExp(String.raw`ref\(\s*['"]([\w.]+)['"](?:\s*,\s*['"][\w.]+['"])?\s*\)` + after, 'gi'))) {
    const name = m[1].split('.').pop()!
    add(data.models.find((x) => x.name === name)?.columns, name, m[2] && !/^(where|join|left|inner|on|group|order|limit|union|cross|full|right)$/i.test(m[2]) ? m[2] : name)
  }
  for (const m of text.matchAll(new RegExp(String.raw`source\(\s*['"](\w+)['"]\s*,\s*['"](\w+)['"]\s*\)` + after, 'gi'))) {
    add(data.sources.find((x) => x.source === m[1] && x.name === m[2])?.columns, `${m[1]}.${m[2]}`, m[3] && !/^(where|join|left|inner|on|group|order|limit)$/i.test(m[3]) ? m[3] : m[2])
  }
  // CTE names: "name as (select ... from {{ ref('x') }} ...)" reuse the columns of what they read
  return { byAlias, all }
}

export function dbtCompletions(getData: () => CompletionData | null) {
  return (ctx: CompletionContext): CompletionResult | null => {
    const data = getData()
    if (!data?.ready) return null
    const line = ctx.state.doc.lineAt(ctx.pos)
    const before = line.text.slice(0, ctx.pos - line.from)

    // ref('…
    let m = before.match(/ref\(\s*['"]([\w.]*)$/)
    if (m) {
      return {
        from: ctx.pos - m[1].length,
        options: data.models.map((x) => ({ label: x.name, type: x.type === 'model' ? 'class' : 'constant', detail: x.type, info: x.description || undefined })),
        validFor: /^[\w.]*$/,
      }
    }
    // source('src', '…
    m = before.match(/source\(\s*['"](\w+)['"]\s*,\s*['"](\w*)$/)
    if (m) {
      const src = m[1]
      return {
        from: ctx.pos - m[2].length,
        options: data.sources.filter((s) => s.source === src).map((s) => ({ label: s.name, type: 'class', detail: `source ${src}`, info: s.description || undefined })),
        validFor: /^\w*$/,
      }
    }
    // source('…
    m = before.match(/source\(\s*['"](\w*)$/)
    if (m) {
      const names = [...new Set(data.sources.map((s) => s.source))]
      return { from: ctx.pos - m[1].length, options: names.map((n) => ({ label: n, type: 'namespace', detail: 'source' })), validFor: /^\w*$/ }
    }
    // config(… key=
    m = before.match(/config\([^)]*?(\w*)$/)
    if (m && /config\(/.test(before)) {
      return { from: ctx.pos - m[1].length, options: data.config.map((k) => ({ label: k, type: 'keyword', apply: `${k}=` })), validFor: /^\w*$/ }
    }
    // alias.col
    m = before.match(/([A-Za-z_]\w*)\.(\w*)$/)
    if (m) {
      const rel = relationsInFile(ctx.state.doc.toString(), data)
      const cols = rel.byAlias.get(m[1].toLowerCase())
      if (cols) return { from: ctx.pos - m[2].length, options: colOptions(cols, m[1]), validFor: /^\w*$/ }
      // package-qualified macros, e.g. dbt_utils.
      const pkgMacros = data.macros.filter((x) => x.name.startsWith(`${m![1]}.`))
      if (pkgMacros.length) {
        return {
          from: ctx.pos - m[2].length,
          options: pkgMacros.map((x) => ({ label: x.name.split('.').pop()!, type: 'function', detail: `(${x.args.join(', ')})`, info: x.description || undefined, apply: `${x.name.split('.').pop()}(` })),
          validFor: /^\w*$/,
        }
      }
      return null
    }

    const word = ctx.matchBefore(/\w*/)
    if (!word || (word.from === word.to && !ctx.explicit)) return null
    const inJinja = /\{\{[^}]*$|\{%[^%]*$/.test(ctx.state.doc.sliceString(Math.max(0, ctx.pos - 400), ctx.pos))
    const options: Completion[] = []
    if (inJinja) {
      options.push(...data.jinja.map((j) => ({ label: j, type: 'keyword', boost: 2 })))
      options.push(...data.macros.map((x) => ({ label: x.name, type: 'function', detail: `(${x.args.join(', ')})`, info: x.description || undefined, apply: `${x.name}(` })))
    } else {
      const rel = relationsInFile(ctx.state.doc.toString(), data)
      const seen = new Set<string>()
      for (const r of rel.all) for (const c of r.cols) {
        if (seen.has(c.name)) continue
        seen.add(c.name)
        options.push({ label: c.name, type: 'property', detail: `${c.type} · ${r.from}`, info: c.description, boost: 1 })
      }
      const afterFrom = /\b(from|join)\s+\w*$/i.test(before)
      if (afterFrom || ctx.explicit) {
        options.push(...data.models.map((x) => ({
          label: x.name, type: 'class', detail: `${x.type} → ref`, info: x.description || undefined,
          apply: `{{ ref('${x.name}') }}`, boost: afterFrom ? 3 : -1,
        })))
      }
      if (afterFrom) {
        options.push(...data.sources.map((s) => ({ label: `${s.source}.${s.name}`, type: 'class', detail: 'source', apply: `{{ source('${s.source}', '${s.name}') }}`, boost: 2 })))
      }
    }
    return { from: word.from, options, validFor: /^\w*$/ }
  }
}
