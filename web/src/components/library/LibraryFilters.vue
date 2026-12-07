<script setup>
import { ref, reactive, computed, watch, onBeforeUnmount, onDeactivated, nextTick } from 'vue'
import MobileTopicMap from './MobileTopicMap.vue'

const props = defineProps({ lib: { type: Object, required: true }, nodes: { type: Array, default: () => [] }, types: { type: Array, default: () => [] }, desktop: { type: Boolean, default: false }, search: { type: String, default: undefined } })
const emit = defineEmits(['opened', 'closed', 'update:open'])
const tabs = [['topic', '主题'], ['types', '解读类型'], ['need', '已有内容'], ['creator', 'UP主']]
const statuses = [['transcript', '有字幕'], ['quick', '有分段概要'], ['formal', '有全文梳理'], ['analysis', '有专题解读'], ['motion', '动画']]
const activeTab = ref(null), draft = ref(null), applying = ref(false), previewBusy = ref(false), previewError = ref('')
const preview = reactive({ total: 0, creators: [], nodes: null })
const creatorQuery = ref(''), creatorSort = ref('recent'), creatorLimit = ref(40), authorList = ref(null), dock = ref(null), filterRoom = ref(null)
const creatorNames = reactive(new Map())
let previewVersion = 0, previewTimer, previousOverflow = null
const values = computed(() => draft.value || clone(props.lib.snapshotFilters()))
const clone = f => ({ ...f, analysisTypeIds: [...f.analysisTypeIds], statusFilters: [...f.statusFilters].filter(key => statuses.some(([id]) => id === key)) })
const nodeNames = computed(() => new Map(props.nodes.map(n => [n.node_id, n.name])))
watch(() => props.lib.creators, list => list.forEach(c => creatorNames.set(c.id, c.name)), { immediate: true })
function summary(key) {
  const f = values.value
  if (key === 'topic') return nodeNames.value.get(f.nodeId) || '全部'
  if (key === 'creator') return creatorNames.get(f.creatorId) || (f.creatorId ? '已选UP主' : '全部')
  if (key === 'types') return f.analysisTypeIds.length === 1 ? props.types.find(t => t.type_id === f.analysisTypeIds[0])?.name_zh || '已选1项' : f.analysisTypeIds.length ? `${f.analysisTypeIds.length}项` : '全部'
  return f.statusFilters.length === 1 ? statuses.find(([key]) => key === f.statusFilters[0])?.[1]?.replace(/^有/, '') || '不限' : f.statusFilters.length ? `${f.statusFilters.length}项` : '不限'
}
function isChosen(key) {
  const f = values.value
  return key === 'topic' ? Boolean(f.nodeId) : key === 'creator' ? Boolean(f.creatorId) : key === 'types' ? f.analysisTypeIds.length > 0 : f.statusFilters.length > 0
}
function lockPage() {
  if (props.desktop || previousOverflow !== null) return
  previousOverflow = document.body.style.overflow
  document.body.style.overflow = 'hidden'
}
function unlockPage() {
  if (previousOverflow === null) return
  document.body.style.overflow = previousOverflow
  previousOverflow = null
}
function sizePanel() {
  if (!dock.value) return
  const viewport = window.visualViewport
  filterRoom.value = Math.max(120, (viewport ? viewport.height + viewport.offsetTop : window.innerHeight) - dock.value.getBoundingClientRect().bottom - 12)
}
function close() {
  if (document.activeElement?.closest('.mobile-filter-panel')) document.activeElement.blur()
  activeTab.value = null; draft.value = null
  ++previewVersion; clearTimeout(previewTimer); previewBusy.value = false
  unlockPage()
  emit('closed'); emit('update:open', false)
}
function open(key) {
  if (activeTab.value === key) { close(); return }
  if (!draft.value) {
    emit('opened')
    draft.value = clone(props.lib.snapshotFilters())
    // 搜索框刚输入就打开筛选，仍把该关键词纳入同一份待确认条件。
    draft.value.search = props.search ?? props.lib.search
    preview.total = props.lib.total
    preview.creators = [...props.lib.creators]
    preview.nodes = null
    creatorQuery.value = ''; creatorLimit.value = 40; previewError.value = ''
    lockPage()
  }
  activeTab.value = key
  emit('update:open', true)
  nextTick(() => { sizePanel(); if (authorList.value) authorList.value.scrollTop = 0 })
}
watch(draft, value => {
  clearTimeout(previewTimer)
  const version = ++previewVersion
  if (!value) return
  previewBusy.value = true; previewError.value = ''
  const snapshot = clone(value)
  previewTimer = setTimeout(async () => {
    try {
      const res = await props.lib.previewFilters(snapshot)
      if (version !== previewVersion || !draft.value) return
      preview.total = res.total; preview.creators = res.creators; preview.nodes = res.nodes
      res.creators.forEach(c => creatorNames.set(c.id, c.name))
    } catch (e) { if (version === previewVersion) previewError.value = e.message || '暂时无法预览，请重试' }
    finally { if (version === previewVersion) previewBusy.value = false }
  }, 100)
}, { deep: true })
function toggle(field, id) {
  const at = draft.value[field].indexOf(id)
  if (at < 0) draft.value[field].push(id)
  else draft.value[field].splice(at, 1)
}
function resetCurrent() {
  if (!draft.value) return
  if (activeTab.value === 'topic') draft.value.nodeId = null
  else if (activeTab.value === 'creator') draft.value.creatorId = null
  else draft.value[activeTab.value === 'types' ? 'analysisTypeIds' : 'statusFilters'] = []
}
async function confirm() {
  if (!draft.value || applying.value) return
  const snapshot = clone(draft.value)
  applying.value = true
  close()
  try {
    await props.lib.applyFilters(snapshot)
    await nextTick()
    window.scrollTo({ top: 0, behavior: 'instant' })
  } finally { applying.value = false }
}
const authors = computed(() => {
  let list = [...preview.creators]
  if (draft.value?.creatorId && !list.some(c => c.id === draft.value.creatorId)) list.push({ id: draft.value.creatorId, name: creatorNames.get(draft.value.creatorId) || '已选UP主', video_count: 0, latest_published_at: null })
  const q = creatorQuery.value.trim().toLocaleLowerCase()
  if (q) list = list.filter(c => c.name.toLocaleLowerCase().includes(q))
  const time = c => { const value = c.latest_published_at; return typeof value === 'number' ? value * 1000 : Date.parse(value || '') || 0 }
  return list.sort((a, b) => (creatorSort.value === 'recent' ? time(b) - time(a) || b.video_count - a.video_count : b.video_count - a.video_count || time(b) - time(a)) || a.id - b.id)
})
const creatorTotal = computed(() => preview.creators.reduce((n, c) => n + Number(c.video_count || 0), 0))
function date(value) { if (!value) return '暂无更新日期'; const d = new Date(typeof value === 'number' ? value * 1000 : value); return Number.isNaN(d.getTime()) ? '暂无更新日期' : `${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}更新` }
function changeAuthorOrder(key) { creatorSort.value = key; creatorLimit.value = 40; if (authorList.value) authorList.value.scrollTop = 0 }
function keydown(event) { if (event.key === 'Escape' && draft.value) { event.preventDefault(); close() } }
function outsidePointer(event) {
  // 只看按下起点；地图内部拖到面板外松手不误关。
  if (draft.value && dock.value && !dock.value.contains(event.target)) close()
}
document.addEventListener('pointerdown', outsidePointer, true)
window.addEventListener('keydown', keydown)
window.addEventListener('resize', sizePanel)
window.visualViewport?.addEventListener('resize', sizePanel)
onDeactivated(close)
onBeforeUnmount(() => { close(); document.removeEventListener('pointerdown', outsidePointer, true); window.removeEventListener('keydown', keydown); window.removeEventListener('resize', sizePanel); window.visualViewport?.removeEventListener('resize', sizePanel) })
defineExpose({ open, close })
</script>

