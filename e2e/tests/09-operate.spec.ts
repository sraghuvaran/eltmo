import { test, expect } from '../support/fixtures'
import { api, go, uid, viewEnvironment } from '../support/helpers'

const h = (page: import('@playwright/test').Page, name: string | RegExp) => page.getByRole('heading', { name })
const tab = (page: import('@playwright/test').Page, name: string | RegExp) => page.getByRole('button', { name }).first()

test.describe('Connections', () => {
  test('lists the profile targets and the profile dbt uses', async ({ page, pid }) => {
    await go(page, `/p/${pid}/connections`)
    await expect(h(page, 'Connections')).toBeVisible()
    for (const t of ['dev', 'stage', 'prod']) await expect(page.getByText(t, { exact: true }).first()).toBeVisible()
    await expect(page.getByText(/Profile used by dbt/i).first()).toBeVisible()
  })

  test('a connection can be tested', async ({ page, pid }) => {
    await go(page, `/p/${pid}/connections`)
    await page.getByRole('button', { name: 'Test', exact: true }).first().click()
    await expect(page.getByText(/connected|works|ok|success/i).first()).toBeVisible({ timeout: 60_000 })
  })

  test('the new-target form opens for each warehouse type and can be cancelled', async ({ page, pid }) => {
    await go(page, `/p/${pid}/connections`)
    await page.getByRole('button', { name: 'New connection' }).click()
    await page.getByRole('menuitem').first().click()
    await expect(page.getByLabel('Target name').or(page.getByText('Target name'))).toBeVisible()
    await page.getByRole('button', { name: 'Cancel' }).click()
    await expect(page.getByRole('button', { name: 'Save connection' })).toHaveCount(0)
  })
})

test.describe('Monitor and data quality', () => {
  test('Monitor > Issues lists what is failing and can be acknowledged', async ({ page, pid }) => {
    await go(page, `/p/${pid}/monitor`)
    await expect(h(page, 'Issues')).toBeVisible()
    await expect(page.getByPlaceholder('Search model, owner, person')).toBeVisible()
    const ack = page.getByRole('button', { name: 'Acknowledge' }).first()
    if (await ack.count()) {
      await ack.click()
      await expect(page.getByRole('button', { name: 'Reopen' }).first()).toBeVisible()
      await page.getByRole('button', { name: 'Reopen' }).first().click()
    } else {
      await expect(page.getByText(/no open issues|nothing/i).first()).toBeVisible()
    }
    await page.getByRole('button', { name: 'Refresh' }).click()
  })

  test('Data quality shows profiling, scores and test failures', async ({ page, pid }) => {
    await go(page, `/p/${pid}/data-quality`)
    await expect(h(page, 'Data quality')).toBeVisible()
    await tab(page, 'Scores').click()
    await tab(page, /Tests and failures/).click()
    await expect(page.locator('main table, main .panel').first()).toBeVisible()
    await tab(page, 'Profiling').click()
    await expect(page.locator('main')).toContainText(/profil/i)
  })

  test('Health and cost ranks models and explains the cost', async ({ page, pid }) => {
    await go(page, `/p/${pid}/overview`)
    await viewEnvironment(page, pid, 'Production')
    await go(page, `/p/${pid}/health`)
    await expect(h(page, 'Health and cost')).toBeVisible()
    await page.getByRole('button', { name: 'Data health', exact: true }).click()
    await expect(page.getByRole('button', { name: /Healthy in Production/ })).toBeVisible()
    for (const t of ['Scorecards', 'Performance advisor', 'Cost']) {
      await page.getByRole('button', { name: t, exact: true }).click()
      await expect(page.locator('main table, main .panel').first()).toBeVisible()
    }
    await page.getByRole('button', { name: 'Cost', exact: true }).click()
    await expect(page.getByText('How cost is worked out')).toBeVisible()
  })

  test('Observability shows pipeline runs and the Elementary tab', async ({ page, pid }) => {
    await go(page, `/p/${pid}/observability`)
    await expect(h(page, 'Observability')).toBeVisible()
    await expect(page.getByText(/Runs per day/)).toBeVisible()
    await tab(page, /Data quality \(Elementary\)/).click()
    await expect(page.getByRole('button', { name: 'Set up Elementary' }).or(page.getByText(/Anomalies and schema changes/))).toBeVisible()
  })

  test('Code quality lists the SQLFluff rules', async ({ page, pid }) => {
    await go(page, `/p/${pid}/quality`)
    await expect(h(page, 'Code quality')).toBeVisible()
    await expect(page.getByText(/SQL style \(SQLFluff\)/)).toBeVisible()
  })
})

