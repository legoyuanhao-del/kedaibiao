import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import { runInNewContext } from 'node:vm'
import { accountCenterTab, accountDisplayName, formatAccountDate, maskedAccountIdentity } from '../../web/src/auth/accountPresentation.js'
import { STATUS_LABELS } from '../../web/src/config/library.js'
import { videoPath } from '../../web/src/utils/videoLinks.js'

const require = createRequire(new URL('../../web/package.json', import.meta.url))
const { computed, nextTick, reactive, ref, watch } = require('vue')
const read = path => readFileSync(new URL('../../web/src/' + path, import.meta.url), 'utf8')
const source = path => read(path).split('<script setup>')[1].split('</script>')[0].replace(/^import .*\n/gm, '')
const evaluate = (path, context, exposed) => runInNewContext(
  source(path) + '\n;({' + exposed + '})', { computed, ref, watch, clearTimeout, setTimeout, ...context },
)

test('默认分析页、旧插件链接、兑换返回与主动切页均保留对应位置信息', () => {
  assert.equal(accountCenterTab({ hash: '', query: {} }), 'articles')
  assert.equal(accountCenterTab({ hash: '', query: {} }, true), 'settings')
  const query = { tab: 'account', plugin_connect: '1', state: 'old-nonce' }
  assert.equal(accountCenterTab({ hash: '#plugin-connection', query }), 'credits')
  assert.equal(accountCenterTab({ hash: '', query }), 'credits')
  assert.equal(accountCenterTab({ hash: '', query: { ...query, tab: 'settings' } }), 'settings')
  const original = { hash: '#voucher-redeem', query: { returnTo: '/video/BV1Jv4y1g7cN?p=2&tab=analysis' } }
  assert.equal(accountCenterTab(original), 'credits')
  const settings = evaluate('views/AccountView.vue', {
    useTheme: () => ({}), useCoverPreference: () => ({}), useAuthStore: () => ({ user: { id: 29 } }),
    useRoute: () => original, useRouter: () => ({}), onMounted() {}, onUnmounted() {},
  }, 'tabLocation')
  const next = settings.tabLocation('settings')
  assert.equal(next.query.returnTo, original.query.returnTo)
  assert.equal(next.hash, '')
  assert.equal(next.query.tab, 'settings')
  const template = read('views/AccountView.vue')
  assert.match(template, /v-show="activeTab === 'credits'"/, '切换页签不卸载兑换与授权组件')
  assert.match(template, /:key="pluginKey"/, '页签变化不重建插件授权')
})

test('手机号和邮箱统一读取名称偏好，真实写入成功才更新顶部展示', async () => {
  const phone = { id: 29, phone_masked: '138****01', username: 'stable_login', nickname: '原称呼', display_pref: 'register', bili_name: 'UP 测试账号' }
  assert.equal(accountDisplayName(phone), phone.phone_masked)
  assert.equal(maskedAccountIdentity({ email: 'person@example.invalid' }), 'p***@example.invalid')
  assert.equal(maskedAccountIdentity({ ...phone, email: 'person@example.invalid' }), phone.phone_masked)
  assert.equal(accountDisplayName({ ...phone, display_pref: 'bili' }), phone.bili_name)
  assert.equal(accountDisplayName({ ...phone, display_pref: 'nickname' }), phone.nickname)

  const auth = reactive({ user: { ...phone } })
  const calls = []
  let fail = false
  const view = evaluate('views/AccountView.vue', {
    useTheme: () => ({}), useCoverPreference: () => ({}), useAuthStore: () => auth,
    useRoute: () => ({ query: {} }), useRouter: () => ({}), onMounted() {}, onUnmounted() {}, accountDisplayName,
    updateNickname: async nickname => { calls.push(['nickname', nickname]); return { ok: true, nickname } },
    updateDisplayPref: async display_pref => { calls.push(['preference', display_pref]); if (fail) throw new Error('fixture'); return { ok: true, display_pref } },
  }, 'nickname, displayName, saveProfile, profileError, profileNotice')
  view.nickname.value = ' 仓鼠 '
  fail = true
  await view.saveProfile('nickname', true)
  assert.equal(view.displayName.value, phone.phone_masked)
  assert.match(view.profileError.value, /昵称已保存，名称显示未确认/)
  assert.equal(auth.user.username, phone.username)
  fail = false
  await view.saveProfile('nickname')
  assert.equal(view.displayName.value, '仓鼠')
  assert.deepEqual(calls, [['nickname', '仓鼠'], ['preference', 'nickname'], ['preference', 'nickname']])
  await view.saveProfile('bili')
  assert.equal(view.displayName.value, phone.bili_name)
  assert.match(read('components/UserMenu.vue'), /accountDisplayName\(auth.user\)/)
})

