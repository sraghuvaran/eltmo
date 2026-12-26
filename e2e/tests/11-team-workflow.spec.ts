import type { Browser, Page } from '@playwright/test'
import { expect, test } from '../support/fixtures'
import { api, go, uid, viewEnvironment } from '../support/helpers'
import { REMOTE } from '../playwright.config'

/** Every object a team makes can be changed, run and removed again, by the roles that should. */

const PASSWORD = 'E2e-role-pass-1'

async function signIn(browser: Browser, baseURL: string, username: string): Promise<Page> {
  const ctx = await browser.newContext({ baseURL, storageState: undefined, viewport: { width: 1440, height: 900 } })
  const res = await ctx.request.post('/api/auth/login', { data: { username, password: PASSWORD }, headers: { 'X-Requested-With': 'eltmo' } })
  expect(res.ok()).toBeTruthy()
  const page = await ctx.newPage()
  page.on('dialog', (d) => d.accept().catch(() => {}))
  return page
}

const productionJob = async (page: Page, pid: number) => {
  const envs = (await api<any[]>(page, 'GET', `/api/projects/${pid}/environments`)).body
  const prod = envs.find((e) => e.name === 'Production')
  return (await api<any[]>(page, 'GET', `/api/projects/${pid}/jobs`)).body.find((j) => j.source === 'repo' && j.environment_ids?.includes(prod.id))
}

