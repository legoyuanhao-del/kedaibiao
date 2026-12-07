import { withSettings } from './fixtures/extension-scripts.mjs'
import assert from 'node:assert/strict'
import vm from 'node:vm'
import { webcrypto } from 'node:crypto'
import { readFileSync, writeFileSync } from 'node:fs'

const background = readFileSync(new URL('../../extension/background.js', import.meta.url), 'utf8')
const content = readFileSync(new URL('../../extension/content.js', import.meta.url), 'utf8')
const checks = []
const check = (pass, label) => { checks.push({ label, pass: Boolean(pass) }); assert.ok(pass, label) }
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b }); return { promise, resolve, reject } }
const tick = async () => { for (let i = 0; i < 50; i++) await Promise.resolve() }
const session = token => ({ serverToken: token, serverTokenExpiresAt: Date.now() + 1000000, serverAuthorizationKind: 'extension' })
const account = (patch = {}, authorization = {}) => ({ id: 12, extension_authorization: { kind: 'extension', expires_at: new Date(Date.now() + 1000000).toISOString(), scopes: ['extension:read', 'extension:write'], ...authorization }, ...patch })
const response = (data, status = 200) => ({ status, ok: status >= 200 && status < 300, json: async () => data, text: async () => JSON.stringify(data), statusText: 'test status' })
function makeBackground(initial = {}) {
  const storage = { ...initial }, calls = []
  let listener, fetcher = async () => { throw Error('未设置替身') }
  const chrome = {
    storage: { local: {
      async get(defaults = {}) { return Object.fromEntries(Object.entries(defaults).map(([key, value]) => [key, storage[key] ?? value])) },
      async set(values) { Object.assign(storage, values) },
      async remove(keys) { for (const key of Array.isArray(keys) ? keys : [keys]) delete storage[key] },
    } },
    runtime: { onMessage: { addListener(fn) { listener = fn } } },
    tabs: { async create({ url }) { assert.equal(new URL(url).origin, "https://kedaibiao.legogogogo.cn") } },
    permissions: { contains: async () => true },
  }
  const c = vm.createContext({ chrome, crypto: webcrypto, console, URL, Date, Promise, fetch: (url, options) => { calls.push({ url, options }); return fetcher(url, options) } })
  vm.runInContext(withSettings(background), c)
  return { c, storage, calls, setFetch(fn) { fetcher = fn }, dispatch(message, sender = {}) { return new Promise(resolve => { assert.equal(listener(message, sender, resolve), true) }) } }
}
const site = 'https://kedaibiao.legogogogo.cn'
const sender = { url: site + '/me', frameId: 0 }
async function begin(b) {
  const reply = await b.dispatch({ type: 'SERVER_AUTH_BEGIN_WEB_CONNECT' })
  const url = new URL(reply.data.url)
  assert.equal(url.pathname + url.search.slice(0, -32), '/me?tab=account&plugin_connect=1&state=')
  assert.match(url.searchParams.get('state'), /^[0-9a-f]{32}$/)
  assert.ok(Math.abs(b.storage.pendingWebConnect.expiresAt - Date.now() - 600000) < 1000)
  return url.searchParams.get('state')
}
const callback = (b, state, origin = sender) => b.dispatch({ type: 'SERVER_AUTH_CALLBACK', state, token: 'fixture-code', never_expires: true }, origin)
for (const permanent of [false, true]) {
  const b = makeBackground()
  const expires = permanent ? '9999-12-31T23:59:59Z' : new Date(Date.now() + 30 * 86400000).toISOString()
  b.setFetch(async () => response(account({}, { expires_at: expires, ttl_mode: permanent ? 'permanent' : '30d', never_expires: permanent })))
  const state = await begin(b)
  const results = await Promise.all([callback(b, state), callback(b, state)])
  assert.deepEqual(results.map(result => result.ok), [true, false])
  assert.equal(b.calls.length, 1)
  assert.equal(b.calls[0].url, site + '/api/me')
  assert.equal(b.calls[0].options.credentials, 'omit')
  assert.equal(b.calls[0].options.headers.Authorization, 'Bearer fixture-code')
  assert.equal(b.storage.serverTokenExpiresAt, Date.parse(expires))
  assert.equal(b.storage.serverTokenNeverExpires, permanent)
  assert.equal(b.storage.serverTokenTtlMode, permanent ? 'permanent' : '30d')
  b.storage.serverTokenExpiresAt = Date.now() - 1
  check((await b.dispatch({ type: 'SERVER_AUTH_STATE' })).connected === permanent, '到期判定取决于服务器验真的有效期类型')
}
for (const problem of ['wrong-state', 'expired', 'server-denied']) {
  const b = makeBackground()
  const state = await begin(b)
  if (problem === 'expired') b.storage.pendingWebConnect.expiresAt = Date.now() - 1
  b.setFetch(async () => response({}, 401))
  assert.equal((await callback(b, problem === 'wrong-state' ? 'x'.repeat(32) : state)).ok, false)
  assert.equal(b.storage.pendingWebConnect, undefined)
  assert.equal((await callback(b, state)).ok, false)
  assert.equal(b.calls.length, problem === 'server-denied' ? 1 : 0)
}
{
  const b = makeBackground()
  const state = await begin(b)
  for (const origin of [{ url: 'https://example.test/me', frameId: 0 }, { url: site + '/video', frameId: 0 }, { url: site + '/me', frameId: 1 }]) {
    assert.equal((await callback(b, state, origin)).ok, false)
    assert.equal(b.calls.length, 0)
  }
  await b.dispatch({ type: 'SERVER_AUTH_LOGOUT' })
  assert.equal((await callback(b, state)).ok, false)
}
{
  const events = [], replies = []
  let receive
  const window = { addEventListener(_, fn) { receive = fn }, postMessage(...args) { replies.push(args) } }
  const bridge = readFileSync(new URL('../../extension/web_auth_bridge.js', import.meta.url), 'utf8')
  vm.runInNewContext(withSettings(bridge), { window, chrome: { runtime: { async sendMessage(data) { events.push(data); return { ok: true } } } } })
  const data = { source: 'KEDAIBIAO_WEB_AUTH', type: 'PLUGIN_AUTH_RESULT', state: 'fixture', token: 'private-fixture' }
  const event = { origin: site, source: window, data }
  for (const bad of [{...event, source:{}}, {...event, origin:'https://example.test'}, {...event, data:{...data,source:'other'}}, {...event,data:{...data,type:'other'}}]) await receive(bad)
  assert.equal(events.length, 0)
  await receive(event)
  assert.equal(events.length, 1)
  assert.equal(events[0].type, 'SERVER_AUTH_CALLBACK')
  assert.equal(replies[0][1], site)
  assert.equal(replies[0][0].state, data.state)
  assert.equal(replies[0][0].type, 'PLUGIN_AUTH_CONNECTED')
  assert.ok(!JSON.stringify(replies).includes(data.token))
}

