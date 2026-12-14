import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import {createRequire} from 'node:module'
import vm from 'node:vm'
import {mapTooltipDock} from '../../web/src/utils/mapTooltip.js'
const require=createRequire(new URL('../../web/package.json',import.meta.url)), vue=require('vue'), compiler=require('@vue/compiler-sfc')
const read=p=>fs.readFileSync(new URL('../../web/src/'+p,import.meta.url),'utf8')
test('地图固定右侧两停靠区，以节点纵坐标而非光标定位',()=>{
 for(const y of [0,1,3])assert.equal(mapTooltipDock(y),'bottom')
 for(const y of [-.01,-1,-3])assert.equal(mapTooltipDock(y),'top')
 const map=read('components/map/KnowledgeMap.vue'),filter=read('components/library/DesktopLibraryFilters.vue')
 assert.match(map,/hoveredNode.value \|\| selectedNode.value/)
 assert.match(map,/v-if="!floatingDetails" class="mhead/)
 assert.match(map,/\.fixed-dock\.dock-top\{top:40px/)
 assert.match(map,/\.fixed-dock\.dock-bottom\{top:auto;bottom:76px/)
 assert.match(filter,/\.filter-popover.topic\{top:100%/)
 assert.match(filter,/主题知识地图 · 知识学科图谱/)
})
test('目录悬停可预览，点击后保留展开供连续跳转，显式收起有效',()=>{
 const text=read('components/reading/ReadingDirectory.vue')
 const script=text.split('<script setup>')[1].split('</script>')[0].replace(/^import .*\n/gm,'')
 for(const desktop of [true,false]){
 const props={desktop,entries:[{id:'a',title:'第一节'}],currentId:'a'},events=[]
 const ctx=vm.createContext({...vue,onMounted:()=>{},onUnmounted:()=>{},defineProps:()=>props,defineEmits:()=> (...a)=>events.push(a),window:{matchMedia:()=>({matches:true})}})
 vm.runInContext(script+'\nglobalThis.t={enter,leave,toggle,navigate,close,outside,rootRef,expanded}',ctx)
 ctx.t.enter();assert.equal(ctx.t.expanded.value,true)
 ctx.t.leave();assert.equal(ctx.t.expanded.value,false)
 ctx.t.enter();ctx.t.navigate('a');ctx.t.leave();assert.equal(ctx.t.expanded.value,true);assert.equal(events[0][1],'a')
 ctx.t.navigate('b');assert.equal(events[1][1],'b');assert.equal(ctx.t.expanded.value,true)
 ctx.t.rootRef.value={contains:target=>target.inside}
 ctx.t.outside({target:{inside:true}});assert.equal(ctx.t.expanded.value,true)
 ctx.t.outside({target:{inside:false}});assert.equal(ctx.t.expanded.value,false)
 ctx.t.navigate('a');ctx.t.close();assert.equal(ctx.t.expanded.value,false)
 }
 assert.match(text,/\.desktop-directory .directory-list\{position:absolute;top:100%/)
 const view=read('views/VideoDetailView.vue')
 assert.ok(view.indexOf('v-if="directoryEnabled && !mobile.isMobile"')<view.indexOf('<MotionRequest v-if="d.activeTab'))
 assert.match(view,/motionDisplay.canTheme \|\| motionDisplay.canAccent/)
 assert.match(view,/@media\(min-width:768px\)\{\s*.material-tabs\{position:sticky/)
})
test('七字段、空态与手机原折叠模板保留；徽章取外部配置且随实际任务栏高度避让',()=>{
 const summary=read('components/StructuredSummary.vue'),layout=read('layouts/MainLayout.vue')
 for(const field of ['主题','背景','视频结构','逻辑来源','核心论点','例子细节','视频关键论点'])assert.ok(summary.includes(`key: '${field}'`))
 assert.match(summary,/v-if="!mobile" class="overview-editorial"/)
 assert.match(summary,/v-else class="struct-v2"/)
 assert.match(summary,/暂无\{\{ field.label \}\}/)
 assert.doesNotMatch(layout,/site-footer|作者其他项目/)
 assert.match(layout,/VITE_AUTHOR_HOMEPAGE/)
 assert.match(layout,/new ResizeObserver\(measure\)/)
 assert.match(layout,/jobBarHeight \+ 12/)
})
test('修改的 Vue 组件均可编译',()=>{
 for(const p of ['components/map/KnowledgeMap.vue','components/library/DesktopLibraryFilters.vue','components/reading/ReadingDirectory.vue','components/reading/ReadingDirectoryRows.vue','components/reading/MobileDetailHeader.vue','components/StructuredAnalysis.vue','components/analysis/InsightCard.vue','components/StructuredSummary.vue','layouts/MainLayout.vue','views/VideoDetailView.vue']){
 const {descriptor,errors}=compiler.parse(read(p));assert.deepEqual(errors,[])
 const script=compiler.compileScript(descriptor,{id:'ux'})
 assert.deepEqual(compiler.compileTemplate({source:descriptor.template.content,filename:p,id:'ux',compilerOptions:{bindingMetadata:script.bindings}}).errors,[])
 }
})
