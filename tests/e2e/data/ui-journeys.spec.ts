import AxeBuilder from '@axe-core/playwright'
import { expect, test, type Page } from '@playwright/test'
import path from 'node:path'
import process from 'node:process'

// The screens themselves, for each role, against the real API and a seeded database. Runs only
// through backend/scripts/run_e2e.py or against a throwaway server, after the other data tests.
// Passwords are typed into fields but never put into an assertion or a log.
//
// Set SCREENSHOT_DIR to also save pictures of the screens (synthetic data only).

const ADMIN = process.env.E2E_ADMIN_EMAIL!
const AINA = 'aina.demo@example.com'
const BEN = 'ben.demo@example.com'
const FARID = 'farid.demo@example.com'
const adminPassword = () => process.env.E2E_ADMIN_PASSWORD!
const demoPassword = () => process.env.E2E_DEMO_PASSWORD!

const WIDE = { width: 1440, height: 1080 }
const NARROW = { width: 390, height: 844 }

test.describe.configure({ mode: 'serial' })
test.use({ viewport: WIDE, reducedMotion: 'reduce' })

let ticketPath = ''
const errors: string[] = []

test.beforeEach(({ page }) => {
  page.on('pageerror', (error) => errors.push(error.message))
})
test.afterAll(() => expect(errors).toEqual([]))

const heading = (page: Page, name: string | RegExp) => page.getByRole('heading', { level: 1, name })
const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })
const field = (page: Page, name: string) => page.getByLabel(name, { exact: true })
const stat = (page: Page, label: string) =>
  page.locator('div.card').filter({ has: page.locator(`p:text-is("${label}")`) }).first()

async function picture(page: Page, name: string) {
  const directory = process.env.SCREENSHOT_DIR
  if (!directory) return
  await expect(page.getByText('Loading…')).toHaveCount(0)
  await page.screenshot({ path: path.join(directory, `${name}.png`) })
}

async function fits(page: Page) {
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth),
  ).toBeLessThanOrEqual(0)
}

