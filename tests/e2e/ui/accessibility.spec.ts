// axe and reflow on every state the foundation can show. Automated checks find only some
// problems; they do not replace a manual keyboard and screen-reader check.

import AxeBuilder from '@axe-core/playwright'
import type { Page } from '@playwright/test'
import { account, expect, heading, refusal, revisit, signedOut, test, type Api } from './support'

const TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa', 'best-practice']

const STATES: [string, (page: Page, api: Api) => Promise<void>][] = [
  ['sign in', async (page, api) => {
    api.me(signedOut)
    await page.goto('/login')
    await expect(heading(page, 'Sign in')).toBeVisible()
  }],
  ['cannot reach the server', async (page, api) => {
    api.me('network')
    await page.goto('/')
    await expect(heading(page, 'Cannot reach the server')).toBeVisible()
  }],
  ['dashboard', async (page, api) => {
    api.me(account(1, 'admin'))
    await page.goto('/')
    await expect(heading(page, 'Dashboard')).toBeVisible()
  }],
  ...(
    [
      ['ticket list', '/tickets', 'Tickets', 'admin'],
      ['new ticket', '/tickets/new', 'New ticket', 'employee'],
      ['ticket detail', '/tickets/7', 'Ticket #7', 'admin'],
      ['user list', '/admin/users', 'Users', 'admin'],
      ['new user', '/admin/users/new', 'New user', 'admin'],
      ['user detail', '/admin/users/3', 'User #3', 'admin'],
    ] as const
  ).map(([name, path, title, role]): [string, (page: Page, api: Api) => Promise<void>] => [
    name,
    async (page, api) => {
      api.me(account(1, role))
      await page.goto(path)
      await expect(heading(page, title)).toBeVisible()
      await expect(page.getByText('Loading…')).toHaveCount(0)
      await page.waitForTimeout(400)
    },
  ]),
  ['change password', async (page, api) => {
    api.me(account(1, 'employee', true))
    await page.goto('/')
    await expect(heading(page, 'Change password')).toBeVisible()
  }],
  ['no access', async (page, api) => {
    api.me(account(1, 'employee'))
    await page.goto('/admin/users')
    await expect(heading(page, 'You do not have access')).toBeVisible()
  }],
  ['not found', async (page, api) => {
    api.me(account())
    await page.goto('/nowhere')
    await expect(heading(page, 'Not found')).toBeVisible()
  }],
  ['sign-out problem', async (page, api) => {
    api.me(account())
    api.on('POST /auth/logout', 'network')
    await page.goto('/')
    await page.getByRole('button', { name: 'Sign out' }).click()
    await expect(page.getByRole('alert')).toBeVisible()
  }],
  ['cannot confirm who is signed in', async (page, api) => {
    api.me(account())
    await page.goto('/tickets')
    await expect(heading(page, 'Tickets')).toBeVisible()
    api.me('network')
    await revisit(page)
    await expect(heading(page, 'Cannot confirm who is signed in')).toBeVisible()
  }],
  ['checking who is signed in', async (page, api) => {
    api.me(account())
    await page.goto('/tickets')
    await expect(heading(page, 'Tickets')).toBeVisible()
    api.hold('GET /auth/me')
    await revisit(page)
    await expect(page.getByText('Checking who is signed in…')).toBeVisible()
  }],
  ['visitor, cannot confirm', async (page, api) => {
    api.me(signedOut)
    await page.goto('/login')
    await expect(heading(page, 'Sign in')).toBeVisible()
    api.me('network')
    await revisit(page)
    await expect(heading(page, 'Cannot confirm who is signed in')).toBeVisible()
  }],
  ['visitor, checking', async (page, api) => {
    api.me(signedOut)
    await page.goto('/login')
    await expect(heading(page, 'Sign in')).toBeVisible()
    api.hold('GET /auth/me')
    await revisit(page)
    await expect(page.getByText('Checking who is signed in…')).toBeVisible()
  }],
  ['sign-out refused for a changed session', async (page, api) => {
    api.me(account())
    api.on('POST /auth/logout', refusal(409, 'SESSION_MISMATCH'))
    await page.goto('/')
    await expect(heading(page, 'Dashboard')).toBeVisible()
    await page.getByRole('button', { name: 'Sign out' }).click()
    await expect(page.getByRole('alert')).toContainText('Your session changed')
  }],
  ['gallery', async (page) => {
    await page.goto('/gallery.html')
    await expect(page.getByText('Loading…')).toBeVisible()
  }],
  ['gallery with errors', async (page) => {
    await page.goto('/gallery.html')
    await page.getByRole('button', { name: 'Check' }).click()
    await expect(page.getByText('There is a problem')).toBeVisible()
    await page.getByRole('textbox', { name: 'Note' }).fill('much too long a note')
  }],
  ['gallery with a dialog', async (page) => {
    await page.goto('/gallery.html')
    await page.getByRole('button', { name: 'Deactivate', exact: true }).click()
    await expect(page.getByRole('dialog')).toBeVisible()
  }],
]

for (const width of [1280, 320]) {
  for (const [name, show] of STATES) {
    test(`${name} at ${width} px: no axe findings, no sideways scrolling`, async ({ page, api }) => {
      await page.setViewportSize({ width, height: 700 })
      await show(page, api)
      await page.evaluate(() =>
        Promise.all(
          document
            .getAnimations()
            .filter((a) => a.effect?.getComputedTiming().endTime !== Infinity && a.playState !== 'paused')
            .map((a) => a.finished.catch(() => undefined)),
        ),
      )
      const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze()
      expect(violations.map((v) => `${v.id} (${v.impact}): ${v.nodes.map((n) => n.target).join(' ')}`)).toEqual([])
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      )
      expect(overflow).toBeLessThanOrEqual(0)
    })
  }
}
