import { withSettings } from './fixtures/extension-scripts.mjs'
import vm from 'node:vm'
import {readFileSync,writeFileSync} from 'node:fs'
import {createRequire} from 'node:module'
import path from 'node:path'
import {fileURLToPath} from 'node:url'
const repo=fileURLToPath(new URL('../../',import.meta.url))
const source=readFileSync(process.env.BLIH_DEFAULT_SOURCE||new URL('../../extension/content.js',import.meta.url),'utf8')
const css=readFileSync(process.env.BLIH_DEFAULT_CSS||new URL('../../extension/content.css',import.meta.url),'utf8')
const renderer=readFileSync(new URL('../../extension/reading-renderer.js',import.meta.url),'utf8')
import { analyzedDetails as fixtures, longAnalysisDetail } from './fixtures/reading-details.mjs'
const checks=[];const check=(pass,label)=>checks.push({label,pass:!!pass})
const tick=()=>new Promise(r=>setTimeout(r,0));const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return {promise,resolve}}
const base=fixtures['266'], first=base.analyses[0]
function make(project=structuredClone(base),opts={}){
 const out=[],states=[],calls=[],rendered=[],storage={};let fetcher=async()=>({ok:true,data:project})
 const bv=project?.video?.bvid||base.video.bvid;const location={pathname:'/video/'+bv,href:'https://www.bilibili.com/video/'+bv}
 const c=vm.createContext({console,URL,TextEncoder,TextDecoder,setTimeout,clearTimeout,location,document:{readyState:'loading',addEventListener(){},querySelector(){return null}},window:{addEventListener(){},setTimeout,clearTimeout},chrome:{storage:{local:{async get(d){if(opts.storageError)throw Error('storage unavailable');return {...d,...storage}},async remove(){}},onChanged:{addListener(){}}},runtime:{async sendMessage(m){calls.push(m);if(m.type!=='SERVER_FETCH'||m.method!=='GET')throw Error('非只读请求');if(/prompt-results|user-analyses/.test(m.url))return {ok:true,data:{items:[{...first,content_markdown:'OTHER_PRIVATE_ONLY'}]}};return fetcher(m)}}}})
 vm.runInContext(renderer,c);vm.runInContext(withSettings(source),c);Object.assign(c,{out,states,rendered})
 vm.runInContext(`panel={classList:{contains:()=>false,remove(){}},querySelector:()=>null};setBodyHtml=(html,error,token)=>{if(token!=null&&token!==panelRenderToken)return false;out.push({html,error});return true};setBody=(t,e,k)=>setBodyHtml(t,e,k);setReadingState=(text,kind)=>states.push({text,kind});refreshPanelAuthState=async()=>{};renderReadingNavigation=()=>{};const originalRender=BlihReading.renderAnalysis;BlihReading.renderAnalysis=async(item)=>{rendered.push(item);return originalRender(item)};`,c)
 return {c,out,states,calls,rendered,storage,location,run:s=>vm.runInContext(s,c),setFetch:f=>fetcher=f,start:()=>vm.runInContext('activePanelTab="analysis";panelRenderToken=1;renderAnalysisTab(1)',c)}
}
for(const count of [0,1,3])for(const connected of [false,true]){
 const p=structuredClone(base);p.analyses=Array.from({length:count},(_,i)=>({...first,id:[45,99,1][i],content_markdown:`OFFICIAL_POSITION_${i}`}));p.analysis={...first,content_markdown:'DO_NOT_USE_SINGLE_FALLBACK'}
 const e=make(p);if(connected)Object.assign(e.storage,{serverAuthorizationKind:'extension',serverToken:'vm-only',serverTokenExpiresAt:Date.now()+1e6});await e.start()
 check(!e.calls.some(m=>/prompt-results|user-analyses/.test(m.url)),`${count}/${connected}其它版本列表零请求`)
 if(count){check(e.rendered.length===1&&e.rendered[0].id===45,`${count}/${connected}原API首项不重排`);check(e.out.at(-1)?.html.includes('OFFICIAL_POSITION_0')&&!e.out.at(-1)?.html.includes('OFFICIAL_POSITION_1'),`${count}/${connected}仅首项正文`)}else{check(e.rendered.length===0&&e.states.at(-1)?.kind==='empty',`${count}/${connected}0站内不取个人社区或单项历史`);check(!e.out.at(-1)?.html.includes('OTHER_PRIVATE_ONLY'),`${count}/${connected}0站内不泄漏其它正文`)}
}
for(const field of [undefined,null]){const p=structuredClone(base);p.analyses=field;p.analysis={...first,content_markdown:'LEGACY_SINGLE'};const e=make(p);await e.start();check(e.out.at(-1)?.html.includes('LEGACY_SINGLE'),'非数组沿原单项兼容')}
const store=make(base,{storageError:true});await store.start();check(store.states.at(-1)?.kind==='success'&&store.rendered.length===1,'默认正文不依赖本机身份读取成功')
for(const id of ['266','273','66']){const e=make(fixtures[id]);await e.start();const item=fixtures[id].analyses[0];check(e.rendered.length===1&&JSON.stringify(e.rendered[0])===JSON.stringify(item),`${id}完整结构字段原样交实际renderer`);check(e.out.at(-1)?.html.includes('blih-reading-content')&&!e.out.at(-1)?.html.includes('完整原文对照'),`${id}组件与完整原文可达`);check(!e.out.at(-1)?.html.includes('blih-reader-meta'), `${id}不渲染管理员与模型元信息`)}
const publicEnv=make(longAnalysisDetail,{storageError:true});await publicEnv.start();check(publicEnv.rendered[0]?.id===104,'匿名读取长文样件仍使用原默认项');check(longAnalysisDetail.analyses[0].content_markdown.length>=5237,'模拟长文保留五千字以上场景');check(publicEnv.out.at(-1)?.html.includes('blih-reading-content') && !publicEnv.out.at(-1)?.html.includes('完整原文对照')&&publicEnv.states.at(-1)?.kind==='success','五千字以上的模拟原文可读且不受身份读取失败影响');check(publicEnv.calls.length===1&&!publicEnv.calls.some(x=>/prompt-results|user-analyses/.test(x.url)),'本轮公开默认仅一次详情请求')
const plain=structuredClone(base);plain.analyses=[{id:1,content_markdown:'# 原章节\n\n普通正文 **完整保存**',video_type:'类型<&>',created_by_display:'作者<&>',model_name:'模型<&>'}];const pe=make(plain);await pe.start();check(pe.out.at(-1)?.html.includes('原章节')&&pe.out.at(-1)?.html.includes('完整保存'),'仅Markdown章节正文仍可达');check(!pe.out.at(-1)?.html.includes('作者<&>')&&!pe.out.at(-1)?.html.includes('作者&lt;&amp;&gt;'),'署名类型模型元信息不渲染')
const json=structuredClone(base);json.analyses=[{id:1,content_markdown:'',content_json:'{"主题":"SAVED_STRUCT_ONLY"}'}];const je=make(json);await je.start();check(je.out.at(-1)?.html.includes('SAVED_STRUCT_ONLY'),'无MD未知保存结构完整fallback')
const empty=structuredClone(base);empty.analyses=[{id:1,content_markdown:'',content_json:{}}];const ee=make(empty);await ee.start();check(ee.out.at(-1)?.html.includes('暂无专题解读正文'),'已保存空正文renderer空态')
for(const status of [401,403,404,500]){const e=make();e.setFetch(async()=>({ok:false,status,error:'vm server error'}));await e.start();check(e.states.at(-1)?.kind===(status===404?'empty':'error'),`${status}错误与保守不可见空态区分`);check(e.rendered.length===0,`${status}不替换别的结果`)}
for(const [p,label,text] of [[fixtures['289'],'nonknowledge','非知识类'],[{video:base.video,analyses:[],merge_guidance:{merge_required:true}},'unformal','待合并/转正'],[{video:base.video,analyses:[],transcript:null},'missing','没有可用于分析的字幕']]){const e=make(p);await e.start();check(e.out.at(-1)?.html.includes(text)&&e.rendered.length===0,label+'保原受限引导')}
for(const change of ['BV','P','identity','tab']){
 const e=make(),d=deferred();e.setFetch(()=>d.promise);const work=e.start();await tick()
 if(change==='BV'){e.location.pathname='/video/BV1dD3C67EvA';e.location.href='https://www.bilibili.com/video/BV1dD3C67EvA';e.run('++panelRenderToken')}
 if(change==='P'){e.location.href+='?p=2';e.run('++panelRenderToken')}
 if(change==='identity')e.run('panel=null;refreshReaderIdentity({serverToken:{oldValue:"A",newValue:"B"}},"local")')
 if(change==='tab')e.run('activePanelTab="model";++panelRenderToken')
 d.resolve({ok:true,data:base});await work;check(e.rendered.length===0&&e.out.length===0,change+'迟到详情不回写')
}
for(const change of ['identity','tab']){const e=make(),d=deferred();e.c.html=d.promise;e.run('BlihReading.renderAnalysis=()=>html');const work=e.start();await tick();if(change==='identity')e.run('panel=null;refreshReaderIdentity({serverToken:{oldValue:"A"}},"local")');else e.run('activePanelTab="model";++panelRenderToken');d.resolve('LATE_COMPONENT_HTML');await work;check(!e.out.some(x=>x.html.includes('LATE_COMPONENT_HTML')),change+'迟到组件不回写')}
{
 const e = make(), lateP1 = deferred()
 e.c.pendingHtml = lateP1.promise
 const observers = {}
 e.c.MutationObserver = class { constructor(callback) { observers.mutation = callback } observe() {} }
 e.c.document.getElementById = () => null
 e.c.window.addEventListener = (event, callback) => { observers[event] = callback }
 e.setFetch(async message => {
   const page = Number(new URL(message.url).searchParams.get('p'))
   return { ok: true, data: { ...base, video: { ...base.video, page_number: page }, analyses: [{ id: page, content_markdown: 'CURRENT_P' + page }] } }
 })
 e.run('panel.remove=()=>{};const fakePanel=panel;createPanel=()=>{panel=fakePanel};hideHoverCard=()=>{};initializePanelReading=async()=>{};BlihReading.renderAnalysis=async item=>item.id===1?pendingHtml:item.content_markdown;watchUrlChange()')
 const p1 = e.start()
 await tick()
 e.location.href += '?p=2'
 observers.mutation()
 await e.run('switchPanelTab("analysis")')
 lateP1.resolve('LATE_P1_HTML')
 await p1
 check(e.out.some(x => x.html.includes('CURRENT_P2')) && !e.out.some(x => x.html.includes('LATE_P1_HTML')), '实际 SPA 换 P2 后旧 P1 排版不回写')
 e.location.href = e.location.href.split('?')[0]
 observers.popstate()
 e.run('BlihReading.renderAnalysis=async item=>item.content_markdown')
 await e.run('switchPanelTab("analysis")')
 check(e.out.at(-1)?.html.includes('CURRENT_P1'), '实际 popstate 回到 P1 恢复 P1 阅读')
 check(e.calls.map(m => new URL(m.url).searchParams.get('p')).join(',') === '1,2,1', '实际 SPA 逐 P 请求且回退状态重新读取')
}
const fresh=make(),old=deferred();fresh.c.pending=old.promise;fresh.run('loadProjectDetailForPanel=()=>pending');const work=fresh.start();await tick();fresh.c.next={analyses:[{id:2,content_markdown:'NEW_DEFAULT_ONLY'}]};await fresh.run('loadProjectDetailForPanel=async()=>next;panelRenderToken=2;renderAnalysisTab(2)');old.resolve({analyses:[{id:1,content_markdown:'OLD_DEFAULT_ONLY'}]});await work;check(fresh.out.length===1&&fresh.out[0].html.includes('NEW_DEFAULT_ONLY'),'新默认先到旧默认不得覆盖')
// 五个一级入口直接路由，二级事件/DOM全部移除。
check(!source.includes('blih-reader-subtabs') && !source.includes('activeFormalSubTab'), '二级导航状态与DOM已移除')
const nav=make();nav.c.buttons=['official','transcript','model','analysis','motion'].map(primary=>({dataset:{primary},classList:{toggle(name,on){this.on=on}},setAttribute(name,value){this[name]=value}}));
nav.run('panel={classList:{contains:()=>false},querySelectorAll:()=>buttons,querySelector:()=>null}')
const fn=source.slice(source.indexOf('function renderReadingNavigation()'),source.indexOf('function refreshReadingDirectory()'));nav.run(fn)
for(const tab of ['official','transcript','model','analysis','motion']){nav.run(`activePanelTab="${tab}";renderReadingNavigation()`);check(nav.c.buttons.filter(b=>b['aria-selected']==='true').map(b=>b.dataset.primary).join()===tab, '当前一级页签独立选中:'+tab)}
check(!/activeAnalysisGroup|selectedAnalysisKey|visibleAnalysisVersions|renderSelectedAnalysis|blih-analysis-version|analysisVersionFailures/.test(source),'专题版本状态事件选择器全部移除')
const result={total:checks.length,checks,failed:checks.filter(x=>!x.pass),browser:false,network:'完整 content VM、实际 renderer 和模拟响应，无网络'};if(process.env.BLIH_DEFAULT_PROOF)writeFileSync(process.env.BLIH_DEFAULT_PROOF,JSON.stringify(result,null,2));console.log(JSON.stringify({total:result.total,failed:result.failed,browser:false}));if(result.failed.length)process.exitCode=1
