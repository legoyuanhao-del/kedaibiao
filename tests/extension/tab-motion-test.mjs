import { withSettings } from './fixtures/extension-scripts.mjs'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import vm from 'node:vm'
import { webcrypto, createHash } from 'node:crypto'
const source = readFileSync(new URL('../../extension/content.js', import.meta.url), 'utf8')
const renderer = readFileSync(new URL('../../extension/reading-renderer.js', import.meta.url), 'utf8')
const css = readFileSync(new URL('../../extension/content.css', import.meta.url), 'utf8')
const sha = s => createHash('sha256').update(s).digest('hex')
const component = {component_id:'c1',type:'flow',title:'核心路径'}
const canonical = JSON.stringify(component,Object.keys(component).sort())
const project = {video:{id:2,bvid:'BV1A12345678',page_number:2},classification:{knowledge_status:'knowledge'},analyses:[{id:22,content_markdown:'当前专题',content_json:{structure:{status:'completed',components:[component]}}}]}
let item = {artifactId:'12345678-1234-1234-1234-123456789abc',transport:'isolated',analysisId:22,articleSha256:sha('当前专题'),title:'<img src=x onerror=alert(1)>动画',components:[{componentId:'c1',sha256:sha(canonical)}],playerPath:'/api/motion-player/12345678-1234-1234-1234-123456789abc',packageSha256:'f'.repeat(64),presentation:null}
const frameworks=JSON.parse(readFileSync(new URL('../../server/app/services/motion_content_framework_v2.json',import.meta.url)))
const canonicalize=v=>v&&typeof v==='object'?Array.isArray(v)?v.map(canonicalize):Object.fromEntries(Object.keys(v).sort().map(k=>[k,canonicalize(v[k])])):v
item={...item,contentForm:{schema:'motion-content-form/v1',framework:'motion-picture-form/v2',frameworkSha256:sha(JSON.stringify(canonicalize(frameworks))),slotsPath:'assets/content-slots.json',slotsSha256:'a'.repeat(64)},presentation:{schema:'motion-presentation/v1',title:'当前动画',binding:{analysisId:item.analysisId,articleSha256:item.articleSha256,components:item.components},capabilities:{inspect:true,theme:true,accent:false},steps:[{id:'s1',title:'第一步',text:'内容',sourceQuote:'',fieldPaths:['x'],start:0,boundaryEnd:2,motionEnd:1,timeSource:'authored'}]}}
const isolated=vm.createContext({crypto:webcrypto,TextEncoder,console});vm.runInContext(renderer,isolated);const api=isolated.BlihReading
assert.equal((await api.playableMotionCards(project,[item],[])).length,1)
for(const bad of [{analysisId:21},{articleSha256:'e'.repeat(64)},{components:[{componentId:'c1',sha256:'e'.repeat(64)}]},{playerPath:'https://evil.test/'},{presentation:{}},{packageSha256:'bad'}]) assert.equal((await api.playableMotionCards(project,[{...item,...bad}],[])).length,0)
assert.equal((await api.playableMotionCards(project,[{...item,contentForm:{}}],[])).length,0)
assert.equal((await api.playableMotionCards(project,[{...item,contentForm:{...item.contentForm,framework:'motion-picture-form/v1'}}],[])).length,0)
const staticItem={...item,videoId:2,status:'published',playerPath:'/component-motion/player.html?article=2&embed=1'}
assert.equal((await api.playableMotionCards(project,[],[staticItem])).length,0)
assert.equal((await api.playableMotionCards(project,[item],[{...staticItem,title:'已被替代的静态旧件'}])).length,1,'当前上传成品优先，不重复列出旧静态件')
assert.equal((await api.playableMotionCards(project,[],[{...staticItem,videoId:1}])).length,0)
assert.equal((await api.playableMotionCards({...project,classification:{knowledge_status:'non_knowledge'}},[item],[staticItem])).length,0)
function environment({dynamic=[item],fixed=[],status=200,detail=project,availability='ready',noMotionField=false}={}) {
 const out=[],calls=[],tabs=Object.fromEntries(['official','transcript','model','analysis','motion'].map(key=>[key,{classList:{toggle(k,v){this[k]=v}},setAttribute(k,v){this[k]=v}}]))
 const c=vm.createContext({URL,console,TextEncoder,crypto:webcrypto,setTimeout,clearTimeout,location:{pathname:'/video/BV1A12345678',href:'https://www.bilibili.com/video/BV1A12345678?p=2'},document:{readyState:'loading',addEventListener(){},querySelector(){return null}},window:{addEventListener(){},setTimeout,clearTimeout},chrome:{storage:{local:{async get(defaults){return defaults}}},runtime:{async sendMessage(m){calls.push(m);assert.equal(m.type,'SERVER_FETCH');assert.ok(!m.method||m.method==='GET');if(m.url.includes('/by-bvid/'))return status!==200?{ok:false,status,error:'fixture only'}:{ok:true,data:{...detail,...(noMotionField?{}:{motion_status:{schema:'extension-motion-status/v2',availability,dynamic,fixed}})}};throw Error('不得额外访问插件无权读取的动画接口')}}}})
 vm.runInContext(renderer,c);vm.runInContext(withSettings(source),c);c.tabs=tabs;c.out=out
 vm.runInContext('panel={querySelector:s=>tabs[s.match(/data-primary="(.*?)"/)?.[1]]||null,classList:{contains:()=>false}};setBodyHtml=(html,error,token)=>{out.push({html,error,token});return true};setReadingState=()=>{};activePanelTab="motion";panelRenderToken=1',c)
 return {c,out,calls,tabs,run:s=>vm.runInContext(s,c)}
}
const e=environment();await e.run('renderMotionTab(1)');assert.equal(e.calls.length,1);assert.ok(e.calls[0].url.endsWith('/detail?p=2&include_motion=true'));assert.ok(e.out[0].html.includes('/video/BV1A12345678?p=2&amp;tab=motion'));assert.ok(!e.out[0].html.includes('<img'));assert.ok(e.tabs.motion.classList['is-ready']);await e.run('checkSavedStatus()');assert.equal(e.calls.length,1,'状态勾和卡片共用已授权详情，0额外列表请求')
assert.doesNotMatch(e.out[0].html, /blih-motion-options|<select/i, '单部动画不占用切换栏')
{
  const multi = environment()
  const mounted = []
  const buttons = [0, 1].map(index => ({
    dataset: { motionIndex: String(index) }, pressed: String(index === 0),
    closest() { return this }, getAttribute() { return this.pressed },
    setAttribute(key, value) { assert.equal(key, 'aria-pressed'); this.pressed = value },
  }))
  const group = { children: buttons, addEventListener(type, handler) { assert.equal(type,'click'); this.click = handler } }
  Object.assign(multi.c, { group, mount: (slot, server, item) => mounted.push(item.title) })
  multi.run(`loadPanelMotions=async()=>[{title:"第一部"},{title:"<第二部>"}];
    const find=panel.querySelector; panel.querySelector=s=>s===".blih-motion-options"?group:find(s);
    motionEmbed={mount,destroy(){}};`)
  await multi.run('renderMotionTab(1)')
  assert.doesNotMatch(multi.out[0].html,/<select|<第二部>/i)
  assert.match(multi.out[0].html,/role="group" aria-label="选择重点动画"/)
  assert.match(multi.out[0].html,/&lt;第二部&gt;/)
  group.click({target:buttons[1], currentTarget:group})
  group.click({target:buttons[1], currentTarget:group})
  assert.deepEqual(mounted,['第一部','<第二部>'])
  assert.deepEqual(buttons.map(b=>b.pressed),['false','true'])
}
for(const scenario of [{dynamic:[]},{status:404},{status:409},{status:500},{dynamic:[{...item,articleSha256:'e'.repeat(64)}]}]){const x=environment(scenario);await x.run('renderMotionTab(1)');assert.ok(!x.tabs.motion.classList['is-ready']);assert.ok(x.out[0].html.includes('网页查看'));assert.equal(Boolean(x.out[0].error),[409,500].includes(scenario.status))}
for (const content_json of ['{}','[]','null','{bad',{},[]]) {
 const empty=environment({detail:{...project,analyses:[{id:22,content_json}]}});
 await empty.run('checkSavedStatus()');assert.ok(!empty.tabs.analysis.classList['is-ready'],'空专题不亮勾');
}
for(const scenario of [{availability:'unavailable'},{noMotionField:true}]){const x=environment(scenario);await x.run('renderMotionTab(1)');assert.ok(!x.tabs.motion.classList['is-ready']);assert.ok(x.out[0].error)}
const wrong=environment({detail:{...project,video:{...project.video,page_number:1}}});await wrong.run('renderMotionTab(1)');assert.equal(wrong.calls.length,1,'错误P不读取别页动画');assert.ok(!wrong.tabs.motion.classList['is-ready'])
const race=environment();let release;race.c.pending=new Promise(r=>release=r);race.run('loadPanelMotions=()=>pending');const running=race.run('renderMotionTab(1)');await new Promise(r=>setTimeout(r,0));race.run('location.href="https://www.bilibili.com/video/BV1A12345678?p=3";panelRenderToken=2');release([{title:'旧P2'}]);await running;assert.equal(race.out.length,0,'迟到P2不能覆盖P3')
assert.deepEqual([...source.matchAll(/data-primary="(official|transcript|model|analysis|motion)"><span>(.*?)<\/span>/g)].map(m=>m[2]),['段落','字幕','全文梳理','专题分析','重点动画'])
assert.ok(!/blih-meta-line|blih-reader-subtabs|activeFormalSubTab|readingMeta\(|READING_IMAGE|逻辑图/.test(source))
for(const color of ['#64748b','#f1f5f9','#009bd3','#eefaff','#f59f00','#fff9eb','#ef5b8d','#fff1f6','#b45309','#fff7ed'])assert.ok(css.includes(color),color)
assert.ok(css.includes('.blih-height-adjusting { opacity:1 !important; }'))
assert.ok(!source.includes('正文高度')&&source.includes('调整插件高度'))
assert.ok(source.indexOf('class="blih-disclosure"')<source.indexOf('id="blih-auth-state"'))
assert.ok(css.includes('.blih-disclosure:hover')&&css.includes('.blih-disclosure:focus-within'))
console.log('ext0.1.53: 五签/真实来源三层匹配/旧声明/安全转义/分P竞态/只读零写检查通过')
