import { test, expect } from '@playwright/test'
import path from 'node:path'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

// 知识体系 v2 阶段2 e2e 验证
// 前置（缺任一条都会红，属环境缺失不是回归）：
//   1. vite 5175 代理 /api 到后端；后端 DB 为可丢弃的 data/app.db 副本（用例会改全局开关、锁/解锁作者投影）。
//   2. DB 中存在 admin 用户 e2eadmin / e2e-pass-123（pbkdf2 口径与 routes_user 一致）。
//   3. 目标作者 id=2（AJ小外）：17 个单视频组（ch-vrow 行数断言与此绑定；数据变了要同步改）。
//   API 均走相对路径，跟随 playwright baseURL，不再写死后端端口。
const __dirname = path.dirname(fileURLToPath(import.meta.url))
const SHOT_DIR = path.resolve(__dirname, '../../data/reports/knowledge-v2-screenshots')
const CREATOR_KEY = '2'
const ADMIN = { phone: 'e2eadmin', password: 'e2e-pass-123' }

fs.mkdirSync(SHOT_DIR, { recursive: true })

let cachedToken = ''
async function adminToken(request) {
  if (cachedToken) return cachedToken
  const res = await request.post('/api/auth/login', { data: ADMIN })
  expect(res.ok()).toBeTruthy()
  cachedToken = (await res.json()).token
  return cachedToken
}

async function setFeature(request, on) {
  const token = await adminToken(request)
  const res = await request.put('/api/config/features', {
    data: { knowledge_v2_read: on },
    headers: { Authorization: `Bearer ${token}` },
  })
  expect(res.ok()).toBeTruthy()
  const body = await res.json()
  expect(body.features.knowledge_v2_read).toBe(on)
}

async function shot(page, name) {
  await page.screenshot({ path: path.join(SHOT_DIR, name), fullPage: true })
}

// 全局开关是跨页面的共享状态，必须串行
test.describe.configure({ mode: 'serial' })

