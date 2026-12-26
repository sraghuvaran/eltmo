import { useEffect, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { getEnv } from '../api'

/**
 * Markdown for descriptions, glossary terms and doc blocks.
 *
 * It builds React elements and never sets HTML, so text from a YAML file cannot inject markup or scripts.
 * Links may only be http(s), mailto, or a page inside the app; images only come from this project's asset
 * folder or an https address. Anything else shows as plain text.
 */

const SAFE_LINK = /^(https?:\/\/|mailto:|\/|#)/i

function safeHref(url: string): string | null {
  const u = url.trim()
  return SAFE_LINK.test(u) ? u : null
}

/** An image from the project's asset folder, fetched with the environment header an <img> tag cannot send. */
function AssetImage({ projectId, path, alt }: { projectId: string; path: string; alt: string }) {
  const [src, setSrc] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    let url: string | null = null
    let alive = true
    const env = getEnv(projectId)
    fetch(`/api/projects/${projectId}/catalog/assets/${path.split('/').map(encodeURIComponent).join('/')}`, {
      credentials: 'same-origin',
      headers: { 'X-Requested-With': 'eltmo', ...(env ? { 'X-Eltmo-Environment': env } : {}) },
    })
      .then((r) => (r.ok ? r.blob() : Promise.reject(new Error(String(r.status)))))
      .then((b) => { if (alive) { url = URL.createObjectURL(b); setSrc(url) } })
      .catch(() => alive && setFailed(true))
    return () => { alive = false; if (url) URL.revokeObjectURL(url) }
  }, [projectId, path])
  if (failed) return <span className="sub">[image not found: {path}]</span>
  if (!src) return <span className="sub">…</span>
  return <img src={src} alt={alt} className="md-img" loading="lazy" />
}

/** `plain`: text nobody here wrote (an AI answer). An image or link in it could carry data out through its address, so neither is made. */
interface Ctx { projectId?: string; plain?: boolean }

