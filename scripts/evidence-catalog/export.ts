/**
 * Writes backend/app/report_tags.json: every Evidence component with its settings, for the chart builder.
 *
 * Run it after changing the Evidence version in the Dockerfile:
 *
 *   git clone --depth 1 https://github.com/evidence-dev/evidence /tmp/evidence   # at the matching commit
 *   cp scripts/evidence-catalog/export.ts /tmp/evidence/core/ && cd /tmp/evidence/core
 *   npm install --ignore-scripts --legacy-peer-deps
 *   bun run export.ts > <this repository>/backend/app/report_tags.json
 *
 * The names and descriptions are Evidence's own (MIT licence).
 */
import { Glob, plugin } from 'bun'

plugin({
  name: 'svelte', // the schemas import a few components; nothing here draws them
  setup(build) { build.onLoad({ filter: /\.svelte$/ }, () => ({ contents: 'export default {}', loader: 'js' })) },
})
const g = globalThis as any
g.$state = Object.assign((x: any) => x, { raw: (x: any) => x, snapshot: (x: any) => x })
g.$derived = Object.assign((x: any) => x, { by: (f: any) => f })
g.$effect = () => {}
const { z } = await import('zod')

// Tags nobody adds from a menu: parts Evidence uses itself, or old names
const HIDDEN = new Set(['conditional', 'series', 'workflow_period', 'cross_filter', 'slot', 'fill', 'accordion_body_slot', 'dropdown_option'])
const DROPPED = new Set(['defaultRange', 'color_palette', 'className', 'class', 'class_name', 'title_class', 'value_class', 'refresh_interval'])

const clean = (text?: string) => (text ?? '').replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').replace(/\s+/g, ' ').trim()

/** A JSON schema as little as a form needs: {kind, options?, fields?, of?, any?} */
function shape(s: any): any {
  if (!s || typeof s !== 'object') return { kind: 'any' }
  const alternatives = s.anyOf ?? s.oneOf ?? (Array.isArray(s.type) ? s.type.map((type: string) => ({ ...s, type })) : null)
  if (alternatives) {
    const kinds = alternatives.map(shape)
    const options = kinds.flatMap((k: any) => k.options ?? [])
    const rest = kinds.filter((k: any) => !k.options)
    if (!rest.length) return { kind: 'enum', options }
    // "a number or a {{variable}}" is a number
    const real = rest.filter((k: any) => !(k.kind === 'text' && rest.length > 1 && rest.every((x: any) => ['text', 'number', 'bool'].includes(x.kind))))
    if (real.length === 1) return options.length ? { ...real[0], options } : real[0]
    if (!real.length) return { kind: 'text', options }
    return { kind: 'any', ...(options.length ? { options } : {}), any: real }
  }
  if (s.const !== undefined) return typeof s.const === 'boolean' ? { kind: 'bool' } : { kind: 'enum', options: [s.const] }
  if (s.enum) return { kind: 'enum', options: s.enum }
  if (s.type === 'object') {
    const fields = Object.entries<any>(s.properties ?? {}).filter(([k, v]) => !/deprecated/i.test(v.description ?? '') && !DROPPED.has(k))
    if (!fields.length) return { kind: 'map' }
    return { kind: 'object', fields: fields.map(([name, v]) => ({ name, ...shape(v), ...(clean(v.description) ? { help: clean(v.description) } : {}), ...((s.required ?? []).includes(name) ? { required: true } : {}) })) }
  }
  if (s.type === 'array') return s.prefixItems ? { kind: 'list', of: shape(s.prefixItems[0]), length: s.prefixItems.length } : { kind: 'list', of: shape(s.items) }
  if (s.type === 'boolean') return { kind: 'bool' }
  if (s.type === 'number' || s.type === 'integer') return { kind: 'number' }
  if (s.type === 'string') return { kind: 'text' }
  return { kind: 'any' }
}

