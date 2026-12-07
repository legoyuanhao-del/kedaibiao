<script setup>
import { computed, ref } from 'vue'
import { lockCreatorDomain, unlockCreatorDomain } from '@/api/knowledge.js'
import { useFeatureFlags } from '@/composables/useFeatureFlags.js'

const props = defineProps({
  creators: { type: Array, default: () => [] },
  types: { type: Array, default: () => [] },
  unassignedLabel: { type: String, default: '未分类' },
})
const emit = defineEmits(['update'])

// 知识体系 v2：开关 ON 时拖拽置灰，作者领域改由统计投影管理，仅保留锁定/解锁
const { knowledgeV2Read } = useFeatureFlags()
const lockWorking = ref(false)

const draggingId = ref(null)
const dragOverZone = ref(null)

const grouped = computed(() => {
  const map = new Map()
  for (const type of props.types) map.set(type, [])
  map.set(props.unassignedLabel, [])
  for (const c of props.creators || []) {
    const type = c.default_video_type
    if (type && map.has(type)) {
      map.get(type).push(c)
    } else {
      map.get(props.unassignedLabel).push(c)
    }
  }
  return Array.from(map.entries()).map(([type, list]) => ({ type, list }))
})

function initials(name) {
  return String(name || '?').slice(0, 1)
}

function onDragStart(c, e) {
  if (knowledgeV2Read.value) {
    e.preventDefault()
    return
  }
  draggingId.value = c.id
  e.dataTransfer.setData('text/plain', String(c.id))
  e.dataTransfer.effectAllowed = 'move'
}

function onDragEnd() {
  draggingId.value = null
  dragOverZone.value = null
}

function onDragOver(zone, e) {
  e.preventDefault()
  dragOverZone.value = zone
  e.dataTransfer.dropEffect = 'move'
}

function onDragLeave(zone) {
  if (dragOverZone.value === zone) dragOverZone.value = null
}

async function onDrop(zone, e) {
  e.preventDefault()
  dragOverZone.value = null
  if (knowledgeV2Read.value) return
  const id = e.dataTransfer.getData('text/plain')
  if (!id) return
  const creator = props.creators.find((c) => String(c.id) === id)
  if (!creator) return
  const newType = zone === props.unassignedLabel ? '' : zone
  if ((creator.default_video_type || '') === newType) return
  emit('update', creator.id, newType)
}

async function lockDomain(c) {
  const reason = window.prompt(`锁定「${c.name}」的作者主领域，请输入理由（必填）：`)
  if (!reason || !reason.trim()) return
  lockWorking.value = true
  try {
    await lockCreatorDomain(c.id, reason.trim())
    alert('已锁定')
  } catch (e) {
    alert('锁定失败：' + e.message)
  } finally {
    lockWorking.value = false
  }
}

async function unlockDomain(c) {
  if (!window.confirm(`确定解除「${c.name}」的作者主领域锁定？`)) return
  lockWorking.value = true
  try {
    await unlockCreatorDomain(c.id)
    alert('已解锁')
  } catch (e) {
    alert('解锁失败：' + e.message)
  } finally {
    lockWorking.value = false
  }
}
</script>

<template>
  <div v-if="knowledgeV2Read" class="knotice">
    新分类体系已启用：作者领域由视频统计投影自动管理，纠错请使用锁定流程
  </div>
  <div :class="['grid', knowledgeV2Read ? 'v2-on' : '']">
    <div
      v-for="g in grouped"
      :key="g.type"
      :class="['zone', dragOverZone === g.type ? 'drop-over' : '']"
      @dragover.prevent="onDragOver(g.type, $event)"
      @dragleave="onDragLeave(g.type)"
      @drop="onDrop(g.type, $event)"
    >
      <div class="zone-title">
        <span>{{ g.type }}</span>
        <span class="cnt">{{ g.list.length }} 个</span>
      </div>
      <div class="zone-chips">
        <span
          v-for="c in g.list"
          :key="c.id"
          :class="['chip', draggingId === c.id ? 'dragging' : '']"
          :draggable="!knowledgeV2Read"
          @dragstart="onDragStart(c, $event)"
          @dragend="onDragEnd"
        >
          <span class="ava">{{ initials(c.name) }}</span>
          <span class="name" :title="c.name">{{ c.name }}</span>
          <button v-if="knowledgeV2Read" class="lockbtn" :disabled="lockWorking" @click.stop="lockDomain(c)">锁定</button>
          <button v-if="knowledgeV2Read" class="lockbtn" :disabled="lockWorking" @click.stop="unlockDomain(c)">解锁</button>
        </span>
        <span v-if="!g.list.length" class="placeholder">拖到这里</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.knotice {
  font-size: 0.75rem;
  color: #a05a00;
  background: #fff5e6;
  border: 1px solid #ffe1b3;
  border-radius: 8px;
  padding: 8px 12px;
  margin-bottom: 12px;
}
.grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 14px;
}
/* 知识体系 v2 开启：拖拽置灰，仅保留锁定/解锁 */
.grid.v2-on .zone {
  background: #f9fafb;
}
.grid.v2-on .zone-title,
.grid.v2-on .placeholder {
  opacity: 0.55;
}
.grid.v2-on .chip {
  cursor: not-allowed;
}
.grid.v2-on .chip:hover {
  border-color: #e3e5e7;
  color: #61666d;
}
.lockbtn {
  font-size: 0.6875rem;
  padding: 1px 6px;
  border: 1px solid #e3e5e7;
  background: #fff;
  border-radius: 4px;
  color: #61666d;
  cursor: pointer;
}
.lockbtn:hover {
  border-color: #fb7299;
  color: #e85d86;
}
.lockbtn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
.zone {
  background: #fff;
  border: 1px solid #e3e5e7;
  border-radius: 10px;
  padding: 12px;
  min-height: 120px;
  transition: border-color 0.15s, background 0.15s;
}
.zone.drop-over {
  border-color: #fb7299;
  background: #fff9fb;
}
.zone-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 0.875rem;
  font-weight: 600;
  color: #18191c;
  margin-bottom: 10px;
}
.zone-title .cnt {
  font-size: 0.75rem;
  color: #9499a0;
  font-weight: 500;
}
.zone-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  min-height: 28px;
}
.chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 9px 4px 5px;
  border-radius: 999px;
  background: #f6f7f8;
  border: 1px solid #e3e5e7;
  font-size: 0.75rem;
  color: #61666d;
  cursor: grab;
  user-select: none;
  transition: 0.12s;
}
.chip:hover {
  border-color: #fb7299;
  color: #e85d86;
}
.chip.dragging {
  opacity: 0.5;
  cursor: grabbing;
}
.ava {
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: #fff;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 0.625rem;
  color: #61666d;
  border: 1px solid #e3e5e7;
}
.name {
  max-width: 120px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.placeholder {
  width: 100%;
  text-align: center;
  padding: 8px 0;
  color: #c0c4cc;
  font-size: 0.75rem;
  border: 1px dashed #e3e5e7;
  border-radius: 8px;
}
@media (max-width: 760px) {
  .grid {
    grid-template-columns: 1fr;
  }
}
</style>
