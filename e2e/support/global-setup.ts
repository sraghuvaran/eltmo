import { request, type FullConfig, type APIRequestContext } from '@playwright/test'
import { execFileSync, spawnSync } from 'node:child_process'
import crypto from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { startGithubStub, startWeatherStub } from './github-stub'
import { AUTH_DIR, ROOT, USERS, statePath, type Role } from './env'

const PROJECT_NAME = process.env.E2E_PROJECT_NAME || 'Retail demo'

/** Copy the retail demo, make it a git repo and make sure its dbt packages are installed. */
function prepareDemo(): string {
  const dest = path.resolve(__dirname, '..', '.e2e-demo', 'retail_demo')
  fs.rmSync(path.dirname(dest), { recursive: true, force: true })
  fs.mkdirSync(path.dirname(dest), { recursive: true })
  fs.cpSync(path.join(ROOT, 'examples', 'retail_demo'), dest, {
    recursive: true,
    filter: (src) => !/(\/target[^/]*|\/logs|\/dbt_packages|\.duckdb(\.wal)?|__pycache__)$/.test(src),
  })
  const git = (...args: string[]) =>
    execFileSync('git', ['-c', 'user.name=E2E', '-c', 'user.email=e2e@eltmo.local', ...args], { cwd: dest, stdio: 'pipe' })
  // a second and third DuckDB database, so staging and production can be separate from development
  fs.appendFileSync(path.join(dest, 'profiles.yml'), ['stage', 'prod'].map((t) =>
    `    ${t}:\n      type: duckdb\n      path: retail_demo_${t}.duckdb\n      schema: main\n      threads: 8\n`).join(''))
  const vendored = installPackages(dest)
  // The production job is a file in the repo, as Production jobs are (docs/jobs-as-files.md).
  fs.mkdirSync(path.join(dest, '.eltmo', 'jobs'), { recursive: true })
  fs.writeFileSync(path.join(dest, '.eltmo', 'jobs', 'nightly-production-build.yml'), [
    'name: Nightly production build',
    'description: Seeded by the e2e suite',
    'steps:',
    '  - command: seed',
    '  - command: build',
    '    exclude: package:elementary',
    '  - command: docs generate',
    '',
  ].join('\n'))
  fs.writeFileSync(path.join(dest, '.gitignore'),
    `target/\ntarget_pg/\nlogs/\n${vendored ? '' : 'dbt_packages/\n'}*.duckdb\n*.duckdb.wal\n`)
  git('init', '-q', '-b', 'main')
  git('add', '-A')
  git('commit', '-q', '-m', 'Retail demo project')
  // origin is a local bare repository whose path ends in github.com/e2e-org/retail-demo.git, which the app reads as a GitHub repo
  const gitDir = path.resolve(__dirname, '..', '.e2e-git')
  const remote = path.join(gitDir, 'github.com', 'e2e-org', 'retail-demo.git')
  const cfg = path.join(gitDir, 'gitconfig')
  if (fs.existsSync(cfg)) {
    fs.rmSync(remote, { recursive: true, force: true })
    fs.mkdirSync(path.dirname(remote), { recursive: true })
    execFileSync('git', ['init', '-q', '--bare', '-b', 'main', remote], { stdio: 'pipe' })
    const env = { ...process.env, GIT_CONFIG_GLOBAL: cfg }
    execFileSync('git', ['remote', 'add', 'origin', `file://${remote}`], { cwd: dest, env, stdio: 'pipe' })
    execFileSync('git', ['push', '-q', '-u', 'origin', 'main'], { cwd: dest, env, stdio: 'pipe' })
  }
  return dest
}

/**
 * `dbt deps` needs hub.getdbt.com. On a network that blocks it (some sandboxes), fall back to cloning
 * the same packages from GitHub straight into dbt_packages.
 */