function kindOf(type: any): any {
  if (Array.isArray(type)) {
    const kinds = type.map(kindOf)
    if (kinds.some((k) => k.kind === 'list')) return { kind: 'list', of: { kind: 'text' } }
    if (kinds.some((k) => k.kind === 'bool')) return { kind: 'bool' }
    return kinds.find((k) => k.kind === 'text') ?? kinds[0]
  }
  if (type === String) return { kind: 'text' }
  if (type === Number) return { kind: 'number' }
  if (type === Boolean) return { kind: 'bool' }
  if (type === Array) return { kind: 'list', of: { kind: 'text' } }
  if (type === Object) return { kind: 'map' }
  if (type?.zodSchema) return shape(z.toJSONSchema(type.zodSchema, { unrepresentable: 'any', io: 'input' }))
  return { kind: 'any' }
}

const DATA = new Set(['filters', 'where', 'having', 'limit', 'order', 'qualify', 'date_range', 'comparison', 'cross_filter', 'cross_filter_columns'])
const TEXT = /^(title|subtitle|info|info_link|info_link_title|point_title|link|label|text|description|placeholder)$/

// The same long lists (formats, icons, periods) come back on dozens of settings: written once, referred to by number
const lists: any[][] = []
function shared(x: any): any {
  if (Array.isArray(x)) return x.map(shared)
  if (!x || typeof x !== 'object') return x
  const out = Object.fromEntries(Object.entries(x).map(([k, v]) => [k, shared(v)]))
  if (Array.isArray(out.options) && out.options.length > 12) {
    const text = JSON.stringify(out.options)
    let at = lists.findIndex((l) => JSON.stringify(l) === text)
    if (at < 0) at = lists.push(out.options) - 1
    out.options = at
  }
  return out
}

const tags: Record<string, any> = {}
for await (const file of new Glob('src/user-components/tags/**/schema.ts').scan('.')) {
  const { schema: s } = await import('./' + file)
  if (!s?.render) continue
  const attributes = Object.entries<any>(s.attributes ?? {})
    .filter(([k, a]) => !a.deprecated && !DROPPED.has(k) && !/^deprecated/i.test(a.description ?? ''))
    .map(([name, a]) => {
      const kind = kindOf(a.type)
      const what = a.suggestionType && ['table', 'column', 'sql', 'metric', 'filter', 'format'].includes(a.suggestionType) ? { use: a.suggestionType } : {}
      const multiple = Array.isArray(a.type) && a.type.includes(Array) ? { multiple: true } : {}
      const options = Array.isArray(a.matches) ? { options: a.matches } : {}
      return {
        name, ...kind, ...what, ...multiple, ...options,
        ...(a.required ? { required: true } : a.suggested ? { suggested: true } : {}),
        ...(a.default !== undefined && !(typeof a.default === 'object') ? { default: a.default } : {}),
        group: a.required || a.suggested ? 'main' : DATA.has(name) ? 'data' : TEXT.test(name) ? 'text' : a.affectsQuery ? 'values' : 'look',
        help: clean(a.description),
      }
    })
  tags[s.render] = {
    category: s.category, help: clean(s.description), keywords: s.keywords ?? [],
    ...(s.selfClosing ? {} : { children: s.allowedChildren ?? null }),
    ...(s.allowedParents ? { parents: s.allowedParents } : {}),
    ...(s.dataSources ? { sources: s.dataSources } : {}),
    ...(s.bodyLanguage ? { body: s.bodyLanguage } : {}),
    ...(s.isFilterInput ? { input: true } : {}),
    ...(HIDDEN.has(s.render) || s.deprecated || s.undocumented ? { hidden: true } : {}),
    attributes,
    ...(s.examples?.[0]?.example && s.bodyLanguage ? { example: s.examples[0].example.trim() } : {}),
  }
}
const sorted = shared(Object.fromEntries(Object.entries(tags).sort(([a], [b]) => a.localeCompare(b))))
console.log(JSON.stringify({ about: 'Made by scripts/evidence-catalog/export.ts from Evidence (evidence.dev, MIT licence). Do not edit.', lists, tags: sorted }))
