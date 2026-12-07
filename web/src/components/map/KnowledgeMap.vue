<script setup>
// 知识地图 · 地图筛选区（原型 v4.4 → Vue 移植）
// 状态机/角色视觉/推挤参数/信息去重规则均按 docs/design/map-page-migration-brief.md 原样实现：
// - 状态：mode(L1/L2 两层全景) × focusL1 × focusL2，学科过滤取最深选中
// - 角色：base/sib/chain/root/ctx/dim/on（同色系深浅，仅「选一级时的其他一级」灰化）
// - 视频数量只出现在悬停 Tooltip；右栏统计 = 下级学科数 + 坐标
// 状态由父组件（LibraryView）持有，本组件通过 patch 事件请求变更。
import { ref, reactive, computed, watch, onMounted } from 'vue'
import { mapNodeDetails, mapTooltipDock } from '@/utils/mapTooltip.js'
import { lookupPrototypeCoord, DEFAULT_NODE_RADIUS } from '@/config/mapCoordinates.js'

const props = defineProps({
  // map-stats 返回的节点：node_id/node_key/name/depth/parent_id/count/path_text/desc/x/y
  nodes: { type: Array, default: () => [] },
  // { mode:'L1'|'L2', focusL1, focusL2, collapsed }
  state: { type: Object, required: true },
  floatingDetails: { type: Boolean, default: false },
})
const emit = defineEmits(['patch'])

/* ---------- prefers-reduced-motion（原型 html.rm 一刀切） ---------- */
const rm = ref(false)
let rmQuery = null
const ready = ref(false)

/* ---------- 坐标图只接收一级和二级；完整树留给站外的列表筛选 ---------- */
const coordinateNodes = computed(() => props.nodes.filter(n => n.depth === 1 || n.depth === 2))
const nodeById = computed(() => {
  const m = new Map()
  coordinateNodes.value.forEach((n) => m.set(n.node_id, n))
  return m
})
function childrenOf(id) {
  return coordinateNodes.value.filter((n) => n.parent_id === id)
}
function chainOf(n) {
  const arr = [n]
  let p = n.parent_id
  while (p != null) {
    const pn = nodeById.value.get(p)
    if (!pn) break
    arr.unshift(pn)
    p = pn.parent_id
  }
  return arr
}
const selectedId = computed(
  () => props.state.focusL2 || props.state.focusL1 || null,
)
const selectedNode = computed(() => {
  const id = selectedId.value
  return id ? nodeById.value.get(id) || null : null
})

/* ---------- 坐标解析：DB 坐标 → 原型配置 → 父节点偏移兜底（任务书 §0.1） ---------- */
const geo = computed(() => {
  const map = new Map()
  const byId = nodeById.value
  const resolving = new Set()
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v))
  function resolve(n) {
    const cached = map.get(n.node_id)
    if (cached) return cached
    const proto = lookupPrototypeCoord(n.name)
    const radius = proto
      ? { rx: proto.rx, ry: proto.ry }
      : { ...(DEFAULT_NODE_RADIUS[n.depth] || DEFAULT_NODE_RADIUS[3]) }
    let x = n.x
    let y = n.y
    if (x == null || y == null) {
      if (proto) {
        x = proto.x
        y = proto.y
      } else if (n.parent_id != null && byId.has(n.parent_id) && !resolving.has(n.node_id)) {
        resolving.add(n.node_id)
        const p = resolve(byId.get(n.parent_id))
        resolving.delete(n.node_id)
        x = clamp(p.x + ((n.node_id % 5) - 2) * 0.4, -2.9, 2.9)
        y = clamp(p.y + ((Math.floor(n.node_id / 5) % 5) - 2) * 0.35, -2.9, 2.9)
        console.warn(`[knowledge-map] 节点「${n.name}」(${n.node_key}) 无坐标，用父节点坐标 + 小偏移兜底`)
      } else {
        x = 0
        y = 0
        console.warn(`[knowledge-map] 节点「${n.name}」(${n.node_key}) 无坐标且无父节点可兜底，置于原点`)
      }
    }
    const g = { x, y, rx: radius.rx, ry: radius.ry }
    map.set(n.node_id, g)
    return g
  }
  coordinateNodes.value.forEach(resolve)
  return map
})

/* ---------- 坐标映射（同原型） ---------- */
const VB = { w: 1000, h: 640, padX: 74, padTop: 54, padBottom: 60 }
const SX = (x) => VB.padX + ((x + 3.2) / 6.4) * (VB.w - VB.padX * 2)
const mapHeight = computed(() => props.floatingDetails ? 820 : VB.h)
const SY = (y) => VB.padTop + ((3.2 - y) / 6.4) * (mapHeight.value - VB.padTop - VB.padBottom)

/* ---------- 可见性规划（原样移植原型 plan()） ---------- */
const plan = computed(() => {
  const s = props.state
  const L1s = coordinateNodes.value.filter((n) => n.depth === 1 && n.count > 0)
  if (s.focusL2) {
    const f1 = nodeById.value.get(s.focusL1)
    const f2 = nodeById.value.get(s.focusL2)
    if (!f1 || !f2) return { items: [], links: [] }
    const l2s = childrenOf(f1.node_id)
    const items = [{ n: f1, role: 'root' }]
    l2s.forEach(c => items.push({ n: c, role: c.node_id === f2.node_id ? 'on' : 'sib' }))
    const links = l2s.map(c => ({ a: f1, b: c, weak: true, hot: c.node_id === f2.node_id }))
    return { items, links }
  }
  if (s.focusL1) {
    const f1 = nodeById.value.get(s.focusL1)
    if (!f1) return { items: [], links: [] }
    const kids = childrenOf(f1.node_id).filter((k) => k.count > 0)
    const items = L1s.map((n) => ({ n, role: n.node_id === f1.node_id ? 'on' : 'dim' })).concat(
      kids.map((k) => ({ n: k, role: 'base' })),
    )
    const links = kids.map((k) => ({ a: f1, b: k, hot: false }))
    return { items, links }
  }
  // 需求-002：层级切换已删除，默认视图固定为一级大科目（L1+L2 全景分支移除）
  return { items: L1s.map((n) => ({ n, role: 'base' })), links: [] }
})

