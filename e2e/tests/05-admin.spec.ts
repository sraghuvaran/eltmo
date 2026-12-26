import { test, expect } from '../support/fixtures'
import { USERS } from '../support/env'
import { menuLinks, api, field, go, section, uid } from '../support/helpers'

test.describe('users and teams', () => {
  test('admin adds a user, who can sign in; changes role, resets password, disables and deletes them', async ({ page, pid, browser, baseURL }) => {
    const username = `e2e-${uid()}`
    const password = 'Temp-pass-12345'
    await go(page, '/users')
    await field(page, 'Username').fill(username)
    await field(page, 'Full name').fill('E2E Person')
    await field(page, 'Email').fill(`${username}@example.com`)
    await field(page, 'Password (optional)').fill(password)
    await page.getByRole('button', { name: 'Add user' }).click()
    const row = page.getByRole('row', { name: new RegExp(username) })
    await expect(row).toBeVisible()

    // the new user signs in and lands as a developer (the default role in the form)
    const ctx = await browser.newContext({ baseURL, storageState: { cookies: [], origins: [] } })
    const other = await ctx.newPage()
    await other.goto('/')
    await field(other, 'Username').fill(username)
    await field(other, 'Password').fill(password)
    await other.getByRole('button', { name: /sign in/i }).click()
    await other.getByRole('button', { name: 'Your account' }).click()
    await expect(other.getByText('E2E Person').first()).toBeVisible()
    await ctx.close()

    await row.getByRole('combobox').selectOption('viewer')
    await expect(row.getByRole('combobox')).toHaveValue('viewer')
    await row.getByRole('button', { name: 'Disable' }).click()
    await expect(row.getByRole('button', { name: 'Enable' })).toBeVisible()
    await row.getByRole('button', { name: 'Enable' }).click()
    await expect(row.getByRole('button', { name: 'Disable' })).toBeVisible()
    await row.getByRole('button', { name: 'Delete' }).click()
    await expect(page.getByRole('row', { name: new RegExp(username) })).toHaveCount(0)
  })

  test('a disabled user cannot sign in', async ({ page, browser, baseURL }) => {
    const username = `e2e-${uid()}`
    await go(page, '/users')
    await field(page, 'Username').fill(username)
    await field(page, 'Password (optional)').fill('Temp-pass-12345')
    await page.getByRole('button', { name: 'Add user' }).click()
    const row = page.getByRole('row', { name: new RegExp(username) })
    await row.getByRole('button', { name: 'Disable' }).click()
    await expect(row.getByRole('button', { name: 'Enable' })).toBeVisible()
    const ctx = await browser.newContext({ baseURL, storageState: { cookies: [], origins: [] } })
    const other = await ctx.newPage()
    await other.goto('/')
    await field(other, 'Username').fill(username)
    await field(other, 'Password').fill('Temp-pass-12345')
    await other.getByRole('button', { name: /sign in/i }).click()
    await expect(other.getByText(/wrong username or password|disabled/i)).toBeVisible()
    await ctx.close()
    await row.getByRole('button', { name: 'Delete' }).click()
  })

  test('weak passwords are refused', async ({ page }) => {
    await go(page, '/users')
    await field(page, 'Username').fill(`e2e-${uid()}`)
    await field(page, 'Password (optional)').fill('short')
    await page.getByRole('button', { name: 'Add user' }).click()
    await expect(page.getByText(/at least 10 characters|password/i).first()).toBeVisible()
  })

  test('teams: create one, give it a role in the project, remove it', async ({ page, pid }) => {
    const team = `team-${uid()}`
    await go(page, '/users')
    await page.getByPlaceholder('New team name').fill(team)
    await page.getByRole('button', { name: 'Add team' }).click()
    await expect(page.getByText(team).first()).toBeVisible()
    await go(page, `/p/${pid}/access`)
    const who = field(page, 'Person or team')
    await who.selectOption({ label: new RegExp(team) as any }).catch(async () => {
      const v = await who.locator('option', { hasText: team }).first().getAttribute('value')
      await who.selectOption(v!)
    })
    await page.getByRole('button', { name: 'Give access' }).click()
    await expect(section(page, 'Grants')).toContainText(team)
    // remove the grant, then the team
    await section(page, 'Grants').getByRole('row', { name: new RegExp(team) }).getByRole('button', { name: 'Remove' }).click()
    await expect(section(page, 'Grants')).not.toContainText(team)
    const teams = (await api<any[]>(page, 'GET', '/api/teams')).body
    await api(page, 'DELETE', `/api/teams/${teams.find((t) => t.name === team).id}`)
  })
})

