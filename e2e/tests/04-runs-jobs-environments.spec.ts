import { test, expect } from '../support/fixtures'
import { api, field, go, pick, uid, viewEnvironment, waitForJobRun } from '../support/helpers'

test.describe('runs', () => {
  test('the history lists every run with its command, status and who started it', async ({ page, pid }) => {
    await go(page, `/p/${pid}/runs`)
    await expect(page.getByRole('row', { name: /dbt seed --target dev/ })).toBeVisible()
    await expect(page.getByRole('row', { name: /dbt build .*--vars/ }).first()).toBeVisible()
    await expect(page.getByRole('row', { name: /dbt docs generate --target dev/ })).toBeVisible()
  })

  test('the failed build explains what broke and offers retry', async ({ page, pid }) => {
    await go(page, `/p/${pid}/runs`)
    await page.getByRole('row', { name: /demo_inject_issues/ }).first().click()
    await expect(page).toHaveURL(/runs\/\d+/)
    await expect(page.getByRole('heading', { name: /^Run #\d+/ })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Retry failed and skipped' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Run again' })).toBeVisible()
    // the node table can be narrowed to what failed
    await page.getByRole('button', { name: 'failed', exact: true }).click()
    await expect(page.locator('tbody tr').first()).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Log' })).toBeVisible()
  })

  test('retry failed and skipped starts a new run of only those models', async ({ page, pid }) => {
    test.setTimeout(240_000)
    await go(page, `/p/${pid}/runs`)
    await page.getByRole('row', { name: /demo_inject_issues/ }).first().click()
    const from = page.url()
    await page.getByRole('button', { name: 'Retry failed and skipped' }).click()
    await expect(page).not.toHaveURL(from)
    await expect(page.getByRole('heading', { name: /^Run #\d+/ })).toBeVisible()
    await expect(page.getByText(/^(success|error|running)$/).first()).toBeVisible()
    await expect.poll(async () => (await api(page, 'GET', `/api/projects/${pid}/runs`)).body.filter((r: any) => r.status === 'running').length, { timeout: 200_000 }).toBe(0)
  })

  test('a developer with a fresh workspace is invited to build it', async ({ as, pid }) => {
    const page = await as('developer')
    await go(page, `/p/${pid}/overview`)
    await expect(page.getByRole('heading', { name: 'Get started' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Build now' })).toBeVisible()
  })
})

test.describe('jobs', () => {
  test('admin creates, runs, edits and deletes a job', async ({ page, pid }) => {
    test.setTimeout(240_000)
    const name = `e2e job ${uid()}`
    await go(page, `/p/${pid}/jobs`)
    await page.getByRole('button', { name: 'New job' }).first().click()
    await expect(page.getByRole('heading', { name: 'New job' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Create job' })).toBeDisabled()
    await page.getByPlaceholder('Nightly build').fill(name)
    await page.getByPlaceholder('Optional', { exact: true }).fill('made by the e2e suite')
    await page.getByPlaceholder('e2e.g. tag:daily').or(page.getByPlaceholder('e.g. tag:daily +fct_orders')).fill('stg_customers')
    await pick(page, 'Schedule', 'Not scheduled (run by hand, by API or after other jobs)')
    await page.getByRole('button', { name: 'Create job' }).click()
    await expect(page).toHaveURL(new RegExp(`/p/${pid}/jobs$`))
    const row = page.getByRole('row', { name: new RegExp(name) })
    await expect(row).toBeVisible()
    await expect(row).toContainText('build')

    await row.getByRole('button', { name: 'Run now' }).click()
    await page.waitForURL(/jobs\/runs\/\d+/)
    // This job runs on the shared main checkout, whose database has no seeds: it fails, and the page says why
    await expect(page.getByRole('button', { name: 'Resume from failure' })).toBeVisible({ timeout: 200_000 })
    await expect(page.getByText('What failed').first()).toBeVisible()
    await expect(page.getByText('Likely cause.').first()).toBeVisible()
    await expect(page.getByRole('link', { name: 'Log and results' }).first()).toBeVisible()
    await go(page, `/p/${pid}/jobs`)

    await row.getByRole('button', { name: 'Edit' }).click()
    await expect(page.getByRole('heading', { name: /Edit|job/i }).first()).toBeVisible()
    await page.getByPlaceholder('Optional', { exact: true }).fill('edited by the e2e suite')
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(page.getByRole('row', { name: new RegExp(name) }).first()).toBeVisible()

    await row.getByRole('button', { name: 'Edit' }).click()
    await page.getByRole('button', { name: 'Delete' }).click()
    await expect(page.getByRole('row', { name: new RegExp(name) })).toHaveCount(0)
  })

  test('a job run page shows each step, its log and a way to run again', async ({ page, pid }) => {
    await go(page, `/p/${pid}/jobs/runs/1`)
    await expect(page.getByRole('heading', { name: /Nightly production build/ }).first()).toBeVisible()
    await expect(page.getByText('success').first()).toBeVisible()
    await expect(page.getByRole('button', { name: 'Run again' })).toBeVisible()
  })

  test('developers can run jobs and create development jobs', async ({ as, pid }) => {
    const page = await as('developer')
    await go(page, `/p/${pid}/overview`)
    await viewEnvironment(page, pid, 'Production')
    await go(page, `/p/${pid}/jobs`)
    await expect(page.getByRole('row', { name: /Nightly production build/ }).first()).toBeVisible()
    await expect(page.getByRole('button', { name: 'New job', exact: true })).toBeVisible()
    await page.goto(`/p/${pid}/jobs/new`)
    await expect(page.getByRole('heading', { name: 'New job', exact: true })).toBeVisible()
  })

  test('viewers cannot run jobs', async ({ as, pid }) => {
    const page = await as('viewer')
    await go(page, `/p/${pid}/jobs`)
    await expect(page.getByRole('row', { name: /Nightly production build/ }).first()).toBeVisible()
    await expect(page.getByRole('button', { name: 'Run now' })).toHaveCount(0)
  })

  test('the Airflow export produces a DAG', async ({ page, pid }) => {
    await go(page, `/p/${pid}/jobs`)
    await page.getByRole('button', { name: 'Export to Airflow' }).click()
    await expect(page.getByText(/DAG|airflow/i).first()).toBeVisible()
  })
})

test.describe.serial('environments, job runs and deployments', () => {
  const stage = `Stage ${uid()}`
  // Staging jobs are files in the repo: the stage branch carries the same job file as main
  const job = 'Nightly production build'
  let jobRunUrl = ''

  test('admin creates a staging environment', async ({ page, pid }) => {
    await go(page, `/p/${pid}/environments`)
    await page.getByRole('button', { name: 'New environment' }).click()
    await page.getByRole('menuitem', { name: 'Staging' }).click()
    await expect(page.getByRole('heading', { name: 'New environment' })).toBeVisible()
    await field(page, 'Name').fill(stage)
    await field(page, 'Git branch').selectOption('main')
    await field(page, 'Connection (dbt target)').selectOption('stage')
    await page.getByRole('button', { name: 'Create environment' }).click()
    const row = page.getByRole('row', { name: new RegExp(stage) })
    await expect(row).toBeVisible()
    await expect(row).toContainText('stage')
    await expect(page.getByText('Approval before job runs')).toHaveCount(0) // the review is on the pull request
  })

  test('there is only one Production, and the environment form rejects a missing branch', async ({ page, pid }) => {
    await go(page, `/p/${pid}/environments`)
    await page.getByRole('button', { name: 'New environment' }).click()
    // a project has exactly one Production: it is not offered again
    await expect(page.getByRole('menuitem', { name: 'Production', exact: true })).toHaveCount(0)
    await page.getByRole('menuitem', { name: /^Pre-production/ }).click()
    await field(page, 'Name').fill(`NoBranch ${uid()}`)
    await field(page, 'Git branch').selectOption('')
    await page.getByRole('button', { name: 'Create environment' }).click()
    await expect(page.getByText(/Choose the git branch/)).toBeVisible()
  })

  test('the environment gets its jobs from the files on its branch', async ({ page, pid }) => {
    await go(page, `/p/${pid}/jobs`)
    const envs = await api<any[]>(page, 'GET', `/api/projects/${pid}/environments`)
    const env = envs.body.find((e) => e.name === stage)
    const sync = await api(page, 'POST', `/api/projects/${pid}/environments/${env.id}/jobs/sync`)
    expect(sync.status).toBe(200)
    // and the app refuses to make one by hand there
    const made = await api(page, 'POST', `/api/projects/${pid}/jobs`, { name: `by hand ${uid()}`, environment_id: env.id, schedule: null, steps: [{ command: 'build' }] })
    expect(made.status).toBe(409)
    await viewEnvironment(page, pid, stage)
    await go(page, `/p/${pid}/jobs`)
    await expect(page.getByRole('row', { name: new RegExp(job) }).first()).toBeVisible()
  })

  test('a developer starts it in staging and it runs straight away', async ({ as, pid }) => {
    test.setTimeout(240_000)
    const page = await as('developer')
    await go(page, `/p/${pid}/overview`)
    await viewEnvironment(page, pid, stage)
    await go(page, `/p/${pid}/jobs`)
    await page.getByRole('row', { name: new RegExp(job) }).getByRole('button', { name: 'Run now' }).click()
    await page.waitForURL(/jobs\/runs\/\d+/)
    jobRunUrl = new URL(page.url()).pathname
    await expect(page.getByText('needs approval')).toHaveCount(0)
    const status = await waitForJobRun(page, jobRunUrl.split('/').pop()!)
    expect(['success', 'error']).toContain(status) // it ran; staging's own database is empty, so it may fail
  })

  test('the run shows up in the history with its commit and who started it', async ({ page, pid }) => {
    await go(page, `/p/${pid}/deployments`)
    await page.getByRole('checkbox', { name: 'Code changes only' }).click()
    await expect(page.getByRole('checkbox', { name: 'Code changes only' })).not.toBeChecked()
    const card = page.locator('.deploy', { hasText: stage }).filter({ hasText: 'started by dev1' }).first()
    await expect(card).toBeVisible()
    await expect(card).toContainText(/[0-9a-f]{8}/)
  })

  test('the Deploy page shows each environment and browses its read-only view', async ({ page, pid }) => {
    await go(page, `/p/${pid}/deploy`)
    await expect(page.getByRole('heading', { name: 'Your work' })).toBeVisible()
    await expect(page.getByRole('heading', { name: stage })).toBeVisible()
    await page.getByRole('button', { name: /^Browse Production/ }).first().click()
    await expect(page.locator('#env-picker')).not.toHaveValue('dev')
    await go(page, `/p/${pid}/catalog`)
    await expect(page.getByRole('button', { name: /^models \d+/ })).toBeVisible()
    await viewEnvironment(page, pid, '')
  })

  test('an environment goes with the jobs its files define', async ({ page, pid }) => {
    await go(page, `/p/${pid}/environments`)
    await page.getByRole('row', { name: new RegExp(stage) }).getByRole('button', { name: 'Delete' }).click()
    await expect(page.getByRole('row', { name: new RegExp(stage) })).toHaveCount(0)
    const jobs = (await api<any[]>(page, 'GET', `/api/projects/${pid}/jobs`)).body
    expect(jobs.filter((j) => j.source === 'repo').length).toBe(1)  // Production's own stays
  })
})

test('the steps of a job can be filled in on a phone', async ({ page, pid }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await go(page, `/p/${pid}/jobs/new`)
  const steps = page.locator('.steps-edit')
  for (const name of ['Command', 'Select', 'Exclude']) {
    const box = await steps.getByRole('combobox', { name, exact: true }).boundingBox()
    expect(box!.width, name).toBeGreaterThan(200)
  }
  await steps.getByRole('combobox', { name: 'Select', exact: true }).fill('tag:daily')
  await steps.getByRole('checkbox', { name: 'Full refresh' }).check()
  if (process.env.SHOTS) await steps.screenshot({ path: `${process.env.SHOTS}/job-steps-phone.png` })
})