function installPackages(dir: string): boolean {
  // the example has no packages of its own; the Packages and Versions pages need some to show
  fs.writeFileSync(path.join(dir, 'packages.yml'), [
    'packages:',
    '  - package: elementary-data/elementary',
    '    version: [">=0.18.0", "<0.19.0"]',
    '  - package: metaplane/dbt_expectations',
    '    version: [">=0.10.0", "<0.11.0"]',
    '',
  ].join('\n'))
  const env = { ...process.env, DBT_PROFILES_DIR: dir, DBT_SEND_ANONYMOUS_USAGE_STATS: 'false' }
  const deps = spawnSync('dbt', ['deps'], { cwd: dir, env, encoding: 'utf8', timeout: 180_000 })
  if (deps.status === 0) return false
  console.log('[e2e] dbt deps failed (hub unreachable?); cloning packages from GitHub instead')
  const pkgs: [string, string, string][] = [
    ['elementary', 'https://github.com/elementary-data/dbt-data-reliability.git', '0.18.3'],
    ['dbt_expectations', 'https://github.com/metaplane/dbt-expectations.git', '0.10.9'],
    ['dbt_date', 'https://github.com/godatadriven/dbt-date.git', '0.10.1'],
    ['dbt_utils', 'https://github.com/dbt-labs/dbt-utils.git', '1.3.0'],
  ]
  fs.mkdirSync(path.join(dir, 'dbt_packages'), { recursive: true })
  for (const [name, url, rev] of pkgs) {
    const target = path.join(dir, 'dbt_packages', name)
    if (!fs.existsSync(target)) execFileSync('git', ['clone', '-q', '--depth', '1', '-b', rev, url, target], { stdio: 'pipe' })
    fs.rmSync(path.join(target, '.git'), { recursive: true, force: true })
  }
  // dbt checks that the number of installed packages matches packages.yml
  fs.writeFileSync(
    path.join(dir, 'packages.yml'),
    'packages:\n' + pkgs.map(([, url, rev]) => `  - git: ${url}\n    revision: ${rev}`).join('\n') + '\n',
  )
  const fp = crypto.createHash('sha1').update(fs.readFileSync(path.join(dir, 'packages.yml'))).digest('hex')
  fs.writeFileSync(path.join(dir, 'dbt_packages', '.eltmo-deps'), fp)
  return true
}

async function api(ctx: APIRequestContext, method: 'get' | 'post' | 'put', url: string, data?: unknown) {
  const res = await ctx[method](url, data === undefined ? {} : { data })
  if (!res.ok()) throw new Error(`${method.toUpperCase()} ${url} -> ${res.status()} ${await res.text()}`)
  const text = await res.text()
  return text ? JSON.parse(text) : null
}

async function waitRun(ctx: APIRequestContext, runId: number, timeoutMs = 600_000) {
  const start = Date.now()
  for (;;) {
    const run = await api(ctx, 'get', `/api/runs/${runId}`)
    if (!['running', 'queued', 'pending'].includes(run.status)) return run
    if (Date.now() - start > timeoutMs) throw new Error(`run ${runId} did not finish`)
    await new Promise((r) => setTimeout(r, 1500))
  }
}

async function waitJobRun(ctx: APIRequestContext, jobRunId: number, timeoutMs = 900_000) {
  const start = Date.now()
  for (;;) {
    const jr = await api(ctx, 'get', `/api/job-runs/${jobRunId}`)
    if (!['running', 'queued', 'pending', 'waiting_approval'].includes(jr.status)) return jr
    if (Date.now() - start > timeoutMs) throw new Error(`job run ${jobRunId} did not finish`)
    await new Promise((r) => setTimeout(r, 2000))
  }
}

async function login(baseURL: string, role: Role) {
  const ctx = await request.newContext({ baseURL, extraHTTPHeaders: { 'X-Requested-With': 'eltmo' } })
  const res = await ctx.post('/api/auth/login', { data: USERS[role] })
  if (!res.ok()) throw new Error(`Could not sign in as ${role} (${USERS[role].username}): ${res.status()} ${await res.text()}`)
  await ctx.storageState({ path: statePath(role) })
  return ctx
}

