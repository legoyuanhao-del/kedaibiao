import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import { tooltipPosition, CONCEPT_HELP } from '../../web/src/utils/helpTooltip.js'
import { createDetailScrollMemory } from '../../web/src/utils/detailScroll.js'
import { stripParagraphLead, paragraphOrigin, legacyParagraphDisplay } from '../../web/src/utils/paragraphDisplay.js'
const read=p=>fs.readFileSync(new URL('../../web/src/'+p,import.meta.url),'utf8')
test('浅色说明在四角、侧栏和窄屏内定位，不出视口',()=>{
 for(const width of [320,375,1280])for(const x of [0,width-18])for(const y of [0,780]){
  const p=tooltipPosition({left:x,top:y,bottom:y+18},{width:268,height:100},{width,height:800})
  assert.ok(p.left>=10 && p.top>=10)
  assert.ok(p.left+Math.min(268,p.maxWidth)<=width-10)
  assert.ok(p.top+100<=790)
 }
 const s=read('components/HelpTooltip.vue')
 assert.match(s,/Teleport to="body"/);assert.match(s,/@mouseenter="show"/);assert.match(s,/@mouseleave="leave"/)
 assert.match(s,/@focus="show"/);assert.match(s,/pointerType === 'touch'/);assert.match(s,/background:#fcfdfe/)
 for(const key of ['points','quick','formal','analysis','motion','deep','types'])assert.ok(CONCEPT_HELP[key].length>10)
})
test('六页签逐个保存，首次为零，字幕内部位置保留，切视频清空',()=>{
 const m=createDetailScrollMemory(), keys=['points','quick','transcript','formal','analysis','motion']
 let t=m.begin('BV_a_p1',keys[0],{y:0})
 assert.equal(m.target(t).y,0);m.settled(t)
 keys.forEach((k,i)=>{
   t=m.begin('BV_a_p1',keys[(i+1)%6],{y:100*(i+1),transcript: i===2?900:0});m.settled(t)
 })
 keys.forEach((k,i)=>{
  t=m.begin('BV_a_p1',k,{y:100*(i||1),transcript:0})
  if(i>0)assert.equal(m.target(t).y,100*(i+1))
  if(i===2)assert.equal(m.target(t).transcript,900)
  m.settled(t)
 })
 t=m.begin('BV_a_p2','analysis',{y:3000});assert.equal(m.target(t).y,0)
})
test('快速切页与章节跳转取消待恢复操作，避免旧位置覆盖目标',()=>{
 const m=createDetailScrollMemory();const a=m.begin('one','formal',{y:0})
 const b=m.begin('one','analysis',{y:600});assert.equal(m.target(a),null)
 m.cancel();assert.equal(m.target(b),null)
 const c=m.begin('two','points',{y:1200});assert.equal(m.target(c).y,0)
 const view=read('views/VideoDetailView.vue')
 assert.match(view,/function navigateDirectory\(id\) \{ detailScroll.cancel\(\)/)
 assert.match(view,/selectReadingTab\(0\)\s+detailScroll.cancel\(\)/)
 assert.match(view,/d.activeTab = 'transcript'\s+detailScroll.cancel\(\)/)
})
test('模拟正文优先于错误官方标记；仅去头部重复标题，不改真实章节正文',()=>{
 const raw='# 分段概要\n\n# 分析站模拟段落摘要\n\n## 概要\n\n实际摘要。\n\n## 02:00 真正章节\n\n保留正文。'
 assert.equal(paragraphOrigin('bilibili',raw),'站内整理/模拟段落摘要')
 assert.equal(paragraphOrigin('bilibili','真实摘要'),'B站官方')
 assert.equal(paragraphOrigin('project','站内内容'),'站内整理')
 assert.equal(stripParagraphLead(raw),'实际摘要。\n\n## 02:00 真正章节\n\n保留正文。')
 const output=legacyParagraphDisplay(raw,'bilibili-official')
 assert.equal((output.match(/^# /gm)||[]).length,1)
 assert.ok(!output.includes('来源：B站官方'))
 assert.equal(stripParagraphLead('# 真正的主题\n\n## 概要\n\n不应剥离'),'# 真正的主题\n\n## 概要\n\n不应剥离')
 assert.equal(stripParagraphLead(''), '')
 const notice='> 时间定位由系统根据字幕内容自动匹配，仅用于快速跳转。\n\n'
 assert.equal(stripParagraphLead(notice+raw),notice+'实际摘要。\n\n## 02:00 真正章节\n\n保留正文。')
})
test('桌面七项统一、阅读字号限桌面、作者页取消外层多余高度',()=>{
 const s=read('components/StructuredSummary.vue'),v=read('views/VideoDetailView.vue'),layout=read('layouts/MainLayout.vue'),creator=read('views/CreatorHomeView.vue')
 assert.doesNotMatch(s,/overview-lead/);assert.match(s,/v-else class="struct-v2"/)
 assert.match(v,/@media\(min-width:768px\)\{[\s\S]*font-size:15px;line-height:1.85/)
 assert.match(v,/mobile.isMobile \? normalizeParagraphSummaryTitle/)
 assert.match(layout,/@media\(min-width:768px\)\{[^\n]*.wrap.creator-wrap\{padding-top:0;padding-bottom:0/)
 assert.match(creator,/@media\(min-width:768px\)\{.creator-home\{height:calc\(100dvh - 60px\);box-sizing:border-box/)
})
test('新增说明及修改后的组件模板均可编译',()=>{
 const require=createRequire(new URL('../../web/package.json',import.meta.url)),compiler=require('@vue/compiler-sfc')
 for(const p of ['components/HelpTooltip.vue','components/OfficialAnalysisRequest.vue','components/StructuredSummary.vue','components/library/DesktopLibraryFilters.vue','layouts/MainLayout.vue','views/VideoDetailView.vue','views/CreatorHomeView.vue','views/LibraryView.vue']){
  const {descriptor,errors}=compiler.parse(read(p));assert.deepEqual(errors,[])
  const script=compiler.compileScript(descriptor,{id:'r3'})
  assert.deepEqual(compiler.compileTemplate({source:descriptor.template.content,filename:p,id:'r3',compilerOptions:{bindingMetadata:script.bindings}}).errors,[])
 }
})
test('说明的悬停跨区、键盘关闭与触屏切换实际事件逻辑',async()=>{
 const vm=await import('node:vm'),require=createRequire(new URL('../../web/package.json',import.meta.url)),vue=require('vue')
 const script=read('components/HelpTooltip.vue').split('<script setup>')[1].split('</script>')[0].replace(/^import .*\n/gm,'')
 const listeners=new Set(),window={addEventListener:n=>listeners.add(n),removeEventListener:n=>listeners.delete(n)}
 const context=vm.createContext({...vue,useId:()=> 'test',onUnmounted:()=>{},onDeactivated:()=>{},defineProps:()=>{},tooltipPosition,window,document:window,innerWidth:800,innerHeight:600,setTimeout,clearTimeout})
 vm.runInContext(script+'\nglobalThis.t={show,leave,keepOpen,keydown,activate,open,close}',context)
 const t=context.t
 await t.show();assert.equal(t.open.value,true)
 t.leave();t.keepOpen();await new Promise(r=>setTimeout(r,150));assert.equal(t.open.value,true)
 t.keydown({key:'Escape'});assert.equal(t.open.value,false);assert.equal(listeners.size,0)
 t.activate({pointerType:'touch'});await vue.nextTick();assert.equal(t.open.value,true)
 t.activate({pointerType:'touch'});assert.equal(t.open.value,false)
 await t.show();t.leave();await new Promise(r=>setTimeout(r,150));assert.equal(t.open.value,false)
})

test('跨视频的临时旧页签尚未渲染时，不把旧 scrollY 记入新视频',()=>{
 const m=createDetailScrollMemory();const a=m.begin('old','analysis',{y:0});m.settled(a)
 m.begin('new','analysis',{y:900})
 const b=m.begin('new','quick',{y:900});assert.equal(m.target(b).y,0);m.settled(b)
 const c=m.begin('new','analysis',{y:700});assert.equal(m.target(c).y,0)
})

test('阅读规则只保留一份并局限纯正文，视觉组件保留自身样式',()=>{
 const v=read('views/VideoDetailView.vue')
 assert.equal((v.match(/desktop-reading-prose:/g)||[]).length,1)
 assert.equal((v.match(/\.detail-tab-item,\.material-tab-item\{display:inline-flex/g)||[]).length,1)
 const css=v.split('/* desktop-reading-prose:')[1].split('@media(max-width:767px)')[0]
 assert.doesNotMatch(css,/:deep\(h[1-6]\)|:deep\(\.analysis-body\)[,{]|\.content\{font/)
 assert.match(css,/\.markdown-wrap > \.markdown-body/)
 assert.match(css,/\.analysis-body > \.markdown-body/)
 assert.match(css,/\.ts-unit-body\) > :is\(p, ul, ol\)/)
})
test('解读类型说明只在下拉标题，三个触发按钮没有内嵌问号',()=>{
 const s=read('components/library/DesktopLibraryFilters.vue')
 const trigger=s.slice(s.indexOf('class="trigger-group"'),s.indexOf('class="filter-popover'))
 assert.doesNotMatch(trigger,/<HelpTooltip/)
 assert.match(s,/<span class="filter-title">解读类型 <HelpTooltip label="解读类型说明"/)
 assert.doesNotMatch(s,/filter-concept-help/)
})
test('动画制作入口只链接两份规范，永久红线和skill镜像同步',()=>{
 const base=new URL('../../',import.meta.url)
 const a=fs.readFileSync(new URL('docs/kimi-v2-migration-brief.md',base),'utf8')
 const b=fs.readFileSync(new URL('.agents/skills/component-motion/references/kimi-v2-migration-brief.md',base),'utf8')
 assert.equal(a,b)
 for(const name of ['01-form-and-admission-rules.md','02-scene-and-runtime-rules.md']){
  assert.ok(a.includes(`(motion-agent/${name})`))
  assert.equal(fs.readFileSync(new URL(`docs/motion-agent/${name}`,base),'utf8'),fs.readFileSync(new URL(`.agents/skills/component-motion/references/motion-agent/${name}`,base),'utf8'))
 }
 assert.ok(!a.includes('## 最终填表字段'))
 const runtime=fs.readFileSync(new URL('docs/motion-agent/02-scene-and-runtime-rules.md',base),'utf8')
 for(const text of ["'graphic' | 'text' | 'fill'","dataset['base-fill']",'ctx.host','resize/prepareFrame','一套 1:1 正方形舞台','node.name','node.localName','node.tagName'])assert.ok(runtime.includes(text))
})