test.describe('Alerts and SLAs', () => {
  test('a channel and an SLA can be added and deleted', async ({ page, pid }) => {
    const name = `e2e-chan-${uid()}`
    await go(page, `/p/${pid}/alerts`)
    await expect(h(page, 'Alerts and SLAs')).toBeVisible()
    await page.getByRole('button', { name: 'Add channel' }).click()
    await page.getByPlaceholder('Data on-call').fill(name)
    await page.getByPlaceholder('https://hooks.slack.com/services/…').fill('https://hooks.slack.com/services/T000/B000/e2e')
    await page.getByRole('button', { name: 'Add channel' }).last().click()
    await expect(page.locator('tbody tr', { hasText: name })).toBeVisible()
    await page.getByRole('button', { name: 'Add SLA' }).click()
    await expect(page.getByText('Watch', { exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Cancel' }).click()
    const row = page.locator('main').getByText(name).first().locator('xpath=ancestor::*[self::div or self::tr][.//button[normalize-space()="Delete"]][1]')
    await row.getByRole('button', { name: 'Delete' }).first().click()
    await expect(page.getByText(name)).toHaveCount(0)
  })
})

test.describe('Governance, contracts, dashboards', () => {
  test('Governance shows owners, domains and suggested sensitive columns', async ({ page, pid }) => {
    await go(page, `/p/${pid}/governance`)
    await expect(h(page, /Governance/)).toBeVisible()
    await expect(page.getByRole('button', { name: /All models/ })).toBeVisible()
    await page.getByRole('button', { name: /Needs attention/ }).click()
    await page.getByRole('button', { name: /All models/ }).click()
    await expect(page.locator('main table tbody tr').first()).toBeVisible()
  })

  test('Data contracts page opens, filters and the editor can start a draft', async ({ page, pid }) => {
    await go(page, `/p/${pid}/contracts`)
    await expect(h(page, 'Data contracts')).toBeVisible()
    await tab(page, /Not covered yet/).click()
    await tab(page, 'Settings').click()
    await tab(page, 'Contracts').click()
    await page.getByRole('button', { name: 'New contract' }).click()
    await page.locator('main select').first().selectOption({ label: 'dim_customers (model)' })
    await page.getByRole('button', { name: 'Draft contract' }).click()
    await expect(page.getByLabel('What the data is for')).toBeVisible()
    await page.getByRole('button', { name: 'YAML', exact: true }).click()
    await expect(page.locator('textarea.mono')).toContainText('dim_customers')
    await page.getByRole('button', { name: 'Validate' }).click()
    await expect(page.getByRole('button', { name: 'Save contract' })).toBeVisible()
    await page.getByRole('button', { name: 'Close' }).click()
  })

  test('Dashboards lists BI connections and opens the connect form', async ({ page, pid }) => {
    await go(page, `/p/${pid}/dashboards`)
    await expect(h(page, 'Dashboards')).toBeVisible()
    await page.getByRole('button', { name: 'Connect a BI tool' }).first().click()
    await expect(page.getByRole('button', { name: 'Cancel' })).toBeVisible()
    await page.getByRole('button', { name: 'Cancel' }).click()
  })
})

test.describe('Pull request CI and packages', () => {
  test('CI page shows status, settings and the webhook', async ({ page, pid }) => {
    await go(page, `/p/${pid}/ci`)
    await expect(h(page, 'Pull request CI')).toBeVisible()
    await expect(h(page, 'Run CI now')).toBeVisible()
    await expect(page.getByText('e2e-org/retail-demo')).toBeVisible()
    await expect(page.getByRole('combobox', { name: 'Branch or pull request' })).toBeVisible()
  })

  test('Packages lists the installed dbt packages and searches the hub', async ({ page, pid }) => {
    await go(page, `/p/${pid}/packages`)
    await expect(h(page, 'Packages')).toBeVisible()
    await expect(page.getByText(/dbt_utils|dbt-utils/).first()).toBeVisible()
    await expect(page.getByPlaceholder('Search dbt Hub, e.g. utils')).toBeVisible()
  })
})
