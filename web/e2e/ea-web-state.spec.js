import { expect, test } from '@playwright/test'

const A = 'BV1A12345678'
const B = 'BV1B12345678'
const C = 'BV1C12345678'
const EMPTY = 'BV1E12345678'

function quickSummary(kind) {
  if (!kind) return null
  if (kind === 'official') {
    return {
      model_provider: 'bilibili-official',
      content_markdown: '# 分析站模拟段落摘要\n\n## 概要\n\n官方概要：这份内容来自 B 站已有摘要。',
      content_json: JSON.stringify({ summary: '官方概要：这份内容来自 B 站已有摘要。', outline: [] }),
    }
  }
  return {
    model_provider: 'mimo',
    content_markdown: '## 00:10 项目段落\n项目概要：这份内容来自服务器生成。\n## 01:20 下一段',
  }
}

function paragraphSummary(kind) {
  if (!kind) return null
  if (kind === 'official') {
    return {
      overview: {
        content_markdown: '# B站官方段落摘要\n\n## 概要\n\n官方概要：这份内容来自 B 站已有摘要。',
        content_json: JSON.stringify({ summary: '官方概要：这份内容来自 B 站已有摘要。' }),
      },
      overview_source: 'bilibili',
      outline: [],
      outline_source: 'bilibili',
      outline_summary: 'B站当前没有可跳转章节。',
      has_outline: false,
    }
  }
  return {
    overview: { content_markdown: '项目概要：这份内容来自服务器生成。' },
    overview_source: 'project',
    outline: [{ timestamp: 10, title: '项目段落', part_outline: [{ timestamp: 20, content: '项目细节' }] }],
    outline_source: 'project',
    outline_summary: { content_markdown: '项目章节补充。' },
    has_outline: true,
  }
}

function videoDetail(bvid, { quick = false, omitLegacyQuick = false } = {}) {
  return {
    video: {
      id: bvid === A ? 101 : bvid === B ? 102 : 103,
      bvid,
      title: `标题-${bvid}`,
      creator_name: `作者-${bvid}`,
      url: `https://www.bilibili.com/video/${bvid}`,
      video_type: '测试类型',
      published_at: '2026-09-07T00:00:00Z',
      sub_category_status: 'completed',
      typed_extraction_status: 'locked',
    },
    classification: { knowledge_status: 'knowledge' },
    quick_summary: omitLegacyQuick ? null : quickSummary(quick === true ? 'project' : quick),
    paragraph_summary: paragraphSummary(quick === true ? 'project' : quick),
    formal_summary: { content_markdown: `通用总结-${bvid}` },
    analyses: [{
      id: `analysis-${bvid}`,
      title: `类型化-${bvid}`,
      content_md: `正文-${bvid}`,
      content_json: { structure: { status: 'completed', components: [] } },
      created_by_display: `来源-${bvid}`,
      created_at: '2026-09-07T00:00:00Z',
      model: 'mock',
    }],
    transcript: { content_text: `字幕-${bvid}` },
  }
}

