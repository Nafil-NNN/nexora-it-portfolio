// Scripted keyboard and zoom checks. They are not a person using the application: a manual
// keyboard, zoom and screen-reader check is still needed before the screens are accepted.

import type { Page } from '@playwright/test'
import { account, expect, heading, revisit, test } from './support'

/** What has the focus, and whether it can be seen to have it. */
const focused = (page: Page) =>
  page.evaluate(() => {
    const element = document.activeElement as HTMLElement
    const style = getComputedStyle(element)
    return {
      name: element.textContent?.trim(),
      ring: style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) >= 2,
    }
  })

test('every control of the frame is reached in order, with a visible focus', async ({ page, api }) => {
  api.me(account(1, 'admin'))
  await page.goto('/')
  await expect(heading(page, 'Dashboard')).toBeVisible()
  for (const name of ['Skip to content', 'Dashboard', 'Tickets', 'Users', 'Change password', 'Sign out']) {
    await page.keyboard.press('Tab')
    expect(await focused(page)).toEqual({ name, ring: true })
  }
  await page.keyboard.press('Shift+Tab')
  expect(await focused(page)).toEqual({ name: 'Change password', ring: true })
})

test('the fenced page offers the keyboard only the way out', async ({ page, api }) => {
  api.me(account(1, 'admin'))
  await page.goto('/')
  await expect(heading(page, 'Dashboard')).toBeVisible()
  api.me('network')
  await revisit(page)
  await expect(heading(page, 'Cannot confirm who is signed in')).toBeVisible()
  const reached: (string | undefined)[] = []
  for (let press = 0; press < 5; press++) {
    await page.keyboard.press('Tab')
    reached.push(await page.evaluate(() => (document.activeElement === document.body ? undefined : document.activeElement?.textContent?.trim())))
  }
  expect([...new Set(reached.filter(Boolean))].sort()).toEqual(['Retry', 'Skip to content'])
  api.me(account(1, 'admin'))
  await page.getByRole('button', { name: 'Retry' }).focus()
  await page.keyboard.press('Enter')
  await expect(heading(page, 'Dashboard')).toBeVisible()
})

test('a dialog closes while fenced, leaves the page usable and comes back', async ({ page }) => {
  await page.goto('/gallery.html')
  const opener = page.getByRole('button', { name: 'Deactivate', exact: true })
  const dialog = page.getByRole('dialog', { name: 'Deactivate account' })
  await opener.focus()
  await page.keyboard.press('Enter')
  await expect(dialog).toBeVisible()
  const fence = (value: boolean) =>
    page.evaluate((detail) => window.dispatchEvent(new CustomEvent('gallery:fence', { detail })), value)
  await fence(true)
  await expect(dialog).toBeHidden()
  // Nothing is left modal: the page behind takes the focus again.
  await page.getByRole('button', { name: 'Check' }).focus()
  await expect(page.getByRole('button', { name: 'Check' })).toBeFocused()
  await fence(false)
  await expect(dialog).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
})

// 200% browser zoom of a 1280 x 720 window leaves 640 x 360 CSS pixels at twice the density.
test.describe('at 200% zoom', () => {
  test.use({ viewport: { width: 640, height: 360 }, deviceScaleFactor: 2 })

  test('the frame stays usable without sideways scrolling', async ({ page, api }) => {
    api.me(account(1, 'admin'))
    await page.goto('/')
    await expect(heading(page, 'Dashboard')).toBeVisible()
    for (const name of ['Dashboard', 'Tickets', 'Users']) {
      await expect(page.getByRole('link', { name })).toBeInViewport()
    }
    await expect(page.getByRole('button', { name: 'Sign out' })).toBeInViewport()
    const sideways = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
    expect(await sideways()).toBeLessThanOrEqual(0)
    api.me('network')
    await revisit(page)
    await expect(page.getByRole('button', { name: 'Retry' })).toBeInViewport()
    expect(await sideways()).toBeLessThanOrEqual(0)
  })

  test('the components and the dialog fit', async ({ page }) => {
    await page.goto('/gallery.html')
    const sideways = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
    expect(await sideways()).toBeLessThanOrEqual(0)
    await page.getByRole('button', { name: 'Deactivate', exact: true }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeInViewport()
    await expect(dialog.getByRole('button', { name: 'Cancel' })).toBeInViewport()
  })
})
