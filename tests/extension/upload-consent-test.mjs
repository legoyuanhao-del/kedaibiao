import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import vm from 'node:vm'

const source = await readFile(new URL('../../extension/content.js', import.meta.url), 'utf8')

function functionSource(name, async = false) {
  const marker = `${async ? 'async ' : ''}function ${name}(`
  const start = source.indexOf(marker)
  assert.ok(start >= 0, `未找到 ${name}`)
  const end = source.indexOf('\n}', start)
  assert.ok(end > start, `未找到 ${name} 的结束位置`)
  return source.slice(start, end + 2)
}

const requests = []
let confirmAnswer = false
let confirmCalls = 0
const context = vm.createContext({ DEFAULT_SERVER: "https://kedaibiao.legogogogo.cn",
  URL,
  location: { href: 'https://www.bilibili.com/video/BV1A12345678' },
  window: { confirm(message) { confirmCalls += 1; context.lastMessage = message; return confirmAnswer } },
  chrome: { runtime: { async sendMessage(message) { requests.push(message); return { ok: true, data: { accepted: true } } } } },
  console,
})
vm.runInContext('let activeUploadConsent = null; let uploadConsentFlowPending = false;', context)
const helperStart = source.indexOf('function showUploadConsentModal(')
const helperEnd = source.indexOf('async function postToServer(', helperStart)
assert.ok(helperStart >= 0 && helperEnd > helperStart, '未找到上传同意与请求辅助函数')
vm.runInContext(source.slice(helperStart, helperEnd), context)
vm.runInContext(functionSource('requestServerUrl', true), context)

const withConsent = vm.runInContext('withUploadConsent', context)
const requestServerUrl = vm.runInContext('requestServerUrl', context)

// 0 项不弹确认；单条/多条取消都必须是 0 次非 GET 写请求。
assert.equal(await withConsent(0, '空批次', async () => {}), false)
assert.equal(confirmCalls, 0)
for (const count of [1, 4]) {
  confirmAnswer = false
  const before = requests.length
  assert.equal(await withConsent(count, '测试批次', async () => {
    await requestServerUrl('https://example.test/api/videos/capture', { method: 'POST', body: { count } })
  }), false)
  assert.equal(requests.length, before, `取消 ${count} 项时不应发出写请求`)
}

// 确认只在当前这一次动作内生效，单条和多条批次均可写；动作结束后立刻失效。
for (const count of [1, 4]) {
  confirmAnswer = true
  const before = requests.length
  assert.equal(await withConsent(count, '测试批次', async () => {
    for (let index = 0; index < count; index += 1) {
      await requestServerUrl('https://example.test/api/videos/capture', { method: 'POST', body: { index } })
    }
  }), true)
  assert.equal(requests.length - before, count)
  await assert.rejects(
    requestServerUrl('https://example.test/api/videos/capture', { method: 'POST', body: {} }),
    /需要先阅读并确认上传说明/,
  )
}

// 查询仍可无提示进行；不相关的普通服务端 POST 不被扩大拦截。
const beforeRead = requests.length
await requestServerUrl('https://example.test/api/videos/by-bvid/BV1A12345678/detail')
assert.equal(requests.length, beforeRead + 1)
await requestServerUrl('https://example.test/api/other-action', { method: 'POST', body: {} })
assert.equal(requests.length, beforeRead + 2)

assert.match(context.lastMessage, /长期保留/)
assert.match(context.lastMessage, /公开知识库/)
assert.match(context.lastMessage, /遮罩后的手机号或B站昵称/)
assert.match(context.lastMessage, /取消不会提交资料/)
assert.match(context.lastMessage, /privacy\.html/)
assert.match(context.lastMessage, /support\.html/)

