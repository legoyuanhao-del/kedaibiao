import assert from 'node:assert/strict'
import { webcrypto } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import { createContext, runInContext } from 'node:vm'
import { accountDestination, accountPageDestination, hasVerifiedIdentity, phoneLoginDestination, voucherTopUpDestination } from '../../web/src/auth/navigation.js'
import { ledgerEntryText } from '../../web/src/auth/accountPresentation.js'
import { boundedRecipes, reportAuthRequest } from '../../web/src/auth/officialRequest.js'
import { accountActionError } from '../../web/src/auth/securityOperation.js'
import { usernameError } from '../../web/src/auth/username.js'
import { zh } from '../../web/src/auth/zh.js'
import { SITE_NAME } from '../../web/src/config/brand.js'
import { analysisProgress, analysisSelection } from '../../web/src/utils/analysisRequest.js'

const require = createRequire(new URL('../../web/package.json', import.meta.url))
const { computed, nextTick, reactive, ref, watch } = require('vue')
const { createMemoryHistory, createRouter } = require('vue-router')
const read = path => readFileSync(new URL(`../../web/src/${path}`, import.meta.url), 'utf8')
function loadView(path, bindings, exposed) {
  const source = read(path).split('<script setup>')[1].split('</script>')[0].replace(/^import .*\n/gm, '')
  const context = createContext({
    computed, nextTick, reactive, ref, watch, crypto: webcrypto, onMounted: () => {}, onUnmounted: () => {},
    ...bindings,
  })
  runInContext(source + `\nglobalThis.subject = { ${exposed} };`, context)
  return context.subject
}

test('手机验证码表单验证输入、等待重发、替换挑战，并处理提交失败和重复点击', async () => {
  let clock = 1000, sendResult, sendFailure, verifyResult, verifyFailure
  const sends = [], verifications = [], events = []
  const form = loadView('components/PhoneLogin.vue', {
    Date: { now: () => clock },
    defineEmits: () => (...args) => events.push(args),
    useAuthStore: () => ({ restore: async () => true }),
    sendPhoneCode: async number => {
      sends.push(number)
      if (sendFailure) throw sendFailure
      return sendResult
    },
    verifyPhoneCode: async (...args) => {
      verifications.push(args)
      if (verifyFailure) throw verifyFailure
      return verifyResult
    },
  }, 'phone, code, challenge, expired, seconds, verifySeconds, now, send, verify')
  const advance = duration => { clock += duration * 1000; form.now.value = clock }

  form.phone.value = '0551-12345678'
  await form.send()
  assert.equal(sends.length, 0)
  form.phone.value = '+86 138 0000 0001'
  sendResult = { status: 'OK', challenge_id: 'first.challenge', expires_in: 120, resend_after: 60 }
  await Promise.all([form.send(), form.send()])
  assert.deepEqual(sends, ['13800000001'])
  assert.equal(form.seconds.value, 60)
  await form.send()
  assert.equal(sends.length, 1)

  form.code.value = '00000'
  await form.verify()
  assert.equal(verifications.length, 0)
  form.phone.value = '13900000001'
  assert.equal(form.challenge.value, null)
  assert.equal(form.code.value, '')
  form.phone.value = '13800000001'
  assert.equal(form.seconds.value, 60, '改回原号码也应继续等短信冷却')
  advance(60)
  sendResult = { status: 'OK', challenge_id: 'second.challenge', expires_in: 4, resend_after: 1 }
  await form.send()
  assert.equal(form.challenge.value.id, 'second.challenge')
  advance(4)
  assert.equal(form.expired.value, true)
  form.code.value = '000001'
  await form.verify()
  assert.equal(verifications.length, 0)

  sendFailure = { status: 429, retryAfter: 7, message: '请稍后重发' }
  await form.send()
  assert.equal(form.seconds.value, 7)
  advance(7)
  sendFailure = null
  sendResult = { status: 'OK', challenge_id: 'third.challenge', expires_in: 50, resend_after: 5 }
  await form.send()
  verifyFailure = { status: 429, retryAfter: 8, message: '请稍后验证' }
  form.code.value = '000002'
  await form.verify()
  assert.equal(form.verifySeconds.value, 8)
  form.code.value = '000003'
  await form.verify()
  assert.equal(verifications.length, 1)
  advance(8)
  verifyFailure = null
  verifyResult = { status: 'OK' }
  await Promise.all([form.verify(), form.verify()])
  assert.deepEqual(verifications, [
    ['13800000001', 'third.challenge', '000002'],
    ['13800000001', 'third.challenge', '000003'],
  ])
  assert.equal(events.filter(([name]) => name === 'signed-in').length, 1)
  advance(10)
  await form.send()
  verifyFailure = { code: 'AUTH_TIMEOUT' }
  form.code.value = '000004'
  await form.verify()
  assert.equal(form.challenge.value, null)
  assert.equal(events.filter(([name]) => name === 'uncertain').length, 1)
})

