import http from 'node:http'

/**
 * A stand-in for the GitHub REST API (the app is pointed at it with ELTMO_GITHUB_API_URL).
 * It keeps pull requests in memory so a test can open one in the Git page, list it, and merge it.
 * GET /_state returns what it has seen.
 */
export interface StubPr {
  number: number; title: string; body: string; head: string; base: string; draft: boolean
  state: 'open' | 'closed'; merged: boolean; user: string; created: string
}

export function startGithubStub(port: number): Promise<{ close: () => Promise<void>; prs: StubPr[]; calls: string[] }> {
  const prs: StubPr[] = []
  const calls: string[] = []
  const repo = { owner: 'e2e-org', name: 'retail-demo' }
  const base = `/repos/${repo.owner}/${repo.name}`
  const html = (n: number) => `https://github.com/${repo.owner}/${repo.name}/pull/${n}`
  const row = (p: StubPr) => ({
    number: p.number, title: p.title, body: p.body, state: p.state, draft: p.draft, merged: p.merged, merged_at: p.merged ? p.created : null,
    user: { login: p.user, avatar_url: '' }, head: { ref: p.head, sha: 'abc123', repo: { full_name: `${repo.owner}/${repo.name}` } }, base: { ref: p.base },
    created_at: p.created, updated_at: p.created, html_url: html(p.number), requested_reviewers: [], labels: [],
    mergeable: true, mergeable_state: 'clean', commits: 1, additions: 2, deletions: 0, changed_files: 1,
  })

  const server = http.createServer((req, res) => {
    const chunks: Buffer[] = []
    req.on('data', (c) => chunks.push(c))
    req.on('end', () => {
      const raw = Buffer.concat(chunks).toString()
      const body = raw ? JSON.parse(raw) : {}
      const url = new URL(req.url || '/', 'http://x')
      const path = url.pathname
      const method = req.method || 'GET'
      calls.push(`${method} ${path}${url.search}`)
      const send = (data: unknown, status = 200) => { res.writeHead(status, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(data)) }

      if (path === '/_state') return send({ prs, calls })
      if (path === base) {
        return send({ name: repo.name, owner: { login: repo.owner }, default_branch: 'main', html_url: `https://github.com/${repo.owner}/${repo.name}`,
          allow_squash_merge: true, allow_merge_commit: true, allow_rebase_merge: true, delete_branch_on_merge: false, permissions: { push: true } })
      }
      if (path === `${base}/pulls` && method === 'GET') {
        const state = url.searchParams.get('state') || 'open'
        const head = url.searchParams.get('head')
        let list = prs.filter((p) => state === 'all' || (state === 'open' ? p.state === 'open' : p.state === 'closed'))
        if (head) list = list.filter((p) => head.endsWith(`:${p.head}`) || head === p.head)
        return send(list.map(row))
      }
      if (path === `${base}/pulls` && method === 'POST') {
        const p: StubPr = { number: prs.length + 1, title: body.title, body: body.body || '', head: body.head, base: body.base, draft: !!body.draft,
          state: 'open', merged: false, user: 'e2e-user', created: new Date().toISOString() }
        prs.push(p)
        return send({ number: p.number, html_url: html(p.number) }, 201)
      }
      const m = path.match(new RegExp(`^${base}/pulls/(\\d+)(/.*)?$`))
      if (m) {
        const p = prs.find((x) => x.number === Number(m[1]))
        if (!p) return send({ message: 'Not Found' }, 404)
        const sub = m[2] || ''
        if (sub === '' && method === 'GET') return send(row(p))
        if (sub === '' && method === 'PATCH') { if (body.state) p.state = body.state; if (body.title) p.title = body.title; return send(row(p)) }
        if (sub === '/merge' && method === 'PUT') { p.merged = true; p.state = 'closed'; return send({ merged: true, sha: 'def456', message: 'Pull Request successfully merged' }) }
        if (sub.startsWith('/files')) return send([{ filename: 'models/staging/stg_customers.sql', status: 'modified', additions: 2, deletions: 0, patch: '@@ -1 +1,3 @@\n+-- e2e' }])
        if (sub.startsWith('/reviews')) return send(method === 'GET' ? [] : { id: 1 })
        if (sub.startsWith('/comments')) return send([])
        if (sub === '/requested_reviewers') return send({})
        return send({})
      }
      if (path.startsWith(`${base}/commits/`) && path.endsWith('/check-runs')) return send({ check_runs: [{ name: 'dbt build', status: 'completed', conclusion: 'success', app: { name: 'GitHub Actions' }, html_url: 'https://example.com/run/1' }] })
      if (path.startsWith(`${base}/commits/`) && path.endsWith('/status')) return send({ statuses: [] })
      if (path.startsWith(`${base}/issues/`) && path.endsWith('/comments')) return send(method === 'POST' ? { id: 1, html_url: 'https://example.com/c/1' } : [])
      if (path.startsWith(`${base}/assignees`)) return send([{ login: 'e2e-user' }, { login: 'reviewer-one' }])
      if (path.startsWith(`${base}/compare/`)) return send({ ahead_by: 1, behind_by: 0, html_url: 'https://example.com/compare', files: [{}], commits: [] })
      if (path.startsWith(`${base}/git/refs/`)) return send({})
      return send({})
    })
  })
  return new Promise((resolve) => server.listen(port, '127.0.0.1', () => resolve({
    prs, calls, close: () => new Promise<void>((r) => server.close(() => r())),
  })))
}

/** Open-Meteo archive look-alike for the demo dlt pipeline (it has no internet in CI or sandboxes). */
export function startWeatherStub(port: number): Promise<{ close: () => Promise<void> }> {
  const server = http.createServer((req, res) => {
    const u = new URL(req.url || '/', 'http://x')
    const fields = (u.searchParams.get('daily') || 'temperature_2m_max').split(',')
    const start = new Date((u.searchParams.get('start_date') || '2025-01-01') + 'T00:00:00Z')
    const time = Array.from({ length: 10 }, (_, i) => new Date(start.getTime() + i * 86400000).toISOString().slice(0, 10))
    const daily: Record<string, unknown> = { time }
    for (const f of fields) daily[f] = time.map((_, i) => Math.round((5 + i * 0.7) * 10) / 10)
    res.setHeader('content-type', 'application/json')
    res.end(JSON.stringify({ latitude: 0, longitude: 0, daily }))
  })
  return new Promise((resolve) => server.listen(port, '127.0.0.1', () =>
    resolve({ close: () => new Promise<void>((r) => server.close(() => r())) })))
}
