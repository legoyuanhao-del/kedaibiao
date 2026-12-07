<script setup>
import { computed, ref, nextTick, onBeforeUnmount } from 'vue'
import { lookupPrototypeCoord } from '@/config/mapCoordinates.js'

const props = defineProps({ nodes: { type: Array, default: () => [] }, counts: { type: Array, default: null }, selectedId: { default: null } })
const emit = defineEmits(['select'])
const topicRoot = ref(null)
const query = ref('')
const limit = ref(24)
const pressedId = ref(null)
let selectionVersion = 0
const nodeById = computed(() => new Map(props.nodes.map(n => [n.node_id, n])))
const countById = computed(() => new Map((props.counts || []).map(n => [n.node_id, Number(n.count) || 0])))
const selected = computed(() => nodeById.value.get(props.selectedId))
const kids = id => props.nodes.filter(n => (n.parent_id ?? null) === (id ?? null))
const candidates = computed(() => !selected.value ? props.nodes.filter(n => Number(n.depth) === 1) : kids(selected.value.node_id).length ? kids(selected.value.node_id) : kids(selected.value.parent_id))
const selectedCoordinate = computed(() => selected.value?.depth === 3
  ? nodeById.value.get(selected.value.parent_id)
  : selected.value)
const mapCandidates = computed(() => {
  const node = selectedCoordinate.value
  const parentId = node?.depth === 2 ? node.parent_id : node?.node_id
  const children = kids(parentId).filter(n => n.depth === 1 || n.depth === 2)
  return children.length ? children : kids(null).filter(n => n.depth === 1)
})
const mapScope = computed(() => selectedCoordinate.value?.depth === 2
  ? selectedCoordinate.value.parent_id
  : selectedCoordinate.value?.node_id ?? 'root')
const path = computed(() => {
  const chain = [], seen = new Set()
  let n = selected.value
  while (n && !seen.has(n.node_id)) { seen.add(n.node_id); chain.unshift(n); n = nodeById.value.get(n.parent_id) }
  return chain
})
const rows = computed(() => (query.value.trim() ? props.nodes.filter(n => `${n.name} ${n.path_text || ''}`.toLocaleLowerCase().includes(query.value.trim().toLocaleLowerCase())) : candidates.value).slice().sort((a, b) => (countById.value.get(b.node_id) || 0) - (countById.value.get(a.node_id) || 0) || a.node_id - b.node_id))
const count = n => countById.value.has(n.node_id) ? countById.value.get(n.node_id) : props.counts !== null ? 0 : Number(n.count) || 0
function coordinate(n, seen = new Set()) {
  if (!n || seen.has(n.node_id)) return { x: 0, y: 0 }
  if (n.x != null && n.y != null) return { x: Number(n.x), y: Number(n.y) }
  const preset = lookupPrototypeCoord(n.name)
  if (preset) return preset
  seen.add(n.node_id)
  const p = coordinate(nodeById.value.get(n.parent_id), seen)
  return { x: Math.max(-2.9, Math.min(2.9, p.x + ((n.node_id % 5) - 2) * .4)), y: Math.max(-2.9, Math.min(2.9, p.y + ((Math.floor(n.node_id / 5) % 5) - 2) * .35)) }
}
const geometry = computed(() => {
  const visible = mapCandidates.value
  const list = visible.length > 16 ? [...visible].sort((a, b) => count(b) - count(a)).slice(0, 8) : visible
  const parent = nodeById.value.get(mapScope.value)
  const origin = parent ? coordinate(parent) : { x: 0, y: 0 }
  const points = list.map(n => ({ n, ...coordinate(n) }))
  const radius = parent ? Math.max(.9, ...points.map(p => Math.max(Math.abs(p.x - origin.x), Math.abs(p.y - origin.y)))) + .4 : 3.3
  const px = x => 28 + (x - origin.x + radius) / (radius * 2) * 280
  const py = y => 35 + (origin.y + radius - y) / (radius * 2) * 242
  const used = []
  const arranged = points.map((p, i) => {
    const x = px(p.x), y = py(p.y), w = Math.min(98, [...p.n.name].length * 10.5 + 10), h = 28
    const offsets = [[8, -14], [-w - 8, -14], [8, -42], [-w - 8, 14], [8, 14], [-w - 8, -42], [8, 42], [-w - 8, 42], [8, -70], [-w - 8, -70]]
    let best
    for (const [dx, dy] of offsets) {
      const l = Math.max(4, Math.min(332 - w, x + dx)), t = Math.max(24, Math.min(274, y + dy))
      let score = 0
      for (const point of points) {
        const pointX = px(point.x), pointY = py(point.y)
        if (pointX > l - 5 && pointX < l + w + 5 && pointY > t - 5 && pointY < t + h + 5) score += 10000
      }
      for (const a of used) score += Math.max(0, Math.min(l + w, a.l + a.w) - Math.max(l, a.l)) * Math.max(0, Math.min(t + h, a.t + a.h) - Math.max(t, a.t))
      if (!best || score < best.score) best = { l, t, w, h, score }
      if (!score) break
    }
    used.push(best)
    return { ...p, x, y, ...best, delay: `${Math.min(i, 7) * 16}ms` }
  })
  return { points: arranged, axisX: px(origin.x), axisY: py(origin.y) }
})
function retireLayer(element) {
  // 淡出期间保留视觉旧层，但不能让下一次Tab又走进旧菜单。
  element.querySelectorAll('.topic-node').forEach(node => node.setAttribute('tabindex', '-1'))
}
function activateLayer(element) {
  element.querySelectorAll('.topic-node').forEach(node => node.setAttribute('tabindex', '0'))
}
async function select(id) {
  const version = ++selectionVersion
  const previousFocus = document.activeElement
  const wasMapFocused = Boolean(previousFocus?.closest('.topic-node') && topicRoot.value?.contains(previousFocus))
  pressedId.value = id
  await nextTick()
  if (version !== selectionVersion) return
  query.value = ''; limit.value = 24
  emit('select', id || null)
  await nextTick()
  if (version !== selectionVersion || !wasMapFocused || !topicRoot.value?.isConnected) return
  const currentFocus = document.activeElement
  // 旧层会在动画结束后移除；只接住地图原有焦点，不抢走用户新移到输入框的焦点。
  if (currentFocus !== previousFocus && currentFocus !== document.body && !currentFocus?.closest('.topic-layer-leave-active')) return
  const target = topicRoot.value.querySelector('.topic-path button[aria-current]') || topicRoot.value.querySelector('.topic-path button')
  target?.focus({ preventScroll: true })
}
onBeforeUnmount(() => { selectionVersion++ })
</script>