<template>
  <div class="library-filters" :class="{desktop}">
    <div ref="dock" class="mobile-filter-dock">
      <nav class="mobile-filter-tabs" aria-label="交叉筛选">
        <button v-for="[key, label] in tabs" :key="key" :data-filter-tab="key" :class="{ active: activeTab === key, chosen: isChosen(key) }" :aria-expanded="activeTab === key" :aria-controls="desktop ? 'desktopFilterPanel' : 'mobileFilterPanel'" @click="open(key)"><strong>{{ label }}</strong><span>{{ summary(key) }}<i>{{ activeTab === key ? '⌃' : '⌄' }}</i></span></button>
      </nav>
      <Transition name="filter-shade"><div v-if="draft && !desktop" class="mobile-filter-shade" aria-hidden="true" @click="close" @touchmove.prevent /></Transition>
      <Transition name="filter-panel">
        <section v-if="draft" :id="desktop ? 'desktopFilterPanel' : 'mobileFilterPanel'" class="mobile-filter-panel" :data-active-tab="activeTab" :data-preview-busy="previewBusy" :data-preview-total="preview.total" :style="filterRoom ? { maxHeight: filterRoom + 'px' } : undefined" :aria-label="`${tabs.find(([k]) => k === activeTab)?.[1]}筛选`">
          <div class="filter-context"><p>{{ tabs.filter(([k]) => k !== activeTab).map(([key, label]) => `${label}：${summary(key)}`).join(' · ') }}</p><div><span role="status" aria-live="polite">{{ previewBusy ? '正在更新匹配数量…' : previewError ? '预览暂不可用' : `匹配 ${preview.total.toLocaleString('zh-CN')} 篇` }}</span><button @click="close">取消</button></div></div>
          <div class="mobile-filter-pane" :class="{ 'creator-pane': activeTab === 'creator' }" :key="activeTab">
            <MobileTopicMap v-if="activeTab === 'topic'" :nodes="nodes" :counts="preview.nodes" :selected-id="draft.nodeId" @select="draft.nodeId = $event" />
            <template v-else-if="activeTab === 'types'"><p class="filter-help">可多选，命中任意一种</p><div class="mobile-type-options"><label v-for="type in types" :key="type.type_id" class="mobile-check" :class="{ selected: draft.analysisTypeIds.includes(type.type_id) }"><input type="checkbox" :checked="draft.analysisTypeIds.includes(type.type_id)" @change="toggle('analysisTypeIds', type.type_id)"/><span>{{ type.name_zh }}</span></label></div></template>
            <template v-else-if="activeTab === 'need'"><p class="filter-help">多选时需同时具备</p><label v-for="[key, name] in statuses" :key="key" class="mobile-check" :class="{ selected: draft.statusFilters.includes(key) }"><input type="checkbox" :checked="draft.statusFilters.includes(key)" @change="toggle('statusFilters', key)"/><span>{{ name }}</span></label></template>
            <template v-else>
              <input v-model="creatorQuery" type="search" class="mobile-local-search" aria-label="搜索UP主" placeholder="在当前范围内搜索UP主" @input="creatorLimit = 40" />
              <div class="mobile-author-sort"><button :class="{ active: creatorSort === 'recent' }" :aria-pressed="creatorSort === 'recent'" @click="changeAuthorOrder('recent')">最近更新 ↓</button><button :class="{ active: creatorSort === 'count' }" :aria-pressed="creatorSort === 'count'" @click="changeAuthorOrder('count')">文章数量 ↓</button></div>
              <div class="mobile-author-count"><span>{{ authors.length }}位 · 名单可上下滑动</span><button v-if="draft.creatorId" @click="draft.creatorId = null">已选：{{ creatorNames.get(draft.creatorId) || 'UP主' }} ×</button></div>
              <div ref="authorList" class="mobile-author-list" role="radiogroup" aria-label="UP主名单" tabindex="0">
                <button class="mobile-author" :class="{ selected: !draft.creatorId }" role="radio" :aria-checked="!draft.creatorId" @click="draft.creatorId = null"><i/><span>全部UP主</span><small>{{ creatorTotal }}篇</small></button>
                <button v-for="c in authors.slice(0, creatorLimit)" :key="c.id" class="mobile-author" :class="{ selected: draft.creatorId === c.id }" role="radio" :aria-checked="draft.creatorId === c.id" :data-creator-id="c.id" :data-count="c.video_count" :data-updated="c.latest_published_at" @click="draft.creatorId = c.id"><i/><span :title="c.name">{{ c.name }}</span><small>{{ c.video_count }}篇<b>{{ date(c.latest_published_at) }}</b></small></button>
                <p v-if="!authors.length" class="filter-help">此范围没有匹配UP，可更换搜索或调整其他条件。</p>
                <button v-if="authors.length > creatorLimit" class="mobile-more" @click="creatorLimit += 40">继续显示40位 · 还剩{{ authors.length - creatorLimit }}位</button>
              </div>
            </template>
          </div>
          <p v-if="previewError" class="preview-error" role="alert">{{ previewError }}<button @click="draft = clone(draft)">重试</button></p>
          <footer class="mobile-filter-footer"><button @click="resetCurrent">重置本项</button><button class="confirm-filter" :disabled="applying" @click="confirm">确认筛选{{ previewBusy || previewError ? '' : ` · ${preview.total.toLocaleString('zh-CN')}篇` }}</button></footer>
        </section>
      </Transition>
    </div>
  </div>
