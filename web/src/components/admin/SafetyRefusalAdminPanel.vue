<script setup>
import { ref } from 'vue'
import { SAFETY_STAGE_LABELS, SAFETY_STAGE_TABS } from '@/utils/safetyRefusals.js'
import { videoPath } from '@/utils/videoLinks.js'

const props = defineProps({ request: { type: Function, required: true } })
const items = ref([])
const busy = ref(false)
const loaded = ref(false)
const error = ref('')

async function load() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    const result = await props.request('/api/admin/safety-refusals?status=pending')
    items.value = result.items
    loaded.value = true
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <details class="refusal-list" @toggle="$event.target.open && !loaded && load()">
    <summary>模型拒答待处理<span v-if="loaded">（{{ items.length }}）</span></summary>
    <button type="button" :disabled="busy" @click="load">刷新清单</button>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="busy" role="status">加载中…</p>
    <p v-else-if="loaded && !items.length">暂无待处理的模型拒答。</p>
    <ol v-else-if="items.length">
      <li v-for="item in items" :key="item.video_id + ':' + item.target_type">
        <RouterLink :to="videoPath(item, { tab: SAFETY_STAGE_TABS[item.target_type] })">{{ item.title || item.bvid }}</RouterLink>
        <p>{{ item.bvid }} · P{{ item.page_number }} · {{ SAFETY_STAGE_LABELS[item.target_type] }} · {{ item.model || '模型未识别' }}</p>
        <time :datetime="item.updated_at">{{ new Date(item.updated_at).toLocaleString() }}</time>
      </li>
    </ol>
  </details>
</template>

<style scoped>
.refusal-list{padding:14px;border:1px solid #e2e8f0;border-radius:10px;margin:14px 0;overflow-wrap:anywhere}
summary{cursor:pointer;font-weight:600}
button{margin-top:10px;padding:6px 10px;border:1px solid #cbdfe8;border-radius:6px;background:#eefaff;color:#076487}
ol{padding-left:24px}
li{margin-block:10px}
li p,time{font-size:.85rem;color:#526174;margin-block:4px}
</style>
