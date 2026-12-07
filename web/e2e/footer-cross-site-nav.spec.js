import { expect, test } from '@playwright/test'

const BVID = 'BV1MKbY6JECF'
const FOOTER_LINKS = [
  ['作者个人主页', 'https://author.example.org/'],
  ['作者其他项目', 'https://author.example.org/#projects'],
]

async function mockPublicApi(page, { activeJob = false } = {}) {
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url())
    const path = url.pathname
    // Vite 的源码模块同样会匹配 /api/** 路径，不能误拦截。
    if (/\.(?:js|vue|css|map)$/.test(path)) return route.continue()

    const json = (body) => route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(body),
    })

    if (path === '/api/me') return json({})
    if (path === '/api/me/jobs') {
      return json({
        items: activeJob ? [{
          id: 'footer-active-job',
          status: 'running',
          label: '底部导航验收任务',
          created_at: '2026-09-09T00:00:00Z',
        }] : [],
      })
    }
    if (path === `/api/videos/by-bvid/${BVID}/detail`) {
      return json({
        video: {
          id: 1,
          bvid: BVID,
          title: '底部导航验收视频',
          creator_name: '验收作者',
          url: `https://www.bilibili.com/video/${BVID}`,
          published_at: '2026-09-09T00:00:00Z',
        },
        classification: { knowledge_status: 'knowledge' },
        quick_summary: null,
        paragraph_summary: null,
        formal_summary: null,
        analyses: [],
        transcript: null,
      })
    }
    if (path === '/api/videos') return json({ items: [], creators: [], has_more: false })
    if (path === '/api/knowledge/taxonomy/map-stats') return json({ nodes: [], analysis_types: [] })
    if (path === '/api/prompts') return json([])
    if (path.endsWith('/analysis-chain')) return json({ steps: {} })
    return json({ items: [] })
  })
}

async function assertFooter(page) {
  const footer = page.locator('footer.site-footer')
  await expect(footer).toHaveCount(1)
  await expect(footer).toBeVisible()
  const links = footer.locator('a')
  await expect(links).toHaveCount(2)

  for (const [label, href] of FOOTER_LINKS) {
    const link = footer.getByRole('link', { name: label, exact: true })
    await expect(link).toBeVisible()
    await expect(link).toHaveAttribute('href', href)
    await expect(link).not.toHaveAttribute('target')
  }
}

test.describe('公共底部跨站导航', () => {
  test('首页、列表、视频详情和 404 共用唯一 footer；原视频外链保持新窗口行为', async ({ page }) => {
    await mockPublicApi(page)

    for (const route of ['/', '/library', `/video/${BVID}`, '/不存在的公共路由']) {
      await page.goto(route, { waitUntil: 'domcontentloaded' })
      await assertFooter(page)
    }

    await page.goto(`/video/${BVID}`, { waitUntil: 'domcontentloaded' })
    await expect(page.locator('.detail')).toBeVisible()
    const videoLink = page.locator('.detail a.link')
    await expect(videoLink).toHaveAttribute('href', `https://www.bilibili.com/video/${BVID}`)
    await expect(videoLink).toHaveAttribute('target', '_blank')
  })

  test('底部链接在当前页跳转，不打开新窗口', async ({ page, context }) => {
    await mockPublicApi(page)
    await page.route('https://author.example.org/**', (route) => route.fulfill({
      status: 200,
      contentType: 'text/html',
      body: '<!doctype html><title>作者个人主页</title>',
    }))
    await page.goto('/library', { waitUntil: 'domcontentloaded' })
    await assertFooter(page)

    const pageCount = context.pages().length
    await Promise.all([
      page.waitForURL('https://author.example.org/'),
      page.getByRole('link', { name: '作者个人主页', exact: true }).click(),
    ])
    expect(context.pages()).toHaveLength(pageCount)
  })

  test('375px 短页无横向溢出，footer 链接可见且不会落入任务栏下方', async ({ browser }) => {
    const context = await browser.newContext({ viewport: { width: 375, height: 700 } })
    const page = await context.newPage()
    await mockPublicApi(page, { activeJob: true })
    await page.goto('/不存在的公共路由', { waitUntil: 'domcontentloaded' })
    await expect(page.getByText('页面不存在', { exact: true })).toBeVisible()
    await expect(page.locator('.job-bar')).toBeVisible()
    await assertFooter(page)

    const layout = await page.evaluate(() => {
      const footer = document.querySelector('footer.site-footer')
      const bar = document.querySelector('.job-bar')
      const links = Array.from(footer?.querySelectorAll('a') || [])
      const footerBox = footer?.getBoundingClientRect()
      const barBox = bar?.getBoundingClientRect()
      return {
        viewportWidth: document.documentElement.clientWidth,
        scrollWidth: document.documentElement.scrollWidth,
        allLinksAboveJobBar: Boolean(footerBox && barBox) && links.every((link) => {
          const linkBox = link.getBoundingClientRect()
          return linkBox.top >= 0 && linkBox.bottom <= barBox.top
        }),
      }
    })
    expect(layout.scrollWidth).toBeLessThanOrEqual(layout.viewportWidth)
    expect(layout.allLinksAboveJobBar).toBeTruthy()
    await context.close()
  })
})