export default async function globalSetup(config: FullConfig) {
  const stubs: { close: () => Promise<void> }[] = []
  if (!process.env.BASE_URL) {
    stubs.push(await startGithubStub(Number(process.env.E2E_GITHUB_PORT || 8766)))
    stubs.push(await startWeatherStub(Number(process.env.E2E_WEATHER_PORT || 8767)))
  }
  await setup(config)
  return async () => { for (const s of stubs) await s.close() }
}

async function setup(config: FullConfig) {
  const baseURL = config.projects[0].use.baseURL as string
  const remote = !!process.env.BASE_URL
  fs.rmSync(AUTH_DIR, { recursive: true, force: true })
  fs.mkdirSync(AUTH_DIR, { recursive: true })

  const admin = await login(baseURL, 'admin')

  if (!remote) {
    for (const role of ['developer', 'viewer'] as const) {
      const exists = (await api(admin, 'get', '/api/users')).some((u: any) => u.username === USERS[role].username)
      if (!exists) await api(admin, 'post', '/api/users', {
        username: USERS[role].username, name: role === 'developer' ? 'Dev One' : 'View One',
        email: `${USERS[role].username}@example.com`, role, password: USERS[role].password,
      })
    }
  }
  for (const role of ['developer', 'viewer'] as const) await (await login(baseURL, role)).dispose()

  // one shared GitHub token (the stub accepts anything)
  if (!remote) await api(admin, 'put', '/api/settings', { github_token: 'e2e-token' })

  let project = (await api(admin, 'get', '/api/projects')).find((p: any) => p.name === PROJECT_NAME)
  let demoDir = project?.path || ''
  if (!project) {
    if (remote) throw new Error(`No project named "${PROJECT_NAME}" on ${baseURL}; set E2E_PROJECT_NAME`)
    demoDir = prepareDemo()
    project = await api(admin, 'post', '/api/projects', { path: demoDir, name: PROJECT_NAME, target: 'dev' })
    // A realistic history: a clean build, then a build with bad upstream data so there are failures to look at.
    // Elementary's own models don't build on DuckDB, so they are left out; everything else is the real demo.
    const exclude = 'package:elementary'
    const steps: [string, Record<string, unknown>][] = [
      ['seed', {}],
      ['build', { exclude }],
      ['docs generate', {}],
      ['build', { exclude, vars: '{demo_inject_issues: true}' }],
    ]
    for (const [command, extra] of steps) {
      const run = await api(admin, 'post', `/api/projects/${project.id}/runs`, { command, refresh_catalog: command === 'build', ...extra })
      const done = await waitRun(admin, run.id)
      console.log(`[e2e] seed: dbt ${command} ${JSON.stringify(extra)} -> ${done.status}`)
    }
  }
  if (!remote) {
    // Environments and a production job, so main has built artifacts that viewers and the catalog can read.
    const envs = await api(admin, 'get', `/api/projects/${project.id}/environments`)
    if (!envs.some((e: any) => e.name === 'Production')) {
      await api(admin, 'post', `/api/projects/${project.id}/environments`, { name: 'Development', kind: 'development', target: 'dev' })
      const prod = await api(admin, 'post', `/api/projects/${project.id}/environments`, { name: 'Production', kind: 'production', branch: 'main', target: 'prod' })
      await api(admin, 'post', `/api/projects/${project.id}/environments/${prod.id}/jobs/sync`)
      const job = (await api(admin, 'get', `/api/projects/${project.id}/jobs`)).find((j: any) => j.name === 'Nightly production build')
      if (!job) throw new Error('the production job file was not read from the repo')
      const jr = await api(admin, 'post', `/api/jobs/${job.id}/trigger`, {})
      const done = await waitJobRun(admin, jr.id)
      console.log(`[e2e] seed: production job -> ${done.status}`)
    }
  }
  fs.writeFileSync(path.join(AUTH_DIR, 'meta.json'), JSON.stringify({ projectId: project.id, projectName: PROJECT_NAME, demoDir }))
  await admin.dispose()
}
