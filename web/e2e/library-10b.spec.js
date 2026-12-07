// 10B 验收：U4 知识地图并入搜索筛选组件 + U5 UP 主列表跟随筛选（后端聚合）。
// 前置：vite 5175 代理 /api 到任一可用后端（API 走相对路径，跟随 playwright baseURL，不再写死端口）。
// 数据前提：库中不同 UP 主数 > 20（「更多」折叠断言依赖）。
// 截图输出：data/reports/10B/
import { test, expect } from '@playwright/test'
import path from 'node:path'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const SHOT_DIR = path.resolve(__dirname, '../../data/reports/10B')

fs.mkdirSync(SHOT_DIR, { recursive: true })

async function backendFacets(request, params = {}) {
  const qs = new URLSearchParams({ limit: '20', with_creators: '1', ...params })
  const res = await request.get(`/api/videos?${qs}`)
  const data = await res.json()
  return data.creators
}

async function sidebarCreators(page) {
  return page.$$eval('.sidebar .creator:not(.more-toggle)', (els) =>
    els
      .map((el) => {
        const m = el.textContent.trim().match(/^(.*?)\s*\((\d+)\)$/)
        return m ? { name: m[1], count: Number(m[2]) } : { name: el.textContent.trim(), count: null }
      })
      .filter((c) => c.name !== '全部'),
  )
}

test('10B: U4 地图并入筛选组件 + U5 UP 主列表跟随筛选', async ({ page, request }) => {
  await page.goto('/library')
  await page.waitForSelector('.sidebar .creator')
  await page.waitForSelector('.mapsec')

  // ---- U4：展开时地图在工具区内部（.toolbox 包含 .mapsec），不再是独立一块
  const mapInsideToolbox = await page.evaluate(() => {
    const toolbox = document.querySelector('.toolbox')
    return Boolean(toolbox && toolbox.querySelector('.mapsec .mapcard'))
  })
  expect(mapInsideToolbox).toBeTruthy()
  await page.screenshot({ path: path.join(SHOT_DIR, 'u4-expanded-inside-toolbox.png'), fullPage: false })

  // ---- U5 无筛选：facet 与后端一致；默认只显示 20 个 + 「更多」
  const allFacets = await backendFacets(request)
  expect(allFacets.length).toBeGreaterThan(20)
  let shown = await sidebarCreators(page)
  expect(shown.length).toBe(20)
  const moreBtn = page.locator('.sidebar .more-toggle')
  await expect(moreBtn).toContainText(`更多（还有 ${allFacets.length - 20} 个）`)
  await moreBtn.click()
  shown = await sidebarCreators(page)
  expect(shown.length).toBe(allFacets.length)
  const facetByName = Object.fromEntries(allFacets.map((c) => [c.name, c.video_count]))
  for (const c of shown) expect(c.count, `UP主 ${c.name} 计数`).toBe(facetByName[c.name])
  await page.screenshot({ path: path.join(SHOT_DIR, 'u5-all-creators-expanded.png') })
  // 收起恢复 20 个
  await page.locator('.sidebar .more-toggle').click()
  expect((await sidebarCreators(page)).length).toBe(20)

  // ---- U5 筛选后：名单与计数跟着变，且与后端聚合一致
  await page.locator('.type-tab', { hasText: '科普讲解' }).first().click()
  await page.waitForResponse((r) => r.url().includes('/api/videos') && r.url().includes('with_creators=1'))
  const typedFacets = await backendFacets(request, { analysis_type_id: 'science_explanation' })
  shown = await sidebarCreators(page)
  const typedByName = Object.fromEntries(typedFacets.map((c) => [c.name, c.video_count]))
  expect(shown.length).toBe(Math.min(20, typedFacets.length))
  for (const c of shown) expect(c.count, `筛选后 ${c.name} 计数`).toBe(typedByName[c.name])
  await page.screenshot({ path: path.join(SHOT_DIR, 'u5-filtered-by-type.png') })

  // ---- U5 筛选为空：空态正常、不崩
  await page.locator('.search input').fill('绝不存在的关键词xyz123')
  await page.waitForResponse((r) => r.url().includes('/api/videos') && r.url().includes('with_creators=1'))
  await expect(page.locator('.main .empty')).toContainText('暂无匹配视频')
  expect(await sidebarCreators(page)).toEqual([])
  await page.screenshot({ path: path.join(SHOT_DIR, 'u5-empty-result.png') })

  // ---- U4 收缩：地图消失在工具区内，学科筛选行（展开 chip）出现在工具区内
  await page.locator('.search input').fill('')
  await page.locator('.mapcard .collapse-btn').click()
  const collapsedOk = await page.evaluate(() => {
    const toolbox = document.querySelector('.toolbox')
    const mapHidden = !toolbox.querySelector('.mapmain:not(.collapsed)')
    const chipRow = toolbox.querySelector('.maprow .mapchip')
    return mapHidden && Boolean(chipRow)
  })
  expect(collapsedOk).toBeTruthy()
  await page.screenshot({ path: path.join(SHOT_DIR, 'u4-collapsed-chip-row.png') })

  // ---- U4 再展开：仍在工具区内部
  await page.locator('.maprow .mapchip').click()
  const reopened = await page.evaluate(() =>
    Boolean(document.querySelector('.toolbox .mapsec .mapcard')),
  )
  expect(reopened).toBeTruthy()
})