<template>
  <div ref="topicRoot" class="mobile-topic" :data-selected-id="selectedId" :data-pressed-id="pressedId">
    <nav class="topic-path" aria-label="主题路径">
      <button @click="select(null)">全部学科</button>
      <template v-for="n in path" :key="n.node_id"><span>›</span><button :aria-current="n.node_id === selectedId ? 'location' : undefined" @click="select(n.node_id)">{{ n.name }}</button></template>
    </nav>
    <div class="map-heading"><button @click="select(selected?.parent_id || null)">‹ 返回上级</button><strong>{{ selectedCoordinate?.name || '全部学科' }}</strong><span>{{ selectedCoordinate ? '当前领域放大' : '十字知识地图' }}</span></div>
    <div class="topic-map" v-show="!query">
      <svg viewBox="0 0 336 320" class="map-axes" aria-hidden="true"><line x1="10" :y1="geometry.axisY" x2="326" :y2="geometry.axisY"/><line :x1="geometry.axisX" y1="25" :x2="geometry.axisX" y2="296"/><text x="168" y="15" text-anchor="middle">理论原理 ↑</text><text x="168" y="314" text-anchor="middle">实践应用 ↓</text><text x="5" y="314">自然 ←</text><text x="331" y="314" text-anchor="end">→ 社会</text></svg>
      <Transition name="topic-layer" @before-leave="retireLayer" @before-enter="activateLayer">
        <svg :key="mapScope" viewBox="0 0 336 320" class="topic-layer" :data-scope="mapScope" aria-label="当前层主题，横轴自然到社会，纵轴理论到实践">
          <g v-for="p in geometry.points" :key="p.n.node_id" class="topic-node" :class="{ selected: p.n.node_id === selectedCoordinate?.node_id, pressed: p.n.node_id === pressedId }" :style="{ '--delay': p.delay }" role="button" tabindex="0" :aria-label="`${p.n.name}，${count(p.n)}篇`" :aria-pressed="p.n.node_id === selectedCoordinate?.node_id" :data-node-id="p.n.node_id" @click="select(p.n.node_id)" @keydown.enter.prevent="select(p.n.node_id)" @keydown.space.prevent="select(p.n.node_id)">
            <title>{{ p.n.path_text || p.n.name }} · {{ count(p.n) }}篇</title>
            <line :x1="p.x" :y1="p.y" :x2="p.l + p.w / 2" :y2="p.t + 14"/>
            <circle :cx="p.x" :cy="p.y" :r="p.n.node_id === selectedCoordinate?.node_id || p.n.node_id === pressedId ? 5 : 3.3"/>
            <rect :x="p.l" :y="p.t" :width="p.w" height="28" rx="5"/>
            <text :x="p.l + 5" :y="p.t + 18">{{ p.n.name.length > 9 ? p.n.name.slice(0, 8) + '…' : p.n.name }}</text>
          </g>
        </svg>
      </Transition>
    </div>
    <p v-if="mapCandidates.length > 16 && !query" class="hint">图层{{ mapCandidates.length }}个主题，图中展示8个，可继续搜索定位。</p>
    <input v-model="query" type="search" placeholder="搜索主题，可跨层级定位" aria-label="搜索主题" @input="limit = 24" />
    <div class="topic-rows">
      <button v-for="n in rows.slice(0, limit)" :key="n.node_id" :class="{ chosen: n.node_id === selectedId }" :data-topic-id="n.node_id" @click="select(n.node_id)"><span>{{ query ? n.path_text || n.name : n.name }}</span><small>{{ count(n) }}篇</small><b>{{ kids(n.node_id).length ? '›' : n.node_id === selectedId ? '✓' : '' }}</b></button>
      <p v-if="!rows.length" class="hint">没有匹配的主题，可返回上级或调整搜索。</p>
      <button v-if="rows.length > limit" class="more-topics" @click="limit += 24">继续显示24个主题</button>
    </div>
  </div>
