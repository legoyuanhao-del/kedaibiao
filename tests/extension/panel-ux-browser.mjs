// 用独立的无头 Chromium 加载真实插件。网络返回合成资料，存储与跨页通知使用 Chrome 本身。
import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../../', import.meta.url))
const { chromium, expect } = createRequire(path.join(root, 'web/package.json'))('@playwright/test')
const extension = path.join(root, 'extension')
const output = process.env.EXT_UX_SCREENSHOTS
const context = await chromium.launchPersistentContext('', {
  channel:'chromium', headless:true, executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
  args:[`--disable-extensions-except=${extension}`, `--load-extension=${extension}`, '--disable-background-networking'],
})
try {
  if (output) await mkdir(output, {recursive:true})
  async function capture(locator, name) {
    if (output) await locator.screenshot({path:path.join(output,name + '.png'), animations:'disabled'})
  }
  const worker = context.serviceWorkers()[0] || await context.waitForEvent('serviceworker')
  const optionsUrl = new URL('options.html',worker.url()).href
  await worker.evaluate(() => {
    self.fetch = async (url, init) => {
      const u = new URL(url)
      if (init?.method && init.method !== 'GET') throw Error('测试只读')
      if (u.pathname === '/api/auth-status') return Response.json({public_accounts_enabled:false})
      if (u.pathname.endsWith('/detail')) return Response.json({
        video:{bvid:'BV1A12345678', page_number:Number(u.searchParams.get('p')), cid:11, id:1},
        safety_refusals: u.searchParams.get('p') === '2' ? { analysis:true } : {},
        formal_summary:{content_markdown:'先观察叶片，再了解它怎样吸收光能。'},
        analyses:[{id:1,content_markdown:'# 叶片怎样利用阳光\n\n叶绿体吸收光能，植物利用这些能量合成有机物。'}],
        paragraph_summary:{overview:'叶片吸收光能。'}, transcript:{content_text:'阳光照到叶片。'},
        motion_status:{schema:'extension-motion-status/v2',availability:'none',dynamic:[],fixed:[]},
      })
      throw Error('当前测试未提供该资料')
    }
    return chrome.storage.local.set({panelHeightMode:'620'})
  })
  await context.route('https://**/*', route => {
    if (route.request().resourceType() === 'document' && route.request().url().startsWith('https://www.bilibili.com/video/')) {
      return route.fulfill({contentType:'text/html; charset=utf-8',body:'<!doctype html><html lang="zh"><meta charset="utf-8"><title>叶片怎样利用阳光</title><body><h1>叶片怎样利用阳光</h1></body></html>'})
    }
    return route.abort()
  })
  const options = await context.newPage()
  await options.setViewportSize({width:380,height:620})
  await options.goto(optionsUrl)
  const slider = options.locator('#panelBodyHeight')
  await expect(slider).toHaveValue('620')
  assert.equal(await worker.evaluate(async () => (await chrome.storage.local.get('panelBodyHeight')).panelBodyHeight),620)
  await options.getByRole('button',{name:'恢复默认',exact:true}).click()
  await expect(options.locator('#panelBodyHeightValue')).toHaveText('460 px · 标准')
  assert.equal(await options.locator('select').count(),0)
  const order = options.locator('.priority-row')
  const keys = () => order.evaluateAll(rows => rows.map(row => row.dataset.key))
  await order.nth(4).dragTo(order.nth(1))
  assert.deepEqual(await keys(),['analysis','motion','model','official','transcript'])
  await options.getByRole('button',{name:'上移重点动画'}).click()
  await expect(order.first()).toHaveAttribute('data-key','motion')
  await options.reload()
  await expect(order.first()).toHaveAttribute('data-key','motion')
  await options.getByRole('button',{name:'恢复默认顺序'}).click()
  await expect(order.first()).toHaveAttribute('data-key','analysis')
  await capture(options.locator('body'),'options-appearance')
  await options.getByRole('tab',{name:'账号与功能'}).click()
  await expect(options.locator('#accountStatus')).toContainText('账号暂未开放')
  await expect(options.locator('#beginConnect')).toBeDisabled()
  await capture(options.locator('body'),'options-account')
  await options.getByRole('tab',{name:'关于',exact:true}).click()
  await expect(options.locator('#versionText')).toHaveText('0.1.56')
  await expect(options.locator('#feedbackForm')).toBeVisible()
  await capture(options.locator('body'),'options-about')
  for (const [hash,pane] of [['settings','appearance'],['account','account'],['about','about'],['contact','about'],['appearance','appearance']]) {
    await options.goto(optionsUrl + '#' + hash)
    await expect(options.locator('[data-tab="'+pane+'"]')).toHaveAttribute('aria-selected','true')
    if (hash === 'contact') await expect(options.locator('#feedbackMessage')).toBeFocused()
  }
  const video = await context.newPage()
  await video.goto('https://www.bilibili.com/video/BV1A12345678')
  const panel = video.locator('#blih-panel')
  await expect(panel.locator('.blih-tabs .on')).toHaveAttribute('data-primary','analysis')
  await expect(panel.locator('#blih-video-title')).toContainText('叶片怎样利用阳光')
  await expect(panel.locator('.blih-body')).toContainText('叶绿体吸收光能')
  assert.equal(await panel.locator('select,iframe').count(),0)
  await panel.hover()
  const colors = ['rgb(99, 105, 112)','rgb(46, 111, 142)','rgb(166, 106, 20)','rgb(168, 74, 94)','rgb(156, 82, 33)']
  for (const [i, color] of colors.entries()) await expect(panel.locator('[data-primary]').nth(i)).toHaveCSS('color',color)
  await expect(panel.locator('.blih-tabs .on')).toHaveCSS('background-color','rgb(255, 255, 255)')
  await expect(panel.locator('.blih-tabs .on')).toHaveCSS('border-bottom-color',colors[3])
  await panel.locator('[data-primary=transcript]').hover()
  await expect(panel.locator('[data-primary=transcript]')).toHaveCSS('background-color','rgb(235, 243, 247)')
  await panel.locator('.blih-video-context').hover()
  await capture(panel,'panel-warm-tabs')
  await options.getByRole('radio',{name:'经典粉蓝'}).check()
  await expect(panel).toHaveAttribute('data-theme','classic')
  await panel.locator('.blih-menu > summary').click()
  await panel.locator('#blih-panel-height').click()
  const modalSlider = video.locator('#blih-panel-height-range')
  await slider.focus()
  await slider.press('ArrowRight')
  await expect(modalSlider).toHaveValue('470')
  await modalSlider.focus()
  await modalSlider.press('End')
  await expect(slider).toHaveValue('800')
  await expect(panel).toHaveAttribute('data-preferred-body-height','800')
  await modalSlider.press('Escape')
  await options.getByRole('button',{name:'上移全文梳理'}).click()
  await expect(panel.locator('.blih-tabs .on')).toHaveAttribute('data-primary','analysis')
  await video.evaluate(() => { history.pushState({},'', '?p=2'); window.dispatchEvent(new PopStateEvent('popstate')) })
  await expect(panel.locator('.blih-tabs .on')).toHaveAttribute('data-primary','model')
  await expect(panel.locator('.blih-body')).toContainText('先观察叶片')
  await panel.locator('.blih-menu > summary').click()
  const opened = context.waitForEvent('page')
  await panel.locator('#blih-contact').click()
  const contact = await opened
  await expect(contact.locator('#feedbackMessage')).toBeFocused()
  await expect(contact.locator('#feedbackVideoText')).toHaveText('BV1A12345678_p2')
  await expect(contact.locator('#feedbackVideo')).not.toBeChecked()
  const appealPage = context.waitForEvent('page')
  await panel.locator('#blih-special').click()
  const appeal = await appealPage
  await expect(appeal.locator('#feedbackMessage')).toBeFocused()
  await expect(appeal.locator('#feedbackVideo')).toBeChecked()
  console.log('真实扩展在无头 Chromium 通过 380px 设置、拖拽、跨页同步、颜色、分P及联系作者入口检查')
} finally {
  await context.close()
}
