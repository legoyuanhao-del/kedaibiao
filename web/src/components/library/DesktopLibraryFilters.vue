<script setup>
import HelpTooltip from '@/components/HelpTooltip.vue'
import { CONCEPT_HELP } from '@/utils/helpTooltip.js'
import { ref, computed, onMounted, onBeforeUnmount, onDeactivated } from 'vue'
import KnowledgeMap from '@/components/map/KnowledgeMap.vue'
import { STATUS_LABELS, statusStyle } from '@/config/library.js'

const props = defineProps({ lib: { type: Object, required: true }, nodes: { type: Array, default: () => [] }, types: { type: Array, default: () => [] } })
const emit = defineEmits(['clear'])
const dock = ref(null), active = ref(null)
const tabs = [['topic', '主题'], ['types', '解读类型'], ['need', '已有分析结果']]
const HOVER_CLICK_GRACE_MS = 400
const POINTER_LEAVE_DELAY_MS = 325
let closeTimer
let topicOpenedByHoverAt = -Infinity

function cancelClose() {
  clearTimeout(closeTimer)
  closeTimer = undefined
}
function close() {
  cancelClose()
  active.value = null
  topicOpenedByHoverAt = -Infinity
}
function hover(key, event) {
  if (event.pointerType !== 'mouse') return
  cancelClose()
  if (active.value === key) return
  active.value = key
  topicOpenedByHoverAt = key === 'topic' ? performance.now() : -Infinity
}
function scheduleClose() {
  if (active.value && closeTimer === undefined) closeTimer = setTimeout(close, POINTER_LEAVE_DELAY_MS)
}
function trackPointer(event) {
  if (event.pointerType !== 'mouse' || !active.value || !dock.value) return
  // 元素换位也会触发 pointerleave。只用真正的指针移动判断用户是否离开。
  if (dock.value.contains(event.target)) cancelClose()
  else scheduleClose()
}
function toggle(key, event) {
  cancelClose()
  if (key === 'topic' && active.value === key) {
    if (event.detail === 0 || performance.now() - topicOpenedByHoverAt >= HOVER_CLICK_GRACE_MS) close()
    return
  }
  active.value = key
  topicOpenedByHoverAt = -Infinity
}
function leaveViewport(event) { if (event.pointerType === 'mouse') scheduleClose() }
function outside(event) { if (dock.value && !dock.value.contains(event.target)) close() }
function keydown(event) { if (event.key === 'Escape') close() }
const selectedNode = computed(() => props.nodes.find(n => n.node_id === props.lib.nodeId))
const selectedChain = computed(() => {
  let node = selectedNode.value
  const chain = [], seen = new Set()
  while (node && !seen.has(node.node_id)) { chain.unshift(node); seen.add(node.node_id); node = props.nodes.find(n => n.node_id === node.parent_id) }
  return chain
})
const mapState = computed(() => {
  const chain = selectedChain.value
  return { mode: 'L1', collapsed: false, focusL1: chain.find(n=>n.depth===1)?.node_id || null, focusL2: chain.find(n=>n.depth===2)?.node_id || null }
})
function patchMap(patch) {
  if (patch.collapsed) { close(); return }
  cancelClose()
  const next = { ...mapState.value, ...patch }
  props.lib.setNodeFilter(next.focusL2 || next.focusL1 || null)
}
const subtopics = computed(() =>
  props.nodes.filter(n => n.depth === 3 && n.parent_id === mapState.value.focusL2)
)
function selectSubtopic(value) {
  props.lib.setNodeFilter(Number(value) || mapState.value.focusL2)
}
const selectedTypes = computed(() => props.types.filter(t => props.lib.analysisTypeIds.includes(t.type_id)))
const selectedStatuses = computed(() => STATUS_LABELS.filter(s => props.lib.statusFilters.includes(s.key)))
const hasFilters = computed(() => Boolean(props.lib.search.trim() || props.lib.deepSearch || props.lib.creatorId || props.lib.nodeId || props.lib.analysisTypeIds.length || props.lib.statusFilters.length))
onMounted(() => {
  document.addEventListener('pointerdown', outside, true)
  document.addEventListener('pointermove', trackPointer, true)
  document.documentElement.addEventListener('pointerleave', leaveViewport)
  window.addEventListener('keydown', keydown)
})
onDeactivated(close)
onBeforeUnmount(() => {
  close()
  document.removeEventListener('pointerdown', outside, true)
  document.removeEventListener('pointermove', trackPointer, true)
  document.documentElement.removeEventListener('pointerleave', leaveViewport)
  window.removeEventListener('keydown', keydown)
})
</script>

