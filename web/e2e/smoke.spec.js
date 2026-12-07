import { test, expect } from '@playwright/test'

test.describe('Vue /v2 Full1 smoke tests', () => {
  test('landing page renders and carousel works', async ({ page }) => {
    await page.goto('/v2/')
    await expect(page.locator('text=会生长的知识库').first()).toBeVisible()
    await expect(page.locator('text=视频分析区').first()).toBeVisible()
    await page.click('button[aria-label="下一页"]')
    await expect(page.locator('text=下载浏览器插件').first()).toBeVisible()
    await page.click('button[aria-label="下一页"]')
    await expect(page.locator('text=进入视频分析区').first()).toBeVisible()
  })

  test('navigate to library and filter UI works', async ({ page }) => {
    await page.goto('/v2/library')
    // 搜索框存在（不断言 placeholder 文案——文案会随产品调整，结构类名才是稳定契约）
    await expect(page.locator('.toolbar .search input').first()).toBeVisible()
    // 大分类存在
    await expect(page.locator('button.type-tab').first()).toBeVisible()
    // 状态筛选存在
    await expect(page.locator('.status-chip').first()).toBeVisible()
    // UP 主侧栏
    await expect(page.locator('aside.sidebar h4').first()).toHaveText('UP 主')
  })

  test('video detail page loads from first card', async ({ page }) => {
    await page.goto('/v2/library')
    const card = page.locator('.grid .card').first()
    await card.waitFor({ timeout: 10000 })
    await card.click()
    await page.waitForURL(/\/video\//, { timeout: 10000 })
    // 头部返回按钮与标题同行
    await expect(page.locator('.head-top button.back').first()).toBeVisible()
    await expect(page.locator('.head-top h1').first()).toBeVisible()
    // tab 栏
    await expect(page.locator('button.tab').filter({ hasText: '概览' }).first()).toBeVisible()
    await expect(page.locator('button.tab').filter({ hasText: '段落总结' }).first()).toBeVisible()
  })

  test('creator home loads from video detail creator link', async ({ page }) => {
    await page.goto('/v2/library')
    const card = page.locator('.grid .card').first()
    await card.waitFor({ timeout: 10000 })
    await card.click()
    await page.waitForURL(/\/video\//, { timeout: 10000 })
    const creatorLink = page.locator('.head .creator-jump').first()
    await creatorLink.click()
    await page.waitForURL(/\/creator\//, { timeout: 10000 })
    await expect(page.locator('text=UP主主页').first()).toBeVisible()
  })

  test('settings redirects anonymous to login', async ({ page }) => {
    await page.goto('/v2/settings')
    await page.waitForURL(/\/login/, { timeout: 10000 })
    await expect(page.locator('button').filter({ hasText: '登录' }).first()).toBeVisible()
  })

  test('account redirects anonymous to login', async ({ page }) => {
    await page.goto('/v2/account')
    await page.waitForURL(/\/login/, { timeout: 10000 })
    await expect(page.locator('button').filter({ hasText: '登录' }).first()).toBeVisible()
  })
})