test('短信先到、发码回执丢失或迟到时，仍能直接输入并验证同一次请求', async () => {
  for (const mode of ['timeout', 'late', 'provider', 'denied']) {
    let resolve, reject, attempt
    const calls = [], events = []
    const form = loadView('components/PhoneLogin.vue', {
      defineEmits: () => name => events.push(name),
      useAuthStore: () => ({ restore: async () => true }),
      sendPhoneCode: (_, id) => {
        attempt = id
        return new Promise((yes, no) => { resolve = yes; reject = no })
      },
      verifyPhoneCode: async (...args) => calls.push(args),
    }, 'phone, code, challenge, seconds, send, verify, error')
    form.phone.value = '13800000001'
    const sending = form.send()
    form.code.value = '001234'
    if (mode === 'late') await form.verify()
    if (mode === 'timeout') reject({ code: 'AUTH_TIMEOUT' })
    else if (mode === 'denied') reject({ status: 503, message: '发送失败' })
    else resolve({ challenge_id: 'real.challenge', expires_in: 290, resend_after: 60, delivery_pending: true })
    await sending
    await form.verify()
    if (mode === 'denied') {
      assert.equal(calls.length, 0)
      assert.equal(form.challenge.value, null)
      continue
    }
    assert.match(attempt, /^[0-9a-f]{32}$/)
    assert.deepEqual(calls, [['13800000001', mode === 'provider' ? 'real.challenge' : 'retry:' + attempt, '001234']])
    assert.equal(form.challenge.value, null)
    assert.equal(events.filter(name => name === 'signed-in').length, 1)
    assert.ok(form.seconds.value > 0)
  }
  assert.doesNotMatch(read('components/PhoneLogin.vue'), /<template v-if="challenge">/)
})

