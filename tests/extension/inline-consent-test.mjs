import assert from 'node:assert/strict'
import vm from 'node:vm'
import {readFileSync} from 'node:fs'
import { approvedFunctions, fingerprint } from './fixtures/approved-content.mjs'
const source=readFileSync(new URL('../../extension/content.js',import.meta.url),'utf8')
function func(code,name){const a=code.indexOf('function '+name+'(');assert.ok(a>=0);return code.slice(a,code.indexOf('\n}',a)+2)}
let checks=0;const check=(value,msg)=>{assert.ok(value,msg);checks++}
for(const name of ['showUploadConsentModal','withUploadConsent','assertUploadWriteConsent','requestServerUrl'])check(fingerprint(func(source,name).replace('\n      error.code = response?.code;', ''))===approvedFunctions[name],'冻结原门禁/批量逐字不变:'+name)
const messages=[],body=[];let confirms=0,collapsed=false,visible=true,bvid='BV1yr3i6gEK6',page=1
const button={dataset:{}},notice={getClientRects:()=>visible?[{}]:[]}
const c=vm.createContext({DEFAULT_SERVER:"https://kedaibiao.legogogogo.cn",console,URL,location:{href:'https://www.bilibili.com/video/'+bvid},window:{confirm(){confirms++;return false}},chrome:{runtime:{async sendMessage(m){messages.push(m);return {ok:true,data:{transcript_count:2}}}}},panel:{querySelector(s){return s==='#blih-save-all'?button:s==='#blih-inline-consent'?notice:null},classList:{contains:()=>collapsed}},getBvid:()=>bvid,getPageNumber:()=>page,getServerUrl:async()=>'https://local-fixture.invalid',createPanel(){},setReadingState(){},setBody:(...args)=>body.push(args),checkSavedStatus:async()=>{},buildCapturePayload:async()=>({bvid}),projectDetailLoader:{clear(){}},biliConclusionLoader:{clear(){}}})
vm.runInContext('let activeUploadConsent=null;let uploadConsentFlowPending=false;const consumedCollectionClicks=new WeakSet();let collectionWritePending=null;let readerIdentityEpoch=0;let capturedPlayer=null;',c)
const start=source.indexOf('function showUploadConsentModal('),end=source.indexOf('async function collectCurrentVideo(',start)
vm.runInContext(source.slice(start,end),c);vm.runInContext('async '+func(source,'postCollectedVideo'),c);vm.runInContext('async '+func(source,'saveAllToServer'),c);vm.runInContext('async '+func(source,'collectCurrentVideo'),c)
c.button=button
vm.runInContext('collectionState=()=>({disabled:false});updateCollectionButton=()=>{button.disabled=Boolean(collectionWritePending)};',c)
const run=s=>vm.runInContext(s,c),writes=()=>messages.filter(m=>m.method==='POST').length
for(const event of [undefined,{isTrusted:false,currentTarget:button},{isTrusted:true,currentTarget:{}}]){c.event=event;await run('collectCurrentVideo(event)');check(writes()===0&&confirms===0,'无动作/脚本/错按钮不视为同意')}
visible=false;await run('collectCurrentVideo({isTrusted:true,currentTarget:button})');check(writes()===0,'说明不可见不授权')
visible=true;collapsed=true;await run('collectCurrentVideo({isTrusted:true,currentTarget:button})');check(writes()===0,'最小化不授权');collapsed=false
c.event={isTrusted:true,currentTarget:button};await run('collectCurrentVideo(event)');check(writes()===1&&confirms===0,'显著说明旁可信本次点击仅一次替身写，不二次confirm');check(body.at(-1)[0].includes('资料已收录'),'真实保存回调显示资料收录而非分析完成')
await run('collectCurrentVideo(event)');check(writes()===1,'同一event不可重放同意')
await assert.rejects(run('requestServerUrl("https://local-fixture.invalid/api/videos/capture",{method:"POST",body:{}})'),/需要先阅读并确认/);checks++
check(run('activeUploadConsent===null&&!uploadConsentFlowPending'),'操作完成即清同意，无持久授权')
await run('saveAllToServer()');check(confirms===1&&writes()===1,'默认save调用仍走原confirm且取消零写')
await run('requestServerUrl("https://local-fixture.invalid/api/videos/1")');await assert.rejects(run('requestServerUrl("https://local-fixture.invalid/api/videos/capture",{method:"POST"})'),/需要先阅读并确认/);checks++;check(writes()===1,'普通阅读GET不赋予同意')
let release;c.wait=new Promise(r=>release=r);run('buildCapturePayload=()=>wait');c.event2={isTrusted:true,currentTarget:button};const first=run('collectCurrentVideo(event2)');await Promise.resolve();await Promise.resolve();await run('collectCurrentVideo({isTrusted:true,currentTarget:button})');check(writes()===1,'并发点击不重复写');release({bvid});await first;check(writes()===2&&confirms===1,'首个本次动作完成且不引入confirm');check(run('activeUploadConsent===null&&!uploadConsentFlowPending'),'并发结束后门禁恢复')
// 抓资料/读配置两个等待点之后切换BV，都必须写入前失效。
let releaseCapture;c.waitCapture=new Promise(resolve=>releaseCapture=resolve);run('buildCapturePayload=()=>waitCapture');c.event3={isTrusted:true,currentTarget:button};const switching=run('collectCurrentVideo(event3)');await Promise.resolve();await Promise.resolve();bvid='BV1Apu368EeY';releaseCapture({bvid});await switching;check(writes()===2,'抓资料期间A切B不沿用同意写B');check(run('activeUploadConsent===null'),'切视频中断释放票据')
bvid='BV1yr3i6gEK6';run('buildCapturePayload=async()=>({bvid:"BV1yr3i6gEK6"})');let releaseConfig;c.waitConfig=new Promise(resolve=>releaseConfig=resolve);run('let configStarted=false;getServerUrl=()=>{configStarted=true;return waitConfig}');c.event4={isTrusted:true,currentTarget:button};const configWaiting=run('collectCurrentVideo(event4)');for(let i=0;i<10&&!run('configStarted');i++)await Promise.resolve();check(run('configStarted'),'明确已进入配置等待后才切视频');bvid='BV1Apu368EeY';releaseConfig('https://local-fixture.invalid');await configWaiting;check(writes()===2,'等待服务器配置期间切B同样禁止旧票据写入')
bvid='BV1yr3i6gEK6';await assert.rejects(run('postCollectedVideo({bvid:"BV1Apu368EeY"},"BV1yr3i6gEK6")'),/视频已切换/);checks++;check(writes()===2,'当前BV相同但payload归属不符也拒写')
bvid='BV1yr3i6gEK6';page=1;let releasePart;c.waitPart=new Promise(resolve=>releasePart=resolve);run('buildCapturePayload=()=>waitPart');c.event5={isTrusted:true,currentTarget:button};const partWork=run('collectCurrentVideo(event5)');await Promise.resolve();await Promise.resolve();page=2;releasePart({bvid,url:'https://www.bilibili.com/video/'+bvid+'?p=2'});await partWork;check(writes()===2,'同BV切P也不能沿用P1票据写P2');page=1;await assert.rejects(run('postCollectedVideo({bvid:"BV1yr3i6gEK6",url:"https://www.bilibili.com/video/BV1yr3i6gEK6?p=2"},"BV1yr3i6gEK6",1)'),/视频已切换/);checks++;check(writes()===2,'payload URL的P归属不符也拒写')
check(source.includes('aria-describedby="blih-inline-consent blih-upload-disclosure"')&&source.includes('>收录本视频</button>'),'按钮关联页内当次同意说明')
for(const text of ['字幕、概要和视频信息','B站UID/昵称','上传至课代表配套网站','长期保存并可能公开','不自动分析'])check(source.includes(text),'常显披露包含:'+text)
check(/if \(action === "collect"\) panel\.querySelector\("#blih-save-all"\)\?\.focus/.test(source),'缺结果收录CTA仅定位主按钮，不自动提交')
check(!source.includes('if (action === "collect") panel.querySelector("#blih-save-all").click()'),'无间接同意click旁路')
console.log('单视频页内当次同意：'+checks+'项检查通过（纯替身；无生产写）')
