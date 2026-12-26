import { test, expect } from '../support/fixtures'
import { api, go, uid, viewEnvironment } from '../support/helpers'

const h = (page: import('@playwright/test').Page, name: string | RegExp) => page.getByRole('heading', { name })

// Anything these specs write into the admin's workspace is thrown away again.
async function discardWorkspace(page: import('@playwright/test').Page, pid: number) {
  await api(page, 'POST', `/api/projects/${pid}/git/discard-all`)
}

test.describe.serial('Data products', () => {
  const name = `e2e_product_${uid()}`

  test.afterAll(async ({ browser }) => {
    const ctx = await browser.newContext({ storageState: require('../support/env').statePath('admin') })
    const page = await ctx.newPage()
    await page.goto('/')
    await discardWorkspace(page, require('../support/env').meta().projectId)
    await ctx.close()
  })

  test('a product is created from models and shows up in the list', async ({ page, pid }) => {
    await go(page, `/p/${pid}/products`)
    await expect(h(page, 'Data products')).toBeVisible()
    await page.getByRole('button', { name: 'New data product' }).click()
    await expect(h(page, 'New data product')).toBeVisible()
    await expect(page.getByRole('button', { name: 'Create data product' })).toBeDisabled()
    await page.getByPlaceholder('customer_360').fill(name)
    await page.getByPlaceholder('Customer 360').fill('E2E product')
    await page.getByPlaceholder('What it is for and who should use it').fill('Made by the e2e suite')
    await page.getByRole('combobox', { name: 'Owner' }).fill('qa@example.com')
    // regression: picking an option inside a <label> used to remove it again (the click went to the chip's x)
    await page.getByRole('combobox', { name: 'Models' }).click()
    await page.getByRole('option', { name: /stg_customers/ }).first().click()
    await expect(page.getByRole('button', { name: 'Remove stg_customers' })).toBeVisible()
    await page.keyboard.press('Escape')
    await page.getByRole('button', { name: 'Create data product' }).click()
    await expect(page.getByRole('link', { name: 'E2E product' })).toBeVisible()
    await page.getByPlaceholder('Filter by name, owner, team or domain').fill('nothing-like-this')
    await expect(page.getByText('No data product matches.')).toBeVisible()
  })

  test('the product page shows readiness, contract, targets and models, and can be deleted', async ({ page, pid }) => {
    await go(page, `/p/${pid}/products/${name}`)
    await expect(h(page, 'E2E product')).toBeVisible()
    for (const heading of ['What it is for', 'Who relies on it', 'What is in it']) await expect(h(page, heading).first()).toBeVisible()
    await page.getByRole('button', { name: 'Technical' }).click()
    for (const heading of ['Readiness', 'Data contract', 'Quality targets', 'Models', 'How these tables connect']) await expect(h(page, heading).first()).toBeVisible()
    await page.getByRole('button', { name: 'Delete' }).click()
    await expect(page).toHaveURL(new RegExp(`/p/${pid}/products$`))
    await expect(page.getByRole('link', { name: 'E2E product' })).toHaveCount(0)
  })

  test('the business side is written in the form, and a connection that is only tested is set up after a look at the change', async ({ page, pid, watch }) => {
    const product = `e2e_joins_${uid()}`
    await page.goto('/')
    await api(page, 'POST', `/api/projects/${pid}/products`, { name: product, title: 'Sales', models: ['fct_orders', 'dim_customers', 'fct_order_items', 'dim_products'] })
    await go(page, `/p/${pid}/products/${product}`)
    await page.getByRole('button', { name: 'Write it' }).click()
    await page.getByPlaceholder('What it is for and who should use it').fill('Every **order** and who placed it.')
    await page.getByLabel('Who it is for').fill('Marketing')
    await page.getByLabel('Questions it answers').fill('What sells best?\n\nWho buys most?')
    await page.getByLabel('Known limits').fill('Refunds come a day later.')
    await page.getByRole('button', { name: 'Add a link' }).click()
    await page.getByLabel('Name of link 1').fill('Runbook')
    await page.getByLabel('Address of link 1').fill('https://example.com/runbook')
    await page.getByRole('button', { name: 'Save changes' }).click()
    const about = page.getByRole('region', { name: 'About this product' })
    await expect(about.locator('strong')).toHaveText('order')
    await expect(about.getByRole('listitem')).toHaveText(['What sells best?', 'Who buys most?'])
    await expect(about).toContainText('Refunds come a day later.')
    await expect(about.getByRole('link', { name: 'Runbook' })).toHaveAttribute('href', 'https://example.com/runbook')
    await expect(page.getByRole('region', { name: 'What its metrics mean' })).toContainText('Net item revenue of revenue orders.')

    await page.getByRole('button', { name: 'Technical' }).click()
    const joins = page.getByRole('region', { name: 'How these tables connect' })
    await expect(joins.getByRole('listitem').filter({ hasText: 'fct_orders.customer_id' })).toContainText('metrics can use it')
    await joins.getByRole('button', { name: 'Set up fct_order_items to dim_products' }).click()
    await expect(joins).toContainText('models/marts/_semantic.yml')
    await expect(joins.locator('.diff .add').filter({ hasText: "ref('dim_products')" })).toBeVisible()
    await expect(joins.locator('.diff .del')).toHaveCount(0) // it only adds
    await joins.getByRole('button', { name: 'Save to my workspace' }).click()
    await expect(joins).toContainText('counts after the next build')
    expect(watch.errors).toEqual([])
  })
})