</template>

<style scoped>
.library-filters{--pink:var(--ui-accent);--line:var(--paper-line, #e4eaf0);color:var(--paper-text, #25384f);min-width:0}.library-filters button,.library-filters select,.library-filters input{font-family:inherit}.library-filters button{cursor:pointer}.mobile-filter-dock{position:sticky;top:60px;z-index:35;margin:0 -12px;background:var(--ui-card);box-shadow:0 2px 8px var(--paper-shadow, #274c6c09)}.mobile-filter-tabs{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));position:relative;z-index:2;background:var(--ui-card);padding:5px 6px;border-bottom:1px solid var(--paper-line, #e4eef5)}.mobile-filter-tabs button{border:0;border-right:1px solid var(--paper-line, #e8eef5);border-radius:0;background:var(--ui-card);min-width:0;padding:8px 5px;color:var(--paper-text, #263b54);display:flex;flex-direction:column;align-items:center;gap:6px;font-size:12px}.mobile-filter-tabs button:last-child{border-right:0}.mobile-filter-tabs strong{font-weight:600;font-size:12px}.mobile-filter-tabs span{display:flex;align-items:center;max-width:100%;font-size:11px;color:var(--paper-muted, #8a99ac);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.mobile-filter-tabs i{font-style:normal;margin-left:4px;flex:none}.mobile-filter-tabs .chosen span{color:var(--paper-accent-hover, #ee5587)}.mobile-filter-tabs .active{background:var(--paper-soft, #edfaff);border-bottom:2px solid var(--ui-second);border-radius:6px}.mobile-filter-shade{position:fixed;inset:122px 0 0;background:#122a421f;z-index:0;touch-action:none}.mobile-filter-panel{position:absolute;top:100%;left:0;right:0;background:var(--ui-card);border:1px solid var(--paper-line, #deebf4);border-radius:0 0 10px 10px;box-shadow:0 14px 24px var(--paper-shadow, #2342621f);display:flex;flex-direction:column;max-height:calc(100dvh - 136px);transform-origin:top;z-index:1;overflow:hidden}.filter-context{flex:none;padding:7px 12px;border-bottom:1px solid var(--paper-line, #eef3f7);font-size:10px;color:var(--paper-muted, #8493a7)}.filter-context p{margin:0 0 6px;line-height:1.5;overflow-wrap:anywhere}.filter-context>div{display:flex;align-items:center;justify-content:space-between}.filter-context button{border:0;background:none;color:var(--paper-muted, #6d7e90);padding:4px 0 4px 12px;font-size:11px}.mobile-filter-pane{overflow:auto;overscroll-behavior:contain;-webkit-overflow-scrolling:touch;min-height:0;padding:8px 12px;scrollbar-width:thin}.filter-help{font-size:12px;color:var(--paper-muted, #8a99ad);margin:4px 0 12px;line-height:1.6}.mobile-type-options{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:7px}.mobile-check{display:flex;align-items:center;gap:8px;padding:10px;border:1px solid var(--paper-line, #e3eaf2);border-radius:6px;font-size:13px;margin-bottom:7px;min-width:0;cursor:pointer;min-height:22px}.mobile-type-options .mobile-check{margin:0;padding:10px 8px;font-size:12px}.mobile-check input{width:17px;height:17px;accent-color:var(--ui-accent);flex:none;margin:0}.mobile-check.selected{color:var(--paper-accent-hover, #ee5284);background:var(--paper-accent-soft, #fff1f6);border-color:var(--paper-line, #ffe1eb)}.mobile-filter-footer{flex:none;display:grid;grid-template-columns:1fr 1.8fr;gap:10px;border-top:1px solid var(--paper-line, #eef2f7);background:var(--ui-card);padding:10px 12px calc(10px + env(safe-area-inset-bottom,0px))}.mobile-filter-footer button{border:1px solid var(--paper-line, #d8e0e9);background:var(--ui-card);border-radius:7px;min-height:40px;color:var(--paper-text, #34465d);font-size:13px}.mobile-filter-footer .confirm-filter{background:var(--ui-accent);border-color:var(--ui-accent);color:#fff;font-weight:600}.mobile-filter-footer button:disabled{opacity:.6}.mobile-local-search{box-sizing:border-box;width:100%;border:1px solid var(--paper-line, #dce4ed);border-radius:8px;padding:9px 10px;background:var(--paper-soft, #f7f9fc);color:var(--paper-text, #293b50);font-size:16px;flex:none;margin-bottom:8px}.creator-pane{display:flex;flex-direction:column;overflow:hidden;height:min(390px,calc(100dvh - 276px));min-height:100px}.mobile-author-sort{flex:none;display:grid;grid-template-columns:1fr 1fr;border:1px solid var(--paper-line, #dce9f3);border-radius:7px;padding:2px;background:var(--paper-soft, #f4f9fd)}.mobile-author-sort button{border:0;background:none;border-radius:5px;padding:8px 0;color:var(--paper-secondary, #63758d);font-size:12px}.mobile-author-sort .active{background:var(--paper-link, #00a4d6);color:#fff}.mobile-author-count{display:flex;justify-content:space-between;align-items:center;gap:5px;font-size:10px;color:var(--paper-muted, #8295a8);flex:none;min-height:30px}.mobile-author-count button{max-width:60%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:10px;border:0;background:transparent;color:var(--paper-accent-hover, #ed5889);padding:4px 0}.mobile-author-list{overflow:auto;overscroll-behavior:contain;-webkit-overflow-scrolling:touch;min-height:40px;flex:1;scrollbar-width:thin}.mobile-author{display:flex;align-items:center;gap:9px;width:100%;min-height:48px;padding:7px;border:0;border-bottom:1px solid var(--paper-line, #edf1f5);background:var(--ui-card);text-align:left;color:var(--paper-text, #30455e)}.mobile-author>span{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px}.mobile-author>i{box-sizing:border-box;width:17px;height:17px;border:1.5px solid var(--paper-muted, #879cb6);border-radius:50%;flex:none}.mobile-author small{display:flex;align-items:end;flex-direction:column;gap:3px;color:var(--paper-muted, #8799ae);font-size:10px;flex:none}.mobile-author b{font-weight:400;font-size:9px}.mobile-author.selected{color:var(--paper-accent-hover, #f35187);background:var(--paper-accent-soft, #fff1f6)}.mobile-author.selected i{border:5px solid var(--ui-accent);background:var(--ui-card)}.preview-error{font-size:11px;color:var(--paper-accent-hover, #c95268);margin:0;padding:4px 12px}.preview-error button{border:0;background:none;color:var(--paper-link, #009bc8);margin-left:8px}.filter-panel-enter-active,.filter-panel-leave-active{transition:opacity .22s ease,transform .26s cubic-bezier(.16,.84,.44,1)}.filter-panel-leave-active{pointer-events:none}.filter-panel-enter-from{opacity:0;transform:translateY(12px) scaleY(.98)}.filter-panel-leave-to{opacity:0;transform:translateY(12px) scaleY(.98)}.filter-shade-enter-active,.filter-shade-leave-active{transition:opacity .2s}.filter-shade-enter-from,.filter-shade-leave-to{opacity:0}@media(max-height:550px){.filter-context p{display:none}.mobile-filter-panel{max-height:calc(100dvh - 128px)}.creator-pane{height:calc(100dvh - 235px)}.mobile-filter-footer{padding-top:7px;padding-bottom:7px}.mobile-filter-footer button{min-height:35px}}@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important}}

.library-filters:not(.desktop){position:sticky;top:60px;z-index:35}
.library-filters:not(.desktop) .mobile-filter-dock{position:relative;top:auto}
.library-filters.desktop .mobile-filter-dock{position:relative;top:auto;margin:0;box-shadow:none;border-radius:8px}
.library-filters.desktop .mobile-filter-tabs{padding:4px;border:1px solid var(--paper-line, #e4eaf0);border-radius:8px;gap:4px}
.library-filters.desktop .mobile-filter-tabs button{flex-direction:row;justify-content:space-between;padding:10px 14px;gap:12px;border-radius:6px}
.library-filters.desktop .mobile-filter-tabs strong{font-size:14px}.library-filters.desktop .mobile-filter-tabs span{font-size:12px}
.library-filters.desktop .mobile-filter-panel{left:0;right:0;border-radius:10px;max-height:min(640px,calc(100dvh - 190px))}
.library-filters.desktop .filter-context{font-size:12px;padding:10px 16px}.library-filters.desktop .mobile-filter-pane{padding:12px 16px}
.library-filters.desktop .mobile-type-options{grid-template-columns:repeat(3,minmax(0,1fr))}.library-filters.desktop .mobile-check{font-size:14px}
.library-filters.desktop .mobile-filter-footer{grid-template-columns:1fr 2fr;padding:10px 16px}.library-filters.desktop .creator-pane{height:360px}
.library-filters .mobile-more{display:block;width:100%;border:1px solid var(--paper-line, #e1e9f1);border-radius:7px;color:var(--paper-link, #009acb);background:var(--ui-card);min-height:40px;font-size:12px;margin:8px 0}
/* 地图仍按原336/320完整绘制；桌面不再随1132px面板等比放大。 */
.library-filters.desktop :deep(.topic-map){width:min(100%,360px,max(200px,calc(100dvh - 360px)));margin-left:auto;margin-right:auto}
</style>
