<script setup>
import { ref, watch } from 'vue'

const props = defineProps({
  systemPrompts: { type: Object, default: null },
})
const emit = defineEmits(['save'])

const local = ref(null)
const saving = ref(false)

watch(
  () => props.systemPrompts,
  (v) => {
    local.value = v ? JSON.parse(JSON.stringify(v)) : null
  },
  { immediate: true },
)

const promptKeys = [
  { key: 'paragraph_summary_fallback', label: '分段概要补充模板' },
  { key: 'transcript_consistency_audit', label: '字幕归属三级复核' },
  { key: 'standard_summary_full', label: '全文梳理' },
  { key: 'summary_and_points', label: '总结与观点' },
  { key: 'collision_compare', label: '碰撞比较' },
  { key: 'collision_extend', label: '碰撞延展' },
  { key: 'collision_pk', label: '碰撞 PK' },
]

function entryFor(key) {
  if (!local.value) return { prompt: '', temperature: 0 }
  local.value.prompts = local.value.prompts || {}
  if (!local.value.prompts[key]) local.value.prompts[key] = { prompt: '', temperature: 0 }
  return local.value.prompts[key]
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
    <h4>系统 Prompt</h4>
    <p class="hint">留空 prompt 时服务端会回退代码内置默认值。</p>
    <div class="cards">
      <div v-for="item in promptKeys" :key="item.key" class="card">
        <div class="head">
          <strong>{{ item.label }}</strong>
          <label>
            温度
            <input v-model.number="entryFor(item.key).temperature" type="number" step="0.1" min="0" max="2" />
          </label>
        </div>
        <textarea v-model="entryFor(item.key).prompt" rows="5" />
      </div>
    </div>
    <button class="btn primary" :disabled="saving" @click="save">{{ saving ? '保存中…' : '保存系统 Prompt' }}</button>
  </div>
</template>

<style scoped>
.editor {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
h4 {
  margin: 0;
}
.hint {
  font-size: 0.75rem;
  color: #9499a0;
  margin: 0;
}
.cards {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.card {
  border: 1px solid #e3e5e7;
  border-radius: 8px;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.head label {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 0.75rem;
  color: #61666d;
}
.head input {
  width: 60px;
  padding: 4px 6px;
  border: 1px solid #e3e5e7;
  border-radius: 4px;
}
textarea {
  padding: 8px 10px;
  border: 1px solid #e3e5e7;
  border-radius: 6px;
  font-family: inherit;
  font-size: 0.8125rem;
  resize: vertical;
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
