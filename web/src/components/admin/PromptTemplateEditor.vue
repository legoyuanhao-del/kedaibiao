<script setup>
import { ref, computed, watch } from 'vue'

const props = defineProps({
  templates: { type: Array, default: () => [] },
})
const emit = defineEmits(['save', 'setDefault'])

const saving = ref(false)
const selectedType = ref('')
const selectedId = ref(null)

const groupKey = (t) => t.parent_category || t.video_type || '未分类'

const groups = computed(() => {
  const map = new Map()
  for (const t of props.templates || []) {
    const key = groupKey(t)
    if (!map.has(key)) map.set(key, { key, label: key, templates: [] })
    map.get(key).templates.push(t)
  }
  return Array.from(map.values())
})

watch(
  () => groups.value,
  (g) => {
    if (!g.length) {
      selectedType.value = ''
      selectedId.value = null
      return
    }
    if (!g.some((x) => x.key === selectedType.value)) {
      selectedType.value = g[0].key
    }
    const list = g.find((x) => x.key === selectedType.value)?.templates || []
    if (!list.some((t) => t.id === selectedId.value)) {
      selectedId.value = list[0]?.id || null
    }
  },
  { immediate: true },
)

const currentGroup = computed(() => groups.value.find((g) => g.key === selectedType.value))
const currentTemplate = computed(() => currentGroup.value?.templates.find((t) => t.id === selectedId.value))

const draft = ref(null)
watch(
  () => currentTemplate.value,
  (t) => {
    draft.value = t
      ? {
          video_type: t.video_type,
          parent_category: t.parent_category,
          name: t.name,
          version: t.version,
          prompt_text: t.prompt_text,
          enabled: t.enabled,
        }
      : null
  },
  { immediate: true },
)

function selectType(key) {
  selectedType.value = key
  const list = groups.value.find((g) => g.key === key)?.templates || []
  selectedId.value = list[0]?.id || null
}

function isLocked(t) {
  return String(t?.id).startsWith('official-auto:')
}

async function save() {
  if (!currentTemplate.value) return
  saving.value = true
  try {
    emit('save', currentTemplate.value.id, { ...draft.value })
  } finally {
    saving.value = false
  }
}

function setDefault() {
  if (!currentTemplate.value) return
  if (!window.confirm(`确定将「${currentTemplate.value.name}」设为默认模板？`)) return
  emit('setDefault', currentTemplate.value.id)
}
</script>

