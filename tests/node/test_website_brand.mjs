import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { SITE_NAME } from '../../web/src/config/brand.js'
import { zh } from '../../web/src/auth/zh.js'

const read = (path) => readFileSync(new URL(`../../web/${path}`, import.meta.url), 'utf8')

test('网页、登录和验证采用课代表，B 站保留为内容来源', () => {
  assert.equal(SITE_NAME, '课代表')
  assert.equal(zh.AUTH_PAGE_HEADER_TITLE_SIGN_IN_UP_TO_APP, SITE_NAME)
  assert.match(zh.EMAIL_VERIFICATION_LINK_CLICKED_DESC, /课代表账号|课代表 账号/)
  assert.match(zh.EMAIL_VERIFICATION_SEND_DESC_START, /课代表/)
  assert.match(read('src/auth/supertokens.js'), /appName: SITE_NAME, apiDomain: window\.location\.origin, websiteDomain: window\.location\.origin/)
  assert.match(read('index.html'), /<title>课代表<\/title>/)
  const layout = read('src/layouts/MainLayout.vue')
  assert.match(layout, /class="brand"[^>]+SITE_NAME/)
  assert.match(layout, /整理和解读 B 站知识视频/)
  assert.match(layout, /VITE_AUTHOR_HOMEPAGE\?\.trim\(\)/)
  assert.match(layout, /authorHomepage \|\| '\/support.html'/)
  assert.doesNotMatch(layout, /https?:\/\//)
})

test('公开合规页有独立第三方说明，互链使用当前域名', () => {
  for (const [name, title, link] of [
    ['privacy', '隐私政策', '/support.html'],
    ['support', '帮助与支持', '/privacy.html'],
  ]) {
    const html = read(`public/${name}.html`)
    assert.ok(html.includes(`<title>${title}｜课代表</title>`))
    assert.match(html, /整理和解读 B 站知识视频的独立第三方工具/)
    assert.ok(html.includes(`href="${link}"`))
    assert.doesNotMatch(html, /https?:\/\/|\b(?:[a-z0-9-]+\.)+cn\b|B\s?站课代表|内容费/)
  }
  assert.match(read('public/support.html'), /AI 处理费/)
})
