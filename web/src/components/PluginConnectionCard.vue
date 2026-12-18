<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { clearCompletedPluginReturn } from '@/auth/navigation.js'
import { get, post, del } from '@/api/client.js'

const route = useRoute()
const emit = defineEmits(['connection-status'])
const connectionReturn = route.fullPath
const endpoint = '/me/extension-authorizations'
const readyTimeout = 3000
const connectTimeout = 15000
const connecting = computed(() => route.query.plugin_connect === '1')
const ttlMode = ref('30d')
const allowAnalysis = ref(false)
const busy = ref(false)
const connections = ref([])
const listError = ref('')
const loading = ref(false)
const notice = ref('')
const failed = ref(false)
const card = ref(null)
let active = true
let listRequest = 0
let attempt = null
let usedLegacyState = null

function isAccountWindow() {
  return window.top === window && route.path === '/me'
}

function validState(state) {
  return typeof state === 'string' && /^[a-f0-9]{32}$/.test(state)
}

function finishAttempt(current) {
  clearTimeout(current.timer)
  attempt = null
  busy.value = false
}

async function revokeUnusedGrant(id, message) {
  if (!Number.isSafeInteger(id) || id <= 0) return
  try {
    await del(endpoint + '/' + id)
  } catch (error) {
    if (active && !attempt && notice.value === message && error.status !== 404) {
      notice.value = message + ' 如列表有本次新授权，可手动断开。'
    }
  }
  if (active) void loadConnections()
}

function failAttempt(current, message) {
  finishAttempt(current)
  failed.value = true
  notice.value = message
  void revokeUnusedGrant(current.grantId, message)
}

function waitFor(current, phase, duration, timeoutMessage) {
  clearTimeout(current.timer)
  current.phase = phase
  current.deadline = Date.now() + duration
  current.timer = setTimeout(() => {
    if (attempt === current && current.phase === phase) failAttempt(current, timeoutMessage)
  }, duration)
}

function receivePlugin(event) {
  const current = attempt
  if (!current || !isAccountWindow() || event.source !== window || event.origin !== window.location.origin ||
      event.data?.source !== 'KEDAIBIAO_EXTENSION' || Date.now() >= current.deadline) return
  const { type, requestId, state } = event.data
  if (current.phase === 'ready' && type === 'PLUGIN_AUTH_READY' && requestId === current.requestId && validState(state)) {
    if (current.allowAnalysis && event.data.panelAnalysis !== true) {
      failAttempt(current, '请先更新至支持积分分析的插件，再刷新此页连接。也可以取消勾选，继续使用阅读和收录。')
      return
    }
    current.state = state
    return issueAuthorization(current)
  }
  if (current.phase !== 'connected' || type !== 'PLUGIN_AUTH_CONNECTED' || state !== current.state) return
  finishAttempt(current)
  if (!current.requestId) clearCompletedPluginReturn(connectionReturn)
  notice.value = '插件已自动连接完成。'
  return loadConnections()
}

onMounted(() => {
  window.addEventListener('message', receivePlugin)
  if (connecting.value || route.hash === '#plugin-connection') card.value?.scrollIntoView({ block: 'start' })
  loadConnections()
})
watch(() => route.hash, hash => {
  if (hash === '#plugin-connection') card.value?.scrollIntoView({ block: 'start' })
}, { flush: 'post' })
onUnmounted(() => {
  active = false
  if (attempt) finishAttempt(attempt)
  window.removeEventListener('message', receivePlugin)
})

async function loadConnections() {
  const request = ++listRequest
  loading.value = true
  listError.value = ''
  emit('connection-status', 'loading')
  try {
    const rows = await get(endpoint)
    if (active && request === listRequest) {
      connections.value = rows
      emit('connection-status', rows.length ? 'connected' : 'disconnected')
    }
  } catch (error) {
    if (active && request === listRequest) {
      listError.value = error.message || '暂时无法读取插件授权。'
      emit('connection-status', 'unknown')
    }
  } finally {
    if (request === listRequest) loading.value = false
  }
}

