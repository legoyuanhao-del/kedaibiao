<script setup>
import { ref, watch, computed } from 'vue'

const props = defineProps({
  llmConfig: { type: Object, default: null },
  publicConfig: { type: Object, default: null },
})
const emit = defineEmits(['save'])

const local = ref(null)
const saving = ref(false)

watch(
  () => props.llmConfig,
  (v) => {
    if (!v) {
      local.value = null
      return
    }
    local.value = JSON.parse(JSON.stringify(v))
    // ensure provider entry for every known vendor
    const vendors = Object.keys(props.publicConfig?.vendors || {})
    local.value.providers = local.value.providers || {}
    for (const vid of vendors) {
      if (!local.value.providers[vid]) local.value.providers[vid] = {}
    }
    // 主/备用模型缺省值与后端保持一致
    local.value.active_provider = local.value.active_provider || vendors[0] || ''
    local.value.fallback_provider = local.value.fallback_provider || props.publicConfig?.fallback_provider || 'deepseek'
    local.value.fallback_model = local.value.fallback_model || props.publicConfig?.fallback_model || 'deepseek-v4-flash'
  },
  { immediate: true },
)

const vendors = computed(() => Object.keys(props.publicConfig?.vendors || {}))
const vendorInfo = computed(() => props.publicConfig?.vendors || {})
const tasks = computed(() => Object.keys(local.value?.tasks || {}))

function modelsFor(provider) {
  return vendorInfo.value[provider]?.models || []
}

function ensureTask(task) {
  if (!local.value.tasks[task]) local.value.tasks[task] = {}
}

async function save() {
  saving.value = true
  try {
    emit('save', JSON.parse(JSON.stringify(local.value)))
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div v-if="local" class="editor">
    <h4>LLM 配置</h4>
    <p class="hint">base_url 由服务端根据白名单强制注入，前端只需填写 API Key 与任务分配。</p>

    <div class="section">
      <h5>厂商 API Key</h5>
      <div v-for="vid in vendors" :key="vid" class="field-row">
        <label>
          {{ vendorInfo[vid]?.display_name || vid }}
          <input
            v-model="local.providers[vid].api_key"
            type="password"
            placeholder="留空表示不更改或删除"
          />
        </label>
      </div>
    </div>

    <div class="section">
      <h5>主模型 / 备用模型</h5>
      <p class="hint">主模型拒答（内容风控）时自动切换备用模型重试；备用默认 deepseek-v4-flash。</p>
      <div class="row">
        <label>
          主模型厂商
          <select v-model="local.active_provider">
            <option v-for="vid in vendors" :key="vid" :value="vid">{{ vendorInfo[vid]?.display_name || vid }}</option>
          </select>
        </label>
        <label>
          主模型
          <select v-model="local.providers[local.active_provider].model">
            <option v-for="m in modelsFor(local.active_provider)" :key="m" :value="m">{{ m }}</option>
          </select>
        </label>
      </div>
      <div class="row">
        <label>
          备用模型厂商
          <select v-model="local.fallback_provider">
            <option v-for="vid in vendors" :key="vid" :value="vid">{{ vendorInfo[vid]?.display_name || vid }}</option>
          </select>
        </label>
        <label>
          备用模型
          <select v-model="local.fallback_model">
            <option v-for="m in modelsFor(local.fallback_provider)" :key="m" :value="m">{{ m }}</option>
          </select>
        </label>
      </div>
    </div>

    <div class="section">
      <h5>任务分配</h5>
      <div v-for="task in tasks" :key="task" class="task-card">
        <div class="task-name">{{ task }}</div>
        <div class="row">
          <label>
            厂商
            <select v-model="local.tasks[task].provider" @focus="ensureTask(task)">
              <option value="">默认</option>
              <option v-for="vid in vendors" :key="vid" :value="vid">{{ vendorInfo[vid]?.display_name || vid }}</option>
            </select>
          </label>
          <label>
            模型
            <select v-model="local.tasks[task].model" @focus="ensureTask(task)">
              <option value="">默认</option>
              <option v-for="m in modelsFor(local.tasks[task].provider)" :key="m" :value="m">{{ m }}</option>
            </select>
          </label>
          <label>
            超时(s)
            <input v-model.number="local.tasks[task].timeout_seconds" type="number" min="1" @focus="ensureTask(task)" />
          </label>
          <label>
            重试
            <input v-model.number="local.tasks[task].retries" type="number" min="0" @focus="ensureTask(task)" />
          </label>
          <label>
            温度
            <input v-model.number="local.tasks[task].temperature" type="number" step="0.1" min="0" max="2" @focus="ensureTask(task)" />
          </label>
        </div>
      </div>
    </div>

    <button class="btn primary" :disabled="saving" @click="save">{{ saving ? '保存中…' : '保存 LLM 配置' }}</button>
  </div>
</template>

<style scoped>
.editor {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
h4 {
  margin: 0;
}
.hint {
  font-size: 0.75rem;
  color: #9499a0;
  margin: 0;
}
.section {
  border: 1px solid #e3e5e7;
  border-radius: 8px;
  padding: 12px;
}
.section h5 {
  margin: 0 0 10px;
  font-size: 0.8125rem;
}
.field-row {
  margin-bottom: 8px;
}
.field-row:last-child {
  margin-bottom: 0;
}
.task-card {
  border-bottom: 1px solid #f1f2f3;
  padding: 10px 0;
}
.task-card:last-child {
  border-bottom: none;
  padding-bottom: 0;
}
.task-name {
  font-size: 0.75rem;
  color: #9499a0;
  margin-bottom: 6px;
  text-transform: uppercase;
}
.row {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
}
label {
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-size: 0.75rem;
  color: #61666d;
  flex: 1;
  min-width: 100px;
}
input,
select {
  padding: 6px 8px;
  border: 1px solid #e3e5e7;
  border-radius: 6px;
  font-size: 0.8125rem;
}
.btn {
  align-self: flex-start;
  padding: 7px 14px;
  border-radius: 6px;
  border: 1px solid #e3e5e7;
  background: #fff;
  font-size: 0.8125rem;
  cursor: pointer;
}
.btn.primary {
  background: #fb7299;
  border-color: #fb7299;
  color: #fff;
}
.btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
</style>
