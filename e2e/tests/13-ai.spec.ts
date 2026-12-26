import type { Page } from '@playwright/test'
import { test, expect } from '../support/fixtures'
import { api, go } from '../support/helpers'
import { startAiStub, type AiStub } from '../support/ai-stub'

const FILE = 'models/staging/stg_customers.sql'
let stub: AiStub

test.describe('AI with the team\'s own provider', () => {
  test.describe.configure({ mode: 'serial' })
  test.skip(!!process.env.BASE_URL, 'needs the stand-in provider on the same machine')
  test.beforeAll(async () => { stub = await startAiStub(Number(process.env.E2E_AI_PORT || 8768)) })
  test.afterAll(async ({ browser, baseURL }) => {
    const { statePath } = await import('../support/env')
    const page = await (await browser.newContext({ storageState: statePath('admin'), baseURL })).newPage()
    await page.goto('/')
    await api(page, 'PUT', '/api/ai-settings', { enabled: false, provider: '', key: '', min_role: 'consumer', monthly_tokens: 0 })
    await page.context().close()
    await stub?.close()
  })
  const failed = async (page: Page, pid: number) => (await api<any[]>(page, 'GET', `/api/projects/${pid}/runs`)).body.find((r) => r.status === 'error' && r.command.includes('build')).id

  test('while it is off nobody sees a button for it', async ({ page, pid }) => {
    await go(page, `/p/${pid}/metrics`)
    await expect(page.locator('.xp-shelves')).toBeVisible()
    await expect(page.getByLabel('Ask in your own words')).toHaveCount(0)
    await go(page, `/p/${pid}/develop?file=${FILE}`)
    await expect(page.getByRole('button', { name: 'Compiled SQL' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'AI', exact: true })).toHaveCount(0)
    await go(page, `/p/${pid}/runs/${await failed(page, pid)}`)
    await expect(page.locator('.failure-box').first()).toBeVisible()
    await expect(page.getByRole('button', { name: 'Explain with AI' })).toHaveCount(0)
    expect(stub.asked).toEqual([])
  })

  test('an admin connects a provider, tests it and turns AI on', async ({ page, as, watch }) => {
    await go(page, '/ai')
    await expect(page.getByText('Off. Nothing is sent')).toBeVisible()
    await page.getByLabel('Provider').selectOption('custom')
    await page.getByLabel('Address').fill(stub.url)
    await page.getByLabel('API key').fill('wrong')
    await page.getByRole('button', { name: 'List models' }).click()
    await expect(page.getByText('did not accept the API key')).toBeVisible()
    await page.getByLabel('API key').fill('e2e-ai-key')
    await page.getByRole('button', { name: 'List models' }).click()
    await expect(page.getByText('2 models.')).toBeVisible()
    await page.getByLabel('Model', { exact: true }).fill('stand-in-large')
    await page.getByRole('button', { name: 'Test', exact: true }).click()
    await expect(page.getByText(/It answered in/)).toBeVisible()
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(page.getByText('Saved.')).toBeVisible()
    await page.getByRole('switch', { name: 'AI in Eltmo' }).check()
    await expect(page.getByText('On, with stand-in-large from')).toBeVisible()
    await page.reload()
    await expect(page.getByRole('switch', { name: 'AI in Eltmo' })).toBeChecked()
    await expect(page.getByLabel('API key')).toHaveValue('')
    const dev = await as('developer')
    await go(dev, '/ai')
    await expect(dev.getByRole('switch', { name: 'AI in Eltmo' })).toHaveCount(0)
    expect(watch.errors).toEqual([])
  })

  test('a failed run is explained, and leads to the file in Develop', async ({ page, pid, watch }) => {
    await go(page, `/p/${pid}/runs`)
    await go(page, `/p/${pid}/runs/${await failed(page, pid)}`)
    await page.getByRole('button', { name: 'Explain with AI' }).first().click()
    await expect(page.getByRole('heading', { name: 'How to fix it' })).toBeVisible()
    const box = page.locator('.ai-explain').first()
    // how it got there: closed once the answer is in, and one click away
    const how = box.getByRole('button', { name: 'How it got to this answer' })
    await expect(how).toHaveAttribute('aria-expanded', 'false')
    await how.click()
    await expect(box.locator('.ai-how-in')).toContainText('its command and errors')
    await expect(box.getByRole('log', { name: 'Its thinking' })).toContainText('Then I look for what was asked')
    await expect(box.locator('img, .ai-text a')).toHaveCount(0) // an answer cannot make the browser call an address
    const fix = box.getByRole('button', { name: /^Fix .* in Develop$/ }).first()
    const name = (await fix.innerText()).replace(/^Fix | in Develop$/g, '')
    await fix.click()
    await expect(page.locator('.ide-tab.on')).toContainText(name)
    await expect(page.getByLabel('What should the AI do with this file?')).toHaveValue(/Fix this error in this file/)
    expect(watch.errors).toEqual([])
  })

  test('a change in Develop is shown first, accepted into the editor, and not saved', async ({ page, pid, watch }) => {
    await go(page, `/p/${pid}/develop?file=${FILE}`)
    await page.getByRole('button', { name: 'AI', exact: true }).click()
    await page.getByRole('button', { name: 'Explain', exact: true }).click()
    await expect(page.locator('.ai-panel')).toContainText('gives each column a clear name')
    await page.getByLabel('What should the AI do with this file?').fill('Say what a row is')
    await page.getByRole('button', { name: 'Ask', exact: true }).click()
    await expect(page.locator('.ai-panel .diff .add')).toHaveText('+ -- one row per customer')
    await expect(page.locator('.ai-panel .diff .del')).toHaveCount(0)
    await expect(page.locator('.cm-content')).not.toContainText('-- one row per customer')
    await page.getByRole('button', { name: 'Accept the change' }).click()
    await expect(page.locator('.cm-content')).toContainText('-- one row per customer')
    await expect(page.getByRole('button', { name: 'Save', exact: true })).toBeEnabled()
    const saved = (await api<any>(page, 'GET', `/api/projects/${pid}/files/content?path=${encodeURIComponent(FILE)}`)).body.content
    expect(saved).not.toContain('-- one row per customer')
    await page.getByRole('button', { name: 'Undo', exact: true }).click()
    await expect(page.locator('.cm-content')).not.toContainText('-- one row per customer')
    // typing after asking makes the change unsafe to apply
    await page.getByLabel('What should the AI do with this file?').fill('Say what a row is')
    await page.getByRole('button', { name: 'Ask', exact: true }).click()
    await expect(page.locator('.ai-panel .diff .add')).toBeVisible()
    await page.locator('.cm-content').click()
    await page.keyboard.type(' ')
    await expect(page.getByRole('button', { name: 'Accept the change' })).toBeDisabled()
    expect(watch.errors).toEqual([])
  })

  test('the team teaches the AI: instructions, a skill of its own, and one that is ready to add', async ({ page, pid, watch }) => {
    const made = ['AGENTS.md', '.agents/skills/say-what-a-row-is/SKILL.md']
    try {
      await go(page, `/p/${pid}/develop?file=${FILE}`)
      await page.getByRole('button', { name: 'AI', exact: true }).click()
      const panel = page.locator('.ai-panel')
      await panel.getByRole('button', { name: /Instructions and skills/ }).click()
      await panel.getByRole('button', { name: 'Write them' }).click()
      await expect(page.locator('.ide-tab.on')).toContainText('AGENTS.md')
      await panel.getByRole('button', { name: 'New skill' }).click()
      await panel.getByLabel('Name').fill('Say what a row is')
      await panel.getByLabel('When should the AI use it?').fill('Use when someone asks what one row is: always')
      await panel.getByRole('button', { name: 'Create and open' }).click()
      await expect(page.locator('.ide-tab.on')).toContainText('SKILL.md')
      await expect(panel.getByRole('button', { name: /1 skill/ })).toBeVisible()
      await expect(panel.locator('.ai-problem')).toHaveCount(0)
      await panel.locator('.ai-skill', { hasText: 'adding-dbt-unit-test' }).getByRole('button', { name: 'Add' }).click()
      await expect(panel.getByRole('button', { name: /2 skills/ })).toBeVisible()
      await page.locator('.ide-tab', { hasText: 'stg_customers.sql' }).click()
      await page.getByLabel('What should the AI do with this file?').fill('Say what a row is')
      await page.getByRole('button', { name: 'Ask', exact: true }).click()
      await expect(page.getByRole('button', { name: 'Accept the change' })).toBeEnabled()
      await panel.getByRole('button', { name: 'How it got to this answer' }).click()
      await expect(panel.locator('.ai-how-in').first()).toContainText('AGENTS.md')
      await expect(panel.locator('.ai-how-in').first()).toContainText('say-what-a-row-is')
      expect(stub.asked.at(-1)!.text).toContain('Staging models only rename and cast')
      expect(watch.errors).toEqual([])
    } finally {
      const all = (await api<{ path: string; dir: boolean }[]>(page, 'GET', `/api/projects/${pid}/ide/tree`)).body.filter((f) => !f.dir && f.path.startsWith('.agents/')).map((f) => f.path)
      for (const path of new Set([...made, ...all])) await api(page, 'DELETE', `/api/projects/${pid}/files/content?path=${encodeURIComponent(path)}`)
    }
  })

  test('a question in Explore becomes metrics and fields', async ({ page, pid, as }) => {
    await go(page, `/p/${pid}/metrics`)
    await page.getByLabel('Ask in your own words').fill('how much did we sell each month?')
    await page.keyboard.press('Enter')
    await expect(page.getByRole('group', { name: 'Values', exact: true }).getByRole('button', { name: 'Revenue', exact: true })).toBeVisible()
    await expect(page.locator('.xp-table tbody tr').first()).toBeVisible({ timeout: 60_000 })
    await expect(page.locator('.xp-words')).toContainText('Revenue for each month.')
    await page.getByLabel('Ask in your own words').fill('what was the weather?')
    await page.keyboard.press('Enter')
    await expect(page.locator('.xp-words')).toContainText('None of the metrics is about the weather.')
    const viewer = await as('viewer')
    await go(viewer, `/p/${pid}/metrics`)
    await expect(viewer.getByLabel('Ask in your own words')).toBeVisible()
  })

  test('a query is written on the SQL page, not run, and can be undone', async ({ page, pid }) => {
    await go(page, `/p/${pid}/sql`)
    const before = await page.locator('.cm-content').innerText()
    await page.getByLabel('Describe the query you want').fill('customers per country')
    await page.getByRole('button', { name: 'Write', exact: true }).click()
    await expect(page.locator('.cm-content')).toContainText('group by country')
    await expect(page.getByText('Results appear here.')).toBeVisible()
    await page.getByRole('button', { name: 'Undo', exact: true }).click()
    expect(await page.locator('.cm-content').innerText()).toBe(before)
  })

  test('the ring ripples while an answer is on its way, and stands still without motion', async ({ page, pid }) => {
    await go(page, `/p/${pid}/sql`)
    const words = page.locator('.sql-words'), rings = words.locator('.ai-ripple path')
    const ask = async () => {
      let answer = () => {}
      const held = new Promise<void>((ok) => { answer = ok })
      await page.route('**/ai/sql', async (route) => { await held; await route.continue() })
      await page.getByLabel('Describe the query you want').fill('customers per country')
      await page.keyboard.press('Enter')
      await expect(rings).toHaveCount(2)
      return async () => {
        answer()
        await expect(rings).toHaveCount(0)
        await page.unrouteAll()
      }
    }
    const strength = () => rings.first().evaluate((e) => Number(getComputedStyle(e).opacity))
    await expect(rings).toHaveCount(0)
    let finish = await ask()
    const first = await strength()
    await expect.poll(async () => Math.abs((await strength()) - first)).toBeGreaterThan(.1)
    await finish()
    await page.emulateMedia({ reducedMotion: 'reduce' })
    finish = await ask()
    expect(await rings.evaluateAll((all) => all.flatMap((b) => b.getAnimations()).length)).toBe(0)
    await finish()
  })

  test('descriptions are drafted into the editor of the Catalog', async ({ page, pid }) => {
    await go(page, `/p/${pid}/catalog/model.retail_demo.dim_customers`)
    await page.getByRole('button', { name: /edit docs/i }).first().click()
    await page.getByRole('button', { name: 'Rewrite the model' }).click()
    await expect(page.locator('.md-edit textarea')).toHaveValue('One row per customer, with what they bought so far.')
    await page.getByRole('button', { name: 'Draft what is missing' }).click()
    await expect(page.getByText(/^Drafted \d+ column|Everything has a description already/)).toBeVisible()
  })

  test('a data product is drafted, reviewed, saved, and answers a question with a chart', async ({ page, pid, watch }) => {
    try {
      await go(page, `/p/${pid}/products`)
      await page.getByRole('button', { name: 'New data product' }).click()
      await page.getByLabel('What is the data product for?').fill('the weather')
      await page.getByRole('button', { name: 'Draft it' }).click()
      await expect(page.locator('.product-draft')).toContainText('No model is about the weather.')
      await page.getByPlaceholder('Customer 360').fill('My own title')
      await page.getByLabel('What is the data product for?').fill('what customers order')
      await page.getByRole('button', { name: 'Draft it' }).click()
      await expect(page.locator('.product-draft')).toContainText('Filled in below: name, description, who it is for, questions, domain, models')
      await expect(page.getByPlaceholder('Customer 360')).toHaveValue('My own title') // what somebody typed stays
      await expect(page.getByPlaceholder('What it is for and who should use it')).toHaveValue('Every order with what it brought in.')
      await expect(page.getByRole('combobox', { name: 'Owner' })).toHaveValue('')
      await page.getByRole('button', { name: 'Take out dim_customers' }).click()
      await expect(page.getByRole('button', { name: 'Remove dim_customers' })).toHaveCount(0)
      expect((await api<any>(page, 'GET', `/api/projects/${pid}/products`)).body.products.map((p: any) => p.name)).not.toContain('customer_orders')
      await page.getByRole('button', { name: 'Create data product' }).click()
      await page.getByRole('link', { name: 'My own title' }).click()

      const box = page.getByRole('region', { name: 'Ask this product' })
      await expect(box).toContainText('Average order value')
      await expect(box).not.toContainText('New sign-ups') // a metric of dim_customers, which was taken out
      await box.getByRole('button', { name: 'How much did we sell each month?' }).click() // a question from the product's file
      await expect(box.locator('.xp-plot svg')).toBeVisible({ timeout: 60_000 })
      await expect(box).toContainText('Revenue for each month.')
      const asked = stub.asked.at(-1)!.text
      expect(asked).toContain('about the data product My own title')
      expect(asked).toContain('order__sales_channel')
      expect(asked).not.toContain('customer__country_code')
      await box.getByRole('button', { name: 'Show the table' }).click()
      await expect(box.locator('.xp-table tbody tr').first()).toBeVisible()
      await box.getByLabel('Ask about this data product').fill('what was the weather?')
      await page.keyboard.press('Enter')
      await expect(box).toContainText('None of the metrics is about the weather.')
      await expect(box.locator('.xp-plot')).toHaveCount(0)
      await box.getByLabel('Ask about this data product').fill('sales by month')
      await page.keyboard.press('Enter')
      await box.getByRole('link', { name: 'Open in Explore' }).click()
      await expect(page.locator('.xp-shelves').getByRole('button', { name: 'Revenue', exact: true })).toBeVisible()
      expect(watch.errors).toEqual([])
    } finally {
      await api(page, 'DELETE', `/api/projects/${pid}/products/customer_orders`)
    }
  })

  test('models of a product without docs get a draft in the same editor as the Catalog', async ({ page, pid }) => {
    // the demo documents every model, so the page is told that one is not
    await page.goto('/')
    await api(page, 'POST', `/api/projects/${pid}/products`, { name: 'e2e_docs', models: ['dim_customers'] })
    await page.route('**/api/projects/*/products/e2e_docs', async (route) => {
      const res = await route.fetch(), body = await res.json()
      await route.fulfill({ response: res, json: { ...body, members: body.members.map((m: any) => ({ ...m, documented: false })) } })
    })
    try {
      await go(page, `/p/${pid}/products/e2e_docs?view=technical`)
      await page.getByRole('button', { name: 'Draft docs for dim_customers' }).click()
      await expect(page.getByText(/^Drafted |Everything has a description already/)).toBeVisible()
      await page.getByRole('button', { name: 'Cancel' }).click()
      await expect(page.getByRole('heading', { name: /Edit documentation/ })).toHaveCount(0)
    } finally {
      await page.unrouteAll()
      await api(page, 'DELETE', `/api/projects/${pid}/products/e2e_docs`)
    }
  })

  test('no rows of data were sent, and usage shows who asked for what', async ({ page, pid }) => {
    const all = stub.asked.map((a) => a.text).join('\n')
    expect(all).toContain('stg_customers')
    expect(all).not.toMatch(/[\w.]+@example\.(com|net|org)/)
    await go(page, '/ai')
    await expect(page.getByRole('cell', { name: 'Ask questions in Explore' })).toBeVisible()
    await go(page, `/p/${pid}/settings`)
    await page.getByRole('radio', { name: /No AI in this project/ }).check()
    await go(page, `/p/${pid}/sql`)
    await expect(page.locator('.cm-content')).toBeVisible()
    await expect(page.getByLabel('Describe the query you want')).toHaveCount(0)
    await api(page, 'PUT', `/api/projects/${pid}/ai-settings`, { mode: 'inherit' })
  })
})