async function mockDetailApi(page, { delayA = 0, jobs = [], points = false, reviewJob = false, customFlow = false, completedOfficial = false, quickForA = false, quickByBvid = {}, paragraphOnlyBvids = [], paragraphErrorCode = '' } = {}) {
  const jobReads = new Map()
  const detailReads = new Map()
  const state = { restoreJobs: jobs, comparisonPosts: 0, reviewPosts: 0, customPayload: null, paragraphPosts: 0 }
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    // Vite 开发模块也以 /api/... 的源文件路径加载，不能把它们当后端接口 mock 掉。
    if (/\.(?:js|vue|css|map)$/.test(path)) return route.continue()
    const json = (body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })

    if (path === '/api/me') return json({ id: 7, name: 'e2e', role: 'user' })
    if (path === '/api/me/jobs') return json({ items: state.restoreJobs })
    if (path === '/api/prompts') {
      const bvid = url.searchParams.get('video_bvid') || ''
      // 这个接口当前按视频类型取；用请求次数分别模拟数组和 {items} 两种合法返回。
      const count = Number(page.__promptCalls || 0) + 1
      page.__promptCalls = count
      const enabled = { id: `prompt-${count}`, name: `可用 Prompt ${count}`, enabled: true }
      const disabled = { id: `disabled-${count}`, name: `停用 Prompt ${count}`, enabled: false }
      return json(count % 2 ? [enabled, disabled] : { items: [enabled, disabled] })
    }
    if (path.includes('/detail') && path.includes('/videos/by-bvid/')) {
      const bvid = decodeURIComponent(path.split('/').slice(-2, -1)[0])
      detailReads.set(bvid, (detailReads.get(bvid) || 0) + 1)
      if (bvid === A && delayA) await new Promise((resolve) => setTimeout(resolve, delayA))
      if (bvid === EMPTY) return json({ video: null })
      return json(videoDetail(bvid, {
        quick: quickByBvid[bvid] || (quickForA && bvid === A),
        omitLegacyQuick: paragraphOnlyBvids.includes(bvid),
      }))
    }
    if (/\/api\/videos\/[^/]+\/(custom-analysis-context|user-analyses|knowledge-points|related|comparisons|prompt-results)$/.test(path)) {
      if (path.endsWith('/knowledge-points') && points) return json({ items: [
        { id: 'point-1', claim: '观点一', status: 'active', importance: 'primary' },
        { id: 'point-2', claim: '观点二', status: 'active', importance: 'secondary' },
      ] })
      if (path.endsWith('/custom-analysis-context')) return json(customFlow ? { hint: '可用平台模型生成用户私有版本' } : {})
      if (path.endsWith('/user-analyses')) {
        const bvid = decodeURIComponent(path.split('/')[3] || '')
        if (reviewJob && bvid === A) return json({ items: [{
          id: 'analysis-A', content_markdown: 'A 的用户分析正文', created_by_display: '测试用户',
        }] })
        return json({ items: [] })
      }
      if (path.endsWith('/knowledge-points')) return json({ items: [] })
      return json({ items: [] })
    }
    if (path === '/api/comparisons' && request.method() === 'POST') {
      state.comparisonPosts += 1
      return json({ job_id: 'comparison-A' })
    }
    if (customFlow && /\/api\/videos\/[^/]+\/run-custom-analysis$/.test(path) && request.method() === 'POST') {
      state.customPayload = request.postDataJSON()
      return json({ job_id: 'custom-job-A', status: 'queued' })
    }
    if (/\/api\/videos\/[^/]+\/paragraph-summary$/.test(path) && request.method() === 'POST') {
      state.paragraphPosts += 1
      if (paragraphErrorCode) return json({ detail: { code: paragraphErrorCode, message: '后端给出的字幕问题' } }, 409)
      return json({ status: 'generated', source: 'project', summary: '已生成', outline: [] })
    }
    if (path === '/api/jobs/comparison-A') {
      const count = (jobReads.get(path) || 0) + 1
      jobReads.set(path, count)
      if (count === 1) return route.fulfill({ status: 502, contentType: 'text/plain', body: 'temporary bad gateway' })
      if (count === 2) return json({ id: 'comparison-A', status: 'running', stage_label: '碰撞中' })
      return json({ id: 'comparison-A', status: 'completed', stage_label: '完成' })
    }
    if (reviewJob && /\/api\/videos\/[^/]+\/analyses\/analysis-A\/extract-card-review-drafts$/.test(path) && request.method() === 'POST') {
      state.reviewPosts += 1
      return json({ job_id: `review-job-A-${state.reviewPosts}` })
    }
    if (reviewJob && /^\/api\/jobs\/review-job-A-\d+$/.test(path)) {
      return json({ id: path.split('/').pop(), status: 'completed', result: { analysis_id: 'analysis-A', review_batch_id: 'batch-A' } })
    }
    if (reviewJob && /\/api\/videos\/[^/]+\/analyses\/analysis-A\/card-review-drafts\/batch-A$/.test(path)) {
      return json({ batch_id: 'batch-A', status: 'pending', items: [] })
    }
    if (path.includes('/analysis-chain')) {
      if (!completedOfficial) return json({ steps: {} })
      return json({ steps: Object.fromEntries([
        'formal_summary', 'classification', 'light_cards', 'typed_analysis', 'components', 'opinion_cards',
      ].map((key) => [key, { status: 'completed' }])) })
    }
    return json({ items: [] })
  })
  return { detailReads, jobReads, state }
}

