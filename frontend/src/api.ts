export type Json = Record<string, unknown>

/**
 * The one environment picker. The choice per project is 'dev' (Development, your own workspace), an
 * environment id, or unset (automatic: Development for developers, otherwise Production, else Staging).
 * Every page and request follows it.
 */
export const envKey = (projectId: string | number) => `eltmo.env.${projectId}`
export const getEnvChoice = (projectId: string | number | undefined) => (projectId ? localStorage.getItem(envKey(projectId)) ?? '' : '')
const autoEnvs: Record<string, string> = {}
/** What automatic mode picks ('' = Development); set by the layout once it knows the person's role. */
export const setAutoEnv = (projectId: string | number, envId: string) => { autoEnvs[String(projectId)] = envId }
/** The environment id being viewed ('' = Development). */
let locked = false
/** A locked install serves one environment: the picker and the stored choice do not apply. */
export const setLockedInstall = (v: boolean) => { locked = v }
export function getEnv(projectId: string | number | undefined): string {
  if (!projectId) return ''
  if (locked) return autoEnvs[String(projectId)] ?? ''
  const c = getEnvChoice(projectId)
  if (c === 'dev') return ''
  return c || autoEnvs[String(projectId)] || ''
}
/** '' picks Development. */
let lastAuto = false
/** Whether the latest picker change was made by a page (a job or run following its environment), not the person. */
export const envChangeWasAuto = () => lastAuto
export function setEnv(projectId: string | number, envId: string, opts?: { auto?: boolean }) {
  lastAuto = !!opts?.auto
  localStorage.setItem(envKey(projectId), envId || 'dev')
  window.dispatchEvent(new Event('eltmo:env'))
}

/** Pages that ignore the environment picker. */
export const OWN_WORK_PAGES = ['develop', 'quality', 'git', 'deploy', 'ci']
export const ownWorkPage = (projectId: string | number, pathname: string) =>
  OWN_WORK_PAGES.some((p) => pathname === `/p/${projectId}/${p}` || pathname.startsWith(`/p/${projectId}/${p}/`))

/** The environment a request is about, as the page it is made from sees it. */
function envHeader(url: string): string {
  const pid = url.match(/^\/api\/projects\/(\d+)/)?.[1]
  // pages about your own work and about moving code (Develop, Code quality, Git, Deploy) do not
  // follow the picker: they always show your own branch, or every environment at once
  return pid && !locked && ownWorkPage(pid, location.pathname) ? '' : getEnv(pid)
}

async function send(method: string, url: string, body?: unknown, signal?: AbortSignal): Promise<Response> {
  const headers: Record<string, string> = { 'X-Requested-With': 'eltmo' }
  const env = envHeader(url)
  if (env) headers['X-Eltmo-Environment'] = env
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  if (method !== 'GET') onTheWay.clear() // what is on its way may be from before this change
  const res = await fetch(url, {
    method,
    headers,
    credentials: 'same-origin',
    body: body !== undefined ? JSON.stringify(body) : undefined,
    signal,
  })
  if (method !== 'GET') onTheWay.clear()
  if (res.status === 401 && !url.startsWith('/api/auth/')) {
    window.dispatchEvent(new Event('eltmo:signed-out'))
  }
  if (!res.ok) {
    let detail = res.statusText
    try {
      const data = await res.json()
      detail = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail)
    } catch {
      /* not JSON */
    }
    throw Object.assign(new Error(detail), { name: 'ApiError', status: res.status })
  }
  return res
}

// Several parts of a page ask for the same thing at the same moment (the project, the settings): one request serves
// them all. Only while it is on its way, and never across a change, so nobody gets an answer from before it.
const onTheWay = new Map<string, Promise<string>>()

