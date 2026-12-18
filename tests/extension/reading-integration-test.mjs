import { withSettings } from './fixtures/extension-scripts.mjs'
import assert from 'node:assert/strict'
import vm from 'node:vm'
import { readFile } from 'node:fs/promises'
import { approvedFunctions, approvedSpacePanel, fingerprint } from './fixtures/approved-content.mjs'
import { webcrypto } from 'node:crypto'
const source = await readFile(new URL('../../extension/content.js', import.meta.url), 'utf8')
const background = await readFile(new URL('../../extension/background.js', import.meta.url), 'utf8')
const renderer = await readFile(new URL('../../extension/reading-renderer.js', import.meta.url), 'utf8')
import { analyzedDetails as fixtures } from './fixtures/reading-details.mjs'
let checks = 0
function check(value, label) { assert.ok(value, label); checks++ }
function func(code, name) { const start = code.indexOf(`function ${name}(`); assert.ok(start >= 0, name); const end = code.indexOf('\n}', start); return code.slice(start, end + 2) }
for (const name of ['showUploadConsentModal','withUploadConsent','assertUploadWriteConsent','requestServerUrl','openLibraryForCreator']) check(fingerprint(func(source,name).replace('\n      error.code = response?.code;', '')) === approvedFunctions[name], `冻结函数${name}逐字不变`)
// J26 后续批准的精确分P定位已替代旧首P跳转；用实际行为锁定来源校验。
for (const scenario of ['correct-p2', 'wrong-source', 'changed-page']) {
  const opened = []; const requested = []; let page = 2
  const c = vm.createContext({ DEFAULT_SERVER:'https://example.test', getServerUrl:async()=> 'https://example.test/', getBvid:()=> 'BV1A12345678', getPageNumber:()=>page,
    getFromServer:async(path)=>{requested.push(path); if(scenario==='changed-page') page=1;return {video:{bvid:'BV1A12345678',page_number:scenario==='wrong-source'?1:2}}},
    window:{open:(...args)=>opened.push(args)} })
  vm.runInContext('async '+func(source,'openLibrary'),c)
  await vm.runInContext('openLibrary()',c)
  check(requested[0]==='/videos/by-bvid/BV1A12345678/detail?p=2', `${scenario}读取精确P2`)
  check(opened[0]?.[0]===(scenario==='correct-p2'?'https://example.test/video/BV1A12345678?tab=overview&p=2':'https://example.test'), `${scenario}只在来源一致时跳转P2`)
}
check(fingerprint(func(source,'saveAllToServer')) === approvedFunctions.saveAllToServer, '保存仅已批文案/缺字段plan和CID闸差分，原同意与POST控制流保持')
for (const name of ['fetchUserModelSummary','getLlmHostPermission','checkLlmHostPermission']) check(!background.includes(`function ${name}(`), `一期切出后台BYOK专用函数${name}`)
check(!source.includes('function openApiConfigModal(') && !source.includes('id="blih-llm"'), '一期不保留自己的AI配置入口')
check(!/LLM_VENDOR_PRESETS|BYOK_STRUCTURE_PROMPT|USER_MODEL_SUMMARY|CHECK_LLM_HOST_PERMISSION/.test(source+background), '一期包不携带BYOK生成与授权旁路')
check(!/prompt-results|user-analyses/.test(source), '插件不再读取用户自制分析端点')
check(fingerprint(source.slice(source.indexOf('function createSpacePanel()'),source.indexOf('async function getVideoData()'))) === approvedSpacePanel, 'UP/合集/收藏夹/批量读取UI域不变')
function make(project = fixtures['266'], logged = false, extra = {}) {
 const requests = [], output = [], states = []
 const context = vm.createContext({ console, URL, TextEncoder, TextDecoder, crypto:webcrypto, setTimeout, clearTimeout,
  location:{href:`https://www.bilibili.com/video/${project.video.bvid}`,pathname:`/video/${project.video.bvid}`},
  document:{readyState:'loading',addEventListener(){},querySelector(){return null}},
  window:{addEventListener(){},setTimeout,clearTimeout},
  chrome:{storage:{local:{async get(defaults){return {...defaults,serverAuthorizationKind:logged?'extension':'',serverToken:logged?'test-only-token':'',serverTokenExpiresAt:logged?Date.now()+1000000:0}},async remove(){}}},runtime:{async sendMessage(message){requests.push(message);if(message.type==='READING_IMAGE')return {ok:true,dataUrl:'data:image/png;base64,dGVzdA=='};if(message.type!=='SERVER_FETCH')throw Error('unexpected message '+message.type);if(message.method && message.method!=='GET')throw Error('写请求被测试禁止');if(message.url.includes('/by-bvid/'))return {ok:true,data:project};if(message.url.endsWith('/prompt-results'))return {ok:true,data:extra.prompt||[]};if(message.url.endsWith('/user-analyses')&&extra.mineError)return {ok:false,status:401,error:'请先登录'};if(message.url.endsWith('/user-analyses'))return {ok:true,data:{items:extra.mine||[]}};throw Error(message.url)}}}
 })
 vm.runInContext(renderer,context)
 vm.runInContext(withSettings(source),context)
 context.out = output;context.states=states
 vm.runInContext(`panel={querySelector:()=>null,classList:{contains:()=>false,remove:()=>{}}};setBodyHtml=(html,error,token)=>{if(token!==null&&token!==undefined&&token!==panelRenderToken)return false;out.push({html,error,token});return true};setBody=(text,error,token)=>setBodyHtml(text,error,token);setReadingState=(text,kind)=>states.push({text,kind});refreshPanelAuthState=async()=>{};renderReadingNavigation=()=>{};tabStates={};setTabReady=(key,ready,title)=>tabStates[key]={ready,title};`,context)
 return {context,requests,output,states,run:code=>vm.runInContext(code,context)}
}
for(const id of ['266','273','66']) {
 const env=make(fixtures[id]);await env.run('activePanelTab="analysis";panelRenderToken=1;renderAnalysisTab(1)')
 check(!env.output.at(-1).html.includes('blih-reader-meta'),`${id}不显示管理/模型元信息`)
 check(env.output.at(-1).html.includes('blih-reading-content'),`${id}关系渲染已接`)
 check(env.output.at(-1).html.includes('blih-reading-content'),`${id}完整原文可达`)
 check(!env.requests.some(r=>r.url?.endsWith('/prompt-results')),`${id}不请求社区版本列表`)
 check(!env.requests.some(r=>r.url?.endsWith('/user-analyses')),`${id}匿名不请求私有`)
 await env.run('activePanelTab="model";activeFormalSubTab="full";panelRenderToken=2;renderModelSummaryTab(2)')
 check(env.output.at(-1).html.includes('保存MD')&&env.output.at(-1).html.includes('保存HTML'),`${id}完整梳理下载`)
 check(!source.includes('READING_IMAGE'), '插件不再提供图像请求')
 env.context.conclusion={summary:'fallback'}
 const html=env.run('knownProject='+JSON.stringify(fixtures[id])+';renderMaterialConclusion(conclusion)')
 check(html.includes('<details class="blih-original-summary"><summary>查看原始摘要全文'),`${id}旧概要只放在折叠区`)
 check(html.indexOf('blih-material-chapter') < html.indexOf('查看原始摘要全文'),`${id}时间章节优先展示`)
 check(html.includes('blih-material-chapter'),`${id}结构章节`)
}
const empty=make(fixtures['289']);await empty.run('activePanelTab="analysis";panelRenderToken=1;renderAnalysisTab(1)')
check(empty.output.at(-1).html.includes('非知识类'), '真实非知识受限态')
check(empty.requests.length===1,'非知识不继续额外版本请求')
const example=structuredClone(fixtures['266'].analyses[0]);example.id=999
for (const count of [0,1,3]) {
 const project=structuredClone(fixtures['266']);project.analyses=Array.from({length:count},(_,i)=>({...example,id:100+i,content_markdown:`DEFAULT_${i}`}));
 const env=make(project,true,{mine:[example],prompt:[{...example,view_kind:'private'}]});await env.run('activePanelTab="analysis";panelRenderToken=1;renderAnalysisTab(1)');
 check(!env.requests.some(r=>/prompt-results|user-analyses/.test(r.url||'')),`站内${count}项不请求其它版本`);
 if(count)check(env.output.at(-1).html.includes('DEFAULT_0')&&!env.output.at(-1).html.includes('DEFAULT_1'),`站内${count}项沿原首项`);
 else check(env.states.at(-1).kind==='empty','没有站内结果不改用个人或社区');
}
const race=make();let release;race.context.waitDetail=new Promise(r=>release=r);race.run('loadProjectDetailForPanel=()=>waitDetail;activePanelTab="analysis";panelRenderToken=1');const work=race.run('renderAnalysisTab(1)');race.run('activePanelTab="model";panelRenderToken=2');release(fixtures['266']);await work;check(race.output.length===0,'退出后旧详情响应不覆盖当前签')
const versionRace=make();let oldResolve;versionRace.context.oldWork=new Promise(r=>oldResolve=r);versionRace.context.newItem=example;versionRace.run('activePanelTab="analysis";panelRenderToken=1;loadProjectDetailForPanel=async()=>({analyses:[{}]});BlihReading.renderAnalysis=item=>item===newItem?Promise.resolve("new-content"):oldWork');const first=versionRace.run('renderAnalysisTab(1)');await new Promise(r=>setTimeout(r,0));await versionRace.run('loadProjectDetailForPanel=async()=>({analyses:[newItem]});panelRenderToken=2;renderAnalysisTab(2)');oldResolve('old-content');await first;check(versionRace.output.length===1&&versionRace.output[0].html.includes('new-content'),'重读默认结果后旧组件不能覆盖新正文')
const bad=make();bad.run('loadProjectDetailForPanel=async()=>{throw new Error("offline")};activePanelTab="analysis";panelRenderToken=1');await bad.run('renderAnalysisTab(1)');check(bad.states.at(-1).kind==='error','网络失败不是无内容')
for (const status of [404,500]) {
 for (const tab of ['analysis','model']) {
  const env=make();env.context.status=status;env.run('loadProjectDetailForPanel=async()=>{const error=new Error("server response");error.status=status;throw error};activePanelTab="'+tab+'";panelRenderToken=1');await env.run(tab==='analysis'?'renderAnalysisTab(1)':'renderModelSummaryTab(1)');check(env.states.at(-1).kind===(status===404?'empty':'error'),`${tab} 404/500状态区分${status}`);check(status!==404||env.output.at(-1).html.includes('尚未收录或当前身份不可见'),`${tab}404保守不泄漏存在性`);
 }
 const env=make();env.context.status=status;env.context.statusElement={textContent:'',dataset:{}};env.run('panel.querySelector=s=>s===".blih-context-bar"?null:statusElement;loadProjectDetailForPanel=async()=>{const error=new Error("server response");error.status=status;throw error}');await env.run('checkSavedStatus()');check(env.context.tabStates.transcript.title.includes(status===404?'尚未收录或当前不可见':'暂时无法读取'),`库状态404/500区分${status}`);
}
const jsonFormal=structuredClone(fixtures['266']);jsonFormal.formal_summary={content_markdown:'',content_json:{主题:['SAVED_JSON_ONLY']}};const formalEnv=make(jsonFormal);await formalEnv.run('activePanelTab="model";panelRenderToken=1;renderModelSummaryTab(1)');check(formalEnv.states.at(-1).kind==='empty','只有JSON不能宣称梳理全文已加载');check(!formalEnv.output.at(-1).html.includes('保存MD')&&!formalEnv.output.at(-1).html.includes('保存HTML'),'无全文不下载空文件');
const summary=make();summary.run('knownProject=null');summary.context.c={has_conclusion:true,summary:'只有概要',outline:[]};check(summary.run('renderMaterialConclusion(c)').includes('只有概要'),'0章节保概要');summary.context.c={has_conclusion:true,summary:'简介',outline:[{timestamp:0,title:'第一章',part_outline:[{timestamp:12,content:'内容A'}]}]};const mat=summary.run('renderMaterialConclusion(c)');check(mat.includes('data-seek="0"')&&mat.includes('data-seek="12"'),'0秒及子节点时间可达');check(!mat.includes('undefined'),'资料字段缺失不渲染undefined')
const settings=make();settings.context.settingsCalls=[];settings.run('chrome.runtime.sendMessage=async message=>{settingsCalls.push(message);return {ok:true}}');check(await settings.run('openOptionsPage()')===true,'默认收放通过后台打开真实设置入口');check(settings.context.settingsCalls.length===1&&settings.context.settingsCalls[0].type==='OPEN_OPTIONS_PAGE','不依赖content不可用openOptionsPage API');settings.run('chrome.runtime.sendMessage=async()=>({ok:false})');check(await settings.run('openOptionsPage()')===false&&settings.states.at(-1).kind==='error','设置打开失败可见而不是静默失效');
// 面板tab键只拦截自身消费的箭头/Esc；模拟document播放器监听验证不再收到已消费事件。
const keys=make();keys.context.keyClicks=[];keys.context.toggleCalls=0;keys.context.reopenFocus=0;keys.context.collapsed=false;keys.run('document.getElementById=()=>null;applyToggle=()=>{toggleCalls++;collapsed=!collapsed};panel={addEventListener:(type,callback)=>{if(type==="keydown")keyHandler=callback},classList:{contains:()=>collapsed},querySelector:()=>({focus:()=>reopenFocus++})};keyTabs=[0,1,2].map(index=>({focus:()=>document.activeElement=keyTabs[index],click:()=>keyClicks.push(index)}));keyList={querySelectorAll:()=>keyTabs};document.activeElement=keyTabs[2]');
const keyStart=source.indexOf('  panel.addEventListener("keydown",');const keyEnd=source.indexOf('  refreshPanelAuthState().catch',keyStart);keys.run(source.slice(keyStart,keyEnd));
for(const [key,target] of [['ArrowLeft',1],['ArrowRight',2]]){
 keys.context.key=key;keys.run('keyEvent={key,target:{closest:()=>keyList},preventDefault(){this.prevented=true},stopPropagation(){this.stopped=true}};keyHandler(keyEvent);playerSeek=keyEvent.stopped?0:5');check(keys.run('keyClicks.at(-1)')===target,`tab ${key}切签`);check(keys.run('keyEvent.prevented&&keyEvent.stopped&&playerSeek===0'),`tab ${key}阻止播放器收到已消费事件`);
}
keys.run('keyEvent={key:"ArrowRight",target:{closest:()=>null},preventDefault(){this.prevented=true},stopPropagation(){this.stopped=true}};keyHandler(keyEvent)');check(keys.run('!keyEvent.stopped&&!keyEvent.prevented'),'非tab箭头不全局截获');
keys.run('keyEvent={key:"Escape",target:{closest:()=>null},preventDefault(){this.prevented=true},stopPropagation(){this.stopped=true}};keyHandler(keyEvent)');check(keys.run('keyEvent.stopped&&keyEvent.prevented&&toggleCalls===1&&reopenFocus===1'),'展开面板Esc收起且不冒泡宿主');
const heightEnv=make();heightEnv.context.window.innerHeight=720;heightEnv.context.window.getComputedStyle=()=>({maxHeight:'596px',marginTop:'0',marginBottom:'0'});heightEnv.run('testBody={getBoundingClientRect:()=>({height:430})};panel={querySelector:()=>testBody,classList:{contains:()=>false},children:[{getBoundingClientRect:()=>({height:300})},testBody,{getBoundingClientRect:()=>({height:30})}],offsetHeight:596,clientHeight:594,getBoundingClientRect:()=>({top:92})}');check(heightEnv.run('getPanelBodyHeightLimit()')===264,'720高外壳被max-height约束仍保30px页脚与300px固定头，不误算旧body');
const identity=make();identity.run('knownProject={private:true};panel=null;refreshReaderIdentity({serverToken:{oldValue:"x",newValue:undefined}},"local")');check(identity.run('knownProject===null'),'退出/过期清理详情及缓存');
const late=make();let releaseSubtitle;late.context.pendingSubtitle=new Promise(r=>releaseSubtitle=r);late.run('loadProjectDetailForPanel=async()=>({video:{bvid:getBvid()}});readBiliTranscriptForPage=()=>pendingSubtitle;activePanelTab="transcript";panelRenderToken=1');const subtitleWork=late.run('loadAndRenderTranscript(1)');late.run('activePanelTab="analysis";panelRenderToken=2');releaseSubtitle({subtitle_segments:[{start:0,text:"旧字幕"}]});await subtitleWork;check(!late.states.some(s=>s.kind==="success"),'切走后旧字幕响应不能改读取成功状态');
check(!background.includes('fetchReadingImage') && !background.includes('READING_IMAGE'),'插件图像消息/函数已删除')
console.log(JSON.stringify({checks,failed:[],syntheticDetails:4,versions:'站内0/1/多为明确结构例，其它列表零请求',browser:false}))