async function setup(page, options) {
  await page.addInitScript(() => localStorage.setItem('blih_token', 'e2e-token'))
  return mockDetailApi(page, options)
}

async function detailState(page) {
  return page.locator('.detail').evaluate((node) => {
    let instance = node.__vueParentComponent
    while (instance) {
      const d = instance.setupState?.d
      if (d) return {
        prompts: d.prompts?.map((p) => ({ id: p.id, enabled: p.enabled })),
        selectedPromptId: d.selectedPromptId,
      }
      instance = instance.parent
    }
    return null
  })
}

async function navigateClient(page, bvid) {
  await page.locator('.detail').evaluate(async (node, key) => {
    await node.__vueParentComponent.proxy.$router.push({ name: 'VideoDetail', params: { key } })
  }, bvid)
}

test.describe('EA 网页异步状态', () => {
  test('慢 A→快 B、A→空 B 与连续跳转均不让旧详情回写；Prompt 两种响应均保留启用项', async ({ page }) => {
    await setup(page, { delayA: 650 })

    await page.goto(`/video/${A}`)
    await expect(page.locator('.detail')).toBeVisible()
    await navigateClient(page, B)
    await expect(page.getByRole('heading', { name: `标题-${B}` })).toBeVisible()
    await page.waitForTimeout(750)
    await expect(page.getByRole('heading', { name: `标题-${B}` })).toBeVisible()
    await expect(page.getByText(`标题-${A}`, { exact: true })).toHaveCount(0)
    await expect.poll(() => detailState(page)).toMatchObject({ prompts: [{ enabled: true }], selectedPromptId: expect.any(String) })

    await navigateClient(page, A)
    await navigateClient(page, EMPTY)
    await expect(page.getByText('视频不存在', { exact: true })).toBeVisible()
    await page.waitForTimeout(750)
    await expect(page.getByText('视频不存在', { exact: true })).toBeVisible()
    await expect(page.getByText(`标题-${A}`, { exact: true })).toHaveCount(0)

    await navigateClient(page, A)
    await navigateClient(page, B)
    await navigateClient(page, C)
    await expect(page.getByRole('heading', { name: `标题-${C}` })).toBeVisible()
    await page.waitForTimeout(750)
    await expect(page.getByText(`标题-${A}`, { exact: true })).toHaveCount(0)
    await expect(page.getByText(`标题-${B}`, { exact: true })).toHaveCount(0)
  })

  test('restore 矩阵：已有记录总以服务端覆盖，新记录只补活跃任务', async ({ page }) => {
    const control = await setup(page)
    await page.goto(`/video/${B}`)
    await expect(page.getByRole('heading', { name: `标题-${B}` })).toBeVisible()

    const cases = [
      { name: '0 条', local: [], server: [], expected: [] },
      { name: '1 条已有 active→terminal', local: [{ id: 'a', status: 'running', poll_error: '旧错误' }], server: [{ id: 'a', status: 'completed' }], expected: [{ id: 'a', status: 'completed', poll_error: undefined }] },
      { name: '1 条已有 terminal→active', local: [{ id: 't', status: 'failed', poll_error: '旧错误' }], server: [{ id: 't', status: 'queued' }], expected: [{ id: 't', status: 'queued', poll_error: undefined }] },
      { name: '1 条新 active', local: [], server: [{ id: 'new-active', status: 'running' }], expected: [{ id: 'new-active', status: 'running' }] },
      { name: '1 条新 terminal 不进任务栏', local: [], server: [{ id: 'new-terminal', status: 'completed' }], expected: [] },
      {
        name: '多条混合已有/新建、active/terminal',
        local: [
          { id: 'old-active', status: 'running', poll_error: '旧错误' },
          { id: 'old-terminal', status: 'completed', poll_error: '旧错误' },
          { id: 'only-local', status: 'queued' },
        ],
        server: [
          { id: 'old-active', status: 'failed' },
          { id: 'old-terminal', status: 'running' },
          { id: 'new-active', status: 'queued' },
          { id: 'new-terminal', status: 'succeeded' },
        ],
        expected: [
          { id: 'old-active', status: 'failed', poll_error: undefined },
          { id: 'old-terminal', status: 'running', poll_error: undefined },
          { id: 'only-local', status: 'queued' },
          { id: 'new-active', status: 'queued' },
        ],
      },
    ]

    for (const scenario of cases) {
      control.state.restoreJobs = scenario.server
      const actual = await page.evaluate(async (local) => {
        const app = document.querySelector('#app').__vue_app__
        const pinia = Reflect.ownKeys(app._context.provides)
          .map((key) => app._context.provides[key])
          .find((value) => value?._s?.get?.('jobs'))
        const store = pinia._s.get('jobs')
        store.items.clear()
        for (const job of local) store.items.set(job.id, { ...job })
        await store.restore()
        return Array.from(store.items.values())
          .map(({ id, status, poll_error }) => ({ id, status, poll_error }))
          .sort((a, b) => a.id.localeCompare(b.id))
      }, scenario.local)
      expect(actual, scenario.name).toEqual([...scenario.expected].sort((a, b) => a.id.localeCompare(b.id)))
    }
  })

  test('轮询 502 后继续观察；切视频会清空选择和弹窗，旧任务完成不刷新新视频', async ({ page }) => {
    const control = await setup(page, { points: true })
    await page.goto(`/video/${A}`)
    await expect(page.getByRole('heading', { name: `标题-${A}` })).toBeVisible()

    await page.getByRole('button', { name: '类型化分析', exact: true }).click()
    const exportPicker = page.locator('.analysis-export-picker')
    await expect(exportPicker.getByRole('checkbox')).toBeChecked()

    await page.getByRole('button', { name: '观点' }).click()
    await page.getByRole('button', { name: '＋ 增补观点' }).click()
    await expect(page.getByRole('heading', { name: '增补观点' })).toBeVisible()

    await navigateClient(page, B)
    await expect(page.getByRole('heading', { name: `标题-${B}` })).toBeVisible()
    await expect(page.getByRole('heading', { name: '增补观点' })).toHaveCount(0)
    await page.getByRole('button', { name: '类型化分析', exact: true }).click()
    await expect(page.locator('.analysis-export-picker').getByText(`来源-${B}`)).toBeVisible()
    await expect(page.locator('.analysis-export-picker').getByText(`来源-${A}`)).toHaveCount(0)

    await page.getByRole('button', { name: '碰撞 PK' }).click()
    const pointChoices = page.locator('.cmp-point-list input[type="checkbox"]')
    await pointChoices.nth(0).check()
    await pointChoices.nth(1).check()
    await page.getByRole('button', { name: '发起比较' }).click()
    await expect(pointChoices.nth(0)).not.toBeChecked()
    await expect(pointChoices.nth(1)).not.toBeChecked()
    expect(control.state.comparisonPosts).toBe(1)
    await expect(page.getByText('运行中 1 个任务', { exact: true })).toBeVisible()

    await navigateClient(page, C)
    await expect(page.getByRole('heading', { name: `标题-${C}` })).toBeVisible()
    await expect(page.locator('.cmp-point-list input:checked')).toHaveCount(0)

    await expect.poll(() => control.jobReads.get('/api/jobs/comparison-A') || 0).toBe(1)
    await expect(page.getByText('连接暂时不可用，仍在自动重试').first()).toBeVisible({ timeout: 3500 })
    await expect(page.getByText('连接暂时不可用，仍在自动重试')).toHaveCount(0, { timeout: 6500 })
    await expect(page.getByText('暂无运行中任务', { exact: true })).toBeVisible({ timeout: 6500 })
    expect(control.jobReads.get('/api/jobs/comparison-A')).toBe(3)
    expect(control.state.comparisonPosts).toBe(1)
    expect(control.detailReads.get(C)).toBe(1)
  })

  test('J21：A 的审核任务完成前切到 B，不得在 B 打开 A 的弹窗或写入错误；回到 A 可重试同一批次', async ({ page }) => {
    const control = await setup(page, { reviewJob: true })
    await page.goto(`/video/${A}`)
    await expect(page.getByRole('heading', { name: `标题-${A}` })).toBeVisible()
    await page.getByRole('button', { name: '类型化分析', exact: true }).click()
    await page.getByRole('button', { name: '用户自制 · 测试用户' }).click()
    await expect(page.getByRole('button', { name: '审核观点卡' })).toBeVisible()

    await page.getByRole('button', { name: '审核观点卡' }).click()
    await expect.poll(() => control.state.reviewPosts).toBe(1)
    await navigateClient(page, B)
    await expect(page.getByRole('heading', { name: `标题-${B}` })).toBeVisible()
    // jobStore 的轮询间隔为两秒；让 A 的已完成回调真实执行，验证其被路由守卫静默丢弃。
    await page.waitForTimeout(2500)
    await expect(page.getByRole('dialog', { name: '审核观点卡' })).toHaveCount(0)
    await expect(page.getByText('审核草稿生成失败：', { exact: false })).toHaveCount(0)
    await expect(page.getByText(`标题-${A}`, { exact: true })).toHaveCount(0)

    await navigateClient(page, A)
    await expect(page.getByRole('heading', { name: `标题-${A}` })).toBeVisible()
    await page.getByRole('button', { name: '类型化分析', exact: true }).click()
    await page.getByRole('button', { name: '用户自制 · 测试用户' }).click()
    await page.getByRole('button', { name: '审核观点卡' }).click()
    await expect.poll(() => control.state.reviewPosts).toBe(2)
    await expect(page.getByRole('dialog', { name: '审核观点卡' })).toBeVisible({ timeout: 3500 })
    await expect(page.getByText('没有需要审核的观点卡，已完成')).toBeVisible()
  })

  test('详情页：官方完成锁定、用户类型化独立、段落总结和 2×2 概览在桌面与 375px 可操作', async ({ page }) => {
    await page.addInitScript(() => {
      localStorage.setItem('blih_byok_mode', 'platform')
      localStorage.setItem('blih_byok', JSON.stringify({ vendor: 'openai', model: 'gpt-test', key: 'secret' }))
    })
    const control = await setup(page, { customFlow: true, completedOfficial: true, quickForA: true })
    await page.goto(`/video/${A}`)
    await expect(page.getByRole('heading', { name: `标题-${A}` })).toBeVisible()
    await expect(page.locator('.overview-fixed-grid > .overview-card')).toHaveCount(4)

    await page.getByRole('button', { name: '标准化分析', exact: true }).click()
    await expect(page.getByRole('button', { name: '官方分析已完成' })).toBeDisabled()
    await expect(page.getByText('已完成', { exact: true }).first()).toBeVisible()

    await page.getByRole('button', { name: '类型化分析', exact: true }).click()
    const custom = page.locator('.custom-typed-card')
    await expect(custom).toBeVisible()
    await expect(custom.getByText('平台模型 · mimo-v2.5')).toBeVisible()
    await custom.getByRole('button', { name: '开始自定义分析' }).click()
    await custom.getByLabel('版本名称').fill('我的测试视角')
    await custom.getByLabel('Prompt / 写作要求').fill('重点解释证据与风险。')
    await custom.getByRole('button', { name: '生成非官方分析' }).click()
    await expect.poll(() => control.state.customPayload?.name).toBe('我的测试视角')
    expect(control.state.customPayload).toMatchObject({ mindset: '重点解释证据与风险。' })

    await page.getByRole('button', { name: '段落总结', exact: true }).click()
    await expect(page.getByRole('button', { name: '段落总结已完成' })).toBeDisabled()
    await navigateClient(page, B)
    await page.getByRole('button', { name: '段落总结', exact: true }).click()
    await page.getByRole('button', { name: '生成段落总结（仿 B 站结构）' }).click()
    await expect.poll(() => control.state.paragraphPosts).toBe(1)

    await navigateClient(page, A)
    await page.getByRole('button', { name: '概览', exact: true }).click()
    await page.setViewportSize({ width: 375, height: 720 })
    const cardBoxes = await page.locator('.overview-fixed-grid > .overview-card').evaluateAll((cards) => cards.map((card) => {
      const box = card.getBoundingClientRect()
      return { left: box.left, top: box.top, width: box.width }
    }))
    expect(cardBoxes[0].top).toBe(cardBoxes[1].top)
    expect(cardBoxes[2].top).toBe(cardBoxes[3].top)
    expect(cardBoxes[0].width).toBeGreaterThan(100)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  })

  test('段落总结把后端字幕错误显示为可读提示', async ({ page }) => {
    await setup(page, { paragraphErrorCode: 'no_subtitle' })
    await page.goto(`/video/${B}`)
    await page.getByRole('button', { name: '段落总结', exact: true }).click()
    await page.getByRole('button', { name: '生成段落总结（仿 B 站结构）' }).click()
    await expect(page.getByText('缺少字幕，暂时无法生成段落总结。')).toBeVisible()
  })

  test('概览段落总结卡与正文共用有效来源：官方、项目和空内容', async ({ page }) => {
    await setup(page, { quickByBvid: { [A]: 'official', [B]: 'project' } })
    await page.goto(`/video/${A}`)
    const officialCard = page.locator('.overview-card.paragraph-card')
    await expect(officialCard.getByText('官方概要：这份内容来自 B 站已有摘要。')).toBeVisible()
    await expect(officialCard.getByText('暂无段落总结')).toHaveCount(0)
    await page.getByRole('button', { name: '段落总结', exact: true }).click()
    await expect(page.getByRole('button', { name: '生成段落总结（仿 B 站结构）' })).toBeEnabled()

    await navigateClient(page, B)
    await page.getByRole('button', { name: '概览', exact: true }).click()
    const projectCard = page.locator('.overview-card.paragraph-card')
    await expect(projectCard.getByText('00:10 项目段落')).toBeVisible()
    await expect(projectCard.getByText('暂无段落总结')).toHaveCount(0)
    await page.getByRole('button', { name: '段落总结', exact: true }).click()
    await expect(page.getByRole('button', { name: '段落总结已完成' })).toBeDisabled()

    await navigateClient(page, C)
    await page.getByRole('button', { name: '概览', exact: true }).click()
    const emptyCard = page.locator('.overview-card.paragraph-card')
    await expect(emptyCard.getByText('暂无段落总结')).toBeVisible()
  })

  test('只有 paragraph_summary 时仍保留段落总结入口', async ({ page }) => {
    await setup(page, { quickByBvid: { [A]: 'official' }, paragraphOnlyBvids: [A] })
    await page.goto(`/video/${A}`)
    await expect(page.getByRole('button', { name: '段落总结', exact: true })).toBeVisible()
    await page.getByRole('button', { name: '段落总结', exact: true }).click()
    const original = page.getByText('查看原始摘要全文 · B站官方')
    await expect(original).toBeVisible()
    await expect(page.getByText('官方概要：这份内容来自 B 站已有摘要。')).toBeHidden()
    await original.click()
    await expect(page.getByText('官方概要：这份内容来自 B 站已有摘要。')).toBeVisible()
  })
})