test('只按本人三种贡献请求筛选，同分 P 五个链接保留，迟到结果不会覆盖新条件', async () => {
  const props = reactive({ userId: 29, active: true })
  const requests = []
  const view = evaluate('components/account/AccountArticles.vue', {
    defineProps: () => props, onUnmounted() {},
    accountArticles: params => new Promise(resolve => requests.push({ params, resolve })),
  }, 'filters, scope, page, input, result, chooseScope, search, chipLabel')
  const row = {
    bvid: 'BV1Jv4y1g7cN', page_number: 2, video_key: 'BV1Jv4y1g7cN_p2',
    has_quick_summary: true, has_transcript: true, has_formal_summary: false, has_analysis: true, has_motion: true,
    mine: ['analysis'], previous: ['motion'],
  }
  assert.deepEqual(Array.from(view.filters, ([key]) => key), ['all', 'formal', 'analysis', 'motion'])
  assert.equal(requests[0].params.scope, 'all')
  view.chooseScope('analysis')
  await nextTick()
  assert.equal(requests[1].params.scope, 'analysis')
  view.input.value = ' 更新 '
  view.search()
  await nextTick()
  assert.deepEqual({ ...requests[2].params }, { scope: 'analysis', q: '更新', page: 1, page_size: 20 })
  requests[2].resolve({ items: [row], total: 21, page: 1, page_size: 20, counts: { all: 21, analysis: 21 } })
  requests[1].resolve({ items: [], total: 0 })
  requests[0].resolve({ items: [], total: 0 })
  await new Promise(setImmediate)
  assert.equal(view.result.value.items[0].video_key, row.video_key)
  view.page.value = 2
  await nextTick()
  assert.equal(requests[3].params.page, 2)
  for (const chip of STATUS_LABELS) assert.equal(videoPath(row, { tab: chip.key }), '/video/' + row.bvid + '?p=2&tab=' + chip.key)
  assert.match(view.chipLabel(row, STATUS_LABELS[2]), /梳理，暂无内容/)
  assert.match(view.chipLabel(row, STATUS_LABELS[3]), /我发起并已完成/)
  assert.match(view.chipLabel(row, STATUS_LABELS[4]), /我曾完成旧版/)
  const template = read('components/account/AccountArticles.vue')
  assert.match(template, /videoPath\(row, \{ tab: 'formal' \}\)/)
  assert.match(template, /videoPath\(row, \{ tab: label.key \}\)/)
  assert.match(template, /item.refunded_credits > 0/)
  props.active = false
  await nextTick()
})

test('按服务端给出的价格档位展示，缺少配置时看不到杜撰金额', () => {
  const props = reactive({ pricing: { configured: false } })
  const view = evaluate('components/account/AccountPricing.vue', { defineProps: () => props }, 'bands, tableReady')
  assert.equal(view.tableReady.value, false)
  props.pricing = {
    configured: true, standard_max_chars: 123, long_max_chars: 456,
    rows: [{ key: 'formal', amounts: [13, 39, 65] }, { key: 'motion', amounts: null }],
  }
  assert.equal(Boolean(view.tableReady.value), true)
  assert.deepEqual(Array.from(view.bands.value), ['≤ 123 字', '124 至 456 字', '＞ 456 字'])
  const template = read('components/account/AccountPricing.vue')
  assert.match(template, /number.format\(amount\)/)
  assert.match(template, /v-else colspan="3".*暂未开放/)
})

test('SQLite 秒级与微秒级流水时间都按 UTC 解析为当地时间', () => {
  const expected = new Date('2026-12-17T10:46:01.312Z').toLocaleString('zh-CN', { hour12: false })
  assert.equal(formatAccountDate('2026-12-17 10:46:01'), expected)
  assert.equal(formatAccountDate('2026-12-17 10:46:01.312526'), expected)
  assert.equal(formatAccountDate('2026-12-17T18:46:01+08:00'), expected)
  assert.equal(formatAccountDate('无效流水时间'), '')
})