function image(alt: string, url: string, key: number, ctx: Ctx): ReactNode {
  const u = url.trim()
  if (ctx.plain) return <span key={key}>{alt}</span>
  if (/^https:\/\//i.test(u)) return <img key={key} src={u} alt={alt} className="md-img" loading="lazy" referrerPolicy="no-referrer" />
  if (/^[a-z][a-z0-9+.-]*:/i.test(u) || u.startsWith('//') || !ctx.projectId) return <span key={key}>{alt}</span>
  return <AssetImage key={key} projectId={ctx.projectId} path={u.replace(/^\.?\//, '')} alt={alt} />
}

/** Inline markup: code, images, links, bold, italic, strikethrough, line breaks. */
function inline(text: string, ctx: Ctx, base = 0): ReactNode[] {
  const out: ReactNode[] = []
  const re = /(`+)([\s\S]*?[^`])\1(?!`)|!\[([^\]]*)\]\(([^)\s]+)(?:\s+"[^"]*")?\)|\[([^\]]+)\]\(([^)\s]+)(?:\s+"[^"]*")?\)|(\*\*|__)(?=\S)([\s\S]*?\S)\7|(\*|_)(?=\S)([\s\S]*?\S)\9|~~([\s\S]+?)~~|(https?:\/\/[^\s<>)]+)|  \n/g
  let last = 0
  let m: RegExpExecArray | null
  let i = base
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index))
    const key = i++
    if (m[1]) out.push(<code key={key}>{m[2]}</code>)
    else if (m[4] !== undefined) out.push(image(m[3], m[4], key, ctx))
    else if (m[6] !== undefined) {
      const href = ctx.plain ? null : safeHref(m[6])
      const label = inline(m[5], ctx, key * 100)
      if (!href) out.push(<span key={key}>{label}</span>)
      else if (href.startsWith('/')) out.push(<Link key={key} to={href}>{label}</Link>)
      else out.push(<a key={key} href={href} target="_blank" rel="noopener noreferrer nofollow">{label}</a>)
    } else if (m[8] !== undefined) out.push(<strong key={key}>{inline(m[8], ctx, key * 100)}</strong>)
    else if (m[10] !== undefined) out.push(<em key={key}>{inline(m[10], ctx, key * 100)}</em>)
    else if (m[11] !== undefined) out.push(<del key={key}>{inline(m[11], ctx, key * 100)}</del>)
    else if (m[12] !== undefined) {
      const url = m[12].replace(/[.,;:!?]+$/, '')
      out.push(ctx.plain ? url : <a key={key} href={url} target="_blank" rel="noopener noreferrer nofollow">{url}</a>)
      re.lastIndex = m.index + url.length
    } else out.push(<br key={key} />)
    if (m[12] === undefined) last = re.lastIndex
    else last = m.index + m[12].replace(/[.,;:!?]+$/, '').length
  }
  if (last < text.length) out.push(text.slice(last))
  return out
}

const isTableSep = (l: string) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(l)
const cells = (l: string) => l.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim())

function blocks(src: string, ctx: Ctx): ReactNode[] {
  const lines = src.replace(/\r\n?/g, '\n').split('\n')
  const out: ReactNode[] = []
  let i = 0
  let k = 0
  const startsBlock = (l: string) => /^(#{1,6}\s|```|>|\s*([-*+]|\d+[.)])\s|(-{3,}|\*{3,}|_{3,})\s*$)/.test(l)
  while (i < lines.length) {
    const line = lines[i]
    if (!line.trim()) { i++; continue }
    const fence = line.match(/^```\s*([\w-]*)/)
    if (fence) {
      const body: string[] = []
      i++
      while (i < lines.length && !/^```/.test(lines[i])) body.push(lines[i++])
      i++
      out.push(<pre key={k++} className="md-pre"><code>{body.join('\n')}</code></pre>)
      continue
    }
    const h = line.match(/^(#{1,6})\s+(.*?)\s*#*\s*$/)
    if (h) {
      const Tag = (`h${Math.min(6, h[1].length + 2)}`) as 'h3'
      out.push(<Tag key={k++} className="md-h">{inline(h[2], ctx)}</Tag>)
      i++
      continue
    }
    if (/^(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) { out.push(<hr key={k++} />); i++; continue }
    if (line.startsWith('>')) {
      const body: string[] = []
      while (i < lines.length && lines[i].startsWith('>')) body.push(lines[i++].replace(/^>\s?/, ''))
      out.push(<blockquote key={k++} className="md-quote">{blocks(body.join('\n'), ctx)}</blockquote>)
      continue
    }
    if (line.includes('|') && i + 1 < lines.length && isTableSep(lines[i + 1])) {
      const head = cells(line)
      i += 2
      const rows: string[][] = []
      while (i < lines.length && lines[i].includes('|') && lines[i].trim()) rows.push(cells(lines[i++]))
      out.push(
        <div key={k++} className="table-wrap"><table>
          <thead><tr>{head.map((c, j) => <th key={j}>{inline(c, ctx)}</th>)}</tr></thead>
          <tbody>{rows.map((r, a) => <tr key={a}>{head.map((_, j) => <td key={j}>{inline(r[j] ?? '', ctx)}</td>)}</tr>)}</tbody>
        </table></div>,
      )
      continue
    }
    const li = line.match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/)
    if (li) {
      const ordered = /\d/.test(li[2])
      const indent = li[1].length
      const items: string[] = []
      while (i < lines.length) {
        const m = lines[i].match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/)
        if (m && m[1].length >= indent && /\d/.test(m[2]) === ordered) {
          const sub: string[] = [m[3]]
          i++
          // deeper-indented lines and continuation lines belong to this item
          while (i < lines.length && lines[i].trim() && (/^\s{2,}\S/.test(lines[i]) && (lines[i].match(/^\s*/)![0].length > indent))) sub.push(lines[i++].replace(/^\s{2,4}/, ''))
          items.push(sub.join('\n'))
        } else break
      }
      const Tag = ordered ? 'ol' : 'ul'
      out.push(<Tag key={k++} className="md-list">{items.map((t, a) => <li key={a}>{blocks(t, ctx).map((b, bi) => (bi === 0 && (b as { type?: string }).type === 'p' ? (b as { props: { children: ReactNode } }).props.children : b))}</li>)}</Tag>)
      continue
    }
    const para: string[] = [line]
    i++
    while (i < lines.length && lines[i].trim() && !startsBlock(lines[i]) && !(lines[i].includes('|') && i + 1 < lines.length && isTableSep(lines[i + 1]))) para.push(lines[i++])
    out.push(<p key={k++} className="md-p">{inline(para.join('\n').replace(/\n/g, ' ').replace(/ {2} /g, '  \n'), ctx)}</p>)
  }
  return out
}

export default function Markdown({ text, projectId, className, plain }: { text?: string | null; projectId?: string; className?: string; plain?: boolean }) {
  if (!text || !text.trim()) return null
  return <div className={`md ${className ?? ''}`}>{blocks(text, { projectId, plain })}</div>
}

/** One line of plain text from markdown, for tables and cards. */
export function plainText(text?: string | null, max = 160): string {
  const t = (text ?? '')
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/^\s*(#{1,6}|[-*+>]|\d+[.)])\s+/gm, '')
    .replace(/[*_`~]/g, '')
    .replace(/\s+/g, ' ')
    .trim()
  return t.length > max ? t.slice(0, max - 1) + '…' : t
}
