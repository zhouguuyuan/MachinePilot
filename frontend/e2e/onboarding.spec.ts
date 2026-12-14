import { test, expect } from '@playwright/test'
import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'

// This test writes resources; connect to an explicit fresh isolated layout, never existing live configuration.
test.beforeAll(async ({ request }) => {
  expect(process.env.MACH_TEST_HOME).toBeTruthy()
  const settings = await (await request.get('/api/settings')).json()
  expect(settings.paths.config).toBe(process.env.MACH_TEST_HOME + '/config')
  const resources = await (await request.get('/api/resources')).json()
  expect(resources.resources).toEqual([])
})

test('Fresh-install onboarding to actual read-only execution without automatic grants or scheduling', async ({ page, request }) => {
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Start with a read-only health check' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Add read-only health resource', exact: true })).toBeDisabled()
  const screenshots = resolve(process.env.MACH_SCREENSHOT_DIR ?? '../.work/onboarding-screenshots')
  await mkdir(screenshots, { recursive: true })
  await page.screenshot({ path: resolve(screenshots, 'console-onboarding.png'), fullPage: true })
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy()
  await page.screenshot({ path: resolve(screenshots, 'console-mobile.png'), fullPage: true })
  await page.setViewportSize({ width: 1440, height: 1000 })
  await page.getByRole('button', { name: 'Enable health plugin', exact: true }).click()
  await expect(page.getByText('Health plugin enabled', { exact: true })).toBeVisible()
  expect((await (await request.get('/api/resources')).json()).resources).toEqual([])
  await page.getByRole('button', { name: 'Add read-only health resource', exact: true }).click()
  await expect(page.getByLabel('Resource ID')).toHaveValue('host')
  await expect(page.getByLabel('Name', { exact: true })).toHaveValue('Read-only host health')
  for (let i = 0; i < 3; i++) await page.getByRole('button', { name: 'Next', exact: true }).click()
  await page.getByRole('button', { name: 'Register disabled resource', exact: true }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  const resource = (await (await request.get('/api/resources')).json()).resources[0]
  expect(resource.enabled).toBe(false)
  expect(resource.schedule.owner).toBe('manual')
  expect(resource.schedule.trigger).toBe('manual')
  expect(resource.runtimes).toEqual({})
  for (const [key, value] of Object.entries(resource.permissions)) {
    expect(value, key).toEqual(key.endsWith('_paths') ? [] : false)
  }
  expect((await (await request.get('/api/activity')).json()).activity).toEqual([])
  await expect(page.getByRole('heading', { level: 1, name: 'Resources', exact: true })).toBeVisible()
  await page.getByRole('button').filter({ hasText: 'Read-only host health' }).click()
  await page.getByRole('button', { name: 'Discover', exact: true }).click()
  await expect(page.locator('.json-view')).toContainText('host-psutil')
  await page.getByRole('button', { name: 'Enable resource', exact: true }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.getByRole('button').filter({ hasText: 'Read-only host health' }).click()
  await page.getByRole('button', { name: 'Preview', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Run this plan', exact: true })).toBeEnabled()
  await page.getByRole('button', { name: 'Run this plan', exact: true }).click()
  await expect(page.getByRole('status')).toContainText('Task queued')
  await page.getByRole('button', { name: 'Close', exact: true }).last().click()
  await page.getByRole('link', { name: /^Activity$/ }).click()
  await expect(page.locator('tbody').getByText('Success', { exact: true })).toBeVisible({ timeout: 15000 })
  await page.getByRole('link', { name: /^Overview$/ }).click()
  await expect(page.getByRole('heading', { name: 'Start with a read-only health check' })).toHaveCount(0)
  expect(errors).toEqual([])
})
