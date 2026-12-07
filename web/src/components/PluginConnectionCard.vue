<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { clearCompletedPluginReturn } from '@/auth/navigation.js'
import { get, post, del } from '@/api/client.js'

const route = useRoute()
const endpoint = '/me/extension-authorizations'
const connecting = computed(() => route.query.plugin_connect === '1')
const ttlMode = ref('30d')
const issued = ref(null)
const busy = ref(false)
const connections = ref([])
const listError = ref('')
const loading = ref(false)
const notice = ref('')
const failed = ref(false)
const card = ref(null)
const codeInput = ref(null)
let active = true
let listRequest = 0

function confirmPlugin(event) {
  if (!issued.value || !connecting.value || event.source !== window || event.origin !== window.location.origin ||
      event.data?.source !== 'KEDAIBIAO_EXTENSION' || event.data?.type !== 'PLUGIN_AUTH_CONNECTED' ||
      !route.query.state || event.data.state !== route.query.state) return
  notice.value = '插件已自动连接完成。'
}

onMounted(() => {
  window.addEventListener('message', confirmPlugin)
  if (connecting.value || route.hash === '#plugin-connection') card.value?.scrollIntoView({ block: 'start' })
  loadConnections()
})
onUnmounted(() => { active = false; window.removeEventListener('message', confirmPlugin) })

async function loadConnections() {
  const request = ++listRequest
  loading.value = true
  listError.value = ''
  try {
    const rows = await get(endpoint)
    if (request === listRequest) connections.value = rows
  } catch (error) {
    if (request === listRequest) listError.value = error.message || '暂时无法读取已连接插件。'
  } finally {
    if (request === listRequest) loading.value = false
  }
}

async function createCode() {
  if (busy.value) return
  busy.value = true
  issued.value = null
  failed.value = false
  notice.value = ''
  const state = route.query.state
  try {
    const result = await post(endpoint, { label: '浏览器插件连接', ttl_mode: ttlMode.value })
    if (!active) return
    if (!result?.token || !result.expires_at) throw new Error('暂未取得有效连接码，请重试。')
    issued.value = result
    notice.value = '已签发连接凭据，请展开下方区域复制连接码。'
    if (connecting.value) {
      clearCompletedPluginReturn(route.fullPath)
      const { token, expires_at, ttl_mode, never_expires } = result
      const message = { source: 'KEDAIBIAO_WEB_AUTH', type: 'PLUGIN_AUTH_RESULT', token, expires_at, ttl_mode, never_expires }
      if (typeof state === 'string' && /^[\x21-\x7E]+$/.test(state)) message.state = state
      window.postMessage(message, window.location.origin)
      notice.value = '已签发连接凭据，若插件已就绪将自动完成连接。'
    }
    await loadConnections()
  } catch (error) {
    failed.value = true
    notice.value = error.message || '暂时无法领取连接码。'
  } finally { busy.value = false }
}

async function copyCode() {
  if (!issued.value) return
  try {
    await navigator.clipboard.writeText(issued.value.token)
    notice.value = '已复制，请在插件“更多 → 连接账号”中粘贴。'
  } catch {
    codeInput.value?.select()
    notice.value = '请复制已选中的连接码，再粘贴到插件。'
  }
}

async function disconnect(id) {
  if (busy.value) return
  busy.value = true
  failed.value = false
  try {
    await del(id == null ? endpoint : endpoint + '/' + id)
    if (id == null || issued.value?.id === id) issued.value = null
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
    <p v-if="connecting" class="prompt">正在连接「课代表」浏览器插件，确认后将自动完成连接。</p>
    <p>无需向插件提供网站密码。连接码不包含管理员、改密、积分卡核销或付费生成权限。改密、换绑邮箱、账号封禁或断开连接后立即失效。</p>
    <fieldset :disabled="busy">
      <legend>连接有效期</legend>
      <label><input v-model="ttlMode" type="radio" name="plugin-ttl" value="30d">30 天（推荐）</label>
      <label><input v-model="ttlMode" type="radio" name="plugin-ttl" value="permanent">长期有效（直到你在网站手动断开）</label>
    </fieldset>
    <button class="primary" type="button" :disabled="busy" @click="createCode">{{ connecting ? '确认连接插件' : '领取插件连接码' }}</button>
    <p v-if="notice" role="status" :class="{ failed }">{{ notice }}</p>
    <details v-if="issued" class="manual">
      <summary>手动复制连接码（兼容旧版或兜底）</summary>
      <label for="plugin-connection-code">本次连接码仅在这里显示一次，请勿转发。</label>
      <input id="plugin-connection-code" ref="codeInput" :value="issued.token" readonly autocomplete="off" spellcheck="false">
      <button type="button" @click="copyCode">复制连接码</button>
    </details>
    <h4>已连接插件</h4>
    <p v-if="listError" role="alert">{{ listError }} <button type="button" @click="loadConnections">重试</button></p>
    <p v-else-if="loading" role="status">正在读取连接…</p>
    <p v-else-if="!connections.length">暂无活跃连接。</p>
    <ul v-if="connections.length">
      <li v-for="row in connections" :key="row.id">
        <div><strong>{{ row.label }}</strong><small>创建于 {{ dateLabel(row.created_at) }}</small></div>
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
p, label, small, li, button, summary, legend { font-size:.8125rem; }
p { line-height:1.7;color:var(--ui-secondary); }
.prompt { color:var(--ui-accent-hover);font-weight:650; }
fieldset { display:flex;gap:8px 18px;flex-wrap:wrap;margin:16px 0;padding:10px 12px;border:1px solid var(--ui-line);border-radius:7px; }
fieldset label { display:inline-flex;gap:6px;align-items:center;cursor:pointer; }
input[type=radio] { accent-color:var(--ui-accent); }
button { min-height:36px;padding:6px 12px;cursor:pointer;background:var(--ui-card);color:var(--ui-text);border:1px solid var(--ui-line-strong);border-radius:6px; }
button:hover { background:var(--ui-soft); }
button.primary { background:var(--ui-accent);color:white;border-color:var(--ui-accent); }
button.primary:hover { background:var(--ui-accent-hover); }
button:disabled { opacity:.55;cursor:default; }
.manual { margin-top:12px; }
summary { cursor:pointer;color:var(--ui-link); }
.manual label, small { display:block;color:var(--ui-secondary); }
.manual input { box-sizing:border-box;width:min(100%,420px);padding:8px;margin:6px 8px 6px 0;border:1px solid var(--ui-line-strong);border-radius:5px;background:var(--ui-soft);color:var(--ui-text); }
ul { list-style:none;padding:0; }
li { display:flex;align-items:center;gap:8px 16px;flex-wrap:wrap;padding:10px 0;border-top:1px solid var(--ui-line); }
li div { flex:1 1 12em;overflow-wrap:anywhere; }
.badge { padding:2px 8px;border-radius:20px;color:var(--ui-link);background:var(--ui-secondary-soft); }
.failed { color:var(--ui-error); }
</style>