async function getOnce<T>(url: string): Promise<T> {
  const key = `${envHeader(url)} ${url}`
  let text = onTheWay.get(key)
  if (!text) {
    text = send('GET', url).then((res) => res.text())
    onTheWay.set(key, text)
    const done = () => { if (onTheWay.get(key) === text) onTheWay.delete(key) }
    text.then(done, done)
  }
  const body = await text
  return (body ? JSON.parse(body) : undefined) as T // each caller gets a copy of its own
}

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  const res = await send(method, url, body)
  if (res.status === 204) return undefined as T
  return res.json() as Promise<T>
}

/** An answer that arrives piece by piece, one JSON object per line. */
export async function stream<T>(url: string, body: unknown, onEvent: (event: T) => void, signal?: AbortSignal): Promise<void> {
  const res = await send('POST', url, body, signal)
  const reader = res.body!.pipeThrough(new TextDecoderStream()).getReader()
  let rest = ''
  for (;;) {
    const { done, value } = await reader.read()
    const lines = (rest + (value ?? '')).split('\n')
    rest = done ? '' : lines.pop()!
    for (const line of lines) if (line) onEvent(JSON.parse(line) as T)
    if (done) return
  }
}

/** Runs a promotion or a merge. When it would return something that was rolled back, asks first and then sends it again. */
export async function askBringBack<T>(ask: (message: string) => Promise<boolean>, run: (again: { bring_back?: boolean }) => Promise<T>): Promise<T | null> {
  try {
    return await run({})
  } catch (e) {
    if ((e as { status?: number }).status !== 409) throw e
    return (await ask((e as Error).message)) ? run({ bring_back: true }) : null
  }
}

export const api = {
  get: <T>(url: string) => getOnce<T>(url),
  post: <T>(url: string, body: unknown = {}) => request<T>('POST', url, body),
  put: <T>(url: string, body: unknown) => request<T>('PUT', url, body),
  patch: <T>(url: string, body: unknown) => request<T>('PATCH', url, body),
  del: <T>(url: string) => request<T>('DELETE', url),
}

