// Two loaded video scripts and the options page subscribe to the same storage events.
import assert from 'node:assert/strict'
import vm from 'node:vm'
import { readFileSync } from 'node:fs'
import { withSettings } from './fixtures/extension-scripts.mjs'

const source = file => readFileSync(new URL('../../extension/' + file, import.meta.url), 'utf8')
const manifest = JSON.parse(source('manifest.json'))
assert.deepEqual(manifest.permissions, ['storage'])
assert.deepEqual(manifest.host_permissions, [
  'https://www.bilibili.com/*', 'https://api.bilibili.com/*', 'https://*.hdslb.com/*', 'https://kedaibiao.legogogogo.cn/*',
])
assert.ok(!manifest.optional_host_permissions && !manifest.optional_permissions)
const bridge = manifest.content_scripts.find(entry => entry.js.includes('web_auth_bridge.js'))
assert.deepEqual(bridge.matches, ['https://kedaibiao.legogogogo.cn/me*'])
assert.equal(bridge.run_at, 'document_idle')
assert.equal(bridge.world || 'ISOLATED', 'ISOLATED')

const listeners = [], saved = { panelBodyHeight: 417 }
const storage = {
  local: {
    async get(defaults, cb) { const result = { ...defaults, ...saved }; cb?.(result); return result },
    async set(values) {
      const old = { ...saved }
      Object.assign(saved, values)
      const changes = Object.fromEntries(Object.entries(values).map(([key,newValue]) => [key, { oldValue:old[key], newValue }]))
      await Promise.all(listeners.map(fn => fn(changes, 'local')))
    },
    async remove() {},
  },
  onChanged: { addListener(fn) { listeners.push(fn) } },
}
const tick = () => new Promise(resolve => setImmediate(resolve))
function page(script) {
  const nodes = new Map()
  function node(key) {
    if (!nodes.has(key)) nodes.set(key, {
      dataset: {}, events: {}, style: { setProperty() {} }, classList: { toggle() {}, contains: () => false },
      querySelector: node, addEventListener(event, fn) { this.events[event] = fn },
    })
    return nodes.get(key)
  }
  const document = { readyState:'loading', querySelector:node, querySelectorAll:selector=>selector.includes('panelTheme') ? ['classic','warm-paper'].map(value=>Object.assign(node(value),{value})) : [], documentElement:node('html'), addEventListener() {} }
  const chrome = { storage, runtime:{getManifest:()=>manifest,sendMessage:async()=>({ok:true,data:{public_accounts_enabled:true}})},tabs:{query:async()=>[]} }
  const context = vm.createContext({ URL, Date, chrome, document, location:new URL('https://www.bilibili.com/video/BV1A12345678'), window:{addEventListener(){}, setInterval(){}}, setTimeout, clearTimeout })
  vm.runInContext(withSettings(source(script)), context)
  const run = code => vm.runInContext(code, context)
  if (script === 'content.js') {
    context.testPanel=node('panel')
    run('panel=testPanel;getPanelBodyHeightLimit=()=>800')
    run('restorePanelBodyHeight()')
  }
  return {node,run}
}
const options=page('options.js'), first=page('content.js'), second=page('content.js')
await tick()
assert.equal(first.node('panel').dataset.bodyHeight, '417')
assert.equal(options.node('#panelBodyHeight').value, '417')
const settings = vm.createContext({})
vm.runInContext(source('settings.js'), settings)
const prefs = raw => vm.runInContext(`panelPreferences(${JSON.stringify(raw)})`, settings)
for (const height of [320, 460, 620]) {
  assert.equal(prefs({ panelHeightMode: String(height) }).height, height)
}
for (const [raw, height] of [[null,460], [0,240], [999,800], ['bad',460], [417,417]]) {
  assert.equal(prefs({ panelBodyHeight: raw }).height, height)
}
assert.equal(prefs({panelHeightMode:'620', panelBodyHeight:417}).height,417)
await storage.local.set({panelBodyHeight:null, panelHeightMode:'620'})
await tick()
assert.equal(saved.panelBodyHeight,620)
const slider = options.node('#panelBodyHeight')
slider.value = '510'
await slider.events.input()
await tick()
for (const tab of [first,second]) assert.equal(tab.node('panel').dataset.bodyHeight, '510')
await options.node('#resetHeight').events.click()
await tick()
assert.equal(saved.panelBodyHeight,460)
for (const theme of ['classic','warm-paper']) {
  await options.node(theme).events.change()
  await tick()
  for (const tab of [first,second]) assert.equal(tab.node('panel').dataset.theme,theme)
  assert.equal(options.node('html').dataset.theme,theme)
}
await first.run('chrome.storage.local.set({panelTheme:"classic",panelBodyHeight:570})')
await tick()
assert.equal(second.node('panel').dataset.bodyHeight,'570')
assert.equal(options.node('classic').checked,true)
assert.equal(options.node('#panelBodyHeightValue').textContent,'570 px · 宽大')
const reopened=page('content.js')
await tick()
assert.equal(reopened.node('panel').dataset.theme,'classic')
assert.equal(reopened.node('panel').dataset.bodyHeight,'570')
console.log('旧高度迁移、边界、设置页和两个视频面板即时同步、恢复默认及重开面板通过。')