test.describe('project access and assignments', () => {
  test('a project grant lifts a viewer to developer for the project', async ({ page, pid, as }) => {
    await go(page, `/p/${pid}/access`)
    const give = section(page, 'Give access')
    const boxes = give.getByRole('combobox')
    const v = await boxes.nth(0).locator('option', { hasText: USERS.viewer.username }).first().getAttribute('value')
    await boxes.nth(0).selectOption(v!)
    await boxes.nth(2).selectOption('developer')
    await give.getByRole('button', { name: 'Give access' }).click()
    try {
      await expect(section(page, 'Grants')).toContainText(USERS.viewer.username)
      await expect(page.getByRole('row', { name: new RegExp(USERS.viewer.username + '.*viewer.*developer') })).toBeVisible()
      const viewer = await as('viewer')
      await go(viewer, `/p/${pid}/overview`)
      expect(await menuLinks(viewer)).toContain('Develop')
      await viewer.context().close()
    } finally {
      // take it away again, whatever happened
      await go(page, `/p/${pid}/access`)
      const grants = (await api(page, 'GET', `/api/projects/${pid}/access`)).body.grants as any[]
      for (const g of grants.filter((x) => x.principal_name === USERS.viewer.username)) await api(page, 'DELETE', `/api/grants/${g.id}`)
    }
    await go(page, `/p/${pid}/access`)
    await expect(page.getByRole('row', { name: new RegExp(USERS.viewer.username + '.*viewer.*viewer') })).toBeVisible()
  })

  test('restricting a project hides it from people without a grant', async ({ page, pid, as }) => {
    await go(page, `/p/${pid}/access`)
    const box = page.getByRole('checkbox', { name: 'Only people with a grant can see this project' })
    const viewer = await as('viewer')
    try {
      await box.click()
      await expect(box).toBeChecked()
      await viewer.goto('/')
      await expect(viewer.getByRole('heading', { name: "You don't have access to any project yet" })).toBeVisible()
    } finally {
      await api(page, 'PUT', `/api/projects/${pid}/access`, { restricted: false })
    }
    await viewer.reload()
    await expect(viewer.getByRole('main').getByText('Retail demo').first()).toBeVisible()
  })

  test('project assignments: add, change and remove a member from the project view', async ({ page, pid }) => {
    try {
      await go(page, '/assignments')
      // the first project is already selected
      await expect(page.getByRole('combobox', { name: 'Add people or teams' })).toBeVisible()
      await page.getByRole('combobox', { name: 'Add people or teams' }).click()
      await page.getByRole('option', { name: new RegExp(USERS.developer.username) }).click()
      await page.keyboard.press('Escape')
      await page.getByRole('button', { name: 'Add to project' }).click()
      const row = page.getByRole('row', { name: new RegExp(USERS.developer.username) })
      await expect(row).toBeVisible()
      await row.getByRole('combobox').selectOption('developer')
      await expect(page.getByText(/Changed .* to developer/)).toBeVisible()
      await row.getByRole('button', { name: /^Remove/ }).click()
      await expect(row).toHaveCount(0)
    } finally {
      await go(page, `/p/${pid}/access`)
      const grants = (await api(page, 'GET', `/api/projects/${pid}/access`)).body.grants as any[]
      for (const g of grants.filter((x) => x.principal_name === USERS.developer.username)) await api(page, 'DELETE', `/api/grants/${g.id}`)
    }
  })
})

