import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {mountPanZoom} from '../../web/public/component-motion/runtime/panzoom-2d.js';
import {COMPATIBLE_FRAMEWORKS} from '../../web/src/utils/motionContentFrameworks.js';
function fixture(){
 const handlers={},frames=new Map();let id=0,capture=null;
 const host={style:{},dataset:{},parentElement:{getBoundingClientRect:()=>({left:10,top:20,width:600,height:400})},addEventListener:(n,f)=>handlers[n]=f,removeEventListener:n=>delete handlers[n],setPointerCapture:n=>capture=n,hasPointerCapture:n=>capture===n,releasePointerCapture:()=>capture=null};
 const win={requestAnimationFrame:f=>{frames.set(++id,f);return id;},cancelAnimationFrame:id=>frames.delete(id)};
 const control=mountPanZoom(host,()=>({width:600,height:400}),win);
 const flush=()=>{for(let n=0;frames.size&&n<120;n++){const fs=[...frames.values()];frames.clear();fs.forEach(f=>f());}assert.equal(frames.size,0);};
 const event=(name,fields={})=>{const e={button:0,pointerType:'mouse',pointerId:1,clientX:310,clientY:220,deltaY:-500,deltaMode:0,preventDefault(){this.prevented=true;},...fields};handlers[name]?.(e);return e;};
 const held=()=>control.setPlaybackState({held:true,playing:false});
 return {host,control,event,flush,held,handlers};
}
test('2D inspection only after hold, pointer anchored >2x, cap 4x, and 1x down wheel escapes',()=>{
 const f=fixture();assert.ok(!f.event('wheel').prevented);f.flush();assert.equal(f.host.dataset.panzoomScale,'1');
 f.held();assert.ok(!f.event('wheel',{deltaY:400}).prevented);
 assert.ok(f.event('wheel').prevented);f.flush();const s=Number(f.host.dataset.panzoomScale);assert.ok(s>2&&s<4);
 assert.ok(Math.abs(Number(f.host.dataset.panzoomX)-(300-300*s))<.01);
 assert.ok(Math.abs(Number(f.host.dataset.panzoomY)-(200-200*s))<.01);
 f.event('wheel',{deltaY:-600});f.flush();assert.equal(f.host.dataset.panzoomScale,'4');
 f.event('wheel',{deltaY:600});f.event('wheel',{deltaY:600});f.flush();assert.equal(f.host.dataset.panzoomScale,'1');assert.ok(!f.event('wheel',{deltaY:600}).prevented);
});
test('left mouse pan stays bounded, touch/right button untouched, double click and playing reset',()=>{
 const f=fixture();f.held();f.event('wheel');f.flush();
 assert.ok(!f.event('pointerdown',{pointerType:'touch'}).prevented);assert.ok(!f.event('pointerdown',{button:2}).prevented);
 f.event('pointerdown');assert.equal(f.host.style.cursor,'grabbing');f.event('pointermove',{clientX:10000,clientY:-10000});f.flush();
 assert.equal(f.host.dataset.panzoomX,'0');assert.equal(Number(f.host.dataset.panzoomY),400*(1-Number(f.host.dataset.panzoomScale)));
 f.event('pointerup');assert.equal(f.host.style.cursor,'grab');f.event('dblclick');f.flush();assert.equal(f.host.dataset.panzoomScale,'1');assert.equal(f.host.dataset.panzoomY,'0');
 f.event('wheel');f.flush();f.control.setPlaybackState({held:false,playing:true});f.flush();assert.equal(f.host.dataset.panzoomScale,'1');assert.ok(!f.event('wheel').prevented);
 f.held();f.event('wheel');f.flush();f.control.reset();f.flush();assert.equal(f.host.dataset.panzoomScale,'1');
 f.control.dispose();assert.equal(Object.keys(f.handlers).length,0);assert.equal(f.host.style.transform,'');
});
test('runtime reports natural held then replay/step invalidation including zero-duration replay',()=>{
 const handlers={},states=[],posts=[],frames=[];let now=0;
 const parent={postMessage:m=>posts.push(m)},scene={prepareFrame(){},resize(){},setPlaybackState:s=>states.push(s)};
 const c={window:{cmJ28Scene:scene,cmJ28Config:{width:600,height:400,capabilities:{inspect:false},steps:[{start:0,boundaryEnd:2,motionEnd:1,timeSource:'authored'},{start:2,boundaryEnd:3,motionEnd:2,timeSource:'authored'}]}},parent,location:{hash:'#cmNonce='+'a'.repeat(32)},URLSearchParams,performance:{now:()=>now},requestAnimationFrame:f=>{frames.push(f);return frames.length;},cancelAnimationFrame(){},addEventListener:(n,f)=>handlers[n]=f};
 vm.runInNewContext(readFileSync('web/public/component-motion/runtime/picture-runtime-v2.js','utf8'),c);
 const send=(cm,fields={})=>handlers.message({source:parent,data:{cm,nonce:'a'.repeat(32),...fields}});
 send('playRange',{a:0,b:1});assert.equal(states.at(-1).playing,true);now=1000;frames.shift()(now);assert.equal(states.at(-1).held,true);
 send('playRange',{a:0,b:1});assert.ok(states.slice(-2).every(s=>!s.held));send('step',{index:1});assert.equal(states.at(-1).held,true);
 const n=states.length;send('playRange',{a:2,b:3});assert.equal(states[n].held,false);assert.equal(states.at(-1).held,true);assert.ok(!posts.some(p=>p.cm==='failure'));
});
test('historical v2 and v1 exact pins remain whitelisted; new wrapper limits gestures to 2D',()=>{
 assert.ok(COMPATIBLE_FRAMEWORKS['motion-picture-form/v2'].includes('e4b6cef9446a0e12d7fa8e2fc0f115cfc04235beb784c8f5f151f225d3d2c33d'));
 assert.equal(COMPATIBLE_FRAMEWORKS['motion-picture-form/v1'].length,1);
 const wrapper=readFileSync('web/public/component-motion/runtime/picture-form-v2.js','utf8');assert.match(wrapper,/capabilities.inspect===false\?mountPanZoom/);assert.match(wrapper,/resize\(\)\{panzoom\?\.reset\(\)/);assert.match(wrapper,/index!==step\)panzoom\?\.reset/);
});
test('outer scroll containment is relaxed only for the registered new 2D runtime',()=>{
 const host=readFileSync('web/src/components/analysis/DynamicMotionFrame.vue','utf8');
 assert.match(host,/props.entry.presentation\?\.capabilities\?\.inspect === false && PANZOOM_FRAMEWORKS.includes/);
 assert.match(host,/\.scene-viewport\.panzoom-2d\{overscroll-behavior:auto\}/);
 assert.match(host,/scene-viewport[^}]*overscroll-behavior:contain/);
});
test('touch pinch is anchored 1–4x, one finger at 1x scrolls, zoomed pan and cancellation are bounded',()=>{
 const f=fixture(),point=(x,y)=>({clientX:x,clientY:y});
 assert.ok(!f.event('touchstart',{touches:[point(200,200),point(300,200)]}).prevented);
 f.held();assert.equal(f.host.style.touchAction,'pan-y');
 assert.ok(!f.event('touchstart',{touches:[point(200,200)]}).prevented);
 assert.ok(!f.event('touchmove',{touches:[point(200,300)]}).prevented);
 assert.ok(f.event('touchstart',{touches:[point(260,220),point(360,220)]}).prevented);
 f.event('touchmove',{touches:[point(160,220),point(460,220)]});f.flush();
 assert.equal(Number(f.host.dataset.panzoomScale),3);assert.equal(Number(f.host.dataset.panzoomX),-600);assert.equal(Number(f.host.dataset.panzoomY),-400);
 assert.equal(f.host.style.touchAction,'none');
 f.event('touchmove',{touches:[point(10,220),point(610,220)]});f.flush();assert.equal(Number(f.host.dataset.panzoomScale),4);
 f.event('touchend',{touches:[point(310,220)]});f.event('touchmove',{touches:[point(410,320)]});f.flush();
 assert.equal(Number(f.host.dataset.panzoomX),-800);assert.equal(Number(f.host.dataset.panzoomY),-500);
 f.event('touchcancel');assert.ok(!f.event('touchmove',{touches:[point(10000,10000)]}).prevented);
 f.control.reset();f.flush();assert.equal(f.host.dataset.panzoomScale,'1');assert.equal(f.host.style.touchAction,'pan-y');
 f.event('touchstart',{touches:[point(260,220),point(360,220)]});f.control.setPlaybackState({held:false,playing:true});f.flush();
 assert.ok(!f.event('touchmove',{touches:[point(10,220),point(610,220)]}).prevented);
 f.control.dispose();assert.equal(f.host.style.touchAction,'');
});
test('wheel anchor uses square stage offset, not the full component origin',()=>{
 const f=fixture();f.host.offsetLeft=100;f.host.offsetTop=50;f.held();f.event('wheel');f.flush();
 const scale=Number(f.host.dataset.panzoomScale);
 assert.ok(Math.abs(Number(f.host.dataset.panzoomX)-200*(1-scale))<.01);
 assert.ok(Math.abs(Number(f.host.dataset.panzoomY)-150*(1-scale))<.01);
 assert.ok(COMPATIBLE_FRAMEWORKS['motion-picture-form/v2'].some(x=>x.startsWith('591eb118')));
});