test.describe('team workflow', () => {
  test.skip(REMOTE, 'needs the seeded server and the stand-in GitHub')

  test('a Production job: an admin sets its secrets here, and deleting it opens a pull request', async ({ page, pid }) => {
    await go(page, '/')
    const job = await productionJob(page, pid)
    await go(page, `/p/${pid}/jobs/${job.id}`)
    await expect(page.getByRole('button', { name: 'Run now' })).toBeVisible()
    const settings = page.locator('.panel').filter({ hasText: 'Variables and alert webhook' })
    await settings.getByRole('button', { name: 'Edit' }).click()
    await settings.getByRole('button', { name: 'Variable', exact: true }).click()
    await settings.getByPlaceholder('NAME').fill('E2E_KEY')
    await settings.getByPlaceholder('value').fill('hidden-value')
    await settings.getByRole('checkbox', { name: 'secret' }).check()
    await settings.getByRole('button', { name: 'Save variables' }).click()
    await expect(settings.getByText('1 variable')).toBeVisible()
    expect((await api(page, 'GET', `/api/jobs/${job.id}`)).body.env_vars).toEqual([{ name: 'E2E_KEY', value: '********', secret: true }])
    await api(page, 'PUT', `/api/jobs/${job.id}/app-settings`, { env_vars: [] })

    await page.locator('.page-head').getByRole('button', { name: 'Delete' }).click()
    await expect(page.getByText(/Pull request #\d+ opened/)).toBeVisible()
    await expect(page.getByText(/When it is merged the job stops running/)).toBeVisible()
  })

  test('a developer can propose changes to a Production job but not run, rerun or cancel it', async ({ page, pid, as }) => {
    await go(page, '/')
    const job = await productionJob(page, pid)
    const run = (await api<any[]>(page, 'GET', `/api/projects/${pid}/job-runs?job_id=${job.id}`)).body[0]
    const dev = await as('developer')
    await go(dev, `/p/${pid}/jobs/${job.id}`)
    await expect(dev.getByRole('button', { name: 'Edit', exact: true })).toBeVisible()
    await expect(dev.getByRole('button', { name: 'Run now' })).toHaveCount(0)
    await expect(dev.getByText('Variables and alert webhook')).toHaveCount(0)
    await go(dev, `/p/${pid}/jobs/runs/${run.id}`)
    await expect(dev.getByRole('button', { name: 'All runs of this job' })).toBeVisible()
    await expect(dev.getByRole('button', { name: 'Run again' })).toHaveCount(0)
    expect((await api(dev, 'POST', `/api/job-runs/${run.id}/cancel`)).status).toBe(403)
  })

  test('a Development job is paused, resumed and deleted from its page', async ({ page, pid }) => {
    await go(page, '/')
    const dev = (await api<any[]>(page, 'GET', `/api/projects/${pid}/environments`)).body.find((e) => e.kind === 'development')
    const job = (await api(page, 'POST', `/api/projects/${pid}/jobs`, { name: `e2e gap ${uid()}`, environment_ids: [dev.id], steps: [{ command: 'parse' }] })).body
    await go(page, `/p/${pid}/jobs/${job.id}`)
    await page.getByRole('button', { name: 'Pause' }).click()
    await expect(page.locator('h1').getByText('paused')).toBeVisible()
    await page.getByRole('button', { name: 'Resume' }).click()
    await expect(page.locator('h1').getByText('paused')).toHaveCount(0)
    await page.getByRole('button', { name: 'Delete' }).click()
    await page.waitForURL(new RegExp(`/p/${pid}/jobs$`))
    expect((await api(page, 'GET', `/api/jobs/${job.id}`)).status).toBe(404)
  })

  test('a developer sends a Development job to the next environment as a pull request', async ({ page, pid, as }) => {
    await go(page, '/')
    const envs = (await api<any[]>(page, 'GET', `/api/projects/${pid}/environments`)).body
    const dev = envs.find((e) => e.kind === 'development')
    const next = envs.find((e) => e.kind !== 'development')
    const first = (await api(page, 'POST', `/api/projects/${pid}/jobs`, { name: `e2e first ${uid()}`, environment_ids: [dev.id], steps: [{ command: 'parse' }] })).body
    const job = (await api(page, 'POST', `/api/projects/${pid}/jobs`, {
      name: `e2e send ${uid()}`, environment_ids: [dev.id], schedule: '15 4 * * *', depends_on: [first.id],
      env_vars: [{ name: 'E2E_ONLY_DEV', value: 'x', secret: true }], steps: [{ command: 'build', select: '+e2e_no_such_model' }],
    })).body
    const user = await as('developer')
    try {
      await go(user, `/p/${pid}/jobs`)
      await expect(user.getByText('Jobs here are saved in Eltmo, not in your branch')).toBeVisible()
      await go(user, `/p/${pid}/jobs/${job.id}`)
      await user.getByRole('button', { name: `Send to ${next.name}` }).click()
      await expect(user.getByRole('heading', { name: `Send ${job.name} to ${next.name}` })).toBeVisible()
      const note = user.getByTestId('sent-from')
      await expect(note).toContainText('e2e_no_such_model')
      await expect(note).toContainText(`It runs after "${first.name}"`)
      await expect(note).toContainText('E2E_ONLY_DEV')
      await user.screenshot({ path: test.info().outputPath('send-form.png'), fullPage: true })
      const sent = user.waitForResponse((r) => r.url().includes('/jobs/propose'))
      await user.getByRole('button', { name: 'Open pull request' }).click()
      const out = await (await sent).json()
      expect(out.environment).toBe(next.name)
      expect(out.yaml).toContain('15 4 * * *')
      expect(out.yaml).toContain('+e2e_no_such_model')
      expect(out.yaml).not.toContain('E2E_ONLY_DEV')
      expect(out.yaml).not.toContain('run_after')
      await expect(user.getByText(/Pull request #\d+ opened/)).toBeVisible()
      // the Development job is still there as it was
      expect((await api(page, 'GET', `/api/jobs/${job.id}`)).body.environment_ids).toEqual([dev.id])
    } finally {
      await api(page, 'DELETE', `/api/jobs/${job.id}`)
      await api(page, 'DELETE', `/api/jobs/${first.id}`)
      await user.evaluate((k) => localStorage.removeItem(k), `eltmo.env.${pid}`)
    }
  })

  test('sending a job that the next environment already has changes that job', async ({ page, pid }) => {
    await go(page, '/')
    const prod = await productionJob(page, pid)
    const dev = (await api<any[]>(page, 'GET', `/api/projects/${pid}/environments`)).body.find((e) => e.kind === 'development')
    const job = (await api(page, 'POST', `/api/projects/${pid}/jobs`, { name: prod.name, environment_ids: [dev.id], schedule: '20 3 * * *', steps: [{ command: 'parse' }] })).body
    try {
      await go(page, `/p/${pid}/jobs/${job.id}`)
      await page.getByRole('button', { name: /^Send to / }).click()
      await expect(page.getByTestId('sent-from')).toContainText('already has a job with this name')
      const sent = page.waitForResponse((r) => r.url().includes('/jobs/propose'))
      await page.getByRole('button', { name: 'Open pull request' }).click()
      const out = await (await sent).json()
      expect(prod.source_file.endsWith(out.file)).toBeTruthy()
      expect(out.yaml).toContain('20 3 * * *')
    } finally {
      await api(page, 'DELETE', `/api/jobs/${job.id}`)
      await page.evaluate((k) => localStorage.removeItem(k), `eltmo.env.${pid}`)
    }
  })

  test('users and teams can be edited after they are made', async ({ page }) => {
    const name = `edit${uid()}`
    await go(page, '/')
    const user = (await api(page, 'POST', '/api/users', { username: name, role: 'viewer', password: PASSWORD })).body
    const team = (await api(page, 'POST', '/api/teams', { name: `Team ${name}` })).body
    try {
      await go(page, '/users')
      const row = page.getByRole('row').filter({ hasText: name }).first()
      await row.getByRole('button', { name: 'Edit' }).click()
      await page.getByLabel('Full name').first().fill('Edited Person')
      await page.getByRole('row').filter({ has: page.getByLabel('Full name') }).getByLabel('Email').fill(`${name}@example.com`)
      await page.getByRole('row').filter({ has: page.getByLabel('Full name') }).getByRole('button', { name: 'Save' }).click()
      await expect(page.getByText('Edited Person')).toBeVisible()
      await expect(page.getByText(`${name}@example.com`)).toBeVisible()
      await page.getByRole('row').filter({ hasText: `Team ${name}` }).getByRole('button', { name: 'Edit' }).click()
      await page.getByLabel('Team name').fill(`Renamed ${name}`)
      await page.getByRole('row').filter({ has: page.getByLabel('Team name') }).getByRole('button', { name: 'Save' }).click()
      await expect(page.getByText(`Renamed ${name}`)).toBeVisible()
    } finally {
      await api(page, 'DELETE', `/api/teams/${team.id}`)
      await api(page, 'DELETE', `/api/users/${user.id}`)
    }
  })

  test('a data steward writes and approves glossary terms, a developer cannot approve', async ({ page, pid, browser, baseURL, as }) => {
    const name = `steward${uid()}`
    const term = `Term ${name}`
    await go(page, '/')
    const user = (await api(page, 'POST', '/api/users', { username: name, role: 'steward', password: PASSWORD })).body
    const steward = await signIn(browser, baseURL!, name)
    try {
      await go(steward, `/p/${pid}/glossary`)
      await expect(steward.getByRole('button', { name: 'Import YAML' })).toHaveCount(0)
      await steward.getByRole('button', { name: 'New term' }).click()
      await expect(steward.getByRole('button', { name: 'Cancel' })).toBeVisible()
      const made = (await api(steward, 'POST', `/api/projects/${pid}/glossary`, { name: term, definition: 'Made by a steward' })).body
      const dev = await as('developer')
      await go(dev, `/p/${pid}/glossary?term=${made.id}`)
      await expect(dev.getByRole('button', { name: 'Edit', exact: true })).toBeVisible()
      await expect(dev.getByRole('button', { name: 'Approve' })).toHaveCount(0)
      await go(steward, `/p/${pid}/glossary?term=${made.id}`)
      await steward.getByRole('button', { name: 'Approve' }).click()
      await expect(steward.getByRole('button', { name: 'Approve' })).toHaveCount(0)
      await expect(steward.getByRole('button', { name: 'Delete' })).toHaveCount(0)
      await api(page, 'DELETE', `/api/glossary/${made.id}`)
    } finally {
      await steward.context().close()
      await api(page, 'DELETE', `/api/users/${user.id}`)
    }
  })

  test('a connection an environment uses says so instead of being deleted', async ({ page, pid }) => {
    await go(page, `/p/${pid}/connections`)
    await viewEnvironment(page, pid, 'Development')
    const card = page.locator('.stack > .panel').filter({ has: page.locator('b', { hasText: /^prod$/ }) })
    await card.getByRole('button', { name: 'Delete' }).click()
    await expect(page.getByText(/prod is still used by .*Production/)).toBeVisible()
    await expect(card).toBeVisible()
  })
})
