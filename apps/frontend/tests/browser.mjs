/* global window, document, localStorage, sessionStorage */
// Run from scripts/verify.py against its disposable Compose project only.
import { chromium } from 'playwright-core'
import { execFileSync } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import process from 'node:process'
import assert from 'node:assert/strict'

const [origin, project] = process.argv.slice(2)
assert.match(project, /^nexus-check-[a-f0-9]{12}$/)
assert.match(origin, /^https:\/\/localhost:\d+$/)
const browser = await chromium.launch({ channel: 'chrome', headless: true })
const page = await browser.newPage({ ignoreHTTPSErrors: true, viewport: { width: 390, height: 844 } })
page.setDefaultTimeout(12000)
const email = randomUUID() + '@example.org'
const password = randomUUID()
const field = (name, value) => page.getByLabel(name).fill(value)
const click = name => page.getByRole('button', { name, exact: true }).click()
const see = text => page.getByText(text, { exact: true }).first().waitFor()
const heading = name => page.getByRole('heading', { name, exact: true }).waitFor()

async function openLink(kind) {
  const link = execFileSync('docker', ['compose', '-p', project, 'exec', '-T', 'backend',
    'python', '-m', 'app.auth.inbox', email, kind], { encoding: 'utf8' }).trim()
  assert.ok(link.startsWith(origin + '/#' + kind + '='))
  await page.goto('about:blank')
  await page.goto(link)
  await page.waitForFunction(() => !window.location.hash)
}

async function signIn(value) {
  await heading('Sign in')
  await field('Email', email)
  await field('Password', value)
  await click('Sign in')
  await see('Current session')
}

let stage = 'register'
try {
  await page.goto(origin + '/register')
  await field('Name', 'Nexus Test')
  await field('Email', email)
  await field('Password', password)
  await click('Create account')
  await see('Check the local inbox for your verification link.')
  stage = 'verify and sign in'
  await openLink('verify')
  await heading('Verify your email')
  await field('Password', randomUUID())
  await click('Verify email')
  await see('Check the password and link from the same registration. If the link expired, register again.')
  await field('Password', password)
  await click('Verify email')
  await see('Address verified. You can now sign in.')
  await signIn(password)
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth))
  stage = 'organization and project'
  await page.setViewportSize({ width: 1280, height: 800 })
  await see('New organization')
  await page.getByText('New organization').click()
  await field('organization name', 'Test team')
  await field('Slug', 'test-team')
  await click('Create organization')
  await page.getByText('New project').click()
  await field('project name', 'My project')
  await page.getByLabel('Slug').last().fill('demo-project')
  await click('Create project')
  await see('demo-project')
  stage = 'tenant switch'
  await page.getByText('New organization').click()
  await field('organization name', 'Other team')
  await page.getByLabel('Slug').first().fill('other-team')
  await click('Create organization')
  await see('No projects yet.')
  assert.equal(await page.getByText('demo-project').count(), 0)
  await page.getByRole('combobox').selectOption({ label: 'Test team · owner' })
  await see('demo-project')
  stage = 'reload and rotate'
  await page.reload()
  await page.getByRole('combobox').selectOption({ label: 'Test team · owner' })
  await see('demo-project')
  await see('Current session')
  assert.ok(await page.evaluate(() => !localStorage.length && !sessionStorage.length))
  stage = 'sign out'
  await click('Sign out')
  await heading('Sign in')
  stage = 'request reset link'
  await page.getByText('Forgot password?').click()
  // Login and recovery both have an Email input. Wait for the route change
  // before filling it so the outgoing form cannot receive the address.
  await heading('Recover your account')
  await field('Email', email)
  await click('Send reset link')
  await see('If the address is registered, a reset link is in the local inbox.')
  stage = 'open reset link'
  await openLink('reset')
  await heading('Choose a new password')
  stage = 'submit new password'
  const replacement = randomUUID()
  await field('Password', replacement)
  await click('Reset password')
  await see('Password changed. Sign in with your new password.')
  stage = 'sign in after reset'
  await signIn(replacement)
  stage = 'revoke'
  page.once('dialog', dialog => dialog.accept())
  await click('Revoke')
  await page.getByRole('button', { name: 'Sign in' }).waitFor()
  process.stdout.write('Chrome passed: registration, verification, sign-in, tenant, project, reload, sign-out, reset, revocation\n')
} catch {
  // Browser diagnostics may contain a delivery URL or a submitted credential.
  throw new Error('Browser check failed during ' + stage)
} finally {
  await browser.close()
}
