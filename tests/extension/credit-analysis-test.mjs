import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import vm from 'node:vm'
import { withSettings } from './fixtures/extension-scripts.mjs'

const source = await readFile(new URL('../../extension/content.js', import.meta.url), 'utf8')
const bvid = 'BV1yr3i6gEK6'
const otherBvid = 'BV1Apu368EeY'
const baseTime = 1_800_000_000_000
const flush = async () => { for (let i = 0; i < 40; i++) await Promise.resolve() }

class Node {
  constructor() {
    this.dataset = {}
    this.listeners = {}
    this.nodes = {}
    this.children = []
  }
  querySelector(id) { return this.nodes[id] || null }
  querySelectorAll(id) { return this.nodes[id] || [] }
  addEventListener(type, fn) { this.listeners[type] = fn }
  emit(type, isTrusted = true) { this.listeners[type]({ currentTarget: this, isTrusted, preventDefault() {} }) }
  showModal() { this.open = true }
  close() { this.open = false }
  remove() { this.isConnected = false }
  append(...children) { this.children.push(...children) }
  appendChild(child) { this.append(child); child.isConnected = true }
  replaceChildren(...children) { this.children = children }
  attachShadow(options) {
    assert.equal(options.mode, 'closed')
    const root = new Node()
    this.testPrivateRoot = root
    return root
  }
  set innerHTML(html) {
    if (html.includes('<dialog')) {
      for (const key of ['dialog', '[data-close]', '[data-cancel]', '[data-confirm]', '[data-part]', '[data-account]', '[data-account-name]', '[data-balance]', '[data-options]', '[data-total]', '[data-notice]', '[data-topic-prerequisite]']) this.nodes[key] = new Node()
      this.nodes['[data-total]'].nodes.strong = new Node()
      const rows = ['standardize', 'typed'].map(scope => {
        const row = new Node()
        row.dataset.choice = scope
        row.nodes.input = new Node()
        row.nodes.input.value = scope
        row.nodes['.item-fee'] = new Node()
        return row
      })
      this.nodes['[data-choice]'] = rows
      this.nodes.input = rows.map(row => row.nodes.input)
      this.nodes['[data-close], [data-cancel]'] = [this.nodes['[data-close]'], this.nodes['[data-cancel]']]
    } else if (html.includes('class="progress"')) {
      for (const key of ['[data-progress-title]', '[data-progress-action]', '[data-progress-note]', '[data-steps]']) this.nodes[key] = new Node()
    }
  }
}

