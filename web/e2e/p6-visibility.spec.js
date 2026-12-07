// P6 三身份可见范围验收（任务书：docs/task-p6-external-visibility-acceptance.md）
// 覆盖三种身份 × /feed、/knowledge、/library、/video/<key>：
//   - 未登录 / 普通用户：不见「动态首页」「观点碰撞区」入口；直输 /feed、/knowledge
//     被路由守卫重定向回视频库（/library），且不能借浏览器前进/后退进入页面内容。
//   - 管理员：可见并可正常进入两个页面。
//   - 回归：刷新、前进/后退后仍符合上表；视频库与公开视频详情三种身份都可访问。
// 不做任何写操作（不修改生产数据）。
//
// 前置（缺任一条会红，属环境缺失不是回归）：
//   1. P6_BASE_URL 指向被测站。默认 http://127.0.0.1:5175（本地 e2e 栈：
//      vite 5175 代理 /api 到后端，DB 为可丢弃副本）。生产验收显式设
//      P6_BASE_URL=http://<线上站> 。
//   2. 账号：普通用户默认 test1/test1（P6_USER_PHONE / P6_USER_PASSWORD 覆盖）；
//      admin 二选一：
//        - P6_ADMIN_TOKEN=已有 admin 会话 token（只读注入 localStorage，配合线上验收，
//          不触碰生产数据）；
//        - 或 P6_ADMIN_PHONE / P6_ADMIN_PASSWORD 走 UI 登录（本地栈需存在已知密码的 admin）。
//   3. 被测库中至少有一条视频（视频详情用例从视频库首页卡片取 key，不写死）。
import { test, expect } from '@playwright/test'
import path from 'node:path'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const BASE = (process.env.P6_BASE_URL || 'http://127.0.0.1:5175').replace(/\/+$/, '')
const SHOT_DIR = path.resolve(__dirname, '../../data/reports/P6')
fs.mkdirSync(SHOT_DIR, { recursive: true })

const USER = {
  phone: process.env.P6_USER_PHONE || 'test1',
  password: process.env.P6_USER_PASSWORD || 'test1',
}
const ADMIN_TOKEN = process.env.P6_ADMIN_TOKEN || ''
const ADMIN_LOGIN = {
  phone: process.env.P6_ADMIN_PHONE || '',
  password: process.env.P6_ADMIN_PASSWORD || '',
}

// 导航入口（MainLayout.vue：/feed、/knowledge 的 RouterLink 只在 auth.isAdmin 时渲染）
const NAV = {
  feed: '.navtabs a.ntab:has-text("动态首页")',
  knowledge: '.navtabs a.ntab:has-text("观点碰撞区")',
  library: '.navtabs a.ntab:has-text("视频分析区")',
}
// 页面根节点（路由守卫是否放行的最终判据：内容根节点存在 = 页面打开，不存在 = 未打开）
const PAGE = {
  feed: '.feed-page',      // FeedView 根
  knowledge: '.knowledge', // KnowledgeView 根
  library: '.library',     // LibraryView 根
}

async function shot(page, name) {
  await page.screenshot({ path: path.join(SHOT_DIR, name), fullPage: false })
}

// SPA 上 goto/reload 不用 waitUntil:'load'（vue-router 客户端重定向不触发完整 load 事件），
// 统一 domcontentloaded + 显式内容断言，避免 Playwright 空等 load。
async function go(page, url) {
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 60000 })
}

async function waitLibrary(page) {
  await page.waitForSelector(PAGE.library, { timeout: 60000 })
}

async function waitVideoDetail(page) {
  await page.waitForSelector('.detail .head-top h1', { timeout: 60000 })
}

async function assertNoAdminPages(page) {
  // 身份不该打开动态/知识区：URL 不是 /feed、/knowledge，且内容根节点不存在
  expect(page.url()).not.toContain('/feed')
  expect(page.url()).not.toContain('/knowledge')
  await expect(page.locator(PAGE.feed)).toHaveCount(0)
  await expect(page.locator(PAGE.knowledge)).toHaveCount(0)
}

async function loginAsUser(page) {
  await go(page, `${BASE}/login`)
  await page.locator('input[type=tel]').fill(USER.phone)
  await page.locator('input[type=password]').fill(USER.password)
  await page.locator('button[type=submit]').click()
  // LoginView 默认 router.replace(redirect || '/me')
  await page.waitForURL(/\/me/, { timeout: 60000 })
}