function connectPlugin() {
  if (busy.value) return
  failed.value = false
  const state = connecting.value ? route.query.state : null
  if (!isAccountWindow() || (connecting.value && (!validState(state) || state === usedLegacyState))) {
    failed.value = true
    notice.value = '此连接请求已失效，请从插件重新发起连接。'
    return
  }
  const current = { state, requestId: state ? null : window.crypto.randomUUID(), ttlMode: ttlMode.value, allowAnalysis: allowAnalysis.value }
  attempt = current
  busy.value = true
  notice.value = '正在连接插件…'

  if (state) return issueAuthorization(current)
  waitFor(current, 'ready', readyTimeout, '未收到插件响应。请更新插件，或从插件内发起连接。')
  window.postMessage({
    source: 'KEDAIBIAO_WEB_AUTH',
    type: 'PLUGIN_AUTH_REQUEST',
    requestId: current.requestId,
  }, window.location.origin)
}

async function issueAuthorization(current) {
  waitFor(current, 'issuing', connectTimeout, '连接请求超时，请重试。')
  try {
    if (current.allowAnalysis && !current.requestId && route.query.panel_analysis !== '1') {
      failAttempt(current, '请更新插件并从新版重新连接，或取消勾选后只连接阅读与收录。')
      return
    }
    const result = await post(endpoint, { label: '浏览器插件连接', ttl_mode: current.ttlMode, allow_analysis: current.allowAnalysis })
    if (attempt !== current) {
      void revokeUnusedGrant(result?.id, '连接请求超时，请重试。')
      return
    }
    current.grantId = result?.id
    if (current.allowAnalysis && !result.scopes?.includes('extension:analysis')) {
      failAttempt(current, '当前网站暂不支持插件内申请，请稍后重试。')
      return
    }
    if (!isAccountWindow() || Date.now() >= current.deadline) {
      failAttempt(current, '连接请求超时，请重试。')
      return
    }
    const { token, expires_at, ttl_mode, never_expires } = result || {}
    if (typeof token !== 'string' || !token || !(Date.parse(expires_at) > Date.now())) {
      throw new Error('未取得有效的插件授权，请重试。')
    }
    if (!current.requestId) usedLegacyState = current.state
    waitFor(current, 'connected', connectTimeout, current.requestId
      ? '未确认插件连接，请重试或从插件内发起连接。'
      : '这次连接未获确认，请从插件重新发起连接。')
    window.postMessage({
      source: 'KEDAIBIAO_WEB_AUTH', type: 'PLUGIN_AUTH_RESULT', state: current.state,
      token, expires_at, ttl_mode, never_expires,
    }, window.location.origin)
  } catch (error) {
    if (attempt === current) failAttempt(current, error.message || '暂时无法连接插件，请重试。')
  }
}

async function disconnect(id) {
  if (busy.value) return
  busy.value = true
  failed.value = false
  try {
    await del(id == null ? endpoint : endpoint + '/' + id)
    connections.value = connections.value.filter(row => id != null && row.id !== id)
    notice.value = id == null ? '已撤销全部插件连接。' : '已断开此插件连接。'
    await loadConnections()
  } catch (error) {
    failed.value = true
    notice.value = error.message || '断开未确认，请稍后重试。'
    await loadConnections()
  } finally { busy.value = false }
}

const dateLabel = value => new Date(value).toLocaleString('zh-CN')
</script>

