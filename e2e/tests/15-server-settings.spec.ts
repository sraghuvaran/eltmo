import http from 'node:http'
import type { AddressInfo } from 'node:net'
import { test, expect } from '../support/fixtures'
import { api, go } from '../support/helpers'

/** A stand-in identity provider: signs the same person in every time, if the client secret is right. */
function startIdp() {
  const server = http.createServer((req, res) => {
    const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`, url = new URL(req.url!, base)
    const json = (body: unknown, status = 200) => { res.writeHead(status, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(body)) }
    if (url.pathname.endsWith('/openid-configuration')) return json({ authorization_endpoint: `${base}/auth`, token_endpoint: `${base}/token`, userinfo_endpoint: `${base}/info` })
    if (url.pathname === '/auth') { res.writeHead(302, { Location: `${url.searchParams.get('redirect_uri')}?code=c&state=${url.searchParams.get('state')}` }); return res.end() }
    if (url.pathname === '/info') return json({ sub: 'e2e-77', preferred_username: 'mia', email: 'mia@e2e.local', email_verified: true, groups: ['eng'] })
    let body = ''
    req.on('data', (d) => (body += d)).on('end', () => (new URLSearchParams(body).get('client_secret') === 'right' ? json({ access_token: 'x' }) : json({}, 401)))
  })
  return new Promise<http.Server>((done) => server.listen(0, '127.0.0.1', () => done(server)))
}

test.describe('server settings in the app', () => {
  test.describe.configure({ mode: 'serial' })
  test.skip(!!process.env.BASE_URL, 'needs a stand-in identity provider on the same machine')
  let idp: http.Server
  test.beforeAll(async () => { idp = await startIdp() })
  test.afterAll(async ({ browser, baseURL }) => {
    const { statePath } = await import('../support/env')
    const page = await (await browser.newContext({ storageState: statePath('admin'), baseURL })).newPage()
    await page.goto('/')
    const all = (await api<any>(page, 'GET', '/api/server-settings')).body.sections
    const names = Object.values<any>(all).flatMap((s) => s.fields).filter((f) => f.source === 'app').map((f) => [f.name, null])
    expect((await api(page, 'PUT', '/api/server-settings', { values: Object.fromEntries(names) })).status).toBe(200)
    await page.context().close()
    idp.close()
  })

  test('single sign-on: set up, tested, and only then may passwords go', async ({ page, browser, baseURL }) => {
    await go(page, '/sso')
    const sso = page.getByRole('form', { name: 'Single sign-on' }), who = page.getByRole('form', { name: 'Who gets in' })
    const save = async (form: typeof sso) => { await form.getByRole('button', { name: 'Save', exact: true }).click(); await expect(form.getByText('Saved.', { exact: true })).toBeVisible() }
    await sso.getByLabel('Issuer address').fill(`http://127.0.0.1:${(idp.address() as AddressInfo).port}`)
    await sso.getByRole('button', { name: 'Check address' }).click()
    await expect(sso.getByText('The provider answered')).toBeVisible()
    await sso.getByLabel('Client ID').fill('eltmo')
    await sso.getByLabel(/Client secret/).fill('wrong')
    await sso.getByLabel('Name on the button').fill('E2E login')
    await save(sso)
    await sso.getByRole('button', { name: 'Test sign-in' }).click()
    await expect(sso.getByText(/did not work.*client secret/)).toBeVisible()
    await sso.getByLabel(/Client secret/).fill('right')
    await save(sso)
    await sso.getByRole('button', { name: 'Test sign-in' }).click()
    await expect(sso.getByText(/It works.*would get a new account as a viewer/)).toBeVisible()

    await who.getByLabel(/username and password/).uncheck()
    await who.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(who.getByText(/only be off while a test sign-in as an admin/)).toBeVisible()
    await who.getByLabel(/username and password/).check()
    await who.getByLabel('Always admins').fill('mia@e2e.local')
    await save(who)
    await sso.getByRole('button', { name: 'Test sign-in' }).click()
    await expect(sso.getByText(/It works.*as an admin/)).toBeVisible()

    const out = await browser.newContext({ storageState: { cookies: [], origins: [] }, baseURL }), visitor = await out.newPage()
    await visitor.goto('/')
    await expect(visitor.getByRole('link', { name: 'Continue with E2E login' })).toBeVisible()
    await expect(visitor.locator('input[type=password]')).toHaveCount(1)
    await who.getByLabel(/username and password/).uncheck()
    await save(who)
    await visitor.reload()
    await expect(visitor.getByRole('link', { name: 'Continue with E2E login' })).toBeVisible()
    await expect(visitor.locator('input[type=password]')).toHaveCount(0)
    await out.close()
    await who.getByLabel(/username and password/).check()
    await save(who)
  })

  test('email and limits are saved, and can be given back', async ({ page }) => {
    await go(page, '/settings')
    const mail = page.getByRole('form', { name: 'Email' })
    await expect(mail.getByRole('button', { name: 'Send' })).toBeDisabled()
    await mail.getByLabel('Mail server').fill('127.0.0.1')
    await mail.getByLabel('Port').fill('9')
    await mail.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(mail.getByText('Saved.', { exact: true })).toBeVisible()
    await mail.getByLabel(/test email/).fill('li@e2e.local')
    await mail.getByRole('button', { name: 'Send' }).click()
    await expect(mail.getByText(/Could not send email/)).toBeVisible()
    await mail.getByRole('button', { name: 'Reset' }).click()
    await expect(mail.getByLabel('Mail server')).toHaveValue('')
    await go(page, '/runners')
    const backups = page.getByRole('form', { name: 'Backup settings' })
    await backups.getByLabel('Schedule').fill('at noon')
    await backups.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(backups.getByText(/not a cron schedule/)).toBeVisible()
  })
})