test.describe('知识体系 v2 阶段2', () => {
  test('a. 开关 OFF：作者页无新小字行、无筛选 chips（旧 DOM）', async ({ page, request }) => {
    await setFeature(request, false)
    await page.goto(`/creator/${CREATOR_KEY}`)
    await page.locator('.ch-vrow').first().waitFor({ timeout: 15000 })
    await expect(page.locator('.ch-domain')).toHaveCount(0)
    await expect(page.locator('.kfilter')).toHaveCount(0)
    // 旧元素仍在：排序栏 + 17 行视频
    await expect(page.locator('.sortbar')).toBeVisible()
    await expect(page.locator('.ch-vrow')).toHaveCount(17)
    await expect(page.locator('text=主要内容域')).toHaveCount(0)
    await shot(page, '01-作者页-开关OFF.png')
  })

  test('b. 开关 ON：小字行出现 + chips 计数与 filter-options 一致', async ({ page, request }) => {
    await setFeature(request, true)
    const opts = await (await request.get(`/api/knowledge/creators/${CREATOR_KEY}/filter-options`)).json()
    const proj = await (await request.get(`/api/knowledge/creators/${CREATOR_KEY}/domain-projection`)).json()

    await page.goto(`/creator/${CREATOR_KEY}`)
    await page.locator('.ch-vrow').first().waitFor({ timeout: 15000 })

    // 小字行
    const caption = page.locator('.ch-domain')
    await expect(caption).toBeVisible()
    await expect(caption).toContainText('主要内容域')
    await expect(caption.locator('b')).toHaveText(proj.current_domain_name)

    // chips 与 filter-options 完全一致
    const expectedLabels = [
      '全部',
      ...opts.domains.map((d) => `${d.name}(${d.count})`),
      `非知识类(${opts.non_knowledge_count})`,
      `未分类(${opts.unclassified_count})`,
    ]
    const chips = page.locator('.kfilter .sortbtn')
    await expect(chips).toHaveText(expectedLabels)
    //  sanity：counts 覆盖全部 17 个视频
    const sum = opts.domains.reduce((s, d) => s + d.count, 0) + opts.non_knowledge_count + opts.unclassified_count
    expect(sum).toBe(17)
    await shot(page, '02-作者页-主领域小字+筛选行.png')
  })

  test('c. 领域 chip：列表变窄且每行都属于该领域', async ({ page, request }) => {
    await setFeature(request, true)
    // 期望标题集合：home API 分组 × classification-map
    const home = await (await request.get(`/api/creators/${CREATOR_KEY}/home`)).json()
    const classMap = (await (await request.get(`/api/knowledge/creators/${CREATOR_KEY}/classification-map`)).json()).map
    const opts = await (await request.get(`/api/knowledge/creators/${CREATOR_KEY}/filter-options`)).json()
    const domain = opts.domains[0] // 政治学(2)
    const expectedTitles = new Set()
    for (const g of home.groups) {
      for (const p of g.parts || []) {
        const e = classMap[p.bvid] || classMap[String(p.id)]
        if (e && e.knowledge_status === 'knowledge' && e.l1_node_id === domain.node_id) {
          expectedTitles.add(p.title || g.title)
        }
      }
    }
    expect(expectedTitles.size).toBe(domain.count)

    await page.goto(`/creator/${CREATOR_KEY}`)
    await page.locator('.kfilter .sortbtn').first().waitFor({ timeout: 15000 })
    const chip = page.locator('.kfilter .sortbtn', { hasText: `${domain.name}(` })
    await chip.click()
    await expect(chip).toHaveClass(/on/)
    const rows = page.locator('.ch-vrow')
    await expect(rows).toHaveCount(domain.count)
    const titles = await rows.locator('.ch-vtitle').allTextContents()
    expect(titles.length).toBe(domain.count)
    for (const t of titles) {
      expect(expectedTitles.has(t.trim())).toBeTruthy()
    }
    await shot(page, '03-作者页-领域筛选结果.png')
  })

  test('d. 非知识类 / 未分类 / 全部 筛选结果正确', async ({ page, request }) => {
    await setFeature(request, true)
    const home = await (await request.get(`/api/creators/${CREATOR_KEY}/home`)).json()
    const classMap = (await (await request.get(`/api/knowledge/creators/${CREATOR_KEY}/classification-map`)).json()).map
    const opts = await (await request.get(`/api/knowledge/creators/${CREATOR_KEY}/filter-options`)).json()
    const titlesByStatus = (pred) => {
      const s = new Set()
      for (const g of home.groups) {
        for (const p of g.parts || []) {
          const e = classMap[p.bvid] || classMap[String(p.id)]
          if (pred(e)) s.add(p.title || g.title)
        }
      }
      return s
    }
    const nonKTitles = titlesByStatus((e) => e && e.knowledge_status === 'non_knowledge')
    const unclassTitles = titlesByStatus((e) => !e || e.knowledge_status === 'unclassified')
    expect(nonKTitles.size).toBe(opts.non_knowledge_count)
    expect(unclassTitles.size).toBe(opts.unclassified_count)

    await page.goto(`/creator/${CREATOR_KEY}`)
    await page.locator('.kfilter .sortbtn').first().waitFor({ timeout: 15000 })

    await page.locator('.kfilter .sortbtn', { hasText: '非知识类(' }).click()
    let rows = page.locator('.ch-vrow')
    await expect(rows).toHaveCount(opts.non_knowledge_count)
    for (const t of await rows.locator('.ch-vtitle').allTextContents()) {
      expect(nonKTitles.has(t.trim())).toBeTruthy()
    }
    await shot(page, '04-作者页-非知识类筛选.png')

    await page.locator('.kfilter .sortbtn', { hasText: '未分类(' }).click()
    rows = page.locator('.ch-vrow')
    await expect(rows).toHaveCount(opts.unclassified_count)
    for (const t of await rows.locator('.ch-vtitle').allTextContents()) {
      expect(unclassTitles.has(t.trim())).toBeTruthy()
    }

    await page.locator('.kfilter .sortbtn', { hasText: '全部' }).click()
    await expect(page.locator('.ch-vrow')).toHaveCount(17)
  })

  test('e. 设置页：开关可切换 + 拖拽置灰 + 锁定/解锁填理由', async ({ page, request }) => {
    await setFeature(request, true)
    const token = await adminToken(request)
    await page.addInitScript((t) => localStorage.setItem('blih_token', t), token)
    // auth store 需异步 restore() 才有 user/role；直接 goto settings 会被守卫抢先重定向。
    // 先到普通页等用户出现（restore 完成），再走应用内导航进设置页。
    await page.goto('/library')
    await expect(page.locator('a[href="/me"]')).toBeVisible({ timeout: 15000 })
    await page.locator('a[href="/settings/system"]').click()
    await page.waitForURL(/\/settings/, { timeout: 10000 })
    await page.locator('.domain-item', { hasText: '视频分析设置' }).click()
    await page.locator('.subtab', { hasText: 'UP 主分类' }).click()

    const checkbox = page.locator('.feature-switch input[type=checkbox]')
    await expect(checkbox).toBeVisible()
    await expect(checkbox).toBeChecked()

    // 拖拽置灰：提示文案 + chip 不可拖拽 + 锁定按钮出现
    await expect(page.locator('text=新分类体系已启用')).toBeVisible()
    const chip = page.locator('.zone .chip', { hasText: 'AJ小外' }).first()
    await expect(chip).toHaveAttribute('draggable', 'false')
    await expect(chip.locator('button.lockbtn', { hasText: '锁定' })).toBeVisible()
    await expect(chip.locator('button.lockbtn', { hasText: '解锁' })).toBeVisible()
    await shot(page, '05-设置页-开关+拖拽置灰.png')

    // 开关可切换：关掉 → 提示消失、chips 恢复可拖拽；再开回来
    await checkbox.click()
    await expect(checkbox).not.toBeChecked()
    await expect(page.locator('text=新分类体系已启用')).toHaveCount(0)
    await expect(page.locator('.zone .chip').first()).toHaveAttribute('draggable', 'true')
    await checkbox.click()
    await expect(checkbox).toBeChecked()
    await expect(page.locator('text=新分类体系已启用')).toBeVisible()

    // 锁定：prompt 填理由 → API 侧 projection 变 locked
    page.on('dialog', async (dialog) => {
      if (dialog.type() === 'prompt') await dialog.accept('e2e 验证：锁定流程回归测试')
      else await dialog.accept()
    })
    await chip.locator('button.lockbtn', { hasText: '锁定' }).click()
    await expect
      .poll(async () => {
        const p = await (await request.get(`/api/knowledge/creators/${CREATOR_KEY}/domain-projection`)).json()
        return p.projection?.status
      })
      .toBe('locked')
    const locked = await (await request.get(`/api/knowledge/creators/${CREATOR_KEY}/domain-projection`)).json()
    expect(locked.projection.lock_reason).toBe('e2e 验证：锁定流程回归测试')

    // 解锁：confirm → 恢复 auto（收尾，避免影响其他用例）
    await chip.locator('button.lockbtn', { hasText: '解锁' }).click()
    await expect
      .poll(async () => {
        const p = await (await request.get(`/api/knowledge/creators/${CREATOR_KEY}/domain-projection`)).json()
        return p.projection?.status
      })
      .toBe('auto')
  })

  test('e2. 作者页正确显示已锁定（API 锁定 → 刷新 → （已锁定）→ 解锁恢复）', async ({ page, request }) => {
    await setFeature(request, true)
    const token = await adminToken(request)
    const headers = { Authorization: `Bearer ${token}` }
    const reason = 'e2e 验证：作者页锁定提示回归测试'

    // 通过管理 API 直接锁定测试作者
    const lockRes = await request.post(`/api/admin/knowledge/creators/${CREATOR_KEY}/domain-lock`, {
      data: { reason },
      headers,
    })
    expect(lockRes.ok()).toBeTruthy()

    await page.goto(`/creator/${CREATOR_KEY}`)
    const caption = page.locator('.ch-domain')
    await expect(caption).toBeVisible({ timeout: 15000 })
    await expect(caption).toContainText('主要内容域')
    const tag = caption.locator('.locked-tag')
    await expect(tag).toHaveText('（已锁定）')
    expect(await tag.getAttribute('title')).toContain(reason)
    await shot(page, '06-作者页-已锁定.png')

    // 解锁恢复：小字行回到无锁定标记
    const unlockRes = await request.post(`/api/admin/knowledge/creators/${CREATOR_KEY}/domain-unlock`, { headers })
    expect(unlockRes.ok()).toBeTruthy()
    await page.reload()
    await expect(caption).toBeVisible({ timeout: 15000 })
    await expect(caption.locator('.locked-tag')).toHaveCount(0)
    await expect(caption).toContainText('主要内容域')
  })

  test('f. 开关关回：作者页新元素立即消失（旧读取恢复）', async ({ page, request }) => {
    await setFeature(request, false)
    await page.goto(`/creator/${CREATOR_KEY}`)
    await page.locator('.ch-vrow').first().waitFor({ timeout: 15000 })
    await expect(page.locator('.ch-domain')).toHaveCount(0)
    await expect(page.locator('.kfilter')).toHaveCount(0)
    await expect(page.locator('.ch-vrow')).toHaveCount(17)
    // 公共配置确认开关已恢复 false
    const pub = await (await request.get('/api/config/public')).json()
    expect(pub.features.knowledge_v2_read).toBe(false)
  })
})
