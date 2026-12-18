import { withSettings } from './fixtures/extension-scripts.mjs'
import assert from 'node:assert/strict'
import vm from 'node:vm'
import {readFileSync,writeFileSync} from 'node:fs'
const source=readFileSync(new URL('../../extension/content.js',import.meta.url),'utf8'),renderer=readFileSync(new URL('../../extension/reading-renderer.js',import.meta.url),'utf8')
import { materialDetail as real } from './fixtures/reading-details.mjs'
const proofs=[],checks=[];function check(ok,label){checks.push({label,pass:!!ok});assert.ok(ok,label)}
function make(project=structuredClone(real),status=200){
 const count={server:0,biliTranscript:0,biliSummary:0,biliMetadata:0},out=[],states=[]
 const location={pathname:'/video/'+real.video.bvid,href:'https://www.bilibili.com/video/'+real.video.bvid}
 const payload={bvid:real.video.bvid,page_number:1,metadata:real.video,subtitle_segments:JSON.parse(real.transcript.segments_json)}
 const c=vm.createContext({console,URL,TextEncoder,TextDecoder,setTimeout,clearTimeout,location,document:{readyState:'loading',addEventListener(){},querySelector(){return null}},window:{addEventListener(){},setTimeout,clearTimeout},chrome:{storage:{local:{async get(d){return d},async remove(){}},onChanged:{addListener(){}}},runtime:{onMessage:{addListener(){}},async sendMessage(m){if(m.method&&m.method!=='GET')throw Error('禁止生产写');if(m.type==='SERVER_FETCH'){count.server++;if(status!==200)return {ok:false,status,error:'sample failure'};return {ok:true,data:project}}if(m.type==='FETCH_JSON'){count.biliMetadata++;return {ok:true,data:{code:0,data:{pages:[{page:1,cid:1},{page:2,cid:2}]}}}}if(m.type==='LOAD_BILI_VIDEO'){count.biliTranscript++;return {ok:true,payload:{...payload,bvid:m.bvid,page_number:m.pageNumber}}}if(m.type==='LOAD_BILI_CONCLUSION_CID'){count.biliSummary++;return {ok:true,payload:{has_conclusion:true,summary:'当前P公共B站摘要',outline:[]}}}throw Error(m.type)}}}})
 vm.runInContext(renderer,c);vm.runInContext(withSettings(source),c);c.out=out;c.states=states;c.sample=project
 vm.runInContext(`panel={querySelector:()=>null,classList:{contains:()=>false,remove(){}}};createPanel=()=>panel;setBodyHtml=(html,error,token)=>{if(token!=null&&token!==panelRenderToken)return false;out.push({html,error});return true};setBody=(text,error,token)=>setBodyHtml(text,error,token);setReadingState=(text,kind)=>states.push({text,kind});updatePanelBodyCollapse=()=>{};realFetchVideoPages=fetchVideoPages;realPageConclusion=requestPageConclusion;realRefreshPartsButton=refreshPartsButton;refreshPartsButton=async()=>{};requestDomConclusion=()=>{};delay=async()=>{};bestCapturedConclusion=()=>null;`,c)
 c.biliSummary=()=>{count.biliSummary++;return {has_conclusion:true,summary:'当前B站公共概要',outline:[]}};c.biliPages=()=>{count.biliMetadata++;return {pages:[{page:1,cid:1},{page:2,cid:2}]}}
 vm.runInContext('tabStates={};setTabReady=(key,ready,title)=>tabStates[key]={ready,title};requestPageConclusion=async()=>biliSummary();fetchVideoPages=async()=>biliPages();',c)
 return {c,count,out,states,location,run:s=>vm.runInContext(s,c),async transcript(token=1){await vm.runInContext(`activePanelTab="transcript";panelRenderToken=${token};loadAndRenderTranscript(${token})`,c)},async summary(token=2){await vm.runInContext(`activePanelTab="official";panelRenderToken=${token};loadAndRenderOfficialConclusion(false,${token})`,c)}}
}
const all=make();await all.transcript();await all.summary();await all.transcript(3);await all.summary(4)
check(all.count.biliTranscript===0&&all.count.biliSummary===0&&all.count.biliMetadata===0,'模拟676段字幕/3章服务器命中反复切页：插件对应B站资料0请求');check(all.count.server===1,'两项资料共用一次真实形状详情读取');check(all.out.some(x=>x.html.includes('blih-transcript-search')),'模拟服务器字幕阅读入口可见');check(all.states.at(-1).text.includes('课代表服务器'),'概要来源明确服务器');proofs.push({case:'real-server-both-repeated-tabs',...all.count})
{
 const e=make();await e.transcript();
 const chapter=real.paragraph_summary.outline[0].title;
 const html=e.out.at(-1).html;
 check(html.includes('aria-label="搜索字幕原话"')&&html.includes(chapter)&&!html.includes('class="blih-transcript-row"'),'服务器章节折叠，默认不创建字幕行');
 e.c.field={value:'',addEventListener(name,callback){assert.equal(name,'input');this.input=callback}};
 e.c.results={innerHTML:'',addEventListener(name,callback,capture){assert.equal(name,'toggle');assert.equal(capture,true);this.toggle=callback}};
 e.run('panel.querySelector=selector=>selector===".blih-transcript-search"?field:selector===".blih-transcript-results"?results:null');
 await e.transcript(6);
 e.c.field.value='测试字幕第 30 段';e.c.field.input();
 check(e.c.results.innerHTML.includes('1 条匹配')&&e.c.results.innerHTML.includes(' open>')&&!e.c.results.innerHTML.includes('测试字幕第 1 段'),'输入框只展开命中字幕，隐藏不匹配原话');
 e.c.field.value='查无此句';e.c.field.input();check(e.c.results.innerHTML.includes('没有匹配的原话'),'没有匹配有明确提示');
 e.c.field.value='';e.c.field.input();check(!e.c.results.innerHTML.includes('blih-transcript-row"')&&!e.c.results.innerHTML.includes(' open>'),'清除查询恢复完整折叠字幕');
 const rows={innerHTML:'',hasChildNodes(){return Boolean(this.innerHTML)},replaceChildren(){this.innerHTML=''}};
 const group={dataset:{transcriptGroup:'0'},open:true,querySelector(){return rows}};
 e.c.results.toggle({target:group});
 check(rows.innerHTML.includes('测试字幕第 1 段'),'展开时真正加载首组原话');
 group.open=false;e.c.results.toggle({target:group});
 check(rows.innerHTML==='','关闭立即释放该组字幕行');
}
for(const [label,t,expected] of [['text-only',{content_text:'原文\n长行<&>结束'},'原文'],['bad-segments-text',{content_text:'坏时间数组仍用服务器文本',segments_json:'{invalid'},'坏时间数组'],['valid-segments-only',{segments_json:JSON.stringify([{start:0,text:'零秒'},{from:'01:23',content:'字符串时间'},{start:'  ',text:'无时间不造0'}])},'字符串时间']]){
 const p=structuredClone(real);p.transcript=t;const e=make(p);await e.transcript();check(e.count.biliTranscript===0,label+'不去B站');const rendered=e.out.at(-1).html;
 if(t.segments_json && label==='valid-segments-only'){
   e.c.transcript=t;
   const rows=e.run('renderTranscriptRows(prepareTranscriptSearch(storedTranscriptPayload(transcript)).groups.flatMap(group=>group.rows))');
   check(rows.includes(expected),label+'正文可展开');
 }else check(rendered.includes(expected),label+'正文保存');check(e.states.at(-1).text.includes('课代表服务器'),label+'footer来源');e.c.node={dataset:{}};e.run('panel.querySelector=s=>s===".blih-context-bar"?null:node');await e.run('checkSavedStatus()');check(e.c.tabStates.transcript.ready,label+'顶部同一可用判定');proofs.push({case:label,...e.count});if(label==='valid-segments-only'){const rows=e.run('renderTranscriptRows(prepareTranscriptSearch(storedTranscriptPayload(transcript)).groups.flatMap(group=>group.rows))');check((rows.match(/class="blih-transcript-row"><button[^>]+data-seek=/g)||[]).length===2,'只有合法0秒/时间字符串可点，空白不造时间');check(rows.includes('data-seek="83"'),'时间字符串01:23映射83秒')}
}
const onlySub=structuredClone(real);onlySub.paragraph_summary=null;onlySub.quick_summary=null;const one=make(onlySub);await one.summary();await one.transcript();check(one.count.biliSummary===1&&one.count.biliTranscript===0,'仅缺概要只补概要，字幕仍服务器');check(one.states.at(-1).text.includes('课代表服务器'),'另一已有项来源不串');proofs.push({case:'only-summary-missing',...one.count})
const onlySum=structuredClone(real);onlySum.transcript=null;const two=make(onlySum);await two.transcript();await two.summary();check(two.count.biliTranscript===1&&two.count.biliSummary===0,'仅缺字幕只补字幕，概要仍服务器');proofs.push({case:'only-transcript-missing',...two.count})
for(const status of [401,403,500,0]){const e=make(real,status);await e.transcript();await e.summary();check(e.count.biliTranscript+e.count.biliSummary===0,status+'不自动回退B站');check(e.states.at(-1).kind==='error',status+'不是缺资料成功态');proofs.push({case:'server-error-'+status,...e.count})}
const missing=make(real,404);await missing.transcript();await missing.summary();check(missing.count.biliTranscript===1&&missing.count.biliSummary===1,'404仅允许当前B站公共资料');check(missing.states.at(-1).text.includes('尚未收录或当前不可见')&&missing.states.at(-1).text.includes('B站公共资料'),'404保留未知/公共来源而不冒称未收录');proofs.push({case:'404-public-read',...missing.count})
// 从未收录详情的真实 404 回执一路走到正文，确保本地探测结果只读取一次。
for (const target of ['official','transcript','analysis']) {
  const e = make(real,404)
  e.c.empty = {has_conclusion:false,code:0,inner_code:0}
  const send = e.c.chrome.runtime.sendMessage
  let backgroundParagraphs = 0, emptySubtitles = 0
  e.c.chrome.runtime.sendMessage = async m => {
    if (m.type === 'LOAD_BILI_CONCLUSION') { backgroundParagraphs++; return {ok:true,payload:e.c.empty} }
    if (m.type === 'LOAD_BILI_VIDEO' && target === 'analysis') { emptySubtitles++; return {ok:false,error:'暂时没有可用字幕'} }
    return send(m)
  }
  if (target !== 'official') e.run('requestPageConclusion=async()=>empty')
  e.run('renderReadingNavigation=()=>{};restorePanelBodyHeight=async()=>panelPreferences()')
  await e.run('initializePanelReading()')
  check(e.run('activePanelTab') === target && e.run('autoTabSettled'), '真实404到正文：'+target)
  check(backgroundParagraphs === Number(target !== 'official'), '404只核查一次空段落：'+target)
  check(e.count.biliTranscript + emptySubtitles === Number(target !== 'official'), '本地字幕按需单读：'+target)
  check(e.out.at(-1).html.includes({official:'当前B站公共概要',transcript:'blih-transcript-search',analysis:'尚未收录'}[target]), '最终正文与页签一致：'+target)
}
const p2=make();p2.location.href+='?p=2';await p2.transcript();await p2.summary();check(p2.count.biliTranscript===1&&p2.count.biliSummary===1&&p2.count.biliMetadata===1,'服务器P1不冒作P2；对应当前cid仅读公共资料');check(p2.states.at(-1).text.includes('分P不匹配'),'错误分P来源不伪装服务器');proofs.push({case:'wrong-server-page',...p2.count})
const exact=structuredClone(real);exact.video.page_number=2;exact.video.cid=22;const match=make(exact);match.location.href+='?p=2';await match.transcript();await match.summary();check(match.count.biliTranscript+match.count.biliSummary+match.count.biliMetadata===0,'真正匹配P2服务器资料也是0B站');proofs.push({case:'matching-server-page2',...match.count})
const cid=make();cid.c.actualCid=999;cid.run('capturedPlayer={bvid:getBvid(),cid:actualCid}');await cid.transcript();check(cid.count.biliTranscript===1,'已知cid不匹配不能当对应服务器字幕')
for(const tab of ['transcript','official']){const e=make();let release;e.c.wait=new Promise(r=>release=r);e.run('loadProjectDetailForPanel=()=>wait;activePanelTab='+JSON.stringify(tab)+';panelRenderToken=1');const work=e.run(tab==='official'?'loadAndRenderOfficialConclusion(false,1)':'loadAndRenderTranscript(1)');e.location.href='https://www.bilibili.com/video/BV1dD3C67EvA?p=2';e.location.pathname='/video/BV1dD3C67EvA';e.run('knownProject={marker:"new page"}');const error=new Error('late404');error.status=404;release(Promise.reject(error));await work;check(e.count.biliTranscript+e.count.biliSummary===0,tab+'旧404换BV/P后不启动B站请求');check(!e.states.some(x=>x.kind==='success'),tab+'旧404不改新页成功态');if(tab==='official')check(e.run('knownProject?.marker')==='new page','旧404不得清掉新页项目资料')}
const cache=make();await cache.transcript();cache.run('projectDetailLoader.clear(getBvid())');await cache.transcript(2);check(cache.count.server===2&&cache.count.biliTranscript===0,'收录后缓存清除会重读server，不复用旧B站内容')
check(source.includes('id="blih-inline-consent" type="button" aria-label="收录说明：可能公开"'),'折叠后始终可见的短告知作为可信点击锚点');check(source.indexOf('id="blih-reading-state"')>source.indexOf('class="blih-reader-footer"'),'临时状态只在底栏');check(!all.out.some(x=>x.html.includes('当前B站视频字幕 ·')),'正文不再重复成功来源副标题')