function harness() {
  const panel = new Node()
  const button = new Node()
  const progress = new Node()
  panel.isConnected = true
  progress.isConnected = true
  panel.classList = { contains: () => false }
  panel.contains = node => node === button
  button.closest = selector => selector === "[data-reading-guide='analysis']" ? button : null
  panel.nodes = { '#blih-auth-state': new Node(), '#blih-login': new Node(), '.blih-connection-region': new Node() }
  const body = new Node()
  const storage = {}
  const messages = []
  const openings = []
  const reading = []
  const resultRefreshes = []
  const rendered = []
  const timers = new Map()
  const listeners = new Map()
  let notifyStorage
  let sequence = 0
  let time = baseTime
  let publicEnabled = true
  const location = new URL(`https://www.bilibili.com/video/${bvid}?p=4`)
  const api = {
    quote: message => quoteFor(message.scope),
    submit: () => { throw new Error('本用例未模拟提交') },
    status: () => { throw new Error('本用例未模拟轮询') },
  }
  const context = vm.createContext({
    URL, URLSearchParams, location, console, panelFixture: panel, button, progress, reading, resultRefreshes, rendered,
    Date: class extends Date { static now() { return time } },
    CSSStyleSheet: class { replaceSync() {} },
    setTimeout(callback, delay) { timers.set(++sequence, { callback, delay }); return sequence },
    clearTimeout(id) { timers.delete(id) },
    document: { readyState: 'loading', addEventListener() {}, createElement: () => new Node(), body },
    window: {
      addEventListener(type, fn) { listeners.set(type, (listeners.get(type) || []).concat(fn)) },
      open(...args) { openings.push(args) },
    },
    chrome: {
      storage: {
        local: { async get(defaults) { return { ...defaults, ...storage } }, async remove() {} },
        onChanged: { addListener(fn) { notifyStorage = fn } },
      },
      runtime: {
        async sendMessage(message) {
          messages.push(structuredClone(message))
          if (message.type === 'PUBLIC_STATUS') return { ok: true, data: { public_accounts_enabled: publicEnabled } }
          if (message.type === 'SERVER_AUTH_BEGIN_WEB_CONNECT') return { ok: true }
          if (message.type === 'PANEL_ANALYSIS') return api[message.action](message)
          throw new Error(`意外消息 ${message.type}`)
        },
      },
    },
  })
  vm.runInContext(withSettings(source), context)
  const run = code => vm.runInContext(code, context)
  run(`panel=panelFixture;activePanelTab="model";panelAnalysisProgressHost=progress;
    switchPanelTab=async tab=>{activePanelTab=tab;reading.push(tab);renderPanelAnalysisProgress()};
    setBodyHtml=html=>rendered.push(html);
    setReadingState=()=>{};
    restorePanelBodyHeight=async()=>null;
    checkSavedStatus=async()=>{resultRefreshes.push('check')};`)
  function connect(token = 'account-A') {
    Object.assign(storage, { serverToken: token, serverTokenExpiresAt: baseTime + 10 ** 7, serverAuthorizationKind: 'extension' })
    return run('refreshPanelAuthState()')
  }
  function switchAccount() {
    storage.serverToken = 'account-B'
    notifyStorage({ serverToken: { oldValue: 'account-A', newValue: 'account-B' } }, 'local')
  }
  function click(trusted = true, target = 'button') {
    return run(`openCreditAnalysis({isTrusted:${trusted},target:${target}})`)
  }
  function fireTimer(delay) {
    const entry = [...timers].find(([, task]) => task.delay === delay)
    assert.ok(entry, `应有 ${delay}ms 定时器`)
    timers.delete(entry[0])
    entry[1].callback()
    return flush()
  }
  return { api, button, click, connect, fireTimer, location, messages, openings, progress, reading, resultRefreshes, rendered, run,
    advance: ms => { time += ms }, closeAccounts: () => { publicEnabled = false }, switchAccount,
    modal: () => body.children.at(-1)?.testPrivateRoot,
    panelMessages: () => messages.filter(message => message.type === 'PANEL_ANALYSIS'),
    pagehide: () => listeners.get('pagehide').forEach(fn => fn()),
  }
}

function quoteFor(scope, changes = {}) {
  const missing = scope === 'typed' ? ['A', 'B'] : ['A']
  const segments = missing.map(segment => ({ segment, amount: segment === 'A' ? 10 : 20 }))
  return { ok: true, data: { page_number: 4, scope, missing, segments, configured: true,
    required_credits: segments.reduce((sum, item) => sum + item.amount, 0), available_credits: 240,
    quote_key: `fixture-${scope}`, can_apply: true, existing: false, non_knowledge: false,
    previous_job_id: 'old-job', account_label: '测试账号 · 138****0000', ...changes } }
}

function chain(status, { id = 'new-job', kind = 'analysis_chain_typed', steps = {}, details = {} } = {}) {
  return { job: { id, kind, status, ...details }, steps }
}

function modalValue(h, key) {
  return h.modal().querySelector(`[data-${key}]`)
}

