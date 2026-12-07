// 九类结构组件渲染验收（fixture 驱动，无需后端）。
// 样本：web/src/dev/analysis-components-fixture.json（docs/samples 同源副本）。
// 覆盖任务书 docs/task-kimi-component-render.md §7：九类渲染 / 挂载位置 / 两层嵌套 /
// failed / 指纹过期 / 旧格式降级 / 正文逐字不变 / 移动端不破版。
import { test, expect } from '@playwright/test'
import { readFileSync } from 'node:fs'

const fixture = JSON.parse(
  readFileSync(new URL('../src/dev/analysis-components-fixture.json', import.meta.url), 'utf-8'),
)

const NINE_TYPES = [
  'insight_card',
  'causal_chain',
  'timeline',
  'process_steps',
  'attribute_matrix',
  'role_relation',
  'evidence_check',
  'paired_cards',
  'concept_collection',
]

const full = fixture.samples[0]
const failed = fixture.samples[1]
const stale = fixture.samples[2]
const plain = fixture.samples[3]
const covReplace = fixture.samples.find((s) => s.id === 'fixture-coverage-replace')
const covInvalid = fixture.samples.find((s) => s.id === 'fixture-coverage-invalid')
const covOverlap = fixture.samples.find((s) => s.id === 'fixture-coverage-overlap')

async function openPreview(page, viewport) {
  if (viewport) await page.setViewportSize(viewport)
  await page.goto('/dev/components')
  await page.waitForSelector('.fixture-sample')
}

