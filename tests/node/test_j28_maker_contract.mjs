import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import path from 'node:path';
const root = path.resolve(import.meta.dirname, '../..');
const source = fs.readFileSync(path.join(root,'.agents/skills/component-motion/assets/j28-template/runtime.js'),'utf8');
const nonce = 'a'.repeat(32), results=[];
function fixture(steps=[{start:0,boundaryEnd:7,motionEnd:2.5,timeSource:'authored'},{start:7,boundaryEnd:12,motionEnd:10,timeSource:'authored'}],capabilities={inspect:true,theme:false,accent:false}) {
  const messages=[], calls=[], handlers={}, pending=new Map();let clock=2000, seq=0;
  const scene=Object.fromEntries(['prepareFrame','resize','rotate','zoom','reset'].map(name=>[name,(...args)=>calls.push([name,...args])]));
  const parent={postMessage:data=>messages.push(JSON.parse(JSON.stringify(data)))};
  const ctx={parent,location:{hash:'#cmNonce='+nonce},URLSearchParams,console,performance:{now:()=>clock},
    cmJ28Config:{steps,capabilities,width:1120,height:720},cmJ28Scene:scene,
    addEventListener(name,fn){handlers[name]=fn;},requestAnimationFrame(fn){pending.set(++seq,fn);return seq;},cancelAnimationFrame(id){pending.delete(id);}};
  ctx.window=ctx;vm.runInNewContext(source,ctx);
  return {messages,calls,pending,ctx,handlers,send(data,from=parent){handlers.message({source:from,data:{nonce,...data}});},
    advance(ms){clock+=ms;const callbacks=[...pending.values()];pending.clear();callbacks.forEach(fn=>fn(clock));},
    state(){return messages.filter(x=>x.cm==='stepState').at(-1);}, time(){return messages.filter(x=>x.cm==='time').at(-1);}};
}
function test(name,run){try{run();results.push({name,pass:true});}catch(error){results.push({name,pass:false,error:error.stack});}}
test('single pass ends actual first/last motion and local seconds; no auto next/loop',()=>{
 const f=fixture();f.send({cm:'step',index:0});f.advance(2500);assert.equal(f.pending.size,0);assert.equal(f.time().t,2.5);assert.equal(f.state().held,true);assert.equal(f.state().step,0);
 f.send({cm:'step',index:1});f.advance(3000);assert.equal(f.time().t,10);assert.deepEqual(f.calls.filter(x=>x[0]==='prepareFrame').at(-1),['prepareFrame',3,1]);assert.equal(f.pending.size,0);
});
test('cross-step metadata confirms selected identity before seek receipt',()=>{
 const f=fixture();f.messages.length=0;f.send({cm:'step',index:1});
 const meta=f.messages.findIndex(x=>x.cm==='metadata'), receipt=f.messages.findIndex(x=>x.cm==='seeked');assert.ok(meta>=0&&meta<receipt);assert.equal(f.messages[meta].step,1);assert.equal(f.messages[receipt].t,7);
});
test('replay and seek restore camera; inspect changes neither time nor step',()=>{
 const f=fixture();f.send({cm:'step',index:1});f.advance(3000);const time=f.time().t,draws=f.calls.filter(x=>x[0]==='prepareFrame').length;
 f.send({cm:'inspectRotate',dx:.2,dy:.1});f.send({cm:'inspectZoom',factor:1.1});f.send({cm:'inspectReset'});assert.equal(f.time().t,time);assert.equal(f.state().step,1);assert.equal(f.calls.filter(x=>x[0]==='prepareFrame').length,draws+3);assert.deepEqual(f.calls.filter(x=>x[0]==='prepareFrame').at(-1),['prepareFrame',3,1]);
 f.send({cm:'step',index:1});assert.deepEqual(f.calls.filter(x=>x[0]==='prepareFrame').at(-1),['prepareFrame',0,1]);assert.ok(f.calls.some(x=>x[0]==='reset'));f.send({cm:'finishStep'});assert.equal(f.state().holdReason,'finish');assert.equal(f.time().t,10);
});
test('zero movement holds without RAF; unknown stays unknown single pass',()=>{
 const a=fixture([{start:0,boundaryEnd:7,motionEnd:0,timeSource:'authored'}]);a.send({cm:'step',index:0});assert.equal(a.pending.size,0);assert.equal(a.state().held,true);
 const b=fixture([{start:0,boundaryEnd:7,motionEnd:null,timeSource:'unknown'}]);b.send({cm:'finishStep'});assert.equal(b.state().held,false);b.send({cm:'step',index:0});b.advance(7000);assert.equal(b.pending.size,0);assert.equal(b.state().motionEnd,null);assert.equal(b.state().held,false);
});
test('wrong source/nonce/extra fields/out-of-range step/cross-step play rejected',()=>{
 const f=fixture(),count=f.messages.length;
 for(const command of [{cm:'step',index:0,nonce:'b'.repeat(32)},{cm:'step',index:2},{cm:'step',index:0,extra:true},{cm:'seek',t:NaN},{cm:'playRange',a:0,b:12}])f.send(command);
 f.send({cm:'step',index:0},{});assert.equal(f.messages.length,count);assert.equal(f.pending.size,0);
});
test('suspend cancels playback; stale RAF cannot overwrite newer selection',()=>{
 const f=fixture();f.send({cm:'step',index:0});f.send({cm:'suspend'});assert.equal(f.pending.size,0);f.advance(5000);assert.equal(f.time().playing,false);
 f.send({cm:'step',index:0});const stale=[...f.pending.values()][0];f.send({cm:'step',index:1});stale(9999);assert.equal(f.state().step,1);assert.deepEqual(f.calls.filter(x=>x[0]==='prepareFrame').at(-1),['prepareFrame',0,1]);
});
test('touch drag and wheel redraw current frame without advancing the clock',()=>{
 const f=fixture();f.send({cm:'step',index:1});f.advance(3000);const before=f.calls.filter(x=>x[0]==='prepareFrame').length;
 const event={isPrimary:true,button:0,pointerId:1,clientX:10,clientY:10,target:{setPointerCapture(){}},preventDefault(){}};
 f.handlers.pointerdown(event);f.handlers.pointermove({...event,clientX:30});f.handlers.pointerup(event);f.handlers.wheel({deltaY:1,preventDefault(){}});
 assert.equal(f.calls.filter(x=>x[0]==='prepareFrame').length,before+2);assert.deepEqual(f.calls.filter(x=>x[0]==='prepareFrame').at(-1),['prepareFrame',3,1]);assert.equal(f.time().t,10);assert.equal(f.state().step,1);
});
test('2D has no inspect; invalid/empty/noncontiguous ranges and missing capabilities fail',()=>{
 const f=fixture(undefined,{inspect:false,theme:false,accent:false});f.send({cm:'step',index:0});f.advance(2500);f.send({cm:'inspectRotate',dx:.2,dy:.1});assert.equal(f.calls.filter(x=>x[0]==='rotate').length,0);
 for(const steps of [[],[{start:1,boundaryEnd:7,motionEnd:4,timeSource:'authored'}],[{start:0,boundaryEnd:7,motionEnd:8,timeSource:'authored'}],[{start:0,boundaryEnd:7,motionEnd:4,timeSource:'unknown'}]])assert.equal(fixture(steps).messages.at(-1).cm,'failure');
 assert.equal(fixture(undefined,{theme:true}).messages.at(-1).cm,'failure');
});
test('viewport preserves time/step; metadata excludes long presentation text',()=>{
 const f=fixture();f.send({cm:'step',index:1});f.advance(3000);f.send({cm:'viewport',width:352,height:646,controlInsetBottom:60});assert.equal(f.state().step,1);assert.equal(f.time().t,10);
 const m=f.messages.filter(x=>x.cm==='metadata').at(-1);assert.equal(m.width,352);assert.equal(m.height,646);assert.ok(!('text' in m));assert.ok(!('title' in m));assert.ok(f.messages.every(x=>JSON.stringify(x).length<=1024));
});
test('portable is only a same-origin host link, no own timeline or controls',()=>{
 const html=fs.readFileSync(path.join(root,'.agents/skills/component-motion/assets/player.html'),'utf8');assert.ok(!html.includes('<iframe'));assert.ok(!html.includes('<button'));assert.ok(html.includes('url.origin === location.origin'));assert.ok(!source.includes('repeat:-1'));
});
console.log(JSON.stringify({suite:'j28-maker-contract',results,passed:results.filter(x=>x.pass).length,total:results.length},null,2));
if(results.some(x=>!x.pass))process.exitCode=1;