<template>
  <div ref="dock" class="desktop-filter-bar">
    <nav class="filter-columns" aria-label="文章筛选">
      <span class="filter-prefix">筛选</span>
      <div v-for="[key,label] in tabs" :key="key" class="filter-column" :data-filter-column="key">
        <div class="trigger-group" @pointerenter="hover(key, $event)">
          <button :data-desktop-filter="key" :aria-expanded="active===key" :aria-controls="`filter-${key}`" :class="{selected:active===key}" @click="toggle(key, $event)">{{ key === 'topic' && active === 'topic' ? '主题知识地图 · 知识学科图谱' : label }} <span aria-hidden="true">⌄</span></button>
          <Transition name="popover">
            <section v-if="active===key" :id="`filter-${key}`" class="filter-popover" :class="key" :aria-label="`${label}筛选`">
              <template v-if="key==='topic'">
                <KnowledgeMap :nodes="nodes" :state="mapState" floating-details @patch="patchMap" />
                <label v-if="subtopics.length" class="subtopic-filter">
                  细分主题
                  <select :value="selectedNode?.depth === 3 ? lib.nodeId : ''"
                    @change="selectSubtopic($event.target.value)">
                    <option value="">全部</option>
                    <option v-for="node in subtopics" :key="node.node_id" :value="node.node_id">{{ node.name }}</option>
                  </select>
                </label>
              </template>
              <template v-else-if="key==='types'">
                <p><span class="filter-title">解读类型 <HelpTooltip label="解读类型说明" :text="CONCEPT_HELP.types" /></span> <small>可多选，命中任一种</small></p>
                <div class="type-options"><button v-for="type in types" :key="type.type_id" :class="{on:lib.analysisTypeIds.includes(type.type_id)}" :aria-pressed="lib.analysisTypeIds.includes(type.type_id)" @click="lib.toggleAnalysisType(type.type_id)">{{ type.name_zh }}</button></div>
              </template>
              <template v-else>
                <p>已有分析结果 <small>多选需同时具备</small></p>
                <label v-for="status in STATUS_LABELS" :key="status.key" :style="statusStyle(status)" :class="{on:lib.statusFilters.includes(status.key)}"><input type="checkbox" :checked="lib.statusFilters.includes(status.key)" @change="lib.toggleStatus(status.key)"/>{{ status.label }}</label>
              </template>
            </section>
          </Transition>
        </div>
        <div class="selected-filters" :data-selected-column="key">
          <div v-if="key==='topic' && selectedChain.length" class="topic-path">
            <template v-for="(node,i) in selectedChain" :key="node.node_id">
              <span v-if="i" class="path-separator" aria-hidden="true">&gt;</span>
              <button class="topic-crumb" :aria-label="`回到${node.name}`" @click="lib.setNodeFilter(node.node_id)">{{ node.name }}</button>
            </template>
            <button class="remove-topic" aria-label="清除主题" @click="lib.setNodeFilter(null)">×</button>
          </div>
          <template v-else-if="key==='types'">
            <button v-for="type in selectedTypes" :key="type.type_id" class="filter-chip" :aria-label="`移除${type.name_zh}`" @click="lib.toggleAnalysisType(type.type_id)">{{ type.name_zh }} <span aria-hidden="true">×</span></button>
          </template>
          <template v-else-if="key==='need'">
            <button v-for="status in selectedStatuses" :key="status.key" class="filter-chip status-chip" :style="statusStyle(status)" :aria-label="`移除${status.label}`" @click="lib.toggleStatus(status.key)">{{ status.label }} <span aria-hidden="true">×</span></button>
          </template>
        </div>
      </div>
      <div class="filter-meta">
        <span class="result-count" role="status">{{ lib.loading ? '加载中…' : `${lib.total} 篇` }}</span>
        <button v-if="hasFilters" class="clear-all" @click="close();emit('clear')">清空</button>
      </div>
    </nav>
  </div>
</template>

