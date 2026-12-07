import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

const extension = new URL('../../extension/', import.meta.url)
const project = new URL('../../', import.meta.url)
const readExtension = (name) => readFile(new URL(name, extension), 'utf8')
const readWeb = (name) => readFile(new URL(`web/${name}`, project), 'utf8')
const oldNames = ['BILI VIDEO ANALYSIS', '啊B的视频分析站']

const [manifestText, options, content, index, layout, routes, exported, websiteBrand] = await Promise.all([
  readExtension('manifest.json'),
  readExtension('options.html'),
  readExtension('content.js'),
  readWeb('index.html'),
  readWeb('src/layouts/MainLayout.vue'),
  readWeb('src/router/index.js'),
  readWeb('src/utils/export.js'),
  readWeb('src/config/brand.js'),
])

const manifest = JSON.parse(manifestText)
assert.equal(manifest.version, '0.1.56')
assert.equal(manifest.name, '__MSG_extensionName__')
assert.equal(manifest.action.default_title, '__MSG_extensionName__')
assert.equal(manifest.default_locale, 'zh_CN')
const locales = await Promise.all(['en_US', 'zh_CN'].map(async (locale) => {
  const messages = JSON.parse(await readExtension(`_locales/${locale}/messages.json`))
  return [locale, messages]
}))
assert.equal(locales.find(([locale]) => locale === 'zh_CN')[1].extensionName.message, '课代表')
assert.match(locales.find(([locale]) => locale === 'zh_CN')[1].extensionDescription.message, /整理和解读/)
assert.equal(locales.find(([locale]) => locale === 'en_US')[1].extensionName.message, '课代表')
assert.match(options, /<title>课代表 设置<\/title>/)
assert.match(content, /class="blih-hover-head">课代表</)
assert.match(content, /aria-label="展开 课代表 面板"/)
assert.match(content, /重新加载 课代表 插件/)
assert.match(index, /<title>课代表<\/title>/)
assert.match(layout, /<span>{{ SITE_NAME }}<\/span>/)
assert.match(websiteBrand, /SITE_NAME = '课代表'/)
assert.doesNotMatch(routes, /component:.*LandingView/)
assert.match(exported, /本文件由 \$\{SITE_NAME\} 自动生成/)

for (const [name, source] of Object.entries({ manifestText, options, content, index, layout, routes, exported })) {
  for (const oldName of oldNames) {
    assert.equal(source.includes(oldName), false, `${name} 不应保留旧展示名：${oldName}`)
  }
}

console.log('product-brand-name PASS: 网站及网页导出为课代表，插件 v0.1.56 统一品牌')
