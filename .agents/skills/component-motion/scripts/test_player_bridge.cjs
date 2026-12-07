'use strict';
// Execute the actual immutable-package bridge in a minimal host/scene harness.
// No model, server, original artwork mutation or external dependency.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const source = fs.readFileSync(process.env.MOTION_BRIDGE_UNDER_TEST || path.join(__dirname, '../assets/runtime/dynamic-player-bridge.js'), 'utf8');
const nonce = 'a'.repeat(32);
let platformThree;
function fixture({marks = [0, 7, 14], duration = 21, capabilities, ink = '#EEEAE1', deferred = false, children = [], steps, three = false} = {}) {
  const messages = [], writes = [], handlers = {}, resolvers = [], tweens = [];
  let t = 0, now = 2000;
  const element = (label) => ({style: {values: {'--ink': ink, '--accent': '#E05445'}, setProperty(k,v) {this.values[k]=v; writes.push([label,k,v]);}}, setAttribute(k,v) {writes.push([label,k,v]);}, classList:{toggle(k,v){writes.push([label,k,v]);}}});
  const root = element('root'), body = element('body');
  const composition = {getAttribute(k){return {'data-composition-id':'article-32','data-width':'1120','data-height':'720'}[k];}};
  const timeline = {labels:Object.fromEntries(marks.map((m,i)=>['scene:step-'+(i+1),m])), duration(){return duration;}, time(){return t;}, pause(){return this;}, seek(v){t=v; return this;}, getChildren(){return children;}, tweenFromTo(a,b,opts={}){t=a;const tween={a,b,opts,killed:false,kill(){this.killed=true;},paused(){return this.killed;},progress(){return this.completed?1:0;},complete(){t=b;this.completed=true;if(opts.onComplete)opts.onComplete();}};tweens.push(tween);return tween;}};
  const parent = {postMessage(message){messages.push(JSON.parse(JSON.stringify(message)));}};
  const context = {parent, location:{hash:'#cmNonce='+nonce}, URLSearchParams, URL, console, performance:{now:()=>now}, setTimeout(){return 1;}, clearTimeout(){}, document:{documentElement:root,body,querySelectorAll:(selector)=>selector==='[data-composition-id]'?[composition]:[]}, addEventListener(n,fn){handlers[n]=fn;}, __timelines:{'article-32':timeline}};
  context.window=context;
  if(three){
    let T=platformThree;
    if(process.env.MOTION_TEST_THREE){const threeContext={console};vm.runInNewContext(fs.readFileSync(process.env.MOTION_TEST_THREE,'utf8'),threeContext);T=threeContext.THREE;}
    context.THREE=T;const camera=new T.PerspectiveCamera();camera.position.set(2,3,5);
    context.HUASHU_CURRENT={camera,scene:new T.Scene(),state:{},renderer:{domElement:{style:{touchAction:''},addEventListener(){},setPointerCapture(){}},render(){}}};
  }
  if(steps)context.HUASHU_DATA={'32':{steps}};
  if(capabilities!==undefined)context.cmMotionCapabilities=capabilities;
  if(deferred)context.__omEngine={seek(v){t=v;return new Promise(resolve=>resolvers.push(resolve));}};
  vm.createContext(context);vm.runInContext(source,context,{filename:'dynamic-player-bridge.js'});
  const realm=vm.runInContext('window',context);
  const emit=(data, from=parent)=>handlers.message({source:from,data:{cm:'info',nonce,...data}});
  return {context,realm,timeline,messages,writes,root,body,resolvers,emit,tweens,handlers, advance(v=1100){now+=v;}, meta(){return messages.filter(x=>x.cm==='metadata').at(-1);}, time(){return t;}};
}
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const results=[];
async function test(name,fn){try{await fn();results.push({name,pass:true});}catch(e){results.push({name,pass:false,error:e.message});}}
(async()=>{
  platformThree=await import(require('node:url').pathToFileURL(path.join(__dirname,'../../../../web/public/component-motion/vendor/three.core.min.js')).href);
  await test('dark and light authored colors survive readiness and unsolicited theme/accent',async()=>{
    for(const ink of ['#EEEAE1','#2e2a26']){const f=fixture({ink});assert.equal(f.meta().canTheme,false);assert.equal(f.meta().canAccent,false);f.emit({cm:'theme',theme:'light'});f.emit({cm:'accent',accent:2});assert.deepEqual(f.writes,[]);assert.equal(f.body.style.values['--ink'],ink);}
  });
  await test('truthy, inherited and array capabilities do not opt in',async()=>{
    for(const capabilities of [{theme:'true',accent:1},Object.create({theme:true,accent:true}),[true,true],null]){const f=fixture({capabilities});assert.equal(f.meta().canTheme,false);assert.equal(f.meta().canAccent,false);f.emit({cm:'theme',theme:'dark'});assert.deepEqual(f.writes,[]);}
  });
  await test('theme-only opt in does not recolor at load or alter accent',async()=>{
    const f=fixture({capabilities:{theme:true}});assert.deepEqual(f.writes,[]);assert.equal(f.meta().canTheme,true);assert.equal(f.meta().canAccent,false);f.emit({cm:'accent',accent:1});assert.deepEqual(f.writes,[]);f.emit({cm:'theme',theme:'dark'});assert.equal(f.body.style.values['--ink'],'#e8eef2');assert.equal(f.body.style.values['--accent'],'#E05445');
  });
  await test('accent-only opt in preserves every theme token',async()=>{
    const f=fixture({capabilities:{accent:true}});f.emit({cm:'theme',theme:'light'});assert.deepEqual(f.writes,[]);f.emit({cm:'accent',accent:1});assert.equal(f.body.style.values['--accent'],'#2a7a6b');assert.equal(f.body.style.values['--ink'],'#EEEAE1');assert.ok(f.writes.every(x=>['--accent','--accent-soft'].includes(x[1])));
  });
  await test('current first step exact end stays first; explicit next owns shared mark',async()=>{
    const f=fixture();f.emit({cm:'seek',t:7});await tick();assert.equal(f.meta().step,0);assert.equal(f.time(),7);f.emit({cm:'step',index:1});await tick();assert.equal(f.meta().step,1);f.emit({cm:'seek',t:7});await tick();assert.equal(f.meta().step,1);
  });
  await test('middle and last exact ends retain selected step including full duration',async()=>{
    const f=fixture();for(const [index,end] of [[1,14],[2,21]]){f.emit({cm:'step',index});await tick();f.emit({cm:'seek',t:end});await tick();assert.equal(f.meta().step,index);assert.equal(f.time(),end);assert.equal(f.meta().stepEnd,end);}
  });
  await test('outside-current-step legacy whole-timeline seek still selects real steps',async()=>{
    const f=fixture();f.emit({cm:'seek',t:14.1});await tick();assert.equal(f.meta().step,2);f.emit({cm:'seek',t:6});await tick();assert.equal(f.meta().step,0);
  });
  await test('one real step accepts both endpoints without inventing another',async()=>{
    const f=fixture({marks:[0],duration:7});for(const t of [7,0]){f.emit({cm:'seek',t});await tick();assert.equal(f.meta().steps,1);assert.equal(f.meta().step,0);}
  });
  await test('no-step legacy animation remains no-step with global seek',async()=>{
    const f=fixture({marks:[]});f.emit({cm:'seek',t:21});await tick();assert.equal(f.time(),21);assert.equal(f.meta().steps,0);assert.equal(f.meta().step,0);assert.equal(f.meta().stepEnd,0);
  });
  await test('wrong source/nonce, extra fields and invalid numeric seek cannot mutate state',async()=>{
    const f=fixture({capabilities:{theme:true,accent:true}}),n=f.messages.length;
    for(const data of [{cm:'seek',t:7,nonce:'b'.repeat(32)},{cm:'seek',t:7,index:0},{cm:'seek',t:NaN},{cm:'seek',t:Infinity},{cm:'seek',t:-1},{cm:'seek',t:22},{cm:'theme',theme:'dark',enabled:true}])f.emit(data);
    f.emit({cm:'theme',theme:'dark'},{});await tick();assert.equal(f.time(),0);assert.equal(f.messages.length,n);assert.deepEqual(f.writes,[]);
  });
  await test('stale asynchronous seek cannot overwrite newer explicit step identity',async()=>{
    const f=fixture({deferred:true});f.emit({cm:'seek',t:7});f.emit({cm:'step',index:2});f.resolvers[0]();await tick();assert.equal(f.messages.filter(x=>x.cm==='seeked').length,0);f.resolvers[1]();await tick();assert.equal(f.meta().step,2);assert.deepEqual(f.messages.filter(x=>x.cm==='seeked').map(x=>x.t),[14]);
  });
  await test('ready media-free interaction uses preview in paused mode and preserves step end',async()=>{
    const f=fixture(),calls=[];f.context.__omReady=true;
    f.context.__omEngine={preview(t,playing){calls.push([t,playing]);f.timeline.seek(t);},seek(t){calls.push(['initial',t]);f.timeline.seek(t);}};
    f.emit({cm:'seek',t:0});await tick();assert.deepEqual(calls,[['initial',0]]);calls.length=0;
    f.emit({cm:'seek',t:7});await tick();assert.deepEqual(calls,[[7,false]]);assert.equal(f.time(),7);assert.equal(f.meta().step,0);assert.equal(f.messages.filter(x=>x.cm==='seeked').at(-1).cm,'seeked');
  });
  await test('not-ready, truthy-ready, absent preview and media retain original seek',async()=>{
    for(const mode of ['not-ready','truthy-ready','no-preview','media']){
      const f=fixture(),calls=[];
      f.context.__omEngine={seek(t){calls.push(t);f.timeline.seek(t);return Promise.resolve();},preview(){throw Error('preview must not run');}};
      f.emit({cm:'seek',t:0});await tick();calls.length=0;f.context.__omReady=mode==='truthy-ready'?1:mode!=='not-ready';
      if(mode==='no-preview')delete f.context.__omEngine.preview;
      if(mode==='media'){const query=f.context.document.querySelectorAll;f.context.document.querySelectorAll=s=>s==='video,audio'?[{}]:query(s);}
      f.emit({cm:'seek',t:3});await tick();assert.deepEqual(calls,[3]);assert.equal(f.messages.filter(x=>x.cm==='seeked').at(-1).cm,'seeked');
    }
  });
  await test('successful initial extraction is not borrowed by a replacement engine or timeline',async()=>{
    for(const replace of ['engine','timeline']){
      const f=fixture(),calls=[];f.context.__omReady=true;
      const engine=()=>({seek(t){calls.push('seek');f.timeline.seek(t);},preview(t){calls.push('preview');f.timeline.seek(t);}});
      f.context.__omEngine=engine();f.emit({cm:'seek',t:0});await tick();f.emit({cm:'seek',t:1});await tick();
      if(replace==='engine')f.context.__omEngine=engine();else f.context.__timelines['article-32']={...f.timeline};
      f.emit({cm:'seek',t:2});await tick();assert.deepEqual(calls,['seek','preview','seek']);
    }
  });
  await test('failed or stale first extraction cannot grant preview readiness',async()=>{
    const f=fixture(),calls=[];let fail=true;f.context.__omReady=true;
    f.context.__omEngine={seek(t){calls.push('seek');return fail?Promise.reject(Error('first failed')):f.timeline.seek(t);},preview(){calls.push('preview');}};
    f.emit({cm:'seek',t:0});await tick();fail=false;f.emit({cm:'seek',t:1});await tick();assert.deepEqual(calls,['seek','seek']);
    const g=fixture({deferred:true});g.context.__omReady=true;let previews=0;g.context.__omEngine.preview=()=>{previews++;};
    g.emit({cm:'seek',t:0});g.emit({cm:'stop'});g.resolvers[0]();await tick();g.emit({cm:'seek',t:1});await tick();
    assert.equal(previews,0);assert.equal(g.resolvers.length,2);g.resolvers[1]();await tick();
  });
  await test('empty media placeholders permit preview but filling any real source immediately restores seek',async()=>{
    const f=fixture(),calls=[];f.context.__omReady=true;
    f.context.__omEngine={seek(t){calls.push('seek');f.timeline.seek(t);},preview(t){calls.push('preview');f.timeline.seek(t);}};
    f.emit({cm:'seek',t:0});await tick();calls.length=0;
    const query=f.context.document.querySelectorAll;
    const empty=()=>({src:'',currentSrc:'',srcObject:null,readyState:0,networkState:0,duration:NaN,buffered:{length:0},getAttribute(){return null;},querySelectorAll(){return [];}});
    let media=empty();f.context.document.querySelectorAll=s=>s==='video,audio'?[media]:query(s);
    f.emit({cm:'seek',t:1});await tick();assert.deepEqual(calls,['preview']);
    for(const change of [m=>m.src='clip.mp4',m=>m.currentSrc='clip.mp4',m=>m.getAttribute=()=> 'clip.mp4',m=>m.querySelectorAll=()=>[{getAttribute:()=> 'clip.mp4'}],m=>m.srcObject={},m=>m.readyState=1,m=>m.networkState=2,m=>m.duration=1,m=>m.duration=Infinity,m=>m.buffered={length:1},m=>Object.defineProperty(m,'currentSrc',{get(){throw Error('unreadable');}}),m=>delete m.readyState]){
      media=empty();change(media);calls.length=0;f.emit({cm:'seek',t:2});await tick();assert.deepEqual(calls,['seek']);
    }
  });
  await test('explicit empty src resolved to document is still empty, but real/loaded/unreadable sources veto it',async()=>{
    const f=fixture(),calls=[];f.context.__omReady=true;f.context.document.URL='https://scene.invalid/index.html?layout=portrait#nonce';
    f.context.__omEngine={seek(t){calls.push('seek');f.timeline.seek(t);},preview(t){calls.push('preview');f.timeline.seek(t);}};
    f.emit({cm:'seek',t:0});await tick();calls.length=0;
    const query=f.context.document.querySelectorAll;
    const empty=()=>({src:'https://scene.invalid/index.html?layout=portrait',currentSrc:'',srcObject:null,readyState:0,networkState:3,duration:NaN,buffered:{length:0},getAttribute(){return '';},querySelectorAll(){return [];}});
    let media=empty();f.context.document.querySelectorAll=s=>s==='video,audio'?[media]:query(s);
    f.emit({cm:'seek',t:1});await tick();assert.deepEqual(calls,['preview']);
    for(const change of [m=>m.getAttribute=()=> 'clip.mp4',m=>m.getAttribute=()=> null,m=>m.src='https://scene.invalid/clip.mp4',m=>m.currentSrc='clip.mp4',m=>m.querySelectorAll=()=>[{getAttribute:()=> 'clip.mp4'}],m=>m.srcObject={},m=>m.readyState=1,m=>m.networkState=1,m=>m.networkState=2,m=>m.duration=1,m=>m.buffered={length:1},m=>Object.defineProperty(m,'src',{get(){throw Error('unreadable');}})]){
      media=empty();change(media);calls.length=0;f.emit({cm:'seek',t:2});await tick();assert.deepEqual(calls,['seek']);
    }
  });
  await test('custom adapter keeps its asynchronous contract even when OM preview is ready',async()=>{
    const f=fixture();let complete;f.context.__omReady=true;f.context.__omEngine={preview(){throw Error('custom adapter must be preserved');}};
    f.context.cmMotionAdapter={duration:()=>21,time:()=>({t:3,playing:false}),stop(){},seek:()=>new Promise(resolve=>{complete=resolve;})};
    f.emit({cm:'seek',t:3});await tick();assert.equal(f.messages.filter(x=>x.cm==='seeked').length,0);complete();await tick();assert.equal(f.messages.filter(x=>x.cm==='seeked').at(-1).cm,'seeked');
  });
  await test('preview exceptions and original seek rejections report failure without success receipt',async()=>{
    for(const preview of [true,false]){
      const f=fixture();f.context.__omReady=preview;f.context.__omEngine={preview(){throw Error('preview failed');},seek(){return Promise.reject(Error('seek failed'));}};
      if(preview){f.context.__omEngine.seek=t=>f.timeline.seek(t);f.emit({cm:'seek',t:0});await tick();f.messages.length=0;}
      f.emit({cm:'seek',t:3});await tick();assert.equal(f.messages.filter(x=>x.cm==='seeked').length,0);assert.equal(f.messages.at(-1).cm,'failure');
    }
  });
  await test('late extraction receipt cannot overwrite newer live-preview command',async()=>{
    const f=fixture({deferred:true});f.emit({cm:'seek',t:0});f.resolvers[0]();await tick();f.messages.length=0;f.emit({cm:'seek',t:3});f.context.__omReady=true;
    f.context.__omEngine.preview=(t)=>f.timeline.seek(t);f.emit({cm:'step',index:2});await tick();f.resolvers[1]();await tick();
    assert.equal(f.meta().step,2);assert.deepEqual(f.messages.filter(x=>x.cm==='seeked').map(x=>x.t),[14]);
  });
  await test('existing 60-per-second rate gate and reset stay enforced',async()=>{
    const f=fixture();let n=f.messages.length;for(let i=0;i<61;i++)f.emit({cm:'time'});assert.equal(f.messages.length-n,60);f.advance();f.emit({cm:'time'});assert.equal(f.messages.length-n,61);
  });
  function child(start,duration,vars,target={}){return {vars,startTime:()=>start,duration:()=>duration,totalDuration:()=>duration,timeScale:()=>1,targets:()=>[target]};}
  await test('short real motion excludes long empty hold, callback, no-op and OM redraw clock',async()=>{
    const proxy={};Object.defineProperty(proxy,'t',{get(){return 0},set(v){}});
    const f=fixture({children:[child(.5,2,{x:1,startAt:{x:0}}),child(0,21,{t:21,startAt:{t:0}},proxy),child(2.5,4.5,{duration:4.5,ease:'none'}),child(1,5,{duration:5,onUpdate(){}}),child(0,6,{x:1,startAt:{x:1}})]});
    assert.deepEqual(f.messages.filter(x=>x.cm==='stepState').at(-1),{cm:'stepState',nonce,version:1,step:0,start:0,boundaryEnd:7,motionEnd:2.5,timeSource:'timeline',held:false,holdReason:'none'});
    f.emit({cm:'step',index:0});await tick();assert.equal(f.tweens.at(-1).b,2.5);
    f.tweens.at(-1).complete();assert.equal(f.tweens.at(-1).opts.repeat,0);assert.equal(f.tweens.at(-1).a,0);assert.equal(f.tweens.at(-1).b,2.5);
  });
  await test('clock-only/counter-only/no-child and cross-boundary motion are unknown, never guessed end',async()=>{
    for(const children of [[],[child(0,7,{time:7})],[child(0,9,{x:2})],[child(0,7,{duration:7,ease:'none'})]]){
      const f=fixture({children});let state=f.messages.filter(x=>x.cm==='stepState').at(-1);assert.equal(state.motionEnd,null);assert.equal(state.timeSource,'unknown');const n=f.messages.length;f.emit({cm:'finishStep'});assert.equal(f.messages.length,n);f.emit({cm:'step',index:0});await tick();assert.equal(f.tweens.at(-1).opts.repeat,0);assert.equal(f.messages.filter(x=>x.cm==='stepState').at(-1).motionEnd,null);
    }
  });
  await test('authored static and shortest/last steps have reliable bounds and never divide by zero',async()=>{
    const f=fixture({steps:[{motion_end:0},{motion_end:8},{motion_end:20}]});
    f.emit({cm:'step',index:0});await tick();assert.equal(f.tweens.length,0);assert.equal(f.messages.filter(x=>x.cm==='stepState').at(-1).holdReason,'natural');
    f.emit({cm:'step',index:2});await tick();assert.equal(f.tweens.at(-1).a,14);assert.equal(f.tweens.at(-1).b,20);
  });
  await test('finish waits actual success; holds at motion end and retains single-pass hold',async()=>{
    const f=fixture({deferred:true,steps:[{motion_end:2.5}]});f.emit({cm:'step',index:0});f.resolvers[0]();await tick();
    f.emit({cm:'finishStep'});assert.equal(f.tweens.at(-1).killed,true);assert.equal(f.messages.filter(x=>x.cm==='stepState').at(-1).held,false);
    f.resolvers[1]();await tick();const state=f.messages.filter(x=>x.cm==='stepState').at(-1);assert.equal(state.held,true);assert.equal(state.holdReason,'finish');assert.equal(f.time(),2.5);assert.equal(f.messages.filter(x=>x.cm==='seeked').at(-1).t,2.5);
    f.emit({cm:'suspend'});assert.equal(f.time(),2.5);assert.equal(f.messages.filter(x=>x.cm==='stepState').at(-1).held,true);
  });
  await test('suspend during seek invalidates late autoplay and finish; rejects cannot forge completion',async()=>{
    const f=fixture({deferred:true,steps:[{motion_end:2.5}]});f.emit({cm:'step',index:0});f.emit({cm:'suspend'});f.resolvers[0]();await tick();assert.equal(f.tweens.length,0);assert.equal(f.messages.filter(x=>x.cm==='seeked').length,0);
    f.context.__omEngine={seek(){return Promise.reject(Error('real error'));}};f.emit({cm:'finishStep'});await tick();assert.equal(f.messages.at(-1).cm,'failure');assert.equal(f.messages.filter(x=>x.cm==='stepState').at(-1).held,false);
  });
  await test('inner canvas short primary tap finishes; link/control/drag/cancel/nonprimary does not',async()=>{
    for(const mode of ['canvas','link','drag','cancel','nonprimary','selection']){
      const f=fixture({steps:[{motion_end:2.5}]}),target={closest:()=>mode==='link'?{}:null};f.emit({cm:'step',index:0});await tick();
      const e={target,isPrimary:mode!=='nonprimary',button:0,pointerId:1,clientX:50,clientY:50};f.handlers.pointerdown(e);
      if(mode==='drag')f.handlers.pointermove({...e,clientX:60});if(mode==='cancel')f.handlers.pointercancel(e);
      if(mode==='selection')f.context.getSelection=()=>({isCollapsed:false,toString(){return 'selected text';}});
      f.handlers.pointerup(e);await tick();assert.equal(f.messages.filter(x=>x.cm==='stepState').at(-1).held,mode==='canvas');
    }
  });
  await test('real seek observations capture original command epoch; stale result retains original id',async()=>{
    const f=fixture(),res=[];let id=0;f.context.__omEngine={seek(t){const seekId=++id;const emit=(phase,outcome)=>f.handlers['cm:engine-observation']({target:f.realm,detail:{seekId,phase,at:2000,elapsed:0,t,outcome}});emit('seek-start','wait');emit('fonts-wait','wait');return new Promise(resolve=>res.push(()=>{emit('fonts-done','ok');emit('seek-resolve','ok');resolve();}));}};
    f.emit({cm:'seek',t:2});f.emit({cm:'step',index:1});res[0]();res[1]();await tick();
    const cmds=f.messages.filter(x=>x.cm==='diagnostic'&&x.phase.startsWith('command-'));
    assert.equal(cmds.find(x=>x.phase==='command-stale').commandEpoch,1);
    assert.equal(cmds.find(x=>x.phase==='command-resolve').commandEpoch,2);
    assert.equal(cmds.find(x=>x.phase==='command-stale').seekId,1);
    assert.equal(cmds.find(x=>x.phase==='command-resolve').seekId,2);
    assert.deepEqual(f.messages.filter(x=>x.cm==='diagnostic'&&x.phase==='fonts-done').map(x=>[x.seekId,x.commandEpoch]),[[1,1],[2,2]]);
    assert.deepEqual(f.messages.filter(x=>x.cm==='seeked').map(x=>x.t),[7]);
  });
  await test('natural completion reports actual endpoint before held; suspend preserves inspected camera',async()=>{
    for(const three of [false,true]){
      const f=fixture({steps:[{motion_end:2.5}],three});f.emit({cm:'step',index:0});await tick();f.messages.length=0;
      f.tweens.at(-1).complete();const first=f.messages[0];assert.deepEqual(first,{cm:'time',nonce,t:2.5,playing:false});
      const state=f.messages.filter(x=>x.cm==='stepState').at(-1);assert.equal(state.held,true);
      if(three){f.emit({cm:'inspectRotate',dx:.2,dy:.1});const before=f.context.HUASHU_CURRENT.camera.position.clone();f.emit({cm:'suspend'});assert.ok(before.equals(f.context.HUASHU_CURRENT.camera.position));assert.equal(f.messages.filter(x=>x.cm==='stepState').at(-1).holdReason,'natural');}
      else assert.equal(f.tweens.at(-1).opts.repeat,0);
    }
    const f=fixture({steps:[{motion_end:2.5}]});f.emit({cm:'finishStep'});await tick();assert.deepEqual(f.messages.filter(x=>x.cm==='time').at(-1),{cm:'time',nonce,t:2.5,playing:false});
  });
  await test('plain .to with unchanged camera cannot stretch a proven short motion; uncertain earlier fade cannot stretch a later proven end',async()=>{
    const real=child(0,2.5,{x:1,startAt:{x:0}}),still=child(2.5,4.5,{x:0},{x:0});
    const f=fixture({children:[real,still]});assert.equal(f.messages.filter(x=>x.cm==='stepState').at(-1).motionEnd,null);
    const g=fixture({children:[child(0,.25,{opacity:0},{opacity:1}),real]});assert.equal(g.messages.filter(x=>x.cm==='stepState').at(-1).motionEnd,2.5);
  });
  await test('pending adjacent/nonzero/last step then suspend keeps metadata and stepState coherent without late seeked/autoplay',async()=>{
    for(const [initial,target] of [[0,1],[1,2],[2,1]]){
      const f=fixture({deferred:true});f.emit({cm:'step',index:initial});f.resolvers[0]();await tick();f.messages.length=0;
      f.emit({cm:'step',index:target});f.emit({cm:'suspend'});f.resolvers[1]();await tick();
      const state=f.messages.filter(x=>x.cm==='stepState').at(-1);assert.equal(f.meta().step,target);assert.equal(state.step,target);assert.equal(state.start,target*7);assert.equal(f.time(),target*7);
      assert.equal(f.messages.filter(x=>x.cm==='seeked').length,0);assert.equal(f.messages.filter(x=>x.cm==='playing').length,0);assert.equal(f.tweens.at(-1).killed,true);
    }
  });
  await test('viewport optional measured inset uses exact fields and remains backward compatible',async()=>{
    const f=fixture(),seen=[];f.context.cmViewportAdapter={resize(...args){seen.push(args);return true;}};
    f.emit({cm:'viewport',width:1254,height:561});f.emit({cm:'viewport',width:352,height:646,controlInsetBottom:54});
    assert.deepEqual(seen,[[1254,561,undefined],[352,646,54]]);
    for(const v of [-1,513,NaN,Infinity,null,'54'])f.emit({cm:'viewport',width:352,height:646,controlInsetBottom:v});
    f.emit({cm:'viewport',width:352,height:646,controlInsetBottom:54,extra:true});assert.equal(seen.length,2);
  });
  await test('runtime profile binds only real dispatch and conservatively checks actual media; rejects forged fields',async()=>{
    for(const media of ['none','real','unknown']){
      const f=fixture(),query=f.context.document.querySelectorAll;f.context.document.querySelectorAll=s=>s==='video,audio'&&media!=='none'?[media==='real'?{src:'clip.mp4'}:{}]:query(s);
      const valid={seekId:1,startedAt:1793980000000,settleMs:15000,paintMs:5000,sourceSha256:'9141fecc75dead2c4f6a1cefd8282144eaaecc5d3418ce6f567dbddb573693ab'};
      const emit=d=>f.handlers['cm:engine-profile']({target:f.realm,detail:d});emit(valid);assert.equal(f.messages.filter(x=>x.cm==='runtimeProfile').length,0);
      f.context.__omEngine={seek(t){for(const invalid of [{...valid,seekId:0},{...valid,settleMs:60001},{...valid,paintMs:5001},{...valid,startedAt:NaN},{...valid,sourceSha256:'a'.repeat(64)},{...valid,extra:1}])emit(invalid);emit(valid);emit(valid);f.timeline.seek(t);}};
      f.emit({cm:'seek',t:1});await tick();const rows=f.messages.filter(x=>x.cm==='runtimeProfile');assert.equal(rows.length,1);assert.equal(rows[0].commandEpoch,1);assert.equal(rows[0].seekId,1);assert.equal(rows[0].mediaFree,media==='none');assert.equal(rows[0].startedAt,valid.startedAt);assert.equal(Object.keys(rows[0]).length,11);
    }
  });
  console.log(JSON.stringify({schema:'motion-bridge-tests/v1',tests:results.length,passed:results.every(x=>x.pass),results},null,2));
  if(results.some(x=>!x.pass))process.exitCode=1;
})();