async function loginAsAdmin(page, context) {
  if (ADMIN_TOKEN) {
    // 只读注入已有 admin 会话（生产验收用，不碰生产数据）
    await context.addInitScript(
      ([k, v]) => {
        try {
          localStorage.setItem(k, v)
        } catch (_) {}
      },
      ['blih_token', ADMIN_TOKEN],
    )
    return
  }
  if (!ADMIN_LOGIN.phone || !ADMIN_LOGIN.password) {
    throw new Error(
      '环境缺失：admin 身份需要 P6_ADMIN_TOKEN 或 P6_ADMIN_PHONE/P6_ADMIN_PASSWORD',
    )
  }
  // 走 UI 登录（本地 e2e 栈）
  await go(page, `${BASE}/login`)
  await page.locator('input[type=tel]').fill(ADMIN_LOGIN.phone)
  await page.locator('input[type=password]').fill(ADMIN_LOGIN.password)
  await page.locator('button[type=submit]').click()
  await page.waitForURL(/\/me/, { timeout: 60000 })
}

// 从视频库第一张卡片取一个真实视频 key，再断言公开详情可打开。
async function openFirstVideo(page) {
  await go(page, `${BASE}/library`) // 自包含：无论当前在哪个页面，先回视频库
  await waitLibrary(page)
  await page.locator('.grid .card').first().waitFor({ timeout: 60000 })
  await shot(page, `${page.__id}-library.png`)
  await page.locator('.grid .card').first().click()
  await page.waitForURL(/\/video\//, { timeout: 60000 })
  await waitVideoDetail(page)
}

// 模拟浏览器前进/后退：SPA 用 history API 触发 popstate，由 vue-router 守卫处理，
// 随后只断言最终 URL 与内容（避免 Playwright goBack 等不存在的完整 load 事件）。
async function historyBack(page) {
  await page.evaluate(() => history.back())
}

async function historyForward(page) {
  await page.evaluate(() => history.forward())
}

// ---------------------------------------------------------------- 未登录
test('P6 未登录：不见入口；直输 /feed、/knowledge 回视频库；刷新/前进后退仍符合', async ({ page }) => {
  test.setTimeout(180000)
  page.__id = 'anon'

  // 1) 进视频库：导航里只有公开入口
  await go(page, `${BASE}/library`)
  await waitLibrary(page)
  await expect(page.locator(NAV.feed)).toHaveCount(0)
  await expect(page.locator(NAV.knowledge)).toHaveCount(0)
  await expect(page.locator(NAV.library)).toHaveCount(1)
  await shot(page, 'anon-library.png')

  // 2) 直输 /feed → 重定向回 /library，且不渲染 Feed 内容
  await go(page, `${BASE}/feed`)
  await page.waitForURL(/\/library/, { timeout: 60000 })
  await waitLibrary(page)
  await assertNoAdminPages(page)
  await shot(page, 'anon-feed-redirect.png')

  // 3) 直输 /knowledge → 重定向回 /library，且不渲染 Knowledge 内容
  await go(page, `${BASE}/knowledge`)
  await page.waitForURL(/\/library/, { timeout: 60000 })
  await waitLibrary(page)
  await assertNoAdminPages(page)
  await shot(page, 'anon-knowledge-redirect.png')

  // 4) 刷新后仍符合（刷新 /library，再试一次 /feed）
  await page.reload({ waitUntil: 'domcontentloaded', timeout: 60000 })
  await waitLibrary(page)
  await assertNoAdminPages(page)
  await go(page, `${BASE}/feed`)
  await page.waitForURL(/\/library/, { timeout: 60000 })
  await waitLibrary(page)
  await assertNoAdminPages(page)

  // 5) 浏览器前进/后退：回退/前进都停在视频库，不落 /feed、/knowledge
  await historyBack(page)
  await page.waitForURL(/\/library/, { timeout: 60000 })
  await waitLibrary(page)
  await assertNoAdminPages(page)
  await historyForward(page)
  await page.waitForURL(/\/library/, { timeout: 60000 })
  await waitLibrary(page)
  await assertNoAdminPages(page)

  // 6) 公开视频详情可访问
  await openFirstVideo(page)
  await assertNoAdminPages(page)
  await shot(page, 'anon-video.png')
  await page.reload({ waitUntil: 'domcontentloaded', timeout: 60000 })
  await waitVideoDetail(page)
  await assertNoAdminPages(page)
})

// ---------------------------------------------------------------- 普通用户
test('P6 普通用户：同未登录；前进/后退不能借历史进入 /feed、/knowledge', async ({ page }) => {
  test.setTimeout(180000)
  page.__id = 'user'

  await loginAsUser(page)

  // 1) 登录后（/me）导航里无动态/知识入口，有视频库入口
  await expect(page.locator(NAV.feed)).toHaveCount(0)
  await expect(page.locator(NAV.knowledge)).toHaveCount(0)
  await expect(page.locator(NAV.library)).toHaveCount(1)
  await shot(page, 'user-after-login.png')

  // 2) 直输 /feed → 重定向回 /library
  await go(page, `${BASE}/feed`)
  await page.waitForURL(/\/library/, { timeout: 60000 })
  await waitLibrary(page)
  await assertNoAdminPages(page)
  await shot(page, 'user-feed-redirect.png')

  // 3) 直输 /knowledge → 重定向回 /library
  await go(page, `${BASE}/knowledge`)
  await page.waitForURL(/\/library/, { timeout: 60000 })
  await waitLibrary(page)
  await assertNoAdminPages(page)
  await shot(page, 'user-knowledge-redirect.png')

  // 4) 浏览器前进/后退不能进入：把 /feed 塞进历史，再回退，守卫必须拦截回 /library
  await page.evaluate(() => history.pushState({}, '', '/feed'))
  await historyBack(page)
  await page.waitForURL(/\/library/, { timeout: 60000 })
  await waitLibrary(page)
  await assertNoAdminPages(page)
  await shot(page, 'user-back-from-feed.png')

  // 5) 刷新后仍符合
  await page.reload({ waitUntil: 'domcontentloaded', timeout: 60000 })
  await waitLibrary(page)
  await assertNoAdminPages(page)

  // 6) 视频库与公开视频详情可访问
  await openFirstVideo(page)
  await assertNoAdminPages(page)
  await shot(page, 'user-video.png')
  await page.reload({ waitUntil: 'domcontentloaded', timeout: 60000 })
  await waitVideoDetail(page)
  await assertNoAdminPages(page)
})

// ---------------------------------------------------------------- 管理员
test('P6 管理员：可见并可进入 /feed、/knowledge；刷新/前进后退仍符合', async ({ page, context }) => {
  test.setTimeout(180000)
  page.__id = 'admin'

  await loginAsAdmin(page, context)
  await go(page, `${BASE}/library`)
  await waitLibrary(page)

  // 1) 导航：动态首页 + 观点碰撞区入口可见
  await expect(page.locator(NAV.feed)).toHaveCount(1)
  await expect(page.locator(NAV.knowledge)).toHaveCount(1)
  await expect(page.locator(NAV.library)).toHaveCount(1)
  await shot(page, 'admin-library.png')

  // 2) 点导航进入动态首页
  await page.locator(NAV.feed).click()
  await page.waitForURL(/\/feed/, { timeout: 60000 })
  await page.waitForSelector(PAGE.feed, { timeout: 60000 })
  await shot(page, 'admin-feed.png')

  // 3) 点导航进入观点碰撞区
  await page.locator(NAV.knowledge).click()
  await page.waitForURL(/\/knowledge/, { timeout: 60000 })
  await page.waitForSelector(PAGE.knowledge, { timeout: 60000 })
  await shot(page, 'admin-knowledge.png')

  // 4) 直输地址也能打开
  await go(page, `${BASE}/feed`)
  await page.waitForURL(/\/feed/, { timeout: 60000 })
  await page.waitForSelector(PAGE.feed, { timeout: 60000 })
  await go(page, `${BASE}/knowledge`)
  await page.waitForURL(/\/knowledge/, { timeout: 60000 })
  await page.waitForSelector(PAGE.knowledge, { timeout: 60000 })

  // 5) 刷新 /feed 后仍在动态首页；前进/后退在 /feed、/knowledge 间正常
  await go(page, `${BASE}/feed`)
  await page.waitForSelector(PAGE.feed, { timeout: 60000 })
  await page.reload({ waitUntil: 'domcontentloaded', timeout: 60000 })
  await page.waitForSelector(PAGE.feed, { timeout: 60000 })
  await go(page, `${BASE}/knowledge`)
  await page.waitForSelector(PAGE.knowledge, { timeout: 60000 })
  await historyBack(page)
  await page.waitForURL(/\/feed/, { timeout: 60000 })
  await page.waitForSelector(PAGE.feed, { timeout: 60000 })
  await shot(page, 'admin-back-to-feed.png')

  // 6) 视频库与公开视频详情可访问
  await openFirstVideo(page)
  await shot(page, 'admin-video.png')
})
