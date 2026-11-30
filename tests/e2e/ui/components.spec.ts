// The shared components, on the development-only gallery page.

import { expect, test } from './support'

test.beforeEach(async ({ page }) => {
  await page.goto('/gallery.html')
})

test('the error summary takes focus and leads to the field', async ({ page }) => {
  await page.getByRole('button', { name: 'Check' }).click()
  const summary = page.getByRole('alert').filter({ hasText: 'There is a problem' })
  await expect(summary).toBeFocused()
  await summary.getByRole('link', { name: 'Enter a title' }).click()
  const field = page.getByRole('textbox', { name: 'Title' })
  await expect(field).toBeFocused()
  await expect(field).toHaveAttribute('aria-invalid', 'true')
  await expect(field).toHaveAccessibleDescription('5–150 characters Enter a title')
})

test('a password can be shown and hidden by keyboard', async ({ page }) => {
  const field = page.getByLabel('Password', { exact: true })
  const toggle = page.getByRole('button', { name: 'Show Password' })
  await expect(field).toHaveAttribute('type', 'password')
  await toggle.focus()
  await page.keyboard.press('Space')
  await expect(field).toHaveAttribute('type', 'text')
  await expect(toggle).toHaveAttribute('aria-pressed', 'true')
  await page.keyboard.press('Space')
  await expect(field).toHaveAttribute('type', 'password')
})

test('the counter counts characters as the API does and does not cut the text', async ({ page }) => {
  const note = page.getByRole('textbox', { name: 'Note' })
  await note.fill('  a👍b  ')
  await expect(note).toHaveAccessibleDescription('3 / 10 characters')
  await note.fill('twelve chars')
  await expect(note).toHaveValue('twelve chars')
  await expect(note).toHaveAccessibleDescription('12 / 10 characters (too long)')
})

test('a dialog holds focus and returns it to its opener', async ({ page }) => {
  const opener = page.getByRole('button', { name: 'Deactivate', exact: true })
  const dialog = page.getByRole('dialog', { name: 'Deactivate account' })
  for (const close of ['Escape', 'Cancel']) {
    await opener.focus()
    await page.keyboard.press('Enter')
    await expect(dialog).toBeVisible()
    for (let press = 0; press < 4; press++) {
      // Never an element of the page behind.
      expect(await page.evaluate(() => !!document.activeElement?.closest('dialog') || document.activeElement === document.body)).toBe(true)
      await page.keyboard.press('Tab')
    }
    if (close === 'Escape') await page.keyboard.press('Escape')
    else await dialog.getByRole('button', { name: 'Cancel' }).click()
    await expect(dialog).toHaveCount(0)
    await expect(opener).toBeFocused()
  }
})

test('a busy button does nothing but stays reachable', async ({ page }) => {
  const busy = page.getByRole('button', { name: 'Saving' })
  await expect(busy).toHaveAttribute('aria-disabled', 'true')
  await busy.focus()
  await expect(busy).toBeFocused()
})

test('the loading placeholder appears after a moment', async ({ page }) => {
  await expect(page.getByText('Loading…')).toBeVisible()
})

test('the table becomes cards on a narrow screen', async ({ page }) => {
  const table = page.getByRole('table', { name: 'Example tickets' })
  const cards = page.getByRole('list', { name: 'Example tickets' })
  await page.setViewportSize({ width: 1280, height: 800 })
  await expect(table).toBeVisible()
  await expect(cards).toBeHidden()
  await page.setViewportSize({ width: 320, height: 700 })
  await expect(table).toBeHidden()
  await expect(cards).toBeVisible()
  await expect(cards.getByRole('listitem')).toHaveCount(2)
})

test('paging stops at both ends', async ({ page }) => {
  const previous = page.getByRole('button', { name: 'Previous' })
  const next = page.getByRole('button', { name: 'Next' })
  await expect(previous).toBeDisabled()
  await next.click()
  await expect(page.getByText('Page 2 of 2')).toBeVisible()
  await expect(next).toBeDisabled()
})
