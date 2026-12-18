<script setup>
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'

const props = defineProps({ request: { type: Function, required: true } })
const path = '/api/admin/redemption/batches'
const form = ref({ name: '', note: '', credits_amount: 100, quantity: 1 })
const expiry = ref('')
const batches = ref([])
const codes = ref([])
const selected = ref(null)
const plain = ref(null)
const stockDownloaded = ref(false)
const unconfirmedName = ref('')
const error = ref('')
const notice = ref('')
const busy = ref(false)
let mounted = true

const statusText = { active: '未兑换', redeemed: '已兑换', voided: '已作废', expired: '已过期' }
const dateTime = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
const batchExpired = row => row.expires_at != null && row.expires_at * 1000 <= Date.now()
const available = row => row.quantity - row.redeemed - row.voided
const selectedBatch = computed(() => batches.value.find(row => row.id === selected.value))

async function load() {
  batches.value = (await props.request(path)).items
}

async function run(action) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    await action()
  } catch {
    error.value = '暂时无法读取卡密状态，请刷新批次后确认。'
  } finally {
    busy.value = false
  }
}

async function create() {
  if (plain.value || unconfirmedName.value) return
  const name = form.value.name.trim()
  if (!name) {
    error.value = '请填写批次名，方便在阿奇索库存中核对。'
    return
  }
  const expiresAt = expiry.value ? new Date(expiry.value).getTime() / 1000 : null
  if (expiresAt !== null && (!Number.isFinite(expiresAt) || expiresAt <= Date.now() / 1000)) {
    error.value = '有效期必须晚于当前时间。'
    return
  }
  const details = { ...form.value, name, expires_at: expiresAt }
  await run(async () => {
    let created
    try {
      created = await props.request(path, 'POST', details)
    } catch {
      unconfirmedName.value = name
      error.value = '生成结果未确认。请先刷新并核对刚才的批次。若批次已生成、没有导入或发货、又未取得明文，可作废后再生成新批次。'
      return
    }
    if (!mounted) return
    plain.value = { ...created, name, credits: details.credits_amount }
    stockDownloaded.value = false
    await load()
  })
}

async function show(id) {
  await run(async () => {
    codes.value = (await props.request(path + '/' + id)).items
    selected.value = id
  })
}

async function voidCodes(batch, code) {
  const scope = code ? code.code_mask : batch.name
  if (!window.confirm(`确认作废「${scope}」的未兑换卡密？请先在发货工具下架相应库存，并核对是否已发给买家。`)) return
  await run(async () => {
    const codePath = code ? '/codes/' + code.id : ''
    let result
    try {
      result = await props.request(path + '/' + batch.id + codePath + '/void', 'POST')
    } catch {
      error.value = '作废结果未确认，请刷新批次和卡密状态后核对。'
      if (plain.value?.batch_id === batch.id) {
        clearPlain()
        error.value += ' 本次导出已关闭，请暂停使用之前下载的该批库存文件。'
      }
      return
    }
    notice.value = `已作废 ${result.voided} 张卡密。`
    if (plain.value?.batch_id === batch.id && result.voided) {
      clearPlain()
      notice.value += ' 本次导出已关闭，请停用之前下载的该批库存文件。'
    }
    await load()
    if (selected.value === batch.id) codes.value = (await props.request(path + '/' + batch.id)).items
  })
}