async function accessible(page: Page) {
  const { violations } = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa', 'best-practice'])
    .analyze()
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(' ')}`)).toEqual([])
}

async function enter(page: Page, email: string, password: string) {
  await page.goto('/login')
  await field(page, 'Email address').fill(email)
  await field(page, 'Password').fill(password)
  await button(page, 'Sign in').click()
}

async function signIn(page: Page, email: string, password = demoPassword()) {
  await enter(page, email, password)
  await expect(heading(page, 'Dashboard')).toBeVisible()
}

async function signOut(page: Page) {
  await button(page, 'Sign out').click()
  await expect(heading(page, 'Sign in')).toBeVisible()
}

test('administrator: sign in, dashboard, tickets and users', async ({ page }) => {
  await page.goto('/')
  await expect(heading(page, 'Sign in')).toBeVisible()
  await picture(page, '01-sign-in')
  await accessible(page)

  await enter(page, ADMIN, 'not-the-right-password')
  await expect(page.getByRole('alert')).toHaveText('Email or password is incorrect')

  await signIn(page, ADMIN, adminPassword())
  for (const [label, count] of [['Open', '9'], ['In progress', '6'], ['Resolved', '4'], ['Closed', '5']]) {
    await expect(stat(page, label)).toContainText(count)
  }
  await expect(page.getByText('6 open tickets have no one assigned.')).toBeVisible()
  await picture(page, '02-dashboard-admin')
  await accessible(page)

  await page.getByRole('link', { name: 'Tickets', exact: true }).click()
  await expect(page.getByText('24 results')).toBeVisible()
  await picture(page, '03-tickets')
  await field(page, 'Status').selectOption('resolved')
  await expect(page.getByText('4 results')).toBeVisible()
  await expect(page).toHaveURL('/tickets?status=resolved')

  await page.getByRole('link', { name: 'Users', exact: true }).click()
  await expect(page.getByText('7 accounts')).toBeVisible()
  await picture(page, '04-users')
  await accessible(page)
  await signOut(page)
})

test('employee: raises a ticket and sees only their own', async ({ page }) => {
  await signIn(page, AINA)
  await expect(page.getByRole('link', { name: 'Users', exact: true })).toHaveCount(0)
  await page.goto('/admin/users')
  await expect(heading(page, 'You do not have access')).toBeVisible()

  await page.goto('/tickets/new')
  await field(page, 'Title').fill('Docking station drops the second screen')
  await page
    .getByRole('textbox', { name: 'Description' })
    .fill('The second screen goes black a few times an hour.\nIt started this week.')
  await page.getByRole('radio', { name: /High/ }).check()
  await picture(page, '05-new-ticket')
  await accessible(page)
  await button(page, 'Submit ticket').click()
  await expect(heading(page, /Ticket #\d+/)).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Docking station drops the second screen' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Actions' })).toHaveCount(0)
  ticketPath = new URL(page.url()).pathname

  await page.goto('/')
  await expect(stat(page, 'Open')).toBeVisible()
  await picture(page, '06-dashboard-employee')
  await signOut(page)
})

test('administrator assigns; IT support starts and resolves; administrator closes', async ({ page }) => {
  await signIn(page, ADMIN, adminPassword())
  await page.goto(ticketPath)
  await expect(button(page, 'Start work')).toBeDisabled()
  await field(page, 'Assignee').selectOption({ label: 'Farid Demo' })
  await button(page, 'Save assignee').click()
  await expect(page.getByRole('status').filter({ hasText: 'Assignee updated.' })).toBeVisible()
  await field(page, 'Assignee').selectOption({ label: 'Unassigned' })
  await expect(field(page, 'Assignee')).toHaveValue('')
  await button(page, 'Save assignee').click()
  await expect(page.getByRole('status').filter({ hasText: 'Ticket unassigned.' })).toBeVisible()
  await field(page, 'Assignee').selectOption({ label: 'Farid Demo' })
  await button(page, 'Save assignee').click()
  await expect(page.getByRole('status').filter({ hasText: 'Assignee updated.' })).toBeVisible()
  await signOut(page)

  await signIn(page, FARID)
  await page.goto(ticketPath)
  await button(page, 'Start work').click()
  await button(page, 'Confirm').click()
  await expect(page.getByRole('status').filter({ hasText: 'in progress' })).toBeVisible()
  await button(page, 'Resolve').click()
  await button(page, 'Confirm').click()
  await expect(page.getByText('Give a reason or resolution note')).toBeVisible()
  await page.getByRole('textbox', { name: 'Note' }).fill('Replaced the dock cable and updated the driver.')
  await button(page, 'Confirm').click()
  await expect(page.getByRole('status').filter({ hasText: 'resolved' })).toBeVisible()
  await picture(page, '07-ticket-support')
  await accessible(page)
  await signOut(page)

  await signIn(page, ADMIN, adminPassword())
  await page.goto(ticketPath)
  await button(page, 'Close ticket').click()
  await button(page, 'Confirm').click()
  await expect(page.getByRole('status').filter({ hasText: 'closed' })).toBeVisible()
  await signOut(page)
})

test('account life: create, forced password change, deactivate', async ({ page }) => {
  await signIn(page, ADMIN, adminPassword())
  await page.goto('/admin/users/new')
  await field(page, 'Full name').fill('Dana Demo')
  await field(page, 'Email address').fill('dana.demo@example.com')
  await button(page, 'Generate one').click()
  const temporary = await field(page, 'Temporary password').inputValue()
  await button(page, 'Create account').click()
  await expect(page.getByRole('status')).toContainText('Account created for Dana Demo')
  await page.getByRole('link', { name: 'Open account' }).click()
  await expect(page.getByRole('heading', { name: 'Dana Demo' })).toBeVisible()
  await picture(page, '08-user-detail')
  await accessible(page)
  const account = new URL(page.url()).pathname
  await signOut(page)

  const chosen = `${demoPassword()}-dana`
  await enter(page, 'dana.demo@example.com', temporary)
  await expect(heading(page, 'Change password')).toBeVisible()
  await expect(page.getByRole('navigation', { name: 'Main' })).toHaveCount(0)
  await field(page, 'Current password').fill(temporary)
  await field(page, 'New password').fill(chosen)
  await field(page, 'Repeat new password').fill(chosen)
  await button(page, 'Change password').click()
  await expect(page.getByRole('status')).toContainText('Your password was changed.')
  await page.getByRole('link', { name: 'Continue' }).click()
  await expect(heading(page, 'Dashboard')).toBeVisible()
  await signOut(page)

  await signIn(page, ADMIN, adminPassword())
  await page.goto(account)
  await button(page, 'Deactivate').click()
  await button(page, 'Confirm').click()
  await expect(page.getByRole('status').filter({ hasText: 'deactivated' })).toBeVisible()
  await expect(page.getByText('Inactive', { exact: true })).toBeVisible()
  await signOut(page)
  await enter(page, 'dana.demo@example.com', chosen)
  await expect(page.getByRole('alert')).toHaveText('Email or password is incorrect')
})

/** Another tab signs in with a plain request, which tells this one nothing. */
async function signInElsewhere(page: Page, email: string) {
  const other = await page.context().newPage()
  await other.goto('/gallery.html')
  const status = await other.evaluate(
    async ([email, password]) =>
      (
        await fetch('/api/v1/auth/login', {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify({ email, password }),
        })
      ).status,
    [email, demoPassword()] as const,
  )
  expect(status).toBe(200)
  await other.close()
}

const shownAgain = (page: Page) =>
  page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))

test('data on screen does not outlive its session', async ({ page }) => {
  await signIn(page, AINA)
  await page.goto('/tickets')
  const own = page.getByText('Docking station drops the second screen')
  await expect(own.first()).toBeVisible()

  // The same account signs in again: cleared, and read again only when asked.
  await signInElsewhere(page, AINA)
  await shownAgain(page)
  await expect(page.getByRole('heading', { name: 'Your session was renewed' })).toBeVisible()
  await expect(own).toHaveCount(0)
  await button(page, 'Load again').click()
  await expect(own.first()).toBeVisible()

  // Another account: its own fresh page, nothing of the first.
  await signInElsewhere(page, BEN)
  await shownAgain(page)
  await expect(page.getByText('Ben Demo').first()).toBeVisible()
  await expect(page.getByText('8 results')).toBeVisible()
  await expect(own).toHaveCount(0)
  await signOut(page)
})

test('narrow screens: no sideways scrolling', async ({ page }) => {
  await page.setViewportSize(NARROW)
  await page.goto('/login')
  await fits(page)
  await signIn(page, ADMIN, adminPassword())
  await expect(stat(page, 'Open')).toBeVisible()
  await fits(page)
  await picture(page, '09-dashboard-narrow')
  for (const [route, title] of [
    ['/tickets', 'Tickets'],
    [ticketPath, ticketPath.replace('/tickets/', 'Ticket #')],
    ['/admin/users', 'Users'],
    ['/change-password', 'Change password'],
  ]) {
    await page.goto(route)
    await expect(heading(page, title)).toBeVisible()
    await expect(page.getByText('Loading…')).toHaveCount(0)
    await fits(page)
  }
  await page.goto('/tickets')
  await picture(page, '10-tickets-narrow')
  await signOut(page)
})

// Each role's dashboard against what the same account can list.
for (const [who, email, visible] of [
  ['employee', AINA, ['Dashboard', 'Tickets']],
  ['IT support', FARID, ['Dashboard', 'Tickets']],
] as const) {
  test(`${who}: dashboard counts match the ticket list; administration is refused`, async ({ page }) => {
    await signIn(page, email)
    await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('link')).toHaveText([...visible])
    const shown: Record<string, number> = {}
    for (const [status, label] of [
      ['open', 'Open'],
      ['in_progress', 'In progress'],
      ['resolved', 'Resolved'],
      ['closed', 'Closed'],
    ]) {
      await expect(stat(page, label)).toBeVisible()
      shown[status] = Number(await stat(page, label).locator(':scope > p').textContent())
    }
    for (const [status, count] of Object.entries(shown)) {
      await page.goto(`/tickets?status=${status}`)
      if (count === 0) await expect(page.getByText('Nothing matches these filters')).toBeVisible()
      else await expect(page.getByText(new RegExp(`^${count} results?$`))).toBeVisible()
    }
    for (const route of ['/admin/users', '/admin/users/1']) {
      await page.goto(route)
      await expect(heading(page, 'You do not have access')).toBeVisible()
    }
    await signOut(page)
  })
}

test('IT support cannot see a ticket that is not theirs', async ({ page }) => {
  await signIn(page, FARID)
  // The first seeded ticket was never assigned.
  await page.goto('/tickets/1')
  await expect(page.getByText('Not found, or not yours to see')).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Actions' })).toHaveCount(0)
  await signOut(page)
})

test.describe('with motion', () => {
  test.use({ reducedMotion: 'no-preference' })

  test('sign-in, counters and a dismissed dialog behave on the real API', async ({ page }) => {
    await signIn(page, ADMIN, adminPassword())
    await expect(stat(page, 'Resolved').locator(':scope > p')).toHaveText('4')
    await page.goto(ticketPath)
    await button(page, 'Reopen').click()
    const dialog = page.getByRole('dialog', { name: 'Reopen' })
    await expect(dialog).toBeVisible()
    await page.waitForTimeout(400)
    await picture(page, '11-dialog')
    await accessible(page)
    await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
    await expect(button(page, 'Reopen')).toBeFocused()
    await signOut(page)
  })
})