<template>
  <div class="editor">
    <div v-if="!groups.length" class="empty">暂无 Prompt 模板</div>
    <template v-else>
      <!-- 顶部分类 Tab -->
      <div class="type-tabs">
        <button
          v-for="g in groups"
          :key="g.key"
          :class="['type-tab', selectedType === g.key ? 'on' : '']"
          @click="selectType(g.key)"
        >
          {{ g.label }}<span class="cnt">({{ g.templates.length }})</span>
        </button>
      </div>

      <div class="layout">
        <!-- 左侧变体列表 -->
        <aside class="variant-list">
          <div class="list-head">{{ currentGroup?.label }} · {{ currentGroup?.templates.length }} 个</div>
          <button
            v-for="t in currentGroup?.templates"
            :key="t.id"
            :class="['variant-btn', selectedId === t.id ? 'on' : '']"
            @click="selectedId = t.id"
          >
            <span class="name">{{ t.name }}</span>
            <span class="version">v{{ t.version }}</span>
            <span v-if="t.is_default" class="badge default">默认</span>
            <span v-if="isLocked(t)" class="badge lock">系统</span>
          </button>
        </aside>

        <!-- 右侧编辑区 -->
        <div v-if="draft && currentTemplate" class="edit-pane">
          <div class="edit-head">
            <h4>{{ currentTemplate.name }}</h4>
            <div class="meta">
              <span>类型：{{ currentTemplate.video_type || '-' }}</span>
              <span>版本：{{ currentTemplate.version }}</span>
              <span>默认：{{ currentTemplate.is_default ? '是' : '否' }}</span>
            </div>
          </div>

          <div class="row">
            <label>
              名称
              <input v-model="draft.name" :disabled="isLocked(currentTemplate)" />
            </label>
            <label>
              版本
              <input v-model="draft.version" :disabled="isLocked(currentTemplate)" />
            </label>
            <label class="check">
              <input v-model="draft.enabled" type="checkbox" />
              启用
            </label>
          </div>

          <label>
            Prompt 正文
            <textarea v-model="draft.prompt_text" rows="16" />
          </label>

          <div class="actions">
            <button
              class="btn primary"
              :disabled="saving || isLocked(currentTemplate)"
              @click="save"
            >
              {{ saving ? '保存中…' : '保存此模板内容' }}
            </button>
            <button
              class="btn ghost"
              :disabled="isLocked(currentTemplate)"
              @click="setDefault"
            >
              设为默认
            </button>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.editor {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.empty {
  padding: 40px 0;
  text-align: center;
  color: #9499a0;
}
.type-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding-bottom: 10px;
  border-bottom: 1px solid #e3e5e7;
}
.type-tab {
  padding: 6px 12px;
  border-radius: 8px;
  border: 1px solid #e3e5e7;
  background: #fff;
  font-size: 0.8125rem;
  color: #61666d;
  cursor: pointer;
  transition: 0.15s;
}
.type-tab:hover {
  color: #18191c;
  background: #f6f7f8;
}
.type-tab.on {
  background: #ffeef3;
  color: #e85d86;
  border-color: #fb7299;
  font-weight: 600;
}
.type-tab .cnt {
  margin-left: 4px;
  font-size: 0.6875rem;
  color: #9499a0;
}
.type-tab.on .cnt {
  color: inherit;
}
.layout {
  display: grid;
  grid-template-columns: 240px 1fr;
  gap: 16px;
  align-items: start;
}
.variant-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  background: #fff;
  border: 1px solid #e3e5e7;
  border-radius: 10px;
  padding: 10px;
  max-height: 70vh;
  overflow-y: auto;
}
.list-head {
  font-size: 0.8125rem;
  font-weight: 600;
  color: #18191c;
  padding: 4px 6px 8px;
  border-bottom: 1px solid #e3e5e7;
  margin-bottom: 4px;
}
.variant-btn {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 10px;
  border-radius: 8px;
  border: none;
  background: none;
  font-size: 0.8125rem;
  color: #61666d;
  cursor: pointer;
  text-align: left;
  transition: 0.12s;
}
.variant-btn:hover {
  background: #f6f7f8;
}
.variant-btn.on {
  background: #fff5f7;
  color: #e85d86;
  font-weight: 600;
}
.variant-btn .name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.variant-btn .version {
  font-size: 0.6875rem;
  color: #9499a0;
}
.variant-btn.on .version {
  color: inherit;
}
.badge {
  font-size: 0.625rem;
  padding: 1px 5px;
  border-radius: 4px;
  white-space: nowrap;
}
.badge.default {
  background: #e6f4ea;
  color: #2f9e44;
}
.badge.lock {
  background: #fff5e6;
  color: #a05a00;
}
.edit-pane {
  display: flex;
  flex-direction: column;
  gap: 12px;
  background: #fff;
  border: 1px solid #e3e5e7;
  border-radius: 10px;
  padding: 16px;
  min-width: 0;
}
.edit-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.edit-head h4 {
  margin: 0;
  font-size: 0.9375rem;
}
.edit-head .meta {
  display: flex;
  gap: 12px;
  font-size: 0.75rem;
  color: #9499a0;
}
.row {
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
  align-items: flex-end;
}
label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 0.75rem;
  color: #61666d;
  flex: 1;
  min-width: 140px;
}
label.check {
  flex-direction: row;
  align-items: center;
  gap: 6px;
  min-width: auto;
}
input,
textarea {
  padding: 7px 10px;
  border: 1px solid #e3e5e7;
  border-radius: 6px;
  font-size: 0.8125rem;
  font-family: inherit;
}
textarea {
  resize: vertical;
  min-height: 120px;
}
.actions {
  display: flex;
  gap: 10px;
  margin-top: 4px;
}
.btn {
  padding: 7px 14px;
  border-radius: 6px;
  border: 1px solid #e3e5e7;
  background: #fff;
  font-size: 0.8125rem;
  color: #61666d;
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
@media (max-width: 760px) {
  .layout {
    grid-template-columns: 1fr;
  }
  .variant-list {
    max-height: none;
  }
}
</style>