function download(kind) {
  const data = plain.value
  if (!data) return
  const stockFile = kind === 'txt'
  if (stockFile && stockDownloaded.value && !window.confirm('这是同一批卡密。如果已导入阿奇索，请勿重复导入。确认仅重新保存文件？')) return
  const contents = stockFile ? data.codes.join('\n') : data.csv
  const url = URL.createObjectURL(new Blob([contents], { type: stockFile ? 'text/plain;charset=utf-8' : 'text/csv;charset=utf-8' }))
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${stockFile ? 'taobao' : 'vouchers'}-${data.credits}credits-${data.codes.length}codes-${data.batch_id}.${kind}`
  anchor.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
  if (stockFile) stockDownloaded.value = true
}

function clearPlain() {
  plain.value = null
  stockDownloaded.value = false
}

function finishExport() {
  if (window.confirm('清除后站内无法再次取回本批明文。确认已妥善保存，或将作废本批卡密？')) clearPlain()
}

onMounted(() => run(load))
onBeforeUnmount(() => {
  mounted = false
  clearPlain()
})
</script>

<template>
  <section class="voucher-admin">
    <h2>AI 处理费积分卡密</h2>
    <p>每个淘宝商品规格使用独立库存。生成时按单张积分分批，批次名填写规格和日期等识别信息，备注里也请勿填写卡密。</p>
    <form @submit.prevent="create">
      <label>批次名<input v-model="form.name" maxlength="100" required placeholder="例如 淘宝 500 积分 12-17 首批"></label>
      <div class="voucher-admin__fields">
        <label>每张兑换积分<input v-model.number="form.credits_amount" type="number" min="1" max="1000000" required></label>
        <label>生成张数<input v-model.number="form.quantity" type="number" min="1" max="500" required></label>
        <label>有效期（可不填，本机时区）<input v-model="expiry" type="datetime-local"></label>
      </div>
      <label>备注<input v-model="form.note" maxlength="500"></label>
      <button type="submit" :disabled="busy || Boolean(plain) || Boolean(unconfirmedName)">生成卡密</button>
    </form>

    <div v-if="plain" class="voucher-admin__export">
      <h3>下载本批库存</h3>
      <p><strong>{{ plain.name }} · 每张 {{ plain.credits }} 积分 · {{ plain.codes.length }} 张</strong></p>
      <p class="voucher-admin__id">批次 {{ plain.batch_id }}</p>
      <ol>
        <li>下载 TXT，复制文件的全部内容到阿奇索对应淘宝规格的「卡号」栏。库存只有一列，每行一码，无表头。</li>
        <li>确认规格积分和新增张数，保存后再次核对库存数量。每份应发一张。本批只导入一次，补货请生成新批次。</li>
      </ol>
      <p>明文仅在本次页面可下载，请妥善保存。站内无法查看淘宝发货、退款或库存状态。</p>
      <div class="voucher-admin__actions">
        <button type="button" :disabled="busy" @click="download('txt')">{{ stockDownloaded ? '重新下载同一批 TXT' : '下载淘宝库存 TXT' }}</button>
        <button type="button" :disabled="busy" @click="finishExport">清除本次明文</button>
      </div>
      <details>
        <summary>通用表格导出</summary>
        <p>CSV 包含卡密和积分两列及表头，供内部留存。阿奇索库存请用上方的单列 TXT。</p>
        <button type="button" :disabled="busy" @click="download('csv')">下载通用 CSV</button>
      </details>
    </div>

    <div v-if="unconfirmedName" class="voucher-admin__export">
      <p>待核对批次「{{ unconfirmedName }}」。核对后可继续生成新批次。</p>
      <button type="button" :disabled="busy" @click="unconfirmedName = ''">已核对，允许生成</button>
    </div>

    <h3>最近 100 个批次</h3>
    <button type="button" :disabled="busy" @click="run(load)">刷新批次</button>
    <ul v-if="batches.length" class="voucher-admin__batches">
      <li v-for="batch in batches" :key="batch.id">
        <strong>{{ batch.name }}</strong> · 每张 {{ batch.credits_amount }} 积分 · 共 {{ batch.quantity }} 张
        <p class="voucher-admin__id">批次 {{ batch.id }} · {{ batch.expires_at ? '有效至 ' + dateTime.format(batch.expires_at * 1000) : '无到期日' }}</p>
        <p>已兑换 {{ batch.redeemed }} · 已作废 {{ batch.voided }} · {{ batchExpired(batch) ? '已过期' : '未兑换' }} {{ available(batch) }}</p>
        <div class="voucher-admin__actions">
          <button type="button" :disabled="busy" @click="show(batch.id)">查看掩码与状态</button>
          <button v-if="available(batch)" type="button" :disabled="busy" @click="voidCodes(batch)">作废批次未兑换卡密</button>
        </div>
      </li>
    </ul>
    <p v-else-if="!busy && !error">暂无批次。</p>
    <div v-if="selectedBatch" class="voucher-admin__export">
      <h3>{{ selectedBatch.name }}的卡密状态</h3>
      <ul>
        <li v-for="row in codes" :key="row.id">
          <code>{{ row.code_mask }}</code> · {{ statusText[row.status === 'active' && batchExpired(selectedBatch) ? 'expired' : row.status] }}
          <button v-if="row.status === 'active'" type="button" :disabled="busy" @click="voidCodes(selectedBatch, row)">作废这张</button>
        </li>
      </ul>
    </div>
    <p v-if="notice" role="status">{{ notice }}</p>
    <p v-if="error" role="alert">{{ error }}</p>
  </section>
</template>

<style scoped>
.voucher-admin { border-bottom: 1px solid var(--paper-line, #ddd); padding: 16px 0; }
.voucher-admin label { display: block; margin: 8px 0; min-width: 0; }
.voucher-admin input { box-sizing: border-box; }
.voucher-admin li { margin: 8px 0; overflow-wrap: anywhere; }
.voucher-admin__fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 165px), 1fr)); gap: 8px; }
.voucher-admin__export { padding: 16px; margin: 16px 0; border: 1px solid var(--paper-line, #cbdfe8); border-radius: 8px; }
.voucher-admin__actions { display: flex; flex-wrap: wrap; gap: 8px; }
.voucher-admin__batches { padding: 0; list-style: none; }
.voucher-admin__batches li { padding: 10px 0; border-bottom: 1px solid var(--paper-line, #ddd); }
.voucher-admin__id { font-size: 13px; overflow-wrap: anywhere; }
.voucher-admin details { margin-top: 12px; }
</style>
