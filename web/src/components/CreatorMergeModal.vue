<script setup>
import { ref, watch } from 'vue'

const props = defineProps({
  bvid: { type: String, required: true },
  topics: { type: Array, default: () => [] },
  pageMap: { type: Object, default: () => ({}) },
  working: { type: Boolean, default: false },
})

const emit = defineEmits(['commit', 'cancel'])

const localTopics = ref([])

watch(
  () => props.topics,
  (val) => {
    localTopics.value = (val || []).map((t) => {
      const pages = (t.segments || []).map((s) => s.page_number).filter(Boolean)
      return {
        title: t.title || '',
        pages: pages.join(','),
      }
    })
    if (!localTopics.value.length) localTopics.value.push({ title: '', pages: '' })
  },
  { immediate: true },
)

function addTopic() {
  localTopics.value.push({ title: '', pages: '' })
}

function removeTopic(i) {
  localTopics.value.splice(i, 1)
  if (!localTopics.value.length) localTopics.value.push({ title: '', pages: '' })
}

function commit() {
  const out = []
  for (const t of localTopics.value) {
    const pages = String(t.pages || '')
      .split(/[,，\s]+/)
      .map((x) => parseInt(x, 10))
      .filter((x) => !Number.isNaN(x) && props.pageMap[x])
    if (!pages.length) continue
    out.push({
      title: t.title.trim() || '未命名主题',
      segments: pages.map((pg) => ({ video_id: props.pageMap[pg], from_sec: 0, to_sec: null })),
    })
  }
  if (!out.length) {
    alert('每个主题至少要有一个有效分P')
    return
  }
  emit('commit', out)
}
</script>

<template>
  <div class="overlay" @click.self="emit('cancel')">
    <div class="modal">
      <div class="head">
        <b>确认主题切分</b>
        <button class="close" @click="emit('cancel')">×</button>
      </div>
      <p class="hint">模型按主题给出了下面的归类。可改标题、可调每个主题包含的分P（整段粒度）。确认后才会生成主题单元。</p>
      <div class="list">
        <div v-for="(t, i) in localTopics" :key="i" class="topic">
          <div class="topic-head">
            <span class="no">主题 {{ i + 1 }}</span>
            <button class="btn sm danger" @click="removeTopic(i)">删除</button>
          </div>
          <input v-model="t.title" placeholder="主题标题" />
          <label>
            分P（逗号分隔，可改）
            <input v-model="t.pages" placeholder="例如：1,2,3" />
          </label>
        </div>
      </div>
      <div class="foot">
        <button class="btn ghost" @click="addTopic">+ 加一个空主题</button>
        <button class="btn primary" :disabled="working" @click="commit">
          {{ working ? '提交中…' : '确认合并' }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.overlay {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.45);
  z-index: 200;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
}
.modal {
  background: #fff;
  border-radius: 12px;
  width: 100%;
  max-width: 640px;
  max-height: 86vh;
  overflow: auto;
  padding: 20px;
}
.head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}
.close {
  border: none;
  background: none;
  font-size: 1.375rem;
  color: #9499a0;
  cursor: pointer;
}
.hint {
  font-size: 0.75rem;
  color: #9499a0;
  margin: 0 0 16px;
}
.list {
  display: flex;
  flex-direction: column;
  gap: 12px;
  margin-bottom: 16px;
}
.topic {
  border: 1px solid #e3e5e7;
  border-radius: 8px;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.topic-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.no {
  font-size: 0.75rem;
  color: #9499a0;
}
input {
  padding: 8px 10px;
  border: 1px solid #e3e5e7;
  border-radius: 6px;
  font-size: 0.8125rem;
}
label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 0.75rem;
  color: #61666d;
}
.foot {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.btn {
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
.btn.danger {
  color: #f85f4e;
  border-color: #f85f4e;
}
.btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
</style>