// 正文文本逐字校验：渲染出的 markdown 段文本拼接后应与原文一致（去掉 markdown 语法标记与空白差异）。
// 前提：组件只插入、不改正文（任务书 §5 红线）。
// 注意排除 .analysis-fold-toggle（6C 章节折叠按钮）：它是挂在标题里的 UI 控件，不是正文文本。
async function bodyTextEqualsSource(page, sampleId, markdown) {
  const text = await page.evaluate((sid) => {
    const root = document.querySelector(`[data-sample-id="${sid}"] .analysis-body`)
    if (!root) return null
    // 只取 markdown 正文段（.markdown-body），排除组件卡片与 meta；文本节点级遍历以剔除折叠按钮
    const parts = []
    for (const body of root.querySelectorAll(':scope > .markdown-body')) {
      const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT, {
        acceptNode: (n) =>
          n.parentElement && n.parentElement.closest('.analysis-fold-toggle')
            ? NodeFilter.FILTER_REJECT
            : NodeFilter.FILTER_ACCEPT,
      })
      let node
      while ((node = walker.nextNode())) parts.push(node.nodeValue)
    }
    return parts.join('')
  }, sampleId)
  const normalize = (s) => String(s || '').replace(/\s+/g, '')
  // 去掉源文里的 markdown 语法标记（标题 # 等），与渲染后纯文本对齐
  const stripped = markdown
    .split('\n')
    .map((line) => line.replace(/^#{1,6}\s+/, ''))
    .join('\n')
  expect(normalize(text)).toBe(normalize(stripped))
}

test.describe('结构组件渲染（桌面）', () => {
  test.beforeEach(async ({ page }) => {
    await openPreview(page, { width: 1280, height: 900 })
  })

  test('fixture-full：九类组件全部渲染', async ({ page }) => {
    const sample = page.locator('[data-sample-id="fixture-full"]')
    for (const type of NINE_TYPES) {
      await expect(sample.locator(`[data-component-type="${type}"]`).first()).toBeVisible()
    }
  })

  test('fixture-full：组件挂载在 anchor 指定章节附近', async ({ page }) => {
    // 因果链 anchor heading_path = ['一、核心设计原则', '2.1 缓存优先的代价']
    // → 卡片应出现在"2.1 缓存优先的代价"标题之后、下一个组件/章节之前
    const order = await page.evaluate(() => {
      const root = document.querySelector('[data-sample-id="fixture-full"] .analysis-body')
      const seq = []
      root.querySelectorAll(':scope > .markdown-body h3, :scope > [data-component-type]').forEach((el) => {
        seq.push(el.matches('[data-component-type]') ? `comp:${el.dataset.componentType}` : `h3:${el.textContent.trim()}`)
      })
      return seq
    })
    const headingIdx = order.findIndex((s) => s.includes('2.1 缓存优先的代价'))
    const chainIdx = order.indexOf('comp:causal_chain')
    expect(headingIdx).toBeGreaterThanOrEqual(0)
    expect(chainIdx).toBeGreaterThan(headingIdx)
    // concept_collection 固定末尾：是最后一个组件
    const comps = order.filter((s) => s.startsWith('comp:'))
    expect(comps[comps.length - 1]).toBe('comp:concept_collection')
  })

  test('fixture-full：两层嵌套——子卡片在 .cc-nested 内且从属于因果链第一环', async ({ page }) => {
    const nested = page.locator(
      '[data-sample-id="fixture-full"] [data-component-type="causal_chain"] .cc-nested [data-component-type="evidence_check"]',
    )
    await expect(nested.first()).toBeVisible()
    // 嵌套子卡不挤爆：子卡宽度不超过顶层卡片
    const widths = await page.evaluate(() => {
      const top = document.querySelector('[data-sample-id="fixture-full"] [data-component-type="causal_chain"]')
      const child = top.querySelector('.cc-nested [data-component-type="evidence_check"]')
      return { top: top.getBoundingClientRect().width, child: child.getBoundingClientRect().width }
    })
    expect(widths.child).toBeLessThanOrEqual(widths.top)
  })

  test('fixture-full：证据分级五种 status 徽章齐全', async ({ page }) => {
    const sample = page.locator('[data-sample-id="fixture-full"] [data-component-type="evidence_check"]').last()
    for (const label of ['已确证', '有支撑', '待核验', '有争议', '作者观点']) {
      await expect(sample.locator('.ev-badge', { hasText: label }).first()).toBeAttached()
    }
  })

  test('fixture-full：正文内容一字未改', async ({ page }) => {
    await bodyTextEqualsSource(page, 'fixture-full', full.content_markdown)
  })

  test('fixture-failed：status=failed 只渲正文，无组件无异常提示', async ({ page }) => {
    // 非 completed → 走现有 renderAnalysisRichBody 兜底（无 .markdown-body），但不得出现组件卡片
    const sample = page.locator('[data-sample-id="fixture-failed"]')
    await expect(sample.locator('.analysis-body')).toBeVisible()
    await expect(sample.locator('[data-component-type]')).toHaveCount(0)
    await expect(sample.locator('.analysis-body')).toContainText('结构化 pass 失败了')
  })

  test('fixture-stale：指纹过期只渲正文，不错位挂载', async ({ page }) => {
    const sample = page.locator('[data-sample-id="fixture-stale"]')
    await expect(sample.locator('.markdown-body')).toBeVisible()
    await expect(sample.locator('[data-component-type]')).toHaveCount(0)
    await expect(sample.locator('.analysis-body')).toContainText('正文已经变了')
  })

  test('fixture-plain：旧分析走现有渲染，无组件卡片', async ({ page }) => {
    const sample = page.locator('[data-sample-id="fixture-plain"]')
    await expect(sample.locator('[data-component-type]')).toHaveCount(0)
    await expect(sample.locator('.analysis-body')).toContainText('旧的一体式分析')
  })
})

// 只取渲染后 markdown 正文段（.markdown-body 直接子级）拼接文本，供 coverage 断言用。
// 同 bodyTextEqualsSource：剔除 6C 章节折叠按钮（.analysis-fold-toggle）的文本。
async function mdBodyText(page, sampleId) {
  const text = await page.evaluate((sid) => {
    const root = document.querySelector(`[data-sample-id="${sid}"] .analysis-body`)
    if (!root) return null
    const parts = []
    for (const body of root.querySelectorAll(':scope > .markdown-body')) {
      const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT, {
        acceptNode: (n) =>
          n.parentElement && n.parentElement.closest('.analysis-fold-toggle')
            ? NodeFilter.FILTER_REJECT
            : NodeFilter.FILTER_ACCEPT,
      })
      let node
      while ((node = walker.nextNode())) parts.push(node.nodeValue)
    }
    return parts.join('')
  }, sampleId)
  return String(text || '').replace(/\s+/g, '')
}