/* ---------- 近似坐标动态推挤（70 轮确定性迭代，参数同原型，勿调阈值系数） ---------- */
function relaxNodes(items) {
  const ns = items.map((it) => it.n)
  const gs = ns.map((n) => geo.value.get(n.node_id))
  const P = ns.map(() => ({ dx: 0, dy: 0 }))
  for (let iter = 0; iter < 70; iter++) {
    for (let i = 0; i < ns.length; i++) {
      for (let j = i + 1; j < ns.length; j++) {
        const ga = gs[i]
        const gb = gs[j]
        const ax = ga.x + P[i].dx
        const ay = ga.y + P[i].dy
        const bx = gb.x + P[j].dx
        const by = gb.y + P[j].dy
        let dx = bx - ax
        let dy = by - ay
        let d = Math.hypot(dx, dy)
        const min = (ga.rx + gb.rx) * 0.5 + 0.04
        if (d < min) {
          if (d < 0.01) {
            dx = ((i % 3) - 1) * 0.05 + 0.02
            dy = ((j % 3) - 1) * 0.05 - 0.02
            d = Math.hypot(dx, dy)
          }
          const push = ((min - d) / min) * 0.24
          const ux = dx / d
          const uy = dy / d
          P[i].dx -= ux * push
          P[i].dy -= uy * push
          P[j].dx += ux * push
          P[j].dy += uy * push
        }
      }
    }
    for (let i = 0; i < ns.length; i++) {
      P[i].dx = Math.max(-2.95 - gs[i].x, Math.min(2.95 - gs[i].x, P[i].dx))
      P[i].dy = Math.max(-2.9 - gs[i].y, Math.min(2.85 - gs[i].y, P[i].dy))
    }
  }
  const out = {}
  ns.forEach((n, i) => {
    out[n.node_id] = P[i]
  })
  return out
}

/* ---------- 渲染偏移（切换无闪烁：只做 transform/opacity 过渡，新节点从父级位置淡入） ---------- */
const disp = reactive(new Map()) // id -> {dx, dy} 当前显示偏移（数据坐标）
const shown = reactive(new Map()) // id -> bool 淡入标记

function applyLayout() {
  hideTip() // 节点随状态切换重建后，原悬停节点已不存在，避免残留过期 Tooltip
  const { items } = plan.value
  const targets = relaxNodes(items)
  const next = new Map()
  items.forEach((it) => {
    const id = it.n.node_id
    if (!disp.has(id)) {
      const parentOff = it.n.parent_id != null ? disp.get(it.n.parent_id) : null
      disp.set(id, parentOff ? { ...parentOff } : { dx: 0, dy: 0 })
      shown.set(id, false)
    }
    next.set(id, targets[id])
  })
  for (const id of [...disp.keys()]) {
    if (!next.has(id)) {
      disp.delete(id)
      shown.delete(id)
    }
  }
  requestAnimationFrame(() =>
    requestAnimationFrame(() => {
      for (const [id, t] of next) {
        disp.set(id, t)
        shown.set(id, true)
      }
    }),
  )
}

const renderItems = computed(() =>
  plan.value.items.map((it, i) => {
    const n = it.n
    const g = geo.value.get(n.node_id)
    const off = disp.get(n.node_id) || { dx: 0, dy: 0 }
    const boost = 1 + (Math.min(n.count, 24) / 24) * 0.18
    const lvShrink = 1
    const rx = g.rx * 46 * boost * lvShrink
    const ry = g.ry * 40 * boost * lvShrink
    const cx = SX(g.x)
    const cy = SY(g.y)
    const kids = childrenOf(n.node_id).filter((k) => k.count > 0)
    const cls =
      'node' +
      (it.role === 'on' ? ' on' : '') +
      (it.role === 'dim' ? ' dim' : '') +
      (it.role === 'ctx' ? ' ctx' : '') +
      (it.role === 'root' ? ' root' : '') +
      (it.role === 'sib' ? ' sib' : '') +
      (it.role === 'chain' ? ' chain' : '')
    return {
      n,
      role: it.role,
      cls,
      rx,
      ry,
      cx,
      cy,
      kids,
      bd: ((i * 0.7) % 4.2) + 's',
      style: {
        transform: `translate(${SX(g.x + off.dx) - cx}px, ${SY(g.y + off.dy) - cy}px)`,
        opacity: shown.get(n.node_id) === false ? 0 : 1,
      },
    }
  }),
)

const renderLinks = computed(() =>
  plan.value.links.map((l) => {
    const ga = geo.value.get(l.a.node_id)
    const gb = geo.value.get(l.b.node_id)
    const oa = disp.get(l.a.node_id) || { dx: 0, dy: 0 }
    const ob = disp.get(l.b.node_id) || { dx: 0, dy: 0 }
    return {
      key: `${l.a.node_id}-${l.b.node_id}`,
      cls: 'link-line' + (l.weak ? ' weak' : '') + (l.hot ? ' hot' : ''),
      x1: SX(ga.x + oa.dx),
      y1: SY(ga.y + oa.dy),
      x2: SX(gb.x + ob.dx),
      y2: SY(gb.y + ob.dy),
    }
  }),
)

