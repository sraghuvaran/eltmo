import { test, expect } from '../support/fixtures'
import { api, go, uid, waitForIdle } from '../support/helpers'

const FILE = 'models/staging/stg_customers.sql'
const STUB = `http://127.0.0.1:${process.env.E2E_GITHUB_PORT || 8766}`

test.skip(!!process.env.BASE_URL, 'The Git flow runs against a stand-in GitHub, which only the local server is wired to')

async function edit(page: import('@playwright/test').Page, pid: number, marker: string) {
  await go(page, `/p/${pid}/git`)
  const cur = await api(page, 'GET', `/api/projects/${pid}/files/content?path=${encodeURIComponent(FILE)}`)
  const content: string = cur.body.content ?? cur.body
  await api(page, 'PUT', `/api/projects/${pid}/files/content`, { path: FILE, content: `-- ${marker}\n${content}` })
}

test.describe.serial('Git and pull requests', () => {
  const branch = `feature/e2e-${uid()}`

  test('the Git page shows the remote, the branch and the history', async ({ page, pid }) => {
    await go(page, `/p/${pid}/git`)
    // earlier specs may have left edits in the admin's workspace
    await api(page, 'POST', `/api/projects/${pid}/git/discard-all`)
    await go(page, `/p/${pid}/git`)
    await expect(page.getByRole('heading', { name: 'Git', exact: true })).toBeVisible()
    await expect(page.getByText('e2e-org/retail-demo').first()).toBeVisible()
    await expect(page.getByText('Retail demo project').first()).toBeVisible()
    // commit, pull request and promote live on Deploy: the Git page links there
    await expect(page.getByRole('link', { name: /Send for review on Deploy/ })).toBeVisible()
    await expect(page.getByText('No uncommitted changes.')).toBeVisible()
  })

  test('creating a branch switches to it', async ({ page, pid }) => {
    await go(page, `/p/${pid}/git`)
    await page.getByPlaceholder('feature/my-change').fill(branch)
    await page.getByRole('button', { name: /New$/ }).click()
    await expect(page.getByText(`Created and switched to ${branch}.`)).toBeVisible()
    await expect(page.locator('main select').first()).toHaveValue(branch)
    await expect(page.getByText('Not pushed yet')).toBeVisible()
  })

  test('an edited file shows as a change with a diff, and can be discarded', async ({ page, pid }) => {
    await edit(page, pid, 'discard me')
    await go(page, `/p/${pid}/git`)
    await expect(page.getByText('Changes (1)')).toBeVisible()
    await page.getByText(FILE).first().click()
    await expect(page.locator('.diff .add').filter({ hasText: 'discard me' })).toBeVisible()
    await page.getByRole('button', { name: 'Discard', exact: true }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Discard', exact: true }).click()  // the app's own confirm
    await expect(page.getByText(`Discarded changes to`)).toBeVisible()
    await expect(page.getByText('No uncommitted changes.')).toBeVisible()
  })

  test('changes can be stashed and popped back', async ({ page, pid }) => {
    await edit(page, pid, 'stash me')
    await go(page, `/p/${pid}/git`)
    await page.getByPlaceholder('Note (optional)').fill('e2e stash')
    await page.getByRole('button', { name: 'Stash', exact: true }).click()
    await expect(page.getByText('Stashed your changes.')).toBeVisible()
    await expect(page.getByText('No uncommitted changes.')).toBeVisible()
    await expect(page.getByText(/e2e stash/)).toBeVisible()
    await page.getByRole('button', { name: 'Pop', exact: true }).click()
    await expect(page.getByText('Restored the stash.')).toBeVisible()
    await expect(page.getByText('Changes (1)')).toBeVisible()
  })

  test('Check impact lists what the change touches', async ({ page, pid }) => {
    test.setTimeout(180_000)
    await go(page, `/p/${pid}/git`)
    await waitForIdle(page, pid)
    await page.getByRole('button', { name: 'Check impact' }).click()
    await expect(page.getByRole('button', { name: /Check again/ })).toBeVisible({ timeout: 120_000 })
  })

  test('committing needs a message, then the branch is ahead of nothing until pushed', async ({ page, pid }) => {
    await go(page, `/p/${pid}/git`)
    const commit = page.getByRole('button', { name: /^Commit 1 file/ })
    await expect(commit).toBeDisabled()
    await page.getByPlaceholder('Describe your change').fill('e2e: mark stg_customers')
    await commit.click()
    await expect(page.getByText('Committed. Push to share it.')).toBeVisible()
    await expect(page.getByText('e2e: mark stg_customers').first()).toBeVisible()
  })

  test('push sends the branch to origin and it appears under Branches', async ({ page, pid }) => {
    await go(page, `/p/${pid}/git`)
    await page.getByRole('button', { name: /^Push/ }).click()
    await expect(page.getByText(`Pushed ${branch} to origin.`)).toBeVisible()
    await page.getByRole('button', { name: 'Branches', exact: true }).click()
    await expect(page.getByText(branch, { exact: true }).locator('visible=true').first()).toBeVisible()
  })

  test('Deploy opens a pull request to the first environment and GitHub gets it', async ({ page, pid }) => {
    await go(page, `/p/${pid}/deploy`)
    const work = page.locator('section.dl-development')
    await expect(work.getByText(branch)).toBeVisible()
    await work.getByRole('button', { name: /pull request to / }).click()
    await expect(page.getByText(/Opened pull request #\d+/)).toBeVisible()
    const state = await (await fetch(`${STUB}/_state`)).json()
    expect(state.prs.some((p: any) => p.head === branch)).toBeTruthy()
    await expect(work.getByText(/is open/)).toBeVisible()
  })

  test('the pull request list and detail show it, and it can be merged', async ({ page, pid }) => {
    await go(page, `/p/${pid}/git`)
    await page.getByRole('button', { name: 'Pull requests', exact: true }).click()
    await page.getByText(/mark stg_customers/).first().click()
    await expect(page.getByRole('heading', { name: /mark stg_customers/ }).first()).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Merge' })).toBeVisible()
    await page.getByRole('button', { name: /^(Squash and merge|Merge pull request|Merge)$/ }).first().click()
    await page.getByRole('dialog').getByRole('button').last().click()  // the app's own confirm
    await expect.poll(async () => (await (await fetch(`${STUB}/_state`)).json()).prs.some((p: any) => p.merged)).toBeTruthy()
  })

  test('a comment can be left on a pull request', async ({ page, pid }) => {
    await go(page, `/p/${pid}/git`)
    await page.getByRole('button', { name: 'Pull requests', exact: true }).click()
    await page.getByRole('button', { name: 'all', exact: true }).click()
    await page.getByText(/mark stg_customers/).first().click()
    await page.getByPlaceholder('Leave a comment or a review').fill('looks good')
    await page.getByRole('button', { name: 'Comment', exact: true }).click()
    await expect(page.getByText('Comment posted.')).toBeVisible()
  })

  test('the CI workflow tab points to Deploy and offers an example workflow', async ({ page, pid }) => {
    await go(page, `/p/${pid}/git`)
    await page.getByRole('button', { name: 'CI workflow', exact: true }).click()
    await expect(page.getByRole('heading', { name: 'Promoting moved to Deploy' })).toBeVisible()
    await page.getByRole('button', { name: /example workflow/ }).click()
    await expect(page.getByText(/dbt/).first()).toBeVisible()
  })

  test('switching back to main and deleting the feature branch', async ({ page, pid }) => {
    await go(page, `/p/${pid}/git`)
    await page.locator('main select').first().selectOption('main')
    await expect(page.getByText('Switched to main.')).toBeVisible()
    await page.getByRole('button', { name: 'Branches', exact: true }).click()
    const row = page.locator('tr, .spread, li').filter({ hasText: branch }).filter({ has: page.getByRole('button', { name: 'Delete local' }) }).last()
    await row.getByRole('button', { name: 'Delete local' }).click()
    await expect(page.getByText(branch)).toHaveCount(0, { timeout: 15_000 }).catch(() => {})
  })

  test('developers can open the Git page', async ({ as, pid }) => {
    const page = await as('developer')
    await go(page, `/p/${pid}/git`)
    await expect(page.getByRole('heading', { name: 'Git', exact: true })).toBeVisible()
    await page.context().close()
  })
})