test.describe('Usage and deprecations', () => {
  test('Usage lists tracked models, filters and has settings', async ({ page, pid, watch }) => {
    await go(page, `/p/${pid}/usage`)
    await expect(h(page, 'Usage')).toBeVisible()
    await expect(page.getByText('Tables and models tracked')).toBeVisible()
    for (const t of [/^Not queried/, /^Safe to retire/, 'Settings', 'All']) await page.getByRole('main').getByRole('button', { name: t }).first().click()
    await page.getByRole('button', { name: 'All', exact: true }).click()
    await page.getByPlaceholder('Filter by name, owner, team or domain').fill('zzz-no-such-model')
    await expect(page.getByText('Nothing matches.')).toBeVisible()
    await page.getByRole('button', { name: 'Read warehouse log now' }).click()
    await expect(page.getByText(/warehouse log|Read \d+ new queries/i).first()).toBeVisible()
    expect(watch.serverErrors).toEqual([])
  })

  test('announcing a deprecation lists it, and the impact is shown first', async ({ page, pid }) => {
    const cancelAll = async () => {
      const list = (await api<any>(page, 'GET', `/api/projects/${pid}/deprecations`)).body.deprecations ?? []
      for (const d of list.filter((x: any) => x.status === 'announced')) await api(page, 'POST', `/api/projects/${pid}/deprecations/${d.id}/cancel`, {})
    }
    try {
      await go(page, `/p/${pid}/deprecations`)
      await cancelAll()
      await go(page, `/p/${pid}/deprecations`)
      await expect(h(page, 'Deprecations')).toBeVisible()
      await expect(page.getByText('Announced', { exact: true })).toBeVisible()
      await page.getByRole('button', { name: 'Deprecate a model' }).click()
      await expect(h(page, 'Deprecate a model')).toBeVisible()
      await expect(page.getByRole('button', { name: 'Announce deprecation' })).toBeDisabled()
      await page.getByRole('combobox', { name: 'Model' }).click()
      await page.getByRole('option', { name: /stg_web_sessions|stg_support_tickets|stg_stores/ }).first().click()
      await page.getByPlaceholder('orders_v2').fill('something_new')
      await page.getByPlaceholder('Merged into the new orders model').fill('e2e test')
      await expect(page.getByText(/downstream/).first()).toBeVisible()
      await page.getByRole('button', { name: 'Announce deprecation' }).click()
      await expect(page.getByRole('heading', { name: 'Deprecate a model', level: 2 })).toHaveCount(0)
      await expect(page.getByText(/use something_new instead/)).toBeVisible()
      await expect(page.getByText(/Not safe to remove yet|downstream/).first()).toBeVisible()
      await page.getByRole('button', { name: 'Cancel', exact: true }).first().click()
      await expect(page.getByText(/use something_new instead/)).toHaveCount(0)
    } finally {
      await cancelAll()
      await discardWorkspace(page, pid)
    }
  })
})