test('仅在手机号服务明确打开时显示，同时保留邮箱和原始登录目标', async () => {
  const article = '/video/demo?tab=motion#request'
  const plugin = '/me?plugin_connect=1&state=fixture#plugin-connection'
  const route = reactive({ path: '/auth', query: { redirect: article } })
  const auth = reactive({ accountsClosed: false, user: { id: 3, phone_masked: '138****0001', identity_verified: true, email_verified: false } })
  const destinations = []
  const page = loadView('views/AuthView.vue', {
    useRoute: () => route, useAuthStore: () => auth,
    useRouter: () => ({ replace: path => destinations.push(path) }),
    accountDestination, accountPageDestination, phoneLoginDestination,
  }, 'service, showPhone, showEmail, finishPhoneLogin')

  page.service.value = { login_available: true }
  assert.equal(page.showPhone.value, false, '旧服务缺少字段时保持邮箱入口')
  assert.equal(page.showEmail.value, true)
  page.service.value = { login_available: false, registration_available: false, phone_available: true }
  assert.equal(page.showPhone.value, true)
  assert.equal(page.showEmail.value, false)
  page.service.value = { login_available: true, registration_available: false, phone_available: true }
  assert.equal(page.showPhone.value, true)
  route.query.show = 'signup'
  assert.equal(page.showPhone.value, true, '旧邮箱注册书签应直接打开手机注册')
  page.service.value.registration_available = true
  assert.equal(page.showEmail.value, true)
  page.service.value.registration_available = false
  delete route.query.show
  route.query.method = 'email'
  assert.equal(page.showPhone.value, false)
  assert.equal(page.showEmail.value, true)
  route.path = '/auth/verify-email'
  delete route.query.method
  assert.equal(page.showPhone.value, false)
  assert.equal(page.showEmail.value, true)
  route.path = '/auth'
  await page.finishPhoneLogin()
  route.query = { returnTo: plugin }
  await page.finishPhoneLogin()
  assert.deepEqual(destinations, [article, plugin])
  auth.accountsClosed = true
  assert.equal(page.showPhone.value, false)
  assert.equal(page.showEmail.value, false)
  assert.equal(hasVerifiedIdentity({ email_verified: true }), true)
  assert.equal(hasVerifiedIdentity({ identity_verified: false, email_verified: true }), false)
  assert.equal(phoneLoginDestination('//untrusted.invalid', auth.user), '/me')
})

test('手机号账号不展示邮箱安全选项，兑换后等待旧加载再重读账户流水', async () => {
  const auth = reactive({ user: { id: 3, phone_masked: '138****0001', identity_verified: true, email_verified: false, credits: 12 } })
  const route = { hash: '#voucher-redeem', query: {} }
  let resolveFirst, callCount = 0, fail = false
  let mount, scrolled
  const view = loadView('views/AccountView.vue', {
    useTheme: () => ({}), useCoverPreference: () => ({}), useAuthStore: () => auth,
    useRoute: () => route, useRouter: () => ({}),
    onMounted: callback => { mount = callback }, setInterval: () => {},
    document: { getElementById: id => ({ scrollIntoView: options => { scrolled = [id, options.block] } }) },
    account: () => {
      callCount += 1
      if (callCount === 1) return new Promise(resolve => { resolveFirst = resolve })
      return fail ? Promise.reject(new Error('读取失败')) : Promise.resolve({ wallet: { available: 23, entries: ['new'] } })
    },
  }, 'hasEmail, phoneMasked, availableBalance, load, refreshVoucherAccount, data')
  assert.equal(view.hasEmail.value, false)
  assert.equal(view.phoneMasked.value, '138****0001')
  assert.equal(view.availableBalance.value, 12, '登录确认后先使用 me 返回的余额')
  assert.match(read('views/AccountView.vue'), /<details v-if="hasEmail && !pendingSecurity"/)
  assert.match(read('views/AccountView.vue'), /<VoucherRedeem :refresh-account="refreshVoucherAccount"/)
  assert.equal(ledgerEntryText({ entry_type: 'admin_adjust', billing_key: 'signup_bonus:3' }, 3, true), '手机号验证赠分')

  const initial = view.load()
  mount()
  assert.deepEqual(scrolled, ['voucher-redeem', 'start'])
  route.hash = '#plugin-connection'
  scrolled = null
  mount()
  assert.equal(scrolled, null, '插件授权位置由原来组件处理')
  const refreshed = view.refreshVoucherAccount()
  assert.equal(callCount, 1)
  resolveFirst({ wallet: { available: 1, entries: [] } })
  assert.equal(await initial, true)
  assert.equal(await refreshed, true)
  assert.equal(callCount, 2)
  assert.deepEqual(view.data.value.wallet, { available: 23, entries: ['new'] })
  assert.equal(view.availableBalance.value, 23)
  fail = true
  assert.equal(await view.refreshVoucherAccount(), false)
  assert.equal(auth.user.id, 3)
  assert.equal(view.data.value.wallet.available, 23)
})