// 保留真实分 P 按钮路径，避免测试桩掩盖服务器命中时的额外 B 站请求。
const realParts=make();realParts.run(`partsButton={textContent:'',style:{}};panel.querySelector=s=>s==='#blih-parts'||s==='#blih-parts-row'?partsButton:null;refreshPartsButton=realRefreshPartsButton`);
await realParts.summary();await realParts.summary(3);
check(realParts.count.biliMetadata===0&&realParts.count.biliSummary===0,'真实分P按钮在服务器命中时也绝不请求B站');
check(realParts.run('partsCount===0'),'未知分P数时不误报多P');
// 存储设置迟到/收起与展开均不得取消普通阅读；动画页自己的取消机制另有生命周期测试。
for(const tab of ['official','transcript','model','analysis']){
 const e=make();e.run(`activePanelTab=${JSON.stringify(tab)};panelRenderToken=7;motionPanelVisibilityChanged()`);
 check(e.run('panelRenderToken')===7,tab+'显隐不误杀读取令牌');
}
const race=make();let releaseRace;race.c.deferred=new Promise(r=>releaseRace=r);
race.run('loadProjectDetailForPanel=()=>deferred;activePanelTab="official";panelRenderToken=9');
const waiting=race.run('loadAndRenderOfficialConclusion(false,9)');
race.run('motionPanelVisibilityChanged();panel.classList.contains=()=>true;motionPanelVisibilityChanged();panel.classList.contains=()=>false');
releaseRace(real);await waiting;
check(race.states.at(-1).kind==='success'&&!race.out.at(-1).html.includes('正在读取'),'延迟概要在默认状态回调/收起后仍完成，展开不会永久loading');
const repeated=make(real,404);await repeated.summary();await repeated.summary(3);
check(repeated.count.biliSummary===1,'服务器404同BV/P切回只请求一次B站概要');
repeated.location.href+='?p=2';await repeated.summary(4);
check(repeated.count.biliSummary===2,'P2独立读取不复用P1');
repeated.location.href=repeated.location.href.replace('?p=2','');await repeated.summary(5);
check(repeated.count.biliSummary===2,'返回P1复用成功缓存');
repeated.run('refreshPanelAuthState=async()=>{};switchPanelTab=async()=>{};checkSavedStatus=async()=>{};refreshReaderIdentity({serverToken:{newValue:"different-test-identity"}},"local")');await repeated.summary(6);
check(repeated.count.biliSummary===3,'身份/收录失效清缓存后重读');
const simultaneous=make(real,404);let releaseBili;simultaneous.c.pendingBili=new Promise(r=>releaseBili=r);simultaneous.run('requestPageConclusion=()=>{biliSummary();return pendingBili}');
const a=simultaneous.summary(1),b=simultaneous.summary(2);await new Promise(r=>setImmediate(r));
check(simultaneous.count.biliSummary===1,'进行中的同BV/P读取合并请求');releaseBili({has_conclusion:true,summary:'并发完成',outline:[]});await Promise.all([a,b]);
check(simultaneous.states.at(-1).kind==='success','只有最新页签渲染接收并发结果');
const retry=make(real,404);retry.run('requestPageConclusion=async()=>{biliSummary();throw Error("temporary")};loadBiliConclusionByBvid=async()=>requestPageConclusion()');await retry.summary();
retry.run('requestPageConclusion=async()=>biliSummary()');await retry.summary(3);
check(retry.count.biliSummary===2&&retry.states.at(-1).kind==='success','失败不缓存，下一次可重试');
const emptyCache=make(real,404);emptyCache.run('loadBiliConclusionByBvid=async()=>{biliSummary();return {has_conclusion:false}}');await emptyCache.summary();await emptyCache.summary(3);
check(emptyCache.count.biliSummary===2,'空结果不当作成功缓存');
const pagesCache=make();await pagesCache.run('Promise.all([realFetchVideoPages(getBvid()),realFetchVideoPages(getBvid())])');await pagesCache.run('realFetchVideoPages(getBvid())');
check(pagesCache.count.biliMetadata===1,'真实分P列表读取合并并缓存，避免概要和工具栏重复请求B站view');
const lateCapture=make();await lateCapture.summary();const beforeCapture=lateCapture.out.at(-1).html;
lateCapture.run('capturedPlayer={bvid:getBvid(),cid:1};rememberConclusionCandidate({bvid:getBvid(),cid:1,has_conclusion:true,summary:"迟到B站副本"})');
check(lateCapture.out.at(-1).html===beforeCapture,'迟到页面hook不得覆盖已显示的服务器概要');
const timeout=make();let actualTimeout;timeout.c.window.setTimeout=(_,ms)=>{actualTimeout=ms;return 1};timeout.c.window.postMessage=()=>{};timeout.run('realPageConclusion("BV1AsNC6CELD")');
check(actualTimeout===4500,'页面B站兜底真实定时器4500ms');
const bg=readFileSync(new URL('../../extension/background.js',import.meta.url),'utf8');
const notice='B站API未找到可读取字幕，可能为B站临时关闭或UP主未开启B站自动字幕。考虑合规性，暂不提供语音识别字幕功能。';
check(bg.includes(notice)&&timeout.run('isNoSubtitleError('+JSON.stringify(notice)+')'),'指定无字幕文案且仍正确识别无字幕，非网络错误');
const original='官方总体摘要。'.repeat(200);timeout.c.longSummary=original;
const longHtml=timeout.run('knownProject=null;renderMaterialConclusion({summary:longSummary,outline:[]})');
check(longHtml.includes(original)&&longHtml.includes('<details class="blih-original-summary"><summary>查看原始摘要全文'),'官方长总体摘要完整保留在折叠区');
const fallbackHtml=timeout.run('renderMaterialConclusion({content_markdown:"# 原始资料\\n只有原始文本",outline:[]})');
check(fallbackHtml.includes('查看原始摘要全文'),'无摘要无章节时原始文本仍有兜底');
// Clear policy refusal is cached, never converted into a missing-resource B站 fallback.
const blocked=make({creator_blocked:true});await blocked.summary();await blocked.transcript();await blocked.summary(3);
check(blocked.count.server===1&&blocked.count.biliSummary===0&&blocked.count.biliTranscript===0,'屏蔽结果缓存且不回退B站');
check(blocked.run('collectionState().disabled')&&blocked.run('collectionState().hint')==='该 UP 主已选择不被收录','屏蔽禁用收录并准确提示');
check(blocked.run('missingReadingGuide({creator_blocked:true},"analysis",false).actions.length')===0,'屏蔽态无收录分析重试入口');
// 从面板实际渲染取按钮，再经同一点击监听器操作模拟播放器。
{
  const {c,run}=make()
  const player={currentTime:1,plays:0,async play(){this.plays++}}
  c.document.querySelector=selector=>selector==='video'?player:null
  const html=run(`renderLogicNotes({theme:'标题',structure:[{time:0,text:'开头'}],logic:'',claims:[],
    sections:[{title:'论点',body:'根据',times:[544,753,963]}]})`)
  const buttons=[...html.matchAll(/data-seek="(\d+)"/g)].map(m=>m[1])
  assert.deepEqual(buttons,['0','544','753','963'])
  for(const seek of buttons){
    c.onReadingBodyClick({target:{closest:s=>s==='button[data-seek]'?{dataset:{seek}}:null},preventDefault(){}})
    assert.equal(player.currentTime,Number(seek))
  }
  assert.equal(player.plays,4)
}

console.log(JSON.stringify({checks:checks.length,failed:checks.filter(x=>!x.pass),proofs,browser:false,network:'fixture VM only; no production writes'}))
if(process.env.BLIH_READING_PROOF)writeFileSync(process.env.BLIH_READING_PROOF,JSON.stringify({checks,proofs},null,2))