test.describe('coverage 替换正文', () => {
  test.beforeEach(async ({ page }) => {
    await openPreview(page, { width: 1280, height: 900 })
  })

  test('fixture-coverage-replace：被覆盖正文隐藏，全文核心洞见可作为轻量强调保留', async ({ page }) => {
    const sample = page.locator('[data-sample-id="fixture-coverage-replace"]')
    // 有合法 coverage 的流程卡替换正文；核心洞见不是关系卡，即使没有 coverage
    // 也按 anchor 轻量插入。实际生产数据仍由洞见语义规则保证它是全文提炼而非段落复读。
    await expect(sample.locator('[data-component-type="process_steps"]')).toHaveCount(1)
    await expect(sample.locator('[data-component-type="insight_card"]')).toHaveCount(1)
    const text = await mdBodyText(page, 'fixture-coverage-replace')
    // 被 coverage 覆盖的三步流程正文不再出现
    expect(text).not.toContain('第一步收集素材')
    expect(text).not.toContain('第三步训练模型')
    // 未覆盖部分完整保留
    expect(text).toContain('这段说明文字保留原样')
    expect(text).toContain('结尾段落同样保留原样')
    expect(text).toContain('三步流程')
    // 流程替身与全文洞见各渲染一次，流程正文不会因 anchor 再出现。
    await expect(sample.locator('[data-component-type]')).toHaveCount(2)
  })

  test('fixture-coverage-invalid：excerpt不一致→正文完整保留、完整新版关系卡隐藏', async ({ page }) => {
    const sample = page.locator('[data-sample-id="fixture-coverage-invalid"]')
    await expect(sample.locator('[data-component-type="process_steps"]')).toHaveCount(0)
    // 正文逐字不变（与原文全量比对）
    await bodyTextEqualsSource(page, 'fixture-coverage-invalid', covInvalid.content_markdown)
    const text = await mdBodyText(page, 'fixture-coverage-invalid')
    expect(text).toContain('先收集，再清洗，最后训练。'.replace(/\s+/g, ''))
  })

  test('fixture-coverage-overlap：第一个替换生效，重叠的第二个关系卡隐藏且其余正文不丢', async ({ page }) => {
    const sample = page.locator('[data-sample-id="fixture-coverage-overlap"]')
    await expect(sample.locator('[data-component-type="insight_card"]')).toHaveCount(1)
    await expect(sample.locator('[data-component-type="timeline"]')).toHaveCount(0)
    const text = await mdBodyText(page, 'fixture-coverage-overlap')
    // 第一个组件替换生效：甲段正文隐藏
    expect(text).not.toContain('甲段第一句唯一标识甲一')
    // 第二个组件 coverage 重叠作废：乙段、丙段正文都在
    expect(text).toContain('乙段唯一标识乙一')
    expect(text).toContain('丙段唯一标识丙一')
  })

  test('fixture-full 回归：无 coverage 的样本正文仍逐字不变', async ({ page }) => {
    await bodyTextEqualsSource(page, 'fixture-full', full.content_markdown)
    expect(covReplace).toBeTruthy()
    expect(covOverlap).toBeTruthy()
  })
})

test.describe('结构组件渲染（移动端 375px）', () => {
  test.beforeEach(async ({ page }) => {
    await openPreview(page, { width: 375, height: 800 })
  })

  test('fixture-full：九类可见且页面内容区无横向溢出', async ({ page }) => {
    const sample = page.locator('[data-sample-id="fixture-full"]')
    for (const type of NINE_TYPES) {
      await expect(sample.locator(`[data-component-type="${type}"]`).first()).toBeVisible()
    }
    // 注：全站顶部导航在 375px 下自身溢出（/library 同样如此，存量问题，不在本任务范围），
    // 这里只断言组件渲染所在的内容容器不溢出。
    const overflow = await page.evaluate(() => {
      const el = document.querySelector('.fixture-page')
      return el.scrollWidth - el.clientWidth
    })
    expect(overflow).toBeLessThanOrEqual(1)
  })

  test('fixture-full：嵌套子卡与属性矩阵不挤爆', async ({ page }) => {
    const widths = await page.evaluate(() => {
      const top = document.querySelector('[data-sample-id="fixture-full"] [data-component-type="causal_chain"]')
      const child = top.querySelector('.cc-nested [data-component-type="evidence_check"]')
      const matrix = document.querySelector('[data-sample-id="fixture-full"] [data-component-type="attribute_matrix"]')
      return {
        top: top.getBoundingClientRect().width,
        child: child.getBoundingClientRect().width,
        matrix: matrix.getBoundingClientRect().width,
        vw: document.documentElement.clientWidth,
      }
    })
    expect(widths.child).toBeLessThanOrEqual(widths.top)
    expect(widths.matrix).toBeLessThanOrEqual(widths.vw)
  })
})