/* ---------- 标题与提示（文案同原型） ---------- */
const mapTitle = computed(() => {
  const s = props.state
  if (s.focusL2) {
    const f1 = nodeById.value.get(s.focusL1)
    const f2 = nodeById.value.get(s.focusL2)
    return `知识地图 · ${f1 ? f1.name : ''} › ${f2 ? f2.name : ''}`
  }
  if (s.focusL1) {
    const f1 = nodeById.value.get(s.focusL1)
    return `知识地图 · ${f1 ? f1.name : ''} 细分领域`
  }
  return '知识地图 · 大科目'
})

// 2026-08-17 收尾批：节点数小字——默认视图叫「N 个 1 级分类」，聚焦后叫「N 个节点」
const nodeBadgeText = computed(() => {
  const s = props.state
  if (s.focusL1 || s.focusL2) return `${plan.value.items.length} 个节点`
  return `${plan.value.items.length} 个 1 级分类`
})
const mapHint = computed(() => {
  const s = props.state
  if (s.focusL2) return '其他学科已隐藏 · 浅蓝为同级未选，可点击切换 · 再点一次选中项返回'
  if (s.focusL1) return '其他大科目已灰化 · 点击灰色大科目可切换 · 再点一次选中项返回全站'
  return '点击大科目展开它的细分领域'
})

/* ---------- 悬停 Tooltip（视频数量只在这里显示） ---------- */
const hoveredNode = ref(null)
const dockNode = computed(() => hoveredNode.value || selectedNode.value)
const dockDetails = computed(() => dockNode.value ? mapNodeDetails(dockNode.value, coordinateNodes.value) : null)
const dockSide = computed(() => mapTooltipDock(geo.value.get(dockNode.value?.node_id)?.y ?? 0))
const mapboxEl = ref(null)
const tip = reactive({ ready: false, path: '', maxWidth: 300, maxHeight: 600, show: false, name: '', count: 0, desc: '', tipText: '', x: 0, y: 0 })
function showTip(item, evt) {
  const { n, role, kids } = item
  hoveredNode.value = n
  let tipText = '点击查看视频列表'
  if (role === 'dim') tipText = '点击切换到该学科'
  else if (role === 'sib') tipText = '点击切换到该领域'
  else if (role === 'chain') tipText = '点击查看视频列表'
  else if (role === 'root') tipText = '点击返回细分领域视图'
  else if (n.depth === 1 && role === 'base' && kids.length) tipText = `点击展开 ${kids.length} 个下级领域`
  else if (role === 'on') tipText = '再点一次取消选中'
  tip.name = n.name
  tip.count = n.count
  const details = mapNodeDetails(n, coordinateNodes.value)
  tip.path = details.path
  tip.desc = props.floatingDetails ? details.description : n.desc || ''
  tip.ready = false
  tip.tipText = tipText
  tip.show = true
  moveTip(evt)
}
function moveTip(evt) {
  if (!mapboxEl.value) return
  if (props.floatingDetails) return
  const box = mapboxEl.value.getBoundingClientRect()
  let x = evt.clientX - box.left + 16
  let y = evt.clientY - box.top + 14
  if (x + 240 > box.width) x = evt.clientX - box.left - 246
  if (y + 130 > box.height) y = evt.clientY - box.top - 140
  tip.x = x
  tip.y = y
}
function hideTip() {
  tip.show = false
  hoveredNode.value = null
}

/* ---------- 节点点击（状态机原样移植，经 patch 事件请求变更） ---------- */
function onNodeClick(n) {
  const s = props.state
  if (n.depth === 1) {
    if (s.focusL1 === n.node_id && !s.focusL2) emit('patch', { focusL1: null, focusL2: null })
    else emit('patch', { focusL1: n.node_id, focusL2: null })
  } else if (n.depth === 2) {
    if (s.focusL2 === n.node_id) emit('patch', { focusL2: null })
    else emit('patch', { focusL1: n.parent_id, focusL2: n.node_id })
  }
  hideTip()
}
function clickNode(id) {
  const n = nodeById.value.get(id)
  if (n) onNodeClick(n)
}
defineExpose({ clickNode })

function jumpToAncestor(p) {
  const n = selectedNode.value
  if (!n) return
  const chain = chainOf(n)
  emit('patch', {
    focusL1: chain[0].node_id,
    focusL2: p.depth >= 2 ? p.node_id : null,
  })
}

/* ---------- 右栏：当前路径和下级二级分类 ---------- */
const selChain = computed(() => (selectedNode.value ? chainOf(selectedNode.value) : []))
const selKids = computed(() => (selectedNode.value ? childrenOf(selectedNode.value.node_id) : []))

/* ---------- 生命周期 ---------- */
watch(plan, applyLayout, { flush: 'post' })
onMounted(() => {
  rmQuery = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : null
  if (rmQuery) {
    rm.value = rmQuery.matches
    rmQuery.addEventListener('change', (e) => {
      rm.value = e.matches
    })
  }
  applyLayout()
  requestAnimationFrame(() => requestAnimationFrame(() => (ready.value = true)))
})
</script>