test('兑换入口只在已验证且所选请求明确积分不足时出现，并保留视频页签和锚点', async () => {
  const auth = { isLoggedIn: true, accountsClosed: false, user: { identity_verified: true, email_verified: false } }
  const article = '/video/demo?p=3&tab=motion#chapter-2'
  const link = voucherTopUpDestination(article, auth, '积分不足。', 0, 10)
  assert.deepEqual(link, { path: '/me', query: { returnTo: article }, hash: '#voucher-redeem' })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/me', component: {} }, { path: '/video/:key', component: {} }],
  })
  const accountRoute = router.resolve(router.resolve(link).fullPath)
  assert.equal(accountRoute.query.returnTo, article)
  assert.equal(accountRoute.hash, '#voucher-redeem')
  assert.equal(phoneLoginDestination(accountRoute.fullPath, auth.user), accountRoute.fullPath)
  assert.equal(voucherTopUpDestination(article, { ...auth, user: { email_verified: true } }, '积分不足', 0, 1).path, '/me')
  assert.equal(voucherTopUpDestination(article, { ...auth, user: { identity_verified: false } }, '积分不足', 0, 1), null)
  assert.equal(voucherTopUpDestination(article, { ...auth, user: { identity_verified: true, username_required: true } }, '积分不足', 0, 1), null)
  assert.equal(voucherTopUpDestination(article, { ...auth, accountsClosed: true }, '积分不足', 0, 1), null)
  assert.equal(voucherTopUpDestination(article, auth, '已有结果，直接阅读', 0, 1), null)
  assert.equal(voucherTopUpDestination(article, auth, '积分不足', 10, 10), null)
  assert.equal(voucherTopUpDestination(article, auth, '积分不足', null, 10), null)
  assert.equal(voucherTopUpDestination('/video/demo?token=hidden', auth, '积分不足', 0, 1), null)
  assert.equal(voucherTopUpDestination('/me?plugin_connect=1#plugin-connection', auth, '积分不足', 0, 1), null)
})

test('返回文章会重读三种申请报价，兑换跳转不会发起付费请求', async () => {
  const auth = { isLoggedIn: true, accountsClosed: false, accountActionsReady: true, user: { id: 3, identity_verified: true } }
  const quote = { configured: true, reason: '积分不足', available_credits: 0, required_credits: 10, can_apply: false }
  const motionQuote = { status: 'not_requested', canApply: false, reason: '积分不足', availableCredits: 0, quote: { amount: 10 } }
  const route = { fullPath: '/video/demo?p=3&tab=motion#chapter-2' }
  for (const [component, endpoint, response] of [
    ['OfficialAnalysisRequest', 'getAnalysisChainQuote', quote],
    ['ParagraphSummaryRequest', 'getParagraphSummaryQuote', quote],
    ['MotionRequest', 'getMotionRequest', motionQuote],
  ]) {
    let activate, deactivate, reads = 0
    const path = `components/${component}.vue`
    const box = loadView(path, {
      useAuthStore: () => auth, useRoute: () => route, useOpsStatus: () => ({ ops: ref({ motion_requests_enabled: true }) }),
      defineProps: () => ({ videoId: 21 }), defineEmits: () => () => {},
      hasVerifiedIdentity, voucherTopUpDestination, analysisProgress, analysisSelection, clearTimeout,
      onActivated: callback => { activate = callback }, onDeactivated: callback => { deactivate = callback },
      [endpoint]: async () => { reads += 1; return response },
    }, 'voucherLink')
    await nextTick()
    const initialReads = reads
    deactivate()
    activate()
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(reads, initialReads + 1, component)
    assert.equal(box.voucherLink.value?.query.returnTo, route.fullPath, component)
    assert.match(read(path), /<RouterLink v-if="voucherLink" :to="voucherLink">去兑换积分<\/RouterLink>/)
  }
})

