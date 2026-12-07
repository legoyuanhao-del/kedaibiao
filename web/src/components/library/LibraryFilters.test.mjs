import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
const require = createRequire(new URL('../../../package.json', import.meta.url))
const vue = require('vue'), compiler = require('@vue/compiler-sfc')
for (const file of ['./LibraryFilters.vue', './MobileLibrary.vue', '../../views/LibraryView.vue']) {
  const filename = new URL(file, import.meta.url).pathname
  const { descriptor, errors } = compiler.parse(fs.readFileSync(new URL(file, import.meta.url), 'utf8'))
  assert.deepEqual(errors, [])
  const script = compiler.compileScript(descriptor, { id: 'round4' })
  assert.deepEqual(compiler.compileTemplate({ source: descriptor.template.content, filename, id: 'round4', compilerOptions: { bindingMetadata: script.bindings } }).errors, [])
}
const source = fs.readFileSync(new URL('./LibraryFilters.vue', import.meta.url), 'utf8').split('<script setup>')[1].split('</script>')[0].replace(/^import .*\n/gm, '')
const clone = value => JSON.parse(JSON.stringify(value))
const rows = [
  { node: 1, types: ['A'], content: ['formal', 'analysis'], creator: 10 },
  { node: 1, types: ['B'], content: ['formal'], creator: 10 },
  { node: 2, types: ['B'], content: ['formal', 'analysis'], creator: 20 },
  { node: 2, types: ['C'], content: ['transcript'], creator: 20 },
]
function setup(desktop) {
  const applied = [], previews = [], events = [], listeners = new Map(), cleanup = []
  let selected = { nodeId: null, creatorId: null, analysisTypeIds: [], statusFilters: [], search: '', deepSearch: true, sort: 'imported' }
  const lib = vue.reactive({ search: '', total: 4, creators: [{id:10,name:'甲',video_count:2}, {id:20,name:'乙',video_count:2}],
    snapshotFilters: () => clone(selected),
    applyFilters: async state => { selected = clone(state); applied.push(clone(state)); lib.search = state.search },
    previewFilters: async state => {
      previews.push(clone(state))
      const items = rows.filter(row => (!state.nodeId || row.node === state.nodeId) && (!state.creatorId || row.creator === state.creatorId) && (!state.analysisTypeIds.length || state.analysisTypeIds.some(type => row.types.includes(type))) && state.statusFilters.every(status => row.content.includes(status)))
      return { total: items.length, creators: [], nodes: [] }
    },
  })
  const props = { desktop, lib, nodes: [{node_id:1,name:'主题一'},{node_id:2,name:'主题二'}], types: [{type_id:'A',name_zh:'类型A'},{type_id:'B',name_zh:'类型B'}] }
  const body = { style: { overflow: 'auto' } }
  const document = { body, activeElement: null, addEventListener:(key,fn,capture)=>{ listeners.set(key,fn); if(key==='pointerdown') assert.equal(capture,true) }, removeEventListener:key=>listeners.delete(key) }
  const scope = vue.effectScope()
  const context = vm.createContext({ ...vue, defineProps:()=>props, defineEmits:()=>(...event)=>events.push(event), defineExpose:()=>{}, onBeforeUnmount:fn=>cleanup.push(fn), onDeactivated:()=>{}, window:{innerHeight:800,addEventListener:(key,fn)=>listeners.set(key,fn),removeEventListener:key=>listeners.delete(key),scrollTo:()=>{}}, document, setTimeout, clearTimeout, Map })
  scope.run(()=>vm.runInContext(source+'\nglobalThis.test={open,close,toggle,resetCurrent,confirm,summary,outsidePointer,dock,draft,activeTab,preview,previewBusy,previewError,authorList};',context))
  const t=context.test
  t.dock.value={contains:node=>node?.inside===true,getBoundingClientRect:()=>({bottom:120})}
  return {t,props,applied,previews,events,listeners,body,get selected(){return selected},stop:()=>{cleanup.forEach(fn=>fn());scope.stop();assert.equal(listeners.has('pointerdown'),false)}}
}
const settle = async()=>{ await vue.nextTick(); await new Promise(resolve=>setTimeout(resolve,125)); await vue.nextTick() }
for (const desktop of [false,true]) {
  const s=setup(desktop), {t}=s
  t.open('topic');assert.equal(s.body.style.overflow,desktop?'auto':'hidden')
  t.draft.value.nodeId=1
  s.listeners.get('pointerdown')({target:{inside:true,kind:'map-node'}})
  assert.equal(t.activeTab.value,'topic','内部节点/表单/拖动起点不关闭')
  t.open('types');assert.equal(t.activeTab.value,'types');assert.equal(t.draft.value.nodeId,1,'切项保留同一份草稿')
  t.toggle('analysisTypeIds','A');t.toggle('analysisTypeIds','B')
  t.open('need');t.toggle('statusFilters','formal');t.toggle('statusFilters','analysis')
  await settle();assert.equal(t.preview.total,1,'解读类型OR且已有内容AND的组合预览')
  assert.equal(s.applied.length,0,'未确认不修改生效条件')
  t.open('creator');t.draft.value.creatorId=20
  await settle();assert.equal(t.preview.total,0,'空结果可预览')
  t.resetCurrent();assert.equal(t.draft.value.creatorId,null);assert.equal(t.draft.value.nodeId,1);assert.equal(t.draft.value.analysisTypeIds.length,2,'重置只作用当前项')
  await t.confirm();assert.equal(s.applied.length,1);assert.equal(s.selected.nodeId,1)
  assert.deepEqual(s.selected.analysisTypeIds,['A','B']);assert.deepEqual(s.selected.statusFilters,['formal','analysis'])
  assert.equal(s.selected.sort,'imported');assert.equal(s.selected.deepSearch,true)
  assert.equal(t.draft.value,null);assert.equal(s.body.style.overflow,'auto')
  t.open('topic');t.draft.value.nodeId=2
  s.listeners.get('pointerdown')({target:{inside:false}})
  assert.equal(t.draft.value,null);assert.equal(s.selected.nodeId,1,'外部关闭丢弃临时值，保留已确认条件')
  t.open('types');t.resetCurrent();t.open('types');assert.equal(t.draft.value,null,'同入口再次点击取消')
  assert.deepEqual(s.selected.analysisTypeIds,['A','B'])
  t.open('need');let prevented=false;s.listeners.get('keydown')({key:'Escape',preventDefault:()=>{prevented=true}})
  assert.ok(prevented);assert.equal(t.draft.value,null)
  t.open('creator');s.listeners.get('pointerdown')({target:{inside:true,kind:'search-input'}});assert.equal(t.activeTab.value,'creator')
  t.close();s.stop()
}
const stale=setup(true);let finish
stale.props.lib.previewFilters=()=>new Promise(resolve=>{finish=resolve})
stale.t.open('topic');await settle();stale.t.close()
finish({total:99,creators:[],nodes:[]});await vue.nextTick();await Promise.resolve()
assert.notEqual(stale.t.preview.total,99,'已关闭面板不能被迟到预览重新覆盖')
stale.stop()
const retry=setup(true);retry.props.lib.previewFilters=async()=>{throw new Error('预览暂不可用')}
retry.t.open('types');await settle();assert.match(retry.t.previewError.value,/预览暂不可用/)
retry.props.lib.previewFilters=async()=>({total:0,creators:[],nodes:[]});retry.t.draft.value=clone(retry.t.draft.value);await settle();assert.equal(retry.t.previewError.value,'');assert.equal(retry.t.preview.total,0);retry.stop()
const clean=setup(false);clean.props.lib.snapshotFilters=()=>({nodeId:null,creatorId:null,analysisTypeIds:[],statusFilters:['kp','formal'],search:'',sort:'published'})
clean.t.open('need');assert.deepEqual(clone(clean.t.draft.value.statusFilters),['formal'],'不带回一期观点选项')
assert.equal(clean.t.summary('need'),'全文梳理');clean.stop()
console.log(JSON.stringify({componentCompile:3,modes:['手机','桌面'],draftConfirmCancel:'通过',outsideAndEscape:'通过',insideMapAndForm:'通过',orAndPreviewAndEmpty:'通过',stalePreview:'通过',excludedOpinion:'通过'}))
