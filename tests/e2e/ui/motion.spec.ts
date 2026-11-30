// Movement, and what it must not do: keep running when reduced motion is asked for, delay the
// keyboard, or keep anything on screen that a session change has hidden.

import type { Page } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'
import { account, expect, heading, revisit, signedOut, test } from './support'

/** Animations still moving. Finished ones do not count. */
const moving = (page: Page) =>
  page.evaluate(() => document.getAnimations().filter((a) => a.playState === 'running').length)

const sideways = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)

test.describe('with reduced motion', () => {
  test.use({ reducedMotion: 'reduce' })

  test('nothing keeps moving, and numbers are there at once', async ({ page, api }) => {
    api.me(signedOut)
    await page.goto('/login')
    await expect(heading(page, 'Sign in')).toBeVisible()
    await expect.poll(() => moving(page)).toBe(0)
    await expect(page.getByRole('button', { name: 'Pause motion' })).toBeHidden()

    api.me(account(1, 'admin'))
    await page.goto('/')
    await expect(page.getByText('in total')).toBeVisible()
    await expect.poll(() => moving(page)).toBe(0)
    await expect(page.locator('p:text-is("Open") >> xpath=../..')).toContainText('3')
  })
})

test('the sign-in background moves and can be paused by keyboard', async ({ page, api }) => {
  api.me(signedOut)
  await page.goto('/login')
  const pause = page.getByRole('button', { name: 'Pause motion' })
  await expect(pause).toHaveAttribute('aria-pressed', 'false')
  const state = () => page.locator('.orb').first().evaluate((e) => getComputedStyle(e).animationPlayState)
  expect(await state()).toBe('running')
  await pause.focus()
  await page.keyboard.press('Enter')
  await expect(pause).toHaveAttribute('aria-pressed', 'true')
  expect(await state()).toBe('paused')
})

test('every logo shown is filled by a gradient that is itself rendered', async ({ page, api }) => {
  api.me(signedOut)
  for (const width of [1280, 390]) {
    await page.setViewportSize({ width, height: 800 })
    await page.goto('/login')
    await expect(heading(page, 'Sign in')).toBeVisible()
    const broken = await page.evaluate(() =>
      [...document.querySelectorAll('rect[fill^="url("]')]
        .filter((rect) => (rect.closest('svg') as SVGElement).getBoundingClientRect().width > 0)
        .filter((rect) => {
          const id = rect.getAttribute('fill')!.slice(5, -1)
          return !rect.closest('svg')!.querySelector(`[id="${id}"]`)
        }).length,
    )
    expect(broken).toBe(0)
  }
})

test('dashboard numbers count up to the values that were read', async ({ page, api }) => {
  api.me(account(1, 'admin'))
  await page.goto('/')
  for (const [label, value] of [['Open', '3'], ['In progress', '2'], ['Resolved', '1'], ['Closed', '4']]) {
    await expect(page.locator(`p:text-is("${label}") >> xpath=../../p`)).toHaveText(value)
  }
})

test('a ticket dialog works by keyboard, closes with Escape and gives focus back', async ({ page, api }) => {
  api.me(account(1, 'admin'))
  await page.goto('/tickets/7')
  const opener = page.getByRole('button', { name: 'Cancel ticket' })
  const dialog = page.getByRole('dialog', { name: 'Cancel ticket' })
  for (const close of ['Escape', 'Keep as it is']) {
    await opener.focus()
    await page.keyboard.press('Enter')
    await expect(dialog).toBeVisible()
    if (close === 'Escape') {
      await page.waitForTimeout(400)
      const { violations } = await new AxeBuilder({ page }).analyze()
      expect(violations.map((v) => v.id)).toEqual([])
      await page.keyboard.press('Escape')
    } else {
      await dialog.getByRole('button', { name: close }).press('Enter')
    }
    await expect(dialog).toHaveCount(0)
    await expect(opener).toBeFocused()
  }
  expect(api.calls.filter((call) => call.key.startsWith('POST'))).toEqual([])
})

test('what a fence hides is hidden at once, not faded out', async ({ page, api }) => {
  api.me(account(1, 'admin'))
  await page.goto('/tickets/7')
  const title = page.getByRole('heading', { name: 'Synthetic printer fault' })
  await expect(title).toBeVisible()
  await page.getByRole('button', { name: 'Cancel ticket' }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
  api.hold('GET /auth/me')
  await revisit(page)
  await expect(page.getByText('Checking who is signed in…')).toBeVisible()
  // Read once, without waiting: nothing is still on its way out.
  expect(await page.locator('h2:text-is("Synthetic printer fault")').evaluate((e) => getComputedStyle(e).visibility)).toBe('hidden')
  expect(await page.locator('dialog[open]').count()).toBe(0)
})

// 200% browser zoom of a 1280 x 720 window.
test.describe('screens at 200% zoom', () => {
  test.use({ viewport: { width: 640, height: 360 }, deviceScaleFactor: 2 })

  test('fit without sideways scrolling and keep navigation reachable', async ({ page, api }) => {
    api.me(account(1, 'admin'))
    for (const [path, title] of [
      ['/', 'Dashboard'],
      ['/tickets', 'Tickets'],
      ['/tickets/7', 'Ticket #7'],
      ['/admin/users', 'Users'],
      ['/admin/users/new', 'New user'],
      ['/admin/users/3', 'User #3'],
      ['/change-password', 'Change password'],
    ]) {
      await page.goto(path)
      await expect(heading(page, title)).toBeVisible()
      await expect(page.getByText('Loading…')).toHaveCount(0)
      expect(await sideways(page), path).toBeLessThanOrEqual(0)
      await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible()
    }
    api.me(account(1, 'employee'))
    await page.goto('/tickets/new')
    await expect(heading(page, 'New ticket')).toBeVisible()
    expect(await sideways(page)).toBeLessThanOrEqual(0)
  })
})