<template>
  <div class="mapsec" :class="{ rm }">
    <div class="mapmain reveal" :class="{ ready, collapsed: state.collapsed, floating: floatingDetails }">
      <section class="mapcard">
        <!-- 2026-08-17 第三批：无独立收起按钮，点击标题行任意位置即收起 -->
        <!-- 2026-08-17 收尾批：节点数小字改深灰、灰色提示小字并入同一行 -->
        <div v-if="!floatingDetails" class="mhead collapse-row" title="点击此行收起知识地图" @click="emit('patch', { collapsed: true })">
          <span class="t">
            <span class="tt">{{ mapTitle }}</span>
            <span class="node-badge">{{ nodeBadgeText }}</span>
            <span class="hint">{{ mapHint }}</span>
          </span>
          <!-- 需求-002：层级切换组件已删除，层级探索全部收进地图坐标结构（点节点逐级展开/再点返回） -->
          <span class="right">
            <span class="collapse-hint">收起 ⌃</span>
          </span>
        </div>
        <div ref="mapboxEl" class="mapbox">
          <div class="inner-blob ib-a"></div>
          <div class="inner-blob ib-b"></div>
          <svg id="map" :viewBox="floatingDetails ? '-150 0 1300 820' : '0 0 1000 640'" role="img" aria-label="知识地图">
            <!-- 十字坐标轴（无刻度、无网格） -->
            <line class="ax-line" :x1="SX(-3.15)" :y1="SY(0)" :x2="SX(3.15)" :y2="SY(0)" />
            <line class="ax-line" :x1="SX(0)" :y1="SY(3.15)" :x2="SX(0)" :y2="SY(-3.15)" />
            <!-- 四边方向标注（选中二级时横向标注让位给子树，防重叠） -->
            <template v-if="!state.focusL2">
              <text class="ax-cap" :x="(floatingDetails ? -136 : SX(-3.12))" :y="SY(0) + 26" text-anchor="start">⟵ 宇宙自然规律</text>
              <text class="ax-cap-sub" :x="(floatingDetails ? -136 : SX(-3.12))" :y="SY(0) + 42" text-anchor="start">跨时代跨文化的稳定规律</text>
              <text class="ax-cap" :x="(floatingDetails ? 1136 : SX(3.12))" :y="SY(0) + 26" text-anchor="end">社会情境规律 ⟶</text>
              <text class="ax-cap-sub" :x="(floatingDetails ? 1136 : SX(3.12))" :y="SY(0) + 42" text-anchor="end">依赖人类社会制度与情境</text>
            </template>
            <text class="ax-cap" :x="SX(0) + 10" :y="(floatingDetails ? 24 : SY(3.08) - 6)" text-anchor="start">理论原理 ↑</text>
            <text class="ax-cap" :x="SX(0) + 10" :y="(floatingDetails ? 802 : SY(-3.08) + 20)" text-anchor="start">实践应用 ↓</text>
            <!-- 四象限角落标签 -->
            <text class="quad-tag" :x="SX(-3.1)" :y="(floatingDetails ? 24 : SY(3.02))" text-anchor="start">基础科学</text>
            <text class="quad-tag" :x="SX(3.1)" :y="(floatingDetails ? 24 : SY(3.02))" text-anchor="end">人文思想</text>
            <text class="quad-tag" :x="SX(-3.1)" :y="(floatingDetails ? 802 : SY(-2.98))" text-anchor="start">工程技术</text>
            <text class="quad-tag" :x="SX(3.1)" :y="(floatingDetails ? 802 : SY(-2.98))" text-anchor="end">市场·制度实践</text>

            <!-- 连线（画在节点下层；weak = 根一级到各二级的浅蓝并行虚线） -->
            <line
              v-for="l in renderLinks"
              :key="l.key"
              :class="l.cls"
              :x1="l.x1"
              :y1="l.y1"
              :x2="l.x2"
              :y2="l.y2"
            />

            <!-- 节点（全部椭圆、文字在圈内，同色系深浅 + 大小区分角色与层级） -->
            <g
              v-for="item in renderItems"
              :key="item.n.node_id"
              :class="item.cls"
              :style="item.style"
              @click="onNodeClick(item.n)"
              @mouseenter="showTip(item, $event)"
              @mousemove="moveTip"
              @mouseleave="hideTip"
            >
              <g class="bob" :style="{ '--bd': item.bd }">
                <g class="lift">
                  <ellipse
                    v-if="item.role === 'on'"
                    class="sel-ring"
                    :cx="item.cx"
                    :cy="item.cy"
                    :rx="item.rx + 6"
                    :ry="item.ry + 6"
                  />
                  <ellipse :cx="item.cx" :cy="item.cy" :rx="item.rx" :ry="item.ry" />
                  <circle class="n-dot" :cx="item.cx" :cy="item.cy" r="3" />
                  <text class="n-name" :x="item.cx" :y="item.cy + 4">{{ item.n.name }}</text>
                  <text
                    v-if="item.kids.length && item.role !== 'ctx' && item.role !== 'root'"
                    class="n-sub"
                    :x="item.cx"
                    :y="item.cy + item.ry + 14"
                  >▸ 含 {{ item.kids.length }} 个下级</text>
                </g>
              </g>
            </g>
          </svg>
          <div class="legend">
            <span class="li"><i class="sw chain"></i>链路上级</span>
            <span class="li"><i class="sw sib"></i>同级未选</span>
            <span class="li"><i class="sw sel"></i>选中最深级</span>
            <span class="li"><i class="sw dim"></i>其他一级灰化</span>
          </div>
          <div v-if="floatingDetails && dockNode" class="tooltip fixed-dock show" :class="'dock-' + dockSide" role="status">
            <div class="dock-content"><div class="tt-name">{{ dockNode.name }} <span class="mono">{{ dockNode.count }} 篇</span></div>
              <div class="tt-path">{{ dockDetails.path }}</div><div class="tt-desc">{{ dockDetails.description }}</div></div>
            <div class="dock-status"><strong>{{ nodeBadgeText }}</strong><p>{{ mapHint }}</p></div>
          </div>
          <div v-if="!floatingDetails" class="tooltip" :class="{ show: tip.show && (!floatingDetails || tip.ready), detailed: floatingDetails }" :style="{ left: tip.x + 'px', top: tip.y + 'px', ...(floatingDetails ? { maxWidth: tip.maxWidth + 'px', maxHeight: tip.maxHeight + 'px' } : {}) }">
            <!-- 桌面筛选采用完整浮窗，其它调用方保留原右栏模式。 -->
            <div class="tt-name"><span>{{ tip.name }}</span><span class="mono">{{ tip.count }} 个视频</span></div>
            <template v-if="floatingDetails"><div class="tt-path">{{ tip.path }}</div><div class="tt-desc">{{ tip.desc }}</div></template>
            <div class="tt-tip">{{ tip.tipText }}</div>
          </div>
        </div>
      </section>

      <aside v-if="!floatingDetails" class="sidecol">
        <!-- 需求-005/006：父子关系并入选中学科卡，一级一级面包屑可点回上级；只补充「文章数」，不再罗列下级学科清单 -->
        <div class="panel">
          <h3>选中学科</h3>
          <div v-if="!selectedNode" class="empty">
            点击地图上的学科气泡，<br />这里会显示它的路径、文章数与说明。<br />
            <span class="mono" style="font-size: 0.6875rem">视频数量见节点悬停窗</span>
          </div>
          <div v-else :key="selectedNode.node_id" class="swap">
            <!-- 2026-08-17 第二批：库内文章数挪到标题右侧；三个灰统计框已删除 -->
            <div class="sel-name">
              <span>{{ selectedNode.name }}</span>
              <span class="lv">L{{ selectedNode.depth }}</span>
              <span class="sel-count">库内 {{ selectedNode.count }} 篇</span>
            </div>

            <div class="sel-path">
              <template v-for="(c, i) in selChain" :key="c.node_id">
                <span v-if="i > 0" class="sep">›</span>
                <span
                  v-if="i < selChain.length - 1"
                  class="crumb click"
                  title="跳回该上级"
                  @click="jumpToAncestor(c)"
                  >{{ c.name }}</span
                >
                <span v-else class="crumb self">{{ c.name }}</span>
              </template>
            </div>
            <div v-if="selKids.length" class="sel-kids">
              <span
                v-for="k in selKids"
                :key="k.node_id"
                class="crumb kid click"
                :title="`进入 ${k.name}（${k.count} 篇）`"
                @click="onNodeClick(k)"
                >{{ k.name }}</span
              >
            </div>
            <!-- 需求-006：说明标题加在说明文字之上；「取消选中」按钮已删除（再点一次已选节点即可逐级返回） -->
            <template v-if="selectedNode.desc">
              <div class="sel-desc-title">选中学科说明</div>
              <div class="sel-desc">{{ selectedNode.desc }}</div>
            </template>
          </div>
        </div>
      </aside>
    </div>
  </div>