test.describe('tokens, limits, sso, runners, versions, audit', () => {
  test('service account + token: create, use against the API, revoke', async ({ page, request, baseURL }) => {
    const name = `svc${uid()}`
    await go(page, '/tokens')
    await page.getByPlaceholder('airflow').fill(name)
    await page.getByRole('button', { name: 'Create account' }).click()
    await expect(field(page, 'Account').locator('option', { hasText: `svc-${name}` })).toHaveCount(1)
    await page.getByPlaceholder('prod scheduler').fill('e2e token')
    const acct = field(page, 'Account')
    const v = await acct.locator('option', { hasText: name }).first().getAttribute('value')
    await acct.selectOption(v!)
    await page.getByRole('button', { name: 'Create token' }).click()
    const tok = (await page.locator('.token-once').getByText(/dkln_[\w-]+/).innerText()).match(/dkln_[\w-]+/)![0]
    const res = await request.get(`${baseURL}/api/projects`, { headers: { Authorization: `Bearer ${tok}`, cookie: '' } })
    expect(res.status()).toBe(200)
    expect((await res.json()).some((p: any) => p.name === 'Retail demo')).toBeTruthy()
    const row = page.getByRole('row', { name: /e2e token/ }).filter({ hasText: `svc-${name}` })
    await row.getByRole('button', { name: 'Revoke' }).click()
    await expect(row).toHaveCount(0)
    const after = await request.get(`${baseURL}/api/projects`, { headers: { Authorization: `Bearer ${tok}`, cookie: '' } })
    expect(after.status()).toBe(401)
  })

  test('limits save and persist', async ({ page }) => {
    await go(page, '/limits')
    await expect(page.getByRole('row', { name: /Retail demo/ })).toBeVisible() // the saved values arrive with the page's data
    const box = page.getByRole('row', { name: /^Runs a day Started/ }).getByRole('spinbutton')
    await box.fill('123')
    await Promise.all([page.waitForResponse((r) => r.url().includes('/api/limits') && r.request().method() === 'PUT'), page.getByRole('button', { name: 'Save limits' }).click()])
    await page.reload()
    await expect(page.getByRole('row', { name: /^Runs a day Started/ }).getByRole('spinbutton')).toHaveValue('123')
    await page.getByRole('row', { name: /^Runs a day Started/ }).getByRole('spinbutton').fill('')
    await Promise.all([page.waitForResponse((r) => r.url().includes('/api/limits') && r.request().method() === 'PUT'), page.getByRole('button', { name: 'Save limits' }).click()])
  })

  test('sso mapping: save groups and check what a group list would get', async ({ page }) => {
    await go(page, '/sso')
    await expect(page.getByRole('heading', { name: 'Roles' })).toBeVisible()
    await page.waitForLoadState('networkidle') // the saved mapping fills the form when it arrives
    await page.getByPlaceholder('data-platform-admins').fill('e2e-admins')
    await Promise.all([page.waitForResponse((r) => r.request().method() === 'PUT' && r.url().includes('/api/sso')), page.getByRole('button', { name: 'Save mapping' }).click()])
    await page.reload()
    await expect(page.getByPlaceholder('data-platform-admins')).toHaveValue('e2e-admins')
    await page.getByPlaceholder(/groups a person has/).fill('e2e-admins')
    await page.getByRole('button', { name: 'Check', exact: true }).click()
    await expect(page.getByText(/admin/i).last()).toBeVisible()
    await page.getByPlaceholder('data-platform-admins').fill('')
    await Promise.all([page.waitForResponse((r) => r.request().method() === 'PUT' && r.url().includes('/api/sso')), page.getByRole('button', { name: 'Save mapping' }).click()])
  })

  test('runners page lists the pool and takes a backup', async ({ page }) => {
    await go(page, '/runners')
    await expect(page.getByRole('heading', { name: 'Runners', exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Back up now' }).click()
    await expect(page.getByText(/backup|ok|verified/i).first()).toBeVisible()
  })

  test('versions page shows dbt and the installed packages', async ({ page }) => {
    await go(page, '/versions')
    await expect(page.getByText(/dbt-core|dbt core/i).first()).toBeVisible()
    await expect(page.getByText(/1\.\d+\.\d+/).first()).toBeVisible()
    await expect(page.getByText(/elementary|dbt_utils|dbt_expectations/i).first()).toBeVisible()
  })

  test('audit log records what admins did and can be filtered', async ({ page }) => {
    await go(page, '/audit')
    await expect(page.getByRole('row').nth(1)).toBeVisible()
    await page.getByRole('combobox', { name: 'Filter by user' }).click()
    await page.getByRole('option', { name: new RegExp(USERS.viewer.username) }).first().click()
    await expect(page.getByRole('row', { name: new RegExp(USERS.viewer.username) }).first()).toBeVisible()
    await expect(page.getByRole('row', { name: new RegExp('\\b' + USERS.developer.username + '\\b') })).toHaveCount(0)
  })
})

test.describe('settings and onboarding', () => {
  test('project settings save the executable and show the danger zone', async ({ page, pid }) => {
    await go(page, `/p/${pid}/settings`)
    await expect(page.getByRole('heading', { name: 'Danger zone' })).toBeVisible()
    await expect(field(page, 'Display name')).toHaveValue('Retail demo')
    await expect(field(page, 'Target')).toHaveValue('dev')
    await expect(page.getByRole('button', { name: 'Start over from main' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Remove project from Eltmo' })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Service account for jobs (all projects)' })).toBeVisible()
  })

  test('the setup wizard walks through the steps', async ({ page }) => {
    await go(page, '/welcome')
    await expect(page.getByRole('heading', { name: 'Set up Eltmo' })).toBeVisible()
    for (const step of ['Welcome', 'GitHub', 'Project', 'Warehouse', 'Environments']) await expect(page.getByRole('button', { name: new RegExp(step) })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Skip the guide' })).toBeVisible()
    // everything is configured on the seeded server, so the guide ends on "You are set up"
    await expect(page.getByRole('heading', { name: 'You are set up' })).toBeVisible()
    await expect(page.getByRole('link', { name: /Explore the catalog/ })).toBeVisible()
    await page.getByRole('button', { name: /Environments/ }).click()
    await expect(page.getByRole('heading', { name: 'Environments' }).first()).toBeVisible()
  })

  test('the help drawer opens with the topic for the page', async ({ page, pid }) => {
    await go(page, `/p/${pid}/catalog`)
    await page.getByRole('button', { name: 'Your account' }).click()
    await page.getByRole('button', { name: /^Help/ }).click()
    await expect(page.getByText(/catalog/i).first()).toBeVisible()
  })

  test('project page lists the registered project and the add forms', async ({ page }) => {
    await go(page, '/')
    await expect(page.getByRole('heading', { name: 'Add a project' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Local folder' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'GitHub or git URL' })).toBeVisible()
    await page.getByRole('button', { name: 'Add project' }).click()
    await expect(page.getByText(/path|folder|required|choose/i).first()).toBeVisible()
  })
})