<template>
  <section id="plugin-connection" ref="card" class="plugin-connection" :class="{ connecting }" aria-labelledby="plugin-connection-title">
    <h3 id="plugin-connection-title">连接浏览器插件</h3>
    <p v-if="connecting" class="prompt">请确认连接「课代表」浏览器插件。</p>
    <p>连接后可阅读、收录并查询可用积分。插件不能改密、兑换积分或管理账号。改密、换绑邮箱、账号封禁或断开连接后，插件授权失效。</p>
    <label class="allow-analysis"><input v-model="allowAnalysis" :disabled="busy" type="checkbox">
      允许在插件中确认积分分析
    </label>
    <p>勾选并连接后，可在 B 站侧栏申请全文梳理和专题分析。每次确认 AI 处理费后才预占积分，失败的项目会退回。</p>
    <fieldset :disabled="busy">
      <legend>连接有效期</legend>
      <label><input v-model="ttlMode" type="radio" name="plugin-ttl" value="30d">30 天（推荐）</label>
      <label><input v-model="ttlMode" type="radio" name="plugin-ttl" value="permanent">长期有效（直到你在网站手动断开）</label>
    </fieldset>
    <button class="primary" type="button" :disabled="busy" @click="connectPlugin">{{ connecting ? '确认连接插件' : '连接插件' }}</button>
    <p v-if="notice" role="status" :class="{ failed }">{{ notice }}</p>
    <h4>有效插件授权</h4>
    <p v-if="listError" role="alert">{{ listError }} <button type="button" @click="loadConnections">重试</button></p>
    <p v-else-if="loading" role="status">正在读取连接…</p>
    <p v-else-if="!connections.length">暂无活跃连接。</p>
    <ul v-if="connections.length">
      <li v-for="row in connections" :key="row.id">
        <div><strong>{{ row.label }}</strong><small>{{ row.scopes?.includes('extension:analysis') ? '可确认积分分析' : '阅读与收录' }}</small><small>创建于 {{ dateLabel(row.created_at) }}</small></div>
        <span v-if="row.never_expires" class="badge">长期有效</span>
        <small v-else>到期 {{ dateLabel(row.expires_at) }}</small>
        <button type="button" :disabled="busy" :aria-label="'断开' + row.label" @click="disconnect(row.id)">断开</button>
      </li>
    </ul>
    <button type="button" :disabled="busy || (!connections.length && !listError)" @click="disconnect()">撤销全部连接</button>
  </section>
</template>

<style scoped>
.plugin-connection { padding:20px;border:1px solid var(--ui-line);border-radius:10px;background:var(--ui-card);margin:16px 0;scroll-margin-top:80px;color:var(--ui-text); }
.plugin-connection.connecting { border-color:var(--ui-accent);box-shadow:0 0 0 2px var(--ui-accent-soft); }
h3,h4 { margin:0 0 8px; }
h4 { margin-top:24px; }
p, label, small, li, button, legend { font-size:.8125rem; }
p { line-height:1.7;color:var(--ui-secondary); }
.prompt { color:var(--ui-accent-hover);font-weight:650; }
.allow-analysis { font-weight:650; cursor:pointer; padding:6px 0; }
fieldset { display:flex;gap:8px 18px;flex-wrap:wrap;margin:16px 0;padding:10px 12px;border:1px solid var(--ui-line);border-radius:7px; }
fieldset label { display:inline-flex;gap:6px;align-items:center;cursor:pointer; }
input[type=radio] { accent-color:var(--ui-accent); }
button { min-height:36px;padding:6px 12px;cursor:pointer;background:var(--ui-card);color:var(--ui-text);border:1px solid var(--ui-line-strong);border-radius:6px; }
button:hover { background:var(--ui-soft); }
button.primary { background:var(--ui-accent);color:white;border-color:var(--ui-accent); }
button.primary:hover { background:var(--ui-accent-hover); }
button:disabled { opacity:.55;cursor:default; }
small { display:block;color:var(--ui-secondary); }
ul { list-style:none;padding:0; }
li { display:flex;align-items:center;gap:8px 16px;flex-wrap:wrap;padding:10px 0;border-top:1px solid var(--ui-line); }
li div { flex:1 1 12em;overflow-wrap:anywhere; }
.badge { padding:2px 8px;border-radius:20px;color:var(--ui-link);background:var(--ui-secondary-soft); }
.failed { color:var(--ui-error); }
</style>