test('真实 SuperTokens SDK 通过短信验证响应建立会话并读取账号，传输全在内存中', async () => {
  const origin = 'http://127.0.0.1'
  const cookies = new Map([['st-last-access-token-update', '1']])
  const requests = []
  let issued = false
  const profile = { id: 3, phone_masked: '138****0001', identity_verified: true, email_verified: false, credits: 30 }
  const window = {
    location: { origin, hostname: '127.0.0.1', port: '', protocol: 'http:', href: origin + '/auth' },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    document: {
      get cookie() { return [...cookies].map(([name, value]) => `${name}=${value}`).join('; ') },
      set cookie(line) {
        const pair = line.split(';')[0]
        const separator = pair.indexOf('=')
        cookies.set(pair.slice(0, separator), pair.slice(separator + 1))
      },
    },
    async fetch(url, options) {
      const path = new URL(url, origin).pathname
      const body = options.body ? JSON.parse(options.body) : undefined
      const headers = new Headers(options.headers)
      requests.push({ path, body })
      assert.equal(options.credentials, 'include')
      assert.ok(options.signal instanceof AbortSignal)
      assert.equal(headers.get('Authorization'), null)
      if (path === '/api/auth/phone/send') {
        assert.equal(headers.get('st-auth-mode'), 'cookie')
        return Response.json({ status: 'OK', challenge_id: 'test.challenge', expires_in: 90, resend_after: 60 })
      }
      if (path === '/api/auth/phone/verify') {
        assert.equal(headers.get('st-auth-mode'), 'cookie')
        issued = true
        const token = Buffer.from(JSON.stringify({ uid: 'fixture', ate: Date.now() + 60000, up: {} })).toString('base64')
        return Response.json({ status: 'OK' }, { headers: { 'front-token': token } })
      }
      if (path === '/api/me' && issued) return Response.json(profile)
      throw new Error(`unexpected mock path: ${path}`)
    },
  }
  window.window = window
  globalThis.window = window
  globalThis.XMLHttpRequest = class { constructor() { throw new Error('Unexpected legacy transport') } }
  const context = createContext({
    window, fetch: (...args) => window.fetch(...args), setTimeout, clearTimeout, AbortController, AbortSignal,
    ReactSuperTokens: require('supertokens-auth-react').default,
    ReactEmailPassword: require('supertokens-auth-react/recipe/emailpassword').default,
    ReactEmailVerification: require('supertokens-auth-react/recipe/emailverification').default,
    ReactSession: require('supertokens-auth-react/recipe/session').default,
    Session: require('supertokens-web-js/recipe/session').default,
    boundedRecipes, reportAuthRequest, accountActionError, usernameError, zh, SITE_NAME,
  })
  const js = path => read(path).replace(/^import .*\n/gm, '').replace(/^export /gm, '')
  runInContext(js('auth/request.js') + js('auth/supertokens.js') + js('api/auth.js') +
    '\nglobalThis.subject = { sendPhoneCode, verifyPhoneCode, restoreSession, me };', context)
  const { sendPhoneCode, verifyPhoneCode, restoreSession, me } = context.subject
  const challenge = await sendPhoneCode('13800000001', 'a'.repeat(32))
  assert.equal(await restoreSession(), false)
  await verifyPhoneCode('13800000001', challenge.challenge_id, '000007')
  assert.ok(cookies.get('sFrontToken'), 'SDK 应处理响应的 front-token')
  assert.equal(await restoreSession(), true)
  assert.deepEqual(await me(), profile)
  assert.deepEqual(requests, [
    { path: '/api/auth/phone/send', body: { phone: '13800000001', attempt_id: 'a'.repeat(32) } },
    { path: '/api/auth/phone/verify', body: { phone: '13800000001', challenge_id: 'test.challenge', code: '000007' } },
    { path: '/api/me', body: undefined },
  ])
})
