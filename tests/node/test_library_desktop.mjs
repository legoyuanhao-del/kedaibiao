import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import { STATUS_LABELS, statusStyle } from '../../web/src/config/library.js'
const require=createRequire(new URL('../../web/package.json',import.meta.url))
const vue=require('vue'), compiler=require('@vue/compiler-sfc')
const read=name=>fs.readFileSync(new URL('../../web/src/'+name,import.meta.url),'utf8')

test('五状态两字/独立五色/真实标志，不以专题冒动画',()=>{
  assert.deepEqual(STATUS_LABELS.map(x=>x.label),['段落','字幕','梳理','专题','动画'])
  assert.deepEqual(STATUS_LABELS.map(x=>[x.color,x.background]),[['#64748b','#f1f5f9'],['#009bd3','#eefaff'],['#f59f00','#fff9eb'],['#ef5b8d','#fff1f6'],['#b45309','#fff7ed']])
  for(const s of STATUS_LABELS) assert.equal(Object.keys(statusStyle(s)).length,2)
  assert.equal(Boolean(STATUS_LABELS[4].has({has_analysis:true})),false)
  assert.equal(STATUS_LABELS[4].has({has_motion:true}),true)
  const card=read('components/VideoCard.vue')
  assert.match(card,/\.pill.type,\.pill.subcat\{background:var\(--ui-contrast\);color:var\(--ui-contrast-ink\);border-color:var\(--ui-contrast-line\)\}/)
  assert.match(card,/flex-wrap: nowrap/)
  assert.match(card,/statusStyle\(label\)/)
})
test('桌面新结构独立；手机仍旧四项草稿确认和十字地图',()=>{
  const library=read('views/LibraryView.vue'), mobile=read('components/library/MobileLibrary.vue'), filters=read('components/library/LibraryFilters.vue')
  assert.match(library,/<div v-if="isMobile"[^>]*>[\s\S]*?<ResolveVideoLink[^>]*\/>[\s\S]*?<MobileLibrary/)
  assert.match(library,/max-width: 767px/)
  assert.match(library,/repeat\(4,minmax\(0,1fr\)\)/)
  assert.match(library,/lib.selectCreator\(c.id\)/)
  assert.match(library,/class="sidebar"/)
  assert.match(mobile,/<LibraryFilters/)
  assert.doesNotMatch(mobile,/DesktopLibraryFilters/)
  assert.match(filters,/确认筛选/)
  assert.match(filters,/<MobileTopicMap/)
  const desktop=read('components/library/DesktopLibraryFilters.vue')
  assert.match(desktop,/<KnowledgeMap/)
  assert.doesNotMatch(desktop,/MobileTopicMap|确认筛选|\['creator'/)
  for(const file of ['components/library/DesktopLibraryFilters.vue','views/LibraryView.vue','components/VideoCard.vue','views/CreatorHomeView.vue']){
    const {descriptor,errors}=compiler.parse(read(file));assert.deepEqual(errors,[])
    const script=compiler.compileScript(descriptor,{id:'library'})
    assert.deepEqual(compiler.compileTemplate({source:descriptor.template.content,filename:file,id:'library',compilerOptions:{bindingMetadata:script.bindings}}).errors,[])
  }
})
function mountControls() {
  const { ref, computed, reactive } = vue
  const listeners = new Map(), timers = new Map(), dispose = []
  let deactivate
  let now = 0, nextTimer = 0
  const eventTarget = () => ({
    addEventListener(event, fn) { listeners.set(event, fn) },
    removeEventListener(event) { listeners.delete(event) },
  })
  const clock = {
    performance: { now: () => now },
    setTimeout(fn, ms) { timers.set(++nextTimer, { fn, at: now + ms }); return nextTimer },
    clearTimeout(id) { timers.delete(id) },
  }
  const lib = reactive({ nodeId: 73, total: 1, search: '', statusFilters: [], analysisTypeIds: [],
    setNodeFilter(id) {
      this.nodeId = id
      this.total = 0
    },
  })
  const nodes = [{ node_id: 73, depth: 1, name: '医学' }, { node_id: 60, depth: 1, name: '工程学' },
    { node_id: 601, depth: 2, name: '电气', parent_id: 60 }, { node_id: 6011, depth: 3, name: '电机', parent_id: 601 }]
  const context = vm.createContext({
    ref, computed, ...clock, document: { ...eventTarget(), documentElement: eventTarget() }, window: eventTarget(),
    defineProps: () => ({ lib, nodes, types: [] }), defineEmits: () => () => {},
    onMounted: fn => fn(), onDeactivated: fn => { deactivate = fn }, onBeforeUnmount: fn => dispose.push(fn),
  })
  vm.runInContext(compiler.parse(read('components/library/DesktopLibraryFilters.vue')).descriptor.scriptSetup.content.replace(/^import .*\n/gm, '') +
    '\nglobalThis.controls = { active, dock, hover, toggle, patchMap, selectSubtopic, selectedChain, hasFilters }', context)
  const controls = context.controls
  controls.dock.value = { contains: target => Boolean(target?.inside) }
  const mouse = { pointerType: 'mouse' }
  return {
    ...controls, lib, mouse, listeners, deactivate,
    move(inside, kind) { listeners.get('pointermove')({ ...mouse, target: { inside, kind } }) },
    advance(ms) {
      now += ms
      for (const [id, timer] of timers) {
        if (timer.at > now) continue
        timers.delete(id)
        timer.fn()
      }
    },
    unmount() { dispose.forEach(fn => fn()); assert.equal(listeners.size, 0); assert.equal(timers.size, 0) },
  }
}

test('已选医学时，悬停、立即点击、经过标签和进入全宽地图保持展开', () => {
  const controls = mountControls()
  assert.equal(controls.selectedChain.value[0].name, '医学')
  controls.hover('topic', controls.mouse)
  controls.advance(100)
  controls.toggle('topic', { detail: 1 })
  assert.equal(controls.active.value, 'topic')
  for (const kind of ['selected-label', 'dock-padding', 'full-width-map']) {
    controls.move(true, kind)
    controls.advance(350)
    assert.equal(controls.active.value, 'topic')
  }
  controls.toggle('topic', { detail: 1 })
  assert.equal(controls.active.value, null)
  controls.unmount()
})

test('点地图换学科时，列表先清空再缩成一张卡，只有实际移出才关闭', () => {
  const controls = mountControls()
  controls.lib.total = 35
  controls.hover('topic', controls.mouse)
  controls.move(false, 'different-hit-target-before-selection')
  controls.patchMap({ focusL1: 60 })
  assert.equal(controls.lib.total, 0)
  controls.advance(175)
  controls.lib.total = 1
  controls.advance(425)
  assert.equal(controls.active.value, 'topic')
  assert.equal(controls.selectedChain.value[0].name, '工程学')
  controls.move(false, 'card')
  controls.advance(300)
  controls.move(true, 'full-width-map')
  controls.advance(400)
  assert.equal(controls.active.value, 'topic', '短暂移出后返回应取消关闭')
  controls.move(false, 'card')
  controls.advance(325)
  assert.equal(controls.active.value, null)
  controls.unmount()
})

test('外部点击、Esc 和键盘主动收起立即关闭，并保留筛选选中项', () => {
  const controls = mountControls()
  controls.hover('topic', controls.mouse)
  controls.listeners.get('pointerdown')({ target: { inside: true } })
  assert.equal(controls.active.value, 'topic')
  controls.listeners.get('pointerdown')({ target: { inside: false } })
  assert.equal(controls.active.value, null)
  controls.hover('topic', controls.mouse)
  controls.listeners.get('keydown')({ key: 'Escape' })
  assert.equal(controls.active.value, null)
  controls.hover('topic', { pointerType: 'touch' })
  assert.equal(controls.active.value, null)
  controls.hover('topic', controls.mouse)
  controls.toggle('topic', { detail: 0 })
  assert.equal(controls.active.value, null)
  assert.equal(controls.lib.nodeId, 73)
  controls.hover('types', controls.mouse)
  controls.toggle('types', { detail: 1 })
  assert.equal(controls.active.value, 'types')
  controls.deactivate()
  assert.equal(controls.active.value, null)
  assert.equal(controls.lib.nodeId, 73)
  controls.unmount()
})

test('地图与三级列表筛选保留完整路径和退回父级行为', () => {
  const controls = mountControls()
  controls.hover('topic', controls.mouse)
  controls.patchMap({ focusL1: 60 })
  assert.equal(controls.lib.nodeId, 60)
  controls.patchMap({ focusL2: 601 })
  assert.equal(controls.lib.nodeId, 601)
  controls.selectSubtopic("6011")
  assert.deepEqual(Array.from(controls.selectedChain.value, n => n.name), ['工程学', '电气', '电机'])
  controls.selectSubtopic("")
  assert.equal(controls.lib.nodeId, 601)
  assert.equal(controls.hasFilters.value, true)
  controls.lib.nodeId = null
  assert.equal(controls.hasFilters.value, false)
  controls.lib.search = '词'
  assert.equal(controls.hasFilters.value, true)
  controls.unmount()
})

test('桌面三列条件归属/完整面包屑/中性青蓝/地图图例留白',()=>{
  const filter=read('components/library/DesktopLibraryFilters.vue'),library=read('views/LibraryView.vue')
  assert.match(filter,/<span class="filter-prefix">筛选<\/span>/)
  assert.match(filter,/\['need', '已有分析结果'\]/)
  assert.match(filter,/:data-filter-column="key"/)
  assert.match(filter,/:data-selected-column="key"/)
  assert.match(filter,/v-for="\(node,i\) in selectedChain"/)
  assert.match(filter,/@click="lib.setNodeFilter\(node.node_id\)"/)
  assert.match(filter,/aria-label="清除主题"/)
  assert.match(filter,/v-for="type in selectedTypes"/)
  assert.match(filter,/v-for="status in selectedStatuses"/)
  assert.match(filter,/v-if="hasFilters" class="clear-all"/)
  assert.doesNotMatch(filter+library,/#(?:f4f0ff|7655a8|dfd2f8)/i)
  assert.match(filter,/min-height:42px/)
  assert.match(filter,/\.legend\)\{position:relative;[^}]*margin:4px 14px 12px/)
  assert.match(library,/aria-label="搜索"/);assert.match(library,/aria-label="排序"/)
})

test('桌面两种排序依据与正逆组合；手机断点归回原兼容选项',()=>{
  const source=read('views/LibraryView.vue').split('<script setup>')[1].split('</script>')[0]
  const setup=source.slice(source.indexOf('const sortField'),source.indexOf('let libraryScroll'))
  const change=source.slice(source.indexOf('function onMobileChange'),source.indexOf('const lib ='))
  const lib=vue.reactive({sort:'published'}),isMobile=vue.ref(false)
  const ctx=vm.createContext({computed:vue.computed,lib,isMobile})
  vm.runInContext(setup+'\n'+change+'\nglobalThis.t={selectSortField,toggleSortDirection,onMobileChange}',ctx)
  ctx.t.toggleSortDirection();assert.equal(lib.sort,'published_asc')
  ctx.t.selectSortField('imported');assert.equal(lib.sort,'imported_asc')
  ctx.t.toggleSortDirection();assert.equal(lib.sort,'imported')
  ctx.t.selectSortField('published');assert.equal(lib.sort,'published')
  ctx.t.toggleSortDirection();ctx.t.onMobileChange({matches:true});assert.equal(lib.sort,'published');assert.equal(isMobile.value,true)
  ctx.t.onMobileChange({matches:false});assert.equal(lib.sort,'published');assert.equal(isMobile.value,false)
})
