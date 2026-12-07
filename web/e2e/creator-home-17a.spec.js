// 17A 验收：UP 主主页「知识维度」改版 + 旧分类界面清理。
// 前置：vite 5175 代理 /api 到 worktree 后端（DB = 生产库副本，knowledge_v2_read=true）。
// 截图输出：data/reports/17A/
import { test, expect } from '@playwright/test'
import path from 'node:path'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const SHOT_DIR = path.resolve(__dirname, '../../data/reports/17A')
fs.mkdirSync(SHOT_DIR, { recursive: true })

const FULL_KEY = '1257954297' // 铁锤观察室：有内容域 + 有类型化分析
const EMPTY_KEY = '50' // 喵拉蒂奇：1 条视频、无类型化分析（骨架空态）

test('17A: 主页布局/统计/知识维度/排序 + 旧状态清理', async ({ page, request }) => {
  // ---------- 完整 UP 主：桌面布局 ----------
  await page.goto(`/creator/${FULL_KEY}`)
  await page.locator('.ch-vrow').first().waitFor({ timeout: 15000 })
  await page.locator('.kg-panel').waitFor()

  // A1：左信息 + 右知识维度同一顶栏；视频列表全宽（无右侧粘性栏）
  const layout = await page.evaluate(() => {
    const top = document.querySelector('.ch-top')
    const info = top?.querySelector(':scope > .ch-info')
    const dim = top?.querySelector(':scope > .ch-dim')
    const groups = document.querySelector('.groups')
    const infoRect = info?.getBoundingClientRect()
    const dimRect = dim?.getBoundingClientRect()
    return {
      sameRow: Boolean(info && dim) && Math.abs(infoRect.top - dimRect.top) < 40,
      noAside: !document.querySelector('.ch-aside'),
      groupsWidth: groups?.getBoundingClientRect().width || 0,
      pageWidth: document.querySelector('.creator-home')?.getBoundingClientRect().width || 0,
    }
  })
  expect(layout.sameRow).toBeTruthy()
  expect(layout.noAside).toBeTruthy()
  expect(layout.groupsWidth / layout.pageWidth).toBeGreaterThan(0.9)

  // A2：顶部统计只有三项，旧主域/偏离率不出现
  const statsText = await page.locator('.stats').innerText()
  expect(statsText).toMatch(/^已导入 \d+ 条 · 已标准分析 \d+ · 已类型化分析 \d+$/)
  expect(statsText).not.toContain('字幕')
  expect(statsText).not.toContain('主域')
  expect(statsText).not.toContain('偏离')

  // A3：主要内容域来自 v2 投影
  const proj = await (await request.get(`/api/knowledge/creators/${FULL_KEY}/domain-projection`)).json()
  await expect(page.locator('.ch-domain')).toContainText('主要内容域：')
  await expect(page.locator('.ch-domain b')).toHaveText(proj.current_domain_name || '暂无')

  // A4：知识维度两块并列 + 小字 + 饼图与图例
  await expect(page.locator('.kg-title')).toHaveText('UP主知识维度')
  const captions = await page.locator('.kg-caption').allTextContents()
  expect(captions).toEqual(['该UP主视频内容分布', '该UP主视频表达方式'])
  const pieBg = await page.locator('.pie').evaluate((el) => el.style.background)
  expect(pieBg).toContain('conic-gradient')
  const legendRows = page.locator('.pie-row')
  expect(await legendRows.count()).toBeGreaterThan(0)
  for (const text of await legendRows.allTextContents()) {
    expect(text).toMatch(/\d+/) // 数量
    expect(text).toMatch(/%/) // 百分比
  }
  // 旧状态词不出现
  const bodyText = await page.locator('.creator-home').innerText()
  expect(bodyText).not.toContain('旧坐标')
  expect(bodyText).not.toContain('旧版无骨架')
  await page.screenshot({ path: path.join(SHOT_DIR, 'a-desktop-full.png'), fullPage: true })

  // ---------- A5：五种排序 ----------
  const home = await (await request.get(`/api/creators/${FULL_KEY}/home`)).json()
  const groupHasAnalysis = (g) =>
    [...(g.parts || []), ...(g.merged_units || [])].some((v) => v && v.has_analysis)
  const pubTs = (v) => {
    const s = String(v ?? '').trim()
    if (/^\d+$/.test(s)) return Number(s)
    const t = Date.parse(s)
    return Number.isNaN(t) ? 0 : t / 1000
  }
  const groupTs = (g) =>
    Math.max(0, ...[...(g.parts || []), ...(g.merged_units || [])].map((v) => pubTs(v.published_at)))
  const firstTitle = async () =>
    (await page.locator('.ch-group').first().locator('.ch-vtitle').first().innerText()).trim()

  const sortBtns = page.locator('.sortbar .sortbtn')
  await expect(sortBtns).toHaveText(['发布(新→旧)', '发布(旧→新)', '时长(长→短)', '有分析优先', '未分析优先'])

  const expectedAnalysisFirst = home.groups
    .slice()
    .sort((a, b) => {
      const d = (groupHasAnalysis(b) ? 1 : 0) - (groupHasAnalysis(a) ? 1 : 0)
      return d !== 0 ? d : groupTs(b) - groupTs(a)
    })[0]
  await sortBtns.nth(3).click()
  expect(await firstTitle()).toBe((expectedAnalysisFirst.parts?.[0]?.title || expectedAnalysisFirst.title).trim())
  // 有分析优先：第一个组必须有分析
  expect(groupHasAnalysis(expectedAnalysisFirst)).toBeTruthy()

  const expectedNoAnalysisFirst = home.groups
    .slice()
    .sort((a, b) => {
      const d = (groupHasAnalysis(a) ? 1 : 0) - (groupHasAnalysis(b) ? 1 : 0)
      return d !== 0 ? d : groupTs(b) - groupTs(a)
    })[0]
  await sortBtns.nth(4).click()
  expect(await firstTitle()).toBe((expectedNoAnalysisFirst.parts?.[0]?.title || expectedNoAnalysisFirst.title).trim())
  expect(groupHasAnalysis(expectedNoAnalysisFirst)).toBeFalsy()
  await page.screenshot({ path: path.join(SHOT_DIR, 'a-sort-no-analysis-first.png') })

  // ---------- 窄屏：堆叠不溢出 ----------
  await page.setViewportSize({ width: 800, height: 900 })
  await page.reload()
  await page.locator('.kg-panel').waitFor()
  const narrow = await page.evaluate(() => {
    const top = document.querySelector('.ch-top')
    return {
      column: getComputedStyle(top).flexDirection === 'column',
      noHScroll: document.documentElement.scrollWidth <= document.documentElement.clientWidth,
    }
  })
  expect(narrow.column).toBeTruthy()
  expect(narrow.noHScroll).toBeTruthy()
  await page.screenshot({ path: path.join(SHOT_DIR, 'a-narrow-stacked.png'), fullPage: true })
  await page.setViewportSize({ width: 1280, height: 800 })

  // ---------- 空态 UP 主：骨架空 ----------
  await page.goto(`/creator/${EMPTY_KEY}`)
  await page.locator('.kg-panel').waitFor()
  await expect(page.locator('.kg-block', { hasText: '骨架' })).toContainText('还没有跑过类型化分析')
  await expect(page.locator('.pie')).toHaveCount(0)
  await page.screenshot({ path: path.join(SHOT_DIR, 'a-empty-skeleton.png'), fullPage: true })

  // ---------- B：库页面无旧 chip，其余筛选正常 ----------
  await page.goto('/library')
  await page.waitForSelector('.status-chip')
  const chips = await page.locator('.status-chip').allTextContents()
  expect(chips).toEqual(['段落', '字幕', '总结', '分析', '观点'])
  await page.waitForSelector('.grid .card, .empty', { timeout: 15000 })
  // 切一个 chip 后列表仍正常返回
  await page.locator('.status-chip', { hasText: '分析' }).click()
  await page.waitForResponse((r) => r.url().includes('/api/videos'))
  await page.waitForSelector('.grid .card, .empty', { timeout: 15000 })
  const libText = await page.locator('.library').innerText()
  expect(libText).not.toContain('旧坐标')
  expect(libText).not.toContain('旧版无骨架')

  // ---------- B：详情页无旧角标，历史分析照常打开 ----------
  await page.goto('/video/BV1T8YfzCENs')
  await page.waitForSelector('.head-top h1', { timeout: 15000 })
  const detailText = await page.locator('.head-top').innerText()
  expect(detailText).not.toContain('旧版无骨架')
  expect(await page.locator('.legacy-no-skeleton').count()).toBe(0)
  expect(await page.locator('.ana-old').count()).toBe(0)
  await page.screenshot({ path: path.join(SHOT_DIR, 'b-detail-no-legacy-badge.png') })

  // ---------- B：API 回归 ----------
  const list = await (await request.get('/api/videos?limit=3')).json()
  expect(Array.isArray(list)).toBeTruthy()
  expect(list.length).toBe(3)
  expect(list[0]).not.toHaveProperty('has_old_analysis')
  expect(list[0]).not.toHaveProperty('has_legacy_no_skeleton')
  // 旧筛选参数不再是有效入口：传入后按未筛选处理（结果与不带参数一致）
  const withLegacy = await (await request.get('/api/videos?limit=3&has_old_analysis=1')).json()
  expect(withLegacy.length).toBe(3)
  const detail = await (await request.get('/api/videos/BV1T8YfzCENs')).json()
  expect(detail.video.bvid).toBe('BV1T8YfzCENs')
  expect(detail).not.toHaveProperty('has_old_analysis')
  expect(detail).not.toHaveProperty('has_legacy_no_skeleton')
  expect(detail.analyses.length).toBeGreaterThan(0)
  expect(detail.analyses[0]).not.toHaveProperty('is_old_coordinate')
  expect(detail.analyses[0]).not.toHaveProperty('is_legacy_no_skeleton')
})