const login = (b, token = 'blih_ext_test') => b.dispatch({ type: 'SERVER_AUTH_LOGIN', authorizationCode: token })
for (const [label, data, status] of [
  ['匿名200', { id: 0 }, 200], ['普通session200', { id: 12 }, 200], ['错误码401', { detail: 'bad code' }, 401],
  ['无身份标记', account({}, { kind: 'session' }), 200], ['无有效用户', account({ id: -1 }), 200], ['字符串用户ID', account({ id: '12' }), 200],
  ['无scopes', account({}, { scopes: null }), 200], ['空scopes', account({}, { scopes: [] }), 200],
  ['只写无读', account({}, { scopes: ['extension:write'] }), 200], ['未知scope', account({}, { scopes: ['extension:read', 'admin'] }), 200],
  ['重复scope', account({}, { scopes: ['extension:read', 'extension:read'] }), 200],
  ['已过期', account({}, { expires_at: new Date(Date.now() - 1).toISOString() }), 200],
  ['坏日期', account({}, { expires_at: 'not a date' }), 200], ['非UTC时间', account({}, { expires_at: '2099-01-01T01:00:00+01:00' }), 200],
]) {
  const b = makeBackground(); b.setFetch(async () => response(data, status)); const r = await login(b)
  check(!r.ok && !b.storage.serverToken, label + '不保存连接')
  check(b.calls[0].options.credentials === 'omit', label + '不携带网页Cookie')
}
for (const scopes of [['extension:read'], ['extension:read', 'extension:write']]) {
  const b = makeBackground(), data = account({}, { scopes }); b.setFetch(async () => response(data)); const r = await login(b)
  check(r.ok && b.storage.serverAuthorizationKind === 'extension', scopes.join(',') + '有效有限码可保存')
  check(b.storage.serverTokenExpiresAt === Date.parse(data.extension_authorization.expires_at), '到期精确保留服务端剩余期限')
  check(r.data.expiresAt === b.storage.serverTokenExpiresAt, 'UI与持久到期一致')
}
{
  const b = makeBackground(); b.setFetch(async () => response(account({}, { expires_at: '2099-01-01T00:00:00Z' }))); const before = Date.now(); await login(b)
  check(b.storage.serverTokenExpiresAt === Date.parse('2099-01-01T00:00:00Z'), '期限服从服务器验真的到期时间')
}
for (const [label, stored] of [['旧未标记码', { serverToken: 'old-session', serverTokenExpiresAt: Date.now() + 1e6 }], ['过期码', { ...session('expired'), serverTokenExpiresAt: Date.now() - 1 }]]) {
  const b = makeBackground(stored); b.setFetch(async () => response({ public: true })); await b.dispatch({ type: 'SERVER_FETCH', url: 'https://kedaibiao.legogogogo.cn/api/videos/public' })
  check(!b.calls[0].options.headers.Authorization && !b.storage.serverToken, label + '迁移匿名且不携带旧码')
}
for (const status of [200, 204, 401, 403, 500, 'network']) {
  const b = makeBackground(session('device-A')), otherDevice = session('device-B')
  b.setFetch(async () => { if (status === 'network') throw Error('offline'); return response({}, status) })
  const r = await b.dispatch({ type: 'SERVER_AUTH_LOGOUT' })
  check(r.ok && !b.storage.serverToken && !b.storage.serverAuthorizationKind, '退出' + status + '总清本机且返回data')
  check(b.calls.length === 1 && b.calls[0].url.endsWith('/api/me/extension-authorizations/current') && b.calls[0].options.method === 'DELETE', '退出' + status + '仅撤current非全设备/网页session')
  check(b.calls[0].options.headers.Authorization === 'Bearer device-A' && otherDevice.serverToken === 'device-B', '退出' + status + '只发当前设备码')
  check(Boolean(r.data.warning) === ![200, 204, 401].includes(status), '退出' + status + '撤销未确认才warning')
  check(r.data.revoked === [200, 204].includes(status), '退出' + status + '不虚报撤销成功')
}
{
  const b = makeBackground(), pending = deferred(); b.setFetch(() => pending.promise)
  const stale = login(b, 'code-A'); await tick(); b.setFetch(async () => response(account())); const fresh = await login(b, 'code-B')
  pending.resolve(response(account())); const old = await stale
  check(fresh.ok && !old.ok && b.storage.serverToken === 'code-B', '慢旧连接不能覆盖后连身份')
}
{
  const b = makeBackground(), pending = deferred(); b.setFetch(() => pending.promise)
  const stale = login(b, 'code-A'); await tick(); const out = await b.dispatch({ type: 'SERVER_AUTH_LOGOUT' }); pending.resolve(response(account())); const old = await stale
  check(out.ok && !old.ok && !b.storage.serverToken, '断开后旧连接成功回包不得重新保存')
}
{
  const b = makeBackground(session('old-A')), pending = deferred(); b.setFetch(() => pending.promise)
  const oldRequest = b.dispatch({ type: 'SERVER_FETCH', url: 'https://kedaibiao.legogogogo.cn/api/videos/test' }); await tick()
  b.setFetch(async () => response(account())); await login(b, 'new-B'); pending.resolve(response({ detail: 'old expired' }, 401)); await oldRequest
  check(b.storage.serverToken === 'new-B', '旧身份401不能清掉新连接')
}
{
  const b = makeBackground(session('old-A')), pending = deferred(); b.setFetch(() => pending.promise)
  const oldOut = b.dispatch({ type: 'SERVER_AUTH_LOGOUT' }); await tick(); b.setFetch(async () => response(account())); await login(b, 'new-B'); pending.resolve(response({}, 204)); await oldOut
  check(b.storage.serverToken === 'new-B', '旧撤销慢回包不能清后连码')
}
// 已彻底移除插件逻辑图请求；未知旧消息不能触发图像读取。
check(!background.includes('READING_IMAGE') && !background.includes('fetchReadingImage'), '旧图像请求分支已移除')
function makeContent() {
  const storage = {}, outputs = [], states = [], calls = [], changes = []
  let fetcher = async () => ({ ok: true, data: { video: { bvid: 'BV1yr3i6gEK6', page_number: 1 } } })
  const context = vm.createContext({ console, URL, setTimeout, clearTimeout, location: { pathname: '/video/BV1yr3i6gEK6', href: 'https://www.bilibili.com/video/BV1yr3i6gEK6' },
    document: { readyState: 'loading', addEventListener() {}, querySelector() { return null } }, window: { addEventListener() {}, setTimeout, clearTimeout },
    chrome: { storage: { local: { async get(defaults) { return { ...defaults, ...storage } }, async remove() {} }, onChanged: { addListener(fn) { changes.push(fn) } } }, runtime: { async sendMessage(m) { calls.push(m); return fetcher(m) } } },
  })
  vm.runInContext(withSettings(content), context); context.outputs = outputs; context.states = states
  vm.runInContext(`renderReadingNavigation=()=>{};refreshPanelAuthState=async()=>{};setBodyHtml=(html,error,token)=>{if(token!=null&&token!==panelRenderToken)return false;outputs.push(html);return true};setBody=(text,error,token)=>setBodyHtml(text,error,token);`, context)
  return { context, storage, outputs, states, calls, run(s) { return vm.runInContext(s, context) }, setFetch(fn) { fetcher = fn } }
}
{
  const e = makeContent(), pending = deferred(); e.setFetch(() => pending.promise)
  const old = e.run('loadProjectDetailForPanel(getBvid())'); await tick()
  e.run('knownProject={secret:"A"};currentOfficialConclusion={secret:"A"};refreshReaderIdentity({serverToken:{oldValue:"A",newValue:"B"}},"local")')
  pending.resolve({ ok: true, data: { video: { bvid: 'BV1yr3i6gEK6' }, secret: 'A' } }); let rejected = false
  try { await old } catch (error) { rejected = error.readingCancelled }
  check(rejected, '换身份旧详情回包在consumer之前失效')
  check(e.run('knownProject===null&&currentOfficialConclusion===null'), '换码清默认详情及概要缓存')
  e.setFetch(async () => ({ ok: true, data: { video: { bvid: 'BV1yr3i6gEK6' }, public: 'anonymous-public' } }))
  const fresh = await e.run('loadProjectDetailForPanel(getBvid())')
  check(fresh.public === 'anonymous-public' && e.calls.length === 2, '清缓存后匿名公共内容正常重读')
}
{
  const e = makeContent(), a = deferred(), b = deferred(); e.context.a = a.promise; e.context.b = b.promise
  e.run('let requestCount=0;loader=createProjectDetailLoader(()=>++requestCount===1?a:b);oldPending=loader.get("video");oldPending.catch(()=>{});loader.clear();newPending=loader.get("video")')
  a.reject(Error('old fail')); await e.run('oldPending.catch(()=>{})'); b.resolve('new value'); await e.run('newPending')
  check(await e.run('loader.get("video")') === 'new value' && e.run('requestCount') === 2, '旧失败不得删除身份切换后的新pending缓存')
}
{
  const e = makeContent(), old = deferred(); e.setFetch(() => old.promise)
  e.run('activePanelTab="analysis";panelRenderToken=1')
  const work = e.run('renderAnalysisTab(1)'); await tick(); e.run('refreshReaderIdentity({serverToken:{oldValue:"A"}},"local")')
  old.resolve({ ok: true, data: { video: { bvid: 'BV1yr3i6gEK6' }, analyses: [{ id: 1, content_markdown: 'SECRET_A' }] } }); await work
  check(!e.outputs.some(x => x.includes('SECRET_A')), '旧专题解读请求换身份后不能回写正文')
}
{
  const e = makeContent(); e.run('panel={querySelector:()=>null,classList:{contains:()=>false}};switchPanelTab=async(tab)=>{states.push(tab)};checkSavedStatus=async()=>{};activePanelTab="analysis";refreshReaderIdentity({serverToken:{newValue:"B"}},"local")')
  await tick(); check(e.states[0] === 'analysis', '连接切换重读当前活动签而非只刷新梳理')
  e.run('states.length=0;refreshReaderIdentity({llmModel:{newValue:"x"}},"local")'); check(e.states.length === 0, '普通模型设置变化不触发身份重读')
}
{
  const e = makeContent(); e.context.state = { dataset: {} }; e.run('panel={querySelector:()=>state};connectionWarning="本机已断开，服务器撤销未确认";setReadingState("公共内容已加载","success")')
  check(e.context.state.title.includes('服务器撤销未确认') && e.context.state.dataset.state === 'error', '异步阅读成功不吞掉断开撤销warning')
}
{
  const e = makeContent(); e.run('activePanelTab="analysis";panelRenderToken=1'); Object.assign(e.storage, session('A'))
  e.setFetch(async m => m.url.includes('/by-bvid/') ? {ok:true,data:{video:{bvid:'BV1yr3i6gEK6'},analyses:[]}} : (()=>{throw Error('不得访问版本列表')})())
  e.run('setReadingState=()=>{}'); await e.run('renderAnalysisTab(1)')
  check(!e.calls.some(m=>/prompt-results|user-analyses/.test(m.url||'')), '有效连接也不请求个人或社区版本列表')
  check(!e.outputs.some(x=>x.includes('PRIVATE_A_LATE')), '没有默认结果不会改读个人版本')
}
{
  const e = makeContent(), rendering = deferred(); e.context.pendingHTML = rendering.promise
  e.run('globalThis.BlihReading={renderAnalysis:()=>pendingHTML};loadProjectDetailForPanel=async()=>({analyses:[{id:1,content_markdown:"A"}]});activePanelTab="analysis";panelRenderToken=1')
  const work = e.run('renderAnalysisTab(1)'); await tick(); e.run('refreshReaderIdentity({serverToken:{oldValue:"A"}},"local")')
  rendering.resolve('<div>DEFAULT_A_RENDER_LATE</div>'); await work
  check(!e.outputs.some(x => x.includes('DEFAULT_A_RENDER_LATE')), '默认组件异步渲染在断开后也不能回写')
}
function makeOptions(initial = {}) {
  const nodes = new Map(), messages = [], storage = { ...initial }, options = readFileSync(new URL('../../extension/options.js', import.meta.url), 'utf8')
  const node = key => {
    if (!nodes.has(key)) { const classes = new Set(); nodes.set(key, { querySelector: node, value: '', textContent: '', dataset: {}, children: [], handlers: {}, classList: { toggle(name, on) { if (on) classes.add(name); else classes.delete(name) }, contains(name) { return classes.has(name) } }, addEventListener(type, fn) { this.handlers[type] = fn }, appendChild(child) { this.children.push(child) } }) }
    return nodes.get(key)
  }
  let respond = async () => ({ ok: true })
  const c = vm.createContext({ URL, Date, console, document: { documentElement: { dataset: {} }, querySelector: node, querySelectorAll: () => [], createElement: key => node('new-' + key) }, chrome: { runtime: { getManifest: () => ({ version: '0.1.56' }), async sendMessage(m) { messages.push(m); if(m.type === "PUBLIC_STATUS") return {ok:true,data:{public_accounts_enabled:true}}; return respond(m) } }, storage: { local: { get(defaults, cb) { const value = { ...defaults, ...storage }; if (cb) cb(value); return Promise.resolve(value) } } }, permissions: { contains: async () => true } } })
  vm.runInContext(withSettings(options), c)
  return { node, messages, storage, setResponse(fn) { respond = fn }, connected() { return !node('#loggedInView').classList.contains('hidden') } }
}
{
  const e = makeOptions(); await tick(); e.node('#serverAuthorizationCode').value = 'test code'
  e.setResponse(async () => { Object.assign(e.storage, session('verified')); return { ok: true, data: { token: 'verified', expiresAt: e.storage.serverTokenExpiresAt, authorizationKind: 'extension' } } })
  await e.node('#loginSave').handlers.click()
  check(e.node('#accountStatus').textContent.includes('连接成功') && e.node('#serverAuthorizationCode').value === '', '设置页消费有效连接响应并清空输入码')
  check(typeof e.node('#beginConnect').handlers.click === 'function', '设置页绑定一键连接' )
  e.setResponse(async () => { for (const key of Object.keys(e.storage)) delete e.storage[key]; return { ok: true, data: { warning: '本机已断开，服务器撤销未确认' } } })
  await e.node('#logout').handlers.click()
  check(e.node('#accountStatus').textContent === '本机已断开，服务器撤销未确认', '设置页准确保留服务器撤销未确认提示')
}
{
  const e = makeOptions(session('options-A')), pending = deferred(); e.setResponse(() => pending.promise)
  const oldLogout = e.node('#logout').handlers.click(); await tick()
  Object.assign(e.storage, session('options-B')); pending.resolve({ ok: true, data: { revoked: true, message: '已断开，并撤销当前插件连接码。' } }); await oldLogout
  check(e.storage.serverToken === 'options-B' && e.connected() && !e.node('#accountStatus').textContent.includes('已断开'), '设置页旧A断开回执不得把已连B显示成断开')
}
{
  const e = makeOptions(), pending = deferred(); await tick(); e.node('#serverAuthorizationCode').value = 'options-A'; e.setResponse(() => pending.promise)
  const oldLogin = e.node('#loginSave').handlers.click(); await tick()
  Object.assign(e.storage, session('options-B')); pending.resolve({ ok: true, data: { token: 'options-A', expiresAt: Date.now() + 1e6, authorizationKind: 'extension' } }); await oldLogin
  check(e.connected() && !e.node('#accountStatus').textContent.includes('连接成功'), '设置页旧A连接回执不得冒称当前B是该回执成功')
}
{
  const e = makeOptions(), pending = deferred(); await tick(); e.node('#serverAuthorizationCode').value = 'options-A'; e.setResponse(() => pending.promise)
  const oldLogin = e.node('#loginSave').handlers.click(); await tick()
  pending.resolve({ ok: true, data: { token: 'options-A', expiresAt: Date.now() + 1e6, authorizationKind: 'extension' } }); await oldLogin
  check(!e.connected() && !e.node('#accountStatus').textContent.includes('连接成功'), '设置页旧连接成功回执不能复活已失效的本机身份')
}
check(!/fetch\(`\$\{BG_SERVER_URL\}\/api\/auth\/logout`/.test(background), '退出不再POST网站logout')
check(content.includes('/me?tab=account#plugin-connection'), '连接弹窗有兼容旧个人页的领取入口')
check(JSON.parse(readFileSync(new URL('../../extension/manifest.json', import.meta.url))).version === '0.1.56', '候选版本0.1.56')
const help = readFileSync(new URL('../../extension/help.html', import.meta.url), 'utf8')
const optionsHTML = readFileSync(new URL('../../extension/options.html', import.meta.url), 'utf8')
check(!help.includes('本地测试版') && !optionsHTML.includes('本地测试版'), '正式help/options不混称本地测试版')
check(!optionsHTML.includes('一次性授权码') && optionsHTML.includes('粘贴网站领取的连接码'), '设置连接码不误导一用即失效')
check(optionsHTML.includes('30 天 / 长期有效') && optionsHTML.includes('手动粘贴连接码'), '设置说明采用最长时限和服务器期限')
check(content.includes('>版本 ${escapeHtml(chrome.runtime.getManifest().version)}') && !content.includes('>本地候选 ${'), '正式源更多版本文案准确')
const result = { checks, total: checks.length, failed: checks.filter(x => !x.pass), network: '仅VM替身，无真实请求/账号/码', browser: false }
if (process.env.BLIH_CONNECTION_PROOF) writeFileSync(process.env.BLIH_CONNECTION_PROOF, JSON.stringify(result, null, 2))
console.log(JSON.stringify({ total: result.total, failed: result.failed, browser: false }))