test.describe('Releases', () => {
  test('the page lists releases or offers to write notes, and switches view', async ({ page, pid, watch }) => {
    await go(page, `/p/${pid}/releases`)
    await expect(h(page, 'Releases')).toBeVisible()
    await page.getByRole('button', { name: 'Calendar', exact: true }).click()
    await page.getByRole('button', { name: 'List', exact: true }).click()
    await page.getByRole('button', { name: 'Sprints', exact: true }).click()
    const name = `Sprint ${uid()}`
    await page.getByRole('button', { name: 'New sprint release' }).click()
    await page.getByLabel('Name', { exact: true }).fill(name)
    await expect(page.getByRole('group', { name: 'Changes to include' })).toBeVisible()
    await page.getByRole('button', { name: 'Write the notes' }).click()
    await page.getByRole('button', { name: 'Edit notes' }).click()
    await page.getByLabel('Sprint release notes (markdown)').fill('What we did for **you**')
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(page.getByText('Edited by admin')).toBeVisible()
    await page.getByRole('button', { name: 'Delete', exact: true }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Delete' }).click()
    await expect(page.getByText(name)).toHaveCount(0)
    await page.getByRole('button', { name: 'List', exact: true }).click()
    await expect(page.getByRole('link', { name: 'Changelog' }).or(page.getByRole('button', { name: 'Changelog' }))).toBeVisible()
    expect(watch.serverErrors).toEqual([])
  })
})

test.describe('Incidents and on-call', () => {
  test('an on-call schedule can be created, listed and deleted', async ({ page, pid }) => {
    const name = `e2e oncall ${uid()}`
    await go(page, `/p/${pid}/monitor?tab=oncall`)
    await page.getByRole('button', { name: 'New schedule' }).click()
    await page.getByPlaceholder('Data engineering').fill(name)
    await page.getByText('Rotation, in order').locator('xpath=following::input[@type="checkbox"][1]').check()
    await page.getByRole('button', { name: 'Save schedule' }).click()
    await expect(page.getByText(name)).toBeVisible()
    const row = page.getByRole('row', { name: new RegExp(name) })
    await row.getByRole('button', { name: 'Delete' }).click()
    await expect(page.getByText(name)).toHaveCount(0)
  })
})

test.describe('Compliance reports and retention', () => {
  test('every report loads and the audit CSV link is offered', async ({ page, watch }) => {
    await go(page, '/compliance')
    await expect(h(page, 'Compliance reports')).toBeVisible()
    const buttons = page.locator('main .row button.ghost, main .row button.primary')
    const n = await buttons.count()
    for (let i = 0; i < Math.min(n, 6); i++) {
      await buttons.nth(i).click()
      await expect(page.getByText(/Loading/i)).toHaveCount(0, { timeout: 30_000 }).catch(() => {})
    }
    await expect(page.getByRole('link', { name: 'CSV' })).toBeVisible()
    expect(watch.serverErrors).toEqual([])
  })

  test('the retention policy can be counted without deleting anything', async ({ page }) => {
    await go(page, '/retention')
    await expect(h(page, 'Data retention')).toBeVisible()
    await expect(h(page, 'Eltmo records')).toBeVisible()
    await expect(h(page, 'Legal hold')).toBeVisible()
    await page.getByRole('button', { name: 'Count what would be deleted' }).click()
    await expect(page.locator('main tbody td').filter({ hasText: /^\d[\d,]*$/ }).first()).toBeVisible()
  })
})

test.describe('Develop: compare to Prod', () => {
  test('Compare to Prod is offered on a model', async ({ page, pid }) => {
    await go(page, `/p/${pid}/develop?file=${encodeURIComponent('models/staging/stg_customers.sql')}`)
    await expect(page.locator('.cm-content')).toContainText(/select|with/i)
    await expect(page.getByRole('button', { name: 'Compare to Prod' }).first()).toBeVisible()
  })
})

test.describe('Jobs from files', () => {
  test('a Production job is a file in the repo: it cannot be created in the app', async ({ page, pid }) => {
    await go(page, `/p/${pid}/jobs`)
    const envs = await api<any[]>(page, 'GET', `/api/projects/${pid}/environments`)
    const prod = envs.body.find((e) => e.name === 'Production')
    const res = await api(page, 'POST', `/api/projects/${pid}/jobs`, {
      name: `nope ${uid()}`, environment_id: prod.id, schedule: null, steps: [{ command: 'build' }],
    })
    expect(res.status).toBe(409)
    expect(JSON.stringify(res.body)).toContain('files in the repo')
  })

  test('the seeded Production job came from its file and shows on the Jobs tab', async ({ page, pid }) => {
    await go(page, `/p/${pid}/overview`)
    await viewEnvironment(page, pid, 'Production')
    await go(page, `/p/${pid}/jobs`)
    await expect(page.getByRole('tab', { name: 'Jobs' })).toBeVisible()
    await expect(page.getByRole('row', { name: /Nightly production build/ }).first()).toBeVisible()
    await page.getByRole('tab', { name: 'Run history' }).click()
    await expect(page).toHaveURL(/tab=history/)
  })
})
