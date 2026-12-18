import { withSettings } from './fixtures/extension-scripts.mjs'
import assert from 'node:assert/strict'
import vm from 'node:vm'
import {readFileSync} from 'node:fs'
const source=readFileSync(new URL('../../extension/content.js',import.meta.url),'utf8')
const renderer=readFileSync(new URL('../../extension/reading-renderer.js',import.meta.url),'utf8')
import { unclassifiedDetail as pi, analyzedDetails as prior } from './fixtures/reading-details.mjs'
let n=0
function check(v,label){assert.ok(v,label);n++}
function make(project=pi,logged=false){
 const out=[],states=[],requests=[];const doc={readyState:'loading',addEventListener(){},querySelector(){return null}}
 const c=vm.createContext({console,URL,TextEncoder,TextDecoder,setTimeout,clearTimeout,document:doc,window:{addEventListener(){},setTimeout,clearTimeout},location:{pathname:'/video/'+(project?.video?.bvid||pi.video.bvid),href:'https://www.bilibili.com/video/'+(project?.video?.bvid||pi.video.bvid)},chrome:{storage:{local:{async get(x){return {...x,serverAuthorizationKind:logged?'extension':'',serverToken:logged?'local-test-token':'',serverTokenExpiresAt:logged?Date.now()+1e6:0}},async remove(){}}},runtime:{async sendMessage(m){requests.push(m);if(m.method&&m.method!=='GET')throw Error('forbidden real write');if(m.url.includes('/by-bvid/'))return {ok:true,data:project};if(m.url.endsWith('/prompt-results'))return {ok:true,data:[]};if(m.url.endsWith('/user-analyses'))return {ok:true,data:{items:[]}};throw Error(m.url)}}}})
 vm.runInContext(renderer,c);vm.runInContext(withSettings(source),c);c.out=out;c.states=states;c.projectFixture=project
 vm.runInContext(`panel={querySelector:()=>null,classList:{contains:()=>false,remove(){}}};setBodyHtml=(html,error,token)=>{if(token!==undefined&&token!==panelRenderToken)return false;out.push({html,error});return true};setBody=(text,error,token)=>setBodyHtml(text,error,token);setReadingState=(text,kind)=>states.push({text,kind});refreshPanelAuthState=async()=>{};renderReadingNavigation=()=>{};tabStates={};setTabReady=(key,ready,title)=>tabStates[key]={ready,title};`,c)
 return {c,out,states,requests,run:s=>vm.runInContext(s,c)}
}
const env=make()
const cases=['','没有时间的2026年正文','前言 00:00 零秒','前言00:01 一行01:41下一行02:24末尾','1:02:03 三段，1:02:03重复尾文','00:01 <img src=x onerror=alert(1)> & 文','00:01\n长文\n续行 00:01 重复时间','2026年 12.34 1:99 1:99:00 https://x/a?t=01:23 www.x/02:12 2026:10 99:99']
for(const text of cases){env.c.value=text;const p=env.run('splitTimedMaterial(value)');check(p.prefix+p.rows.map(r=>r.label+r.text).join('')===text,'机械拆分不丢字:'+text.slice(0,15));check(p.original===text,'原件保持')}
check(env.run('splitTimedMaterial("1:02:03 00:00").rows.map(r=>r.seconds).join()')==='3723,0','小时及零秒')
check(env.run('splitTimedMaterial('+JSON.stringify(cases.at(-1))+').rows.length')===0,'非时间/URL/非法时间不拆')
const screenshot='模拟前言00:01 第一段01:41 第二段02:24 第三段05:05 第四段10:01 第五段10:01 第六段12:36 第七段13:14 第八段20:01 第九段20:01 第十段21:32 第十一段24:30 尾文'
env.c.flat=screenshot;const p=env.run('splitTimedMaterial(flat)');check(p.rows.length===12,'用户时间序列平文复现12条含重复');check(p.prefix+p.rows.map(r=>r.label+r.text).join('')===screenshot,'截图文本结构复现保全部前言尾文')
const html=env.run('knownProject=null;renderMaterialConclusion({summary:flat,outline:[],source:"bilibili"})')
check((html.match(/class="blih-material-time-row"/g)||[]).length===12,'无outline显示每时间一行')
check(html.includes('<details class="blih-original-summary"><summary>查看原始摘要全文') && html.includes('按原文时间分行'),'无结构原始摘要收起，展开后保留机械时间行')
env.c.flat=cases[5];const safe=env.run('renderTimedMaterial(flat)');check(safe.includes('&lt;img')&&!safe.includes('<img'),'平文安全转义')
const real=env.run('knownProject=projectFixture;renderMaterialConclusion({summary:"fallback"})');check((real.match(/data-seek=/g)||[]).length===12,'真实outline12时间不丢');check(!real.includes('按原文时间分行'),'真实outline优先不靠平文再造');check((real.match(/data-seek="601"/g)||[]).length===2&&(real.match(/data-seek="1201"/g)||[]).length===2,'真实重复10:01及20:01保留')
for(const kind of ['model','analysis'])for(const logged of [false,true]){
 const e=make(pi,logged);await e.run(`activePanelTab="${kind}";panelRenderToken=1;${kind==='model'?'renderModelSummaryTab(1)':'renderAnalysisTab(1)'}`)
 check(e.out.at(-1).html.includes('资料已收录')&&e.out.at(-1).html.includes('待分析'),'真实双缺分别待分析')
 check(e.out.at(-1).html.includes('资格尚待判定'),'未分类不冒充可分析')
 check(logged ? e.out.at(-1).html.includes('data-reading-guide="analysis"') : e.run('needsAccount'),'身份引导独立')
 check(!e.requests.some(r=>r.method&&r.method!=='GET'),'缺结果无写无模型')
}
for(const [p,state] of [[null,'unavailable'],[{video:{},classification:{knowledge_status:'non_knowledge'}},'restricted'],[{video:{},merge_guidance:{merge_required:true}},'merge'],[{video:{},transcript:null},'missing-material']]){
 env.c.subject=p;for(const kind of ['model','analysis']){const g=env.run(`missingReadingGuide(subject,"${kind}",false)`);check(g.state===state,'状态独立:'+state);if(state!=='unavailable')check(!g.actions.includes('collect')&&!g.actions.includes('analysis')&&!g.actions.includes('login'),'受限不装可分析:'+state)}
}
for(const id of ['266','273','66']){
 const e=make(prior[id]);await e.run('activePanelTab="analysis";panelRenderToken=1;renderAnalysisTab(1)');check(e.out.at(-1).html.includes('blih-reading-content')&&!e.out.at(-1).html.includes('data-reading-guide'),'匿名已有解读不被CTA挡住'+id)
 await e.run('activePanelTab="model";activeFormalSubTab="full";panelRenderToken=2;renderModelSummaryTab(2)');check(e.out.at(-1).html.includes('保存MD')&&!e.out.at(-1).html.includes('data-reading-guide'),'匿名已有全文不被CTA挡住'+id)
}
for(const keep of ['formal_summary','analyses']){
 const subject=structuredClone(pi);subject[keep]=prior['266'][keep];const e=make(subject);const missing=keep==='formal_summary'?'analysis':'model';await e.run(`activePanelTab="${missing}";panelRenderToken=1;${missing==='model'?'renderModelSummaryTab(1)':'renderAnalysisTab(1)'}`);check(e.out.at(-1).html.includes('待分析') && !e.out.at(-1).html.includes('可一并申请'),'另一项可用时只提示当前缺项')
}
for(const tab of ['model','analysis'])for(const status of [404,500]){
 const e=make();e.c.code=status;e.run('loadProjectDetailForPanel=async()=>{let e=new Error("failure");e.status=code;throw e}');await e.run(`activePanelTab="${tab}";panelRenderToken=1;${tab==='model'?'renderModelSummaryTab(1)':'renderAnalysisTab(1)'}`);check(e.states.at(-1).kind===(status===404?'empty':'error'),'404/500区分');check((e.out.at(-1).html.includes('data-reading-guide'))===(status===404),'失败不显示收录分析CTA')
}
// 收录转移仅替身，不触生产。实际guard仍由原安全测试覆盖。
const transfer=make(null);transfer.c.statusNode={textContent:'',dataset:{}};transfer.c.collectButton={dataset:{}};transfer.c.collectNotice={getClientRects:()=>[{}]};transfer.run('collectionServerFact={...collectionIdentity(),state:"absent",project:null};panel.querySelector=selector=>selector==="#blih-save-all"?collectButton:selector==="#blih-inline-consent"?collectNotice:selector===".blih-context-bar"?null:statusNode;saveAllToServer=async()=>{projectFixture='+JSON.stringify(pi)+'};loadProjectDetailForPanel=async()=>projectFixture;');await transfer.run('collectCurrentVideo({isTrusted:true,currentTarget:collectButton})');check(transfer.c.tabStates.transcript.ready,'替身收录后及时刷新');check(!transfer.c.tabStates.model.ready && !transfer.c.tabStates.analysis.ready,'资料转移不伪造梳理/解读完成')
// 旧状态读取晚于收录后的新读取返回，不能反压最新状态。
const statusRace=make(pi);statusRace.c.statusNode={textContent:'',dataset:{}};let finishOld;
statusRace.c.oldStatus=new Promise(resolve=>finishOld=resolve);statusRace.run('panel.querySelector=s=>s===".blih-context-bar"?null:statusNode;loadProjectDetailForPanel=()=>oldStatus');const old=statusRace.run('checkSavedStatus()');
statusRace.run('loadProjectDetailForPanel=async()=>projectFixture');await statusRace.run('checkSavedStatus()');finishOld({video:pi.video,transcript:null});await old;
check(statusRace.c.tabStates.transcript.ready,'旧状态响应不能覆盖收录后新状态')
const guideRace=make(pi);let releaseIdentity;guideRace.c.pendingIdentity=new Promise(resolve=>releaseIdentity=resolve);guideRace.run('getStoredModelState=()=>pendingIdentity;activePanelTab="analysis";panelRenderToken=1');const guideWork=guideRace.run('renderMissingReading(projectFixture,"analysis",1)');guideRace.run('activePanelTab="model";panelRenderToken=2');releaseIdentity({});await guideWork;check(guideRace.out.length===0,'缺结果引导等身份时切签旧内容不覆盖')
check(!source.includes('点击展开或收起完整标题')&&!source.includes('<details class="blih-full-title"'),'标题不再点击展开')
console.log('插件0.1.43修订：'+n+'项检查通过（模拟响应与结构例；非Chrome）')

for (const [tab,stage] of [['model','formal_summary'],['analysis','analysis']]) {
 const project=structuredClone(pi)
 project.safety_refusals={ [stage]:{status:'pending'} }
 const e=make(project)
 await e.run(`activePanelTab="${tab}";panelRenderToken=1;${tab==='model'?'renderModelSummaryTab(1)':'renderAnalysisTab(1)'}`)
 assert.match(e.out.at(-1).html,/该环节触发模型安全限制/)
 assert.doesNotMatch(e.out.at(-1).html,/去网页查看分析入口/)
 project.safety_refusals={}
 project.classification={knowledge_status:'non_knowledge'}
 const limited=make(project)
 await limited.run(`activePanelTab="${tab}";panelRenderToken=1;${tab==='model'?'renderModelSummaryTab(1)':'renderAnalysisTab(1)'}`)
 assert.match(limited.out.at(-1).html,/模型判定不代表视频本身无价值/)
}