export const qs = (params: Record<string, string | number | boolean | undefined>) =>
  '?' +
  Object.entries(params)
    .filter(([, v]) => v !== undefined && v !== '')
    .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`)
    .join('&')

export interface Project {
  id: number
  name: string
  path: string
  git_url: string | null
  git_branch: string | null
  executable: 'dbt'
  profiles_dir: string | null
  target: string | null
  exists: boolean
  has_packages: boolean
  packages_installed?: boolean
  dbt_project: { name: string; profile: string; version: string; model_paths: string[] }
  artifacts: {
    'manifest.json': { exists: boolean; modified: number | null }
    'catalog.json': { exists: boolean; modified: number | null }
    'run_results.json': { exists: boolean; modified: number | null }
    dbt_version?: string
    adapter_type?: string
    generated_at?: string
  }
  git?: { branch: string; commit: string; dirty: boolean } | null
  workspace?: string
  main_path?: string
  environment?: { id: number; name: string; kind: EnvKind; branch: string | null; target: string | null; read_only: boolean } | null
  read_only?: boolean
  dev_mode?: boolean
  compare_to?: string | null
  restricted?: boolean
  my_role?: Role | 'none'
  my_roles?: { project: Role | 'none'; environments: Record<string, Role | 'none'> }
}

export type EnvKind = 'development' | 'staging' | 'production'

export interface Environment {
  jobs_from_files?: boolean  // this environment's jobs are YAML files on its branch
  jobs_folder?: string | null  // where those files are in the repo: .eltmo/jobs, or .datakiln/jobs in older repos
  id: number
  project_id: number
  name: string
  kind: EnvKind
  branch: string | null
  target: string | null
  threads: number | null
  dbt_vars: string | null
  env_vars: { name: string; value: string; secret: boolean }[]
  read_only: boolean
  state_at: string | null
  approval: 'none' | 'changes' | 'always'
  approvers: { type: 'user' | 'team'; id: number }[]
  approvers_named: { type: 'user' | 'team'; id: number; name: string }[]
  approvals_needed: number
  runner_pool?: string | null
  merge_role?: 'developer' | 'admin' | null
  develop_run?: 'off' | 'admin' | 'developer' | null
  role?: Role | 'none'  // the signed-in person's role here
}

export interface LastRun {
  status: string
  execution_time: number | null
  started_at: string
}

export interface NodeSummary {
  unique_id: string
  name: string
  resource_type: string
  package_name: string
  from_package?: boolean
  source_name?: string
  description: string
  tags: string[]
  materialized?: string
  schema?: string
  database?: string
  relation_name?: string
  path?: string
  owner?: string
  column_count: number
  row_count?: number | null
  access?: string | null
  group?: string | null
  contract_enforced?: boolean
  version?: string | number | null
  latest_version?: string | number | null
  deprecation_date?: string | null
  label?: string | null
  url?: string | null
  metric_type?: string | null
  last_run?: LastRun | null
  test_count?: number
  folder?: string
  team?: string | null
  steward?: string | null
  domain?: string | null
  certification?: 'certified' | 'draft' | 'deprecated' | null
  sensitive_columns?: number
  health?: EntityHealthBadge
}

export interface EntityHealthBadge {
  status: 'healthy' | 'warning' | 'failing' | 'unknown'
  reason: string
  upstream_only: boolean
  /** Everything that is wrong, one line each. Only on the page of one node. */
  problems?: { label: string; text: string; unique_id?: string; resource_type?: string }[]
}

export interface Column {
  name: string
  type: string | null
  description: string
  tags: string[]
  tests: string[]
  documented: boolean
  sensitivity?: string | null
}

export interface NodeDetail extends NodeSummary {
  glossary?: { id: number; name: string; definition: string; status: string; columns: string[] }[]
  columns: Column[]
  raw_code?: string
  compiled_code?: string
  config: Json
  meta: Json
  parents: string[]
  children: string[]
  tests: { unique_id: string; name: string; column?: string }[]
  history: {
    run_id: number
    command: string
    run_started_at: string
    status: string
    execution_time: number
    message: string
    failures: number | null
    rows_affected: number | null
  }[]
  group_owner?: { name?: string; email?: string } | null
  constraints?: Json[]
  type_params?: Json
  entities?: Json[]
  dimensions?: Json[]
  measures?: Json[]
  model?: string
}

type LabelSource = 'yaml' | 'sql' | 'project' | null
export interface LabelSetting { value: string | null; from: LabelSource; fallback: string | null }
/** Tags, group and access as the files say now, and which file sets each of them. */
export interface NodeLabels {
  editable: boolean
  file: string
  sql_file?: string
  tags: { name: string; from: LabelSource }[]
  tags_from_expression: boolean
  known_tags: string[]
  groups: string[]
  group: LabelSetting
  access: LabelSetting | null
}

export interface ColumnEdge {
  source: string
  source_column: string
  target: string
  target_column: string
  transformation: 'passthrough' | 'transformed'
}

export interface RunSummary {
  id: number
  command: string
  status: string
  source: string
  username?: string | null
  workspace?: string | null
  job_run_id?: number | null
  git_branch?: string | null
  started_at: string
  finished_at: string | null
  elapsed: number | null
  exit_code: number | null
  passed: number
  failed: number
  warned: number
  skipped: number
  nodes: number
}

export interface RunNode {
  unique_id: string
  resource_type: string
  status: string
  execution_time: number | null
  message: string | null
  failures: number | null
  rows_affected: number | null
  started_at: string | null
}

export interface Failure {
  kind: string
  scope: 'nodes' | 'startup' | 'unknown'
  headline: string
  hint: string | null
  log_error: string | null
  failed: { unique_id: string; name: string; resource_type: string | null; status: string | null; message: string | null; failures: number | null }[]
  skipped: number
  retry_select: string
  command: string
  missing_module?: string | null
}

export type RunDetail = Omit<RunSummary, 'nodes'> & { log: string; nodes: RunNode[]; failure?: Failure | null }

export type Role = 'consumer' | 'viewer' | 'steward' | 'developer' | 'admin'

export interface User {
  id: number | null
  username: string
  name: string | null
  email: string | null
  role: Role
  provider: string
  github_login: string | null
  has_github_token?: boolean
  dev_mode?: boolean
  disabled?: boolean
  created_at?: string
  last_login_at?: string | null
  service?: boolean
  role_source?: 'sso' | 'manual' | null
  sso_groups?: string[]
}

export interface Me {
  auth_enabled: boolean
  user: User | null
  needs_setup: boolean
  /** creating the first admin needs the code from the server's log (the server is not opened on localhost) */
  setup_code_needed?: boolean
  providers: { id: string; label: string }[]
  password_login: boolean
  public_demo?: boolean  // anyone may look around (ELTMO_PUBLIC_DEMO); there is no signing in
  /** set when this install is locked to one environment (ELTMO_ENVIRONMENT) */
  locked_environment?: string | null  // a kind (development, staging, production) or an environment's name
}

export interface ApiToken {
  id: number
  name: string
  prefix: string
  created_at: string
  last_used_at: string | null
  expires_at: string | null
  token?: string
  role_cap?: Role | null
  project_ids?: number[] | null
  owner?: string
  owner_provider?: string
}

export interface AuditEntry {
  id: number
  at: string
  username: string | null
  method: string
  path: string
  status: number
  detail: string | null
}

export interface JobStep {
  command: string
  pipeline?: string
  select?: string
  exclude?: string
  full_refresh?: boolean
  vars?: string
  on_failure?: 'stop' | 'continue'
  parallel?: boolean
  changed_only?: boolean
}

export interface JobRun {
  id: number
  job_id: number
  job_name?: string
  project_id: number
  status: string
  trigger: string
  triggered_by: string | null
  upstream_job_run_id: number | null
  attempt: number
  queued_at: string
  started_at: string | null
  finished_at: string | null
  elapsed: number | null
  error: string | null
  publish_note?: string | null
  steps?: (RunSummary & { failure?: Failure | null })[]
  can_resume?: boolean
  environment_id?: number | null
  commit_sha?: string | null
  commit_message?: string | null
  environment?: { id: number; name: string; kind: EnvKind } | null
  approvals?: Approval[]
  approvals_needed?: number
  approvers?: { type: 'user' | 'team'; id: number; name: string }[]
  can_approve?: boolean
  also?: number[]
}

export interface Approval {
  id: number
  username: string | null
  decision: 'approve' | 'reject'
  comment: string | null
  at: string
}

export interface Team {
  id: number
  name: string
  description?: string | null
  members: { id: number; username: string; name: string | null }[]
}

export interface Grant {
  id: number
  project_id: number
  environment_id: number | null
  principal: 'user' | 'team'
  principal_id: number
  principal_name: string | null
  role: Role
  created_by: string | null
  created_at: string
}

export interface ProjectAccess {
  restricted: boolean
  grants: Grant[]
  users: { id: number; username: string; name: string | null; role: Role; project_role: Role | 'none'; environment_roles: Record<string, Role | 'none'> }[]
  teams: Team[]
  environments: { id: number; name: string; kind: EnvKind }[]
}

export interface Deployment {
  id: number
  project_id: number
  environment_id: number
  job_id: number | null
  job_run_id: number | null
  job_name: string | null
  status: string
  branch: string | null
  commit_sha: string | null
  commit_message: string | null
  previous_sha: string | null
  commits: { sha: string; author: string; at: string; subject: string }[]
  files: { status: string; path: string }[]
  triggered_by: string | null
  approved_by: string[]
  started_at: string | null
  finished_at: string
}

export interface AuditEntryLite {
  id: number
  at: string
  username: string | null
  method: string
  path: string
  status: number
}

export interface DataTrigger { kind: 'dlt' | 'source'; pipeline?: string; source?: string }

export interface Job {
  from_files?: boolean  // defined by a file in the repo: change it with a pull request
  source?: string | null
  source_file?: string | null
  environment_id?: number | null
  environment_ids?: number[]
  kind?: 'job' | 'deploy'
  run_on_change?: boolean
  id: number
  project_id: number
  project_name?: string
  name: string
  description: string | null
  steps: JobStep[]
  target: string | null
  schedule: string | null
  timezone: string
  depends_on: number[]
  retries: number
  retry_delay: number
  timeout_minutes: number | null
  notify_url: string | null
  notify_on: 'failure' | 'always' | 'never'
  alert_channel_ids: number[]
  env_vars: { name: string; value: string; secret: boolean }[]
  enabled: boolean
  pull_first: boolean
  deps_first?: boolean
  profile_after?: boolean
  data_triggers?: DataTrigger[]
  min_gap_minutes?: number
  publish_mode?: 'direct' | 'wap'
  next_run_at: string | null
  created_by: string | null
  running_job_run_id: number | null
  last_run: JobRun | null
  my_role?: Role | 'none'
  runs?: JobRun[]
}

export interface ImpactNode {
  unique_id: string
  name: string
  resource_type: string
  path?: string | null
  materialized?: string | null
  change?: 'added' | 'modified' | 'removed'
  reasons?: string[]
  via?: string
}

export interface Impact {
  base: string | null
  modified: ImpactNode[]
  downstream: ImpactNode[]
  breaking: { unique_id: string; name: string; reason: string; readers: string[] }[]
  governance?: {
    breaking: { unique_id: string; name: string; reasons: string[]; readers: string[]; reader_count: number; access?: string | null; needs_approval: boolean; advice: string }[]
    needs_approval: boolean
    approved_by: string | null
    approved_at: string | null
  }
  counts: { added: number; modified: number; removed: number; downstream: number; tests: number; exposures: number; metrics: number; dashboards?: number }
  dashboards?: ImpactDashboard[]
  note?: string
  lint?: import('./components/lint').LintSummary
  schema?: string
  compared_with?: string | null
  run_id?: number
}

export interface DataDiff {
  unique_id: string
  name: string
  base_relation?: string
  head_relation?: string
  base_rows?: number
  head_rows?: number
  columns_added?: string[]
  columns_removed?: string[]
  key?: string
  added?: number
  removed?: number
  changed?: number
  changed_by_column?: Record<string, number>
  note?: string
  error?: string
  skipped?: boolean
}

export interface CIRun {
  id: number
  project_id: number
  key: string
  pr_number: number | null
  title: string | null
  head_ref: string
  head_sha: string | null
  base_ref: string | null
  author: string | null
  trigger: string
  status: string
  schema_name: string | null
  compare_env: string | null
  run_ids: number[]
  impact: Impact | null
  data_diff: DataDiff[] | null
  error: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
}

export interface CISettings {
  enabled: boolean
  check_envs: number[] | null
  compare_env_id: number | null
  target: string | null
  schema_prefix: string
  command: string
  select: string
  data_diff: boolean
  diff_limit: number
  lint: boolean
  lint_blocks: boolean
  comment: boolean
  status_check: boolean
  merge_job_id: number | null
  drop_on_close: boolean
}

export interface CIInfo {
  settings: CISettings
  compare_env: { id: number; name: string; kind: EnvKind } | null
  has_state: boolean
  github: { owner: string; repo: string } | null
  has_token: boolean
  webhook: { url: string; secret_set: boolean }
  runs: CIRun[]
}

export interface PipelineTable { name: string; parent?: string | null; columns: { name: string; type?: string | null }[]; description?: string | null }

export interface Pipeline {
  name: string
  path: string
  pipeline_name: string
  dataset: string | null
  source: string
  description: string
  error?: string | null
  hardcoded_destination: boolean
  secrets: { key: string; env: string; present: boolean }[]
  settings: { timeout_minutes: number | null; memory_mb: number | null; requirements: string | null; error: string | null }
  incremental: { source: string; resource: string; cursor: string; last_value: string | null; initial_value: string | null }[]
  tables: PipelineTable[]
  loaded_at: string | null
  loaded_destination: string | null
  last_run: RunSummary | null
}

export interface IngestOverview {
  folder: string
  pipelines: Pipeline[]
  destination: { type: string; target: string; where?: string } | null
  destination_error: string | null
  dlt_version: string | null
  templates: string[]
  read_only: boolean
}

export interface BiField { name: string; label: string; secret: boolean; required: boolean; placeholder: string; help: string }
export interface BiKind { kind: string; label: string; fields: BiField[] }
export interface BiConnection {
  id: number; name: string; kind: string; config: Record<string, string>; sync_minutes: number
  last_sync_at: string | null; last_status: string | null; last_error: string | null; dashboards: number
}
export interface BiUpstream {
  unique_id: string; name: string; resource_type: string; relation: string; charts: string[]; missing: string[]
  columns: { name: string; status: 'ok' | 'missing' | 'unknown' }[]
}
export interface BiDashboard {
  id: number; connection_id: number; external_id: string; name: string; url: string | null; owner: string | null
  folder: string | null; description: string | null; kind: string; granularity: string; charts: number; synced_at: string
  status: 'ok' | 'broken' | 'external'; upstream: BiUpstream[]; external: { relation: string; charts: string[] }[]; issues: string[]
}
export interface BiOverview {
  kinds: BiKind[]; connections: BiConnection[]; dashboards: BiDashboard[]
  counts: { dashboards: number; broken: number; external: number }
}
export interface ImpactDashboard {
  id: number | string; name: string; url: string | null; kind: string; owner: string | null; unique_id: string
  severity: 'breaking' | 'affected'; reasons: string[]; models: string[]
}

export interface DeployLane {
  kind: EnvKind
  name: string
  id: number | null
  branch?: string | null
  target?: string | null
  changes?: number
  ahead?: number | null
  upstream?: string | null
  error?: string
  head?: { sha: string; subject: string | null } | null
  to_promote?: { sha: string; subject: string }[]
  jobs?: { id: number; name: string; enabled: boolean; schedule: string | null; run_on_change: boolean; data_triggers?: DataTrigger[]; running: boolean
    last_run: { id: number; status: string; trigger: string; started_at: string | null; queued_at: string; finished_at: string | null; elapsed: number | null; commit_sha: string | null } | null }[]
  shares_database_with?: string[]
  promote_from?: { id: number; name: string; branch: string } | null
  prs_in?: { number: number; title: string; head: string; head_sha?: string | null; base: string; url: string; author: { login: string } | string | null; draft: boolean; opened_by?: string | null }[]
  on_shared_branch?: string
  open_pr?: { number: number; url: string; title: string; base: string } | null
  merged_pr?: { number: number; url: string; title: string; base: string } | null
  head_sha?: string
  last_subject?: string
  new_commits?: number
  already_on?: string
  rolled_back?: { title: string; release_id: number }[]
  dev_build?: { built: boolean; changed: number; edited_at: string; last_build: { id: number; command: string; started_at: string } | null } | null
}

export interface RollbackPull { environment: string; number?: number | null; url?: string | null; manual?: boolean; problem?: string }
export interface Rollback { id: number; state: 'open' | 'done' | 'returned'; by: string | null; at: string; reason: string; pull: RollbackPull | null; below: RollbackPull[] }
export interface SprintChange { key: string; title: string; pr: number | null; kind: string; released_at: string }
export interface SprintRelease {
  id: number
  environment_id: number
  environment: { id: number; name: string; kind: EnvKind } | null
  name: string
  starts_on: string
  ends_on: string
  notes: string
  edited: boolean
  edited_by: string | null
  shared_at: string | null
  missing: number
  data: { changes: SprintChange[]; left_out: string[] }
}

export interface Release {
  id: number
  rollback?: Rollback | null
  project_id: number
  environment_id: number
  environment: { id: number; name: string; kind: EnvKind }
  from_sha: string | null
  to_sha: string
  released_at: string
  title: string
  notes: string
  edited: boolean
  edited_by: string | null
  data: { entries?: { title: string; pr: number | null; author: string; url?: string }[]; files?: Record<string, { added: string[]; changed: string[]; removed: string[] }> }
}