test('顶部只保留收录和深读，缺项入口只接受真实点击，先决条件各自引导', async () => {
  const h = harness()
  await h.connect()
  const project = '{video:{},transcript:{content_text:"已有字幕"}}'
  assert.deepEqual(Array.from(h.run(`missingReadingGuide(${project},"model",false).actions`)), ['login'])
  assert.deepEqual(Array.from(h.run('missingReadingGuide(null,"analysis",true).actions')), ['collect', 'inspect'])
  assert.equal(h.run('missingReadingGuide({video:{}, classification:{knowledge_status:"non_knowledge"}},"model",true).state'), 'restricted')
  assert.deepEqual(Array.from(h.run(`missingReadingGuide(${project},"model",true).actions`)), ['analysis'])
  await h.click(false)
  await h.click(true, '{}')
  assert.equal(h.panelMessages().length, 0)
  h.location.search = '?p=bad'
  await h.click()
  assert.equal(h.panelMessages().length, 0)
  assert.deepEqual(h.openings, [])
  h.closeAccounts()
  await h.run('refreshPanelAuthState()')
  assert.deepEqual(Array.from(h.run(`missingReadingGuide(${project},"model",true).actions`)), [])
  assert.doesNotMatch(source, /id="blih-credit-analysis"/)
  const actions = source.match(/<div class="blih-actions">([^<]*(?:<button[^>]*>[^<]*<\/button>)*)<\/div>/)[1]
  assert.deepEqual([...actions.matchAll(/<button id="([^"]+)"/g)].map(match => match[1]), ['blih-save-all', 'blih-library'])
  assert.match(source, /else if \(action === "analysis"\) openCreditAnalysis\(event\)/)
  assert.match(source, /<label class="choice" data-choice="standardize">\s*<input/)
  assert.match(source, /prefers-reduced-motion: reduce/)
})

test('默认只选全文，整行可增加专题，安全显示账号、余额与当前报价；取消和伪造不提交', async () => {
  const h = harness()
  await h.connect()
  await h.click()
  const dialog = h.modal()
  assert.deepEqual(h.panelMessages().map(({ action, bvid: key, page, scope }) => [action, key, page, scope]), [
    ['quote', bvid, 4, 'typed'], ['quote', bvid, 4, 'standardize'],
  ])
  assert.equal(dialog.querySelectorAll('input')[0].checked, true)
  assert.equal(dialog.querySelectorAll('input')[1].checked, false)
  assert.equal(modalValue(h, 'account-name').textContent, '测试账号 · 138****0000')
  assert.equal(modalValue(h, 'part').textContent, '第 4 P')
  assert.equal(modalValue(h, 'balance').textContent, '240 积分')
  assert.equal(modalValue(h, 'total').nodes.strong.textContent, '10 积分')
  assert.equal(dialog.querySelectorAll('[data-choice]')[1].querySelector('.item-fee').textContent, '预计 20 积分')
  dialog.querySelectorAll('input')[1].emit('change')
  await flush()
  assert.equal(modalValue(h, 'total').nodes.strong.textContent, '30 积分')
  assert.deepEqual(dialog.querySelectorAll('[data-choice]').map(row => row.querySelector('.item-fee').textContent), ['10 积分', '20 积分'])
  const confirm = modalValue(h, 'confirm')
  confirm.emit('click', false)
  dialog.querySelector('dialog').emit('cancel')
  confirm.emit('click')
  await flush()
  assert.equal(dialog.querySelector('dialog').open, false)
  assert.equal(h.panelMessages().some(m => m.action === 'submit'), false)
  assert.deepEqual(h.openings, [])
})

test('只补缺失专题，确认一次，显示真实阶段并刷新成品；技术原文不会出现在界面', async () => {
  const h = harness()
  h.api.quote = ({ scope }) => quoteFor(scope, { missing: ['B'], segments: [{ segment: 'B', amount: 20 }], required_credits: 20 })
  h.api.submit = () => ({ ok: true, data: { job_id: 'new-job', status: 'queued', chain: chain('queued', { steps: { formal_summary: { status: 'completed' }, typed_analysis: { status: 'queued' } } }) } })
  h.api.status = () => ({ ok: true, data: chain('running', { steps: { formal_summary: { status: 'completed' }, classification: { status: 'completed' }, typed_analysis: { status: 'running' } } }) })
  await h.connect()
  await h.click()
  assert.equal(h.panelMessages().length, 1)
  assert.equal(h.modal().querySelectorAll('input')[0].disabled, true)
  assert.equal(h.modal().querySelectorAll('input')[0].hidden, true)
  assert.equal(h.modal().querySelectorAll('[data-choice]')[0].dataset.existing, 'true')
  assert.equal(h.modal().querySelectorAll('[data-choice]')[0].querySelector('.item-fee').textContent, '已有，可直接阅读')
  assert.equal(modalValue(h, 'total').nodes.strong.textContent, '20 积分')
  const confirm = modalValue(h, 'confirm')
  confirm.emit('click')
  confirm.emit('click')
  await flush()
  assert.deepEqual(h.reading, ['analysis'])
  assert.deepEqual(h.panelMessages().filter(m => m.action === 'submit'), [
    { type: 'PANEL_ANALYSIS', action: 'submit', bvid, page: 4, scope: 'typed', quoteKey: 'fixture-typed' },
  ])
  const root = h.progress.testPrivateRoot
  assert.equal(root.querySelector('[data-progress-title]').textContent, '正在排队')
  await h.fireTimer(2500)
  assert.equal(root.querySelector('[data-progress-title]').textContent, '正在分析')
  assert.equal(root.querySelector('[data-steps]').children[2].dataset.state, 'running')
  assert.equal(root.querySelector('[data-steps]').children[0].children[1].textContent, '已有')
  assert.equal(root.querySelector('[data-steps]').children[1].children[1].textContent, '已有')
  assert.equal(h.panelMessages().at(-1).jobId, 'new-job')
  h.api.status = () => ({ ok: true, data: chain('partial', { details: { error: 'internal traceback', failure_code: 'generation_failed', failure_reason: '专题暂未生成，可以稍后重试。', released_credits: 20, is_mine: true } }) })
  await h.fireTimer(2500)
  assert.equal(root.querySelector('[data-progress-title]').textContent, '部分内容已完成')
  assert.match(root.querySelector('[data-progress-note]').textContent, /专题暂未生成，可以稍后重试。已退回 20 积分/)
  assert.doesNotMatch(root.querySelector('[data-progress-note]').textContent, /traceback/)
  assert.deepEqual(h.resultRefreshes, ['check'])
})

test('传输超时后只查提交结果，不把旧任务当本次，也不自动重发', async () => {
  const h = harness()
  h.api.submit = () => new Promise(() => {})
  h.api.status = () => ({ ok: true, data: chain('succeeded', { id: 'old-job' }) })
  await h.connect()
  await h.click()
  modalValue(h, 'confirm').emit('click')
  await h.fireTimer(18000)
  const root = h.progress.testPrivateRoot
  assert.equal(root.querySelector('[data-progress-title]').textContent, '分析状态暂未确认')
  assert.equal(h.panelMessages().at(-1).action, 'status')
  const manual = root.querySelector('[data-progress-action]')
  manual.emit('click', false)
  assert.equal(h.panelMessages().filter(m => m.action === 'status').length, 1)
  h.api.status = () => ({ ok: true, data: chain('succeeded', { kind: 'analysis_chain_standardize', steps: { formal_summary: { status: 'completed' }, classification: { status: 'completed' } } }) })
  manual.emit('click')
  await flush()
  assert.equal(h.progress.hidden, true)
  assert.equal(h.run('panelAnalysisRun.phase'), 'completed')
  assert.deepEqual(h.panelMessages().slice(-3).map(m => m.action), ['submit', 'status', 'status'])
})

test('同分 P 已有任务时进入已有进度，不开放另一次确认', async () => {
  const h = harness()
  h.api.quote = ({ scope }) => quoteFor(scope, { active_job_id: 'shared-job', can_apply: false })
  h.api.status = () => ({ ok: true, data: chain('running', {
    id: 'shared-job', kind: 'analysis_chain_standardize', details: { is_mine: false },
    steps: { formal_summary: { status: 'running' } },
  }) })
  await h.connect()
  await h.click()
  await flush()
  assert.equal(h.modal().querySelector('dialog').open, false)
  assert.deepEqual(h.panelMessages().map(m => m.action), ['quote', 'status'])
  assert.equal(h.panelMessages().at(-1).jobId, 'shared-job')
  assert.equal(h.progress.testPrivateRoot.querySelector('[data-progress-title]').textContent, '正在分析')
  assert.equal(h.progress.testPrivateRoot.querySelector('[data-steps]').children.length, 2)
  assert.equal(h.run('activePanelTab'), 'model')
  h.run('activePanelTab="official"; renderPanelAnalysisProgress()')
  assert.equal(h.progress.hidden, true)
  h.pagehide()
  assert.equal(h.run('panelAnalysisRun'), null)
})

test('费用预览随报价变化失效，非知识收尾显示本人退回积分，失败步骤以正式回执为准', async () => {
  const h = harness()
  h.api.quote = ({ scope }) => scope === 'typed' ? quoteFor(scope)
    : quoteFor(scope, { segments: [{ segment: 'A', amount: 12 }], required_credits: 12 })
  await h.connect()
  await h.click()
  assert.equal(h.modal().querySelectorAll('[data-choice]')[1].querySelector('.item-fee').textContent, '')
  assert.equal(modalValue(h, 'total').nodes.strong.textContent, '12 积分')
  modalValue(h, 'cancel').emit('click')
  h.api.quote = ({ scope }) => quoteFor(scope)
  h.api.submit = () => ({ ok: true, data: { job_id: 'new-job', status: 'queued', chain: chain('queued') } })
  h.api.status = () => ({ ok: true, data: { ...chain('succeeded', { details: { is_mine: true, released_credits: 20 } }), non_knowledge: true } })
  await h.click()
  h.modal().querySelectorAll('input')[1].emit('change')
  await flush()
  modalValue(h, 'confirm').emit('click')
  await flush()
  await h.fireTimer(2500)
  const root = h.progress.testPrivateRoot
  assert.match(root.querySelector('[data-progress-note]').textContent, /非知识类.*已退回 20 积分/)
  h.api.submit = () => ({ ok: true, data: { job_id: 'new-job', status: 'failed', chain: chain('failed', {
    details: { failed_step: 'components' },
    steps: { formal_summary: { status: 'failed' }, components: { status: 'not_started' } },
  }) } })
  await h.click()
  h.modal().querySelectorAll('input')[1].emit('change')
  await flush()
  modalValue(h, 'confirm').emit('click')
  await flush()
  assert.match(root.querySelector('[data-progress-note]').textContent, /^结构整理未能完成/)
  assert.equal(root.querySelector('[data-steps]').children[3].dataset.state, 'failed')
})

test('过期报价、非知识、未收录、配置错误和老授权均不能直接提交', async () => {
  const h = harness()
  await h.connect()
  await h.click()
  h.advance(301000)
  modalValue(h, 'confirm').emit('click')
  assert.match(modalValue(h, 'notice').textContent, /报价已过期/)
  assert.equal(h.panelMessages().some(m => m.action === 'submit'), false)
  const cases = [
    [() => quoteFor('typed', { non_knowledge: true }), /非知识类/],
    [() => ({ ok: false, status: 404 }), /尚未收录/],
    [() => ({ ok: false, status: 409 }), /核对字幕/],
    [() => quoteFor('typed', { page_number: 3 }), /暂时无法确认/],
    [() => quoteFor('typed', { missing: ['B'], required_credits: 99 }), /暂时无法确认 AI 处理费/],
    [({ scope }) => quoteFor(scope, { available_credits: 0 }), /可用积分不足/],
    [() => ({ ok: false, status: 403 }), /允许在插件中确认积分分析/],
  ]
  for (const [quote, notice] of cases) {
    modalValue(h, 'cancel').emit('click')
    h.api.quote = quote
    await h.click()
    assert.match(modalValue(h, 'notice').textContent, notice)
    assert.notEqual(modalValue(h, 'confirm').textContent, '确认并提交')
  }
  assert.equal(h.messages.filter(m => m.type === 'SERVER_AUTH_BEGIN_WEB_CONNECT').length, 0)
  modalValue(h, 'confirm').emit('click')
  await flush()
  assert.equal(h.messages.filter(m => m.type === 'SERVER_AUTH_BEGIN_WEB_CONNECT').length, 1)
  assert.equal(h.panelMessages().some(m => m.action === 'submit'), false)
})

test('旧响应与旧确认在切 P、切 BV、切账号或刷新后均失效', async () => {
  for (const change of [
    h => { h.location.search = '?p=2' },
    h => { h.location.pathname = `/video/${otherBvid}` },
    h => h.switchAccount(),
    h => h.pagehide(),
  ]) {
    const h = harness()
    await h.connect()
    await h.click()
    const oldConfirm = modalValue(h, 'confirm')
    let release
    h.api.quote = () => new Promise(resolve => { release = resolve })
    h.modal().querySelectorAll('input')[1].emit('change')
    await flush()
    change(h)
    oldConfirm.emit('click')
    release(quoteFor('typed'))
    await flush()
    oldConfirm.emit('click')
    assert.equal(h.panelMessages().some(m => m.action === 'submit'), false)
  }
})


test('单补专题直达专题，两页共用同一个进度，完成时原地读取新成品，其他页不抢焦点', async () => {
  for (const tab of ['analysis', 'model', 'transcript']) {
    const h = harness()
    h.api.quote = ({ scope }) => quoteFor(scope, { missing: ['B'], segments: [{ segment: 'B', amount: 20 }], required_credits: 20 })
    h.api.submit = () => ({ ok: true, data: { job_id: 'new-job', status: 'running', chain: chain('running') } })
    h.api.status = () => ({ ok: true, data: chain('succeeded') })
    await h.connect()
    await h.click()
    modalValue(h, 'confirm').emit('click')
    await flush()
    assert.deepEqual(h.reading, ['analysis'])
    assert.equal(h.progress.hidden, false)
    h.run('switchPanelTab("model")')
    assert.equal(h.progress.hidden, false)
    h.run('switchPanelTab("' + tab + '")')
    assert.equal(h.progress.hidden, tab === 'transcript')
    const before = h.reading.length
    await h.fireTimer(2500)
    assert.equal(h.run('activePanelTab'), tab)
    assert.equal(h.progress.hidden, true)
    assert.deepEqual(h.reading.slice(before), tab === 'analysis' ? ['analysis'] : [])
    assert.deepEqual(h.resultRefreshes, ['check'])
    assert.equal(h.panelMessages().filter(m => m.action === 'status').length, 1)
    assert.equal(h.panelMessages().filter(m => m.action === 'submit').length, 1)
  }
})

test('全文与专题一起申请时默认看全文，主动切到专题后完成就展示专题', async () => {
  const h = harness()
  h.api.submit = () => ({ ok: true, data: { job_id: 'new-job', status: 'queued', chain: chain('queued') } })
  h.api.status = () => ({ ok: true, data: chain('succeeded') })
  await h.connect()
  await h.click()
  h.modal().querySelectorAll('input')[1].emit('change')
  await flush()
  modalValue(h, 'confirm').emit('click')
  await flush()
  assert.deepEqual(h.reading, ['model'])
  h.run('switchPanelTab("analysis")')
  assert.equal(h.progress.hidden, false)
  await h.fireTimer(2500)
  assert.deepEqual(h.reading, ['model','analysis','analysis'])
})

test('缺失专题的入口默认选齐前置全文并提示费目，仍可独立选择全文', async () => {
  const h = harness()
  await h.connect()
  h.run('activePanelTab="analysis"')
  const guide = h.run('missingReadingGuide({video:{},transcript:{content_text:"已有字幕"}},"analysis",true)')
  assert.match(guide.text, /先完成全文梳理，可一并申请/)
  await h.click()
  assert.deepEqual(h.modal().querySelectorAll('input').map(input => input.checked), [true, true])
  assert.match(modalValue(h, 'topic-prerequisite').textContent, /需要先完成全文梳理/)
  assert.equal(modalValue(h, 'total').nodes.strong.textContent, '30 积分')
  h.modal().querySelectorAll('input')[1].emit('change')
  await flush()
  assert.equal(modalValue(h, 'total').nodes.strong.textContent, '10 积分')
  assert.equal(h.panelMessages().filter(message => message.action === 'submit').length, 0)
})

test('重开面板时仅查询一次已有任务，阅读页共用进度，取消后保留具体原因和实退', async () => {
  const h = harness()
  await h.connect()
  h.api.status = () => ({ ok: true, data: chain('running', { id: 'existing-job' }) })
  const project = '{video:{},formal_summary:{content_markdown:"旧全文"},transcript:{content_text:"字幕"}}'
  await Promise.all([h.run(`recoverPanelAnalysisRun(${project})`), h.run(`recoverPanelAnalysisRun(${project})`)])
  assert.deepEqual(h.panelMessages().map(message => [message.action, message.jobId]), [['status', undefined]])
  assert.deepEqual(h.reading, [])
  assert.equal(h.progress.hidden, false)
  h.run('switchPanelTab("analysis")')
  assert.equal(h.progress.hidden, false)
  await h.run(`renderMissingReading(${project},"analysis",panelRenderToken)`)
  assert.match(h.rendered.at(-1), /data-collection-state="processing"/)
  assert.doesNotMatch(h.rendered.at(-1), /data-reading-guide="analysis"/)
  h.api.status = () => ({ ok: true, data: chain('cancelled', {
    id: 'existing-job',
    details: { failure_code: 'cancelled', failure_reason: '专题申请已取消。', is_mine: true, released_credits: 20 },
  }) })
  await h.fireTimer(2500)
  assert.equal(h.progress.hidden, false)
  const root = h.progress.testPrivateRoot
  assert.equal(root.querySelector('[data-progress-title]').textContent, '分析已取消')
  assert.match(root.querySelector('[data-progress-note]').textContent, /专题申请已取消。已退回 20 积分。/)
  await h.run(`renderMissingReading(${project},"analysis",panelRenderToken)`)
  assert.match(h.rendered.at(-1), /data-reading-guide="analysis">重新申请专题解读/)
  await h.click()
  assert.equal(modalValue(h, 'confirm').textContent, '确认并提交')
  assert.equal(h.panelMessages().filter(message => message.action === 'submit').length, 0)
})

test('拒绝过期报价后可重新询价确认，旧任务异常技术文本不显示', async () => {
  const h = harness()
  await h.connect()
  await h.click()
  h.api.submit = () => ({ ok: false, status: 409 })
  modalValue(h, 'confirm').emit('click')
  await flush()
  const root = h.progress.testPrivateRoot
  assert.match(root.querySelector('[data-progress-note]').textContent, /在缺项页重新核对/)
  const project = '{video:{},transcript:{content_text:"字幕"}}'
  await h.run(`renderMissingReading(${project},"model",panelRenderToken)`)
  assert.match(h.rendered.at(-1), /data-reading-guide="analysis">重新申请全文梳理/)
  assert.equal(h.panelMessages().filter(message => message.action === 'submit').length, 1)
  h.api.submit = () => ({ ok: true, data: { job_id: 'new-job', chain: chain('failed', {
    kind: 'analysis_chain_standardize',
    details: { failure_code: 'unknown', failure_reason: 'ValueError: raw <debug>' },
  }) } })
  await h.click()
  modalValue(h, 'confirm').emit('click')
  await flush()
  assert.match(root.querySelector('[data-progress-note]').textContent, /暂时无法确认具体原因/)
  assert.doesNotMatch(root.querySelector('[data-progress-note]').textContent, /ValueError|debug/)
})