</template>

<style scoped>
.mobile-topic{min-width:0}.topic-path{display:flex;align-items:center;flex-wrap:wrap;gap:5px;font-size:12px;margin-bottom:8px}.topic-path button,.map-heading button{border:0;background:none;color:var(--paper-link, #008dbf);padding:5px 0;cursor:pointer}.topic-path button[aria-current]{color:var(--paper-accent-hover, #ef5285)}.topic-path span{color:var(--paper-muted, #a6b1bb)}.map-heading{display:flex;align-items:center;justify-content:space-between;gap:6px;font-size:11px;color:var(--paper-muted, #8b99a7)}.map-heading strong{color:var(--paper-secondary, #485466);font-size:12px}.map-heading span{font-size:10px}.topic-map{position:relative;width:100%;aspect-ratio:336/320;background:linear-gradient(145deg,var(--paper-soft, #f5fcff),var(--paper-soft, #fafdff));overflow:hidden;border-radius:8px}.topic-map svg{width:100%;height:100%;display:block}.map-axes{position:absolute;inset:0}.map-axes line{stroke:var(--paper-line, #c7dce8);stroke-dasharray:3 3}.map-axes text{fill:var(--paper-muted, #8293a7);font-size:11px}.topic-layer{position:absolute;inset:0;overflow:visible}.topic-node{cursor:pointer;outline:none}.topic-node line{stroke:var(--paper-line, #d8e7ee);stroke-width:.8}.topic-node circle{fill:var(--ui-second);transition:fill .1s,r .1s}.topic-node rect{fill:var(--paper-soft, #f8fdff);fill-opacity:.95;stroke:transparent}.topic-node text{fill:var(--paper-secondary, #34506b);font-size:10.5px}.topic-node.selected circle,.topic-node.pressed circle{fill:var(--ui-accent)}.topic-node.selected text,.topic-node.pressed text{fill:var(--ui-accent-hover);font-weight:700}.topic-node.selected rect,.topic-node.pressed rect{fill:var(--ui-accent-soft)}.topic-node:focus-visible rect{stroke:var(--ui-second);stroke-width:1.5}.topic-layer-enter-active{transition:opacity .28s ease,transform .32s cubic-bezier(.16,.84,.44,1)}.topic-layer-enter-active .topic-node{animation:node-rise .28s both;animation-delay:var(--delay)}.topic-layer-leave-active{transition:opacity .2s ease,transform .24s ease;pointer-events:none}.topic-layer-enter-from{opacity:0;transform:translateY(18px)}.topic-layer-leave-to{opacity:0;transform:translateY(12px) scale(.985)}@keyframes node-rise{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:translateY(0)}}input{width:100%;box-sizing:border-box;border:1px solid var(--paper-line, #dce4ed);border-radius:8px;background:var(--paper-soft, #f8fafc);padding:9px 10px;font-size:16px;color:var(--paper-text, #293b50);margin:8px 0}.topic-rows button{width:100%;display:flex;align-items:center;text-align:left;gap:8px;min-height:42px;padding:8px;border:0;border-bottom:1px solid var(--paper-line, #edf0f5);background:var(--ui-card);color:var(--paper-text, #34485f);font-size:12px;cursor:pointer}.topic-rows button span{flex:1;min-width:0;overflow-wrap:anywhere}.topic-rows small{font-size:10px;color:var(--paper-muted, #8896a6);flex:none}.topic-rows b{width:12px;color:var(--ui-second)}.topic-rows button.chosen{background:var(--paper-accent-soft, #fff1f6);color:var(--ui-accent-hover)}.hint{font-size:11px;color:var(--paper-muted, #8695a4);line-height:1.6;margin:7px 0}.topic-rows .more-topics{justify-content:center;color:var(--paper-link, #0098ca)}@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important}}
</style>