<style scoped>
.desktop-filter-bar{position:sticky;top:68px;z-index:35;background:var(--paper-nav, #fffffff5);backdrop-filter:blur(8px);border:1px solid var(--ui-line);border-radius:9px;margin-bottom:16px;box-shadow:0 2px 8px var(--paper-shadow, #22334b06);color:var(--paper-secondary, #526174);padding:10px 12px}
.filter-columns{display:grid;grid-template-columns:36px repeat(3,minmax(0,1fr)) auto;gap:10px;align-items:start}
.filter-prefix{font-size:13px;font-weight:600;line-height:42px;color:var(--paper-secondary, #687787)}
.filter-column{min-width:0}.trigger-group{position:relative;width:100%;max-width:100%}
.trigger-group>button{display:flex;align-items:center;justify-content:space-between;width:100%;text-align:left;font:inherit;font-size:14px;font-weight:500;min-height:42px;max-width:100%;white-space:normal;line-height:20px;height:42px;border:1px solid var(--paper-line, #d7e0e7);background:var(--ui-card);color:var(--paper-secondary, #42566a);border-radius:7px;padding:9px 13px;cursor:pointer}
.trigger-group>button span{color:var(--paper-muted, #8798a8);margin-left:6px}.trigger-group>button:hover,.trigger-group>button.selected{background:var(--paper-accent-soft, #eef8fc);color:var(--paper-accent-hover, #0088be);border-color:var(--paper-accent-line, #b8ddeb)}.trigger-group>button:focus-visible{outline:2px solid var(--ui-second-hover);outline-offset:2px}
.filter-meta{display:flex;flex-direction:column;align-items:flex-end;gap:4px;min-width:47px;padding-top:4px}.result-count{font-size:11px;line-height:20px;color:var(--paper-muted, #8293a3);white-space:nowrap}.clear-all{font-size:12px;border:0;background:transparent;color:var(--ui-second-hover);padding:3px 0;cursor:pointer}
.selected-filters{display:flex;flex-wrap:wrap;align-items:flex-start;gap:5px;margin-top:7px}.selected-filters:empty{margin:0}
.filter-chip,.topic-path{font-size:11px;line-height:1.7;border:1px solid var(--paper-line, #d5e8ef);border-radius:5px;background:var(--paper-secondary-soft, #eef8fc);color:var(--ui-second-hover)}
.filter-chip{padding:3px 7px;cursor:pointer;overflow-wrap:anywhere;max-width:100%;text-align:left}.filter-chip span{margin-left:3px}.status-chip{color:var(--status-color);background:var(--status-background);border-color:transparent}
.topic-path{display:flex;flex-wrap:wrap;align-items:center;gap:1px;padding:2px 4px;max-width:100%;box-sizing:border-box}.topic-path button{font:inherit;border:0;background:transparent;color:inherit;cursor:pointer;padding:2px 3px;max-width:100%;overflow-wrap:anywhere;text-align:left}.topic-path button:hover{text-decoration:underline}.path-separator{color:var(--paper-muted, #7d99a7)}.topic-path .remove-topic{font-size:14px;padding:0 4px;margin-left:2px}
.filter-popover{position:absolute;top:100%;left:0;box-sizing:border-box;background:var(--ui-card);border:1px solid var(--paper-line, #dce5eb);box-shadow:0 12px 36px var(--paper-shadow, #23334b24);border-radius:10px;padding:14px;max-height:calc(100dvh - 165px);overflow:auto;overscroll-behavior:contain;z-index:2}.filter-popover.need{width:220px;left:auto;right:0}.filter-popover.types{width:320px}[data-filter-column=topic]>.trigger-group{position:static}.filter-popover.topic{top:100%;left:-1px;right:-1px;width:calc(100% + 2px);padding:0}
.filter-popover p{margin:0 0 12px;font-size:12px;color:var(--paper-secondary, #526174);display:flex;justify-content:space-between;align-items:center;gap:8px}.filter-popover p small{font-size:10px;font-weight:400;color:var(--paper-muted, #94a3b8)}.type-options{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:7px}.type-options button{border:1px solid var(--paper-line, #e5e7eb);border-radius:6px;padding:9px 5px;background:var(--ui-card);font-size:12px;color:var(--paper-secondary, #64748b);cursor:pointer}.type-options button.on{color:var(--paper-accent-hover, #0088be);background:var(--paper-accent-soft, #eef8fc);border-color:var(--paper-accent-line, #b8ddeb)}
.need label{display:flex;align-items:center;gap:9px;border-radius:6px;font-size:13px;padding:8px;cursor:pointer}.need label.on{color:var(--status-color);background:var(--status-background)}.need input{accent-color:var(--status-color)}
.topic :deep(.mapsec){margin:0}.topic :deep(.mapmain){margin:0;grid-template-columns:minmax(0,1fr);gap:0}.topic :deep(.mapcard),.topic :deep(.sidecard){box-shadow:none;border:0}
/* 图例进入文档流，与 SVG 内轴标分开，至少留出 4px；只作用于桌面浮窗。 */
.topic :deep(.legend){position:relative;left:auto;bottom:auto;width:fit-content;margin:4px 14px 12px;max-width:calc(100% - 28px);box-sizing:border-box;flex-wrap:wrap}
.popover-enter-active,.popover-leave-active{transition:opacity .16s ease,transform .16s ease}.popover-enter-from,.popover-leave-to{opacity:0;transform:translateY(-5px)}.popover-leave-active{pointer-events:none}
@media (max-width:1099px){.filter-columns{gap:7px;grid-template-columns:30px repeat(3,minmax(0,1fr)) auto}.trigger-group>button{font-size:12px;padding:8px}.trigger-group>button span{margin-left:3px}}
@media(prefers-reduced-motion:reduce){.popover-enter-active,.popover-leave-active{transition:none}}
.trigger-group>button[data-desktop-filter=topic][aria-expanded=true]{font-size:12px;line-height:15px;padding:5px 8px}
.subtopic-filter{display:flex;align-items:center;gap:8px;padding:0 14px 12px;font-size:12px}.subtopic-filter select{max-width:100%}
.filter-title{display:inline-flex;align-items:center;gap:5px}
</style>