</template>

<style scoped>
.mapsec {
  margin: 20px 0 18px;
  --pink: var(--ui-accent);
  --pink-hover: var(--paper-accent-line, #fc8bab);
  --pink-press: var(--ui-accent-hover);
  --pink-soft: var(--ui-accent-soft);
  --blue: var(--ui-second);
  --blue-deep: var(--ui-link);
  --blue-soft: var(--ui-secondary-soft);
  --t1: var(--ui-text);
  --t2: var(--ui-secondary);
  --t3: var(--ui-muted);
  --line: var(--ui-line);
  --line-2: var(--paper-soft, #eef0f1);
  --surface: var(--ui-card);
  --surface-2: var(--ui-soft);
  --ease: cubic-bezier(0.16, 0.84, 0.44, 1);
  --mono: ui-monospace, 'SFMono-Regular', Menlo, monospace;
  --r: 10px;
  --r-sm: 6px;
  --sh-sm: 0 1px 2px rgba(0, 0, 0, 0.05);
  --sh-lg: 0 8px 28px rgba(0, 0, 0, 0.14);
}
.mono {
  font-family: var(--mono);
}

/* ---------- 页面分区入场 ---------- */
.reveal {
  opacity: 0;
  transform: translateY(18px);
  transition:
    opacity 0.6s var(--ease),
    transform 0.6s var(--ease);
  transition-delay: 0.05s;
}
.reveal.ready {
  opacity: 1;
  transform: none;
}

.mapmain {
  display: grid;
  grid-template-columns: 1fr 312px;
  gap: 20px;
  align-items: start;
}
.mapmain.collapsed {
  display: none;
}
.mapcard {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--r);
  box-shadow: var(--sh-sm);
  overflow: hidden;
}
.mapcard .mhead {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 18px;
  border-bottom: 1px solid var(--line-2);
  gap: 16px;
}
.mapcard .mhead .t {
  display: flex;
  /* 2026-08-17 收尾批：标题、节点数、灰色提示同一行 */
  flex-direction: row;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
  flex: 1;
}
.mapcard .mhead .t .tt {
  font-size: 0.9375rem;
  font-weight: 600;
  display: flex;
  align-items: center;
  gap: 8px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.mapcard .mhead .t .hint {
  font-size: 0.75rem;
  color: var(--t3);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.mapcard .mhead .right {
  display: flex;
  align-items: center;
  gap: 12px;
  flex: none;
}
.node-badge {
  font-size: 0.75rem;
  /* 2026-08-17 收尾批：改深灰色纯文字，不再是蓝色徽章 */
  color: var(--t2);
  flex: none;
}
/* 2026-08-17 第三批：标题行整体是一个可点击组件（与收起态筛选 chip 同族视觉），
   「收起 ⌃」文字内嵌其中，点击任意位置收起 */
.mapcard .mhead.collapse-row {
  cursor: pointer;
  margin: 10px 12px 0;
  padding: 8px 14px;
  /* 2026-08-17 收尾批：底色与地图画布统一（白底），不用蓝色底 */
  background: var(--ui-card);
  border: 1px dashed var(--paper-line-strong, #c3d8e4);
  border-radius: 10px;
  transition: 0.15s var(--ease);
}
.mapcard .mhead.collapse-row:hover {
  border-color: var(--blue);
  box-shadow: 0 4px 10px var(--paper-shadow, rgba(0, 174, 236, 0.16));
}
.collapse-hint {
  font-size: 0.75rem;
  font-weight: 600;
  color: var(--blue);
  user-select: none;
  flex: none;
}

.mapbox {
  position: relative;
  overflow: hidden;
  background:
    linear-gradient(90deg, rgba(0, 174, 236, 0.055) 0%, rgba(0, 174, 236, 0) 42%),
    linear-gradient(270deg, rgba(251, 114, 153, 0.055) 0%, rgba(251, 114, 153, 0) 42%),
    linear-gradient(180deg, var(--paper-soft, #fdfdfe) 0%, var(--paper-soft, #f8fafb) 100%);
}
.mapbox .inner-blob {
  position: absolute;
  border-radius: 50%;
  filter: blur(46px);
  opacity: 0.5;
  pointer-events: none;
}
.ib-a {
  width: 220px;
  height: 220px;
  background: var(--pink-soft);
  top: -70px;
  left: -50px;
  animation: blobFloatA 13s ease-in-out infinite;
}
.ib-b {
  width: 200px;
  height: 200px;
  background: var(--blue-soft);
  bottom: -70px;
  right: -40px;
  animation: blobFloatB 15s ease-in-out infinite;
}
@keyframes blobFloatA {
  0%,
  100% {
    transform: translate(0, 0);
  }
  50% {
    transform: translate(44px, 32px);
  }
}
@keyframes blobFloatB {
  0%,
  100% {
    transform: translate(0, 0);
  }
  50% {
    transform: translate(-38px, -30px);
  }
}
svg#map {
  display: block;
  width: 100%;
  height: auto;
  position: relative;
  z-index: 1;
}

/* 坐标轴（十字、无刻度）与标注 */
.ax-line {
  stroke: var(--ui-line-strong);
  stroke-width: 1.2;
}
.ax-cap {
  font-size: 0.78125rem;
  fill: var(--t2);
  font-weight: 600;
  letter-spacing: 0.08em;
}
.ax-cap-sub {
  font-size: 0.65625rem;
  fill: var(--t3);
  letter-spacing: 0.03em;
}
.quad-tag {
  font-size: 0.65625rem;
  fill: #c2c7cc;
}

/* 图例（地图左下角悬浮） */
.legend {
  position: absolute;
  left: 14px;
  bottom: 12px;
  z-index: 2;
  display: flex;
  gap: 12px;
  align-items: center;
  font-size: 0.6875rem;
  color: var(--t2);
  background: rgba(255, 255, 255, 0.86);
  backdrop-filter: blur(4px);
  border: 1px solid var(--line-2);
  border-radius: 999px;
  padding: 5px 12px;
}
.legend .li {
  display: flex;
  align-items: center;
  gap: 5px;
}
.legend .sw {
  width: 13px;
  height: 13px;
  border-radius: 50%;
  display: inline-block;
}
.legend .sw.chain {
  border: 1.5px solid var(--ui-secondary-line);
  background: var(--ui-card);
}
.legend .sw.sib {
  border: 1.5px solid var(--paper-secondary-line, #8ed0f0);
  background: var(--paper-soft, #eef8fd);
}
.legend .sw.sel {
  border: 1.5px solid var(--pink-press);
  background: var(--pink-soft);
  animation: livePulse 2s ease-in-out infinite;
}
.legend .sw.dim {
  border: 1.5px solid var(--line);
  background: var(--surface-2);
}
@keyframes livePulse {
  0%,
  100% {
    box-shadow: 0 0 0 0 var(--paper-shadow, rgba(232, 93, 134, 0.3));
  }
  50% {
    box-shadow: 0 0 0 4px var(--paper-shadow, rgba(232, 93, 134, 0));
  }
}

/* ---------- 学科节点：同色系深浅区分角色 ---------- */
.node {
  cursor: pointer;
  transition:
    transform 0.55s var(--ease),
    opacity 0.45s var(--ease);
}
.node .bob {
  animation: nodeBob 4.6s ease-in-out infinite alternate;
  animation-delay: var(--bd, 0s);
  transform-box: fill-box;
  transform-origin: center;
}
@keyframes nodeBob {
  0% {
    transform: translateY(0);
  }
  100% {
    transform: translateY(-5px);
  }
}
.node .lift {
  transition: transform 0.18s var(--ease);
  transform-box: fill-box;
  transform-origin: center;
}
.node:hover .lift {
  transform: scale(1.07);
}
/* base：默认蓝 */
.node ellipse {
  fill: var(--blue-soft);
  stroke: var(--blue);
  stroke-width: 1.4;
  fill-opacity: 0.6;
  transition:
    fill 0.3s,
    stroke 0.3s,
    fill-opacity 0.3s;
}
.node .n-dot {
  fill: var(--blue);
  transition: fill 0.3s;
}
.node .n-name {
  font-size: 0.8125rem;
  fill: var(--t1);
  font-weight: 600;
  text-anchor: middle;
  pointer-events: none;
  transition: fill 0.3s;
}
.node .n-sub {
  font-size: 0.59375rem;
  fill: var(--t3);
  text-anchor: middle;
  pointer-events: none;
}
/* sib：同级未选 —— 浅蓝实色，不灰化 */
.node.sib ellipse {
  fill: #eef8fd;
  stroke: #8ed0f0;
  fill-opacity: 0.9;
}
.node.sib .n-dot {
  fill: #8ed0f0;
}
.node.sib .n-name {
  fill: var(--t2);
  font-weight: 500;
}
/* chain：链路中间级 —— 中蓝 */
.node.chain ellipse {
  fill: #c9e9f9;
  stroke: var(--blue);
  stroke-width: 1.8;
  fill-opacity: 0.95;
}
/* root：链路上级 —— 最浅蓝 + 虚线描边 */
.node.root ellipse {
  fill: var(--ui-card);
  fill-opacity: 0.7;
  stroke: var(--ui-secondary-line);
  stroke-dasharray: 3 5;
  stroke-width: 1.1;
}
.node.root .n-dot {
  fill: var(--ui-secondary-line);
}
.node.root .n-name {
  fill: var(--t3);
  font-weight: 500;
  font-size: 0.75rem;
}
.node.root .bob {
  animation: none;
}
/* ctx：两层全景里的一级 —— 白底浅蓝虚线 */
.node.ctx ellipse {
  fill: var(--ui-card);
  fill-opacity: 0.7;
  stroke: var(--ui-secondary-line);
  stroke-dasharray: 4 4;
}
.node.ctx .n-dot {
  fill: var(--ui-secondary-line);
}
/* 三级议题：椭圆、文字在圈内；更小、更浅的蓝 */
.node.l3 ellipse {
  fill: #f2fafd;
  stroke: #8ed0f0;
  stroke-width: 1.2;
  fill-opacity: 0.92;
}
.node.l3 .n-name {
  font-size: 0.71875rem;
  font-weight: 500;
}
.node.l3.sib ellipse {
  fill: #f7fcfe;
  stroke: #b6e0f4;
}
/* dim：仅「选一级时的其他一级」灰化 */
.node.dim {
  opacity: 0.62;
}
.node.dim .bob {
  animation: none;
}
.node.dim ellipse {
  fill: var(--surface-2);
  fill-opacity: 0.9;
  stroke: var(--line);
}
.node.dim .n-dot {
  fill: var(--ui-line-strong);
}
.node.dim .n-name {
  fill: var(--t3);
  font-weight: 500;
  font-size: 0.71875rem;
}
.node.dim:hover ellipse {
  stroke: var(--t3);
}
/* on：选中的最深级 —— 粉色 + 脉冲环 */
.node.on ellipse {
  fill: var(--pink-soft);
  fill-opacity: 0.94;
  stroke: var(--pink-press);
  stroke-width: 2.2;
}
.node.on .n-dot {
  fill: var(--pink-press);
}
.sel-ring {
  fill: none;
  stroke: var(--pink-press);
  stroke-width: 1.6;
  transform-box: fill-box;
  transform-origin: center;
  animation: ringPulse 1.7s ease-out infinite;
}
@keyframes ringPulse {
  0% {
    opacity: 0.85;
    transform: scale(0.92);
  }
  100% {
    opacity: 0;
    transform: scale(1.5);
  }
}
/* 父子连线 */
.link-line {
  stroke: var(--blue);
  stroke-width: 1.1;
  opacity: 0.3;
}
.link-line.weak {
  stroke: #8ed0f0;
  stroke-width: 1.2;
  opacity: 0.75;
  stroke-dasharray: 4 5;
}
.link-line.hot {
  stroke: var(--pink);
  opacity: 0.5;
  stroke-dasharray: 5 6;
  animation: dashFlow 1.1s linear infinite;
}
@keyframes dashFlow {
  to {
    stroke-dashoffset: -11;
  }
}

/* 悬停 Tooltip（视频数量只在这里显示） */
.tooltip {
  position: absolute;
  z-index: 8;
  width: 230px;
  background: rgba(24, 25, 28, 0.94);
  color: #fff;
  border-radius: 10px;
  padding: 11px 13px;
  font-size: 0.75rem;
  line-height: 1.65;
  pointer-events: none;
  opacity: 0;
  transform: translateY(6px) scale(0.97);
  transition: 0.18s var(--ease);
  box-shadow: var(--sh-lg);
}
.tooltip.show {
  opacity: 1;
  transform: none;
}
.tooltip .tt-name {
  font-size: 0.84375rem;
  font-weight: 700;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.tooltip .tt-name .mono {
  color: var(--paper-link, #7fd8f7);
  font-size: 0.6875rem;
}
.tooltip .tt-desc {
  color: var(--ui-line-strong);
  margin-top: 5px;
}
.tooltip .tt-tip {
  color: #fb9dbd;
  margin-top: 7px;
  font-weight: 600;
}

/* 层级切换组件已随需求-002 删除（层级探索收进地图坐标结构） */

/* Desktop filter variant: full map, no permanently reserved side column. */
.mapmain.floating { grid-template-columns: minmax(0, 1fr); gap: 0; }
.tooltip.detailed { box-sizing: border-box; width: 300px; overflow-wrap: anywhere; overflow: hidden; transform: none; transition: opacity .14s; }
.tooltip.detailed .tt-name { align-items: flex-start; }
.tooltip.detailed .mono { flex: none; white-space: nowrap; }
.tooltip .tt-path { color: #9fddf4; margin-top: 5px; }

/* 地图右栏 */
.sidecol {
  display: flex;
  flex-direction: column;
  gap: 16px;
  position: sticky;
  top: 76px;
}
.panel {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--r);
  box-shadow: var(--sh-sm);
  padding: 16px;
}
.panel h3 {
  margin: 0 0 12px;
  font-size: 0.8125rem;
  font-weight: 600;
  color: var(--t3);
  letter-spacing: 0.05em;
}
.panel .empty {
  color: var(--t3);
  font-size: 0.8125rem;
  line-height: 1.7;
  padding: 6px 2px;
}
.swap {
  animation: panelIn 0.32s var(--ease) both;
}
@keyframes panelIn {
  0% {
    opacity: 0;
    transform: translateX(10px);
  }
  100% {
    opacity: 1;
    transform: none;
  }
}
.sel-name {
  font-size: 1.1875rem;
  font-weight: 700;
  display: flex;
  align-items: center;
  gap: 9px;
}
.sel-name .lv {
  font-size: 0.6875rem;
  font-family: var(--mono);
  padding: 2px 7px;
  border-radius: 5px;
  background: var(--blue-soft);
  color: var(--blue-deep);
  font-weight: 600;
}
/* 需求-005：一级一级展开的面包屑（复用收起态路径样式，上级可点回） */
.sel-path {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 8px;
  font-size: 0.75rem;
}
.sel-path .sep {
  color: var(--t3);
}
.sel-path .crumb {
  padding: 3px 10px;
  border-radius: 999px;
  background: var(--blue-soft);
  color: var(--blue-deep);
  font-weight: 500;
  transition: 0.12s var(--ease);
}
.sel-path .crumb.click {
  cursor: pointer;
}
.sel-path .crumb.click:hover {
  background: var(--blue);
  color: #fff;
}
.sel-path .crumb.self {
  background: var(--pink);
  color: #fff;
  font-weight: 600;
}
/* 2026-08-17 第二批：库内文章数（标题右侧）与下级 chips */
.sel-count {
  margin-left: auto;
  font-size: 0.75rem;
  font-weight: 500;
  color: var(--t3);
}
.sel-kids {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 8px;
  padding-left: 14px;
  font-size: 0.75rem;
}
.sel-kids .crumb.kid {
  padding: 3px 10px;
  border-radius: 999px;
  background: var(--surface-2);
  border: 1px solid var(--line);
  color: var(--t2);
  font-weight: 500;
  cursor: pointer;
  transition: 0.12s var(--ease);
}
.sel-kids .crumb.kid:hover {
  background: var(--blue-soft);
  border-color: var(--blue);
  color: var(--blue-deep);
}
/* 需求-006：说明标题（加在说明文字之上）；取消选中按钮与父子关系树样式已删除 */
.sel-desc-title {
  margin: 14px 0 0;
  font-size: 0.75rem;
  font-weight: 600;
  color: var(--t3);
  letter-spacing: 0.05em;
}
.sel-desc {
  font-size: 0.78125rem;
  color: var(--t2);
  line-height: 1.7;
  margin-top: 8px;
  padding: 10px 12px;
  background: var(--blue-soft);
  border-radius: var(--r-sm);
}

/* ---------- prefers-reduced-motion：一刀切降级 ---------- */
.rm *,
.rm *::before,
.rm *::after {
  animation: none !important;
  transition: none !important;
}
.rm .reveal {
  opacity: 1;
  transform: none;
}

@media (max-width: 760px) {
  .mapmain {
    grid-template-columns: 1fr;
  }
  .sidecol {
    position: static;
  }
}
/* Only the desktop floating map changes; other map consumers retain their layout. */
.floating .ax-cap{fill:#8b573d;font-size:15px}.floating .ax-cap-sub{fill:#7b655a;font-size:11px}
.floating .quad-tag{fill:#786348;font-size:15px;font-weight:600;letter-spacing:1px}
.tooltip.fixed-dock{background:var(--ui-card);color:var(--paper-text, #34495b);border:1px solid var(--paper-line, #dbe5eb);left:auto;right:12px;width:340px;max-width:48%;box-sizing:border-box;max-height:calc(100% - 116px);overflow:hidden;display:grid;grid-template-columns:1.35fr 1fr;gap:12px;pointer-events:none}
.fixed-dock.dock-top{top:40px;bottom:auto}.fixed-dock.dock-bottom{top:auto;bottom:76px}
.dock-content{min-width:0}.dock-status{border-left:1px solid var(--paper-line, #dfe7ed);padding-left:12px;color:var(--paper-secondary, #667786);font-size:11px;line-height:1.7}.dock-status p{margin:6px 0 0}
.fixed-dock .tt-desc{color:var(--paper-secondary, #526174);line-height:1.65;font-size:12px}.fixed-dock .tt-name{flex-wrap:wrap}.fixed-dock .tt-path{font-size:11px;color:var(--paper-link, #007d9c)}.fixed-dock .mono{color:var(--paper-link, #007d9c)}
</style>