assert.doesNotMatch(source, /async function summarize\(/, '一期不再携带旧内联生成函数')
// 所有实际入口在工作开始前申请一次性同意；不存在绕开统一请求层的直连上传。
for (const name of ['saveAllToServer', 'downloadSelectedParts', 'runBatchImport']) {
  assert.match(functionSource(name, true), /withUploadConsent/, `${name} 必须先确认`)
}
const retryStart = source.lastIndexOf('async function retryConclusions(')
assert.ok(retryStart >= 0)
assert.match(source.slice(retryStart, source.indexOf('\n}', retryStart) + 2), /withUploadConsent/, '补抓总结必须先确认')
assert.doesNotMatch(source, /chrome\.runtime\.sendMessage\(\s*\{[\s\S]{0,220}?method:\s*["']POST/, '禁止直接绕过请求层发送 POST')
assert.match(source, /class="blih-disclosure"[\s\S]*当前\s*BV\s*号[\s\S]*privacy\.html[\s\S]*support\.html/)

// 实跑四个真实入口的取消分支；网络、页面状态均由替身提供，绝不访问生产写接口。
const flowRequests = []
const flowMessages = []
const videos = new Map()
let flowConfirmCalls = 0
let flowConfirmMessage = ''
const flowContext = vm.createContext({ DEFAULT_SERVER: "https://kedaibiao.legogogogo.cn",
  URL,
  location: { href: 'https://www.bilibili.com/video/BV1A12345678' },
  window: { confirm(message) { flowConfirmCalls += 1; flowConfirmMessage = message; return false } },
  chrome: { runtime: { async sendMessage(message) { flowMessages.push(message); return { ok: true, data: {} } } } },
  batchState: { running: false, stop: false, selected: [], statusMap: {} },
  getBatchVideoByBvid: (bvid) => videos.get(bvid) || {},
  isBatchPaidVideo: (video) => Boolean(video.paid),
  setBatchStatus: (...args) => flowMessages.push({ type: 'status', args }),
  setSpaceBody: (...args) => flowMessages.push({ type: 'body', args }),
  getFromServer: async (path) => { flowRequests.push({ method: 'GET', path }); return flowContext.partStatus || {} },
  console,
})
vm.runInContext('let activeUploadConsent = null; let uploadConsentFlowPending = false;', flowContext)
vm.runInContext(source.slice(helperStart, helperEnd), flowContext)
for (const name of ['saveAllToServer', 'downloadSelectedParts', 'runBatchImport']) {
  vm.runInContext(functionSource(name, true), flowContext)
}
const activeRetryStart = source.lastIndexOf('async function retryConclusions(')
vm.runInContext(source.slice(activeRetryStart, source.indexOf('\n}', activeRetryStart) + 2), flowContext)

// 单视频取消：真正调用 saveAllToServer，上传回调未运行。
await vm.runInContext('saveAllToServer()', flowContext)
assert.match(flowConfirmMessage, /当前视频页面链接/)
assert.equal(flowMessages.some((message) => message.type === 'SERVER_FETCH' && message.method !== 'GET'), false)

// UP主批量：0 项不弹窗；1 项取消；多选时已完成/付费项先跳过，只向确认框报告待处理数。
flowContext.batchState.selected = []
let beforeConfirm = flowConfirmCalls
await vm.runInContext('runBatchImport()', flowContext)
assert.equal(flowConfirmCalls, beforeConfirm, 'UP主批量 0 项不弹确认')

flowContext.batchState.selected = ['todo-one']
flowContext.batchState.statusMap = {}
beforeConfirm = flowConfirmCalls
await vm.runInContext('runBatchImport()', flowContext)
assert.equal(flowConfirmCalls, beforeConfirm + 1)
assert.match(flowConfirmMessage, /最多 1 个视频/)

videos.set('paid', { paid: true })
flowContext.batchState.selected = ['todo-a', 'todo-b', 'completed', 'paid']
flowContext.batchState.statusMap = { completed: { sub: { code: 'success' }, conclusion: { code: 'success' } } }
beforeConfirm = flowConfirmCalls
await vm.runInContext('runBatchImport()', flowContext)
assert.equal(flowConfirmCalls, beforeConfirm + 1)
assert.match(flowConfirmMessage, /最多 2 个视频/)
assert.equal(flowContext.batchState.running, false, '取消后批量任务不得启动')

// 分P：已有双勾的跳过，不弹窗；1 / 多个未完成分P取消均只有查重 GET，无写请求。
const fakeOverlay = {
  querySelector(selector) {
    if (selector === '.blih-parts-progress') return this.progress || (this.progress = { textContent: '' })
    if (selector === '.blih-parts-start') return this.start || (this.start = { disabled: false })
    return null
  },
}
flowContext.partStatus = { 1: { has_transcript: true, has_quick: true } }
beforeConfirm = flowConfirmCalls
await vm.runInContext('downloadSelectedParts("BV1A12345678", { pages: [] }, [1], fakeOverlay)', Object.assign(flowContext, { fakeOverlay }))
assert.equal(flowConfirmCalls, beforeConfirm, '已完成分P不弹确认')
assert.equal(fakeOverlay.progress.textContent, '所选分P都已保存，无需再次提交。')

flowContext.partStatus = {}
const requestsBeforeParts = flowRequests.length
await vm.runInContext('downloadSelectedParts("BV1A12345678", { pages: [] }, [1], fakeOverlay)', flowContext)
assert.match(flowConfirmMessage, /最多 1 个视频/)
assert.equal(flowRequests.length, requestsBeforeParts + 1, '取消分P只允许一次查重 GET')

flowContext.partStatus = { 1: { has_transcript: true, has_quick: true } }
const requestsBeforeManyParts = flowRequests.length
await vm.runInContext('downloadSelectedParts("BV1A12345678", { pages: [] }, [1, 2, 3], fakeOverlay)', flowContext)
assert.match(flowConfirmMessage, /最多 2 个视频/)
assert.equal(flowRequests.slice(requestsBeforeManyParts).every((request) => request.method === 'GET'), true)

// 补抓总结：未选择待处理项不弹窗；选中 1 / 多条时取消均不触发服务端写入。
flowContext.batchState.selected = []
beforeConfirm = flowConfirmCalls
await vm.runInContext('retryConclusions()', flowContext)
assert.equal(flowConfirmCalls, beforeConfirm)
flowContext.batchState.selected = ['retry-one']
flowContext.batchState.statusMap = { 'retry-one': { sub: { code: 'success' }, conclusion: { code: 'pending' } } }
await vm.runInContext('retryConclusions()', flowContext)
assert.match(flowConfirmMessage, /最多 1 个视频/)
flowContext.batchState.selected = ['retry-a', 'retry-b', 'already-done']
flowContext.batchState.statusMap = {
  'retry-a': { sub: { code: 'success' }, conclusion: { code: 'pending' } },
  'retry-b': { sub: { code: 'success' }, conclusion: { code: 'failed' } },
  'already-done': { sub: { code: 'success' }, conclusion: { code: 'success' } },
}
await vm.runInContext('retryConclusions()', flowContext)
assert.match(flowConfirmMessage, /最多 2 个视频/)
assert.equal(flowMessages.some((message) => message.type === 'SERVER_FETCH' && message.method !== 'GET'), false, '实际入口取消分支应为零写请求')

console.log('upload consent PASS: 0/1/多条真实入口取消分支、完成项跳过、无任何写请求')
