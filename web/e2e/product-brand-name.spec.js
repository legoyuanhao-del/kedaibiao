import { expect, test } from '@playwright/test'

async function mockPublicApi(page) {
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    if (/\.(?:js|vue|css|map)$/.test(path)) return route.continue()
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(path === '/api/me/jobs' ? { items: [] } : path === '/api/me' ? {} : { items: [] }),
    })
  })
}

test('首页在真实浏览器 DOM 中展示统一的产品名称', async ({ page }) => {
  await mockPublicApi(page)
  await page.goto('/', { waitUntil: 'domcontentloaded' })

  await expect(page).toHaveTitle('课代表')
  await expect(page.locator('header.nav .brand')).toHaveText('课代表')
  await expect(page.locator('.brand-tagline')).toHaveText('整理和解读 B 站知识视频')
  await expect(page.locator('.author-badge')).toHaveText(/^课代表(?:作者主页|帮助与支持)$/)

})

test('公开合规页使用统一产品名和同源链接', async ({ page }) => {
  await page.goto('/support.html')
  await expect(page).toHaveTitle('帮助与支持｜课代表')
  await expect(page.locator('.brand')).toHaveText('课代表')
  await expect(page.getByRole('link', { name: '隐私政策' })).toHaveAttribute('href', '/privacy.html')
  await page.getByRole('link', { name: '隐私政策' }).click()
  await expect(page).toHaveTitle('隐私政策｜课代表')
  await expect(page.locator('.brand')).toHaveText('课代表')
})
